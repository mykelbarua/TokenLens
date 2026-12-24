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

from tl.cli import (_human, burn_and_projection, delta_pct, main, milestone,
                    provider_split, streak_gt, week_compare)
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
        yday = (date.today() - timedelta(days=1)).isoformat()
        self.cache.replace_usage("hermes", "/fake/hermes.db", {
            ("s1", "m1", day): (100, 10, 50, 5, 7, 172, 1),
            ("s1", "m2", day): (200, 20, 0, 0, 0, 220, 1),
            ("s2", "m1", day): (30, 3, 0, 0, 0, 33, 1),
            ("s9", "m1", "2020-01-01"): (999, 99, 0, 0, 0, 1098, 1),
        }, hours={f"{day}T{time.localtime().tm_hour:02d}": (425, 2),
                  f"{yday}T{time.localtime().tm_hour:02d}": (1000, 3)},
            minutes={time.strftime("%Y-%m-%dT%H:%M"): (425, 2)})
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
        # NEW RULE: STALE only when last scan > 6 min old — a source whose
        # stat fingerprint differs must NOT mark the button stale.
        zdir = os.path.join(self.home, ".zcode", "cli", "db")
        os.makedirs(zdir, exist_ok=True)
        zpath = os.path.join(zdir, "db.sqlite")
        with open(zpath, "wb") as f:
            f.write(b"\x00" * 16)  # not even a valid DB — status must stat-only
        self.cache.mark_source("zcode", zpath, 1.0, 1, 0, "ok", None)
        payload = json.loads(self.run_status("--json"))
        self.assertFalse(payload["stale"])
        self.assertEqual(payload["stale_reasons"], [])
        argos = self.run_status("--argos")
        self.assertFalse(argos.startswith("0 | color=#e5a50a"))
        self.assertNotIn("STALE", argos)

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
        # empty sections are hidden: no Models/Breakdown/hour/Records rows
        self.assertNotIn("Models today", argos)
        self.assertNotIn("Breakdown", argos)
        self.assertNotIn("Today by hour", argos)
        self.assertNotIn("Best day:", argos)
        plain = self.run_status()
        self.assertIn("cache-only", plain)
        self.assertIn("Today", plain)

    def test_dashboard_gather_math_and_cache_only(self):
        """The dashboard loader reads the cache DB only and produces the
        glance numbers: burn = actual last-60-min tokens, delta vs yday
        same hours, models never agent names."""
        import builtins
        from tl import dashboard
        self.seed()
        real_open = builtins.open
        opened = []

        def spy(file, *a, **k):
            opened.append(str(file))
            return real_open(file, *a, **k)

        with mock.patch("builtins.open", spy):
            d = dashboard.gather(self.cache.path)
        for f in opened:
            self.assertIn(self.path(""), os.path.abspath(f))
        self.assertEqual(d["total"], 425)
        self.assertEqual(d["sessions"], 2)
        self.assertEqual(d["burn_last60"], 425)   # actual last-60-min
        self.assertEqual(d["agents"], [("hermes", 2, 425)])
        self.assertEqual(d["days30"][-1], d["day"])
        # unknown-model rows keep the honest label
        self.seed_unknown()
        d = dashboard.gather(self.cache.path)
        self.assertTrue(any(
            m["model"] == "unknown (no model recorded)"
            for ms in d["models_by_agent"].values() for m in ms))

    def seed_unknown(self):
        day = self.today()
        self.cache.replace_usage(
            "hermes", "/fake/hermes.db",
            {("s1", "GLM-5.3-Flash", day): (300, 30, 50, 5, 7, 390, 1),
             ("s3", "(unknown)", day): (200, 20, 0, 0, 0, 220, 1)},
            hours={f"{day}T{time.localtime().tm_hour:02d}": (425, 2),
                   f"{(date.today() - timedelta(days=1)).isoformat()}"
                   f"T{time.localtime().tm_hour:02d}": (1000, 3)})

    def test_audit_passes_on_seed(self):
        from tl import dashboard
        self.seed()
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dashboard.audit(self.cache.path)
        self.assertEqual(rc, 0)
        self.assertIn("all PASS", buf.getvalue())

    def test_top_model_lines_never_show_agent_names(self):
        """No agent name may appear in the models list; a session with no
        model recorded renders 'unknown (no model recorded)', never the
        agent name (the old 'hermes as a model' bug)."""
        day = self.today()
        self.seed()
        self.cache.replace_usage(
            "hermes", "/fake/hermes.db",
            {
                ("s1", "GLM-5.3-Flash", day): (300, 30, 50, 5, 7, 390, 1),
                ("s3", "(unknown)", day): (200, 20, 0, 0, 0, 220, 1),
            },
            hours={f"{day}T{time.localtime().tm_hour:02d}": (425, 2)})
        argos = self.run_status("--argos")
        top = [l for l in argos.splitlines()
               if l.startswith("--Top model")]
        self.assertEqual(top, [])          # Argos is glance-only now
        plain = self.run_status().splitlines()
        model_lines = [l for l in plain if l.startswith("    ")
                       and "·" in l]
        for l in model_lines:
            for agent in ("hermes", "alpha", "mid", "ghost"):
                self.assertFalse(l.strip().startswith(agent + " —"))
        self.assertTrue(any("unknown (no model recorded)" in l
                            for l in plain))
        self.assertNotIn("(unknown)", argos)  # bare placeholder gone
        jm = json.loads(self.run_status("--json"))["agents"]
        self.assertTrue(any(m["model"] == "unknown (no model recorded)"
                            or m["model"] == "(unknown)"
                            for a in jm for m in a["models"]))

    def test_argos_format(self):
        self.seed()
        lines = self.run_status("--argos").splitlines()
        # button line above first separator: compact number only
        self.assertEqual(lines[0], "425")
        self.assertNotIn("|", lines[0])  # fresh -> no attributes
        self.assertEqual(lines[1], "---")
        # glance line: dim TODAY + big bold total on ONE line
        self.assertTrue(any(
            l.startswith('<span color="#565f89" size="8192">TODAY</span>')
            and '<span size="16384" weight="bold">425</span>' in l
            for l in lines))
        # delta line: vs yday same time
        self.assertTrue(any("% vs yday same time" in l for l in lines))
        # burn: ACTUAL last-60-min tokens, never an extrapolated /h rate
        self.assertTrue(any('<span color="#565f89">Burn</span> '
                            '<span weight="bold">425</span> last hour' in l
                            for l in lines))
        # text-only glance: no chart image lines at all
        self.assertFalse(any(l.startswith(" | image='") for l in lines))
        self.assertFalse(any("imageWidth" in l for l in lines))
        # agent rows: logo + name + total only
        self.assertTrue(any("hermes 425" in l and "image='" in l
                            for l in lines))
        i_main = lines.index("---", 2)   # end of main dropdown section
        self.assertFalse(any("████" in l for l in lines[2:i_main]))
        # main menu exactly: dashboard, 7d, 30d
        i2 = lines.index("---", 2)
        i3 = lines.index("---", i2 + 1)
        top = [l for l in lines[i2 + 1:i3] if not l.startswith("--")]
        self.assertTrue(top[0].startswith("Open dashboard | bash="))
        self.assertEqual([l.split(" | ")[0] for l in top
                          if not l.startswith("--")][:3],
                         ["Open dashboard", "Last 7 days", "Last 30 days"])
        self.assertNotIn("Breakdown", lines)
        self.assertNotIn("Records", lines)
        # no depth content in Argos at all (full view lives in dashboard)
        self.assertFalse(any(l.startswith("--Projection") for l in lines))
        self.assertFalse(any(l.startswith("--Top model") for l in lines))
        # footer: 3 lines, Last scan / Refresh / Scan now
        self.assertEqual(lines[-4], "---")
        self.assertTrue(lines[-3].startswith(
            '<span color="#565f89">Last scan</span>'))
        self.assertTrue(lines[-2].startswith("Refresh | bash="))
        self.assertTrue(lines[-1].startswith("Scan now | bash="))
        # no stray pipes outside attribute separators (bash= commands may
        # contain a pipe inside their quoted shell command)
        for l in lines:
            if "bash=" not in l:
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

        # main dropdown rows (level-0): today's agents only (emoji fallback
        # may precede the monospace span — alpha has no compiled icon)
        main_rows = [l for l in lines
                     if 'weight="bold">alpha' in l and not l.startswith("--")]
        self.assertTrue(any("alpha" in l for l in main_rows))
        self.assertFalse(any("mid" in l or "ghost" in l
                             for l in main_rows))
        s7 = section("Last 7 days")
        self.assertEqual(len([l for l in s7 if "—" in l]), 1)  # mid is -10d
        s30 = section("Last 30 days")
        self.assertEqual(len([l for l in s30 if "—" in l]), 2)  # alpha + mid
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
        agent_line = next(l for l in lines
                          if "hermes" in l and "| image='" in l
                          and not l.startswith("--"))
        self.assertIn("| image='", agent_line)
        import re
        m = re.search(r"\| image='([A-Za-z0-9+/=]+)'", agent_line)
        b64 = m.group(1)
        data = base64.b64decode(b64)
        self.assertEqual(data[:4], b"\x89PNG")
        self.assertEqual(b64, icons.AGENT_ICONS["hermes"])
        # submenu day rows carry their own image only on agent lines; the
        # footer lines carry none
        self.assertFalse(any("Last scan" in l and "image=" in l
                             for l in lines))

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
        builtins.open) and NOTHING else — icons are compiled-in constants.
        Only our own chart PNG cache (.cache/*.png) is opened, never agent
        or source files."""
        import builtins
        self.seed()
        real_open = builtins.open
        opened = []

        def spy(file, *a, **k):
            opened.append(str(file))
            return real_open(file, *a, **k)

        with mock.patch("builtins.open", side_effect=spy):
            self.run_status("--json")
        cache_root = os.path.realpath(
            os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), ".cache"))
        outside = [f for f in opened
                   if not os.path.realpath(f).startswith(cache_root)]
        self.assertEqual(outside, [], f"status opened: {outside}")

class TestStage4(TlTest):
    """Stage 4: chart image, Pango escaping, feature-pack math."""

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

    def run_status(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status", *extra])
        self.assertEqual(rc, 0)
        return buf.getvalue()

    def test_chart_png_valid_and_dimensions(self):
        from PIL import Image
        from tl import chart
        days = [f"2026-12-{d:02d}" for d in range(1, 31)]
        totals = [i * 1_000_000 for i in range(30)]
        data = chart.render_daily_chart(days, totals, days[-1])
        self.assertEqual(data[:4], b"\x89PNG")
        img = Image.open(io.BytesIO(data))
        self.assertEqual(img.size, (680, 180))   # rendered at imageWidth=340
        self.assertEqual(img.mode, "RGBA")   # transparent background
        seg = [("input", 30, (1, 2, 3)), ("output", 70, (4, 5, 6))]
        sdata = chart.render_stacked(seg)
        self.assertEqual(sdata[:4], b"\x89PNG")
        self.assertEqual(Image.open(io.BytesIO(sdata)).size, (680, 24))

    def test_chart_cache_hit(self):
        from tl import chart
        cache_dir = self.path("charts")
        calls = []
        def gen():
            calls.append(1)
            return b"\x89PNGdata"
        with mock.patch.object(chart, "CACHE_DIR", cache_dir):
            b1, cached1 = chart.cached_png("t", "key", gen)
            self.assertEqual(calls, [1])      # generated once
            b2, cached2 = chart.cached_png("t", "key", gen)
            self.assertEqual(calls, [1])      # cache hit, no regeneration
            other, _ = chart.cached_png("t", "other-key", gen)
        self.assertFalse(cached1)
        self.assertTrue(cached2)
        self.assertEqual(b1, b2)
        self.assertNotEqual(other, None)

    def test_markup_escaping(self):
        from tl.cli import _esc
        self.cache.replace_usage(
            "hermes", "/fake/h.db",
            {("s1", "A<B&Co>", "2026-12-24"): (10, 1, 0, 0, 0, 11, 1)})
        # escaping helper: markup-hostile names become entities
        self.assertEqual(_esc("A<B&Co>"), "A&lt;B&amp;Co&gt;")
        # and the dropdown still renders (nothing raw breaks Pango)
        out = self.run_status("--argos")
        self.assertIn("---", out)
        self.assertNotIn("<B&Co>", out)   # raw markup would break Pango

    def test_burn_projection_math(self):
        # running hour extrapolated at its pace: 10M in 15 min -> 40M/h
        rate, last60, proj = burn_and_projection(
            10_000_000, 20_000_000, 15.0, 100_000_000)
        self.assertEqual(rate, 40_000_000)
        self.assertEqual(last60, 20_000_000 * 0.75 + 10_000_000)
        # projection uses the LAST-60-MIN rate, capped at 6h horizon
        self.assertEqual(proj, 100_000_000 + 25_000_000 * 6)
        # zero pace falls back to previous hour
        rate2, last60_2, _ = burn_and_projection(0, 30_000_000, 15.0, 0)
        self.assertEqual(rate2, 30_000_000)
        self.assertEqual(last60_2, 30_000_000 * 0.75)
        # nothing at all -> zeros
        self.assertEqual(burn_and_projection(0, 0, 15.0, 0), (0.0, 0.0, 0.0))

    def test_delta_pct(self):
        self.assertEqual(delta_pct(120, 100), 20.0)
        self.assertEqual(delta_pct(80, 100), -20.0)
        self.assertIsNone(delta_pct(50, 0))  # empty reference -> no delta

    def test_streak_week_milestone_providers(self):
        today = date.today()
        def d(off):
            return (today - timedelta(days=off)).strftime("%Y-%m-%d")
        pairs = [(d(0), 150_000_000), (d(1), 120_000_000),
                 (d(2), 99_000_000), (d(3), 130_000_000)]
        # streak breaks at the 99M day (offset 2)
        self.assertEqual(streak_gt(pairs, 100_000_000, today), 2)
        # today below threshold and yesterday too -> zero streak
        self.assertEqual(streak_gt([(d(0), 50_000_000), (d(1), 60_000_000)],
                                   100_000_000, today), 0)
        t, l, pct = week_compare([(d(0), 200), (d(9), 100)], today)
        self.assertEqual((t, l, round(pct, 1)), (200, 100, 100.0))
        self.assertEqual(milestone(130_000_000, 50_000_000),
                         (150_000_000, 130_000_000 / 150_000_000 * 100))
        rows = [("tokenlab/m1", 1, 60), ("tokenlab/m2", 1, 20),
                ("plain", 1, 20)]
        self.assertEqual(provider_split(rows),
                         [("tokenlab", 80), ("(direct)", 20)])

    def test_chart_fail_fallback(self):
        """Chart generation failure -> dropdown still renders text-only."""
        self.cache.replace_usage(
            "hermes", "/fake/h.db",
            {("s1", "m1", "2026-12-24"): (10, 1, 0, 0, 0, 11, 1)})
        with mock.patch("tl.cli.chart.cached_png",
                        side_effect=RuntimeError("boom")):
            out = self.run_status("--argos")
        self.assertIn("---", out)
        self.assertNotIn("LAST 30 DAYS", out)
        self.assertNotIn("IN·CACHE·OUT", out)

    def test_hourly_and_burn_json(self):
        self.cache.replace_usage(
            "hermes", "/fake/h.db",
            {("s1", "m1", "2026-12-24"): (10, 1, 0, 0, 0, 11, 1)},
            hours={f"2026-12-24T{time.localtime().tm_hour:02d}": (500, 5),
                   "2026-12-24T14": (300, 3)},
            last_ts=time.time())
        payload = json.loads(self.run_status("--json"))
        self.assertEqual(payload["burn"]["cur_hour"], 500)
        total = sum(h["total"] for h in payload["hourly_today"])
        self.assertEqual(total, 800)
        self.assertTrue(payload["activity"]["hermes"]["active_10m"])
        self.assertGreater(payload["projection_today"], 0)


class TestStage3a(TlTest):
    """Stage 3a data layer: windows/splits/top-model/burn in status --json,
    all verified against independent SQL on the same cache."""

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

    def run_status(self, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["status", *extra])
        self.assertEqual(rc, 0)
        return buf.getvalue()

    def _min(self, minutes_ago):
        return time.strftime("%Y-%m-%dT%H:%M",
                             time.localtime(time.time() - minutes_ago * 60))

    def seed3(self):
        """3 agents, today + 10d ago + 40d ago; minutes at 0/59/61 min ago."""
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).isoformat()
        self.cache.replace_usage("hermes", "/fake/h.db", {
            ("h1", "mA", d(0)): (100, 10, 50, 5, 7, 165, 1),
            ("h1", "mB", d(0)): (200, 20, 0, 0, 0, 220, 1),
            ("h2", "(unknown)", d(0)): (10, 1, 0, 0, 0, 11, 1),
            ("h3", "mA", d(10)): (1000, 100, 500, 50, 0, 1650, 1),
            ("h4", "mA", d(40)): (9999, 0, 0, 0, 0, 9999, 1),
        }, minutes={self._min(0): (165, 1), self._min(59): (220, 1),
                    self._min(61): (9999, 1)})
        self.cache.replace_usage("opencode", "/fake/o.db", {
            ("o1", "mA", d(0)): (50, 5, 10, 1, 2, 68, 1),
            ("o1", "mA", d(10)): (100, 10, 0, 0, 0, 110, 1),
        }, minutes={self._min(0): (68, 1)})
        self.cache.replace_usage("zcode", "/fake/z.db", {
            ("z1", "mC", d(0)): (30, 3, 0, 0, 0, 33, 1),
        }, minutes={self._min(59): (33, 1)})
        self.cache.mark_source("hermes", "/fake/h.db", time.time(), 1, 1,
                               "ok", None)

    def test_windows_agents_splits_vs_sql(self):
        self.seed3()
        today = date.today()
        d = lambda off: (today - timedelta(days=off)).isoformat()
        p = json.loads(self.run_status("--json"))
        # windows vs direct SQL
        for key, start, end in (("today", d(0), d(0)), ("days7", d(6), d(0)),
                                ("days30", d(29), d(0))):
            exp = self.cache.con.execute(
                "SELECT COALESCE(SUM(total),0) FROM usage"
                " WHERE day>=? AND day<=?", (start, end)).fetchone()[0]
            self.assertEqual(p["windows"][key]["total"], exp, key)
        self.assertEqual(p["windows"]["today"]["total"], 165 + 220 + 11 + 68 + 33)
        self.assertEqual(p["windows"]["days7"]["total"], p["windows"]["today"]["total"])
        self.assertEqual(p["windows"]["days30"]["total"],
                         p["windows"]["today"]["total"] + 1650 + 110)
        # per-agent for each window
        self.assertEqual({a["agent"]: a["total"] for a in p["agents"]},
                         {"hermes": 396, "opencode": 68, "zcode": 33})
        self.assertEqual({a["agent"]: a["total"] for a in p["agents30"]},
                         {"hermes": 2046, "opencode": 178, "zcode": 33})
        # splits vs direct SQL (cache = cache_read + cache_write)
        for key, start, end in (("today", d(0), d(0)), ("30d", d(29), d(0))):
            row = self.cache.con.execute(
                "SELECT SUM(input), SUM(output), SUM(cache_read),"
                " SUM(cache_write), SUM(reasoning), SUM(total) FROM usage"
                " WHERE day>=? AND day<=?", (start, end)).fetchone()
            s = p["split"][key]
            self.assertEqual((s["input"], s["output"], s["cache_read"],
                              s["cache_write"], s["reasoning"], s["total"]),
                             tuple(row), key)
            self.assertEqual(s["cache"], s["cache_read"] + s["cache_write"])
        self.assertEqual(p["split"]["today"]["total"], p["total"])
        self.assertEqual(p["split"]["30d"]["total"], p["windows"]["days30"]["total"])

    def test_daily30_order_and_sum(self):
        self.seed3()
        p = json.loads(self.run_status("--json"))
        today = date.today()
        self.assertEqual(len(p["daily30"]), 30)
        self.assertEqual(p["daily30"][0]["day"],
                         (today - timedelta(days=29)).isoformat())
        self.assertEqual(p["daily30"][-1]["day"], today.isoformat())
        days = [r["day"] for r in p["daily30"]]
        self.assertEqual(days, sorted(days))  # oldest first, today last
        self.assertEqual(sum(r["total"] for r in p["daily30"]),
                         p["windows"]["days30"]["total"])
        self.assertEqual(len(p["daily7"]), 7)
        self.assertEqual(p["daily7"][-1]["day"], today.isoformat())

    def test_top_model_agent_and_share(self):
        self.seed3()
        p = json.loads(self.run_status("--json"))
        tm = p["records"]["top_model_today"]
        # grouped by (agent, model) the winner is hermes/mB (220), never
        # bare "hermes" — and not merged across agents.
        self.assertEqual((tm["agent"], tm["model"], tm["total"]),
                         ("hermes", "mB", 220))
        self.assertEqual(tm["share_pct"],
                         round(220 / p["total"] * 100, 1))
        self.assertEqual(p["records"]["record_day"],
                         {"day": (date.today() - timedelta(days=40)).isoformat(),
                          "total": 9999})
        # "(unknown)" is labelled in JSON model lists; agent names never
        # appear as a model value anywhere in the payload.
        for a in p["agents"]:
            for m in a["models"]:
                self.assertNotIn(m["model"], ("hermes", "opencode", "zcode"))
                self.assertNotEqual(m["model"], "(unknown)")
        self.assertTrue(any(m["model"] == "unknown (no model recorded)"
                            for a in p["agents"] for m in a["models"]))

    def test_burn_actual_last_60_minutes(self):
        self.seed3()
        p = json.loads(self.run_status("--json"))
        # minutes 0 and 59 included (hermes 165+220, opencode 68, zcode 33);
        # the 61-minute-old 9999 bucket is excluded. No extrapolation.
        self.assertEqual(p["burn"]["last60"], 165 + 220 + 68 + 33)
        self.assertEqual(p["burn"]["basis"], "minute_buckets")
        start, end = p["burn"]["window"].split("..")
        exp = self.cache.con.execute(
            "SELECT COALESCE(SUM(total),0) FROM usage_minute"
            " WHERE minute>=? AND minute<=?", (start, end)).fetchone()[0]
        self.assertEqual(p["burn"]["last60"], exp)
        self.assertTrue(p["last_scan"])
        self.assertFalse(p["stale"])


if __name__ == "__main__":
    unittest.main()
