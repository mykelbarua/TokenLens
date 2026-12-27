"""Account for local Codex rollout events, without storing conversation text.

Each thread has a stream of cumulative snapshots. A rate-limit refresh can
repeat a snapshot and a fork can start with much of its parent's history.
Only usage newly attributable to this thread belongs in the timeline.
"""
import json
import os
import stat
from datetime import datetime
from pathlib import Path

from .collectors import UNKNOWN, ScanStats, minute_of

# Large tool outputs, attachments and prompts can exceed the scan service's
# memory limit. Read bounded chunks even when a line is several hundred MB.
MAX_RECORD = 2 * 1024 * 1024
# Version the accounting rules independently of the SQLite schema. The next
# successful scan of each root will replace any older, incompatible counters.
INVENTORY_VERSION = '2:'
FIELDS = ('input_tokens', 'output_tokens', 'cached_input_tokens',
          'cache_write_input_tokens', 'reasoning_output_tokens')


def _raise(error):
    raise error


def rollouts(root):
    """Only JSONL files under the two session directories, never history.jsonl."""
    for subdir in ('sessions', 'archived_sessions'):
        directory = os.path.join(root, subdir)
        if not os.path.isdir(directory):
            continue
        for parent, dirs, files in os.walk(directory, onerror=_raise):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for name in files:
                if name.startswith('.') or not name.endswith('.jsonl'):
                    continue
                path = os.path.join(parent, name)
                st = os.stat(path, follow_symlinks=False)
                if stat.S_ISREG(st.st_mode):
                    yield path, st.st_mtime_ns, st.st_size


def inventory(root):
    """Fingerprint the directory listing, including duplicate archived files."""
    import hashlib
    files = sorted(rollouts(root), key=lambda item: (-item[2], -item[1], item[0]))
    digest = hashlib.blake2b(digest_size=16)
    for path, mtime, size in files:
        digest.update(os.fsencode(path))
        digest.update(f'\0{mtime}:{size}\0'.encode())
    return files, INVENTORY_VERSION + digest.hexdigest()


def _sample(fd, size, offset):
    """Read a fingerprint sample without disturbing a buffered rollout reader."""
    if pread := getattr(os, 'pread', None):
        return pread(fd, size, offset)
    # Windows has no pread. Only this scanner owns the descriptor. Restore
    # its raw offset so the reader keeps its buffer without extra read-ahead.
    position = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        os.lseek(fd, offset, os.SEEK_SET)
        return os.read(fd, size)
    finally:
        os.lseek(fd, position, os.SEEK_SET)


def _boundary(stream, size):
    """Verify file identity and sample both ends of the old prefix on append.

    Store only the digest. A partial line must be re-read in its entirety.
    """
    import hashlib
    if not size:
        return None
    fd = stream.fileno()
    st = os.fstat(fd)
    if st.st_size < size:
        raise OSError('Codex rollout shortened during scan')
    tail = _sample(fd, min(size, 4096), max(0, size - 4096))
    if not tail.endswith(b'\n'):
        return None
    digest = hashlib.blake2b(digest_size=16)
    digest.update(f'{st.st_dev}:{st.st_ino}:{size}:'.encode())
    if size > 4096:
        digest.update(_sample(fd, 4096, 0))
    digest.update(tail)
    return digest.hexdigest()


def _resume(cache, root, stream, size):
    row = cache.con.execute('SELECT checkpoint FROM codex_files WHERE root=? AND path=?',
                            (root, stream.name)).fetchone()
    if not row or not row[0]:
        return None
    try:
        boundary, model, forked, previous = json.loads(row[0])
    except (ValueError, TypeError):
        return None
    if not isinstance(model, str) or not isinstance(forked, bool):
        return None
    if previous is not None:
        if (not isinstance(previous, list) or len(previous) != len(FIELDS)
                or not all(type(v) is int and 0 <= v < 2**60 for v in previous)):
            return None
        previous = tuple(previous)
    if boundary and boundary == _boundary(stream, size):
        return model, forked, previous
    return None


def _records(stream, stats, *, offset, size):
    # Stop at the inventoried size, even if the writer appends mid-scan.
    stream.seek(offset)
    remaining = size - offset
    oversized = False
    while remaining:
        raw = stream.readline(min(MAX_RECORD, remaining))
        if not raw:
            raise OSError('Codex rollout shortened during scan')
        remaining -= len(raw)
        if oversized or (len(raw) == MAX_RECORD and not raw.endswith(b'\n')):
            oversized = not raw.endswith(b'\n')
            continue
        # Skip message and tool records before decoding any JSON. Only
        # session/turn metadata and token_count events are relevant.
        head = raw[:512]
        if not (b'"session_meta"' in head or b'"turn_context"' in head or
                (b'"event_msg"' in head and b'"token_count"' in raw)):
            continue
        try:
            row = json.loads(raw)
        except (ValueError, RecursionError):
            if raw.endswith(b'\n'):
                stats.bump('invalid_json')
            continue
        if isinstance(row, dict) and isinstance(row.get('payload'), dict):
            yield row.get('type'), row['payload'], row.get('timestamp')


def _name(value, default):
    if not isinstance(value, str):
        return default
    clean = ''.join(ch for ch in value[:256] if ch.isprintable()).strip()
    return clean or default


def _counters(value):
    if not isinstance(value, dict) or not ('input_tokens' in value or 'output_tokens' in value):
        return None
    values = tuple(value.get(key, 0) for key in FIELDS)
    if not all(type(n) is int and 0 <= n < 2**60 for n in values):
        return None
    return values


def _usage(info, previous, forked, stats):
    current = _counters(info.get('total_token_usage'))
    last = _counters(info.get('last_token_usage'))
    if current is None:
        if last is None:
            stats.bump('invalid_counters')
            return previous, None
        # Some versions only provide per-request usage. Carry a baseline
        # forward in case cumulative records resume later in this rollout.
        return tuple(a + b for a, b in zip(previous or (0,) * 5, last)), last
    if previous is None:
        if forked and last is None:
            stats.bump('inherited_baseline')
        return current, last if forked else current
    if current == previous:
        return current, None
    delta = tuple(a - b for a, b in zip(current, previous))
    if min(delta[:2]) < 0:
        stats.bump('counter_resets')
        return current, last or current
    # Optional detail fields can disappear between versions. This must not
    # cause a second charge for the entire session.
    if min(delta) < 0:
        delta = tuple(max(n, 0) for n in delta)
    return current, delta


def _parse(stream, size, stats, prior, resume):
    have_header = resume is not None
    if resume:
        _, offset, sid, last_ts, _ = prior
        model, forked, previous = resume
    else:
        offset, sid, model, forked = 0, Path(stream.name).stem, UNKNOWN, False
        previous = last_ts = None
    daily, hours, minutes = {}, {}, {}
    for kind, payload, stamp in _records(stream, stats, offset=offset, size=size):
        if kind == 'session_meta':
            # A fork may include a copy of its parent's complete session_meta
            # immediately after its own. The first header owns this rollout.
            if have_header:
                continue
            have_header = True
            sid = _name(payload.get('id') or payload.get('session_id'), sid)
            # A resumed subagent has a new thread ID and may have no fork ID.
            # Its first cumulative count still includes the previous thread's
            # history. A new subagent with only a parent ID starts at zero.
            ordinal = payload.get('subagent_history_start_ordinal')
            forked = bool(payload.get('forked_from_id') or
                          (payload.get('parent_thread_id') and type(ordinal) is int and ordinal > 0))
            model = _name(payload.get('model'), model)
        elif kind == 'turn_context':
            model = _name(payload.get('model'), model)
        elif kind == 'event_msg' and payload.get('type') == 'token_count':
            info = payload.get('info')
            if not isinstance(info, dict):
                continue  # rate-limit-only update
            try:
                ts = datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).timestamp()
                minute = minute_of(ts)
            except (ValueError, OSError, OverflowError):
                stats.bump('invalid_timestamp')
                continue
            previous, delta = _usage(info, previous, forked, stats)
            if not delta:
                continue
            i, o, cr, cw, reasoning = delta
            total = i + o
            if not total:
                continue
            # Both cache counters describe input. Reasoning describes output.
            cr = min(i, cr)
            cw = min(i - cr, cw)
            values = (i - cr - cw, o, cr, cw, min(o, reasoning), total, 1)
            key = (sid, _name(info.get('model') or payload.get('model'), model), minute[:10])
            row = daily.setdefault(key, [0] * 7)
            for index, value in enumerate(values):
                row[index] += value
            for buckets, bucket in ((hours, minute[:13]), (minutes, minute)):
                pair = buckets.setdefault(bucket, [0, 0])
                pair[0] += total
                pair[1] += 1
            last_ts = max(last_ts or ts, ts)
    checkpoint = None
    if have_header and (boundary := _boundary(stream, size)):
        checkpoint = json.dumps((boundary, model, forked, previous))
    return sid, daily, hours, minutes, last_ts, checkpoint


def scan_codex(cache, root, progress=None, *, force=False):
    """Replace only changed files. Publish the whole inventory atomically.

    Rollouts can move to archived_sessions or be present in both directories.
    Prefer the most complete copy of a thread. The identity comes from metadata,
    never from user text or a thread title.
    """
    stats = ScanStats()
    old = {path: (mtime, size, sid, ts, n) for path, mtime, size, sid, ts, n in
           cache.con.execute('SELECT path,mtime_ns,size,session_id,last_ts,events '
                             'FROM codex_files WHERE root=?', (root,))}
    files, fingerprint = inventory(root)
    key = 'codex_inventory:' + root
    unchanged = False
    if old and not force:
        stored = cache.con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        force = not stored or not stored[0].startswith(INVENTORY_VERSION)
        unchanged = stored == (fingerprint,)
    kept, ids = set(), set()
    parsed = resumed = duplicates = 0
    for path, mtime, size in files:
        prior = old.get(path)
        # The inventory covers every file, but codex_files only keeps one
        # copy per thread. An unchanged, untracked copy already lost that tie.
        if unchanged and prior is None:
            continue
        if not force and prior and prior[:2] == (mtime, size):
            sid, ts, n = prior[2:]
        else:
            with open(path, 'rb') as stream:
                resume = None
                if not force and prior and size > prior[1] and mtime >= prior[0]:
                    resume = _resume(cache, root, stream, prior[1])
                sid, daily, hours, minutes, ts, checkpoint = _parse(stream, size, stats, prior, resume)
            if sid in ids:
                duplicates += 1
                continue
            n = sum(row[6] for row in daily.values())
            if resume:
                n += prior[4]
                resumed += 1
                cache.append_usage('codex', path, daily, hours, minutes)
            else:
                cache.replace_usage('codex', path, daily, hours=hours, minutes=minutes)
            cache.con.execute('INSERT OR REPLACE INTO codex_files '
                              '(root,path,session_id,mtime_ns,size,last_ts,events,checkpoint) '
                              'VALUES(?,?,?,?,?,?,?,?)',
                              (root, path, sid, mtime, size, ts, n, checkpoint))
            parsed += 1
            if progress and parsed % 100 == 0:
                progress(f'  codex … {parsed} rollouts')
        if sid not in ids:
            ids.add(sid)
            kept.add(path)
            stats.rows += n
    removed = old.keys() - kept
    for path in removed:
        cache.replace_usage('codex', path, {})
        cache.con.execute('DELETE FROM codex_files WHERE root=? AND path=?', (root, path))
    if parsed or removed:
        cache.con.execute("DELETE FROM activity WHERE agent='codex'")
        cache.con.execute("INSERT INTO activity SELECT 'codex',MAX(last_ts) "
                          "FROM codex_files HAVING MAX(last_ts) IS NOT NULL")
    cache.con.execute('INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) '
                      'DO UPDATE SET value=excluded.value WHERE value!=excluded.value',
                      (key, fingerprint))
    stats.notes = (f'{len(kept)} rollouts, {parsed + duplicates} read, {resumed} resumed, '
                   f'{len(removed)} removed')
    stats.changed = bool(parsed or removed)
    return stats
