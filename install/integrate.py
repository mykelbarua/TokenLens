#!/usr/bin/env python3
"""Install per-user desktop assets pointing to this checkout. No system-wide writes."""
import argparse
import base64
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from textwrap import indent

TEMPLATES = Path(__file__).resolve().parent
ROOT = TEMPLATES.parent
sys.path.insert(0, str(ROOT))
from tl.icons import AGENT_ICONS


def _desktop_quote(path):
    # Desktop entries decode string escapes before parsing the Exec line.
    text = ''.join(('\\' if ch in ('"', '$', chr(96), '\\') else '') + ch for ch in path)
    return '"' + text.replace('\\', '\\\\').replace('%', '%%') + '"'


def files(config, data):
    binary = str(ROOT / 'tokenlens')
    if any(c in binary for c in '\r\n'):
        raise ValueError('The checkout path must fit on one line.')
    icons = data / 'icons/hicolor'
    for agent, png in AGENT_ICONS.items():
        yield icons / f'32x32/apps/tokenlens-{agent}.png', base64.b64decode(png), 0o644
    for asset in ('tokenlens.svg', 'tokenlens-symbolic.svg'):
        yield icons / 'scalable/apps' / asset, (ROOT / 'tl' / asset).read_bytes(), 0o644
    launcher = (TEMPLATES / 'tokenlens.desktop').read_text().replace(
        'Exec=tokenlens ', 'Exec=' + _desktop_quote(binary) + ' ')
    yield data / 'applications/tokenlens.desktop', launcher.encode(), 0o644
    units = config / 'systemd/user'
    systemd_path = binary.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$')
    service = (TEMPLATES / 'tokenlens-scan.service').read_text().replace(
        '%h/tokenlens/tokenlens', f'"{systemd_path}"')
    yield units / 'tokenlens-scan.service', service.encode(), 0o644
    yield units / 'tokenlens-scan.timer', (TEMPLATES / 'tokenlens-scan.timer').read_bytes(), 0o644
    plugin = (TEMPLATES / 'tokenlens.1m+.sh').read_text().replace(
        'program="$HOME/tokenlens/tokenlens"', 'program=' + shlex.quote(binary))
    # Keep the notice with the copied script, after its executable shebang.
    notice = indent((ROOT / 'LICENSE').read_text(encoding='utf-8'), '# ')
    plugin = plugin.replace('\n', '\n' + notice + '\n', 1)
    yield config / 'argos/tokenlens.1m+.sh', plugin.encode(), 0o755


def write_file(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.tokenlens-', delete=False) as tmp:
        try:
            tmp.write(content)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='preview changes without writing')
    args = parser.parse_args()
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    icons_changed = False
    for path, content, mode in files(config, data):
        if path.is_file() and path.read_bytes() == content and path.stat().st_mode & 0o777 == mode:
            continue
        print('Would install' if args.dry_run else 'Installing', path)
        if not args.dry_run:
            write_file(path, content, mode)
            icons_changed |= data / 'icons' in path.parents
    if icons_changed:
        utility = shutil.which('gtk4-update-icon-cache') or shutil.which('gtk-update-icon-cache')
        if utility:
            subprocess.run([utility, '-tf', str(data / 'icons/hicolor')], check=True)
    if not args.dry_run:
        print('To activate the timer, run systemctl --user daemon-reload and systemctl --user enable --now tokenlens-scan.timer')
    return 0


if __name__ == '__main__':
    sys.exit(main())
