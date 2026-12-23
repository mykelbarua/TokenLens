#!/usr/bin/env python3
"""Probe 4: hermes sessions vs session_model_usage reconciliation. Read-only."""
import sqlite3
import sys

con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=2.0)
con.execute("PRAGMA busy_timeout = 2000")


def q(title, sql, params=()):
    print(f"\n--- {title} ---")
    try:
        for row in con.execute(sql, params):
            print("  " + " | ".join(repr(v) for v in row))
    except sqlite3.Error as e:
        print(f"  ERR: {e}")


q("cache_write > input anywhere? (proves input excludes cache_write)",
  "SELECT COUNT(*) FROM sessions WHERE cache_write_tokens > input_tokens")

q("duplicate (session,model) groups: top 5 by count", """
  SELECT session_id, model, COUNT(*) c FROM session_model_usage
  GROUP BY session_id, model HAVING c > 1 ORDER BY c DESC LIMIT 5""")

q("one duplicate group in full (rows side by side)", """
  SELECT session_id, model, input_tokens, output_tokens, cache_read_tokens,
         cache_write_tokens, reasoning_tokens, api_call_count, first_seen, last_seen
  FROM session_model_usage
  WHERE session_id = (SELECT session_id FROM session_model_usage
                      GROUP BY session_id, model HAVING COUNT(*) > 1 LIMIT 1)
  ORDER BY model, first_seen LIMIT 12""")

q("mismatch direction (sessions vs sum model_usage), input counter", """
  SELECT SUM(CASE WHEN COALESCE(s.input_tokens,0) > u.i THEN 1 ELSE 0 END) sess_bigger,
         SUM(CASE WHEN COALESCE(s.input_tokens,0) < u.i THEN 1 ELSE 0 END) sess_smaller,
         COUNT(*) total_joined
  FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i FROM session_model_usage GROUP BY session_id) u
    ON u.session_id = s.id
  WHERE COALESCE(s.input_tokens,0) <> u.i""")

q("mismatches among sessions WITHOUT duplicate (session,model) rows", """
  SELECT COUNT(*) FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i, SUM(output_tokens) o,
               SUM(cache_read_tokens) cr, SUM(cache_write_tokens) cw,
               SUM(reasoning_tokens) r
        FROM session_model_usage GROUP BY session_id) u ON u.session_id = s.id
  WHERE (COALESCE(s.input_tokens,0) <> u.i OR COALESCE(s.output_tokens,0) <> u.o
         OR COALESCE(s.cache_read_tokens,0) <> u.cr
         OR COALESCE(s.cache_write_tokens,0) <> u.cw
         OR COALESCE(s.reasoning_tokens,0) <> u.r)
    AND NOT EXISTS (SELECT 1 FROM session_model_usage d
                    WHERE d.session_id = s.id
                    GROUP BY d.model HAVING COUNT(*) > 1)""")

q("example mismatch rows (no dups): sessions vs sums", """
  SELECT s.id, s.input_tokens, u.i, s.output_tokens, u.o, s.cache_read_tokens, u.cr
  FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i, SUM(output_tokens) o,
               SUM(cache_read_tokens) cr
        FROM session_model_usage GROUP BY session_id) u ON u.session_id = s.id
  WHERE (COALESCE(s.input_tokens,0) <> u.i OR COALESCE(s.output_tokens,0) <> u.o
         OR COALESCE(s.cache_read_tokens,0) <> u.cr)
    AND NOT EXISTS (SELECT 1 FROM session_model_usage d
                    WHERE d.session_id = s.id
                    GROUP BY d.model HAVING COUNT(*) > 1)
  ORDER BY s.last_activity_at DESC LIMIT 5""")

q("do duplicate-group sessions explain ALL mismatches?", """
  SELECT COUNT(*) FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i, SUM(output_tokens) o
        FROM session_model_usage GROUP BY session_id) u ON u.session_id = s.id
  WHERE (COALESCE(s.input_tokens,0) <> u.i OR COALESCE(s.output_tokens,0) <> u.o)
    AND EXISTS (SELECT 1 FROM session_model_usage d
                WHERE d.session_id = s.id
                GROUP BY d.model HAVING COUNT(*) > 1)""")

q("total tokens: sessions table vs model_usage table (all sessions)", """
  SELECT (SELECT SUM(input_tokens) FROM sessions),
         (SELECT SUM(input_tokens) FROM session_model_usage),
         (SELECT SUM(output_tokens) FROM sessions),
         (SELECT SUM(output_tokens) FROM session_model_usage)""")
