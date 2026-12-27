"""Read-only access to agent databases, plus our own writable cache.

Agent DBs are opened with mode=ro and a short busy timeout so the live
Hermes gateway (WAL) is never blocked or disturbed.
"""
import os
import sqlite3

BUSY_TIMEOUT_MS = 2000


def readonly_uri(path):
    # Path.as_uri() imports the HTTP and TLS stack on some Python versions.
    # Only escape a local POSIX path for SQLite, including literal ? and #.
    from urllib.parse import quote_from_bytes
    return 'file:' + quote_from_bytes(os.fsencode(os.path.abspath(path))) + '?mode=ro'


def ro_open(path):
    """Open an agent DB read-only with a short busy timeout (WAL-safe)."""
    con = sqlite3.connect(readonly_uri(path), uri=True,
                          timeout=BUSY_TIMEOUT_MS / 1000.0)
    con.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return con


def file_state(path):
    """A committed SQLite write may only touch the write-ahead log."""
    st = os.stat(path)
    try:
        wal = os.stat(os.fspath(path) + '-wal')
    except FileNotFoundError:
        return st.st_mtime, st.st_size
    return max(st.st_mtime, wal.st_mtime), st.st_size + wal.st_size
