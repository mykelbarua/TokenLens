#!/usr/bin/env python3
"""Probe 2: subset relationships, status semantics, proof candidates. Read-only.
Token columns, ids, timestamps only — never body content."""
import json
import sqlite3
import sys
import time


def ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    con.execute("PRAGMA busy_timeout = 2000")
    return con


def q(con, title, sql, params=()):
    print(f"\n--- {title} ---")
    try:
        for row in con.execute(sql, params):
            print("  " + " | ".join(repr(v) for v in row))
    except sqlite3.Error as e:
        print(f"  ERR: {e}")


H = ro(sys.argv[1])
Z = ro(sys.argv[2])
O = ro(sys.argv[3])
OLD = ro(sys.argv[4])
cutoff_s = time.time() - 7 * 86400
cutoff_ms = cutoff_s * 1000

print("=" * 70)
print("HERMES relationships")
print("=" * 70)
q(H, "rows where cache_read > input (proves input EXCLUDES cache_read)",
  "SELECT COUNT(*) FROM sessions WHERE cache_read_tokens > input_tokens")
q(H, "cache_write: max and total",
  "SELECT MAX(cache_write_tokens), SUM(cache_write_tokens), COUNT(*) FROM sessions WHERE cache_write_tokens > 0")
q(H, "rows where reasoning > output (0 => reasoning subset of output?)",
  "SELECT COUNT(*) FROM sessions WHERE reasoning_tokens > output_tokens")
q(H, "rows where input < reasoning",
  "SELECT COUNT(*) FROM sessions WHERE input_tokens < reasoning_tokens")
q(H, "proof candidates: finished sessions older than 7d", """
  SELECT id, model, api_call_count, input_tokens, output_tokens,
         cache_read_tokens, cache_write_tokens, reasoning_tokens,
         datetime(started_at,'unixepoch','localtime'),
         datetime(ended_at,'unixepoch','localtime')
  FROM sessions
  WHERE ended_at IS NOT NULL AND started_at < ? AND input_tokens > 0
  ORDER BY started_at DESC LIMIT 5""", (cutoff_s,))
q(H, "epoch sanity: session id date vs started_at (should agree)", """
  SELECT id, datetime(started_at,'unixepoch','localtime') FROM sessions
  WHERE id LIKE '2026%' ORDER BY started_at DESC LIMIT 3""")

print()
print("=" * 70)
print("ZCODE relationships")
print("=" * 70)
q(Z, "rows where cache_read > input (proves input EXCLUDES cache_read)",
  "SELECT COUNT(*) FROM model_usage WHERE cache_read_input_tokens > input_tokens")
q(Z, "rows where reasoning > output",
  "SELECT COUNT(*) FROM model_usage WHERE reasoning_tokens > output_tokens")
q(Z, "rows with cache_creation > 0",
  "SELECT COUNT(*) FROM model_usage WHERE cache_creation_input_tokens > 0")
q(Z, "rows where cache_creation > input",
  "SELECT COUNT(*) FROM model_usage WHERE cache_creation_input_tokens > input_tokens")
q(Z, "global totals: turn_usage vs model_usage (all vs completed-only)", """
  SELECT (SELECT SUM(input_tokens) FROM turn_usage),
         (SELECT SUM(input_tokens) FROM model_usage),
         (SELECT SUM(input_tokens) FROM model_usage WHERE status='completed'),
         (SELECT SUM(output_tokens) FROM turn_usage),
         (SELECT SUM(output_tokens) FROM model_usage),
         (SELECT SUM(output_tokens) FROM model_usage WHERE status='completed')""")
q(Z, "cancelled/error rows: do they carry tokens?", """
  SELECT status, COUNT(*), SUM(input_tokens), SUM(output_tokens)
  FROM model_usage WHERE status != 'completed' GROUP BY status""")
q(Z, "proof candidates: sessions idle > 7d with tokens", """
  SELECT session_id, COUNT(*) reqs,
         SUM(input_tokens), SUM(output_tokens), SUM(reasoning_tokens),
         SUM(cache_read_input_tokens), SUM(cache_creation_input_tokens),
         datetime(MIN(started_at)/1000,'unixepoch','localtime'),
         datetime(MAX(completed_at)/1000,'unixepoch','localtime')
  FROM model_usage
  GROUP BY session_id
  HAVING MAX(completed_at) < ?
  ORDER BY MAX(completed_at) DESC LIMIT 5""", (cutoff_ms,))
q(Z, "models seen", "SELECT model_id, COUNT(*) FROM model_usage GROUP BY model_id ORDER BY 2 DESC LIMIT 10")

print()
print("=" * 70)
print("OPENCODE relationships")
print("=" * 70)
q(O, "rows where tokens_cache_read > tokens_input (proves input EXCLUDES cache_read)",
  "SELECT COUNT(*) FROM session_v2 WHERE tokens_cache_read > tokens_input")
q(O, "rows where tokens_reasoning > tokens_output",
  "SELECT COUNT(*) FROM session_v2 WHERE tokens_reasoning > tokens_output")
q(O, "rows with cache_write > 0",
  "SELECT COUNT(*) FROM session_v2 WHERE tokens_cache_write > 0")
q(O, "rows where time_archived IS NOT NULL",
  "SELECT COUNT(*) FROM session_v2 WHERE time_archived IS NOT NULL")
q(O, "proof candidates: sessions idle > 7d with tokens", """
  SELECT id, json_extract(model,'$.id') AS model,
         tokens_input, tokens_output, tokens_reasoning,
         tokens_cache_read, tokens_cache_write,
         datetime(time_created/1000,'unixepoch','localtime'),
         datetime(time_updated/1000,'unixepoch','localtime')
  FROM session_v2
  WHERE time_updated < ? AND tokens_input > 0
  ORDER BY time_updated DESC LIMIT 5""", (cutoff_ms,))
q(O, "model JSON shapes (distinct id/providerID)", """
  SELECT DISTINCT json_extract(model,'$.id'), json_extract(model,'$.providerID')
  FROM session_v2 LIMIT 20""")

print()
print("=" * 70)
print("OPENCODE old leftover db (opencode-.db)")
print("=" * 70)
q(OLD, "session row count + token totals", """
  SELECT COUNT(*), SUM(tokens_input), SUM(tokens_output), SUM(tokens_cache_read)
  FROM session""")
q(OLD, "sample session ids + dates", """
  SELECT id, datetime(time_created/1000,'unixepoch','localtime'), tokens_input
  FROM session ORDER BY time_created DESC LIMIT 5""")
old_ids = {r[0] for r in OLD.execute("SELECT id FROM session")}
new_ids = {r[0] for r in O.execute("SELECT id FROM session_v2")}
print(f"\n  old db sessions: {len(old_ids)}, new db sessions: {len(new_ids)}, "
      f"overlap: {len(old_ids & new_ids)}")
print(f"  old-only ids sample: {sorted(old_ids - new_ids)[:5]}")
