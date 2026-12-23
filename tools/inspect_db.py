#!/usr/bin/env python3
"""TokenLens schema inspector (read-only).

Opens each database with mode=ro and a short busy timeout.
Prints: tables, columns, row counts, and small samples of token/usage
columns ONLY. Body/content/message columns are never selected.
"""
import sqlite3
import sys
import time

# column-name fragments that mark a column as token/usage related
TOKENISH = ("token", "usage", "cost", "price", "input", "output", "cache",
            "reason", "billing")
# column-name fragments safe to sample alongside tokens (ids, models, times)
METAISH = ("model", "session", "created", "time", "ts", "date", "updated",
           "day", "epoch", "_id", "id")
# column-name fragments that may hold prompt/message bodies -> never sample
BODYISH = ("content", "body", "text", "message", "prompt", "data", "parts",
           "payload", "raw", "blob", "preview", "summary", "title", "name",
           "args", "result", "output_text")


def is_safe_sample(col: str) -> bool:
    cl = col.lower()
    if any(b in cl for b in BODYISH):
        return False
    return any(t in cl for t in TOKENISH) or any(m in cl for m in METAISH)


def inspect(path: str) -> None:
    print(f"\n{'=' * 72}\nDB: {path}")
    if not os.path.exists(path):
        print("  MISSING")
        return
    st = os.stat(path)
    print(f"  size: {st.st_size / 1e6:.1f} MB  mtime: {time.ctime(st.st_mtime)}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    con.execute("PRAGMA busy_timeout = 2000")
    try:
        jm = con.execute("PRAGMA journal_mode").fetchone()
        print(f"  journal_mode: {jm[0] if jm else '?'}")
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        print(f"  tables ({len(tables)}): {', '.join(tables)}")
        for t in tables:
            cols = con.execute(f"PRAGMA table_info('{t}')").fetchall()
            colnames = [c[1] for c in cols]
            t0 = time.time()
            try:
                n = con.execute(f"SELECT COUNT(*) FROM '{t}'").fetchone()[0]
            except sqlite3.Error as e:
                n = f"ERR {e}"
            dt = time.time() - t0
            tok_cols = [c for c in colnames
                        if any(t in c.lower() for t in TOKENISH)]
            print(f"\n  [{t}] rows={n} ({dt:.1f}s)")
            print(f"    columns: {', '.join(colnames)}")
            if tok_cols:
                print(f"    token-ish columns: {', '.join(tok_cols)}")
                fks = con.execute(f"PRAGMA foreign_key_list('{t}')").fetchall()
                if fks:
                    print(f"    foreign keys: {[(f[1], f[2], f[3]) for f in fks]}")
                safe = [c for c in colnames if is_safe_sample(c)]
                if safe:
                    quoted = ", ".join(f"'{c}'" for c in safe)
                    try:
                        rows = con.execute(
                            f"SELECT {quoted} FROM '{t}' LIMIT 5").fetchall()
                        for r in rows:
                            print("    sample: " + " | ".join(
                                f"{c}={v!r}" for c, v in zip(safe, r)))
                    except sqlite3.Error as e:
                        print(f"    sample ERR: {e}")
    finally:
        con.close()


import os  # noqa: E402  (used in inspect)

if __name__ == "__main__":
    for p in sys.argv[1:]:
        inspect(os.path.expanduser(p))
