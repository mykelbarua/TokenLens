#!/usr/bin/env python3
"""Read-only accounting probes for TokenLens FINDINGS verification.

Selects ONLY: ids, timestamps, model names, token columns, status flags.
Never selects body/content/message-text columns.
"""
import sqlite3
import sys


def ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    con.execute("PRAGMA busy_timeout = 2000")
    return con


def show(con, title, sql, params=()):
    print(f"\n--- {title} ---")
    try:
        cur = con.execute(sql, params)
        cols = [d[0] for d in cur.description]
        print("  " + " | ".join(cols))
        for row in cur.fetchall():
            print("  " + " | ".join(repr(v) for v in row))
    except sqlite3.Error as e:
        print(f"  ERR: {e}")


H = ro(sys.argv[1])   # hermes
Z = ro(sys.argv[2])   # zcode
O = ro(sys.argv[3])   # opencode

print("=" * 70)
print("HERMES")
print("=" * 70)
show(H, "finished sessions, token breakdown (3 newest)", """
    SELECT id, model, api_call_count, input_tokens, output_tokens,
           cache_read_tokens, cache_write_tokens, reasoning_tokens,
           started_at, ended_at, last_activity_at
    FROM sessions
    WHERE ended_at IS NOT NULL AND input_tokens > 0
    ORDER BY ended_at DESC LIMIT 3""")
show(H, "sessions with cache reads (is input net or gross?)", """
    SELECT input_tokens, cache_read_tokens, cache_write_tokens,
           reasoning_tokens, output_tokens, api_call_count
    FROM sessions WHERE cache_read_tokens > 0
    ORDER BY last_activity_at DESC LIMIT 5""")
show(H, "timestamp column types", """
    SELECT typeof(started_at), typeof(ended_at), typeof(last_activity_at)
    FROM sessions LIMIT 1""")
show(H, "session_model_usage sample (newest)", """
    SELECT session_id, model, api_call_count, input_tokens, output_tokens,
           cache_read_tokens, cache_write_tokens, reasoning_tokens,
           first_seen, last_seen
    FROM session_model_usage ORDER BY last_seen DESC LIMIT 3""")
show(H, "does sessions == sum(session_model_usage) per session? (3 checks)", """
    SELECT s.id, s.input_tokens AS sess_in, u.in_sum, s.output_tokens AS sess_out, u.out_sum
    FROM sessions s JOIN (
        SELECT session_id, SUM(input_tokens) in_sum, SUM(output_tokens) out_sum
        FROM session_model_usage GROUP BY session_id
    ) u ON u.session_id = s.id
    WHERE s.input_tokens > 0
    ORDER BY s.last_activity_at DESC LIMIT 3""")

print()
print("=" * 70)
print("ZCODE")
print("=" * 70)
show(Z, "model_usage newest rows (relationship of totals)", """
    SELECT id, session_id, model_id, status, started_at, completed_at,
           input_tokens, output_tokens, reasoning_tokens,
           cache_creation_input_tokens, cache_read_input_tokens,
           provider_total_tokens, computed_total_tokens
    FROM model_usage ORDER BY completed_at DESC LIMIT 5""")
show(Z, "arithmetic relationships over all rows", """
    SELECT COUNT(*) n,
      SUM(CASE WHEN provider_total_tokens = input_tokens + output_tokens THEN 1 ELSE 0 END) pt_in_out,
      SUM(CASE WHEN provider_total_tokens = input_tokens + output_tokens + reasoning_tokens THEN 1 ELSE 0 END) pt_in_out_r,
      SUM(CASE WHEN provider_total_tokens = input_tokens + output_tokens + cache_creation_input_tokens + cache_read_input_tokens THEN 1 ELSE 0 END) pt_in_out_cc_cr,
      SUM(CASE WHEN provider_total_tokens = input_tokens + output_tokens + reasoning_tokens + cache_creation_input_tokens + cache_read_input_tokens THEN 1 ELSE 0 END) pt_all,
      SUM(CASE WHEN computed_total_tokens = provider_total_tokens THEN 1 ELSE 0 END) ct_eq_pt,
      SUM(CASE WHEN computed_total_tokens = input_tokens + output_tokens + reasoning_tokens + cache_creation_input_tokens + cache_read_input_tokens THEN 1 ELSE 0 END) ct_all
    FROM model_usage""")
show(Z, "timestamp types", """
    SELECT typeof(started_at), typeof(completed_at) FROM model_usage LIMIT 1""")
show(Z, "model_usage vs turn_usage totals for one session", """
    SELECT m.session_id,
           SUM(m.input_tokens), SUM(m.output_tokens), SUM(m.reasoning_tokens),
           SUM(m.cache_creation_input_tokens), SUM(m.cache_read_input_tokens)
    FROM model_usage m GROUP BY m.session_id
    ORDER BY MAX(m.completed_at) DESC LIMIT 2""")
show(Z, "turn_usage same sessions", """
    SELECT session_id, SUM(input_tokens), SUM(output_tokens), SUM(reasoning_tokens),
           SUM(cache_creation_input_tokens), SUM(cache_read_input_tokens)
    FROM turn_usage GROUP BY session_id
    ORDER BY MAX(completed_at) DESC LIMIT 2""")
show(Z, "status values in model_usage", """
    SELECT status, COUNT(*) FROM model_usage GROUP BY status""")
show(Z, "retry rows: attempt_index distribution", """
    SELECT attempt_index, COUNT(*) FROM model_usage GROUP BY attempt_index""")

print()
print("=" * 70)
print("OPENCODE")
print("=" * 70)
show(O, "session_v2 newest rows", """
    SELECT id, model, agent, tokens_input, tokens_output, tokens_reasoning,
           tokens_cache_read, tokens_cache_write, time_created, time_updated,
           time_archived, time_idle
    FROM session_v2 ORDER BY time_updated DESC LIMIT 3""")
show(O, "sessions with cache reads", """
    SELECT tokens_input, tokens_cache_read, tokens_cache_write,
           tokens_reasoning, tokens_output, model
    FROM session_v2 WHERE tokens_cache_read > 0
    ORDER BY time_updated DESC LIMIT 5""")
show(O, "timestamp types", """
    SELECT typeof(time_created), typeof(time_updated), typeof(time_archived)
    FROM session_v2 LIMIT 1""")
show(O, "archived/finished sessions (proof candidates)", """
    SELECT id, model, tokens_input, tokens_output, tokens_reasoning,
           tokens_cache_read, tokens_cache_write, time_created, time_updated
    FROM session_v2
    WHERE time_archived IS NOT NULL AND tokens_input > 0
    ORDER BY time_updated DESC LIMIT 3""")
print()
print("=" * 70)
print("OPENCODE (old leftover db: ~/.local/share/opencode/opencode-.db)")
print("=" * 70)
OLD = ro(sys.argv[4])
show(OLD, "tables", """
    SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'""")
show(OLD, "session table token columns (if any)", """
    SELECT m.name AS tbl, p.name AS col FROM sqlite_master m
    JOIN pragma_table_info(m.name) p
    WHERE m.type='table' AND (p.name LIKE '%token%' OR p.name LIKE '%usage%')""")
