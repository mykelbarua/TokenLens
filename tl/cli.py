"""TokenLens CLI: doctor · scan · today · sessions. Plain output, result first."""
import argparse
import os
import re
import sqlite3
import sys
import time

from . import discover
from .cache import Cache
from .collectors import (SchemaError, check_schema, scan_hermes,
                         scan_opencode, scan_zcode)
from .db import file_state

MARKS = {"scanned": "ok  ", "skipped": "skip", "missing": "MISS",
         "schema-error": "ERR ", "busy": "BUSY"}


def cache_path():
    return os.environ.get("TOKENLENS_CACHE") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        ".cache", "tokenlens.db")


def _short(path):
    return path.replace(os.path.expanduser("~"), "~")


def _trunc(s, n):
    s = str(s)
    return s if len(s) <= n else s[:max(0, n - 2)] + ".."


def _stamp(ts, fmt="%Y-%m-%d %H:%M:%S"):
    return time.strftime(fmt, time.localtime(ts)) if ts else "never"


def _staleness(cache):
    out = []
    for agent, path in discover.all_sources():
        row = cache.source_state(agent, path)
        try:
            mtime, size = file_state(path)
        except OSError:
            out.append((agent, path, "missing"))
            continue
        if row is None:
            out.append((agent, path, "never scanned"))
        elif (row[0], row[1]) != (mtime, size):
            out.append((agent, path, "changed"))
    return out


def _scan_one(cache, agent, path, force=False, progress=None):
    """(status, detail). Agent DB read-only; only the cache is written."""
    try:
        mtime, size = file_state(path)
    except OSError as e:
        cache.mark_source(agent, path, None, None, 0, "missing", str(e))
        return "missing", str(e)
    prev = cache.source_state(agent, path)
    if (not force and prev and prev[0] == mtime and prev[1] == size
            and prev[4] == "ok"):
        return "skipped", "unchanged"
    t0 = time.time()
    try:
        if agent == "hermes":
            stats = scan_hermes(cache, path, progress)
        elif agent == "zcode":
            stats = scan_zcode(cache, path, progress)
        elif agent == "opencode":
            stats = scan_opencode(cache, path, progress)
        else:
            raise SchemaError(f"unknown agent {agent}")
    except SchemaError as e:
        cache.mark_source(agent, path, mtime, size, 0, "schema-error", str(e))
        return "schema-error", str(e)
    except sqlite3.Error as e:
        cache.mark_source(agent, path, mtime, size, 0, "busy", str(e))
        return "busy", str(e)
    dt = time.time() - t0
    cache.mark_source(agent, path, mtime, size, stats.rows, "ok", None)
    detail = f"{stats.rows} rows in {dt:.1f}s"
    if stats.notes:
        detail += f" ({stats.notes})"
    if stats.anomalies:
        detail += f" | anomalies: {stats.anomaly_text}"
    return "scanned", detail


# --- commands -----------------------------------------------------------------
def cmd_doctor(args):
    cache = Cache(cache_path())
    sources = discover.all_sources()
    results = []
    for agent, path in sources:
        try:
            ok, detail, counts = check_schema(agent, path)
        except (sqlite3.Error, OSError) as e:
            ok, detail, counts = False, f"open/read error: {e}", {}
        row = cache.source_state(agent, path)
        try:
            mtime, size = file_state(path)
        except OSError:
            mtime, size = None, None
        if row is None:
            cinfo = "cache: never scanned"
        elif (row[0], row[1]) != (mtime, size):
            cinfo = "cache: STALE (source changed since scan)"
        else:
            cinfo = (f"cache: scanned {_stamp(row[2], '%H:%M:%S')}"
                     f" ({row[3]} rows) · fresh")
        results.append((agent, path, ok, detail, counts, cinfo))
    n_ok = sum(1 for r in results if r[2])
    missing = discover.expected_but_missing()

    print(f"TokenLens doctor — {_stamp(time.time())}")
    print(f"RESULT: {len(results)} sources found · {n_ok} schema OK ·"
          f" {len(results) - n_ok} errors · cache: {cache.usage_row_count():,}"
          f" usage rows")
    print()
    for agent, path, ok, detail, counts, cinfo in results:
        extra = " · ".join(f"{k}={v:,}" if isinstance(v, int) else f"{k}={v}"
                           for k, v in counts.items())
        print(f"[{'OK ' if ok else 'ERR'}] {agent:<9} {_short(path)}")
        print(f"       {detail}" + (f" · {extra}" if extra else ""))
        print(f"       {cinfo}")
    if missing:
        print()
        for agent, path, why in missing:
            print(f"[MISS] {agent:<9} {_short(path)} — {why}")
    cache.close()
    return 0 if results and n_ok == len(results) else (1 if results else 2)


def cmd_scan(args):
    cache = Cache(cache_path())
    sources = discover.all_sources()
    if not sources:
        print("no agent databases found — check paths with: tokenlens doctor")
        cache.close()
        return 1
    t0 = time.time()
    progress = None if args.quiet else (lambda m: print(m, flush=True))
    print(f"scanning {len(sources)} source(s)"
          + (" [force]" if args.force else "") + "…")
    counts = {k: 0 for k in MARKS}
    for agent, path in sources:
        status, detail = _scan_one(cache, agent, path, force=args.force,
                                   progress=progress)
        counts[status] = counts.get(status, 0) + 1
        print(f"[{MARKS[status]}] {agent:<9} {_short(path)} — {detail}")
    dt = time.time() - t0
    errs = counts["schema-error"] + counts["busy"] + counts["missing"]
    print(f"scan done in {dt:.1f}s — scanned={counts['scanned']}"
          f" skipped={counts['skipped']}" + (f" errors={errs}" if errs else ""))
    cache.close()
    return 0 if errs == 0 else 2


def cmd_today(args):
    day = args.date or time.strftime("%Y-%m-%d", time.localtime())
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        print(f"bad --date {args.date!r} (want YYYY-MM-DD)")
        return 2
    cache = Cache(cache_path())
    stale = _staleness(cache)
    agents, models, sessions = cache.day_usage(day)
    total = sum(a[2] for a in agents)

    print(f"TokenLens today — {day} (local)")
    ls = cache.last_scan_at()
    if stale:
        bits = ", ".join(f"{a}:{_short(os.path.basename(p))} {w}"
                         for a, p, w in stale)
        print(f"cache: STALE ({bits}) — run: tokenlens scan")
    elif ls:
        print(f"cache: fresh — last scan {_stamp(ls)}")
    else:
        print("cache: empty — run: tokenlens scan")
    print()
    if not agents:
        print(f"no usage recorded for {day}")
        cache.close()
        return 0
    print(f"TOTAL   {total:,} tokens · {sessions} sessions ·"
          f" {len(agents)} agents")
    print()
    cur_agent = None
    for agent, model, nsess, i, o, cr, cw, r, tot in models:
        if agent != cur_agent:
            cur_agent = agent
            a = next(x for x in agents if x[0] == agent)
            print(f"{agent:<10} {a[2]:>13,} · {a[1]} sessions")
        print(f"  {_trunc(model, 26):<26} {tot:>12,} · {nsess:>2} sess ·"
              f" in {i:>11,} · out {o:>10,} · cr {cr:>12,} · cw {cw:>9,}"
              f" · rsn {r:>10,}")
    print()
    print("rsn: subset of out (hermes/zcode) or separate counter"
          " (opencode) — see FINDINGS.md")
    cache.close()
    return 0


def cmd_sessions(args):
    cache = Cache(cache_path())
    rows = cache.top_sessions(args.limit)
    ls = cache.last_scan_at()
    print(f"TokenLens sessions — top {args.limit} by total tokens"
          f" (cache through {_stamp(ls, '%Y-%m-%d %H:%M')})")
    stale = _staleness(cache)
    if stale:
        print("cache: STALE — run: tokenlens scan")
    print()
    if not rows:
        print("no sessions in cache — run: tokenlens scan")
        cache.close()
        return 0
    print(f"{'#':>2}  {'agent':<9} {'session':<18} {'model':<24}"
          f" {'day(s)':<13} {'total':>11} {'in':>10} {'out':>9}"
          f" {'cr':>11} {'cw':>7} {'rsn':>9}")
    for n, (agent, sid, model, d0, d1, i, o, cr, cw, r, tot) in enumerate(
            rows, 1):
        if d0 == d1:
            days = d0
        elif d0[:4] == d1[:4]:
            days = f"{d0[5:]}..{d1[5:]}"
        else:
            days = f"{d0}..{d1}"
        print(f"{n:>2}  {agent:<9} {_trunc(sid, 18):<18}"
              f" {_trunc(model, 24):<24} {days:<13} {tot:>11,}"
              f" {i:>10,} {o:>9,} {cr:>11,} {cw:>7,} {r:>9,}")
    cache.close()
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="tokenlens",
        description="Lean local token accounting for Hermes, OpenCode and"
                    " ZCode. Read-only against agent databases; no network;"
                    " no dollar costs.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor",
                   help="paths found, schema OK/missing, row counts")
    ps = sub.add_parser("scan",
                        help="incremental scan (cache keyed by file mtime/size)")
    ps.add_argument("--force", action="store_true",
                    help="rescan all sources even if unchanged")
    ps.add_argument("--quiet", action="store_true",
                    help="suppress per-5000-row progress lines")
    pt = sub.add_parser("today",
                        help="per-agent and per-model totals for one day")
    pt.add_argument("--date", help="YYYY-MM-DD (default: today, local)")
    psl = sub.add_parser("sessions", help="top sessions by total tokens")
    psl.add_argument("--limit", type=int, default=20)
    args = p.parse_args(argv)
    return {"doctor": cmd_doctor, "scan": cmd_scan, "today": cmd_today,
            "sessions": cmd_sessions}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
