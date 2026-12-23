"""Scan performance rule: a repeated scan must SKIP unchanged files
(mtime+size fingerprint) and rescan only changed ones."""
import os
import sqlite3
import unittest

from tl.cli import _scan_one
from tl.db import file_state
from tests.helpers import TlTest


def oc_db(path):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE session_v2(
        id TEXT, model TEXT, tokens_input INTEGER, tokens_output INTEGER,
        tokens_cache_read INTEGER, tokens_cache_write INTEGER,
        tokens_reasoning INTEGER, time_created INTEGER, time_updated INTEGER)""")
    con.execute("INSERT INTO session_v2 VALUES"
                "('s1','m1',10,1,0,0,0,1796248319425,1796248319425)")
    con.commit()
    con.close()
    return path


class TestScanSkip(TlTest):
    def test_unchanged_skipped_changed_rescanned(self):
        p = oc_db(self.path("o.db"))
        mtime, size = file_state(p)

        # registered as already scanned with the current fingerprint -> skip
        self.cache.mark_source("opencode", p, mtime, size, 1, "ok", None)
        status, detail = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "skipped")
        self.assertEqual(detail, "unchanged")

        # file changed -> rescan happens
        os.utime(p, (mtime + 3600, size))
        status, detail = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "scanned")
        self.assertIn("1 rows", detail)

        # registry now matches the new fingerprint -> skip again
        row = self.cache.source_state("opencode", p)
        self.assertEqual((row[0], row[1]), file_state(p))
        status, _ = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "skipped")

    def test_force_ignores_fingerprint(self):
        p = oc_db(self.path("o.db"))
        mtime, size = file_state(p)
        self.cache.mark_source("opencode", p, mtime, size, 1, "ok", None)
        status, _ = _scan_one(self.cache, "opencode", p, force=True)
        self.assertEqual(status, "scanned")

    def test_failed_scan_is_retried(self):
        """A source whose last scan errored (busy/schema) is retried even
        when the file did not change."""
        p = oc_db(self.path("o.db"))
        mtime, size = file_state(p)
        self.cache.mark_source("opencode", p, mtime, size, 0, "busy",
                               "database is locked")
        status, _ = _scan_one(self.cache, "opencode", p)
        self.assertEqual(status, "scanned")


if __name__ == "__main__":
    unittest.main()
