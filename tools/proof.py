#!/usr/bin/env python3
"""TokenLens proof: one finished older session per agent (idle >= 7 days).

TokenLens cache numbers vs direct SQL, side by side. The direct SQL below is
written independently of tl/collectors.py on purpose — that is the point of
the proof. Read-only; token columns/ids/timestamps only, never bodies.

Session choices (from schema probing, all finished and idle):
- hermes:   local-e6dafb7b…  ended 2026-12-16 19:31 (deepseek-v4.1-flash, 56 calls)
- zcode:    sess_73aeec9b…   last request 2026-12-05 (gpt-6.1-sol, 52 requests)
- opencode: ses_dc741ca6…    last update 2026-12-03 (gpt-6.1-sol)
"""
import os
import sqlite3
import subprocess
import sys

HOME = os.path.expanduser("~")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from tl.cache import Cache  # TokenLens side only (reading our cache)

HERMES_DB = os.path.join(HOME, ".hermes", "state.db")
ZCODE_DB = os.path.join(HOME, ".zcode", "cli", "db", "db.sqlite")
OPENCODE_DB = os.path.join(HOME, ".local", "share", "opencode", "opencode.db")

HERMES_SID = "local-e6dafb7bd4bf6e4d6430e3ec39aa2a8c6d0d671cc0ba189467cfe43fb0e3dc4b"
ZCODE_SID = "sess_73aeec9b-baa5-416b-8a61-1e5c45a0580b"
OPENCODE_SID = "ses_dc741ca65ffe1s9I14TGma7gVC"


def ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    con.execute("PRAGMA busy_timeout = 2000")
    return con


def fmt(n):
    return f"{n:,}"


def tokenlens(agent, sid):
    cache = Cache(os.path.join(REPO, ".cache", "tokenlens.db"))
    rows = cache.session_usage(agent, sid)
    cache.close()
    if not rows:
        return None
    t = [sum(r[k] for r in rows) for k in range(2, 8)]  # i,o,cr,cw,rsn,total
    return dict(zip(("input", "output", "cache_read", "cache_write",
                     "reasoning", "total"), t))


def check(line, label, tl_val, sql_val, note=""):
    ok = tl_val == sql_val
    print(f"  {label:<12} {fmt(tl_val):>13} {fmt(sql_val):>13}  "
          f"{'OK' if ok else 'MISMATCH'}" + (f"  ({note})" if note else ""))
    return ok


# --- hermes -------------------------------------------------------------------
def proof_hermes():
    print("=" * 76)
    print(f"HERMES · finished session {HERMES_SID[:24]}… (idle since 2026-12-16)")
    con = ro(HERMES_DB)
    ledger = con.execute(
        "SELECT SUM(input_tokens), SUM(output_tokens), SUM(cache_read_tokens),"
        " SUM(cache_write_tokens), SUM(reasoning_tokens), COUNT(*)"
        " FROM session_model_usage WHERE session_id=?", (HERMES_SID,)).fetchone()
    sess = con.execute(
        "SELECT input_tokens, output_tokens, cache_read_tokens,"
        " cache_write_tokens, reasoning_tokens, model, api_call_count,"
        " datetime(started_at,'unixepoch','localtime'),"
        " datetime(ended_at,'unixepoch','localtime')"
        " FROM sessions WHERE id=?", (HERMES_SID,)).fetchone()
    con.close()
    tl = tokenlens("hermes", HERMES_SID)
    if tl is None or ledger[0] is None or sess is None:
        print("  FAIL: session missing from cache/ledger/sessions")
        return False
    print(f"  ledger rows={ledger[5]} · model={sess[5]} · api_calls={sess[6]}"
          f" · {sess[7]} .. {sess[8]}")
    print(f"  {'counter':<12} {'TokenLens':>13} {'directSQL':>13}   match")
    ok = True
    ok &= check("", "input", tl["input"], ledger[0], "NET of cache (no subtraction)")
    ok &= check("", "output", tl["output"], ledger[1])
    ok &= check("", "cache_read", tl["cache_read"], ledger[2])
    ok &= check("", "cache_write", tl["cache_write"], ledger[3])
    ok &= check("", "reasoning", tl["reasoning"], ledger[4], "subset of output")
    ok &= check("", "total", tl["total"],
                ledger[0] + ledger[1] + ledger[2] + ledger[3])
    sess_row = tuple(sess[:5])
    ledger_row = (ledger[0], ledger[1], ledger[2], ledger[3], ledger[4])
    if sess_row == ledger_row:
        print("  cross-check: independent `sessions` table row agrees exactly")
    else:
        print(f"  cross-check: `sessions` row {sess_row} DIFFERS from ledger"
              f" {ledger_row} (known drift; ledger is source of truth — FINDINGS §1)")
    print(f"  => {'PASS' if ok else 'FAIL'}")
    return bool(ok)


# --- zcode --------------------------------------------------------------------
def proof_zcode():
    print("=" * 76)
    print(f"ZCODE · finished session {ZCODE_SID} (idle since 2026-12-05)")
    con = ro(ZCODE_DB)
    row = con.execute(
        "SELECT SUM(input_tokens), SUM(output_tokens), SUM(reasoning_tokens),"
        " SUM(cache_creation_input_tokens), SUM(cache_read_input_tokens),"
        " COUNT(*), COUNT(DISTINCT model_id),"
        " datetime(MIN(started_at)/1000,'unixepoch','localtime'),"
        " datetime(MAX(completed_at)/1000,'unixepoch','localtime')"
        " FROM model_usage WHERE session_id=?", (ZCODE_SID,)).fetchone()
    con.close()
    tl = tokenlens("zcode", ZCODE_SID)
    if tl is None or row[0] is None:
        print("  FAIL: session missing from cache/ledger")
        return False
    gross_in, out, rsn, cc, cr, reqs, models, t0, t1 = row
    net_in = gross_in - cr
    print(f"  requests={reqs} · models={models} · {t0} .. {t1}")
    print(f"  {'counter':<12} {'TokenLens':>13} {'directSQL':>13}   match")
    ok = True
    print(f"  {'input(net)':<12} {fmt(tl['input']):>13}"
          f" {fmt(net_in):>13}   {'OK' if tl['input'] == net_in else 'MISMATCH'}"
          f"  (gross {fmt(gross_in)} - cache_read {fmt(cr)})")
    ok &= tl["input"] == net_in
    ok &= check("", "output", tl["output"], out)
    ok &= check("", "cache_read", tl["cache_read"], cr)
    ok &= check("", "cache_write", tl["cache_write"], cc)
    ok &= check("", "reasoning", tl["reasoning"], rsn, "subset of output")
    ok &= check("", "total", tl["total"], gross_in + out,
                "net_in + cr + cw + out = gross_in + out")
    print(f"  => {'PASS' if ok else 'FAIL'}")
    return bool(ok)


# --- opencode -------------------------------------------------------------------
def proof_opencode():
    print("=" * 76)
    print(f"OPENCODE · finished session {OPENCODE_SID} (idle since 2026-12-03)")
    con = ro(OPENCODE_DB)
    row = con.execute(
        "SELECT tokens_input, tokens_output, tokens_cache_read,"
        " tokens_cache_write, tokens_reasoning, json_extract(model,'$.id'),"
        " datetime(time_created/1000,'unixepoch','localtime'),"
        " datetime(time_updated/1000,'unixepoch','localtime')"
        " FROM session_v2 WHERE id=?", (OPENCODE_SID,)).fetchone()
    con.close()
    tl = tokenlens("opencode", OPENCODE_SID)
    if tl is None or row is None:
        print("  FAIL: session missing from cache/session_v2")
        return False
    i, o, cr, cw, r, model, t0, t1 = row
    print(f"  model={model} · {t0} .. {t1} · delta-tracked cumulative")
    print(f"  {'counter':<12} {'TokenLens':>13} {'directSQL':>13}   match")
    ok = True
    ok &= check("", "input", tl["input"], i, "NET of cache")
    ok &= check("", "output", tl["output"], o)
    ok &= check("", "cache_read", tl["cache_read"], cr)
    ok &= check("", "cache_write", tl["cache_write"], cw)
    ok &= check("", "reasoning", tl["reasoning"], r, "independent counter")
    ok &= check("", "total", tl["total"], i + o + cr + cw + r, "sum of all five")
    print(f"  => {'PASS' if ok else 'FAIL'}")
    return bool(ok)


def main():
    print("TokenLens proof — finished older sessions: TokenLens vs direct SQL")
    print("refreshing cache first (tokenlens scan --quiet) …")
    r = subprocess.run([os.path.join(REPO, "tokenlens"), "scan", "--quiet"],
                       capture_output=True, text=True)
    print((r.stdout or r.stderr).strip())
    if r.returncode != 0:
        print("scan failed — aborting proof")
        return 2
    print()
    results = {"hermes": proof_hermes(), "zcode": proof_zcode(),
               "opencode": proof_opencode()}
    print("=" * 76)
    for agent, ok in results.items():
        print(f"  {agent:<10} {'PASS' if ok else 'FAIL'}")
    all_ok = all(results.values())
    print("ALL PASS" if all_ok else "FAILURES PRESENT")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
