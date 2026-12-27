"""Synthetic tray reports and isolated Win32 event dispatch."""
import os
import sys
import time
import unittest
from contextlib import nullcontext
from datetime import date, timedelta
from unittest.mock import Mock, patch

from tests.helpers import TlTest
from tl import wintray


class TestTray(TlTest):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, TOKENLENS_CACHE=self.cache.path, TOKENLENS_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def populate(self):
        root = self.path('.codex')
        os.makedirs(os.path.join(root, 'sessions'))
        day = date.today()
        self.cache.mark_source('codex', root, 1, 2, 4)
        self.cache.replace_usage('codex', 'rollout', {
            ('x', 'a', str(day)): (100, 10, 0, 0, 0, 110, 1),
            ('x', 'b', str(day)): (20, 0, 0, 0, 0, 20, 1),
            ('x', 'a', str(day - timedelta(days=6))): (65, 0, 0, 0, 0, 65, 1),
            ('y', 'c', str(day - timedelta(days=29))): (500, 0, 0, 0, 0, 500, 1),
        }, minutes={time.strftime('%Y-%m-%dT%H:%M'): (42, 1)})

    def test_cached_summary_and_navigation(self):
        self.populate()
        with patch('tl.codex.rollouts', side_effect=AssertionError('read a rollout')), \
                patch('tl.cache.Cache.history', side_effect=AssertionError('read all history')):
            current = wintray.snapshot()
        self.assertIn('130 tokens today', current.tip())
        self.assertIn('42 last 60 min', current.tip())
        self.assertIn('1 session', current.tip())
        self.assertNotIn('1 sessions', current.tip())
        menu = dict((action, label) for label, action in current.menu() if action)
        self.assertIn('130', menu[1, 'codex'])
        self.assertIn('195', menu[7, None])
        self.assertIn('695', menu[30, None])
        self.assertIn('scan', menu)
        self.assertIn('quit', menu)
        self.assertNotIn('scan', dict((a, t) for t, a in current.menu(scanning=True)))

    def test_empty_and_failed_scans_keep_actions_and_cached_data(self):
        empty = wintray.snapshot()
        self.assertIn('No local usage sources', empty.tip())
        self.assertIn('scan', {a for _, a in empty.menu()})
        self.populate()
        self.cache.mark_source('codex', self.path('.codex'), 1, 2, 0, 'busy', 'in use')
        stale = wintray.snapshot()
        self.assertIn('Scan incomplete', stale.tip())
        self.assertIn('130 tokens today', stale.tip())
        self.assertLessEqual(len(stale.tip()), 127)

    def test_refresh_keeps_exact_period_totals_with_one_session_count(self):
        self.populate()
        day = date.today()
        self.cache.replace_usage('hermes', 'ledger', {
            ('x', 'm', str(day - timedelta(days=ago))): (n, 0, 0, 0, 0, n, 1)
            for ago, n in ((-1, 500), (0, 5), (7, 40), (30, 400))})
        statements = []
        reader = wintray.Cache(self.cache.path, readonly=True)
        reader.con.set_trace_callback(statements.append)
        with patch('tl.wintray.Cache', return_value=reader):
            current = wintray.snapshot()
        self.assertEqual(current.sessions, '2 sessions')
        self.assertEqual(current.total, 135)
        labels = {action: label for label, action in current.menu() if action}
        self.assertEqual(labels[7, None], 'Last 7 days\t200')
        self.assertEqual(labels[30, None], 'Last 30 days\t740')
        queries = [sql for sql in statements if 'FROM usage ' in sql]
        self.assertEqual(len(queries), 2, queries)
        self.assertEqual(sum('DISTINCT' in sql for sql in queries), 1, queries)

    def test_worker_coalesces_pending_scans_and_notifies_only_on_scan(self):
        self.populate()
        api = Mock()
        tray = wintray.Tray(api)
        tray.hwnd = 1
        with patch('tl.wintray.threading.Thread') as thread, patch('tl.dashboard.scan', return_value=None) as scan:
            tray.refresh()
            tray.refresh(scan=True)
            tray.refresh(scan=True)
            self.assertEqual(thread.call_count, 1)
            thread.call_args.kwargs['target']()
            tray.finished()
            self.assertEqual(thread.call_count, 2)
            api.refresh_dashboard.assert_not_called()
            thread.call_args.kwargs['target']()
            tray.finished()
            self.assertEqual(thread.call_count, 2)
            scan.assert_called_once()
            api.refresh_dashboard.assert_called_once()
            self.assertIn('130 tokens today', tray.data.tip())

    def test_unreadable_cache_does_not_replace_the_last_good_report(self):
        self.populate()
        tray = wintray.Tray(Mock())
        tray.hwnd = 1
        tray.data = wintray.snapshot()
        with patch('tl.wintray.threading.Thread') as thread, \
                patch('tl.wintray.snapshot', side_effect=OSError('locked')):
            tray.refresh()
            thread.call_args.kwargs['target']()
            tray.finished()
        self.assertIn('130 tokens today', tray.data.tip())
        self.assertIn('cache', tray.data.tip())

    def test_popup_reuses_dashboard_and_readds_the_icon_after_explorer_restarts(self):
        api = Mock(NOTIFY=1, WM_TIMER=2, DONE=3, REFRESH=4)
        tray = wintray.Tray(api)
        tray.icon = Mock(version4=True, taskbar_created=22)
        tray.icon.popup.return_value = (1, 'codex')
        with patch('tl.wintray.subprocess.Popen') as launch:
            tray.handle(api.NOTIFY, 23, 0x1007b)  # WM_CONTEXTMENU, icon id 1
            api.activate_dashboard.assert_called_once_with(1, 'codex')
            tray.handle(api.NOTIFY, 23, 0x10401)  # keyboard activation
            api.activate_dashboard.assert_called_with(None, None)
            launch.assert_not_called()
        tray.handle(22, 0, 0)
        tray.icon.update.assert_called_once_with(tray.data.tip(), restart=True)

    def test_scan_timer_never_overlaps_a_scan_and_read_timer_skips_when_busy(self):
        api = Mock(NOTIFY=1, WM_TIMER=2, DONE=3, REFRESH=4)
        tray = wintray.Tray(api)
        tray.icon = Mock()
        with patch('tl.wintray.threading.Thread') as thread:
            tray.handle(api.WM_TIMER, wintray.SCAN_TIMER, 0)
            tray.handle(api.WM_TIMER, wintray.READ_TIMER, 0)
            tray.handle(api.WM_TIMER, wintray.SCAN_TIMER, 0)
            self.assertEqual(thread.call_count, 1)
            self.assertTrue(tray.scanning)
            self.assertFalse(tray.pending_read or tray.pending_scan)

    def test_empty_machine_skips_the_scanner_until_a_source_appears(self):
        api = Mock(NOTIFY=1, WM_TIMER=2, DONE=3, REFRESH=4)
        tray = wintray.Tray(api)
        tray.hwnd, tray.icon = 1, Mock()
        with patch('tl.wintray.threading.Thread') as thread, patch('tl.dashboard.scan', return_value=None) as scan:
            tray.handle(api.WM_TIMER, wintray.SCAN_TIMER, 0)
            thread.call_args.kwargs['target']()
            tray.finished()
            self.assertIn('No local usage sources', tray.data.tip())
            scan.assert_not_called()
            api.refresh_dashboard.assert_not_called()
            self.populate()
            tray.handle(api.WM_TIMER, wintray.SCAN_TIMER, 0)
            thread.call_args.kwargs['target']()
            tray.finished()
            scan.assert_called_once()
            api.refresh_dashboard.assert_called_once()
            self.assertEqual(tray.data.total, 130)

    def test_dashboard_refresh_replaces_a_queued_tray_scan(self):
        self.populate()
        for first_read in (True, False):
            with self.subTest(first_read=first_read):
                api = Mock(NOTIFY=1, WM_TIMER=2, DONE=3, REFRESH=4)
                api.instance.return_value = nullcontext(1)
                tray = wintray.Tray(api)

                def messages():
                    if not first_read:
                        tray.handle(api.WM_TIMER, wintray.SCAN_TIMER, 0)
                    thread.call_args.kwargs['target']()
                    # The dashboard publishes after the old snapshot but before DONE.
                    self.cache.replace_usage('codex', 'extra', {
                        ('q', 'y', str(date.today())): (5, 0, 0, 0, 0, 5, 1),
                    })
                    tray.handle(api.REFRESH, 0, 0)
                    tray.handle(api.REFRESH, 0, 0)
                    tray.handle(api.DONE, 0, 0)
                    thread.call_args.kwargs['target']()
                    tray.handle(api.DONE, 0, 0)

                api.message_loop.side_effect = messages
                with patch('tl.wintray.threading.Thread') as thread, patch('tl.dashboard.scan', return_value=None) as scan:
                    if first_read:
                        tray.run()
                    else:
                        tray.hwnd, tray.icon = 1, Mock()
                        tray.handle(api.WM_TIMER, wintray.READ_TIMER, 0)
                        messages()
                    scan.assert_not_called()
                    api.refresh_dashboard.assert_not_called()
                    self.assertEqual(thread.call_count, 2)
                    self.assertEqual(tray.data.total, 135)

    def test_launch_forwards_a_filtered_range_without_a_console(self):
        api = Mock()
        api.activate_dashboard.return_value = False
        tray = wintray.Tray(api)
        with patch('tl.wintray.subprocess.CREATE_NO_WINDOW', 123, create=True), \
                patch('tl.wintray.subprocess.Popen') as launch:
            tray.action((1, 'codex'))
        command = wintray.dashboard.cli_command('dashboard', '--days', '1', '--agent', 'codex')
        launch.assert_called_once_with(command, cwd=wintray.dashboard.ROOT, creationflags=123)


@unittest.skipUnless(sys.platform == 'win32', 'Windows message loop')
class TestNativeTray(TlTest):
    def test_icon_payload_version_and_popup_use_real_win32_structures(self):
        import ctypes
        from tl import win32 as api
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(api.NotifyIconData), 976)
        with api.instance('tray', lambda *_: None, self.cache.path) as hwnd:
            icon = api.Icon(hwnd, self.path('missing.ico'))
            self.assertTrue(icon.data.icon)  # shared fallback icon
            with patch.object(icon, 'notify', return_value=True) as notify, \
                    patch.object(api.user, 'TrackPopupMenuEx', return_value=3), \
                    patch.object(api.user, 'SetForegroundWindow'):
                icon.update('TokenLens')
                self.assertTrue(icon.version4)
                icon.update('New numbers')
                self.assertEqual(icon.data.tip, 'New numbers')
                self.assertEqual(icon.popup([('Dashboard', (None, None)), (None, None),
                                             ('Scan now', 'scan')], 0), 'scan')
                icon.close()
                self.assertEqual([c.args[0] for c in notify.call_args_list], [0, 4, 1, 2])

    def test_dashboard_forwards_one_activation_and_ignores_invalid_messages(self):
        from tl import win32 as api
        events = []
        path = self.cache.path
        def open_dashboard(days, agent):
            events.append((days, agent))
        def refreshed():
            events.append('refresh')
            api.user.PostQuitMessage(0)
        self.assertFalse(api.activate_dashboard(db_path=path))
        with api.dashboard_instance(open_dashboard, refreshed, db_path=path) as primary:
            self.assertTrue(primary)
            self.assertFalse(api.activate_dashboard(db_path=self.path('unrelated.db')))
            hwnd = api.find_window('dashboard', path)
            self.assertTrue(hwnd)
            api.user.PostMessageW(hwnd, api.OPEN, 555, 555)
            with api.dashboard_instance(Mock(), Mock(), db_path=path, days=7, agent='codex') as duplicate:
                self.assertFalse(duplicate)
            self.assertTrue(api.refresh_dashboard(path))
            self.assertEqual(api.message_loop(), 0)
        self.assertEqual(events, [(7, 'codex'), 'refresh'])
        self.assertFalse(api.activate_dashboard(db_path=path))

    def test_tray_endpoint_is_per_cache_and_handles_refresh(self):
        from tl import win32 as api
        events = []
        def callback(msg, wp, lp):
            if msg == api.REFRESH:
                events.append(msg)
                api.user.PostQuitMessage(0)
                return 0
        with api.instance('tray', callback, self.cache.path) as hwnd:
            self.assertTrue(hwnd)
            self.assertTrue(api.tray_running(self.cache.path))
            self.assertFalse(api.tray_running(self.path('another.db')))
            self.assertTrue(api.refresh_tray(self.cache.path))
            self.assertEqual(api.message_loop(), 0)
        self.assertEqual(events, [api.REFRESH])
        self.assertFalse(api.tray_running(self.cache.path))
