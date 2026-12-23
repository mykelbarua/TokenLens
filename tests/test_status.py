"""status command tests: cache-only enforcement, SQL-side totals, JSON shape,
stale marking, Argos format."""
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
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
        self.assertIn("Scan now | bash=", argos)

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
        self.assertIn("Today        0 | unescape=false", argos)
        plain = self.run_status()
        self.assertIn("cache-only", plain)
        self.assertIn("Today", plain)

    def test_argos_format(self):
        self.seed()
        lines = self.run_status("--argos").splitlines()
        # button line above first separator: compact number only
        self.assertEqual(lines[0], "425")
        self.assertNotIn("|", lines[0])  # fresh -> no attributes
        self.assertEqual(lines[1], "---")
        # summary block: labels padded to 13; unescape=false keeps alignment
        self.assertIn("Today        425 | unescape=false", lines)
        self.assertIn("Yesterday    0 | unescape=false", lines)
        self.assertIn("7 days       425 | unescape=false", lines)
        self.assertIn("30 days      425 | unescape=false", lines)
        # daily bars: newest first, fixed width, monospace, scaled to max
        self.assertIn("Last 7 days", lines)
        self.assertIn("Last 30 days", lines)
        bars = [l for l in lines
                if l.endswith("| unescape=false font=monospace")]
        self.assertEqual(len(bars), 37)  # 7 + 30 day lines
        self.assertIn("█", bars[0])      # today is the max day -> filled
        # agents: level-1 agents, level-2 models; zero agents hidden
        self.assertIn("Agents today", lines)
        self.assertTrue(any(l.startswith("--hermes — 425 · 2 sessions")
                            for l in lines))
        self.assertIn("----m1 — 205 · 2 sessions", lines)
        self.assertIn("----m2 — 220 · 1 session", lines)
        self.assertIn("Agents 7d", lines)
        self.assertIn("Agents 30d", lines)
        # 30d honest note: seed has exactly 1 day of data in the window
        self.assertTrue(any(
            l.startswith("--hermes — 425 · 2 sessions (1 day of data)")
            for l in lines))
        # footer
        self.assertTrue(any(l.startswith("Last scan:") for l in lines))
        self.assertIn("Refresh | refresh=true", lines)
        self.assertTrue(any(l.startswith("Scan now | bash=") for l in lines))
        # no stray pipes outside attribute separators
        for l in lines:
            self.assertLessEqual(l.count("|"), 1)

    def test_human(self):
        self.assertEqual(_human(270_713_318), "270.7M")
        self.assertEqual(_human(999), "999")
        self.assertEqual(_human(1_500), "1.5k")
        self.assertEqual(_human(2_500_000_000), "2.5B")
        self.assertEqual(_human(0), "0")


    def test_windows_match_sql(self):
        """Yesterday/7d/30d windows + daily + agent splits vs direct SQL."""
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).strftime("%Y-%m-%d")
        # (offset, session, model, total); -40d is outside the 30d window
        plan = [(0, "s1", "m1", 110), (0, "s2", "m2", 220),
                (1, "s3", "m1", 330), (3, "s4", "m3", 55),
                (10, "s5", "m1", 77), (25, "s6", "m2", 99),
                (40, "s7", "m1", 999)]
        rows = {(sid, model, d(off)): (t, 0, 0, 0, 0, t, 1)
                for off, sid, model, t in plan}
        self.cache.replace_usage("hermes", "/fake/hermes.db", rows)
        payload = json.loads(self.run_status("--json"))
        w = payload["windows"]

        # independent direct SQL on the cache (separate code path)
        def sql_total(start, end):
            return self.cache.con.execute(
                "SELECT COALESCE(SUM(total),0) FROM usage"
                " WHERE day>=? AND day<=?", (start, end)).fetchone()[0]

        self.assertEqual(w["yesterday"]["total"], sql_total(d(1), d(1)))
        self.assertEqual(w["yesterday"]["total"], 330)
        self.assertEqual(w["days7"]["total"], sql_total(d(6), d(0)))
        self.assertEqual(w["days7"]["total"], 110 + 220 + 330 + 55)
        self.assertEqual(w["days7"]["sessions"], 4)
        self.assertEqual(w["days30"]["total"], sql_total(d(29), d(0)))
        self.assertEqual(w["days30"]["total"], 110 + 220 + 330 + 55 + 77 + 99)
        self.assertEqual(w["days30"]["sessions"], 6)   # s7 (-40d) excluded
        # daily arrays: 7 and 30 entries, chronological, gap days = 0
        self.assertEqual(len(payload["daily7"]), 7)
        self.assertEqual(len(payload["daily30"]), 30)
        by7 = {r["day"]: r["total"] for r in payload["daily7"]}
        self.assertEqual(by7[d(0)], 330)
        self.assertEqual(by7[d(1)], 330)
        self.assertEqual(by7[d(3)], 55)
        self.assertEqual(by7[d(6)], 0)   # gap day present with zero
        by30 = {r["day"]: r["total"] for r in payload["daily30"]}
        self.assertEqual(by30[d(10)], 77)
        self.assertEqual(by30[d(25)], 99)
        self.assertNotIn(d(40), by30)
        # agent splits (SQL GROUP BY agent over the window)
        self.assertEqual(payload["agents7"][0]["agent"], "hermes")
        self.assertEqual(payload["agents7"][0]["total"], 715)
        self.assertEqual(payload["agents7"][0]["days"], 3)  # d0, d1, d3
        self.assertEqual(payload["agents30"][0]["total"], 891)
        self.assertEqual(payload["agents30"][0]["days"], 5)

    def test_bar_scaling(self):
        from tl.cli import _bar
        self.assertEqual(_bar(100, 100), "█" * 10)        # max day = full
        self.assertEqual(_bar(0, 100), "░" * 10)          # zero day = empty
        self.assertEqual(_bar(50, 100), "█" * 5 + "░" * 5)
        self.assertEqual(_bar(5, 0), "░" * 10)            # all-zero window
        self.assertEqual(_bar(0, 0), "░" * 10)
        self.assertEqual(_bar(1, 3), "███" + "░" * 7)     # round(3.33) = 3
        for v in (0, 1, 7, 999):
            self.assertEqual(len(_bar(v, 9)), 10)         # fixed width

    def test_zero_agents_hidden(self):
        """Agents with no rows in a window must not appear in that section."""
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).strftime("%Y-%m-%d")
        self.cache.replace_usage("alpha", "/fake/a.db",
                                 {("a1", "m1", d(0)): (10, 1, 0, 0, 0, 11, 1)})
        self.cache.replace_usage("mid", "/fake/m.db",
                                 {("m1s", "m1", d(10)): (10, 1, 0, 0, 0, 11, 1)})
        self.cache.replace_usage("ghost", "/fake/g.db",
                                 {("g1", "m1", d(40)): (10, 1, 0, 0, 0, 11, 1)})
        lines = self.run_status("--argos").splitlines()

        def section(name):
            i = lines.index(name)
            out = []
            for l in lines[i + 1:]:
                if l == "---" or not l.startswith("--"):
                    break
                if not l.startswith("----"):
                    out.append(l)
            return out

        today_s = section("Agents today")
        self.assertEqual(len(today_s), 1)                 # mid/ghost hidden
        self.assertTrue(today_s[0].startswith("--alpha"))
        self.assertEqual(len(section("Agents 7d")), 1)    # mid is -10d
        s30 = section("Agents 30d")
        self.assertEqual(len(s30), 2)                     # alpha + mid
        self.assertFalse(any("ghost" in l for l in lines))  # -40d: nowhere

    def test_days_note(self):
        from tl.cli import _days_note
        self.assertEqual(_days_note(30), "")
        self.assertEqual(_days_note(45), "")
        self.assertEqual(_days_note(12), " (12 days of data)")
        self.assertEqual(_days_note(1), " (1 day of data)")

    def test_history_block(self):
        self.seed()
        payload = json.loads(self.run_status("--json"))
        h = payload["history"]["hermes"]
        self.assertEqual(h["earliest"], "2020-01-01")
        self.assertEqual(h["latest"], self.today())
        self.assertEqual(h["days"], 2)


    def test_agent_lines_carry_real_icons(self):
        """Agent lines carry the Argos image= attribute; base64 decodes to a
        real PNG and equals the compiled-in constant (proof status does not
        read icon files)."""
        import base64
        from tl import icons
        self.seed()
        lines = self.run_status("--argos").splitlines()
        agent_line = next(l for l in lines if l.startswith("--hermes —"))
        self.assertIn("| image='", agent_line)
        b64 = agent_line.split("| image='")[1].rstrip("'")
        data = base64.b64decode(b64)
        self.assertEqual(data[:4], b"\x89PNG")
        self.assertEqual(b64, icons.AGENT_ICONS["hermes"])
        # model lines carry no image (logos are agents only)
        model_line = next(l for l in lines if l.startswith("----"))
        self.assertNotIn("image=", model_line)

    def test_missing_logo_emoji_fallback(self):
        """Agent without a logo constant: colored-dot emoji beside the name,
        on that line only."""
        self.seed()
        with mock.patch("tl.cli.AGENT_ICONS", {}):
            lines = self.run_status("--argos").splitlines()
        agent_line = next(l for l in lines
                          if l.startswith("--") and "hermes" in l
                          and not l.startswith("----"))
        self.assertTrue(agent_line.startswith("--🔴 hermes"))
        self.assertNotIn("image=", agent_line)

    def test_status_opens_no_files(self):
        """status reads the cache DB (C-level sqlite3, bypassing
        builtins.open) and NOTHING else — icons are compiled-in constants."""
        import builtins
        self.seed()
        real_open = builtins.open
        opened = []

        def spy(file, *a, **k):
            opened.append(str(file))
            return real_open(file, *a, **k)

        with mock.patch("builtins.open", side_effect=spy):
            self.run_status("--json")
        self.assertEqual(opened, [], f"status opened: {opened}")


if __name__ == "__main__":
    unittest.main()
