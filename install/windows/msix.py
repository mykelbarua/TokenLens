"""Pack an extracted Windows x64 TokenLens build for the Microsoft Store or local testing."""
import argparse
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from xml.etree import ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
UNSIGNED_OID = '2.25.311729368913984317654407730594956997722'
LOGOS = {'StoreLogo': 50, 'Square44x44Logo': 44, 'Square150x150Logo': 150}
FILES = ('TokenLens.exe', 'tokenlens-cli.exe', 'TokenLens.ico', 'start.py', 'packages.sha256',
         'THIRD-PARTY.txt', 'tl/__init__.py', 'tl/style.css', 'runtime/bin/libpython3.14.dll',
         'runtime/bin/libgtk-4-1.dll')


def find_makeappx():
    tool = shutil.which('makeappx.exe')
    if tool:
        return tool
    base = os.getenv('ProgramFiles(x86)')
    if base:
        sdk = Path(base) / 'Windows Kits/10/bin'
        candidates = {tuple(map(int, path.parent.parent.name.split('.'))): path
                      for path in sdk.glob('*/x64/makeappx.exe')
                      if re.fullmatch(r'\d+\.\d+\.\d+\.\d+', path.parent.parent.name) and path.is_file()}
        if candidates:
            return candidates[max(candidates)]
    raise FileNotFoundError('Install the Windows SDK or specify --makeappx PATH.')


def version(folder):
    source = (folder / 'tl/__init__.py').read_text(encoding='utf-8')
    match = re.search(r'^__version__ = "([1-9][0-9]*\.[0-9]+\.[0-9]+)"$', source, re.MULTILINE)
    if not match or any(int(part) > 65535 for part in match[1].split('.')):
        raise ValueError(f'Invalid MSIX version in {folder / "tl/__init__.py"}')
    return match[1] + '.0'  # The Store reserves the revision field.


def manifest(package_version, *, identity_name=None, publisher=None, publisher_display_name=None,
             display_name=None, test_package=False):
    if test_package:
        if any(field is not None for field in (identity_name, publisher, publisher_display_name, display_name)):
            raise ValueError('--test-package cannot be combined with Store identity or display options.')
        # Windows 11's special unsigned test identity can never be a Store identity.
        identity_name, publisher = 'TokenLens.Test', f'CN=TokenLens CI, OID.{UNSIGNED_OID}=1'
        publisher_display_name, display_name = 'TokenLens CI', 'TokenLens Test'
    else:
        if (not re.fullmatch(r'[A-Za-z0-9.-]{3,50}', identity_name or '') or
                re.fullmatch(r'CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]', identity_name, re.I)):
            raise ValueError('Supply the Partner Center Package/Identity/Name with --identity-name.')
        if not re.fullmatch(r'CN=\S.*', publisher or '') or UNSIGNED_OID in publisher:
            raise ValueError('Supply the Partner Center Package/Identity/Publisher with --publisher.')
        if display_name is None:
            display_name = 'TokenLens'
    for key, value, limit in (('publisher', publisher, 8192), ('publisher-display-name', publisher_display_name, 256),
                              ('display-name', display_name, 256)):
        if not value or not value.strip() or len(value) > limit or re.search(r'[\x00-\x1f]', value):
            raise ValueError(f'Supply a valid --{key}.')

    ns = 'http://schemas.microsoft.com/appx/manifest/'
    package = ET.Element('Package', {
        'xmlns': ns + 'foundation/windows10', 'xmlns:uap': ns + 'uap/windows10',
        'xmlns:uap5': ns + 'uap/windows10/5', 'xmlns:uap10': ns + 'uap/windows10/10',
        'xmlns:desktop4': ns + 'desktop/windows10/4', 'xmlns:rescap': ns + 'foundation/windows10/restrictedcapabilities',
        'IgnorableNamespaces': 'uap uap5 uap10 desktop4 rescap',
    })
    add = ET.SubElement
    add(package, 'Identity', Name=identity_name, Publisher=publisher, Version=package_version, ProcessorArchitecture='x64')
    properties = add(package, 'Properties')
    add(properties, 'DisplayName').text = display_name
    add(properties, 'PublisherDisplayName').text = publisher_display_name
    add(properties, 'Logo').text = r'Assets\StoreLogo.png'
    add(add(package, 'Resources'), 'Resource', Language='en-US')
    add(add(package, 'Dependencies'), 'TargetDeviceFamily', Name='Windows.Desktop',
        MinVersion='10.0.19041.0', MaxVersionTested='10.0.26100.0')
    app = add(add(package, 'Applications'), 'Application', {
        'Id': 'TokenLens', 'Executable': 'TokenLens.exe',
        'uap10:RuntimeBehavior': 'packagedClassicApp', 'uap10:TrustLevel': 'mediumIL',
        # Console aliases require multiple processes. TokenLens coordinates GUI instances itself.
        'desktop4:SupportsMultipleInstances': 'true',
    })
    add(app, 'uap:VisualElements', DisplayName=display_name, BackgroundColor='transparent',
        Description='View local token usage for Codex, Hermes, OpenCode and ZCode.',
        Square44x44Logo=r'Assets\Square44x44Logo.png', Square150x150Logo=r'Assets\Square150x150Logo.png')
    alias = add(add(app, 'Extensions'), 'uap5:Extension', Category='windows.appExecutionAlias',
                Executable='tokenlens-cli.exe', EntryPoint='Windows.FullTrustApplication')
    console = add(alias, 'uap5:AppExecutionAlias', {'desktop4:Subsystem': 'console'})
    add(console, 'uap5:ExecutionAlias', Alias='tokenlens-cli.exe')
    add(add(package, 'Capabilities'), 'rescap:Capability', Name='runFullTrust')
    ET.indent(package)
    return ET.tostring(package, encoding='utf-8', xml_declaration=True)


def exclude_portable(directory, names):
    # Never follow links or Windows junctions into files outside the extracted ZIP.
    for name in names:
        path = Path(directory) / name
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f'Unexpected link in portable build: {path}')
    # The portable instructions describe a different install and uninstall lifecycle.
    return {'Quickstart.txt'}


def build(app, output, *, makeappx=None, **identity):
    app, output = app.resolve(), output.resolve()
    if output.suffix.lower() != '.msix' or output.is_relative_to(app):
        raise ValueError('Use an --output .msix file outside the extracted TokenLens folder.')
    if output.exists():
        raise FileExistsError(f'Output already exists: {output}')
    for name in FILES:
        if not (app / name).is_file():
            raise ValueError(f'Missing {name}. Extract the complete TokenLens portable ZIP.')
    expected = {name.split('/')[0] for name in FILES} | {'Quickstart.txt', 'LICENSE.txt'}
    for item in app.iterdir():
        if item.name not in expected:
            raise ValueError(f'Unexpected {item.name}. Use a clean extraction of the portable ZIP.')
    package_version = version(app)
    if package_version != version(ROOT):
        raise ValueError('The portable build version must match this checkout.')
    license_bytes = (ROOT / 'LICENSE').read_bytes()
    supplied = app / 'LICENSE.txt'
    if supplied.exists():
        if supplied.is_symlink() or not supplied.is_file() or supplied.read_bytes() != license_bytes:
            raise ValueError('Portable LICENSE.txt must match the checkout LICENSE.')
    elif package_version != '1.1.0.0':
        raise ValueError('Missing LICENSE.txt. Extract the complete TokenLens portable ZIP.')
    document = manifest(package_version, **identity)
    makeappx = makeappx or find_makeappx()
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError('Install Pillow to create the Store icons.') from exc

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / 'app'
        shutil.copytree(app, stage, ignore=exclude_portable)
        # The original v1.1.0 ZIP predates the addition of LICENSE.txt.
        if not (stage / 'LICENSE.txt').exists():
            (stage / 'LICENSE.txt').write_bytes(license_bytes)
        (stage / 'AppxManifest.xml').write_bytes(document)
        (stage / 'Assets').mkdir()
        with Image.open(stage / 'TokenLens.ico') as icon:
            for name, size in LOGOS.items():
                icon.resize((size, size), Image.Resampling.LANCZOS).save(stage / 'Assets' / (name + '.png'))
        pending = Path(temp) / 'package.msix'
        subprocess.run([makeappx, 'pack', '/d', stage, '/p', pending, '/no'], check=True)
        with zipfile.ZipFile(pending) as package:
            names = set(package.namelist())
            required = {'AppxManifest.xml', 'AppxBlockMap.xml', *FILES, *(f'Assets/{name}.png' for name in LOGOS)}
            if not required.issubset(names) or 'AppxSignature.p7x' in names:
                raise ValueError('Expected a complete, unsigned MSIX package.')
            if 'LICENSE.txt' not in names or package.read('LICENSE.txt') != license_bytes:
                raise ValueError('The MSIX must include LICENSE.txt matching the checkout LICENSE.')
            if ET.fromstring(package.read('AppxManifest.xml')).find('{*}Identity').attrib != (
                    ET.fromstring(document).find('{*}Identity').attrib):
                raise ValueError('Packaged identity does not match the requested identity.')
        pending.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True, help='Extracted TokenLens folder')
    parser.add_argument('--output', type=Path, required=True, help='New .msix outside that folder')
    parser.add_argument('--identity-name', help='Partner Center Package/Identity/Name')
    parser.add_argument('--publisher', help='Partner Center Package/Identity/Publisher, including CN=')
    parser.add_argument('--publisher-display-name', help='Partner Center Package/Properties/PublisherDisplayName')
    parser.add_argument('--display-name', help='Reserved Store name (default TokenLens)')
    parser.add_argument('--makeappx', help='Override the MakeAppx.exe from PATH or the Windows SDK')
    parser.add_argument('--test-package', action='store_true', help='Use a fixed Windows 11 test identity only')
    options = parser.parse_args()
    try:
        build(**vars(options))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        parser.exit(1, f'{exc}\n')
    print('Created unsigned', 'test package' if options.test_package else 'Store submission', options.output)
