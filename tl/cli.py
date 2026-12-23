"""TokenLens CLI: doctor · scan · today · sessions · status. Plain output, result first."""
import argparse
import html
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta

from . import chart, discover
from .cache import Cache
from .icons import AGENT_EMOJI_FALLBACK, AGENT_ICONS
from .collectors import (SchemaError, check_schema, scan_hermes,
                         scan_opencode, scan_zcode)
from .db import file_state

MARKS = {"scanned": "ok  ", "skipped": "skip", "missing": "MISS",
         "schema-error": "ERR ", "busy": "BUSY"}

# Path of the CLI entry script (for Argos "run scan" menu action).
SCAN_CMD = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tokenlens")

STALE_AFTER_S = 24 * 3600  # a cache older than this is marked stale too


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


def _source_states(cache):
    """Per discovered source: (agent, path, state, registry_row).

    State is decided by os.stat fingerprint comparison ONLY — no agent
    database is ever opened here (status must stay cache-only).
    """
    out = []
    for agent, path in discover.all_sources():
        row = cache.source_state(agent, path)
        try:
            mtime, size = file_state(path)
        except OSError:
            out.append((agent, path, "missing", None))
            continue
        if row is None:
            state = "never scanned"
        elif row[4] != "ok":
            state = f"scan {row[4]}"
        elif (row[0], row[1]) != (mtime, size):
            state = "changed"
        else:
            state = "fresh"
        out.append((agent, path, state, row))
    return out


def _staleness(cache):
    return [(a, p, s) for a, p, s, _ in _source_states(cache) if s != "fresh"]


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
            print(f"{agent:<10} {a[2]:>13,} · {_sess(a[1])}")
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


# --- status (cache-only bar feed) ----------------------------------------------
def _human(n):
    """Compact number for the panel button: 270713318 -> '270.7M'."""
    n = int(n)
    if n >= 1_000_000_000:
        return f"{n / 1e9:.1f}B"
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}M"
    if n >= 1_000:
        return f"{n / 1e3:.1f}k"
    return str(n)


def _age_s(ts):
    return max(0.0, time.time() - ts) if ts else None


def _age_text(ts):
    s = _age_s(ts)
    if s is None:
        return "never"
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{s / 60:.0f}m ago"
    if s < 86400:
        return f"{s / 3600:.1f}h ago"
    return f"{s / 86400:.1f}d ago"


def _clean(s):
    """Argos/JSON safety: '|' separates attributes, newlines break lines."""
    return str(s).replace("|", "/").replace("\n", " ").replace("\r", " ")


def _sess(n):
    return f"{n} session" if n == 1 else f"{n} sessions"


def _bar(v, vmax, width=10):
    """Fixed-width bar scaled to the max value; all-empty when vmax == 0.
    Clamped to [0, width] so pathological inputs can't break the column."""
    filled = int(round(width * v / vmax)) if vmax > 0 else 0
    filled = min(width, max(0, filled))
    return "█" * filled + "░" * (width - filled)


def _day_label(day_str):
    return date.fromisoformat(day_str).strftime("%a %d")


def _hhmm(ts):
    return time.strftime("%H:%M", time.localtime(ts)) if ts else "--:--"


def _days_note(days):
    """Honest label when an agent has <30 days of data in the window."""
    return "" if days >= 30 else \
        f" ({days} day{'s' if days != 1 else ''} of data)"


def _agent_prefix(agent):
    """'--<name>' + Argos image attribute carrying the agent's real logo as
    a base64 PNG constant (tl/icons.py — generated from logos found on this
    PC; never read from disk at runtime). Agents without a logo constant
    get their colored-dot emoji fallback beside the name instead."""
    b64 = AGENT_ICONS.get(agent)
    if b64:
        return f"--{_clean(agent)}", f" | image='{b64}'"
    emoji = AGENT_EMOJI_FALLBACK.get(agent)
    if emoji:
        return f"--{emoji} {_clean(agent)}", ""
    return f"--{_clean(agent)}", ""


# --- panel typography / feature-pack math -------------------------------------
GREEN, RED, DIM, ACCENT = "#9ece6a", "#f7768e", "#565f89", "#7aa2f7"
AGENT_COLORS = {"hermes": "#7aa2f7", "zcode": "#e0af68",
                "opencode": "#9ece6a"}
# Per-agent accounting (FINDINGS.md) — shown honestly in Breakdown footers.
FORMULA_NOTES = {
    "hermes": "input net of cache · reasoning ⊆ output (not added)",
    "zcode": "input net of cache_read · reasoning ⊆ output (not added)",
    "opencode": "counters independent · reasoning ADDED to total",
}


def _esc(s):
    """Pango markup escaping — useMarkup is ON, so & < > must be entities
    or a model name like 'A<B&Co' breaks the whole dropdown line."""
    return html.escape(str(s), quote=False)


def _span(text, color=None, size=None, weight=None, font=None):
    attrs = ""
    if color:
        attrs += f' color="{color}"'
    if size:
        attrs += f' size="{size}"'
    if weight:
        attrs += f' weight="{weight}"'
    if font:
        attrs += f' font_family="{font}"'
    return f"<span{attrs}>{text}</span>" if attrs else text


def _spark(totals):
    """▁▂▃▄▅▆▇█ sparkline over a chronological list, scaled to its max."""
    chars = "▁▂▃▄▅▆▇█"
    vmax = max(totals) if totals else 0
    if vmax <= 0:
        return chars[0] * len(totals)
    return "".join(chars[min(7, 8 * v // vmax)] if v > 0 else chars[0]
                   for v in totals)


def burn_and_projection(cur_hour_total, prev_hour_total, elapsed_min,
                        today_total):
    """(rate/h, last-60-min, 24h projection) from hour buckets — honest
    approximation: the running hour is extrapolated at its current pace;
    zero pace falls back to the previous hour."""
    em = max(0.0, min(60.0, float(elapsed_min)))
    if em > 0 and cur_hour_total > 0:
        rate = cur_hour_total / em * 60.0
    elif prev_hour_total > 0:
        rate = float(prev_hour_total)
    else:
        rate = 0.0
    last60 = (prev_hour_total * (60.0 - em) / 60.0 + cur_hour_total
              if em > 0 else float(prev_hour_total))
    remaining_h = max(0.0, 24.0 - em / 60.0)
    proj = today_total + rate * remaining_h
    return rate, last60, proj


def streak_gt(pairs, threshold, today_d):
    """Consecutive days with total > threshold, ending today — or ending
    yesterday when today hasn't crossed the line yet. pairs: [(day, total)]
    chronological; a missing day breaks the streak."""
    by = dict(pairs)
    d = today_d
    if by.get(d.strftime("%Y-%m-%d"), 0) <= threshold:
        d -= timedelta(days=1)
    n = 0
    while by.get(d.strftime("%Y-%m-%d"), 0) > threshold:
        n += 1
        d -= timedelta(days=1)
    return n


def week_compare(pairs, today_d):
    """(this_week_total, last_week_total, pct_delta|None) — Mon-based."""
    by = dict(pairs)
    monday = today_d - timedelta(days=today_d.weekday())
    this = sum(by.get((monday + timedelta(days=i)).strftime("%Y-%m-%d"), 0)
               for i in range(7))
    last_mon = monday - timedelta(days=7)
    last = sum(by.get((last_mon + timedelta(days=i)).strftime("%Y-%m-%d"), 0)
               for i in range(7))
    pct = (this - last) / last * 100.0 if last > 0 else None
    return this, last, pct


def milestone(cur, step):
    """(next_round_target, progress_pct) for a round-number milestone."""
    target = (int(cur) // step + 1) * step
    return target, (cur / target * 100.0) if target else 0.0


def provider_split(model_rows):
    """[(provider, total)] guessed from the 'provider/model' name prefix —
    always labeled a guess in the UI. model_rows: [(model, sessions, total)]"""
    agg = {}
    for model, _s, total in model_rows:
        prov = model.split("/", 1)[0] if "/" in model else "(direct)"
        agg[prov] = agg.get(prov, 0) + total
    return sorted(agg.items(), key=lambda kv: -kv[1])


def cmd_status(args):
    """Cache-only status for top-bar extensions. Never opens an agent DB,
    never scans. Every total is a SQLite SUM/GROUP BY aggregate — rows are
    never fetched and looped over in Python."""
    t0 = time.monotonic()
    cache = Cache(cache_path())
    today_d = date.today()
    day = today_d.strftime("%Y-%m-%d")
    yday = (today_d - timedelta(days=1)).strftime("%Y-%m-%d")
    start7 = (today_d - timedelta(days=6)).strftime("%Y-%m-%d")
    start30 = (today_d - timedelta(days=29)).strftime("%Y-%m-%d")

    summary = cache.day_summary(day)
    w_yday = cache.window_totals(yday, yday)
    w_7 = cache.window_totals(start7, day)
    w_30 = cache.window_totals(start30, day)
    daily7 = dict(cache.daily_totals(start7, day))
    daily30 = dict(cache.daily_totals(start30, day))
    ag7 = cache.agent_window_totals(start7, day)
    ag30 = cache.agent_window_totals(start30, day)
    hist = {r[0]: r for r in cache.history()}
    days7 = [(today_d - timedelta(days=i)).strftime("%Y-%m-%d")
             for i in range(0, 7)]             # newest first (Argos shape)
    days30 = [(today_d - timedelta(days=i)).strftime("%Y-%m-%d")
              for i in range(0, 30)]

    states = _source_states(cache)
    last_scan = cache.last_scan_at()
    age = _age_s(last_scan)

    stale_reasons = [f"{a}:{_short(p)} {s}" for a, p, s, _ in states
                     if s != "fresh"]
    if last_scan is None:
        stale_reasons = stale_reasons or ["cache never scanned"]
    elif age > STALE_AFTER_S:
        stale_reasons.append(f"last scan {_age_text(last_scan)}")
    stale = bool(stale_reasons)

    today_agents = {r[0]: r for r in summary["agents"]}
    agent_names = sorted({a for a, _, _, _ in states} | set(today_agents))
    models_by_agent = {}
    for agent, model, nsess, i, o, cr, cw, r, tot in summary["models"]:
        models_by_agent.setdefault(agent, []).append(
            {"model": model, "sessions": nsess, "input": i, "output": o,
             "cache_read": cr, "cache_write": cw, "reasoning": r,
             "total": tot})

    # --- feature pack (every number from cache SQL) ------------------------
    lt = time.localtime()
    cur_h = lt.tm_hour
    elapsed_min = lt.tm_min + lt.tm_sec / 60.0
    hours_today = dict(cache.hour_totals(f"{day}T00", f"{day}T23"))
    hours_yday = dict(cache.hour_totals(f"{yday}T00", f"{yday}T23"))
    prev_key = (f"{day}T{cur_h - 1:02d}" if cur_h > 0 else f"{yday}T23")
    prev_rows = cache.hour_totals(prev_key, prev_key)
    cur_hour_total = hours_today.get(f"{day}T{cur_h:02d}", 0)
    prev_hour_total = prev_rows[0][1] if prev_rows else 0
    rate_h, last60, proj = burn_and_projection(
        cur_hour_total, prev_hour_total, elapsed_min, summary["total"])
    activity = cache.agent_activity()
    counters_today = cache.agent_window_counters(day, day)
    counters7 = cache.agent_window_counters(start7, day)
    counters30 = cache.agent_window_counters(start30, day)
    top_model_today = cache.top_models(day, day, 1)
    top_model_7 = cache.top_models(start7, day, 1)
    top_model_30 = cache.top_models(start30, day, 1)
    biggest = cache.biggest_session(day, day)
    record = cache.record_day()
    daily_all = cache.daily_totals_all()
    best_hr = cache.best_hour()
    streak = streak_gt(daily_all, 100_000_000, today_d)
    w_this, w_last, w_pct = week_compare(daily_all, today_d)
    month_total = cache.window_totals(day[:8] + "01", day)[0]
    m_today, m_today_pct = milestone(summary["total"], 50_000_000)
    m_month, m_month_pct = milestone(month_total, 1_000_000_000)
    models30 = cache.top_models(start30, day, 500)
    prov30 = provider_split(models30)
    copy_cmd = shutil.which("wl-copy") or shutil.which("xclip")

    # header chart + stacked breakdown bar — PNGs cached by data hash so
    # pixels regenerate only when the numbers change (all inside the
    # <100 ms budget; failures fall back to text-only rendering).
    chart_b64 = stacked_b64 = chart_cached = None
    try:
        chrono30 = list(reversed(days30))            # chronological
        chart_key = "|".join(chrono30) + f"|{summary['total']}"
        chart_b64, chart_cached = chart.cached_png(
            "chart30", chart_key,
            lambda: chart.render_daily_chart(
                chrono30, [daily30.get(d, 0) for d in chrono30], day))
        segs = [(name, sum(c[idx] for c in counters_today),
                 chart.SEGMENT_COLORS[name])
                for name, idx in (("input", 1), ("cache_read", 3),
                                  ("cache_write", 4), ("output", 2))]
        stacked_b64, _ = chart.cached_png(
            "stacked", repr(segs[:2]),
            lambda: chart.render_stacked(segs))
    except Exception:
        chart_b64 = stacked_b64 = None
    elapsed_ms = (time.monotonic() - t0) * 1000.0

    if args.json:
        payload = {
            "ok": True,
            "today": day,
            "generated_at": datetime.now().astimezone().isoformat(
                timespec="seconds"),
            "total": summary["total"],
            "sessions": summary["sessions"],
            "windows": {
                "today": {"start": day, "total": summary["total"],
                          "sessions": summary["sessions"]},
                "yesterday": {"start": yday, "total": w_yday[0],
                              "sessions": w_yday[1]},
                "days7": {"start": start7, "total": w_7[0],
                          "sessions": w_7[1]},
                "days30": {"start": start30, "total": w_30[0],
                           "sessions": w_30[1]},
            },
            "daily7": [{"day": d, "total": daily7.get(d, 0)}
                       for d in reversed(days7)],       # chronological
            "daily30": [{"day": d, "total": daily30.get(d, 0)}
                        for d in reversed(days30)],
            "agents7": [{"agent": a, "sessions": n, "total": t, "days": dy}
                        for a, n, t, dy in ag7],
            "agents30": [{"agent": a, "sessions": n, "total": t, "days": dy}
                         for a, n, t, dy in ag30],
            "history": {a: {"earliest": r[1], "latest": r[2], "days": r[3]}
                        for a, r in hist.items()},
            "icons": {name: name in AGENT_ICONS for name in agent_names},
            "burn": {"cur_hour": cur_hour_total, "prev_hour": prev_hour_total,
                     "rate_per_h": round(rate_h), "last60": round(last60)},
            "projection_today": round(proj),
            "hourly_today": [{"hour": f"{h:02d}:00",
                              "total": hours_today.get(f"{day}T{h:02d}", 0)}
                             for h in range(24)],
            "activity": {a: {"last_ts":
                             datetime.fromtimestamp(ts).astimezone()
                             .isoformat(timespec="seconds"),
                             "active_10m": (time.time() - ts) <= 600}
                         for a, ts in activity.items()},
            "records": {
                "record_day": {"day": record[0], "total": record[1]}
                if record else None,
                "best_hour": {"hour": best_hr[0], "total": best_hr[1]}
                if best_hr else None,
                "streak_days_gt100m": streak,
                "week_this": w_this, "week_last": w_last,
                "week_pct": round(w_pct, 1) if w_pct is not None else None,
                "biggest_session_today": {
                    "agent": biggest[0], "session_id": biggest[1],
                    "model": biggest[2], "total": biggest[3]}
                if biggest else None,
                "top_model_today": ({"model": top_model_today[0][0],
                                     "total": top_model_today[0][2]}
                                    if top_model_today else None),
                "top_model_7d": ({"model": top_model_7[0][0],
                                  "total": top_model_7[0][2]}
                                 if top_model_7 else None),
                "top_model_30d": ({"model": top_model_30[0][0],
                                   "total": top_model_30[0][2]}
                                  if top_model_30 else None),
                "milestones": {
                    "today_next": m_today,
                    "today_pct": round(m_today_pct, 1),
                    "month_total": month_total,
                    "month_next": m_month,
                    "month_pct": round(m_month_pct, 1)},
                "providers30_guess": [{"provider": p, "total": t}
                                      for p, t in prov30]},
            "breakdown": {
                "today": [{"agent": a, "input": i, "output": o,
                           "cache_read": cr, "cache_write": cw,
                           "reasoning": r, "total": t}
                          for a, i, o, cr, cw, r, t in counters_today],
                "7d": [{"agent": a, "input": i, "output": o,
                        "cache_read": cr, "cache_write": cw,
                        "reasoning": r, "total": t}
                       for a, i, o, cr, cw, r, t in counters7],
                "30d": [{"agent": a, "input": i, "output": o,
                         "cache_read": cr, "cache_write": cw,
                         "reasoning": r, "total": t}
                        for a, i, o, cr, cw, r, t in counters30]},
            "chart_cached": chart_cached if chart_b64 else None,
            "agents": [
                {"agent": name,
                 "total": today_agents[name][2] if name in today_agents else 0,
                 "sessions": (today_agents[name][1]
                              if name in today_agents else 0),
                 "models": models_by_agent.get(name, [])}
                for name in agent_names],
            "last_scan": (datetime.fromtimestamp(last_scan).astimezone()
                          .isoformat(timespec="seconds")
                          if last_scan else None),
            "last_scan_age_s": round(age, 1) if age is not None else None,
            "stale": stale,
            "stale_reasons": stale_reasons,
            "sources": [{"agent": a, "path": p, "state": s,
                         "scanned_at": row[2] if row else None,
                         "rows_seen": row[3] if row else None,
                         "scan_status": row[4] if row else None}
                        for a, p, s, row in states],
            "elapsed_ms": round(elapsed_ms, 2),
        }
        print(json.dumps(payload, indent=2))
        cache.close()
        return 0

    if args.argos:
        # Argos (p-e-w/argos) / BitBar plugin format. Button = compact today
        # total only. Dropdown: ADHD-glance first (today big, burn, projection,
        # chart image, sparkline, agent rows) — depth lives in submenus.
        # '--' = level-1 submenu, '----' = level-2 (utilities.js parseLine:
        # menuLevel = leadingDashes / 2). Pango markup is ON by default, so
        # every dynamic string goes through _esc(); everything right of the
        # first '|' is the attribute region → attributes stay LAST on a line.
        # 'unescape=false' disables whitespace-compression so columns align.
        # Stale: amber button + red STALE item. Zero-agent lines hidden.
        def img_attr(agent):
            b64 = AGENT_ICONS.get(agent)
            return f" | image='{b64}'" if b64 else ""

        button = _human(summary["total"])
        if stale:
            button += " | color=#e5a50a"
        print(button)
        print("---")
        print(_span("TODAY", color=DIM, size="8192") + " | unescape=false")
        big = _span(_human(summary["total"]), size="16384", weight="bold")
        y_same = sum(v for h, v in hours_yday.items() if int(h[11:]) <= cur_h)
        if y_same > 0:
            d = (summary["total"] - y_same) / y_same * 100.0
            big += (" " + _span(
                f"{'▲' if d >= 0 else '▼'} {abs(d):.0f}% vs yday",
                color=GREEN if d >= 0 else RED, size="8192"))
        print(big + " | unescape=false")
        if hours_today or prev_hour_total or cur_hour_total:
            print(f"{_span('BURN', color=DIM, size='8192')} "
                  f"{_span(_human(rate_h) + '/h', weight='bold')} · "
                  f"this hr {_human(cur_hour_total)} · last hr "
                  f"{_human(prev_hour_total)} | unescape=false")
            proj_bits = [f"today ~{_span(_human(proj), weight='bold')}"]
            if record:
                if record[1] > summary["total"] and rate_h > 0:
                    need_min = (record[1] - summary["total"]) / rate_h * 60.0
                    eta_ts = time.time() + need_min * 60
                    proj_bits.append(
                        f"{_span('rec ' + _human(record[1]) + ' '
                                 + _day_label(record[0]), color=DIM)}")
                    proj_bits.append(f"beat at {_hhmm(eta_ts)}")
                else:
                    proj_bits.append(
                        _span("record beaten ✓", color=GREEN))
            print(f"{_span('PROJ', color=DIM, size='8192')} "
                  + " · ".join(proj_bits) + " | unescape=false")
        if chart_b64:
            print(f"{_span('LAST 30 DAYS', color=DIM, size='8192')}"
                  f" | image='{chart_b64}' imageWidth=320 unescape=false")
        chrono7 = [daily7.get(d, 0) for d in reversed(days7)]
        print(f"{_span('7D', color=DIM, size='8192')} "
              + _span(_spark(chrono7), color=ACCENT, font="monospace")
              + " | unescape=false")
        if stacked_b64:
            print(f"{_span('IN·CACHE·OUT', color=DIM, size='8192')}"
                  f" | image='{stacked_b64}' imageWidth=320 unescape=false")
        # agent rows on the MAIN dropdown: logo + name + active dot + share
        # bar + total (logo first — real files from this PC only).
        tmax = max([a[2] for a in summary["agents"]] + [0]) or 1
        for agent, _nsess, atot in ((r[0], r[1], r[2])
                                    for r in summary["agents"]):
            if atot <= 0:
                continue
            ts = activity.get(agent)
            dot = ""
            if ts is not None:
                active = (time.time() - ts) <= 600
                dot = _span("● ", color=GREEN if active else DIM)
            name = _esc(agent).ljust(9)
            bar = _span(_bar(atot, tmax),
                        color=AGENT_COLORS.get(agent, ACCENT))
            total = _human(atot).rjust(7)
            lead = "" if AGENT_ICONS.get(agent) else \
                AGENT_EMOJI_FALLBACK.get(agent, "•") + " "
            row_txt = _span(name + " " + bar + " " + total,
                            font="monospace")
            print(f"{lead}{dot}{row_txt}{img_attr(agent)} unescape=false")
        print("---")
        def breakdown_section(rows, label):
            grand = sum(c[6] for c in rows)
            if grand <= 0:
                return
            print(f"Breakdown {label}")
            for agent, i, o, cr, cw, r, t in rows:
                if t <= 0:
                    continue
                prefix, attr = _agent_prefix(agent)
                hit = cr / (i + cr) * 100 if (i + cr) > 0 else 0.0
                print(f"{prefix} — {_human(t)} · hit {hit:.0f}%{attr}")
                for label, val, col in (("fresh in", i, "#7aa2f7"),
                                        ("cache rd", cr, "#509e8f"),
                                        ("cache wr", cw, "#9d7cd8"),
                                        ("output", o, "#9ece6a"),
                                        ("reasoning", r, "#565f89")):
                    pct = val / t * 100 if t else 0.0
                    print(f"----{_esc(label):<9} "
                          f"{_span(_bar(pct, 100), color=col)} "
                          f"{_human(val).rjust(7)} {pct:4.0f}%"
                          " | unescape=false font=monospace")
                note = FORMULA_NOTES.get(agent)
                if note:
                    print(f"----{_esc(note)}")
            print(f"----total {_human(grand)} — reasoning never double-"
                  "counted | unescape=false")
        if any(a[2] > 0 for a in summary["agents"]):
            print("Models today")
            for agent, nsess, atot in ((r[0], r[1], r[2])
                                       for r in summary["agents"]):
                if atot <= 0:
                    continue
                prefix, attr = _agent_prefix(agent)
                print(f"{prefix} — {_human(atot)} · {_sess(nsess)}{attr}")
                for m in models_by_agent.get(agent, []):
                    if m["total"] <= 0:
                        continue
                    print(f"----{_esc(m['model'])} — {_human(m['total'])}"
                          f" · {_sess(m['sessions'])}")
        print("Last 7 days")
        vmax7 = max([daily7.get(d, 0) for d in days7] + [0])
        for d in days7:
            v = daily7.get(d, 0)
            print(f"--{_day_label(d)}  {_bar(v, vmax7)}  {_human(v)}"
                  f" | unescape=false font=monospace")
        for agent, nsess, atot, _dy in ag7:
            prefix, attr = _agent_prefix(agent)
            print(f"{prefix} — {_human(atot)} · {_sess(nsess)}{attr}")
        print("Last 30 days")
        vmax30 = max([daily30.get(d, 0) for d in days30] + [0])
        for d in days30:
            v = daily30.get(d, 0)
            print(f"--{_day_label(d)}  {_bar(v, vmax30)}  {_human(v)}"
                  f" | unescape=false font=monospace")
        for agent, nsess, atot, dy in ag30:
            prefix, attr = _agent_prefix(agent)
            # NOTE: the attribute must stay LAST — everything after the
            # first '|' is Argos's attribute region, so the days note has
            # to precede it or it would be swallowed.
            print(f"{prefix} — {_human(atot)} · {_sess(nsess)}"
                  f"{_days_note(dy)}{attr}")
        breakdown_section(counters_today, "today")
        breakdown_section(counters7, "7d")
        breakdown_section(counters30, "30d")
        print("Records")
        if record:
            print(f"--Best day: {_human(record[1])} "
                  f"({_day_label(record[0])} {record[0][:7]})")
        if best_hr:
            print(f"--Best hour: {_human(best_hr[1])} "
                  f"({best_hr[0][5:13].replace('T', ' ')}:00)")
        if streak:
            print(f"--Streak: {streak} day{'s' if streak != 1 else ''} >100M")
        if w_pct is not None:
            print(f"--This week: {_human(w_this)} "
                  + _span(("+" if w_pct >= 0 else "") + f"{w_pct:.0f}%",
                          color=GREEN if w_pct >= 0 else RED)
                  + f" vs last {_human(w_last)} | unescape=false")
        for wl, tm, tot in (("Top model today", top_model_today,
                             summary["total"]),
                            ("Top model 7d", top_model_7, w_7[0]),
                            ("Top model 30d", top_model_30, w_30[0])):
            if tm:
                share = tm[0][2] / tot * 100 if tot else 0
                print(f"--{wl}: {_esc(_trunc(tm[0][0], 26))} "
                      f"{_human(tm[0][2])} ({share:.0f}%)")
        if biggest:
            print(f"--Biggest session today: {_human(biggest[3])} · "
                  f"{_esc(biggest[0])} · {_esc(_trunc(biggest[2], 20))}")
            print("----duration unavailable in cache")
        if summary["total"] > 0:
            print(f"--Today → {_human(m_today)}: {_bar(m_today_pct, 100)} "
                  f"{m_today_pct:.0f}% | unescape=false font=monospace")
        if month_total > 0:
            print(f"--Month → {_human(m_month)}: {_bar(m_month_pct, 100)} "
                  f"{m_month_pct:.0f}% ({_human(month_total)} so far)"
                  " | unescape=false font=monospace")
        if prov30:
            bits = " · ".join(f"{_esc(_trunc(p, 14))} {_human(t)}"
                              for p, t in prov30[:4])
            print(f"--Providers (guess): {bits}")
        vmaxh = max(list(hours_today.values()) + [0])
        if vmaxh > 0:
            print("Today by hour")
            for h in range(24):
                v = hours_today.get(f"{day}T{h:02d}", 0)
                print(f"--{h:02d}:00  {_bar(v, vmaxh)}  {_human(v)}"
                      f" | unescape=false font=monospace")
        if copy_cmd:
            pipe = (f"| {copy_cmd}" if copy_cmd.endswith("wl-copy")
                    else "| xclip -selection clipboard")
            print(f"Copy summary | bash='{SCAN_CMD} status {pipe}'"
                  " terminal=false")
        print("---")
        print(f"Last scan: {_hhmm(last_scan)} ({_age_text(last_scan)})")
        if stale:
            print("STALE: " + "; ".join(_esc(r) for r in stale_reasons)
                  + " | color=red")
        print("Refresh | refresh=true")
        print(f"Scan now | bash='{SCAN_CMD} scan' terminal=false refresh=true")
        cache.close()
        return 0

    # plain terminal output (exact counts)
    print(f"TokenLens status — {day} · cache-only · {elapsed_ms:.1f} ms")
    for label, w in (("Today", (summary["total"], summary["sessions"])),
                     ("Yesterday", w_yday), ("7 days", w_7),
                     ("30 days", w_30)):
        print(f"{label:<13}{w[0]:>15,} · {w[1]:>4} sessions")
    if stale:
        print("  [STALE] " + "; ".join(_clean(r) for r in stale_reasons))
    print("Last 7 days:")
    vmax7 = max([daily7.get(d, 0) for d in days7] + [0])
    for d in reversed(days7):                       # chronological here
        v = daily7.get(d, 0)
        print(f"  {_day_label(d)}  {_bar(v, vmax7)}  {v:>15,}")
    print("Last 30 days:")
    vmax30 = max([daily30.get(d, 0) for d in days30] + [0])
    for d in reversed(days30):
        v = daily30.get(d, 0)
        print(f"  {_day_label(d)}  {_bar(v, vmax30)}  {v:>15,}")
    print("Agents today:")
    for agent, nsess, atot in ((r[0], r[1], r[2]) for r in summary["agents"]):
        if atot <= 0:
            continue
        print(f"  {agent:<12} {atot:>15,} · {nsess:>4} sessions")
        for m in models_by_agent.get(agent, []):
            if m["total"] <= 0:
                continue
            print(f"    {_trunc(m['model'], 30):<30} {m['total']:>15,}"
                  f" · {m['sessions']:>4} sessions")
    print("Agents 7d:")
    for agent, nsess, atot, _dy in ag7:
        print(f"  {agent:<12} {atot:>15,} · {nsess:>4} sessions")
    print("Agents 30d:")
    for agent, nsess, atot, dy in ag30:
        print(f"  {agent:<12} {atot:>15,} · {nsess:>4} sessions"
              f"{_days_note(dy)}")
    if hours_today or prev_hour_total or cur_hour_total:
        print(f"burn: {rate_h:>15,.0f}/h · this hr {cur_hour_total:,}"
              f" · last hr {prev_hour_total:,}")
        print(f"projection today ~{proj:>13,.0f}")
    if record:
        print(f"record day: {record[1]:,} on {record[0]}"
              f" · streak >100M: {streak}d")
        if best_hr:
            print(f"best hour: {best_hr[1]:,} at {best_hr[0]}")
    print("history (cache):")
    for agent in sorted(hist):
        r = hist[agent]
        print(f"  {agent:<12} {r[1]} .. {r[2]}  ({r[3]} days)")
    print(f"  last scan: {_stamp(last_scan) if last_scan else 'never'}"
          f" ({_age_text(last_scan)})")
    if stale:
        print(f"  fix: {SCAN_CMD} scan")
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
    pst = sub.add_parser(
        "status",
        help="cache-only bar feed for top-bar extensions (never scans)")
    g = pst.add_mutually_exclusive_group()
    g.add_argument("--json", action="store_true",
                   help="machine-readable output (includes elapsed_ms)")
    g.add_argument("--argos", action="store_true",
                   help="Argos/BitBar panel format (p-e-w/argos GNOME ext)")
    args = p.parse_args(argv)
    return {"doctor": cmd_doctor, "scan": cmd_scan, "today": cmd_today,
            "sessions": cmd_sessions, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
