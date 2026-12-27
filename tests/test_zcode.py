"""ZCode collector tests: GROSS input -> subtract cache_read; reasoning subset."""
import sqlite3
import time
import unittest

from tl.collectors import scan_zcode
from tests.helpers import TlTest

T_MS = 1796421146007  # epoch millis


def local_day_ms(ms):
    return time.strftime("%Y-%m-%d", time.localtime(ms / 1000.0))


def zcode_db(path, rows):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE model_usage(
        session_id TEXT, model_id TEXT, input_tokens INTEGER,
        output_tokens INTEGER, reasoning_tokens INTEGER,
        cache_creation_input_tokens INTEGER, cache_read_input_tokens INTEGER,
        started_at INTEGER, status TEXT)""")
    con.executemany(
        "INSERT INTO model_usage VALUES(?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


class TestZcode(TlTest):
    def test_gross_input_subtracted(self):
        p = zcode_db(self.path("z.db"), [
            ("s1", "gpt", 1000, 100, 50, 0, 800, T_MS, "completed"),
        ])
        stats = scan_zcode(self.cache, p)
        self.assertEqual(stats.rows, 1)
        self.assertEqual(stats.anomalies, {})
        rows = self.usage("zcode")
        self.assertEqual(len(rows), 1)
        # (sid, model, day, in, out, cr, cw, rsn, total, events)
        self.assertEqual(rows[0][2], local_day_ms(T_MS))
        self.assertEqual(rows[0][3:8], (200, 100, 800, 0, 50))
        # total = net_in + cr + cw + out = gross_in + out
        self.assertEqual(rows[0][8], 200 + 800 + 0 + 100)
        self.assertEqual(rows[0][8], 1000 + 100)

    def test_cached_input_not_counted_twice_in_hour_and_minute(self):
        p = zcode_db(self.path("z.db"), [
            ("s1", "m", 1000, 100, 50, 0, 800, T_MS, "completed"),
        ])
        scan_zcode(self.cache, p)
        minute = time.strftime("%Y-%m-%dT%H:%M", time.localtime(T_MS / 1000))
        self.assertEqual(self.cache.minute_total(minute, minute), 1100)
        self.assertEqual(self.cache.hour_totals(minute[:13], minute[:13]),
                         [(minute[:13], 1100)])

    def test_net_negative_clamped_and_counted(self):
        p = zcode_db(self.path("z.db"), [
            ("s1", "m", 100, 10, 0, 0, 200, T_MS, "completed"),
        ])
        stats = scan_zcode(self.cache, p)
        self.assertEqual(stats.anomalies.get("net_input_negative"), 1)
        rows = self.usage("zcode")
        self.assertEqual(rows[0][3], 0)  # net input clamped
        self.assertEqual(rows[0][8], 0 + 200 + 0 + 10)

    def test_cancelled_zero_rows_counted_as_events(self):
        p = zcode_db(self.path("z.db"), [
            ("s1", "m", 0, 0, 0, 0, 0, T_MS, "cancelled"),
            ("s1", "m", 500, 50, 10, 0, 400, T_MS + 1000, "completed"),
        ])
        scan_zcode(self.cache, p)
        rows = self.usage("zcode")
        self.assertEqual(len(rows), 1)  # same day+session+model -> one row
        self.assertEqual(rows[0][9], 2)  # both events counted
        self.assertEqual(rows[0][8], 100 + 400 + 50)

    def test_day_from_started_millis(self):
        base = time.mktime(time.strptime("2026-06-01 23:59:30",
                                         "%Y-%m-%d %H:%M:%S")) * 1000
        p = zcode_db(self.path("z.db"), [
            ("s1", "m", 10, 1, 0, 0, 0, base, "completed"),
            ("s1", "m", 10, 1, 0, 0, 0, base + 60_000, "completed"),
        ])
        scan_zcode(self.cache, p)
        rows = self.usage("zcode")
        self.assertEqual(len(rows), 2)
        self.assertEqual({r[2] for r in rows}, {"2026-06-01", "2026-06-02"})

    def test_rescan_idempotent(self):
        p = zcode_db(self.path("z.db"), [
            ("s1", "m", 1000, 100, 0, 0, 800, T_MS, "completed"),
        ])
        scan_zcode(self.cache, p)
        first = self.usage("zcode")
        scan_zcode(self.cache, p)
        self.assertEqual(self.usage("zcode"), first)

    def test_multiple_models_and_sessions(self):
        p = zcode_db(self.path("z.db"), [
            ("s1", "mA", 100, 10, 0, 0, 0, T_MS, "completed"),
            ("s1", "mB", 200, 20, 0, 0, 0, T_MS, "completed"),
            ("s2", "mA", 300, 30, 0, 0, 0, T_MS, "completed"),
        ])
        scan_zcode(self.cache, p)
        rows = self.usage("zcode")
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(r[8] for r in rows), 110 + 220 + 330)


if __name__ == "__main__":
    unittest.main()
