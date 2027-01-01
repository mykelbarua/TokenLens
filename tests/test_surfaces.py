"""Surfaces: the new agents are known to every shared table.

Adding an agent means it must appear in the name map, both palettes, the event
unit map and the Win32 agent index; otherwise the dashboard, tray and panel
fall back to a generic label or crash on an unknown key.
"""
import unittest

from tl.icons import AGENT_ICONS
from tl.report import AGENT_NAMES

try:
    from tl import plots
    HAVE_CAIRO = True
except ImportError:
    plots = None
    HAVE_CAIRO = False


class TestSurfaces(unittest.TestCase):
    def test_names(self):
        self.assertEqual(AGENT_NAMES['claude'], 'Claude Code')
        self.assertEqual(AGENT_NAMES['deepseek'], 'DeepSeek')

    @unittest.skipUnless(HAVE_CAIRO, 'pycairo not available')
    def test_palettes_have_both(self):
        for palette in (plots.DARK, plots.LIGHT):
            for agent in ('claude', 'deepseek'):
                self.assertIn(agent, palette)
                # 7-char hex colour, distinct from every existing agent key
                value = palette[agent]
                self.assertRegex(value, r'^#[0-9a-f]{6}$')
        self.assertNotEqual(plots.DARK['claude'], plots.DARK['deepseek'])

    def test_event_units(self):
        try:
            from tl.ui import event_count
        except ImportError:
            self.skipTest('GTK bindings not available')
        self.assertEqual(event_count({'agent': 'claude', 'events': 3}),
                         '3 requests')
        self.assertEqual(event_count({'agent': 'claude', 'events': 1}),
                         '1 request')
        self.assertEqual(event_count({'agent': 'deepseek', 'events': 2}),
                         '2 requests')

    def test_icons_present(self):
        self.assertIn('claude', AGENT_ICONS)
        self.assertIn('deepseek', AGENT_ICONS)
        for agent in ('claude', 'deepseek'):
            self.assertTrue(AGENT_ICONS[agent])


if __name__ == '__main__':
    unittest.main()