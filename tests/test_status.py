"""status command tests: cache-only enforcement, SQL-side totals, JSON shape,
stale marking, Argos format."""
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from tl.cli import _human, main
from tests.helpers import TlTest


class TestStatus(TlTest):
    def setUp(self):
        super().setUp()
        self.home = self.path("home")
        os.makedirs(self.home, exist_ok=True)
        self._saved = {}
        for k, v in (("TOKENLENS_CACHE", self.cache.path),
                     ("TOKENLENS_HOME", self.home)):
            self._saved[k] = os.environ.get(k)
            os.environ[k] = v
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def today(self):
        return time.strftime("%Y-%m-%d", time.localtime())

    def seed(self):
        """Two hermes sessions today + one old-day row; registry marked fresh
        for a fake source path (no real DB exists — status must not care)."""
        day = self.today()
        self.cache.replace_usage("hermes", "/fake/hermes.db", {
            ("s1", "m1", day): (100, 10, 50, 5, 7, 172, 1),
            ("s1", "m2", day): (200, 20, 0, 0, 0, 220, 1),
            ("s2", "m1", day): (30, 3, 0, 0, 0, 33, 1),
            ("s9", "m1", "2020-01-01"): (999, 99, 0, 0, 0, 1098, 1),
        })
        now = time.time()
        self.cache.mark_source("hermes", "/fake/hermes.db", now, 1000, 4,
                               "ok", None)

    def run_status(self, *flags):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status", *flags])
        self.assertEqual(rc, 0)
        return buf.getvalue()

    def test_json_totals_match_sql(self):
        self.seed()
        payload = json.loads(self.run_status("--json"))
        # independent SQL check of the same day
        sql_total = self.cache.con.execute(
            "SELECT COALESCE(SUM(total),0) FROM usage WHERE day=?",
            (self.today(),)).fetchone()[0]
        self.assertEqual(payload["total"], sql_total)
        self.assertEqual(payload["total"], 172 + 220 + 33)
        self.assertEqual(payload["sessions"], 2)  # s1, s2 (s9 is 2020)
        hermes = next(a for a in payload["agents"] if a["agent"] == "hermes")
        self.assertEqual(hermes["total"], 425)
        self.assertEqual(hermes["sessions"], 2)
        m1 = next(m for m in hermes["models"] if m["model"] == "m1")
        self.assertEqual((m1["total"], m1["sessions"]), (205, 2))
        self.assertEqual((m1["input"], m1["output"], m1["cache_read"],
                          m1["cache_write"], m1["reasoning"]),
                         (130, 13, 50, 5, 7))
        self.assertFalse(payload["stale"])
        self.assertIsInstance(payload["elapsed_ms"], float)

    def test_never_opens_agent_db_or_scans(self):
        """Hard enforcement: any DB open or scan call during status = test
        failure. status must be cache-only."""
        self.seed()
        boom = AssertionError("status touched an agent DB or ran a scan")
        with mock.patch("tl.collectors.ro_open", side_effect=boom), \
                mock.patch("tl.db.ro_open", side_effect=boom), \
                mock.patch("tl.cli.scan_hermes", side_effect=boom), \
                mock.patch("tl.cli.scan_zcode", side_effect=boom), \
                mock.patch("tl.cli.scan_opencode", side_effect=boom):
            for flags in ([], ["--json"], ["--argos"]):
                out = self.run_status(*flags)
                self.assertTrue(out.strip())

    def test_stale_when_source_changed(self):
        # a discovered source whose stat fingerprint differs from registry
        zdir = os.path.join(self.home, ".zcode", "cli", "db")
        os.makedirs(zdir, exist_ok=True)
        zpath = os.path.join(zdir, "db.sqlite")
        with open(zpath, "wb") as f:
            f.write(b"\x00" * 16)  # not even a valid DB — status must stat-only
        self.cache.mark_source("zcode", zpath, 1.0, 1, 0, "ok", None)
        payload = json.loads(self.run_status("--json"))
        self.assertTrue(payload["stale"])
        self.assertTrue(any("zcode" in r and "changed" in r
                            for r in payload["stale_reasons"]))
        argos = self.run_status("--argos")
        self.assertTrue(argos.startswith("0 | color=#e5a50a"))  # stale button
        self.assertIn("STALE", argos)
        self.assertIn("color=red", argos)
        self.assertIn("Run tokenlens scan", argos)

    def test_stale_when_last_scan_old(self):
        self.cache.mark_source("hermes", "/fake/hermes.db", 1.0, 1, 0, "ok",
                               None)
        self.cache.con.execute(
            "UPDATE sources SET scanned_at=?", (time.time() - 90000,))
        self.cache.commit()
        payload = json.loads(self.run_status("--json"))
        self.assertTrue(payload["stale"])
        self.assertTrue(any("last scan" in r for r in payload["stale_reasons"]))

    def test_empty_cache(self):
        payload = json.loads(self.run_status("--json"))
        self.assertEqual(payload["total"], 0)
        self.assertEqual(payload["sessions"], 0)
        self.assertEqual(payload["agents"], [])
        self.assertTrue(payload["stale"])  # never scanned
        argos = self.run_status("--argos")
        # empty cache is "never scanned" -> stale -> amber-marked button
        self.assertEqual(argos.splitlines()[0], "0 | color=#e5a50a")
        self.assertIn("Today: 0 tokens", argos)
        plain = self.run_status()
        self.assertIn("0 tokens today", plain)
        self.assertIn("cache-only", plain)

    def test_argos_format(self):
        self.seed()
        lines = self.run_status("--argos").splitlines()
        # button line above first separator: compact number only
        self.assertEqual(lines[0], "425")
        self.assertNotIn("|", lines[0])  # fresh -> no attributes
        self.assertEqual(lines[1], "---")
        self.assertIn("Today: 425 tokens · 2 sessions", lines)
        self.assertIn("hermes — 425 · 2 sessions", lines)
        self.assertIn("--m1 — 205 · 2 sessions", lines)   # submenu syntax
        self.assertIn("--m2 — 220 · 1 session", lines)   # singular correct
        self.assertIn("---", lines[2:])                    # footer separator
        self.assertTrue(any(l.startswith("Last scan:") for l in lines))
        self.assertIn("Refresh | refresh=true", lines)     # cache-only refresh
        # no stray pipes outside attribute separators
        for l in lines:
            self.assertLessEqual(l.count("|"), 1)

    def test_human(self):
        self.assertEqual(_human(270_713_318), "270.7M")
        self.assertEqual(_human(999), "999")
        self.assertEqual(_human(1_500), "1.5k")
        self.assertEqual(_human(2_500_000_000), "2.5B")
        self.assertEqual(_human(0), "0")


if __name__ == "__main__":
    unittest.main()
