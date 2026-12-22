# -*- mode: python ; coding: utf-8 -*-

import os
from pathlib import Path
import re
import tomllib
from PyInstaller.building.build_main import Analysis, PYZ, EXE, BUNDLE
from PyInstaller.building.splash import Splash


def read_version():
    # SPECPATH is provided by PyInstaller and points to the spec file directory
    pyproj = Path(SPECPATH) / 'pyproject.toml'
    with pyproj.open('rb') as f:
        return tomllib.load(f)['project']['version']


APP_VERSION = read_version()

VLC_PATH = '/usr/lib/x86_64-linux-gnu'  # Default path on Ubuntu

# Find the exact SONAME versions of libvlc and libvlccore deterministically (e.g. libvlc.so.5).
def _find_soname(directory, prefix):
    matches = sorted(f for f in os.listdir(directory) if f.startswith(prefix))
    sonames = [f for f in matches if re.fullmatch(re.escape(prefix) + r'\.\d+', f)]
    return sonames[0] if sonames else (matches[0] if matches else prefix)


libvlc_version = _find_soname(VLC_PATH, "libvlc.so")
libvlccore_version = _find_soname(VLC_PATH, "libvlccore.so")

# Find libxcb-cursor (required by Qt xcb platform plugin on many distros); pass through
# Analysis(binaries=...) so PyInstaller also scans and bundles its transitive xcb deps.
xcb_cursor_binaries = [
    (os.path.join(VLC_PATH, file), '.')
    for file in sorted(os.listdir(VLC_PATH))
    if file.startswith("libxcb-cursor.so")
]

a = Analysis(
    ['main.py'],
    pathex=[VLC_PATH],
    binaries=[
        # libVLC 3 on Linux looks for plugins in <libvlccore's directory>/vlc/plugins, and
        # the bundled libvlccore sits at the bundle's top (VLC's own layout under VLC_PATH).
        (os.path.join(VLC_PATH, 'vlc/plugins/*'), 'vlc/plugins'),
        (os.path.join(VLC_PATH, libvlc_version), '.'),
        (os.path.join(VLC_PATH, libvlccore_version), '.'),
        *xcb_cursor_binaries,
    ],
    datas=[
        ('pyproject.toml', '.'),  # Include pyproject.toml so version can be read
        ('assets', 'assets'),  # Include icons and desktop file
        # QiTV's license, and those of what the app ships (VLC, Qt, Python libraries).
        ('LICENSE', '.'),
        ('THIRD-PARTY-NOTICES.md', '.'),
        # The texts in each language (services/i18n.py). Qt's own (qtbase_<code>.qm, its
        # buttons and file dialogs) come with PyInstaller's QtCore hook, under
        # PySide6/Qt/translations.
        ('i18n/*.json', 'i18n'),
        # The phone remote's page (services/remote/hub.py serves it on the home network).
        ('services/remote/web', 'remote_web'),
        # 2.17.5: the Turkish word list of the captions' second reading
        # (services/captions/known_words.py).
        ('services/captions/data/tr_words.bloom', 'captions_data'),
        ('licenses', 'licenses'),
    ],
    hiddenimports=[
        # What meteorjson's compiled module imports (PyInstaller has a hook for orjson only).
        'uuid', 'zoneinfo', 'enum', 'json', 'dataclasses',
        'segno',  # the phone remote's pairing QR (imported where it is drawn)
        # The live time-shift helper process (spawned) and what its source imports.
        'services.live.worker',
        # 2.9: the AI captions process (spawned); the speech runtime itself is downloaded
        # by the user with the model and put on that process's path, never bundled.
        'services.captions.worker',
        'services.captions.decoder',
        # Plan 4: the audio screen's visualizer helper (spawned) and its levels.
        'services.visualizer.helper',
        'services.levels',
        'm3u8',
        'Cryptodome.Cipher.AES',
        # Loaded on first use (services/lazy_import.py): no import statement names them.
        'aiohttp',
        'asyncio',
        'requests',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['sherpa_onnx'],  # 2.9: downloaded with the AI captions model, never bundled
    noarchive=False,
    # If using a custom path for VLC, ensure you include the libvlc libraries
    module_collection_mode={
        'vlc': 'py',
    }
)

# Qt's PDF library comes in only with Qt's image plugin for PDF files (imageformats/qpdf), and
# QiTV opens no PDF: neither ships (8 MB in the macOS app). Also exclude VLC's Qt 5 GUI plugin
# (gui/libqt_plugin.so) so Ubuntu's Qt 5 never loads inside our Qt 6 process.
EXCLUDED_LIBS = re.compile(
    r'QtPdf\.framework/|Qt6Pdf|imageformats/(lib)?qpdf\.|vlc/plugins/gui/libqt_plugin\.so',
    re.IGNORECASE,
)


def ships(entry):
    """False for excluded libraries/plugins and for the links PyInstaller makes to them."""
    return not any(EXCLUDED_LIBS.search(str(part).replace('\\', '/')) for part in entry[:2])


a.binaries = [entry for entry in a.binaries if ships(entry)]
a.datas = [entry for entry in a.datas if ships(entry)]

pyz = PYZ(a.pure)

# PyInstaller's bootloader splash: QiTV's tile with its mark's outline drawn whole, 100 px
# (scripts/render_splash.py renders it first: its corners keyed out on Windows, the tile's
# colour on Linux), from the double-click while the one file unpacks, before Python runs. On top
# of everything until main.py closes it, once the splash helper's window stands over it: the
# same tile and glyph in the same place (ui/splash_helper.py centres as Tk's script does here,
# on the primary screen; Tk's default centres on X11's whole virtual screen), filling as its
# light comes in.
class RoundedSplash(Splash):
    """PyInstaller's splash with the tile's corners left out. Tk on X11 has no transparency,
    so build/splash.tcl (scripts/render_splash.py writes it beside the image) ends the script
    the bootloader runs: it shows the still through a few windows that together are the tile's
    rounded shape."""

    def generate_script(self):
        rounding = Path('build/splash.tcl').read_text(encoding='utf-8')
        script = super().generate_script() + '\n' + rounding
        # As PyInstaller does: the file it keeps is the script that runs.
        Path(self.script_name).write_text(script, encoding='utf-8')
        return script


splash = RoundedSplash(
    'build/splash.png',
    binaries=a.binaries,
    datas=a.datas,
    text_pos=None,
    always_on_top=True,
    center='primary',
)

exe = EXE(
    pyz,
    a.scripts,
    splash,
    splash.binaries,
    a.binaries,
    a.datas,
    [],
    name='qitv',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,  # Set to False if you want to suppress the console
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
