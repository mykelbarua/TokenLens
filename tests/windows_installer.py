"""Check Windows setup from a clean test account using an external Python.

Run python tests/windows_installer.py path-to-setup.exe
"""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\TokenLens'


def folder(csidl):
    # Match shell paths used by NSIS, including redirected Start menus.
    path = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, path):
        raise OSError('Could not resolve the Windows user folders')
    return Path(path.value)


def registration():
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0,
                             winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
    except FileNotFoundError:
        return None
    with key:
        return {name: winreg.QueryValueEx(key, name)[0] for name in (
            'InstallLocation', 'DisplayName', 'DisplayVersion',
            'UninstallString', 'QuietUninstallString')}


def check(setup, home):
    license_text = (Path(__file__).resolve().parents[1] / 'LICENSE').read_bytes()
    # CI extracts the matching portable ZIP next to setup before this check.
    portable = setup.parent / 'TokenLens'
    if portable.is_dir():
        assert (portable / 'LICENSE.txt').read_bytes() == license_text
    local = folder(0x1C)
    app = local / 'Programs' / 'TokenLens'
    menu = folder(0x02) / 'TokenLens'
    startup = folder(0x07) / 'TokenLens Tray.lnk'
    data = local / 'TokenLens'
    uninstall = app / 'Uninstall.exe'
    if registration() or any(p.exists() for p in (app, menu, startup, data)):
        raise RuntimeError('Use a clean test account. Existing TokenLens files were left alone.')
    env = dict(os.environ, TOKENLENS_HOME=str(home))
    env.pop('TOKENLENS_CACHE', None)

    def run(*args, code=0):
        result = subprocess.run(args, env=env, timeout=180, cwd=home,
                                capture_output=True, encoding='utf-8', errors='replace')
        if result.returncode != code:
            raise AssertionError((args, result.returncode, result.stdout, result.stderr))
        return result.stdout

    def remove():
        # NSIS normally relaunches itself in the temp folder to remove its own file.
        run(uninstall, '/S')
        deadline = time.monotonic() + 45
        while registration() or uninstall.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError('Windows did not complete the uninstall')
            time.sleep(0.1)

    sentinel = app / 'keep me.txt'
    cache = data / 'tokenlens.db'
    try:
        run(setup, '/S')
        info = registration()
        assert info and info['DisplayName'] == 'TokenLens' and info['DisplayVersion']
        assert Path(info['InstallLocation']) == app
        assert info['UninstallString'] == f'"{uninstall}"'
        assert info['QuietUninstallString'] == f'"{uninstall}" /S'
        assert (app / 'TokenLens.exe').is_file()
        assert (app / 'LICENSE.txt').read_bytes() == license_text
        assert (menu / 'TokenLens.lnk').is_file()
        assert (menu / 'TokenLens Tray.lnk').is_file()
        assert not startup.exists()
        cli = app / 'tokenlens-cli.exe'
        (home / '.codex' / 'sessions').mkdir(parents=True)
        run(cli, 'scan', '--quiet')
        assert cache.is_file() and '0 tokens' in run(cli, 'dashboard', '--check')
        original = cache.read_bytes()
        sentinel.write_bytes(b'unrelated file')
        runtime = next((app / 'runtime' / 'bin').glob('libpython3.*.dll'))
        for binary in (app / 'TokenLens.exe', runtime):
            with binary.open('rb'):
                run(setup, '/S', code=32)
        assert registration() == info and uninstall.is_file()
        run(setup, '/S', '/TRAYSTARTUP')
        assert startup.is_file()
        run(setup, '/S')
        assert startup.is_file() and registration() == info
        assert (app / 'LICENSE.txt').read_bytes() == license_text
        assert cache.read_bytes() == original
        assert 'all PASS' in run(cli, 'audit')
        # Exercise the upgraded executables with the portable smoke test's
        # own synthetic home and cache. The installer fixture must stay intact.
        smoke = Path(__file__).resolve().with_name('windows_bundle.py')
        print(run(sys.executable, '-X', 'utf8', '-B', smoke, app), end='')
        assert cache.read_bytes() == original
        remove()
        assert not startup.exists() and not menu.exists()
        assert [p for p in app.rglob('*') if p.is_file()] == [sentinel]
        assert cache.read_bytes() == original
        print('Windows install, lock handling, upgrade, startup and removal passed.')
    finally:
        if uninstall.is_file() and registration():
            remove()
        for path in (sentinel, cache, data / 'tokenlens.db-shm', data / 'tokenlens.db-wal'):
            path.unlink(missing_ok=True)
        for path in (app, data):
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()


if __name__ == '__main__':
    if os.name != 'nt' or len(sys.argv) != 2:
        sys.exit('Run on Windows with the path to TokenLens setup.')
    with tempfile.TemporaryDirectory(prefix='TokenLens test ') as directory:
        check(Path(sys.argv[1]).resolve(strict=True), Path(directory))
