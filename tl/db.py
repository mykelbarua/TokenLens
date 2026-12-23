"""Read-only access to agent databases, plus our own writable cache.

Agent DBs are opened with mode=ro and a short busy timeout so the live
Hermes gateway (WAL) is never blocked or disturbed.
"""
import os
import sqlite3

BUSY_TIMEOUT_MS = 2000


def ro_open(path):
    """Open an agent DB read-only with a short busy timeout (WAL-safe)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                          timeout=BUSY_TIMEOUT_MS / 1000.0)
    con.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return con


def file_state(path):
    """(mtime, size) — the incremental-scan fingerprint."""
    st = os.stat(path)
    return st.st_mtime, st.st_size
