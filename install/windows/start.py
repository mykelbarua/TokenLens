"""Entry point for the two isolated Windows launchers."""
import os
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
runtime = root / 'runtime'
sys.path.insert(0, str(root))
if sys.argv[1:2] == ['dashboard'] and '--check' not in sys.argv:
    # Use this bundle's GTK even when launched from a different MSYS2 shell.
    os.environ.pop('PYGI_DLL_PATH', None)  # PyGObject locates the adjacent runtime itself.
    # Use the bundled FreeType renderer. Win32 glyphs can be clipped when
    # DirectWrite is unavailable or only partially implemented.
    os.environ.setdefault('PANGOCAIRO_BACKEND', 'fc')
    os.environ.update(
        GDK_BACKEND='win32',
        GI_TYPELIB_PATH=str(runtime / 'lib/girepository-1.0'),
        XDG_DATA_DIRS=str(runtime / 'share'),
        GSETTINGS_SCHEMA_DIR=str(runtime / 'share/glib-2.0/schemas'),
        GDK_PIXBUF_MODULE_FILE=str(runtime / 'lib/gdk-pixbuf-2.0/2.10.0/loaders.cache'),
    )

from tl.cli import main

sys.exit(main())
