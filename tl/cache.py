"""Our writable cache: source registry, usage rollups, delta state.

This is the ONLY file TokenLens writes. Agent DBs stay read-only.
Canonical counter order everywhere: (input, output, cache_read, cache_write,
reasoning).
"""
import os
import sqlite3
import time

SCHEMA_VERSION = "1"


class Cache:
    def __init__(self, path):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.path = path
        self.con = sqlite3.connect(path, timeout=5.0)
        self.con.execute("PRAGMA journal_mode = WAL")
        self.con.execute("PRAGMA synchronous = NORMAL")
        self._create()

    def _create(self):
        self.con.executescript("""
            CREATE TABLE IF NOT EXISTS meta(
                key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sources(
                agent TEXT NOT NULL, path TEXT NOT NULL,
                mtime REAL, size INTEGER, scanned_at REAL,
                rows_seen INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ok', error TEXT,
                PRIMARY KEY(agent, path));
            CREATE TABLE IF NOT EXISTS usage(
                agent TEXT NOT NULL, source TEXT NOT NULL,
                session_id TEXT NOT NULL, model TEXT NOT NULL, day TEXT NOT NULL,
                input INTEGER NOT NULL, output INTEGER NOT NULL,
                cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,
                reasoning INTEGER NOT NULL, total INTEGER NOT NULL,
                events INTEGER NOT NULL,
                PRIMARY KEY(agent, source, session_id, model, day));
            CREATE INDEX IF NOT EXISTS usage_day ON usage(day);
            CREATE INDEX IF NOT EXISTS usage_agent_day ON usage(agent, day);
            CREATE INDEX IF NOT EXISTS usage_session ON usage(agent, session_id);
            CREATE TABLE IF NOT EXISTS seen(
                agent TEXT NOT NULL, source TEXT NOT NULL,
                session_id TEXT NOT NULL, model TEXT NOT NULL,
                input INTEGER NOT NULL, output INTEGER NOT NULL,
                cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,
                reasoning INTEGER NOT NULL, seen_at REAL NOT NULL,
                PRIMARY KEY(agent, source, session_id, model));
        """)
        self.con.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
            (SCHEMA_VERSION,))
        self.con.commit()

    def close(self):
        self.con.close()

    def commit(self):
        self.con.commit()

    # --- source registry ---------------------------------------------------
    def source_state(self, agent, path):
        """(mtime, size, scanned_at, rows_seen, status, error) or None."""
        return self.con.execute(
            "SELECT mtime, size, scanned_at, rows_seen, status, error"
            " FROM sources WHERE agent=? AND path=?", (agent, path)).fetchone()

    def mark_source(self, agent, path, mtime, size, rows_seen,
                    status="ok", error=None):
        self.con.execute(
            "INSERT OR REPLACE INTO sources(agent, path, mtime, size, scanned_at,"
            " rows_seen, status, error) VALUES(?,?,?,?,?,?,?,?)",
            (agent, path, mtime, size, time.time(), rows_seen, status, error))
        self.con.commit()

    # --- usage rollup -------------------------------------------------------
    def replace_usage(self, agent, path, agg):
        """Atomically replace all usage rows for one source.

        agg: {(session_id, model, day): (i, o, cr, cw, r, total, events)}
        Used by the stateless agents (hermes ledger, zcode per-request rows):
        a full re-aggregation per scan keeps past days stable and idempotent.
        """
        cur = self.con.cursor()
        cur.execute("DELETE FROM usage WHERE agent=? AND source=?", (agent, path))
        cur.executemany(
            "INSERT INTO usage(agent, source, session_id, model, day, input,"
            " output, cache_read, cache_write, reasoning, total, events)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [(agent, path, sid, model, d, *vals)
             for (sid, model, d), vals in agg.items()])
        self.con.commit()

    def add_usage_delta(self, agent, path, key, deltas):
        """Accumulate one delta into the rollup (opencode incremental mode).

        key: (session_id, model, day); deltas: (i, o, cr, cw, r).
        total = sum of all five (opencode counters are independent).
        """
        sid, model, day = key
        i, o, cr, cw, r = deltas
        total = i + o + cr + cw + r
        self.con.execute(
            "INSERT INTO usage(agent, source, session_id, model, day, input,"
            " output, cache_read, cache_write, reasoning, total, events)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,1)"
            " ON CONFLICT(agent, source, session_id, model, day) DO UPDATE SET"
            " input=input+excluded.input, output=output+excluded.output,"
            " cache_read=cache_read+excluded.cache_read,"
            " cache_write=cache_write+excluded.cache_write,"
            " reasoning=reasoning+excluded.reasoning,"
            " total=total+excluded.total, events=events+1",
            (agent, path, sid, model, day, i, o, cr, cw, r, total))

    # --- seen (delta state for cumulative sources) --------------------------
    def all_seen(self, agent, path):
        out = {}
        for sid, model, i, o, cr, cw, r, seen_at in self.con.execute(
                "SELECT session_id, model, input, output, cache_read,"
                " cache_write, reasoning, seen_at FROM seen"
                " WHERE agent=? AND source=?", (agent, path)):
            out[(sid, model)] = ((i, o, cr, cw, r), seen_at)
        return out

    def set_seen(self, agent, path, sid, model, counters, seen_at=None):
        i, o, cr, cw, r = counters
        self.con.execute(
            "INSERT OR REPLACE INTO seen(agent, source, session_id, model, input,"
            " output, cache_read, cache_write, reasoning, seen_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (agent, path, sid, model, i, o, cr, cw, r, seen_at or time.time()))

    # --- reporting queries ----------------------------------------------------
    def day_summary(self, day):
        """All totals computed INSIDE SQLite (SUM/GROUP BY) — never by
        fetching rows and looping in Python. Returns a dict."""
        total = self.con.execute(
            "SELECT COALESCE(SUM(total), 0) FROM usage WHERE day=?",
            (day,)).fetchone()[0]
        sessions = self.con.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT agent, session_id FROM usage"
            " WHERE day=?)", (day,)).fetchone()[0]
        agents = self.con.execute(
            "SELECT agent, COUNT(DISTINCT session_id), SUM(total)"
            " FROM usage WHERE day=? GROUP BY agent ORDER BY SUM(total) DESC",
            (day,)).fetchall()
        models = self.con.execute(
            "SELECT agent, model, COUNT(DISTINCT session_id), SUM(input),"
            " SUM(output), SUM(cache_read), SUM(cache_write), SUM(reasoning),"
            " SUM(total)"
            " FROM usage WHERE day=? GROUP BY agent, model"
            " ORDER BY agent, SUM(total) DESC", (day,)).fetchall()
        return {"total": total, "sessions": sessions,
                "agents": agents, "models": models}

    def day_usage(self, day):
        """(agent_rows, model_rows, session_count) for one local day."""
        s = self.day_summary(day)
        return s["agents"], s["models"], s["sessions"]

    # --- window/history queries (all SQLite SUM/GROUP BY) -------------------
    def history(self):
        """(agent, min_day, max_day, distinct_days, rows) per agent."""
        return self.con.execute(
            "SELECT agent, MIN(day), MAX(day), COUNT(DISTINCT day), COUNT(*)"
            " FROM usage GROUP BY agent ORDER BY agent").fetchall()

    def window_totals(self, start_day, end_day):
        """(total, sessions) for an inclusive day range."""
        total = self.con.execute(
            "SELECT COALESCE(SUM(total), 0) FROM usage"
            " WHERE day >= ? AND day <= ?", (start_day, end_day)).fetchone()[0]
        sessions = self.con.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT agent, session_id FROM usage"
            " WHERE day >= ? AND day <= ?)", (start_day, end_day)).fetchone()[0]
        return total, sessions

    def daily_totals(self, start_day, end_day):
        """[(day, total)] — days with no rows are absent (fill in caller)."""
        return self.con.execute(
            "SELECT day, SUM(total) FROM usage WHERE day >= ? AND day <= ?"
            " GROUP BY day", (start_day, end_day)).fetchall()

    def agent_window_totals(self, start_day, end_day):
        """[(agent, sessions, total, distinct_days)] ordered by total DESC."""
        return self.con.execute(
            "SELECT agent, COUNT(DISTINCT session_id), SUM(total),"
            " COUNT(DISTINCT day)"
            " FROM usage WHERE day >= ? AND day <= ? GROUP BY agent"
            " ORDER BY SUM(total) DESC", (start_day, end_day)).fetchall()

    def top_sessions(self, limit):
        return self.con.execute(
            "SELECT agent, session_id, model, MIN(day), MAX(day),"
            " SUM(input), SUM(output), SUM(cache_read), SUM(cache_write),"
            " SUM(reasoning), SUM(total)"
            " FROM usage GROUP BY agent, session_id, model"
            " ORDER BY SUM(total) DESC, MAX(day) DESC LIMIT ?",
            (limit,)).fetchall()

    def session_usage(self, agent, session_id):
        """All usage rows for one session (proof support)."""
        return self.con.execute(
            "SELECT model, day, input, output, cache_read, cache_write,"
            " reasoning, total, events FROM usage"
            " WHERE agent=? AND session_id=? ORDER BY day, model",
            (agent, session_id)).fetchall()

    def usage_row_count(self):
        return self.con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]

    def last_scan_at(self):
        return self.con.execute("SELECT MAX(scanned_at) FROM sources").fetchone()[0]
