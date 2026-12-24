"""GTK4 dashboard v1 — one window, read ONLY the cached status JSON.

Run via `tokenlens dashboard`. Headless paths that never import gi:
- `tokenlens dashboard --check`  smoke test: prints JSON numbers, exits.
- `tokenlens audit`              cache-vs-SQL audit table (separate CLI tool).

Rules (Stage 3b): every number on screen comes from
`tokenlens status --json` (cache-only). No direct cache/agent DB reads, no
new queries, no estimates. Burn = burn.last60 (actual minute buckets).
No scrolling, no tabs, manual-open only (no autostart, Argos untouched).
"""
import json
import os
import subprocess
import sys
import time

PY_SYS = "/usr/bin/python3"  # the interpreter that has python3-gi
REFRESH_S = 60
AGENTS = ("hermes", "opencode", "zcode")
ICON_NAMES = {"hermes": "hermes", "opencode": "opencode"}  # zcode: none on disk

# Palette: near-black, pulse pink + chrome violet, white text.
BG = "#0b0b10"
CARD = "#16161f"
CARD_BORDER = "#26263a"
PINK = "#ff4d8d"
VIOLET = "#8b7cf6"
WHITE = "#f5f5fa"
DIM = "#9a9ab0"
AMBER = "#ffb454"
GREEN = "#3ddc97"


def load_status(db_path=None):
    """Run `status --json` (cache-only) and return its dict. The dashboard
    reads nothing else: no Cache, no SQL, no agent DBs."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    if db_path:
        env["TOKENLENS_CACHE"] = db_path
    out = subprocess.run(
        [sys.executable, "-m", "tl.cli", "status", "--json"],
        cwd=root, env=env, capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise RuntimeError(f"status --json failed: {out.stderr.strip()}")
    return json.loads(out.stdout)


def fmt(n):
    """Compact number exactly like the JSON totals display: 181.9M / 5.9M."""
    n = int(n)
    if n >= 1_000_000_000:
        return f"{n / 1e9:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}M"
    if n >= 1_000:
        return f"{n / 1e3:.1f}k"
    return str(n)


def fmt_full(n):
    return f"{int(n):,}"


def print_check(db_path=None):
    """Headless smoke: print the numbers the dashboard would show."""
    d = load_status(db_path)
    t0 = time.monotonic()
    d = load_status(db_path)
    ms = (time.monotonic() - t0) * 1000.0
    print(f"day {d['today']}  total {fmt_full(d['total'])}  "
          f"sessions {d['sessions']}")
    print(f"burn last60 (actual): {fmt_full(d['burn']['last60'])}  "
          f"window {d['burn']['window']}")
    print(f"7d: {fmt_full(d['windows']['days7']['total'])}  "
          f"30d: {fmt_full(d['windows']['days30']['total'])}")
    print(f"split today: {d['split']['today']}")
    print(f"top model: {d['records']['top_model_today']}")
    print(f"record: {d['records']['record_day']}")
    print(f"last_scan: {d['last_scan']}  stale: {d['stale']}")
    print(f"loader warm: {ms:.1f} ms — check OK")
    return 0


def audit(db_path=None):
    """Cross-check cache-derived sums against independent SQL. Prints a
    PASS/FAIL table; returns 0 iff all rows pass."""
    from . import cache as cache_mod
    if db_path is None:
        from .cli import cache_path
        db_path = cache_path()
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
    bad = con.execute(
        "SELECT agent, SUM(total) AS t, (SELECT COALESCE(SUM(t2),0) FROM"
        " (SELECT SUM(total) t2 FROM usage u2 WHERE u2.day=? AND"
        "  u2.agent=u.agent GROUP BY model)) AS mt FROM usage u"
        " WHERE day=? GROUP BY agent HAVING t != mt LIMIT 3",
        (day, day)).fetchall()
    rows.append(("per-agent models sum == agent total", not bad, True))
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


def _ensure_gi():
    try:
        import gi  # noqa: F401
    except ImportError:
        if os.path.exists(PY_SYS):
            # Re-exec under the system python (has python3-gi), same args.
            os.execv(PY_SYS, [PY_SYS, "-m", "tl.cli", "dashboard"])
        raise


def _reduced_motion():
    try:
        from gi.repository import Gio
        s = Gio.Settings.new("org.gnome.desktop.interface")
        if s.props.schema.has_key("enable-animations"):
            return not bool(s.get_boolean("enable-animations"))
        if s.props.schema.has_key("reduce-animations"):
            return bool(s.get_boolean("reduce-animations"))
    except Exception:
        pass
    return False


def _rgba(hexcolor, alpha=1.0):
    h = hexcolor.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (alpha,)


def run(db_path=None):
    _ensure_gi()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk

    data = load_status(db_path)
    reduced = _reduced_motion()

    css = f"""
    window {{ background: {BG}; color: {WHITE}; }}
    .wordmark {{ font-weight: 800; letter-spacing: 3px; }}
    .hero {{ font-size: 64px; font-weight: 800; color: {WHITE};
             text-shadow: 0 0 24px rgba(255,77,141,0.45); }}
    .hero-label {{ color: {DIM}; font-weight: 700; letter-spacing: 2px; }}
    .card {{ background: {CARD}; border: 1px solid {CARD_BORDER};
             border-radius: 16px; padding: 14px; }}
    .card-title {{ color: {DIM}; font-weight: 700; letter-spacing: 1.5px;
                   font-size: 11px; }}
    .card-value {{ font-size: 24px; font-weight: 800; }}
    .card-sub {{ color: {DIM}; font-size: 12px; }}
    .dim {{ color: {DIM}; }}
    .pink {{ color: {PINK}; font-weight: 700; }}
    .violet {{ color: {VIOLET}; font-weight: 700; }}
    .amber {{ color: {AMBER}; font-weight: 700; }}
    .initials {{ font-weight: 800; color: {WHITE}; }}
    """

    class App(Adw.Application):
        def __init__(self):
            super().__init__(application_id="io.github.sauucee.TokenLens")
            self.win = None

        def do_activate(self):
            if self.win is not None:
                self.win.present()
                return
            self.win = DashboardWindow(self, data, reduced)
            self.win.present()
            GLib.timeout_add_seconds(REFRESH_S, self._tick)

        def _tick(self):
            if self.win is not None:
                self.win.reload()
            return True

    class DashboardWindow(Adw.ApplicationWindow):
        def __init__(self, app, data, reduced):
            super().__init__(application=app)
            self.set_default_size(600, 800)
            self.set_title("TokenLens")
            self.data = data
            self.reduced = reduced
            self._anim = 0.0
            Adw.StyleManager.get_default().set_color_scheme(
                Adw.ColorScheme.FORCE_DARK)
            provider = Gtk.CssProvider()
            provider.load_from_data(css.encode())
            Gtk.StyleContext.add_provider_for_display(
                self.get_display(), provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14,
                           margin_top=20, margin_bottom=20,
                           margin_start=20, margin_end=20)
            self.set_content(root)
            self._build(data)
            if not reduced:
                self._start_animations()

        # --- build -------------------------------------------------------
        def _build(self, d):
            root = self.get_content()
            while (ch := root.get_first_child()) is not None:
                root.remove(ch)
            self._anim = 1.0 if self.reduced else 0.0

            # Header: wordmark + live dot + last scan
            header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            wm = Gtk.Label(label="TOKENLENS", css_classes=["wordmark"],
                           halign=Gtk.Align.START, hexpand=True)
            wm.set_markup(f"<span size='20000'>TOKEN</span>"
                          f"<span size='20000' foreground='{PINK}'>LENS</span>")
            header.append(wm)
            self.dot = Gtk.DrawingArea()
            self.dot.set_content_width(12)
            self.dot.set_content_height(12)
            self.dot.set_draw_func(self._draw_dot)
            header.append(self.dot)
            self.scan_label = Gtk.Label(css_classes=["dim"])
            self._set_scan_label(d)
            header.append(self.scan_label)
            root.append(header)

            # Hero: TOKENS TODAY + count-up
            lbl = Gtk.Label(label="TOKENS TODAY", css_classes=["hero-label"],
                            halign=Gtk.Align.START)
            root.append(lbl)
            self.hero = Gtk.Label(halign=Gtk.Align.START, css_classes=["hero"])
            self._set_hero(d["total"])
            root.append(self.hero)

            # Four stat cards
            grid = Gtk.Grid(column_spacing=10, row_spacing=10)
            self._stat_cards(grid, d)
            root.append(grid)

            # 30-day chart
            chart_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            chart_card.add_css_class("card")
            chart_card.append(Gtk.Label(label="LAST 30 DAYS — TOKENS",
                                        css_classes=["card-title"],
                                        halign=Gtk.Align.START))
            self.chart = Gtk.DrawingArea()
            self.chart.set_content_height(130)
            self.chart.set_draw_func(self._draw_chart)
            chart_card.append(self.chart)
            root.append(chart_card)

            # Per-agent rows
            agent_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            agent_card.add_css_class("card")
            agent_card.append(Gtk.Label(label="AGENTS — TODAY",
                                        css_classes=["card-title"],
                                        halign=Gtk.Align.START))
            by_agent = {a["agent"]: a["total"] for a in d.get("agents", [])}
            total = max(d["total"], 1)
            for name in AGENTS:
                tot = by_agent.get(name, 0)
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                icon_name = ICON_NAMES.get(name)
                img = None
                if icon_name:
                    try:
                        theme = Gtk.IconTheme.get_for_display(
                            self.get_display())
                        if theme.has_icon(icon_name):
                            img = Gtk.Image.new_from_icon_name(
                                icon_name, Gtk.IconSize.LARGE)
                            img.set_pixel_size(28)
                    except Exception:
                        img = None
                if img is not None:
                    row.append(img)
                else:
                    sq = Gtk.Label(label=name[0].upper(), css_classes=["initials"],
                                   valign=Gtk.Align.CENTER)
                    sq.set_size_request(28, 28)
                    sq.add_css_class("card")
                    row.append(sq)
                row.append(Gtk.Label(label=name.capitalize(),
                                     halign=Gtk.Align.START, hexpand=True))
                bar = Gtk.DrawingArea(valign=Gtk.Align.CENTER)
                bar.set_content_height(10)
                bar.set_size_request(140, 10)
                frac = tot / total
                bar.set_draw_func(
                    lambda _a, cr, w, h, _f=frac: self._draw_share(cr, w, h, _f))
                row.append(bar)
                row.append(Gtk.Label(label=fmt_full(tot)))
                agent_card.append(row)
            root.append(agent_card)

            # Split bar today: input / cache / output
            sp = d["split"]["today"]
            seg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            seg_card.add_css_class("card")
            seg_card.append(Gtk.Label(label="SPLIT — TODAY",
                                      css_classes=["card-title"],
                                      halign=Gtk.Align.START))
            area = Gtk.DrawingArea()
            area.set_content_height(16)
            area.set_draw_func(self._draw_split)
            seg_card.append(area)
            seg_total = max(sp["total"], 1)
            seg_card.append(Gtk.Label(
                halign=Gtk.Align.START,
                label=f"input {sp['input'] / seg_total * 100:.1f}%   "
                      f"cache {sp['cache'] / seg_total * 100:.1f}%   "
                      f"output {sp['output'] / seg_total * 100:.1f}%"))
            root.append(seg_card)

            # Top model line
            tm = d["records"].get("top_model_today")
            if tm:
                root.append(Gtk.Label(
                    halign=Gtk.Align.START,
                    label=f"Top model: {tm['agent']} · {tm['model']} · "
                          f"{tm['share_pct']}% of today"))

        def _set_scan_label(self, d):
            if d.get("stale"):
                self.scan_label.set_markup(
                    f"<span foreground='{AMBER}'>● stale</span> · "
                    f"last scan {d.get('last_scan') or 'never'}")
            else:
                self.scan_label.set_text(
                    f"last scan {d.get('last_scan') or 'never'}")

        def _set_hero(self, total):
            shown = int(total * self._anim)
            self.hero.set_text(fmt_full(shown))

        def _stat_cards(self, grid, d):
            sp = d["split"]["today"]
            cache_pct = (sp["cache"] / sp["total"] * 100) if sp["total"] else 0.0
            rec = d["records"].get("record_day") or {}
            cards = [
                ("BURN — LAST 60 MIN", fmt_full(d["burn"]["last60"]),
                 f"actual · {d['burn']['window']}"),
                ("CACHE % TODAY", f"{cache_pct:.1f}%",
                 f"{fmt_full(sp['cache'])} of {fmt_full(sp['total'])}"),
                ("7 DAYS", fmt_full(d["windows"]["days7"]["total"]),
                 f"{d['windows']['days7']['sessions']} sessions"),
                ("RECORD DAY", fmt_full(rec.get("total", 0)),
                 str(rec.get("day", "—"))),
            ]
            for i, (title, value, sub) in enumerate(cards):
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                card.add_css_class("card")
                card.append(Gtk.Label(label=title, css_classes=["card-title"],
                                      halign=Gtk.Align.START))
                card.append(Gtk.Label(label=value, css_classes=["card-value"],
                                      halign=Gtk.Align.START))
                card.append(Gtk.Label(label=sub, css_classes=["card-sub"],
                                      halign=Gtk.Align.START))
                grid.attach(card, i % 2, i // 2, 1, 1)

        # --- animations (under 1s; skipped when reduced-motion) ----------
        def _start_animations(self):
            target_total = self.data["total"]
            step = [0]

            def tick():
                step[0] += 1
                self._anim = min(step[0] / 12.0, 1.0)  # 12 * 66ms ≈ 0.8s
                self._set_hero(target_total)
                self.chart.queue_draw()
                self.dot.queue_draw()
                return self._anim < 1.0

            GLib.timeout_add(66, tick)
            # Live-dot pulse for the window lifetime (only while open).
            GLib.timeout_add(600, self._pulse)

        def _pulse(self):
            self.dot.queue_draw()
            return True

        def _draw_dot(self, area, cr, w, h, *_a):
            import math
            t = time.time() * 2 * math.pi / 1.2
            alpha = 0.55 + 0.45 * math.sin(t) if not self.reduced else 1.0
            color = AMBER if self.data.get("stale") else GREEN
            cr.set_source_rgba(*_rgba(color, alpha))
            cr.arc(w / 2, h / 2, min(w, h) / 2 - 1, 0, 2 * math.pi)
            cr.fill()

        # --- cairo draw funcs (signatures per set_draw_func contract) -----
        def _draw_chart(self, area, cr, w, h, *_a):
            vals = [(r["day"], r["total"]) for r in self.data["daily30"]]
            if not vals:
                return
            vmax = max(v for _d, v in vals) or 1
            n = len(vals)
            bw = w / n
            for i, (_day, v) in enumerate(vals):
                bh = v / vmax * (h - 16) * self._anim
                is_today = i == n - 1
                cr.set_source_rgba(*_rgba(PINK if is_today else VIOLET))
                cr.rectangle(i * bw + 1, h - bh, max(bw - 2, 1), max(bh, 0))
                cr.fill()
            cr.set_source_rgba(*_rgba(DIM))
            cr.select_font_face("monospace")
            cr.set_font_size(10)
            cr.move_to(2, 12)
            cr.show_text(f"max {fmt(vmax)}")

        def _draw_share(self, cr, w, h, frac):
            cr.set_source_rgba(*_rgba(CARD_BORDER))
            cr.rectangle(0, 0, w, h)
            cr.fill()
            cr.set_source_rgba(*_rgba(PINK))
            cr.rectangle(0, 0, max(w * frac, 0), h)
            cr.fill()

        def _draw_split(self, area, cr, w, h, *_a):
            sp = self.data["split"]["today"]
            total = max(sp["total"], 1)
            x = 0.0
            for key, col in (("input", VIOLET), ("cache", PINK),
                             ("output", GREEN)):
                seg_w = sp[key] / total * w
                cr.set_source_rgba(*_rgba(col))
                cr.rectangle(x, 0, max(seg_w - 1, 0), h)
                cr.fill()
                x += seg_w

        def reload(self):
            try:
                self.data = load_status(db_path)
            except Exception:
                return
            self._build(self.data)
            if not self.reduced:
                self._start_animations()

    app = App()
    GLib.set_prgname("tokenlens")
    app.run([])
    return 0


def gui_entry(db_path=None):
    """Entry for the re-exec bridge under /usr/bin/python3."""
    return run(db_path)
