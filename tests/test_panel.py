"""Argos parses attributes once and then passes the command through bash."""
import io
import os
import shlex
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from tests.helpers import TlTest
from tl.cli import main, read_status


class PanelTest(TlTest):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, TOKENLENS_CACHE=self.cache.path, TOKENLENS_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.today = date.today().isoformat()
        self.source = self.path('.codex')
        os.makedirs(os.path.join(self.source, 'sessions'))
        self.cache.mark_source('codex', self.source, 1, 2, 2)
        self.cache.replace_usage('codex', '/rollout.jsonl', {
            ('x', 'gpt-test', self.today): (40, 10, 50, 0, 0, 100, 1),
            ('y', 'gpt-b', self.today): (60, 0, 0, 0, 0, 60, 1),
            ('x', 'gpt-test', (date.today() - timedelta(days=10)).isoformat()):
                (800, 40, 0, 0, 0, 840, 1),
        })

    def feed(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(['status', '--argos']), 0)
        lines = []
        for line in out.getvalue().splitlines():
            text, _, attrs = line.partition('|')
            label = ''.join(ElementTree.fromstring('<root>' + text + '</root>').itertext())
            attributes = dict(part.split('=', 1) for part in shlex.split(attrs))
            self.assertNotIn('eval', attributes)
            self.assertNotIn('image', attributes)  # incompatible with GNOME 51 Argos
            self.assertFalse(line.startswith('----'))
            lines.append((' '.join(label.split()), attributes))
        return lines

    def test_links_open_the_right_agent_and_period(self):
        app = "/tmp/test's folder/$a; &/tokenlens"
        with patch('tl.cli.SCAN_CMD', app):
            lines = self.feed()
        self.assertEqual(lines[0], ('160', {'iconName': 'tokenlens-symbolic'}))
        codex = [(text, attrs) for text, attrs in lines if 'Codex' in text]
        self.assertEqual(len(codex), 3)
        for (label, attrs), days in zip(codex, ('1', '7', '30')):
            self.assertEqual(attrs['iconName'], 'tokenlens-codex')
            self.assertEqual(attrs['terminal'], 'false')
            self.assertEqual(shlex.split(attrs['bash']), [app, 'dashboard', '--days', days, '--agent', 'codex'])
            self.assertIn('160' if days != '30' else '1.0k', label)
        scan = next(a for t, a in lines if t.startswith('Scan now'))
        self.assertEqual(shlex.split(scan['bash']), [app, 'scan', '--quiet'])
        self.assertEqual(scan['refresh'], 'true')
        self.assertTrue(any('Last 30 days' in t and '1.0k' in t for t, _ in lines))
        self.assertTrue(any(t.startswith('Open dashboard') for t, _ in lines))
        self.assertLess(len(lines), 33)

    def test_minute_refresh_avoids_loading_scanners_and_desktop_dependencies(self):
        code = '''
import sys
from tl.cli import main
assert main(['status', '--argos']) == 0
unused = {'tl.codex', 'tl.collectors', 'tl.dashboard', 'tl.icons', 'tl.ui', 'gi', 'PIL'}
assert not unused.intersection(sys.modules), unused.intersection(sys.modules)
'''
        result = subprocess.run([sys.executable, '-c', code], encoding='utf-8', capture_output=True,
                                cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('iconName=tokenlens-codex', result.stdout)

    def test_menu_combines_longer_windows_and_only_counts_sessions_today(self):
        today = date.fromisoformat(self.today)

        def add(agent, *samples):
            self.cache.replace_usage(agent, 'history', {
                ('x', 'other', str(today - timedelta(days=ago))): (n, 0, 0, 0, 0, n, 1)
                for ago, n in samples})

        add('codex', (0, 5))  # same session as the first model
        add('hermes', (6, 200), (7, 30), (29, 20), (30, 4000), (-1, 9000))
        add('opencode', (7, 500))  # appears in the month only
        add('zcode', (0, 0), (6, 0))
        statements = []
        self.cache.con.set_trace_callback(statements.append)
        feed = read_status(self.cache, mode='argos')
        self.assertIn('2 sessions', feed)
        self.assertNotIn('ZCode', feed)
        week, month = feed.split('Last 7 days')[1].split('Last 30 days')
        self.assertIn('<b>365</b>', week)
        self.assertLess(week.index('Hermes'), week.index('Codex'))
        self.assertNotIn('OpenCode', week)
        self.assertIn('<b>1.8k</b>', month)
        self.assertLess(month.index('Codex'), month.index('OpenCode'))
        self.assertLess(month.index('OpenCode'), month.index('Hermes'))
        queries = [sql for sql in statements if 'FROM usage ' in sql]
        self.assertEqual(len(queries), 2, queries)
        self.assertEqual(sum('DISTINCT' in sql for sql in queries), 1, queries)

    def test_panel_options_still_go_through_the_argument_parser(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(['status', '--argos', '--json'])
        self.assertEqual(error.exception.code, 2)

    def test_cached_only_and_safe_with_unexpected_agent_names(self):
        self.cache.replace_usage('a<b&c|\n--other', '/other', {
            ('s', 'hidden', self.today): (9, 0, 0, 0, 0, 9, 1)})
        with patch('tl.cache.Cache.daily_totals_all', side_effect=AssertionError('computed history')), \
                patch('tl.codex.rollouts', side_effect=AssertionError('read rollouts')):
            lines = self.feed()
        self.assertTrue(any('a<b&c' in t.lower() and 'bash' not in a for t, a in lines))

    def test_source_failure_keeps_totals_and_is_visible(self):
        self.cache.mark_source('codex', self.source, 1, 2, 0, 'busy', 'in use')
        lines = self.feed()
        self.assertEqual(lines[0][0], '160')
        self.assertEqual(lines[0][1]['iconName'], 'dialog-warning-symbolic')
        self.assertTrue(any('Codex' in t and 'scan' in t.lower() for t, _ in lines))
        self.assertTrue(any('Scan now' in t for t, _ in lines))

    def test_tiny_agent_share_is_visible_without_rounding_the_other_to_100(self):
        self.cache.replace_usage('hermes', '/test', {
            ('s', 'a', self.today): (1_000_000, 0, 0, 0, 0, 1_000_000, 1)})
        lines = self.feed()
        self.assertTrue(any('Codex' in t and '<0.1%' in t for t, _ in lines))
        self.assertTrue(any('Hermes' in t and '>99.9%' in t for t, _ in lines))
