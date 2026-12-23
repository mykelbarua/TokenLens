#!/usr/bin/env python3
"""Probe 5: hermes flush-lag theory + batch spans. Read-only."""
import sqlite3
import sys
import time

con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=2.0)
con.execute("PRAGMA busy_timeout = 2000")
settled = time.time() - 3600


def q(title, sql, params=()):
    print(f"\n--- {title} ---")
    try:
        for row in con.execute(sql, params):
            print("  " + " | ".join(repr(v) for v in row))
    except sqlite3.Error as e:
        print(f"  ERR: {e}")


q("mismatch count among SETTLED sessions (ended > 1h ago)", """
  SELECT COUNT(*) FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i, SUM(output_tokens) o,
               SUM(cache_read_tokens) cr, SUM(cache_write_tokens) cw,
               SUM(reasoning_tokens) r
        FROM session_model_usage GROUP BY session_id) u ON u.session_id = s.id
  WHERE s.ended_at IS NOT NULL AND s.ended_at < ?
    AND (COALESCE(s.input_tokens,0) <> u.i OR COALESCE(s.output_tokens,0) <> u.o
         OR COALESCE(s.cache_read_tokens,0) <> u.cr
         OR COALESCE(s.cache_write_tokens,0) <> u.cw
         OR COALESCE(s.reasoning_tokens,0) <> u.r)""", (settled,))

q("total gap: settled sessions only (sessions vs ledger)", """
  SELECT SUM(COALESCE(s.input_tokens,0)), SUM(u.i),
         SUM(COALESCE(s.output_tokens,0)), SUM(u.o)
  FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i, SUM(output_tokens) o
        FROM session_model_usage GROUP BY session_id) u ON u.session_id = s.id
  WHERE s.ended_at IS NOT NULL AND s.ended_at < ?""", (settled,))

q("mismatch examples among UNsettled (live/recent) sessions", """
  SELECT s.id, s.ended_at IS NULL AS live,
         datetime(s.last_activity_at,'unixepoch','localtime') last_act,
         s.input_tokens, u.i
  FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i FROM session_model_usage GROUP BY session_id) u
    ON u.session_id = s.id
  WHERE COALESCE(s.input_tokens,0) <> u.i
    AND s.ended_at >= ?
  ORDER BY s.last_activity_at DESC LIMIT 5""", (settled,))

q("ledger batch spans: max/avg (last_seen - first_seen) seconds", """
  SELECT MAX(last_seen - first_seen), AVG(last_seen - first_seen),
         SUM(CASE WHEN last_seen - first_seen > 3600 THEN 1 ELSE 0 END) over_1h
  FROM session_model_usage""")

q("NULL first_seen/last_seen in ledger", """
  SELECT SUM(first_seen IS NULL), SUM(last_seen IS NULL), COUNT(*)
  FROM session_model_usage""")

q("sessions with >1 distinct model in ledger", """
  SELECT COUNT(*) FROM (SELECT session_id FROM session_model_usage
                        GROUP BY session_id HAVING COUNT(DISTINCT model) > 1)""")

q("ledger rows per session: max", "SELECT MAX(c) FROM (SELECT COUNT(*) c FROM session_model_usage GROUP BY session_id)")

q("proof candidate settled: sessions row vs ledger sum (the Dec-16 candidate)", """
  SELECT s.id, s.input_tokens, s.output_tokens, s.cache_read_tokens,
         s.cache_write_tokens, s.reasoning_tokens,
         u.i, u.o, u.cr, u.cw, u.r
  FROM sessions s
  JOIN (SELECT session_id, SUM(input_tokens) i, SUM(output_tokens) o,
               SUM(cache_read_tokens) cr, SUM(cache_write_tokens) cw,
               SUM(reasoning_tokens) r
        FROM session_model_usage GROUP BY session_id) u ON u.session_id = s.id
  WHERE s.id = 'local-e6dafb7bd4bf6e4d6430e3ec39aa2a8c6d0d671cc0ba189467cfe43fb0e3dc4b'""")
