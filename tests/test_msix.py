"""Check Windows Store package inputs and staging without needing a Windows SDK."""
from importlib.util import find_spec
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import zipfile

from install.windows import msix
from tl import __version__


class TestMsix(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app = self.root / 'Portable 測試'
        self.output = self.root / 'TokenLens.msix'
        for item in ('TokenLens.exe', 'tokenlens-cli.exe', 'start.py', 'tl/style.css',
                     'runtime/bin/libpython3.14.dll', 'runtime/bin/libgtk-4-1.dll',
                     'packages.sha256', 'THIRD-PARTY.txt', 'Quickstart.txt'):
            path = self.app / item
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'test')
        shutil.copyfile(msix.ROOT / 'tl/__init__.py', self.app / 'tl/__init__.py')
        shutil.copyfile(msix.ROOT / 'install/windows/TokenLens.ico', self.app / 'TokenLens.ico')
        shutil.copyfile(msix.ROOT / 'LICENSE', self.app / 'LICENSE.txt')
        self.options = dict(app=self.app, output=self.output, identity_name='Example.TokenLens',
                            publisher='CN=Example', publisher_display_name='Example & Co.')

    def test_never_replaces_a_mismatched_portable_license(self):
        supplied = self.app / 'LICENSE.txt'
        altered = supplied.read_bytes().replace(b'\n', b'\r\n')
        supplied.write_bytes(altered)
        with patch.object(subprocess, 'run') as run, self.assertRaisesRegex(ValueError, 'LICENSE.txt.*match'):
            msix.build(**self.options, makeappx='sdk/MakeAppx.exe')
        run.assert_not_called()
        self.assertEqual(supplied.read_bytes(), altered)
        self.assertFalse(self.output.exists())

    @staticmethod
    def pack_fixture(args, check):
        staging = Path(args[args.index('/d') + 1])
        with zipfile.ZipFile(args[args.index('/p') + 1], 'x') as package:
            for path in staging.rglob('*'):
                if path.is_file():
                    package.write(path, path.relative_to(staging).as_posix())
            package.writestr('AppxBlockMap.xml', b'block map')

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow needed to create MSIX logos')
    def test_only_the_original_110_portable_zip_can_omit_the_license(self):
        supplied = self.app / 'LICENSE.txt'
        supplied.unlink()
        with patch.object(msix, 'version', return_value='1.1.1.0'), self.assertRaisesRegex(ValueError, 'LICENSE.txt'):
            msix.build(**self.options, makeappx='sdk/MakeAppx.exe')
        with patch.object(msix, 'version', return_value='1.1.0.0'), \
                patch.object(subprocess, 'run', side_effect=self.pack_fixture):
            msix.build(**self.options, makeappx='sdk/MakeAppx.exe')
        with zipfile.ZipFile(self.output) as package:
            self.assertEqual(package.read('LICENSE.txt'), (msix.ROOT / 'LICENSE').read_bytes())
        self.assertFalse(supplied.exists())

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow needed to create MSIX logos')
    def test_rejects_a_missing_or_modified_license_in_the_finished_msix(self):
        def altered(args, check):
            staged = Path(args[args.index('/d') + 1]) / 'LICENSE.txt'
            if missing:
                staged.unlink()
            else:
                staged.write_bytes(b'altered license')
            self.pack_fixture(args, check)

        for missing in (True, False):
            with self.subTest(missing=missing), patch.object(subprocess, 'run', side_effect=altered), \
                    self.assertRaisesRegex(ValueError, 'LICENSE.txt'):
                msix.build(**self.options, makeappx='sdk/MakeAppx.exe')
            self.assertFalse(self.output.exists())

    def test_reject_invalid_identity_before_packing(self):
        for option in (dict(identity_name='Token Lens'), dict(identity_name='ab'),
                       dict(identity_name='a' * 51), dict(identity_name='com9'),
                       dict(publisher='Example'), dict(publisher='CN= '),
                       dict(publisher_display_name='  '), dict(publisher_display_name='X' * 257),
                       dict(display_name=''), dict(display_name='X' * 257),
                       dict(display_name='invalid\x01name'), dict(test_package=True),
                       dict(publisher='CN=Example, OID.2.25.311729368913984317654407730594956997722=1')):
            with self.subTest(option=option), self.assertRaises(ValueError):
                msix.build(**(self.options | option))
        for field in ('identity_name', 'publisher', 'publisher_display_name'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                msix.build(**{key: value for key, value in self.options.items() if key != field})

    def test_uses_path_then_newest_numeric_windows_kit(self):
        sdk = self.root / 'Windows Kits/10/bin'
        for name in ('10.0.9.0/x64', '10.0.10.0/x64', '10.0.11.0/x86', 'preview/x64'):
            directory = sdk / name
            directory.mkdir(parents=True)
            (directory / 'makeappx.exe').touch()
        with patch.dict(os.environ, {'ProgramFiles(x86)': str(self.root)}):
            with patch.object(shutil, 'which', return_value=None):
                self.assertEqual(Path(msix.find_makeappx()), sdk / '10.0.10.0/x64/makeappx.exe')
            with patch.object(shutil, 'which', return_value='custom-sdk'):
                self.assertEqual(msix.find_makeappx(), 'custom-sdk')

    def test_test_identity_is_explicit_and_cannot_mix_with_store_options(self):
        with self.assertRaises(ValueError):
            msix.build(self.app, self.output, test_package=True, display_name='Production')
        document = ET.fromstring(msix.manifest(__version__ + '.0', test_package=True))
        identity = document.find('{*}Identity')
        self.assertEqual(identity.get('Name'), 'TokenLens.Test')
        self.assertEqual(identity.get('Publisher'),
                         'CN=TokenLens CI, OID.2.25.311729368913984317654407730594956997722=1')
        self.assertEqual(document.findtext('{*}Properties/{*}DisplayName'), 'TokenLens Test')

    def test_requires_the_matching_portable_build_without_running_it(self):
        source = self.app / 'tl/__init__.py'
        for version in ('0.1.0', '1.65536.1', 'different', '999.22.33'):
            source.write_text(f'raise AssertionError()\n__version__ = "{version}"\n')
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'version'):
                msix.build(**self.options)
        source.unlink()
        with self.assertRaisesRegex(ValueError, '__init__'):
            msix.build(**self.options)

    def test_rejects_missing_runtime_and_unexpected_files(self):
        for name in ('AppxManifest.xml', 'TokenLens.db', 'Assets'):
            extra = self.app / name
            extra.write_bytes(b'original')
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                msix.build(**self.options)
            self.assertEqual(extra.read_bytes(), b'original')
            extra.unlink()
        (self.app / 'runtime/bin/libpython3.14.dll').unlink()
        with self.assertRaisesRegex(ValueError, 'libpython'):
            msix.build(**self.options)

    def test_output_must_be_new_and_outside_source(self):
        self.output.write_bytes(b'original')
        for path in (self.output, self.root / 'test.zip', self.app / 'sub' / 'test.msix'):
            with self.subTest(path=path), self.assertRaises((FileExistsError, ValueError)):
                msix.build(**(self.options | dict(output=path)))
        self.assertEqual(self.output.read_bytes(), b'original')
        self.assertFalse((self.app / 'sub').exists())

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow needed to create MSIX logos')
    def test_refuses_links_to_unrelated_files(self):
        private = self.root / 'unrelated'
        private.write_bytes(b'private')
        try:
            (self.app / 'runtime/extra').symlink_to(private)
        except OSError as exc:
            self.skipTest(f'Links not available on this system: {exc}')
        with patch.object(subprocess, 'run') as run, self.assertRaisesRegex(ValueError, 'extra'):
            msix.build(**self.options, makeappx='sdk/MakeAppx.exe')
        run.assert_not_called()

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow needed to create MSIX logos')
    def test_makeappx_gets_the_desktop_app_cli_and_generated_logos(self):
        from PIL import Image
        label = 'TokenLens & Tools'
        tool = self.root / 'Windows SDK' / 'MakeAppx.exe'

        def inspect(args, check):
            self.assertTrue(check)
            self.assertEqual((Path(args[0]), args[1]), (tool, 'pack'))
            self.assertNotIn('/nv', args)
            staging = Path(args[args.index('/d') + 1])
            self.assertFalse((staging / 'Quickstart.txt').exists())
            for path in self.app.rglob('*'):
                if path.is_file() and path.name != 'Quickstart.txt':
                    self.assertEqual((staging / path.relative_to(self.app)).read_bytes(), path.read_bytes())
            package = ET.parse(staging / 'AppxManifest.xml').getroot()
            identity = package.find('{*}Identity')
            self.assertEqual(identity.attrib, dict(Name='Example.TokenLens', Publisher='CN=Example',
                                                   ProcessorArchitecture='x64', Version=__version__ + '.0'))
            self.assertEqual(package.findtext('{*}Properties/{*}DisplayName'), label)
            self.assertEqual(package.findtext('{*}Properties/{*}PublisherDisplayName'), 'Example & Co.')
            self.assertEqual(package.find('.//{*}TargetDeviceFamily').get('Name'), 'Windows.Desktop')
            self.assertEqual([item.get('Name') for item in package.find('{*}Capabilities')], ['runFullTrust'])
            application, = package.find('{*}Applications')
            self.assertEqual(application.get('Executable'), 'TokenLens.exe')
            uap10 = '{http://schemas.microsoft.com/appx/manifest/uap/windows10/10}'
            self.assertEqual(application.get(uap10 + 'RuntimeBehavior'), 'packagedClassicApp')
            self.assertEqual(application.get(uap10 + 'TrustLevel'), 'mediumIL')
            desktop4 = '{http://schemas.microsoft.com/appx/manifest/desktop/windows10/4}'
            self.assertEqual(application.get(desktop4 + 'SupportsMultipleInstances'), 'true')
            extension, = application.find('{*}Extensions')
            self.assertEqual(extension.get('Category'), 'windows.appExecutionAlias')
            self.assertEqual(extension.get('Executable'), 'tokenlens-cli.exe')
            self.assertEqual(extension.find('{*}AppExecutionAlias').get(desktop4 + 'Subsystem'), 'console')
            self.assertEqual(extension.find('.//{*}ExecutionAlias').get('Alias'), 'tokenlens-cli.exe')
            visual = application.find('{*}VisualElements')
            self.assertEqual(visual.get('DisplayName'), label)
            for size, name in ((50, package.findtext('{*}Properties/{*}Logo')),
                               (44, visual.get('Square44x44Logo')), (150, visual.get('Square150x150Logo'))):
                with Image.open(staging.joinpath(*PureWindowsPath(name).parts)) as logo:
                    self.assertEqual((logo.format, logo.size), ('PNG', (size, size)))
                    self.assertIsNotNone(logo.getbbox())
            self.pack_fixture(args, check)

        with patch.object(subprocess, 'run', side_effect=inspect):
            msix.build(**self.options, display_name=label, makeappx=tool)
        with zipfile.ZipFile(self.output) as package:
            self.assertEqual(package.read('LICENSE.txt'), (msix.ROOT / 'LICENSE').read_bytes())
        self.assertTrue((self.app / 'Quickstart.txt').exists())
        self.assertFalse((self.app / 'AppxManifest.xml').exists())
        self.assertFalse((self.app / 'Assets').exists())
        self.assertEqual(set(self.root.iterdir()), {self.app, self.output})

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow needed to create MSIX logos')
    def test_incomplete_package_is_rejected_even_if_makeappx_succeeds(self):
        def incomplete(args, check):
            with zipfile.ZipFile(args[args.index('/p') + 1], 'x') as package:
                package.writestr('TokenLens.exe', b'incomplete')

        with patch.object(subprocess, 'run', side_effect=incomplete), self.assertRaises(ValueError):
            msix.build(**self.options, makeappx='sdk/MakeAppx.exe')
        self.assertEqual(list(self.root.iterdir()), [self.app])

    @unittest.skipUnless(find_spec('PIL'), 'optional Pillow needed to create MSIX logos')
    def test_makeappx_failure_does_not_leave_an_incomplete_package(self):
        def fail(args, check):
            self.assertEqual(args[0], 'sdk/makeappx.exe')
            Path(args[args.index('/p') + 1]).write_bytes(b'partial')
            raise subprocess.CalledProcessError(1, args)

        with patch.object(msix, 'find_makeappx', return_value='sdk/makeappx.exe'), \
                patch.object(subprocess, 'run', side_effect=fail), self.assertRaises(subprocess.CalledProcessError):
            msix.build(**self.options)
        self.assertEqual(list(self.root.iterdir()), [self.app])
