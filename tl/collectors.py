"""Per-agent scanners. Read token columns ONLY — never body/content columns.

Accounting rules and their proof live in FINDINGS.md:
- hermes:    session_model_usage ledger (append-only deltas); input already
             NET of cache; reasoning is a subset of output (not added).
- zcode:     model_usage per-request rows; input GROSS of cache_read ->
             subtract; reasoning is a subset of output (not added).
- opencode:  session_v2 / legacy session table; cumulative per session ->
             delta tracking; all five counters independent (reasoning added).
"""
import json
import os
import time
from datetime import datetime

from .db import ro_open

BATCH = 2000
PROGRESS_EVERY = 5000
UNKNOWN = "(unknown)"
# Transcript lines can be huge (attachments, scrollback). Read bounded chunks.
MAX_RECORD = 2 * 1024 * 1024

# Canonical counter order everywhere: (input, output, cache_read,
# cache_write, reasoning).

HERMES_TABLE = "session_model_usage"
HERMES_NEED = ["session_id", "model", "input_tokens", "output_tokens",
               "cache_read_tokens", "cache_write_tokens", "reasoning_tokens",
               "first_seen", "last_seen"]

ZCODE_TABLE = "model_usage"
ZCODE_NEED = ["session_id", "model_id", "input_tokens", "output_tokens",
              "reasoning_tokens", "cache_creation_input_tokens",
              "cache_read_input_tokens", "started_at"]

OPENCODE_TABLES = ("session_v2", "session")
OPENCODE_NEED = ["id", "model", "tokens_input", "tokens_output",
                 "tokens_cache_read", "tokens_cache_write", "tokens_reasoning",
                 "time_created", "time_updated"]


class SchemaError(Exception):
    """Source DB lacks the tables/columns TokenLens accounts from."""


class ScanStats:
    def __init__(self):
        self.rows = 0
        self.anomalies = {}
        self.notes = None

    def bump(self, name, n=1):
        self.anomalies[name] = self.anomalies.get(name, 0) + n

    @property
    def anomaly_text(self):
        return ", ".join(f"{k}={v}" for k, v in sorted(self.anomalies.items()))


def day_of(epoch, ms=False):
    """Local calendar day for an epoch timestamp (seconds, or millis if ms)."""
    if epoch is None:
        return time.strftime("%Y-%m-%d", time.localtime())
    ts = float(epoch) / 1000.0 if ms else float(epoch)
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def hour_of(epoch, ms=False):
    """Local hour bucket 'YYYY-MM-DDTHH' for an epoch (seconds or millis).
    Same clock as day_of — buckets never straddle timezones."""
    if epoch is None:
        return time.strftime("%Y-%m-%dT%H", time.localtime())
    ts = float(epoch) / 1000.0 if ms else float(epoch)
    return time.strftime("%Y-%m-%dT%H", time.localtime(ts))


def minute_of(epoch, ms=False):
    """Local minute bucket 'YYYY-MM-DDTHH:MM' for an epoch (seconds or
    millis). Same clock as hour_of — the actual last-60-minutes burn is a
    SUM over these buckets, never an extrapolation."""
    if epoch is None:
        return time.strftime("%Y-%m-%dT%H:%M", time.localtime())
    ts = float(epoch) / 1000.0 if ms else float(epoch)
    return time.strftime("%Y-%m-%dT%H:%M", time.localtime(ts))


def _ints(values):
    return [0 if v is None else int(v) for v in values]


def parse_model(raw):
    """OpenCode stores model as JSON {"id":...,"providerID":...}; tolerate plain/NULL."""
    if raw is None:
        return UNKNOWN
    s = str(raw).strip()
    if not s:
        return UNKNOWN
    if s.startswith("{"):
        try:
            mid = json.loads(s).get("id")
            if mid:
                return str(mid)
        except (ValueError, TypeError, AttributeError):
            pass
    return s


def _table_names(con):
    return {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(con, table):
    return {r[1] for r in con.execute(f"PRAGMA table_info('{table}')")}


def check_schema(agent, path):
    """(ok, detail, counts) — doctor support. Read-only."""
    if agent == "claude":  # transcript files, not SQLite
        return _check_transcript(path)
    if agent == "deepseek":
        return _check_dsh(path)
    con = ro_open(path)
    try:
        names = _table_names(con)
        if agent == "hermes":
            if HERMES_TABLE not in names:
                return False, f"no {HERMES_TABLE} table", {}
            missing = [c for c in HERMES_NEED
                       if c not in _columns(con, HERMES_TABLE)]
            if missing:
                return False, f"missing columns: {missing}", {}
            counts = {"ledger_rows": con.execute(
                f"SELECT COUNT(*) FROM {HERMES_TABLE}").fetchone()[0]}
            if "sessions" in names:
                counts["sessions"] = con.execute(
                    "SELECT COUNT(*) FROM sessions").fetchone()[0]
            return True, (f"{HERMES_TABLE} {len(HERMES_NEED)}/"
                          f"{len(HERMES_NEED)} columns"), counts
        if agent == "zcode":
            if ZCODE_TABLE not in names:
                return False, f"no {ZCODE_TABLE} table", {}
            missing = [c for c in ZCODE_NEED
                       if c not in _columns(con, ZCODE_TABLE)]
            if missing:
                return False, f"missing columns: {missing}", {}
            counts = {"model_usage": con.execute(
                f"SELECT COUNT(*) FROM {ZCODE_TABLE}").fetchone()[0]}
            if "session" in names:
                counts["session"] = con.execute(
                    "SELECT COUNT(*) FROM session").fetchone()[0]
            return True, (f"{ZCODE_TABLE} {len(ZCODE_NEED)}/"
                          f"{len(ZCODE_NEED)} columns"), counts
        if agent == "opencode":
            table = next((t for t in OPENCODE_TABLES if t in names), None)
            if table is None:
                return False, "no session_v2/session table", {}
            missing = [c for c in OPENCODE_NEED
                       if c not in _columns(con, table)]
            if missing:
                return False, f"missing columns: {missing}", {}
            counts = {"table": table,
                      "rows": con.execute(
                          f"SELECT COUNT(*) FROM {table}").fetchone()[0]}
            note = " (legacy schema)" if table == "session" else ""
            return True, f"{table}{note} {len(OPENCODE_NEED)}/" \
                         f"{len(OPENCODE_NEED)} columns", counts
        return False, f"unknown agent {agent}", {}
    finally:
        con.close()


def _check_transcript(path):
    """Claude Code transcript: JSONL that includes usage-bearing records."""
    with open(path, 'rb') as stream:
        first = stream.readline(MAX_RECORD)
        try:
            json.loads(first)
        except (ValueError, RecursionError):
            return False, "not a JSONL transcript", {}
        events = 0
        oversized = False
        stream.seek(0)
        while True:
            raw = stream.readline(MAX_RECORD)
            if not raw:
                break
            if oversized or (len(raw) == MAX_RECORD and not raw.endswith(b'\n')):
                oversized = not raw.endswith(b'\n')
                continue
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict) and row.get('type') == 'assistant':
                msg = row.get('message')
                if isinstance(msg, dict) and isinstance(msg.get('usage'), dict):
                    events += 1
    return True, "JSONL transcript", {"usage_events": events}


def _check_dsh(path):
    """DeepSeek Harness session: zstd frame of JSONL with usage events."""
    with open(path, 'rb') as stream:
        magic = stream.read(4)
    if magic != b'\x28\xb5\x2f\xfd':
        return False, "not a zstd frame", {}
    try:
        decompress = _load_zstd()
        with open(path, 'rb') as stream:
            text = decompress(stream.read())
    except SchemaError as exc:
        return False, str(exc), {}
    except Exception as exc:  # decompression failures are schema problems
        return False, f"cannot decompress: {exc}", {}
    events = 0
    for line in text.decode('utf-8', errors='replace').splitlines():
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict) and row.get('type') == 'assistant/message':
            data = row.get('data')
            if isinstance(data, dict) and isinstance(data.get('usage'), dict):
                events += 1
    return True, "zstd session frame", {"usage_events": events}


def _ledger_batches(cursor, agent, stats, progress):
    """Aggregate only one fetch at a time. SQLite merges keys across batches."""
    zcode = agent == 'zcode'
    last_report = 0
    while rows := cursor.fetchmany(BATCH):
        daily, hours, minutes = {}, {}, {}
        last_ts = None
        for sid, model, i, o, cr, cw, r, seen in rows:
            stats.rows += 1
            if None in (i, o, cr, cw, r):
                stats.bump("null_counters")
            i, o, cr, cw, r = _ints((i, o, cr, cw, r))
            if min(i, o, cr, cw, r) < 0:
                stats.bump("negative_counters")
                i, o, cr, cw, r = (max(0, n) for n in (i, o, cr, cw, r))
            if zcode:
                # Only ZCode includes reads in gross input. Both agents
                # already include reasoning in output.
                if i < cr:
                    stats.bump("net_input_negative")
                i = max(0, i - cr)
            total = i + o + cr + cw
            if seen is not None:
                ts = float(seen) / 1000.0 if zcode else float(seen)
                minute = minute_of(ts)
                day = minute[:10]
                for buckets, key in ((hours, minute[:13]), (minutes, minute)):
                    bucket = buckets.setdefault(key, [0, 0])
                    bucket[0] += total
                    bucket[1] += 1
                if last_ts is None or ts > last_ts:
                    last_ts = ts
            else:
                day = day_of(None)
            key = (sid if sid is not None else UNKNOWN, model or UNKNOWN, day)
            values = daily.setdefault(key, [0] * 7)
            for index, amount in enumerate((i, o, cr, cw, r, total, 1)):
                values[index] += amount
        if progress and stats.rows // PROGRESS_EVERY > last_report:
            last_report = stats.rows // PROGRESS_EVERY
            unit = 'requests' if zcode else 'ledger rows'
            progress(f"  {agent} … {stats.rows} {unit}")
        yield daily, hours, minutes, last_ts


def _scan_ledger(cache, path, agent, query, progress):
    stats = ScanStats()
    con = ro_open(path)
    try:
        batches = _ledger_batches(con.execute(query), agent, stats, progress)
        cache.replace_usage_batches(agent, path, batches)
        return stats
    finally:
        con.close()


def scan_hermes(cache, path, progress=None):
    """Rebuild the ledger using net input and timestamps in seconds."""
    return _scan_ledger(cache, path, 'hermes',
                        "SELECT session_id, model, input_tokens, output_tokens,"
                        " cache_read_tokens, cache_write_tokens, reasoning_tokens,"
                        f" COALESCE(last_seen, first_seen) FROM {HERMES_TABLE}", progress)


def scan_zcode(cache, path, progress=None):
    """Rebuild requests using gross input and timestamps in milliseconds."""
    return _scan_ledger(cache, path, 'zcode',
                        "SELECT session_id, model_id, input_tokens, output_tokens,"
                        " cache_read_input_tokens, cache_creation_input_tokens,"
                        f" reasoning_tokens, started_at FROM {ZCODE_TABLE}", progress)


def scan_opencode(cache, path, progress=None):
    """Delta-tracked scan of the cumulative session store.

    All five counters are independent -> total = sum of all five.
    First sight attributes the full cumulative to date(time_created);
    later scans add max(0, now - seen) to date(time_updated) (FINDINGS §3).
    """
    stats = ScanStats()
    con = ro_open(path)
    try:
        names = _table_names(con)
        table = next((t for t in OPENCODE_TABLES if t in names), None)
        if table is None:
            raise SchemaError("no session_v2/session table")
        missing = [c for c in OPENCODE_NEED if c not in _columns(con, table)]
        if missing:
            raise SchemaError(f"missing columns: {missing}")
        # An initial import has no baselines. Otherwise use the session index
        # instead of holding a second copy of the entire registry in memory.
        has_seen = cache.con.execute(
            "SELECT 1 FROM seen WHERE agent='opencode' AND source=? LIMIT 1", (path,)).fetchone()
        # Earlier caches recorded daily totals before time buckets existed.
        # A single first-sight event on the creation day is recoverable. Never
        # invent times for a historical aggregate of multiple increments.
        missing = []
        for table_name in ('usage_hour', 'usage_minute'):
            missing.append(not cache.con.execute(
                f"SELECT 1 FROM {table_name} WHERE agent='opencode' AND source=? LIMIT 1",
                (path,)).fetchone())
        backfill = has_seen and any(missing)
        now = time.time()
        n_first = n_grew = n_same = 0
        cur = con.execute(
            f"SELECT id, model, tokens_input, tokens_output, tokens_cache_read,"
            f" tokens_cache_write, tokens_reasoning,"
            f" COALESCE(time_created, time_updated), time_updated FROM {table}")
        last_report = 0
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                break
            for sid, model, i, o, cr, cw, r, created, updated in rows:
                stats.rows += 1
                counters = tuple(max(0, n) for n in _ints((i, o, cr, cw, r)))
                model = parse_model(model)
                sid = sid if sid is not None else UNKNOWN
                # A session can change models without resetting its counters.
                prev = cache.session_baseline('opencode', path, sid) if has_seen else None
                if backfill and prev and created is not None:
                    old = cache.con.execute(
                        "SELECT MIN(day), SUM(total) FROM usage WHERE agent='opencode'"
                        " AND source=? AND session_id=? HAVING SUM(events)=1", (path, sid)).fetchone()
                    if old and old[0] == day_of(created, ms=True):
                        cache.add_buckets(
                            'opencode', path, hour_of(created, ms=True) if missing[0] else None,
                            minute_of(created, ms=True) if missing[1] else None,
                            old[1], float(updated or created) / 1000.0)
                if prev == (counters, model):
                    n_same += 1
                    continue
                if prev and prev[1] != model:
                    cache.con.execute("DELETE FROM seen WHERE agent='opencode' "
                                      "AND source=? AND session_id=?", (path, sid))
                if prev is None:
                    deltas = counters
                    day = day_of(created, ms=True)
                    n_first += 1
                else:
                    base = prev[0]
                    if any(c < b for c, b in zip(counters, base)):
                        stats.bump("counter_resets")
                    deltas = tuple(max(0, c - b)
                                   for c, b in zip(counters, base))
                    day = day_of(updated, ms=True)
                    if any(deltas):
                        n_grew += 1
                    else:
                        n_same += 1
                if any(deltas):
                    day_hour = hour_of(updated if prev is not None
                                       else created, ms=True)
                    cache.add_usage_delta(
                        "opencode", path, (sid, model, day), deltas,
                        hour=day_hour,
                        minute=minute_of(
                            updated if prev is not None else created,
                            ms=True),
                        ts=(float(updated) / 1000.0 if updated is not None
                            else now))
                cache.set_seen("opencode", path, sid, model, counters, now)
            if progress and stats.rows // PROGRESS_EVERY > last_report:
                last_report = stats.rows // PROGRESS_EVERY
                progress(f"  opencode … {stats.rows} sessions")
        cache.commit()
        stats.notes = (f"{n_first} first-sight, {n_grew} grew,"
                       f" {n_same} unchanged")
        return stats
    finally:
        con.close()


def scan_claude(cache, path, progress=None):
    """Claude Code transcript: per-request usage on 'assistant' lines.

    message.usage counters: input_tokens is NET (excludes cache read and
    creation); cache_read_input_tokens -> cache_read; cache_creation_input_tokens
    -> cache_write (some proxies emit claude_cache_creation_1_h_tokens +
    claude_cache_creation_5_m_tokens instead — summed). output_tokens_details
    may carry reasoning_tokens, a subset of output that is recorded but never
    added to the total. Stateless full re-aggregation per scan (hermes-style):
    a transcript compaction drops the compacted days from the cache (documented).
    """
    stats = ScanStats()
    agg, hours, minutes = {}, {}, {}
    last_ts = None
    parsed = 0
    with open(path, 'rb') as stream:
        oversized = False
        while True:
            raw = stream.readline(MAX_RECORD)
            if not raw:
                break
            if oversized or (len(raw) == MAX_RECORD and not raw.endswith(b'\n')):
                oversized = not raw.endswith(b'\n')
                continue
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                if raw.endswith(b'\n'):
                    stats.bump('invalid_json')
                continue
            if not isinstance(row, dict):
                continue
            parsed += 1
            if row.get('type') != 'assistant':
                continue
            msg = row.get('message')
            usage = msg.get('usage') if isinstance(msg, dict) else None
            if not isinstance(usage, dict):
                continue
            i = usage.get('input_tokens')
            o = usage.get('output_tokens')
            cr = usage.get('cache_read_input_tokens')
            one_h = usage.get('claude_cache_creation_1_h_tokens')
            five_m = usage.get('claude_cache_creation_5_m_tokens')
            if one_h is not None or five_m is not None:
                # Proxy adapters report granular cache buckets; some carry a
                # zeroed cache_creation_input_tokens alongside them.
                cw = (one_h or 0) + (five_m or 0)
            else:
                cw = usage.get('cache_creation_input_tokens')
            details = usage.get('output_tokens_details')
            r = details.get('reasoning_tokens') if isinstance(details, dict) else 0
            i, o, cr, cw, r = _ints((i, o, cr, cw, r))
            if min(i, o, cr, cw, r) < 0:
                stats.bump('negative_counters')
                i, o, cr, cw, r = (max(0, n) for n in (i, o, cr, cw, r))
            total = i + o + cr + cw
            if not total:
                continue
            stamp = row.get('timestamp')
            try:
                parsed_ts = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
                epoch = parsed_ts.timestamp()
                minute = minute_of(epoch)
                day = minute[:10]
            except (ValueError, TypeError, OverflowError, OSError):
                stats.bump('invalid_timestamp')
                continue  # matches codex: an untimed event is dropped
            sid = row.get('sessionId') or row.get('session_id')
            if not isinstance(sid, str) or not sid:
                sid = UNKNOWN
            model = msg.get('model') if isinstance(msg, dict) else None
            if not isinstance(model, str) or not model:
                model = row.get('requestedModel') or UNKNOWN
            key = (sid, model, day)
            values = agg.setdefault(key, [0] * 7)
            for index, amount in enumerate((i, o, cr, cw, r, total, 1)):
                values[index] += amount
            for buckets, bucket in ((hours, minute[:13]), (minutes, minute)):
                pair = buckets.setdefault(bucket, [0, 0])
                pair[0] += total
                pair[1] += 1
            stats.rows += 1
            last_ts = max(last_ts or epoch, epoch)
    if not parsed:
        raise SchemaError('no JSONL records in transcript')
    cache.replace_usage('claude', path, agg, hours=hours, last_ts=last_ts,
                        minutes=minutes)
    return stats


# DeepSeek Harness sessions are single zstd frames of JSONL; refuse unbounded
# frames that could blow the scan service memory limit.
DSH_MAX_COMPRESSED = 32 * 1024 * 1024


def _load_zstd():
    """Decompress callable for zstd frames, or raise SchemaError.

    Python 3.14 ships compression.zstd in the stdlib; older interpreters can
    use the zstandard package. Loaded lazily so the rest of TokenLens keeps
    working without either.
    """
    try:
        from compression.zstd import decompress
        return decompress
    except ImportError:
        try:
            import zstandard
            return zstandard.ZstdDecompressor().decompress
        except ImportError:
            raise SchemaError('zstd support required for DeepSeek Harness '
                              '(Python 3.14+ compression.zstd or the '
                              'zstandard package)')


def scan_dsh(cache, path, progress=None):
    """DeepSeek Harness session: per-request usage on 'assistant/message' lines.

    Session.vN.jsonl.zstd is a single zstd frame of JSONL, each line carrying
    {type, seq, time (epoch ms), data}. data.usage on assistant/message lines
    holds inputTokens (NET of cache), outputTokens, cacheReadTokens,
    cacheWriteTokens, totalTokens. No reasoning counter exists: reasoning is
    part of output. The model is NOT on the message: request/header.config and
    model/selection events set the current model in seq order. Stateless full
    re-aggregation per scan.
    """
    decompress = _load_zstd()
    stats = ScanStats()
    size = os.path.getsize(path)
    if size > DSH_MAX_COMPRESSED:
        raise SchemaError('session file exceeds the zstd size limit '
                          f'({size} bytes)')
    with open(path, 'rb') as stream:
        raw = stream.read(size)
    try:
        text = decompress(raw)
    except Exception as exc:
        raise SchemaError(f'not a zstd frame: {exc}') from None
    lines = text.decode('utf-8', errors='replace').splitlines()
    sid = os.path.basename(os.path.dirname(os.path.abspath(path)))
    model = UNKNOWN
    agg, hours, minutes = {}, {}, {}
    last_ts = None
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            stats.bump('invalid_json')
            continue
        if not isinstance(row, dict):
            continue
        kind = row.get('type')
        data = row.get('data')
        if isinstance(data, dict) and kind == 'assistant/message':
            u = data.get('usage')
            if not isinstance(u, dict):
                continue
            i, o, cr, cw = _ints((u.get('inputTokens'), u.get('outputTokens'),
                                  u.get('cacheReadTokens'),
                                  u.get('cacheWriteTokens')))
            if min(i, o, cr, cw) < 0:
                stats.bump('negative_counters')
                i, o, cr, cw = (max(0, n) for n in (i, o, cr, cw))
            total = i + o + cr + cw
            if not total:
                continue
            if u.get('totalTokens') not in (None, total):
                stats.bump('total_mismatch')
            stamp = row.get('time')
            try:
                epoch = float(stamp) / 1000.0
                minute = minute_of(stamp, ms=True)
                day = minute[:10]
            except (ValueError, TypeError, OverflowError):
                stats.bump('invalid_timestamp')
                continue
            key = (sid, model, day)
            values = agg.setdefault(key, [0] * 7)
            for index, amount in enumerate((i, o, cr, cw, 0, total, 1)):
                values[index] += amount
            for buckets, bucket in ((hours, minute[:13]), (minutes, minute)):
                pair = buckets.setdefault(bucket, [0, 0])
                pair[0] += total
                pair[1] += 1
            stats.rows += 1
            last_ts = max(last_ts or epoch, epoch)
        elif kind == 'session':
            value = row.get('id')
            if isinstance(value, str) and value:
                sid = value
        elif isinstance(data, dict) and kind == 'model/selection':
            value = data.get('model')
            if isinstance(value, str) and value:
                model = value
        elif isinstance(data, dict) and kind == 'request/header':
            config = data.get('header', {}).get('config')
            if isinstance(config, dict):
                value = config.get('model')
                if isinstance(value, str) and value:
                    model = value
    if not lines:
        raise SchemaError('no JSONL records in session frame')
    cache.replace_usage('deepseek', path, agg, hours=hours, last_ts=last_ts,
                        minutes=minutes)
    return stats
