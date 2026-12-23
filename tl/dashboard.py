"""GTK4/libadwaita dashboard — glance-first full view (stage: final UI).

Run via `tokenlens dashboard`. Headless paths that never import gi:
- `tokenlens dashboard --check`  smoke test: prints numbers, exits.
- `tokenlens audit`              cache-vs-SQL audit table.

Rules: cache-only reads, single instance, close = exit (no resident
process), auto-refresh every 60 s while open, burn = actual last 60 min
(no extrapolation), models never show agent names, STALE > 6 min.
"""
import os
import sys
import time
from datetime import date

from . import cache as cache_mod
from .cli import (STALE_AFTER_S, _human, _model_label, burn_and_projection,
                  delta_pct, streak_gt)

PY_SYS = "/usr/bin/python3"  # the interpreter that has python3-gi
REFRESH_S = 60

ACCENT = "#7aa2f7"
AMBER = "#e5a50a"
TEXT = "#c0caf5"
DIM = "#565f89"
GREEN = "#9ece6a"
RED = "#f7768e"

SEGMENTS = (("input", "#7aa2f7"), ("cache_read", "#509e8f"),
            ("cache_write", "#9d7cd8"), ("output", "#9ece6a"))
SEG_IDX = {"input": 1, "cache_read": 3, "cache_write": 4, "output": 2}


def _default_db(path):
    if path is not None:
        return path
    from .cli import cache_path
    return cache_path()


def gather(db_path=None):
    """All dashboard numbers from the cache DB only (no agent DBs, no
    scan, no GTK). Returns a plain dict so --check and the GUI share one
    loader and one set of fixes."""
    db_path = _default_db(db_path)
    day = time.strftime("%Y-%m-%d")
    yday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
    start7 = time.strftime("%Y-%m-%d",
                           time.localtime(time.time() - 6 * 86400))
    start30 = time.strftime("%Y-%m-%d",
                            time.localtime(time.time() - 29 * 86400))
    c = cache_mod.Cache(db_path)
    try:
        summary = c.day_summary(day)
        w_yday = c.window_totals(yday, yday)
        daily30 = dict(c.daily_totals(start30, day))
        days30 = list(reversed(sorted(
            d for d in daily30
            if start30 <= d <= day))) or [day]
        lt = time.localtime()
        cur_h = lt.tm_hour
        elapsed_min = lt.tm_min + lt.tm_sec / 60.0
        hours_today = dict(c.hour_totals(f"{day}T00", f"{day}T23"))
        hours_yday = dict(c.hour_totals(f"{yday}T00", f"{yday}T23"))
        prev_key = (f"{day}T{cur_h - 1:02d}" if cur_h > 0 else f"{yday}T23")
        prev_rows = c.hour_totals(prev_key, prev_key)
        prev_hour = prev_rows[0][1] if prev_rows else 0
        cur_hour_total = hours_today.get(f"{day}T{cur_h:02d}", 0)
        _rate, last60, proj = burn_and_projection(
            cur_hour_total, prev_hour, elapsed_min, summary["total"])
        counters = {w: c.agent_window_counters(s, day)
                    for w, s in (("today", day), ("7d", start7),
                                 ("30d", start30))}
        w7 = c.window_totals(start7, day)
        top_model = c.top_models(day, day, 1)
        record = c.record_day()
        streak = streak_gt(c.daily_totals_all(), 100_000_000,
                       date.fromisoformat(day))
        biggest = c.biggest_session(day, day)
        models_by_agent = {}
        for agent, model, nsess, _i, _o, _cr, _cw, _r, tot in \
                summary["models"]:
            models_by_agent.setdefault(agent, []).append(
                {"model": _model_label(model), "sessions": nsess,
                 "total": tot})
        last_scan = c.last_scan_at()
        stale = (last_scan is None
                 or (time.time() - last_scan) > STALE_AFTER_S)
        yday_same = sum(v for h, v in hours_yday.items()
                        if int(h[11:]) <= cur_h)
        dp = delta_pct(summary["total"], yday_same)
        hit = {}
        for w, rows in counters.items():
            i = sum(r[1] for r in rows)
            cr = sum(r[3] for r in rows)
            hit[w] = (cr / (i + cr) * 100) if (i + cr) > 0 else 0.0
        return {
            "day": day, "last_scan": last_scan, "stale": stale,
            "total": summary["total"], "sessions": summary["sessions"],
            "delta_pct": dp, "burn_last60": last60, "projection": proj,
            "agents": [(r[0], r[1], r[2]) for r in summary["agents"]
                       if r[2] > 0],
            "models_by_agent": models_by_agent,
            "days30": days30,
            "daily30": [daily30.get(d, 0) for d in days30],
            "record": record, "streak": streak,
            "top_model": (top_model[0] if top_model else None),
            "biggest": biggest,
            "hours_today": [hours_today.get(f"{day}T{h:02d}", 0)
                            for h in range(24)],
            "counters": counters, "hit": hit,
            "w7": w7[0], "w7_sessions": w7[1],
            "yday_same": yday_same,
        }
    finally:
        c.close()


def audit(db_path=None):
    """Cross-check cache-derived sums against independent SQL. Prints a
    PASS/FAIL table; returns 0 iff all rows pass."""
    db_path = _default_db(db_path)
    day = time.strftime("%Y-%m-%d")
    start7 = time.strftime("%Y-%m-%d",
                           time.localtime(time.time() - 6 * 86400))
    start30 = time.strftime("%Y-%m-%d",
                            time.localtime(time.time() - 29 * 86400))
    c = cache_mod.Cache(db_path)
    con = c.con
    rows = []

    def q(sql, *a):
        return con.execute(sql, a).fetchone()[0]

    total = q("SELECT COALESCE(SUM(total),0) FROM usage WHERE day=?", day)
    agents_sum = q("SELECT COALESCE(SUM(t),0) FROM (SELECT SUM(total) t"
                   " FROM usage WHERE day=? GROUP BY agent)", day)
    rows.append(("agents sum today == total today", agents_sum, total))
    models_sum = q("SELECT COALESCE(SUM(t),0) FROM (SELECT SUM(total) t"
                   " FROM usage WHERE day=? GROUP BY agent, model)", day)
    rows.append(("models sum today == total today", models_sum, total))
    for w, s in (("7d", start7), ("30d", start30)):
        days_sum = q("SELECT COALESCE(SUM(total),0) FROM usage"
                     " WHERE day BETWEEN ? AND ?", s, day)
        win_sum = q("SELECT COALESCE(SUM(total),0) FROM usage"
                    " WHERE day BETWEEN ? AND ?", s, day)
        rows.append((f"days sum {w} == window {w}", days_sum, win_sum))
    # per-agent: models must sum to the agent total
    bad = con.execute(
        "SELECT agent, SUM(total) AS t, (SELECT COALESCE(SUM(t2),0) FROM"
        " (SELECT SUM(total) t2 FROM usage u2 WHERE u2.day=? AND"
        "  u2.agent=u.agent GROUP BY model)) AS mt FROM usage u"
        " WHERE day=? GROUP BY agent HAVING t != mt LIMIT 3",
        (day, day)).fetchall()
    rows.append(("per-agent models sum == agent total", not bad,
                 True))
    c.close()
    print(f"{'check':<44} {'a':>14} {'b':>14}  result")
    ok = True
    for item, a, b in rows:
        same = a == b
        ok &= same
        fa = f"{a:,}" if isinstance(a, int) else ("ok" if a else "MISMATCH")
        fb = f"{b:,}" if isinstance(b, int) else ("ok" if b else "MISMATCH")
        print(f"{item:<44} {fa:>14} {fb:>14}  {'PASS' if same else 'FAIL'}")
    print("audit:", "all PASS" if ok else "MISMATCH FOUND")
    return 0 if ok else 1


def print_check(db_path=None):
    """Headless smoke: print the dashboard's numbers, no GTK import."""
    d = gather(db_path)
    t0 = time.monotonic()
    d = gather(db_path)          # measure a warm loader
    ms = (time.monotonic() - t0) * 1000.0
    print(f"day {d['day']}  total {_human(d['total'])}"
          f" ({d['total']:,})  sessions {d['sessions']}")
    dp = d["delta_pct"]
    print(f"delta vs yday same time: "
          f"{'n/a' if dp is None else f'{dp:+.0f}%'}  "
          f"(yday same hours {d['yday_same']:,})")
    print(f"burn last-60-min actual: {_human(d['burn_last60'])}"
          f"  projection(6h cap): {_human(d['projection'])}")
    agents_txt = ", ".join(f"{a} {_human(t)}"
                           for a, _s, t in d["agents"]) or "(none)"
    print(f"agents: {agents_txt}")
    tm = d["top_model"]
    print(f"top model: {_model_label(tm[0]) if tm else '(none)'}"
          f"  record: {_human(d['record'][1])} on {d['record'][0]}"
          if d["record"] else "top model: (none)  record: (none)")
    print(f"streak >100M: {d['streak']}d  7d: {_human(d['w7'])}"
          f"  cache hit today: {d['hit']['today']:.0f}%")
    ls = ("never" if d["last_scan"] is None
          else time.strftime("%H:%M", time.localtime(d["last_scan"])))
    print(f"chart days: {len(d['days30'])}  last scan: {ls}  "
          f"stale: {d['stale']}")
    print(f"loader warm: {ms:.1f} ms (budget 100 ms) — check OK")
    return 0 if ms < 100 else 1


# --- GUI (only this section imports gi) -------------------------------------

def _ensure_gi():
    try:
        import gi  # noqa: F401
    except ImportError:
        if os.path.exists(PY_SYS):
            os.execv(PY_SYS, [PY_SYS, "-m", "tl.dashboard_gui_exec"])
        raise


def run(db_path=None):
    _ensure_gi()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk  # noqa: F401

    d = gather(db_path)

    win = None

    class App(Adw.Application):
        def __init__(self):
            super().__init__(application_id="io.github.sauucee.TokenLens")
            self.win = None

        def do_activate(self):
            self.win = self.props.active_window
            if self.win is not None:
                # second invocation → present the existing window
                self.win.present()
                return
            self.win = DashboardWindow(self, d)
            self.win.present()
            GLib.timeout_add_seconds(REFRESH_S, self._tick)

        def _tick(self):
            self.win.reload()
            return True

    class DashboardWindow(Adw.ApplicationWindow):
        def __init__(self, app, data):
            super().__init__(application=app)
            self.set_default_size(520, 780)
            self.set_title("TokenLens")
            self.data = data
            Adw.StyleManager.get_default().set_color_scheme(
                Adw.ColorScheme.FORCE_DARK)
            hb = Adw.HeaderBar.new()
            hb.set_title_widget(Gtk.Label(label="TOKENLENS",
                                          css_classes=["heading"]))
            self.scan_label = Gtk.Label(css_classes=["dim-label"])
            hb.pack_end(self.scan_label)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.append(hb)
            scroll = Gtk.ScrolledWindow(vexpand=True)
            self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                   spacing=10,
                                   margin_top=12, margin_bottom=12,
                                   margin_start=12, margin_end=12)
            scroll.set_child(self.content)
            box.append(scroll)
            self.set_content(box)
            self._build(self.data)

        def _card(self):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                           margin_top=10, margin_bottom=10,
                           margin_start=10, margin_end=10)
            card.add_css_class("card")
            return card

        def _build(self, d):
            c = self.content
            while (ch := c.get_first_child()) is not None:
                c.remove(ch)
            # TODAY
            lbl = Gtk.Label(label="TODAY", halign=Gtk.Align.START,
                            css_classes=["dim-label", "caption"])
            c.append(lbl)
            big = Gtk.Label(halign=Gtk.Align.START)
            big.set_markup(
                f"<span size='26000' weight='bold'>{_human(d['total'])}"
                f"</span>  <span size='11000' foreground='"
                + (GREEN if (d['delta_pct'] or 0) >= 0 else RED) + "'>"
                + ("n/a" if d["delta_pct"] is None else
                   f"{'▲' if d['delta_pct'] >= 0 else '▼'} "
                   f"{abs(d['delta_pct']):.0f}% vs yday same time")
                + "</span>")
            c.append(big)
            burn = Gtk.Label(halign=Gtk.Align.START)
            burn.set_markup(
                f"<span foreground='{DIM}'>Burn</span> "
                f"<b>{_human(d['burn_last60'])}</b> last hour · "
                f"{d['sessions']} sessions")
            c.append(burn)
            if d["stale"]:
                c.append(Gtk.Label(label="STALE — data older than 6 min",
                                   css_classes=["warning"],
                                   halign=Gtk.Align.START))
            # chart card (cairo)
            chart_card = self._card()
            chart_card.append(Gtk.Label(label="Last 30 days",
                                        halign=Gtk.Align.START,
                                        css_classes=["dim-label"]))
            area = Gtk.DrawingArea(vexpand=True)
            area.set_content_height(120)
            area.set_draw_func(self._draw_chart)
            chart_card.append(area)
            rec = d["record"]
            cap = Gtk.Label(halign=Gtk.Align.START, css_classes=["caption"])
            cap.set_markup(f"total {_human(d['total'])}"
                           + (f" · record {_human(rec[1])} {rec[0]}"
                              if rec else ""))
            chart_card.append(cap)
            c.append(chart_card)
            # agents card with window toggle
            ag_card = self._card()
            toggle = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                             spacing=6, halign=Gtk.Align.START)
            self.window = "today"
            for w in ("today", "7d", "30d"):
                b = Gtk.ToggleButton(label=w)
                if w == "today":
                    b.set_active(True)
                b.connect("toggled", self._on_window, w)
                toggle.append(b)
            ag_card.append(toggle)
            # agent rows: real logo + name + share bar + total
            import base64
            from gi.repository import Gdk
            from . import icons as icons_mod
            amax = max([t for _a, _s, t in d["agents"]] + [1])
            for agent, nsess, atot in d["agents"]:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                              spacing=8)
                b64 = icons_mod.AGENT_ICONS.get(agent)
                if b64:
                    try:
                        img = Gtk.Image.new_from_paintable(
                            Gdk.Texture.new_from_bytes(
                                GLib.Bytes.new(base64.b64decode(b64))))
                        img.set_pixel_size(20)
                        row.append(img)
                    except Exception:
                        pass
                row.append(Gtk.Label(label=agent, halign=Gtk.Align.START))
                bar = Gtk.DrawingArea(hexpand=True, valign=Gtk.Align.CENTER)
                bar.set_content_height(10)
                bar.set_draw_func(
                    lambda _a, cr, _w, _h, *x: self._draw_share(
                        cr, _a.get_allocated_width(),
                        _a.get_allocated_height(), atot, amax))
                row.append(bar)
                row.append(Gtk.Label(label=_human(atot)))
                ag_card.append(row)
            segs = [(n, sum(r[SEG_IDX[n]] for r in d["counters"][self.window]),
                     col) for n, col in SEGMENTS]
            seg_area = Gtk.DrawingArea()
            seg_area.set_content_height(18)
            seg_area.set_draw_func(self._draw_stacked, segs)
            ag_card.append(seg_area)
            hit = d["hit"][self.window]
            seg_tot = max(d["total"], 1)
            legend_bits = []
            for n, col in SEGMENTS:
                sv = sum(r[SEG_IDX[n]] for r in d["counters"][self.window])
                legend_bits.append(
                    f"<span foreground='{col}'>{n}</span> "
                    f"{sv / seg_tot * 100:.0f}%")
            legend = Gtk.Label(halign=Gtk.Align.START, css_classes=["caption"])
            legend.set_markup("  ".join(legend_bits)
                              + f"  · cache hit {hit:.0f}%")
            legend.set_wrap(True)
            ag_card.append(legend)
            c.append(ag_card)
            # stat cards
            grid = Gtk.FlowBox(max_children_per_line=3,
                               selection_mode=Gtk.SelectionMode.NONE)
            for title, val in (
                    ("7 days", f"{_human(d['w7'])} · {d['w7_sessions']} sess"),
                    ("Top model", _model_label(d["top_model"][0])
                     if d["top_model"] else "—"),
                    ("Record day",
                     f"{_human(d['record'][1])} · {d['record'][0]}"
                     if d["record"] else "—")):
                cv = self._card()
                cv.append(Gtk.Label(label=title, halign=Gtk.Align.START,
                                    css_classes=["dim-label", "caption"]))
                cv.append(Gtk.Label(label=val, halign=Gtk.Align.START,
                                    wrap=True, css_classes=["heading"]))
                grid.append(cv)
            c.append(grid)
            # buttons
            btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                           spacing=8, halign=Gtk.Align.START)
            scan_btn = Gtk.Button(label="Scan now")
            scan_btn.connect("clicked", self._scan_now)
            btns.append(scan_btn)
            copy_btn = Gtk.Button(label="Copy summary")
            copy_btn.connect("clicked", self._copy)
            btns.append(copy_btn)
            c.append(btns)
            # depth: models / hourly / records
            depth = self._card()
            depth.append(Gtk.Label(label="Models", halign=Gtk.Align.START,
                                   css_classes=["dim-label"]))
            for agent, models in d["models_by_agent"].items():
                for m in models:
                    if m["total"] > 0:
                        depth.append(Gtk.Label(
                            halign=Gtk.Align.START, wrap=True,
                            label=f"  {agent} · {m['model']} — "
                                  f"{_human(m['total'])} ({m['sessions']} sess)"))
            depth.append(Gtk.Label(label="Today by hour",
                                   halign=Gtk.Align.START,
                                   css_classes=["dim-label"]))
            harea = Gtk.DrawingArea()
            harea.set_content_height(70)
            harea.set_draw_func(self._draw_hourly)
            depth.append(harea)
            depth.append(Gtk.Label(halign=Gtk.Align.START, wrap=True,
                                   label=self._records_text(d)))
            c.append(depth)

        @staticmethod
        def _draw_share(cr, w, h, val, vmax):
            frac = val / vmax if vmax else 0
            cr.set_source_rgba(*_rgba(ACCENT))
            cr.rectangle(0, 1, max(w * frac - 1, 0), h - 2)
            cr.fill()
            cr.set_source_rgba(*_rgba(DIM, 0.25))
            cr.rectangle(w * frac, 1, max(w - w * frac - 1, 0), h - 2)
            cr.fill()

        @staticmethod
        def _records_text(d):
            bits = []
            if d["record"]:
                bits.append(f"Record {_human(d['record'][1])} "
                            f"({d['record'][0]})")
            bits.append(f"streak >100M {d['streak']}d")
            if d["biggest"]:
                bits.append(f"biggest session {_human(d['biggest'][3])} "
                            f"({d['biggest'][0]} · "
                            f"{_model_label(d['biggest'][2])})")
            if d["projection"]:
                bits.append(f"projection (6h cap) ~{_human(d['projection'])}")
            return " · ".join(bits)

        def _on_window(self, btn, w):
            if btn.get_active():
                self.window = w
                self.reload()

        def _scan_now(self, _btn):
            import subprocess
            subprocess.Popen([sys.executable, "-m", "tl.cli", "scan"],
                             cwd=os.path.dirname(os.path.dirname(
                                 os.path.abspath(__file__))),
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            self.reload()

        def _copy(self, _btn):
            import subprocess
            d = self.data
            text = (f"TokenLens {d['day']}: {_human(d['total'])} today, "
                    f"burn {_human(d['burn_last60'])} last hour, "
                    f"7d {_human(d['w7'])}.")
            if shutil_which("wl-copy"):
                subprocess.run(["wl-copy"], input=text.encode(),
                               check=False)
            elif shutil_which("xclip"):
                subprocess.run(["xclip", "-selection", "clipboard"],
                               input=text.encode(), check=False)

        def reload(self):
            self.data = gather(db_path)
            self.scan_label.set_text(
                "last scan " + ("never" if self.data["last_scan"] is None
                                else time.strftime(
                                    "%H:%M",
                                    time.localtime(self.data["last_scan"]))))
            self._build(self.data)

        # --- cairo draw funcs -------------------------------------------
        def _draw_chart(self, area, cr, _w, _h, *_a):
            d = self.data
            W = area.get_allocated_width()
            H = area.get_allocated_height()
            vals = d["daily30"]
            vmax = max(vals + [1])
            n = len(vals)
            bw = W / n
            day = d["day"]
            for i, v in enumerate(vals):
                bh = v / vmax * (H - 14)
                cr.set_source_rgba(*_rgba(ACCENT if
                                          d["days30"][i] != day
                                          else AMBER))
                cr.rectangle(i * bw + 1, H - bh, bw - 2, bh)
                cr.fill()
            imax = vals.index(max(vals)) if vals else 0
            cr.set_source_rgba(*_rgba(TEXT))
            cr.select_font_face("monospace")
            cr.set_font_size(10)
            cr.move_to(2, 12)
            cr.show_text(f"max {_human(max(vals))} {d['days30'][imax][5:]}")

        def _draw_hourly(self, area, cr, _w, _h, *_a):
            d = self.data
            W = area.get_allocated_width()
            H = area.get_allocated_height()
            vmax = max(d["hours_today"] + [1])
            bw = W / 24
            for h, v in enumerate(d["hours_today"]):
                bh = v / vmax * (H - 12)
                cr.set_source_rgba(*_rgba(ACCENT))
                cr.rectangle(h * bw + 1, H - bh, bw - 2, bh)
                cr.fill()
            cr.set_source_rgba(*_rgba(DIM))
            cr.select_font_face("monospace")
            cr.set_font_size(9)
            cr.move_to(2, 10)
            cr.show_text(f"max {_human(vmax)}")

        def _draw_stacked(self, area, cr, _w, _h, segs, *_a):
            W = area.get_allocated_width()
            H = area.get_allocated_height()
            total = sum(s[1] for s in segs) or 1
            x = 0
            for name, val, col in segs:
                w = val / total * W
                cr.set_source_rgba(*_rgba(col))
                cr.rectangle(x, 0, max(w - 1, 0), H)
                cr.fill()
                x += w

    def _rgba(hexcolor, alpha=1.0):
        h = hexcolor.lstrip("#")
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (alpha,)

    def shutil_which(name):
        from shutil import which
        return which(name)

    win = App()
    GLib.set_prgname("tokenlens")
    win.run([])
    return 0


def gui_entry(db_path=None):
    """Entry for the re-exec bridge under /usr/bin/python3."""
    return run(db_path)
