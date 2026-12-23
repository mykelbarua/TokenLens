#!/usr/bin/env python3
"""Probe 3: decisive accounting proofs. Read-only. Token columns/ids only."""
import sqlite3
import sys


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

print("=" * 70)
print("HERMES integrity")
print("=" * 70)
q(H, "orphan session_model_usage rows (no sessions row)", """
  SELECT COUNT(*) FROM session_model_usage u
  LEFT JOIN sessions s ON s.id = u.session_id WHERE s.id IS NULL""")
q(H, "sessions with tokens but NO model_usage rows", """
  SELECT COUNT(*) FROM sessions s
  WHERE COALESCE(s.input_tokens,0) + COALESCE(s.output_tokens,0) > 0
    AND NOT EXISTS (SELECT 1 FROM session_model_usage u WHERE u.session_id = s.id)""")
q(H, "sessions != sum(model_usage) mismatch count (5 counters)", """
  SELECT COUNT(*) FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i, SUM(output_tokens) o,
               SUM(cache_read_tokens) cr, SUM(cache_write_tokens) cw,
               SUM(reasoning_tokens) r
        FROM session_model_usage GROUP BY session_id) u ON u.session_id = s.id
  WHERE COALESCE(s.input_tokens,0) <> u.i OR COALESCE(s.output_tokens,0) <> u.o
     OR COALESCE(s.cache_read_tokens,0) <> u.cr
     OR COALESCE(s.cache_write_tokens,0) <> u.cw
     OR COALESCE(s.reasoning_tokens,0) <> u.r""")
q(H, "duplicate (session_id, model) rows in model_usage", """
  SELECT COUNT(*) FROM (SELECT session_id, model FROM session_model_usage
                        GROUP BY session_id, model HAVING COUNT(*) > 1)""")
q(H, "NULL token counters in model_usage", """
  SELECT SUM(input_tokens IS NULL), SUM(output_tokens IS NULL),
         SUM(cache_read_tokens IS NULL), SUM(cache_write_tokens IS NULL),
         SUM(reasoning_tokens IS NULL), COUNT(*)
  FROM session_model_usage""")
q(H, "NULL model in model_usage", "SELECT COUNT(*) FROM session_model_usage WHERE model IS NULL OR model = ''")
q(H, "live sessions (ended_at NULL)", "SELECT COUNT(*) FROM sessions WHERE ended_at IS NULL")
q(H, "distinct models in model_usage", """
  SELECT model, COUNT(*), SUM(cache_read_tokens), SUM(cache_write_tokens)
  FROM session_model_usage GROUP BY model ORDER BY 2 DESC LIMIT 12""")

print()
print("=" * 70)
print("ZCODE cache-inclusion proof")
print("=" * 70)
q(Z, "rows with cache_read > 0", "SELECT COUNT(*) FROM model_usage WHERE cache_read_input_tokens > 0")
q(Z, "cache_read>0 AND provider_total == input+output (GROSS input)", """
  SELECT COUNT(*) FROM model_usage
  WHERE cache_read_input_tokens > 0
    AND provider_total_tokens = input_tokens + output_tokens""")
q(Z, "cache_read>0 AND provider_total == input+output+cache_read (NET input)", """
  SELECT COUNT(*) FROM model_usage
  WHERE cache_read_input_tokens > 0
    AND provider_total_tokens = input_tokens + output_tokens + cache_read_input_tokens""")
q(Z, "cache_read>0 AND provider_total == input+output+reasoning", """
  SELECT COUNT(*) FROM model_usage
  WHERE cache_read_input_tokens > 0
    AND provider_total_tokens = input_tokens + output_tokens + reasoning_tokens""")
q(Z, "reasoning>0 rows: provider_total == input+output?", """
  SELECT COUNT(*),
         SUM(CASE WHEN provider_total_tokens = input_tokens + output_tokens THEN 1 ELSE 0 END)
  FROM model_usage WHERE reasoning_tokens > 0""")
q(Z, "models with cache reads", """
  SELECT model_id, COUNT(*), SUM(cache_read_input_tokens), SUM(input_tokens)
  FROM model_usage WHERE cache_read_input_tokens > 0 GROUP BY model_id ORDER BY 2 DESC LIMIT 8""")
q(Z, "example gross rows (cache_read>0, totals)", """
  SELECT input_tokens, output_tokens, reasoning_tokens, cache_read_input_tokens,
         provider_total_tokens, model_id
  FROM model_usage WHERE cache_read_input_tokens > 0
  ORDER BY completed_at DESC LIMIT 5""")
q(Z, "NULL token counters in model_usage", """
  SELECT SUM(input_tokens IS NULL), SUM(output_tokens IS NULL),
         SUM(reasoning_tokens IS NULL), SUM(cache_creation_input_tokens IS NULL),
         SUM(cache_read_input_tokens IS NULL), COUNT(*)
  FROM model_usage""")

print()
print("=" * 70)
print("OPENCODE relationships")
print("=" * 70)
q(O, "rows where tokens_reasoning > tokens_input", "SELECT COUNT(*) FROM session_v2 WHERE tokens_reasoning > tokens_input")
q(O, "rows where tokens_reasoning > tokens_output + tokens_input", """
  SELECT COUNT(*) FROM session_v2
  WHERE tokens_reasoning > tokens_output + tokens_input""")
q(O, "NULL token counters", """
  SELECT SUM(tokens_input IS NULL), SUM(tokens_output IS NULL),
         SUM(tokens_reasoning IS NULL), SUM(tokens_cache_read IS NULL),
         SUM(tokens_cache_write IS NULL), COUNT(*)
  FROM session_v2""")
q(O, "NULL model", "SELECT COUNT(*) FROM session_v2 WHERE model IS NULL OR model = ''")
q(O, "rows with cache_write > 0 (detail)", """
  SELECT id, tokens_input, tokens_cache_write, tokens_cache_read,
         json_extract(model,'$.id')
  FROM session_v2 WHERE tokens_cache_write > 0 ORDER BY time_updated DESC LIMIT 5""")

print()
print("=" * 70)
print("OPENCODE old db: session table schema")
print("=" * 70)
q(OLD, "columns of session", "PRAGMA table_info(session)")
q(OLD, "NULL token counters in old session", """
  SELECT SUM(tokens_input IS NULL), SUM(tokens_output IS NULL),
         SUM(tokens_reasoning IS NULL), SUM(tokens_cache_read IS NULL),
         SUM(tokens_cache_write IS NULL), COUNT(*)
  FROM session""")
