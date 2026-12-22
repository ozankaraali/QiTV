"""Sign QiTV.app for people's Macs, have Apple look at it (notarize), and pack its zip and disk
image. Every macOS build goes through it (.github/workflows/main.yml); on a Mac of one's own:

    QITV_SIGN=<the Developer ID Application certificate's SHA-1> \\
    QITV_NOTARY_KEY=<the .p8 file> QITV_NOTARY_KEY_ID=<its id> QITV_NOTARY_ISSUER=<the issuer> \\
        /usr/bin/python3 -I scripts/sign_mac.py dist/QiTV.app --zip dist/qitv-macos-universal.zip \\
            --window dist/window.dmg --dmg dist/qitv-macos-universal.dmg

Without QITV_SIGN the app is signed ad hoc, for trying: under the same rules (the hardened runtime
and scripts/qitv-mac.entitlements), so what works in it works in the signed one. Without the three
of the key Apple is not asked. `--window` is the image without the app (scripts/make_dmg.py
--window); the app goes into it here.

It runs beside the certificate, so it is the standard library and Apple's own tools alone, on any
Python from 3.9 (macOS's own), and nothing of the app is run: neither its Python nor its libVLC.

From the inside out, as each seal covers what lies in it:
1. every library that lies by itself: VLC's (VideoLAN's signature goes, ours comes), Qt's
   plugins, Python's modules;
2. the frameworks: Qt's and Python's;
3. VLC's plugin cache gets the new sizes and times (`refreshed`), and moves to Resources;
4. the app, the only one with entitlements: they count for a program, not for its libraries.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from typing import Mapping, NamedTuple, Optional, Sequence

HERE = Path(__file__).resolve().parent
ENTITLEMENTS = HERE / "qitv-mac.entitlements"
# Whom the signature has to be from, in macOS's words: this app, a Developer ID certificate, our
# team. macOS keeps the permissions a person gave under these words: if they ever change,
# everybody is asked again.
REQUIREMENT = HERE / "qitv-mac.requirement"
BUNDLE_ID = "com.ozankaraali.QiTV"
APP_NAME = "QiTV.app"

WAIT = "30m"  # how long Apple gets for each answer: mostly minutes, at times hours
AT_ONCE = 8  # codesigns side by side: each asks Apple's clock (a timestamp) for every file
BATCH = 16  # files a codesign
CLOCK_TRIES = 5
DETACH_TRIES = 12

PLUGINS = Path("Contents/Frameworks/vlc/plugins")
CACHE = "plugins.dat"
# A file in Frameworks that is no program keeps its signature in extended attributes, which a
# plain unzip drops, and the app's seal breaks: the cache lies here, a link where libVLC looks.
CACHE_HOME = Path("Contents/Resources/vlc-plugins.dat")

_MACHO = {
    bytes.fromhex(magic)
    for magic in ("cffaedfe", "cefaedfe", "feedfacf", "feedface", "cafebabe", "cafebabf")
}


class Failed(Exception):
    """Why there is no signed app."""


class Signer(NamedTuple):
    identity: str  # "-": ad hoc
    key: str = ""
    key_id: str = ""
    issuer: str = ""

    @property
    def real(self) -> bool:
        return self.identity != "-"

    @property
    def notarizes(self) -> bool:
        return bool(self.key)


def signer(environ: Mapping[str, str]) -> Signer:
    """Who signs, from the environment: a certificate or nobody; Apple's key whole or not at
    all."""
    names = ("QITV_NOTARY_KEY", "QITV_NOTARY_KEY_ID", "QITV_NOTARY_ISSUER")
    notary = [environ.get(name, "") for name in names]
    identity = environ.get("QITV_SIGN", "")
    if any(notary):
        missing = [name for name, value in zip(names, notary) if not value]
        if missing:
            raise Failed(f"Missing: {', '.join(missing)}")
        if not identity:
            raise Failed("Apple only looks at a signed app: QITV_SIGN is missing")
    return Signer(identity or "-", *notary)


def run(command: Sequence[str], check: bool = True) -> subprocess.CompletedProcess:
    """One of Apple's tools; what it said is the reason when it fails."""
    done = subprocess.run(
        list(command), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
    )
    if check and done.returncode:
        words = " ".join(Path(command[0]).name if i == 0 else c for i, c in enumerate(command[:3]))
        raise Failed(f"{words} … ended with {done.returncode}:\n{done.stdout.strip()[-4000:]}")
    return done


# ---- what there is to sign --------------------------------------------------------------------


def is_code(path: Path) -> bool:
    """A Mach-O file: a program or a library."""
    with open(path, "rb") as file:
        return file.read(4) in _MACHO


def _framework(path: Path) -> Optional[Path]:
    """The folder codesign takes for a framework's own binary: X.framework/Versions/A for
    X.framework/Versions/A/X; None for any other file."""
    version = path.parent
    bundle = version.parent.parent
    if version.parent.name == "Versions" and bundle.name == f"{path.name}.framework":
        return version
    return None


def code_in(app: Path) -> tuple[list[Path], list[Path], list[Path]]:
    """(libraries, frameworks, all code): what to sign first, what next, the deepest before what
    holds it, and every Mach-O file (the app's own program too). Links are not followed: each
    file counts once, where it lies."""
    main = app / "Contents" / "MacOS" / _info(app)["CFBundleExecutable"]
    libraries, frameworks, everything = [], [], []
    for folder, _folders, names in os.walk(app):
        for name in names:
            path = Path(folder, name)
            if path.is_symlink() or not path.is_file() or not is_code(path):
                continue
            everything.append(path)
            framework = _framework(path)
            if framework is not None:
                frameworks.append(framework)
            elif path != main:
                libraries.append(path)

    def inside_out(path: Path) -> tuple[int, str]:
        return -len(path.parts), str(path)

    return sorted(libraries), sorted(frameworks, key=inside_out), sorted(everything)


def _info(app: Path) -> dict:
    with open(app / "Contents" / "Info.plist", "rb") as file:
        info: dict = plistlib.load(file)
    return info


# ---- signing ----------------------------------------------------------------------------------


def sign(paths: Sequence[Path], who: Signer, *more: str) -> None:
    """Sign `paths` in one codesign. Apple's clock misses a request at times: asked again."""
    command = ["/usr/bin/codesign", "--force", "--sign", who.identity, "--options", "runtime"]
    command += ["--timestamp" if who.real else "--timestamp=none", *more, *map(str, paths)]
    for attempt in range(1, CLOCK_TRIES + 1):
        done = run(command, check=False)
        if done.returncode == 0:
            return
        if "timestamp" not in done.stdout or attempt == CLOCK_TRIES:
            raise Failed(f"codesign ended with {done.returncode}:\n{done.stdout.strip()[-4000:]}")
        time.sleep(5 * attempt)


def sign_all(paths: Sequence[Path], who: Signer) -> None:
    """Sign files that don't hold each other, several at once."""
    batches = [paths[i : i + BATCH] for i in range(0, len(paths), BATCH)]
    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        list(pool.map(lambda batch: sign(batch, who), batches))


def _facts(path: Path) -> tuple[int, int]:
    """What VLC's cache notes of a plugin: when it was written (seconds), and its size."""
    facts = path.stat()
    return int(facts.st_mtime), facts.st_size


def refreshed(
    cache: bytes, before: Mapping[str, tuple[int, int]], after: Mapping[str, tuple[int, int]]
) -> bytes:
    """VLC 3's plugins.dat with the plugins' new times and sizes.

    libVLC loads a plugin whose time or size is not the noted one, at every start: all ~340 of
    them, once they are signed anew. Writing the cache again would mean running the app's libVLC
    beside the certificate, so only those two numbers change here. An entry ends with the file's
    name (its length in 2 bytes, its bytes, a NUL), whether the plugin may be unloaded (1 byte),
    its time and its size (8 bytes each; src/modules/cache.c, CacheSaveBank). Anything that is
    not exactly so is an error: a cache of another format, or one that was stale already. A plugin
    it doesn't name is one libVLC couldn't load (VLC's own window and its Growl notices, which want
    parts of VLC.app that QiTV has not): it stays so.
    """
    if not cache.startswith(b"cache vlc 3."):
        raise Failed(f"{CACHE} is not VLC 3's")
    fresh, noted = bytearray(cache), 0
    for name, facts in before.items():
        text = name.encode("utf-8") + b"\0"
        entry = struct.pack("<H", len(text)) + text
        at = cache.find(entry)
        if at < 0:
            continue
        if cache.find(entry, at + 1) >= 0:
            raise Failed(f"{CACHE} names {name} more than once")
        at += len(entry)
        if cache[at] > 1 or struct.unpack_from("<qQ", cache, at + 1) != facts:
            raise Failed(f"{CACHE} was not {name}'s before it was signed: write the cache first")
        struct.pack_into("<qQ", fresh, at + 1, *after[name])
        noted += 1
    if noted < len(before) * 9 // 10:
        raise Failed(f"{CACHE} names {noted} of {len(before)} plugins: write the cache first")
    return bytes(fresh)


def _plugin_facts(app: Path) -> dict[str, tuple[int, int]]:
    return {path.name: _facts(path) for path in sorted((app / PLUGINS).glob("*.dylib"))}


def _refresh_cache(app: Path, before: Mapping[str, tuple[int, int]]) -> None:
    link, home = app / PLUGINS / CACHE, app / CACHE_HOME
    fresh = refreshed(link.read_bytes(), before, _plugin_facts(app))
    link.unlink()
    home.write_bytes(fresh)
    link.symlink_to(os.path.relpath(home, link.parent))


def sign_app(app: Path, who: Signer) -> None:
    """The whole app, from the inside out (above)."""
    if app.name != APP_NAME or _info(app).get("CFBundleIdentifier") != BUNDLE_ID:
        raise Failed(f"{app} is not {APP_NAME} ({BUNDLE_ID})")
    libraries, frameworks, _all = code_in(app)
    before = _plugin_facts(app)
    if not before:
        raise Failed(f"No VLC plugins in {app / PLUGINS}")
    run(["/usr/bin/xattr", "-cr", str(app)])  # an older signature of the cache, a quarantine
    print(f"Signing {len(libraries)} libraries and {len(frameworks)} frameworks…", flush=True)
    sign_all(libraries, who)
    for framework in frameworks:
        sign([framework], who)
    _refresh_cache(app, before)
    more = ["--entitlements", str(ENTITLEMENTS)]
    if who.real:
        more += ["--requirements", f"=designated => {REQUIREMENT.read_text().strip()}"]
    sign([app], who, *more)
    check_app(app, who)


def _team() -> str:
    return REQUIREMENT.read_text().split('subject.OU] = "')[1].split('"')[0]


def check_app(app: Path, who: Signer) -> None:
    """The seal is whole; signed for people's Macs, it and all in it are ours; and it has the
    entitlements it should, no more."""
    verify = ["/usr/bin/codesign", "--verify", "--strict"]
    run([*verify, "--deep", str(app)])
    if who.real:
        run([*verify, "--deep", "-R", str(REQUIREMENT), str(app)])
        ours = f'=anchor apple generic and certificate leaf[subject.OU] = "{_team()}"'
        run([*verify, "-R", ours, *map(str, code_in(app)[2])])
    shown = subprocess.run(
        ["/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", str(app)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
    ).stdout
    if not shown or plistlib.loads(shown) != plistlib.loads(ENTITLEMENTS.read_bytes()):
        raise Failed("The app has other entitlements than scripts/qitv-mac.entitlements")
    if "runtime" not in run(["/usr/bin/codesign", "-dv", str(app)]).stdout.split("flags=")[1][:40]:
        raise Failed("The app is not under the hardened runtime")


# ---- Apple's word -----------------------------------------------------------------------------


def notarize(file: Path, who: Signer) -> None:
    """Have Apple look at a zip or a disk image; Failed unless it says Accepted."""
    access = ["--key", who.key, "--key-id", who.key_id, "--issuer", who.issuer]
    tool = ["/usr/bin/xcrun", "notarytool"]
    print(f"Apple looks at {file.name} (it gets {WAIT})…", flush=True)
    submit = [*tool, "submit", str(file), "--wait", "--timeout", WAIT, "--output-format", "json"]
    done = subprocess.run([*submit, *access], stdout=subprocess.PIPE, text=True)
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = {}
    status, number = answer.get("status", ""), answer.get("id", "")
    # (it can end well and still have said no: what counts is the word)
    if done.returncode == 0 and status == "Accepted":
        return
    if number and status not in ("", "In Progress"):
        print(run([*tool, "log", number, *access], check=False).stdout, file=sys.stderr)
    if status in ("", "In Progress"):
        raise Failed(f"No answer from Apple within {WAIT}: if nothing above says why, try later")
    raise Failed(f"Apple did not accept {file.name}: {status}")


def staple(path: Path) -> None:
    """Put Apple's word into the app or the image itself: it opens without the internet too."""
    for action in ("staple", "validate"):
        run(["/usr/bin/xcrun", "stapler", action, str(path)])


# ---- the zip and the disk image ---------------------------------------------------------------


def make_zip(app: Path, target: Path) -> None:
    """The app zipped with its links, and without what macOS notes beside files (a plain unzip
    would make files of it, and break the seal)."""
    plain = ["--norsrc", "--noextattr", "--noqtn", "--noacl"]
    run(["/usr/bin/ditto", "-c", "-k", *plain, "--keepParent", str(app), str(target)])


def _megabytes(app: Path) -> int:
    size = 0
    for folder, folders, names in os.walk(app):
        for name in [*folders, *names]:
            size += (os.lstat(Path(folder, name)).st_size // 4096 + 1) * 4096
    return size // 1_000_000 + 1


def _detach(volume: Path) -> None:
    for attempt in range(1, DETACH_TRIES + 1):  # Spotlight may still read it
        if run(["/usr/bin/hdiutil", "detach", str(volume)], check=False).returncode == 0:
            return
        time.sleep(attempt)
    run(["/usr/bin/hdiutil", "detach", "-force", str(volume)])


def _attach(image: Path, volume: Path, *more: str) -> None:
    volume.mkdir()
    quiet = ["-nobrowse", "-noautoopen", "-owners", "off", *more]
    run(["/usr/bin/hdiutil", "attach", *quiet, "-mountpoint", str(volume), str(image)])


def make_dmg(app: Path, window: Path, target: Path, work: Path) -> None:
    """The app put into `window`, the image scripts/make_dmg.py made without it: its window's
    layout, background and shortcut to Applications stay as they are."""
    open_image, volume = work / "open.dmg", work / "volume"
    convert = ["/usr/bin/hdiutil", "convert", "-quiet"]
    run([*convert, str(window), "-format", "UDRW", "-o", str(open_image)])
    room = f"{_megabytes(app) * 11 // 10 + 60}m"
    run(["/usr/bin/hdiutil", "resize", "-size", room, str(open_image)])
    _attach(open_image, volume)
    try:
        for name in ("Applications", ".DS_Store", ".background.tiff"):
            if not os.path.lexists(volume / name):
                raise Failed(f"{window} has no {name}: make it with scripts/make_dmg.py --window")
        run(["/usr/bin/ditto", str(app), str(volume / APP_NAME)])
    finally:
        _detach(volume)
    run(["/usr/bin/hdiutil", "resize", "-sectors", "min", str(open_image)])
    # (the format of scripts/make_dmg.py)
    run([*convert, str(open_image), "-format", "ULFO", "-o", str(target)])
    open_image.unlink()


def check_copies(zipped: Path, image: Optional[Path], who: Signer, work: Path) -> None:
    """What people download is what was signed: out of the zip (as Finder and as unzip open it)
    and in the image."""
    copies = [work / "finder" / APP_NAME, work / "unzip" / APP_NAME]
    run(["/usr/bin/ditto", "-x", "-k", str(zipped), str(copies[0].parent)])
    run(["/usr/bin/unzip", "-oq", str(zipped), "-d", str(copies[1].parent)])
    volume = work / "image"
    if image is not None:
        _attach(image, volume, "-readonly")
        copies.append(volume / APP_NAME)
    try:
        for copy in copies:
            check_app(copy, who)
            plugins = _plugin_facts(copy)
            cache = (copy / PLUGINS / CACHE).read_bytes()
            if refreshed(cache, plugins, plugins) != cache:
                raise Failed(f"{CACHE} is stale in {copy}")
            if who.notarizes:  # as macOS asks itself before the first start
                run(["/usr/bin/xcrun", "stapler", "validate", str(copy)])
                run(["/usr/sbin/spctl", "--assess", "--type", "execute", "-vv", str(copy)])
    finally:
        if image is not None:
            _detach(volume)
    if image is not None and who.notarizes:
        opened = ["--type", "open", "--context", "context:primary-signature"]
        run(["/usr/sbin/spctl", "--assess", *opened, "-vv", str(image)])


def pack(
    app: Path, zipped: Path, window: Optional[Path], image: Optional[Path], who: Signer
) -> None:
    """Apple's word for the signed app, then its zip and its image: both or none."""
    with tempfile.TemporaryDirectory(prefix="qitv-sign-") as folder:
        work = Path(folder)
        made_zip, made_image = work / "app.zip", work / "app.dmg"
        if who.notarizes:
            asked = work / "QiTV.zip"
            make_zip(app, asked)
            notarize(asked, who)
            asked.unlink()
            staple(app)
        make_zip(app, made_zip)
        if image is not None and window is not None:
            make_dmg(app, window, made_image, work)
            if who.real:
                clock = "--timestamp"
                run(["/usr/bin/codesign", "--sign", who.identity, clock, str(made_image)])
            if who.notarizes:
                notarize(made_image, who)
                staple(made_image)
        check_copies(made_zip, made_image if image is not None else None, who, work)
        shutil.move(str(made_zip), str(zipped))
        if image is not None:
            shutil.move(str(made_image), str(image))


def main(argv: Optional[Sequence[str]] = None, environ: Mapping[str, str] = os.environ) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("app", type=Path, help="QiTV.app, signed where it lies")
    parser.add_argument("--zip", type=Path, help="the .zip to write")
    parser.add_argument("--window", type=Path, help="make_dmg.py --window's image")
    parser.add_argument("--dmg", type=Path, help="the .dmg to write (with --window)")
    args = parser.parse_args(argv)
    if (args.dmg is None) != (args.window is None) or (args.dmg and not args.zip):
        parser.error("--dmg goes with --window and --zip")
    try:
        for old in (args.zip, args.dmg):  # when something below goes wrong, none is handed out
            if old is not None and old.exists():
                old.unlink()
        who = signer(environ)
        sign_app(args.app, who)
        if args.zip is not None:
            pack(args.app, args.zip, args.window, args.dmg, who)
        elif who.notarizes:
            raise Failed("Apple is asked for the zip: name it with --zip")
    except Failed as reason:
        print(f"Not signed: {reason}", file=sys.stderr)
        return 1
    how = "with the certificate" if who.real else "ad hoc, for trying"
    print(f"{args.app} is signed {how}{', and Apple accepted it' if who.notarizes else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
