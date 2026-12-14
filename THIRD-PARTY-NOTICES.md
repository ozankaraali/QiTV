# Third-party notices

QiTV is licensed under the MIT license (see `LICENSE`). The packaged apps (the downloads on the
Releases page) also contain the software below, each under its own license. This file, `LICENSE`
and the `licenses/` folder are inside every packaged app.

## VLC (libVLC and its plugins)

- libVLC and libVLCcore: GNU Lesser General Public License, version 2.1 or later
  (LGPL-2.1-or-later). Some VLC plugins: GNU General Public License, version 2 or later
  (GPL-2.0-or-later).
- QiTV ships VLC unchanged. On macOS (from VLC.app) and Windows (from VLC's installer) it is
  VideoLAN's own build of the current 3.0 release when the app is built (now 3.0.24). On Linux
  it is the distribution's libVLC packages the app is built with (Ubuntu 24.04's 3.0.20, with
  Ubuntu's patches).
- Source code: <https://www.videolan.org/vlc/> and <https://code.videolan.org/videolan/vlc>.
- License texts: `licenses/vlc/COPYING` (GPL-2.0) and `licenses/vlc/COPYING.LIB` (LGPL-2.1),
  VLC's own copies from its 3.0.20 source (3.0.24's are the same).
- Casting to a Chromecast, and finding the devices on the network, are VLC's own (its
  renderer and service-discovery modules, part of the build above); QiTV uses no Google Cast
  SDK.

## Qt and Qt for Python (PySide6, shiboken6)

- Their packages state "LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only"; QiTV uses them under the
  GNU Lesser General Public License, version 3 (LGPLv3).
- Source code: <https://download.qt.io/official_releases/QtForPython/> and
  <https://code.qt.io/>.
- License texts: `licenses/qt/LGPL-3.0.txt` and `licenses/qt/GPL-3.0.txt` (the LGPLv3 adds
  permissions to the GPLv3, so both apply).

## Python runtime

The apps contain the CPython 3.14 interpreter and standard library as `uv` installs it in the
release job: the CPython 3.14 release it resolves then, in python-build-standalone's build of
it. The versions in the table below are those of the build these notices were last checked
against, CPython 3.14.8 in python-build-standalone release 20261009; an app built from a later
build carries the versions that build has. On macOS and Linux the build links the libraries
below into the interpreter (`libpython`); on Windows they are separate files, and the app
contains those of the modules QiTV uses. On Linux, Berkeley DB is a separate module QiTV does
not use: it is not in the apps. Tcl/Tk is in the Windows and Linux apps for PyInstaller's
start-up splash only (the Tcl and Tk libraries and a few of their scripts): its bootloader shows
the still of QiTV's mark with them while the app unpacks. On Linux that build links the X11
client libraries Tk draws with (libX11, libxcb and libXau) into its Tk library, so they are in
the Linux app too. QiTV's code doesn't use tkinter, and the macOS app has no Tcl/Tk.

| Component | Version, as last checked | License, as its source states it | Text | Platforms |
| --- | --- | --- | --- | --- |
| CPython | 3.14.8 | Python Software Foundation License Version 2 (PSF-2.0); its LICENSE also carries the older BeOpen, CNRI and CWI terms | `licenses/python/CPython.txt` (the installed Python's `lib/python3.14/LICENSE.txt`) | all |
| Software CPython incorporates (HACL\*, mimalloc and others) | 3.14.8 | each as listed | `licenses/python/CPython-incorporated-software.rst` (CPython 3.14.8's `Doc/license.rst`) | all |
| OpenSSL | 3.5.9 | Apache-2.0 | `licenses/python/OpenSSL.txt` (its `LICENSE.txt`) | all |
| libffi | 3.8.0; on Windows 3.4.7 (CPython's own copy) | MIT | `licenses/python/libffi.txt` (3.8.0's `LICENSE`; 3.4.7's has the same terms) | all |
| bzip2 | 1.0.8 | its own BSD-style license (SPDX: bzip2-1.0.6) | `licenses/python/bzip2.txt` (its `LICENSE`) | all |
| xz (liblzma) | 5.8.4 | 0BSD | `licenses/python/liblzma.txt` (its `COPYING.0BSD`) | all |
| SQLite | 3.53.1 | public domain: no license text (<https://sqlite.org/copyright.html>) | none | all |
| Expat | 2.9.0; on Windows 2.8.5 (CPython's own copy) | MIT | `licenses/python/expat.txt` (2.9.0's `COPYING`) | all |
| mpdecimal (libmpdec) | 4.0.0 | BSD-2-Clause | `licenses/python/mpdecimal.txt` (its `COPYRIGHT.txt`) | all |
| Zstandard | 1.5.7 | BSD-3-Clause (zstd is BSD or GPLv2; used under the BSD license) | `licenses/python/zstd.txt` (its `LICENSE`) | all |
| zlib | 1.3.2 | Zlib | `licenses/python/zlib.txt` (its `LICENSE`) | Linux (macOS uses the system's) |
| zlib-ng | 2.2.4 | Zlib | `licenses/python/zlib-ng.txt` (its `LICENSE.md`) | Windows |
| ncurses | 6.5 | X11 (MIT-style) | `licenses/python/ncurses.txt` (its `COPYING`) | Linux (macOS uses the system's) |
| libedit | 20240808-3.1 | BSD-3-Clause | `licenses/python/libedit.txt` (its `COPYING`) | Linux (macOS uses the system's) |
| libuuid | 1.0.3 | BSD-3-Clause | `licenses/python/libuuid.txt` (its `COPYING`, and the license its `uuid.h` states) | macOS, Linux |
| Tcl/Tk | 9.0.4 | TCL (the BSD-style terms of each one's `license.terms`) | `licenses/python/Tcl.txt` and `licenses/python/Tk.txt` (Tcl's and Tk's 9.0.4 `license.terms`) | Windows, Linux |
| libX11 | 1.8.13 | MIT and X11 (MIT-style terms of its many authors, as its `COPYING` lists them) | `licenses/python/libX11.txt` (its `COPYING`, python-build-standalone's copy) | Linux (inside Tk) |
| libxcb | 1.17.0 | MIT (X11 style) | `licenses/python/libxcb.txt` (its `COPYING`, python-build-standalone's copy) | Linux (inside Tk) |
| libXau | 1.0.12 | MIT (X11 style) | `licenses/python/libXau.txt` (its `COPYING`, python-build-standalone's copy) | Linux (inside Tk) |

- Source code: <https://www.python.org/downloads/source/>, and the build at
  <https://github.com/astral-sh/python-build-standalone>, whose release the app was built with
  (20261009 when these notices were last checked) names each library's source and checksum.
- The texts come from the installed Python where it has them (`CPython.txt`), from
  python-build-standalone's release for the X11 libraries (it ships each one's `COPYING`), and
  otherwise from each project's own release of that version.

## The phone remote's page

The page QiTV serves to a phone (`services/remote/web/`) bundles these JavaScript libraries,
rebuilt from their npm releases by `scripts/remote_vendor.sh`.

| Component | Version | License | Text |
| --- | --- | --- | --- |
| noble-curves | 2.4.0 | MIT | `licenses/web/noble-curves.txt` |
| noble-ciphers | 2.4.0 | MIT | `licenses/web/noble-ciphers.txt` |
| noble-hashes | 2.4.0 | MIT | `licenses/web/noble-hashes.txt` |
| jsQR | 1.4.0 | Apache-2.0 | `licenses/web/jsQR.txt` |

## Python libraries

Each license as the installed package's metadata states it.

QiTV's own dependencies:

| Library | License |
| --- | --- |
| aiohttp | Apache-2.0 AND MIT |
| m3u8 | MIT |
| mpv | GPLv2+ or LGPLv2.1+ |
| orjson | MPL-2.0 AND (Apache-2.0 OR MIT) |
| packaging | Apache-2.0 OR BSD-2-Clause |
| pycryptodomex | BSD, Public Domain |
| PyQtDarkTheme-fork | MIT |
| PySide6 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| python-vlc | LGPL-2.1+ |
| requests | Apache-2.0 |
| segno | BSD License |
| tzlocal | MIT |
| urllib3 | MIT |

The libraries they need (as `uv.lock` resolves them):

| Library | License |
| --- | --- |
| aiodns | MIT |
| aiohappyeyeballs | PSF-2.0 |
| aiosignal | Apache 2.0 |
| attrs | MIT |
| brotli | MIT |
| certifi | MPL-2.0 |
| cffi | MIT-0 |
| charset-normalizer | MIT |
| darkdetect | BSD-3-Clause |
| frozenlist | Apache-2.0 |
| idna | BSD-3-Clause |
| multidict | Apache-2.0 |
| propcache | Apache-2.0 |
| pycares | MIT |
| pycparser | BSD-3-Clause |
| PySide6_Addons | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| PySide6_Essentials | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| shiboken6 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| tzdata (Windows only) | Apache-2.0 |
| yarl | Apache-2.0 |

QiTV 1.14.x bundled MPV (GPLv3); 2.0 does not. The `mpv` library above only lets QiTV hand a
stream to an MPV player you installed yourself ("Play in MPV").

## Downloaded for AI captions (not in the packaged apps)

AI captions run a speech model on your computer and, once you pick a language under
**Translate to**, a translation model too. Nothing of them ships with QiTV: when you first turn
AI captions on, or first pick a language to translate them into, QiTV downloads, from their
publishers' own servers, and checks against pinned SHA-256 sums:

- **Qwen3-ASR** (0.6B or 1.7B, by the Qwen team, Alibaba Cloud): Apache License 2.0
  (<https://huggingface.co/Qwen/Qwen3-ASR-0.6B>). The 0.6B model as converted to int8 ONNX by
  the sherpa-onnx project (its GitHub releases); the 1.7B model as converted by a community
  export on ModelScope (`zengshuishui/Qwen3-ASR-onnx`), under the same license.
- **qitv-asr-tr-parakeet** (QiTV ASR Turkish, Ozan Karaali), the Turkish speech model:
  Creative Commons Attribution 4.0 (<https://huggingface.co/ozankaraali/qitv-asr-tr-parakeet>),
  its 8-bit sherpa-onnx NeMo Parakeet TDT files. It is derived from NVIDIA Parakeet TDT 0.6B v3
  (CC-BY-4.0) trained further on Turkish and English speech; its model card lists the training data
  and their licences. Since 2.17.10 its attention decoder comes with it (`onnx/attention` in the
  same repository, under the same licence): a second writer trained on the model's own encoder
  with the same speech, and with sentences of Turkish Wikipedia and FineWeb-2 as text; its page
  there says how.
- **BERTurk** (`dbmdz/bert-base-turkish-cased`, by the MDZ Digital Library team (dbmdz) at the
  Bavarian State Library), the Turkish spelling model that comes with the Turkish speech model
  since 2.17.7 and reads whether a "de/da" is a word of its own (and since 2.17.8 which words
  of a line the speech model listens to again): MIT License
  (<https://huggingface.co/dbmdz/bert-base-turkish-cased>). QiTV downloads an 8-bit ONNX export
  of it with its vocabulary, published under the same license
  (<https://huggingface.co/ozankaraali/qitv-mlm-tr-berturk>), and beside them a list of 8,266
  Turkish word forms (`keep.txt`) counted in the OpenSubtitles v2024 text credited below.
  `scripts/export_tr_spelling.py` builds the three files.
- **Parakeet TDT 0.6B v3** (NVIDIA), the speech model for 25 European languages: Creative
  Commons Attribution 4.0 (CC-BY-4.0) (<https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3>),
  as converted to int8 ONNX by the sherpa-onnx project
  (`csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8`). NVIDIA and Parakeet are
  trademarks of NVIDIA Corporation.
- **Cohere Transcribe** (03-2026, Cohere Labs), the speech model for 14 languages: Apache
  License 2.0 (<https://huggingface.co/CohereLabs/cohere-transcribe-03-2026>), as converted to
  int8 ONNX by the sherpa-onnx project (its GitHub releases). Cohere is a trademark of Cohere Inc.
- **MiLMMT-46-1B-v0.1** (Xiaomi Inc.), the translation model for 46 languages
  (<https://huggingface.co/xiaomi-research/MiLMMT-46-1B-v0.1>). It is built on Gemma 3 1B
  (Google) and is under the Gemma Terms of Use (<https://ai.google.dev/gemma/terms>). QiTV
  downloads an int4 ONNX export of it, published under the same terms
  (<https://huggingface.co/ozankaraali/qitv-mt-milmmt-46-1b>). Gemma is provided under and
  subject to the Gemma Terms of Use found at ai.google.dev/gemma/terms. Gemma is a trademark of
  Google LLC; Xiaomi is a trademark of Xiaomi Inc.
- **sherpa-onnx** and **sherpa-onnx-core** 2.0.1 (k2-fsa), which run the model and include
  ONNX Runtime (Microsoft, MIT License): Apache License 2.0, from PyPI. The translation model
  runs on the same ONNX Runtime.
- **tokenizers** 0.23.3 (Hugging Face), which reads the translation model's tokenizer: Apache
  License 2.0 (<https://github.com/huggingface/tokenizers>), from PyPI with the translation
  model.
- **Silero VAD** (Silero Team), the voice detector: MIT License, from sherpa-onnx's releases.

The sound is decoded by QiTV's own libVLC (above); nothing you hear, nothing the model writes
and no translation of it leaves your computer.

One small file of the captions does come with QiTV, since 2.17.5: a Turkish word list
(`tr_words.bloom`, 3.9 MB), by which the Turkish speech model reads a word again that it wrote
and nobody uses. The file holds no text: it only answers, for a word form, whether that form
comes twice or more (2,615,217 forms do), and whether ten times or more (947,780), in the
Turkish text of **OpenSubtitles v2024**, a collection of movie and TV subtitles from
<http://www.opensubtitles.org/> prepared by the OPUS project
(<https://opus.nlpl.eu/legacy/OpenSubtitles.php>). P. Lison and J. Tiedemann, 2016,
*OpenSubtitles2016: Extracting Large Parallel Corpora from Movie and TV Subtitles*, in
Proceedings of the 10th International Conference on Language Resources and Evaluation (LREC
2016); J. Tiedemann and H. Luo, 2026, *OpenSubtitles2024: A Massively Parallel Dataset of Movie
Subtitles for MT Development and Evaluation*, in Proceedings of LREC 2026.
`scripts/build_tr_words.py` builds the file.

## Online services and media servers

- **OpenSubtitles.com** finds and serves the subtitles of the Subtitles panel's "Search
  OpenSubtitles…" (<https://www.opensubtitles.com>). QiTV talks to its public REST API
  (<https://api.opensubtitles.com/api/v1>) with an API key and, when you sign in, your
  account; no OpenSubtitles code is part of QiTV. The subtitles come from its users, under
  the site's own terms.
- **TMDB** (The Movie Database, <https://www.themoviedb.org>) gives the Library the posters,
  stories, years, running times, genres, ratings and casts a provider leaves out. QiTV talks
  to its API (<https://api.themoviedb.org/3>) with an API Read Access Token; no TMDB code is
  part of QiTV, and About shows TMDB's logo (`assets/tmdb.png`, TMDB's own). QiTV uses TMDB
  and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB.
- **radio-browser.info** (<https://www.radio-browser.info>), a free directory of internet radio
  stations run by its community, gives Free radio its lists (2.13). QiTV reads the stations'
  data (name, stream address, logo address, country and tags) at run time from its public API
  (<https://all.api.radio-browser.info>), naming itself as QiTV; no station list is part of
  QiTV, no "click" is reported and nothing of the user's is sent. The stations are the
  directory's entries, under its own terms, and their streams and logos come from each station.
- **Jellyfin** (<https://jellyfin.org>) is free software (GPL-2.0). QiTV talks to your own
  Jellyfin server over its HTTP API; no Jellyfin code or logo is part of QiTV. QiTV is not
  affiliated with or endorsed by the Jellyfin project; "Jellyfin" is that project's name.
- **Emby** (<https://emby.media>) is a product of Emby LLC. QiTV talks to your own Emby server
  over its HTTP API; no Emby code or logo is part of QiTV, and QiTV is not affiliated with or
  endorsed by Emby. "Emby" is a trademark of its owner.
- **Plex** (<https://www.plex.tv>) is a product of Plex, Inc. QiTV signs in at plex.tv with
  Plex's documented PIN sign-in and talks to your own Plex Media Server over its documented API
  (<https://developer.plex.tv/pms/>); no Plex code or logo is part of QiTV, and QiTV is not
  affiliated with or endorsed by Plex. "Plex" is a trademark of Plex, Inc.

## Trademarks

Chromecast, Chromecast built-in and Google Cast are trademarks of Google LLC. QiTV casts through
VLC's own Chromecast support (see VLC above) and is not affiliated with or endorsed by Google.
Emby is a trademark of its owner; Plex is a trademark of Plex, Inc.; Jellyfin is the name of the
Jellyfin project; TMDB is The Movie Database's; Kick is a trademark of its owner; Twitch is a trademark of
Twitch Interactive, Inc. Each is named only to say what QiTV works with.
X Window System is a trademark of The Open Group (the X11 libraries above).
