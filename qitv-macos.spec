# -*- mode: python ; coding: utf-8 -*-
#
# macOS: QiTV.app as one directory inside the bundle, with VLC's own libVLC in it.
#
# The app ships VLC.app's whole libVLC, nothing trimmed (lib/ and plugins/), and needs no VLC
# install:
# - libvlc and libvlccore sit at the bundle's top (Contents/Frameworks, sys._MEIPASS);
# - the plugins sit where that libvlccore looks for them: <its directory>/vlc/plugins;
# - before python-vlc loads, main.py points it at these (services/vlc_bundle.py), since
#   python-vlc prefers /Applications/VLC.app and its plugins when that exists.
# One directory, not one file: a one-file app unpacks into a new directory at every launch,
# and macOS validates each freshly written plugin on its first load (56 s on an Intel Mac);
# inside the .app that happens once.

import os
from pathlib import Path
import re
import tomllib


def read_version():
    # SPECPATH is provided by PyInstaller and points to the spec file directory
    pyproj = Path(SPECPATH) / 'pyproject.toml'
    with pyproj.open('rb') as f:
        return tomllib.load(f)['project']['version']


APP_VERSION = read_version()

VLC_PATH = '/Applications/VLC.app/Contents/MacOS'  # where VLC's installer puts it

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[
        (os.path.join(VLC_PATH, 'lib', '*'), '.'),
        (os.path.join(VLC_PATH, 'plugins', '*'), 'vlc/plugins'),
    ],
    datas=[
        ('pyproject.toml', '.'),  # Include pyproject.toml so version can be read
        ('assets/qitv.png', 'assets'),  # the logo the Library, welcome card and About show
        ('assets/tmdb.png', 'assets'),  # TMDB's logo: About credits it, as its terms ask
        ('assets/qitv-mark.svg', 'assets'),  # QiTV's mark the opening draws (ui/opening_mark.py)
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
    runtime_hooks=[],
    excludes=['sherpa_onnx'],  # 2.9: downloaded with the AI captions model, never bundled
    noarchive=False,
    #https://github.com/pyinstaller/pyinstaller/issues/7851#issuecomment-1677986648
    module_collection_mode={
        'vlc': 'py',
    }
)

# Qt's PDF library comes in only with Qt's image plugin for PDF files (imageformats/qpdf), and
# QiTV opens no PDF: neither ships (8 MB in the macOS app). Qt's web engine, a wheel of its own
# from PySide6 6.12, is never imported, so PyInstaller leaves it out by itself.
QT_PDF = re.compile(r'QtPdf\.framework/|Qt6Pdf|imageformats/(lib)?qpdf\.', re.IGNORECASE)


def ships(entry):
    """False for Qt's PDF library and plugin, and for the links PyInstaller makes to them."""
    return not any(QT_PDF.search(str(part).replace('\\', '/')) for part in entry[:2])


a.binaries = [entry for entry in a.binaries if ships(entry)]
a.datas = [entry for entry in a.datas if ships(entry)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='QiTV',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon='assets/qitv.icns',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='QiTV',
)
app = BUNDLE(
    coll,
    name='QiTV.app',
    icon='assets/qitv.icns',
    bundle_identifier='com.ozankaraali.QiTV',
    version=APP_VERSION,
    info_plist={
        'CFBundleDisplayName': 'QiTV',
        'CFBundleExecutable': 'QiTV',
        'CFBundleIdentifier': 'com.ozankaraali.QiTV',
        'CFBundleInfoDictionaryVersion': '6.0',
        'CFBundleName': 'QiTV',
        'CFBundlePackageType': 'APPL',
        'CFBundleShortVersionString': APP_VERSION,
        'CFBundleVersion': APP_VERSION,
        'LSApplicationCategoryType': 'public.app-category.video',
        'NSHighResolutionCapable': True,
        'NSPrincipalClass': 'NSApplication',
        # 2.8: newer macOS asks before an app reaches the home network (a media server, the
        # phone remote) or browses Bonjour for the TVs it casts to.
        'NSLocalNetworkUsageDescription': (
            'QiTV finds TVs to cast to and reaches your media server and phone remote on your '
            'home network.'
        ),
        'NSBonjourServices': ['_googlecast._tcp'],
        # 2.8.2: macOS asked for the microphone as QiTV's sound started with a Bluetooth
        # speaker connected (its Bluetooth audio plugin, not QiTV, asks): the question says
        # what QiTV does with it.
        'NSMicrophoneUsageDescription': (
            'QiTV never records sound. macOS may ask when QiTV starts its sound while a '
            'Bluetooth audio device is connected; QiTV works the same if you don\'t allow it.'
        ),
        # Finder's Open With lists QiTV for every video, music and playlist type
        # (services/file_types.py's MAC_UTIS, one entry per type). Alternate: installing never
        # takes a default; the Settings buttons make QiTV the default for five videos
        # (MAC_DEFAULT_VIDEO) and three music types (MAC_DEFAULT_MUSIC), never for a playlist.
        'CFBundleDocumentTypes': [
            {
                'CFBundleTypeName': 'Video',
                'CFBundleTypeRole': 'Viewer',
                'LSHandlerRank': 'Alternate',
                'LSItemContentTypes': [
                    'public.mpeg-4',  # mp4
                    'com.apple.m4v-video',  # m4v
                    'org.matroska.mkv',  # mkv
                    'public.avi',  # avi
                    'com.apple.quicktime-movie',  # mov
                    'org.webmproject.webm',  # webm
                    'public.mpeg-2-transport-stream',  # ts (Open With only)
                    'public.avchd-mpeg-2-transport-stream',  # m2ts, mts
                    'public.mpeg',  # mpg, mpeg
                    'com.adobe.flash.video',  # flv
                    'com.microsoft.windows-media-wmv',  # wmv
                    'org.xiph.ogg-video',  # ogv
                    'org.xiph.ogv',  # ogv, as some apps declare it
                ],
            },
            {
                'CFBundleTypeName': 'Audio',
                'CFBundleTypeRole': 'Viewer',
                'LSHandlerRank': 'Alternate',
                'LSItemContentTypes': [
                    'public.mp3',  # mp3
                    'com.apple.m4a-audio',  # m4a
                    'public.mpeg-4-audio',  # m4a: what an m4a is, as other apps claim it
                    'public.aac-audio',  # aac
                    'org.xiph.flac',  # flac
                    'org.xiph.ogg-audio',  # ogg
                    'org.xiph.opus',  # opus
                    'com.microsoft.waveform-audio',  # wav
                    'public.aiff-audio',  # aif, aiff (2.11.1; macOS's own, as is AIFF-C)
                    'public.aifc-audio',  # aifc
                ],
            },
            {
                'CFBundleTypeName': 'Playlist',
                'CFBundleTypeRole': 'Viewer',
                'LSHandlerRank': 'Alternate',
                'LSItemContentTypes': [
                    'public.m3u-playlist',  # m3u, m3u8 (Open With only)
                ],
            },
        ],
        # mkv, ogv, ogg and opus: macOS 13 (the oldest QiTV runs on) doesn't declare them; the
        # identifiers are those other apps use. webm, flv, wmv, m2ts/mts, flac and wav: macOS
        # 13 declares them only as imports itself (CoreTypes, QuickTime Player); these say
        # exactly what it says, for a Mac without them. The other types are the system's own
        # (exported).
        'UTImportedTypeDeclarations': [
            {
                'UTTypeIdentifier': 'org.matroska.mkv',
                'UTTypeDescription': 'Matroska video',
                'UTTypeConformsTo': ['public.movie'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['mkv'],
                    'public.mime-type': ['video/x-matroska'],
                },
            },
            {
                'UTTypeIdentifier': 'org.xiph.ogg-video',
                'UTTypeDescription': 'Ogg video',
                'UTTypeConformsTo': ['public.movie'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['ogv'],
                    'public.mime-type': ['video/ogg'],
                },
            },
            {
                'UTTypeIdentifier': 'org.webmproject.webm',
                'UTTypeDescription': 'WebM video',
                'UTTypeConformsTo': ['public.movie'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['webm'],
                    'public.mime-type': ['video/webm', 'audio/webm'],
                },
            },
            {
                'UTTypeIdentifier': 'com.adobe.flash.video',
                'UTTypeDescription': 'FLV video',
                'UTTypeConformsTo': ['public.movie'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['flv', 'f4v', 'f4p', 'f4a', 'f4b'],
                    'public.mime-type': ['video/x-flv'],
                },
            },
            {
                'UTTypeIdentifier': 'com.microsoft.windows-media-wmv',
                'UTTypeDescription': 'WMV video',
                'UTTypeConformsTo': ['public.movie', 'com.microsoft.advanced-systems-format'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['wmv'],
                    'public.mime-type': ['video/x-ms-wmv'],
                },
            },
            {
                # a transport stream (which is a public.movie), as QuickTime Player says
                'UTTypeIdentifier': 'public.avchd-mpeg-2-transport-stream',
                'UTTypeDescription': 'M2TS video',
                'UTTypeConformsTo': ['public.mpeg-2-transport-stream'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['mts', 'm2ts'],
                },
            },
            {
                'UTTypeIdentifier': 'org.xiph.ogg-audio',
                'UTTypeDescription': 'Ogg audio',
                'UTTypeConformsTo': ['public.audio'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['ogg', 'oga'],
                    'public.mime-type': ['audio/ogg'],
                },
            },
            {
                'UTTypeIdentifier': 'org.xiph.opus',
                'UTTypeDescription': 'Opus audio',
                'UTTypeConformsTo': ['public.audio'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['opus'],
                },
            },
            {
                'UTTypeIdentifier': 'org.xiph.flac',
                'UTTypeDescription': 'FLAC audio',
                'UTTypeConformsTo': ['public.audio'],
                'UTTypeTagSpecification': {
                    'public.filename-extension': ['flac'],
                    'public.mime-type': ['audio/flac'],
                },
            },
            {
                'UTTypeIdentifier': 'com.microsoft.waveform-audio',
                'UTTypeDescription': 'Waveform audio',
                'UTTypeConformsTo': ['public.audio'],
                'UTTypeTagSpecification': {
                    'com.apple.ostype': ['.WAV', 'WAVE'],
                    'public.mime-type': [
                        'audio/vnd.wave',
                        'audio/wav',
                        'audio/wave',
                        'audio/x-wav',
                    ],
                    'public.filename-extension': ['wav', 'wave', 'bwf'],
                },
            },
        ],
    }
)
