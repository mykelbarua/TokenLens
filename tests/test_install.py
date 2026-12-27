"""Validate user integration against a temporary home, without touching the desktop."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


@unittest.skipIf(os.name == 'nt', 'requires the GNOME and systemd installer')
class TestInstall(unittest.TestCase):
    def setUp(self):
        ctx = tempfile.TemporaryDirectory(prefix='tokenlens-integration-')
        self.addCleanup(ctx.cleanup)
        self.home = Path(ctx.name)
        self.app = self.home / "My App's folder"
        for directory in ('tl', 'install'):
            shutil.copytree(ROOT / directory, self.app / directory, ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('tokenlens', 'LICENSE'):
            shutil.copy2(ROOT / name, self.app / name)
        self.config, self.data = self.home / 'config', self.home / 'data'
        self.env = dict(os.environ, HOME=str(self.home), TOKENLENS_HOME=str(self.home),
                        TOKENLENS_CACHE=str(self.home / 'cache.db'), XDG_CONFIG_HOME=str(self.config),
                        XDG_DATA_HOME=str(self.data))
        self.script = self.app / 'install/integrate.py'
        self.panel = self.config / 'argos/tokenlens.1m+.sh'

    def install(self, *options):
        return subprocess.check_output([sys.executable, str(self.script), *options],
                                       env=self.env, text=True)

    def test_install_in_custom_location(self):
        self.install('--dry-run')
        self.assertFalse(self.config.exists())
        self.install()
        self.assertTrue(os.access(self.panel, os.X_OK))
        plugin = self.panel.read_text(encoding='utf-8')
        notice = '\n'.join(line.removeprefix('# ') for line in plugin.splitlines())
        self.assertIn((ROOT / 'LICENSE').read_text(encoding='utf-8'), notice)
        status = subprocess.check_output([self.panel], env=self.env, text=True)
        self.assertIn('No local usage sources found', status)
        icons = self.data / 'icons/hicolor'
        for agent in ['codex', 'hermes', 'zcode', 'opencode']:
            image = icons / f'32x32/apps/tokenlens-{agent}.png'
            self.assertEqual(image.read_bytes()[:4], b'\x89PNG')
        for icon in ('tokenlens.svg', 'tokenlens-symbolic.svg'):
            self.assertTrue((icons / 'scalable/apps' / icon).is_file())
        launcher = self.data / 'applications/tokenlens.desktop'
        self.assertIn(f'Exec="{self.app}/tokenlens" dashboard', launcher.read_text())
        self.assertIn('Icon=tokenlens', launcher.read_text())
        if shutil.which('desktop-file-validate'):
            subprocess.run(['desktop-file-validate', str(launcher)], check=True)
        units = self.config / 'systemd/user'
        self.assertIn(f'ExecStart="{self.app}/tokenlens" scan --quiet',
                      (units / 'tokenlens-scan.service').read_text())
        self.assertTrue((units / 'tokenlens-scan.timer').is_file())
        before = self.panel.stat().st_mtime_ns
        self.install()
        self.assertEqual(self.panel.stat().st_mtime_ns, before)

    def test_error_feed_when_cache_is_unreadable(self):
        self.install()
        (self.home / 'cache.db').write_bytes(b'this is not an sqlite file')
        p = subprocess.run([self.panel], env=self.env, text=True, capture_output=True, check=True)
        self.assertIn('Could not read the usage cache', p.stdout)
        self.assertIn('Retry | refresh=true', p.stdout)
        self.assertNotIn('Traceback', p.stderr)
