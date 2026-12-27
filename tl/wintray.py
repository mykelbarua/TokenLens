"""Windows notification area. The tray never imports GTK or parses agent logs."""
from contextlib import closing
from datetime import date
import sqlite3
import subprocess
import threading
import time

from . import dashboard, discover
from .cache import Cache
from .cli import STALE_AFTER_S, _source_states, cache_path
from .panel import compact
from .report import AGENT_NAMES

SCAN_TIMER, READ_TIMER = 1, 2
NIN_SELECT, NIN_KEYSELECT = 0x400, 0x401
WM_CONTEXTMENU, WM_LBUTTONUP, WM_RBUTTONUP = 0x7b, 0x202, 0x205


class Summary:
    def __init__(self, agents=(), period_totals=None, last60=0, last_scan=None, problem=None):
        self.agents = agents
        self.period_totals = period_totals or {7: 0, 30: 0}
        self.last60 = last60
        self.last_scan = last_scan
        self.problem = problem
        self.total = sum(r[2] for r in agents)
        count = sum(r[1] for r in agents)
        self.sessions = f'{count:,} session' + ('' if count == 1 else 's')

    def tip(self):
        lines = ['TokenLens']
        if self.last_scan or self.total:
            lines.extend([f'{self.total:,} tokens today',
                          f'{compact(self.last60)} last 60 min · {self.sessions}'])
        if self.problem:
            lines.append(self.problem)
        return '\n'.join(lines)[:127]

    def menu(self, scanning=False):
        items = [('&Open dashboard', (None, None))]
        if self.problem:
            items.append((self.problem, None))
        if self.last_scan or self.total:
            items += [(None, None), (f'Today\t{self.total:,} tokens', (1, None)),
                      (f'{self.sessions} · {compact(self.last60)} last 60 min', None)]
            for agent, _, total, _ in self.agents:
                if agent in AGENT_NAMES:
                    items.append((f'{AGENT_NAMES[agent]}\t{compact(total)}', (1, agent)))
            items.append((None, None))
            for days, total in self.period_totals.items():
                items.append((f'Last {days} days\t{compact(total)}', (days, None)))
        items.append((None, None))
        updated = time.strftime('\t%H:%M', time.localtime(self.last_scan)) if self.last_scan else ''
        items.append(('Scanning…', None) if scanning else ('&Scan now' + updated, 'scan'))
        items.append(('&Quit tray', 'quit'))
        return items


def snapshot():
    """Read only the three displayed aggregates and the last hour of buckets."""
    now = time.time()
    day = date.fromtimestamp(now)
    with closing(Cache(cache_path(), readonly=True)) as cache:
        states = _source_states(cache)
        last_scan = cache.last_scan_at()
        agents = cache.agent_window_totals(str(day), str(day))
        period_totals = {days: sum(tokens for _, tokens in rows)
                         for days, rows in cache.recent_agent_totals(day).items()}
        start, end = (time.strftime('%Y-%m-%dT%H:%M', time.localtime(ts))
                      for ts in (now - 59 * 60, now))
        last60 = cache.minute_total(start, end)
    if not states:
        problem = 'No local usage sources found'
    elif any(s == 'missing' or s.startswith('scan ') for _, _, s, _ in states):
        problem = 'Scan incomplete · Check Data sources'
    elif not last_scan or any(s == 'never scanned' for _, _, s, _ in states):
        problem = 'New source ready to scan'
    elif now - last_scan > STALE_AFTER_S:
        problem = 'Usage may be out of date'
    else:
        problem = None
    return Summary(agents, period_totals, last60, last_scan, problem)


class Tray:
    def __init__(self, api):
        self.api = api
        self.icon = self.hwnd = None
        self.data = Summary(problem='Loading usage…')
        self.busy = self.scanning = self.pending_scan = self.pending_read = False
        self.result = None
        self.scan_error = None

    def refresh(self, scan=False):
        if self.busy:
            if scan and not self.scanning:
                self.pending_scan = True
            elif not scan:
                self.pending_read = True
            return
        self.busy, self.scanning = True, scan
        api, hwnd = self.api, self.hwnd

        def work():
            error = report = None
            scanned = False
            try:
                # Recheck the paths on every scan tick, even after an empty
                # snapshot. Discovery is cheap and never opens the agent logs.
                if scan and discover.all_sources():
                    scanned = True
                    try:
                        error = dashboard.scan()
                    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                        error = 'Scan failed · Try Scan now'
                report = snapshot()
            except (OSError, sqlite3.Error, ValueError, OverflowError, TypeError):
                pass  # Preserve the previous numbers until the cache is available again.
            finally:
                # Never leave the menu stuck on Scanning if the worker fails.
                self.result = report, error, scanned
                if self.hwnd:
                    api.user.PostMessageW(hwnd, api.DONE, 0, 0)

        threading.Thread(target=work, name='TokenLens tray refresh', daemon=True).start()

    def finished(self):
        if self.result is None:
            return
        report, error, scanned = self.result
        self.result = None
        if scanned:
            self.scan_error = error
            self.api.refresh_dashboard()
        elif report and self.data.last_scan != report.last_scan:
            self.scan_error = None
        self.busy = self.scanning = False
        if report:
            self.data = report
            if not report.problem:
                self.data.problem = self.scan_error
        else:
            self.data.problem = 'Cannot read the usage cache'
        if self.icon:
            self.icon.update(self.data.tip())
        if self.pending_scan or self.pending_read:
            scan = self.pending_scan
            self.pending_scan = self.pending_read = False
            self.refresh(scan)

    def action(self, choice):
        if choice == 'quit':
            self.api.user.PostQuitMessage(0)
        elif choice == 'scan':
            self.api.user.SetTimer(self.hwnd, SCAN_TIMER, dashboard.SCAN_S * 1000, None)
            self.refresh(scan=True)
        elif choice:
            days, agent = choice
            if self.api.activate_dashboard(days, agent):
                return
            args = ['dashboard']
            if days:
                args += ['--days', str(days)]
            if agent:
                args += ['--agent', agent]
            try:
                subprocess.Popen(dashboard.cli_command(*args), cwd=dashboard.ROOT,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            except OSError:
                self.data.problem = 'Could not open the dashboard'
                self.icon.update(self.data.tip())

    def handle(self, message, wp, lp):
        api = self.api
        if not self.icon:
            return None
        if message == api.NOTIFY:
            event = lp & 0xffff
            clicks = (NIN_SELECT, NIN_KEYSELECT) if self.icon.version4 else (WM_LBUTTONUP,)
            if event in clicks:
                self.action((None, None))
            elif event == (WM_CONTEXTMENU if self.icon.version4 else WM_RBUTTONUP):
                self.action(self.icon.popup(self.data.menu(self.scanning), wp))
        elif message == api.WM_TIMER:
            if wp == SCAN_TIMER:
                self.refresh(scan=True)
            elif wp == READ_TIMER and not self.busy:
                self.refresh()
        elif message == api.REFRESH:
            # A dashboard scan has covered any queued work. Leave an active
            # worker alone and read the newly published totals after it exits.
            self.pending_scan = False
            api.user.SetTimer(self.hwnd, SCAN_TIMER, dashboard.SCAN_S * 1000, None)
            self.refresh()
        elif message == api.DONE:
            self.finished()
        elif message == self.icon.taskbar_created and message:
            self.icon.update(self.data.tip(), restart=True)
        elif message == api.WM_CLOSE or (message == api.WM_ENDSESSION and wp):
            self.action('quit')
        else:
            return None
        return 0

    def run(self):
        api = self.api
        with api.instance('tray', self.handle) as hwnd:
            if not hwnd:
                return 0
            self.hwnd = hwnd
            self.icon = api.Icon(hwnd, dashboard.ROOT / 'TokenLens.ico')
            try:
                self.icon.update(self.data.tip())
                for timer, seconds in ((SCAN_TIMER, dashboard.SCAN_S), (READ_TIMER, dashboard.REFRESH_S)):
                    if not api.user.SetTimer(hwnd, timer, seconds * 1000, None):
                        raise RuntimeError('Could not start the tray refresh timer')
                # Display existing totals even if the initial scan takes a while.
                self.pending_scan = True
                self.refresh()
                return api.message_loop()
            finally:
                self.hwnd = None
                api.user.KillTimer(hwnd, READ_TIMER)
                api.user.KillTimer(hwnd, SCAN_TIMER)
                self.icon.close()
                self.icon = None


def run():
    from . import win32
    return Tray(win32).run()
