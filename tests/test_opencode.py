"""OpenCode collector tests: delta tracking, independent counters, model JSON."""
import sqlite3
import time
import unittest
from unittest.mock import patch

from tl.collectors import SchemaError, parse_model, scan_opencode
from tests.helpers import TlTest

DAY_MS = 86_400_000
CREATED = 1796248319425  # epoch millis


def local_day_ms(ms):
    return time.strftime("%Y-%m-%d", time.localtime(ms / 1000.0))


OC_CREATE = """CREATE TABLE {table}(
    id TEXT, model TEXT, tokens_input INTEGER, tokens_output INTEGER,
    tokens_cache_read INTEGER, tokens_cache_write INTEGER,
    tokens_reasoning INTEGER, time_created INTEGER, time_updated INTEGER)"""


def oc_db(path, rows, table="session_v2"):
    con = sqlite3.connect(path)
    con.execute(OC_CREATE.format(table=table))
    con.executemany(
        f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


def oc_update(path, sid, counters, updated, table="session_v2"):
    con = sqlite3.connect(path)
    con.execute(
        f"UPDATE {table} SET tokens_input=?, tokens_output=?,"
        f" tokens_cache_read=?, tokens_cache_write=?, tokens_reasoning=?,"
        f" time_updated=? WHERE id=?",
        (*counters, updated, sid))
    con.commit()
    con.close()


class TestOpenCode(TlTest):
    def row(self, sid="s1", day=None):
        rows = self.usage("opencode")
        return next((r for r in rows if r[0] == sid and (day is None or r[2] == day)),
                    None)

    def test_first_sight_full_cumulative_on_created_day(self):
        p = oc_db(self.path("o.db"), [
            ("s1", '{"id":"m1","providerID":"p"}', 100, 10, 50, 5, 7,
             CREATED, CREATED + DAY_MS),
        ])
        stats = scan_opencode(self.cache, p)
        self.assertEqual(stats.rows, 1)
        self.assertIn("1 first-sight", stats.notes)
        rows = self.usage("opencode")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        # (sid, model, day, in, out, cr, cw, rsn, total, events)
        self.assertEqual(r[1], "m1")  # JSON model parsed
        self.assertEqual(r[2], local_day_ms(CREATED))  # created day, not updated
        self.assertEqual(r[3:8], (100, 10, 50, 5, 7))
        self.assertEqual(r[8], 100 + 10 + 50 + 5 + 7)  # ALL five independent
        # seen state stored
        seen = self.cache.all_seen("opencode", p)
        self.assertEqual(seen[("s1", "m1")][0], (100, 10, 50, 5, 7))

    def test_rescan_unchanged_no_double_count(self):
        p = oc_db(self.path("o.db"), [
            ("s1", "m1", 100, 10, 50, 5, 7, CREATED, CREATED),
        ])
        scan_opencode(self.cache, p)
        first = self.usage("opencode")
        stats = scan_opencode(self.cache, p)
        self.assertEqual(self.usage("opencode"), first)
        self.assertIn("0 grew", stats.notes)

    def test_unchanged_sessions_do_not_load_or_rewrite_the_whole_registry(self):
        path = oc_db(self.path('o.db'), [
            (str(i), 'm', 100, 10, 50, 5, 7, CREATED, CREATED) for i in range(30)])
        scan_opencode(self.cache, path)
        oc_update(path, '5', (101, 10, 50, 5, 7), CREATED + DAY_MS)
        writes = self.cache.con.total_changes
        with patch.object(self.cache, 'all_seen', side_effect=AssertionError('read entire registry')):
            stats = scan_opencode(self.cache, path)
            self.assertIn('1 grew, 29 unchanged', stats.notes)
            self.assertEqual(self.cache.con.total_changes - writes, 5)
            writes = self.cache.con.total_changes
            scan_opencode(self.cache, path)
            self.assertEqual(self.cache.con.total_changes, writes)

    def test_most_recent_legacy_model_supplies_the_delta_baseline(self):
        path = oc_db(self.path('o.db'), [('s', 'third', 125, 0, 0, 0, 0, CREATED, CREATED)])
        self.cache.set_seen('opencode', path, 's', 'newer', (120, 0, 0, 0, 0), 20)
        self.cache.set_seen('opencode', path, 's', 'older', (100, 0, 0, 0, 0), 10)
        self.cache.commit()
        scan_opencode(self.cache, path)
        self.assertEqual(self.row('s')[8], 5)
        self.assertEqual(list(self.cache.all_seen('opencode', path)), [('s', 'third')])

    def test_growth_adds_delta_on_updated_day(self):
        p = oc_db(self.path("o.db"), [
            ("s1", "m1", 100, 10, 0, 0, 0, CREATED, CREATED),
        ])
        scan_opencode(self.cache, p)
        new_updated = CREATED + 3 * DAY_MS
        oc_update(p, "s1", (300, 40, 0, 0, 0), new_updated)
        scan_opencode(self.cache, p)
        rows = self.usage("opencode")
        self.assertEqual(len(rows), 2)
        created_row = next(r for r in rows if r[2] == local_day_ms(CREATED))
        updated_row = next(r for r in rows if r[2] == local_day_ms(new_updated))
        self.assertEqual(created_row[3:8], (100, 10, 0, 0, 0))
        self.assertEqual(updated_row[3:8], (200, 30, 0, 0, 0))  # deltas only
        self.assertEqual(sum(r[8] for r in rows), 300 + 40)  # == cumulative

    def test_reset_clamps_and_rebases(self):
        p = oc_db(self.path("o.db"), [
            ("s1", "m1", 100, 10, 0, 0, 0, CREATED, CREATED),
        ])
        scan_opencode(self.cache, p)
        oc_update(p, "s1", (50, 5, 0, 0, 0), CREATED + DAY_MS)  # counter reset
        stats = scan_opencode(self.cache, p)
        self.assertEqual(stats.anomalies.get("counter_resets"), 1)
        self.assertEqual(len(self.usage("opencode")), 1)  # no negative delta row
        self.assertEqual(self.cache.all_seen("opencode", p)[("s1", "m1")][0],
                         (50, 5, 0, 0, 0))  # rebased
        oc_update(p, "s1", (80, 7, 0, 0, 0), CREATED + 2 * DAY_MS)
        scan_opencode(self.cache, p)
        rows = self.usage("opencode")
        self.assertEqual(len(rows), 2)
        grown = next(r for r in rows if r[2] == local_day_ms(CREATED + 2 * DAY_MS))
        self.assertEqual(grown[3:8], (30, 2, 0, 0, 0))  # delta from new baseline

    def test_model_parsing(self):
        self.assertEqual(parse_model('{"id":"m1","providerID":"p"}'), "m1")
        self.assertEqual(parse_model("plain-model"), "plain-model")
        self.assertEqual(parse_model(None), "(unknown)")
        self.assertEqual(parse_model(""), "(unknown)")
        self.assertEqual(parse_model("{broken json"), "{broken json")
        self.assertEqual(parse_model('{"noid":1}'), '{"noid":1}')

    def test_legacy_session_table_fallback(self):
        p = oc_db(self.path("o.db"), [
            ("s1", '{"id":"kimi","providerID":"od"}', 784893, 22813,
             2194560, 0, 0, CREATED, CREATED),
        ], table="session")
        stats = scan_opencode(self.cache, p)
        self.assertEqual(stats.rows, 1)
        rows = self.usage("opencode")
        self.assertEqual(rows[0][1], "kimi")
        self.assertEqual(rows[0][3], 784893)

    def test_schema_error_when_no_table(self):
        import sqlite3 as s3
        p = self.path("empty.db")
        con = s3.connect(p)
        con.execute("CREATE TABLE unrelated(x)")
        con.commit()
        con.close()
        with self.assertRaises(SchemaError):
            scan_opencode(self.cache, p)

    def test_zero_counter_session_no_usage_row_but_seen(self):
        p = oc_db(self.path("o.db"), [
            ("s1", "m1", 0, 0, 0, 0, 0, CREATED, CREATED),
        ])
        scan_opencode(self.cache, p)
        self.assertEqual(self.usage("opencode"), [])
        self.assertIsNotNone(self.cache.all_seen("opencode", p).get(("s1", "m1")))


if __name__ == "__main__":
    unittest.main()


class TestHistory(TlTest):
    def test_old_cache_backfills_missing_first_sight_buckets_without_adding_tokens(self):
        path = oc_db(self.path('o.db'), [
            ('s', 'm', 30, 4, 10, 2, 5, CREATED, CREATED + DAY_MS),
        ])
        scan_opencode(self.cache, path)
        for table in ('usage_hour', 'usage_minute', 'activity'):
            self.cache.con.execute('DELETE FROM ' + table)
        self.cache.commit()
        before = self.usage()
        scan_opencode(self.cache, path)
        self.assertEqual(self.usage(), before)
        minute = time.strftime('%Y-%m-%dT%H:%M', time.localtime(CREATED/1000))
        self.assertEqual(self.cache.minute_total(minute, minute), 51)
        self.assertEqual(self.cache.hour_totals(minute[:13], minute[:13]),
                         [(minute[:13], 51)])
        self.assertIn('opencode', self.cache.agent_activity())

    def test_model_switch_counts_only_session_growth(self):
        path = oc_db(self.path('o.db'), [('s', 'a', 100, 10, 0, 0, 5, CREATED, CREATED)])
        scan_opencode(self.cache, path)
        db = sqlite3.connect(path)
        db.execute("UPDATE session_v2 SET model='b',tokens_input=120")
        db.commit()
        scan_opencode(self.cache, path)
        db.execute("UPDATE session_v2 SET model='a',tokens_input=125")
        db.commit()
        db.close()
        scan_opencode(self.cache, path)
        self.assertEqual([(r[1], r[8]) for r in self.usage()], [('a', 120), ('b', 20)])
