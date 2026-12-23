"""Hermes collector tests: ledger deltas, NET input, reasoning not added."""
import os
import sqlite3
import time
import unittest

from tl.collectors import scan_hermes
from tests.helpers import TlTest

DAY = 86400
T0 = 1798000000.0  # epoch seconds


def local_day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def hermes_db(path, rows):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE session_model_usage(
        session_id TEXT, model TEXT, input_tokens INTEGER,
        output_tokens INTEGER, cache_read_tokens INTEGER,
        cache_write_tokens INTEGER, reasoning_tokens INTEGER,
        first_seen REAL, last_seen REAL)""")
    con.executemany(
        "INSERT INTO session_model_usage VALUES(?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


class TestHermes(TlTest):
    def test_rollup_totals_reasoning_not_added(self):
        p = hermes_db(self.path("h.db"), [
            ("sA", "m1", 100, 50, 200, 30, 40, T0, T0),
            ("sA", "m1", 25, 10, 0, 0, 5, T0 + 1, T0 + 1),
            ("sB", "m2", 10, 5, 0, 0, 0, T0 + 3 * DAY, T0 + 3 * DAY),
        ])
        stats = scan_hermes(self.cache, p)
        self.assertEqual(stats.rows, 3)
        self.assertEqual(stats.anomalies, {})
        rows = self.usage("hermes")
        self.assertEqual(len(rows), 2)
        a = next(r for r in rows if r[0] == "sA")
        # (sid, model, day, in, out, cr, cw, rsn, total, events)
        self.assertEqual(a[2], local_day(T0))
        self.assertEqual(a[3:8], (125, 60, 200, 30, 45))
        self.assertEqual(a[8], 125 + 60 + 200 + 30)  # reasoning NOT in total
        self.assertEqual(a[9], 2)
        b = next(r for r in rows if r[0] == "sB")
        self.assertEqual(b[2], local_day(T0 + 3 * DAY))
        self.assertEqual(b[8], 15)

    def test_rescan_idempotent(self):
        p = hermes_db(self.path("h.db"), [
            ("sA", "m1", 100, 50, 0, 0, 0, T0, T0),
        ])
        scan_hermes(self.cache, p)
        first = self.usage("hermes")
        scan_hermes(self.cache, p)
        self.assertEqual(self.usage("hermes"), first)

    def test_null_model_and_last_seen_fallback(self):
        p = hermes_db(self.path("h.db"), [
            (None, None, 5, 1, 0, 0, 0, T0, None),
        ])
        scan_hermes(self.cache, p)
        rows = self.usage("hermes")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "(unknown)")
        self.assertEqual(rows[0][1], "(unknown)")
        self.assertEqual(rows[0][2], local_day(T0))  # first_seen fallback

    def test_negative_counters_clamped_and_counted(self):
        p = hermes_db(self.path("h.db"), [
            ("sA", "m1", -5, 10, 0, 0, 0, T0, T0),
        ])
        stats = scan_hermes(self.cache, p)
        self.assertEqual(stats.anomalies.get("negative_counters"), 1)
        rows = self.usage("hermes")
        self.assertEqual(rows[0][3], 0)  # input clamped
        self.assertEqual(rows[0][8], 10)

    def test_day_split_across_midnight(self):
        # Two batches on different local days land on separate usage rows.
        base = time.mktime(time.strptime("2026-06-01 23:59:00",
                                         "%Y-%m-%d %H:%M:%S"))
        p = hermes_db(self.path("h.db"), [
            ("sA", "m1", 10, 1, 0, 0, 0, base, base),
            ("sA", "m1", 20, 2, 0, 0, 0, base + 120, base + 120),
        ])
        scan_hermes(self.cache, p)
        rows = self.usage("hermes")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][2], "2026-06-01")
        self.assertEqual(rows[1][2], "2026-06-02")


if __name__ == "__main__":
    unittest.main()
