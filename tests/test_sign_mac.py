"""scripts/sign_mac.py signs QiTV.app from the inside out, keeps VLC's plugin cache current without
running the app, asks Apple, and hands out nothing when anything is not as it should be."""

from __future__ import annotations

import ast
import contextlib
import io
import os
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts import sign_mac
from scripts.sign_mac import Failed, Signer

ROOT = Path(__file__).resolve().parents[1]
CERTIFICATE = "0123456789ABCDEF0123456789ABCDEF01234567"
KEY = {
    "QITV_NOTARY_KEY": "/keys/notary.p8",
    "QITV_NOTARY_KEY_ID": "KEYID12345",
    "QITV_NOTARY_ISSUER": "00000000-aaaa",
}
MACHO = bytes.fromhex("cffaedfe") + bytes(28)
PLUGINS = [f"lib{name}_plugin.dylib" for name in ("a52", "auhal", "avcodec", "ts")]


def entry(name: str, facts: tuple[int, int], unloadable: int = 1) -> bytes:
    """The end of a plugin's entry in VLC 3's plugins.dat."""
    text = name.encode() + b"\0"
    return struct.pack("<H", len(text)) + text + struct.pack("<BqQ", unloadable, *facts)


def cache_of(facts: dict[str, tuple[int, int]]) -> bytes:
    body = b"".join(b"\1\0\0\0Some module\0" + entry(name, each) for name, each in facts.items())
    return b"cache vlc 3.0.24" + struct.pack("<II", 34, 20) + body


def fake_app(folder: Path) -> Path:
    """A bundle laid out as PyInstaller lays out QiTV's, its code Mach-O by its first bytes."""
    app = folder / "QiTV.app"
    contents = app / "Contents"
    code = [
        "MacOS/QiTV",
        "Frameworks/libvlccore.9.dylib",
        "Frameworks/orjson/orjson.so",
        "Frameworks/Python.framework/Versions/3.14/Python",
        "Frameworks/PySide6/Qt/lib/QtCore.framework/Versions/A/QtCore",
        "Frameworks/PySide6/Qt/lib/QtCore.framework/Versions/A/Helpers/tool",
        *(f"Frameworks/vlc/plugins/{name}" for name in PLUGINS),
    ]
    for name in code:
        path = contents / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(MACHO)
    (contents / "Frameworks/libvlccore.dylib").symlink_to("libvlccore.9.dylib")
    (contents / "Frameworks/Python").symlink_to("Python.framework/Versions/3.14/Python")
    (contents / "Resources").mkdir()
    (contents / "Resources/readme.txt").write_text("no code")
    (contents / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": sign_mac.BUNDLE_ID, "CFBundleExecutable": "QiTV"})
    )
    (app / sign_mac.PLUGINS / "plugins.dat").write_bytes(cache_of(sign_mac._plugin_facts(app)))
    return app


class Folder(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)


class WhoSignsTests(unittest.TestCase):
    def test_nobody_named_is_ad_hoc_and_asks_nobody(self):
        who = sign_mac.signer({})
        self.assertEqual((who.identity, who.real, who.notarizes), ("-", False, False))

    def test_a_certificate_and_apples_key(self):
        who = sign_mac.signer({"QITV_SIGN": CERTIFICATE, **KEY})
        self.assertEqual(who, Signer(CERTIFICATE, *KEY.values()))
        self.assertTrue(who.real and who.notarizes)

    def test_half_a_key_or_a_key_without_a_certificate_is_an_error(self):
        for name in KEY:
            env = {"QITV_SIGN": CERTIFICATE, **KEY}
            del env[name]
            with self.subTest(name), self.assertRaisesRegex(Failed, name):
                sign_mac.signer(env)
        with self.assertRaisesRegex(Failed, "QITV_SIGN"):
            sign_mac.signer(KEY)


class WhatIsGivenTests(unittest.TestCase):
    def test_the_app_may_load_libraries_of_others_and_nothing_more(self):
        # AI captions load downloaded libraries (sherpa-onnx, tokenizers) and mpv the user's
        # libmpv: none of them signed by us, and the hardened runtime refuses those. Callbacks
        # (ctypes, cffi) and Qt's regular expressions run without allow-jit and
        # allow-unsigned-executable-memory; QiTV records no sound (audio-input) and steers no
        # other app (apple-events). An entitlement more is a protection less, for everybody.
        self.assertEqual(
            plistlib.loads(sign_mac.ENTITLEMENTS.read_bytes()),
            {"com.apple.security.cs.disable-library-validation": True},
        )

    def test_macos_knows_the_app_by_the_same_words_in_every_version(self):
        # The permissions people gave hang on them.
        self.assertEqual(
            sign_mac.REQUIREMENT.read_text(),
            'identifier "com.ozankaraali.QiTV" and anchor apple generic and '
            "certificate 1[field.1.2.840.113635.100.6.2.6] exists and "
            "certificate leaf[field.1.2.840.113635.100.6.1.13] exists and "
            'certificate leaf[subject.OU] = "8BP9A75928"\n',
        )
        self.assertEqual(sign_mac._team(), "8BP9A75928")
        spec = (ROOT / "qitv-macos.spec").read_text(encoding="utf-8")
        self.assertIn(f"bundle_identifier='{sign_mac.BUNDLE_ID}'", spec)

    def test_beside_the_certificate_it_needs_nothing_installed(self):
        tree = ast.parse(Path(sign_mac.__file__).read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                names.add((node.module or "").split(".")[0])
        self.assertLessEqual(names, sys.stdlib_module_names)

    @unittest.skipUnless(sys.platform == "darwin", "macOS's own Python")
    def test_it_runs_on_macoss_own_python(self):
        done = subprocess.run(
            ["/usr/bin/python3", "-I", sign_mac.__file__, "--help"], capture_output=True, text=True
        )
        self.assertEqual(done.returncode, 0, done.stderr)


class OrderTests(Folder):
    def test_everything_once_and_what_holds_other_code_after_it(self):
        app = fake_app(self.folder)
        libraries, frameworks, everything = sign_mac.code_in(app)
        inside = app / "Contents" / "Frameworks"
        qt = inside / "PySide6/Qt/lib/QtCore.framework/Versions/A"
        self.assertEqual(
            {str(path.relative_to(inside)) for path in libraries},
            {"libvlccore.9.dylib", "orjson/orjson.so"}
            | {str((qt / "Helpers/tool").relative_to(inside))}
            | {f"vlc/plugins/{name}" for name in PLUGINS},
        )
        self.assertEqual(frameworks, [qt, inside / "Python.framework/Versions/3.14"])
        self.assertEqual(len(everything), len(libraries) + len(frameworks) + 1)
        self.assertIn(app / "Contents/MacOS/QiTV", everything)

    def signed(self, who: Signer) -> list[list[str]]:
        """The codesigns of sign_app, in their order; none of them runs."""
        self.app = fake_app(self.folder)
        calls: list[list[str]] = []

        def run(command, check=True):
            calls.append(list(command))
            if "--sign" in command:
                for word in command:
                    if word.endswith(".dylib"):
                        Path(word).write_bytes(MACHO + b"signature")
            return subprocess.CompletedProcess(command, 0, "")

        with mock.patch.object(sign_mac, "run", run), mock.patch.object(sign_mac, "check_app"):
            with contextlib.redirect_stdout(io.StringIO()):
                sign_mac.sign_app(self.app, who)
        return [call for call in calls if "--sign" in call]

    def test_from_the_inside_out_and_only_the_app_gets_entitlements(self):
        calls = self.signed(Signer(CERTIFICATE))
        self.assertEqual(calls[-1][-1], str(self.app))
        self.assertIn("--entitlements", calls[-1])
        requirement = calls[-1][calls[-1].index("--requirements") + 1]
        self.assertTrue(requirement.startswith('=designated => identifier "com.ozankaraali.QiTV"'))
        for call in calls:
            self.assertEqual(call[call.index("--sign") + 1], CERTIFICATE)
            self.assertIn("--timestamp", call)
            self.assertEqual(call[call.index("--options") + 1], "runtime")
        for call in calls[:-1]:
            self.assertNotIn("--entitlements", call)
        order = [word for call in calls for word in call if word.startswith(str(self.app))]
        helper = next(i for i, path in enumerate(order) if path.endswith("Helpers/tool"))
        framework = next(i for i, path in enumerate(order) if path.endswith("Versions/A"))
        self.assertLess(helper, framework)

    def test_the_cache_follows_the_signed_plugins_and_lies_in_resources(self):
        self.signed(Signer(CERTIFICATE))
        link = self.app / sign_mac.PLUGINS / "plugins.dat"
        self.assertTrue(link.is_symlink())
        self.assertFalse(os.path.isabs(os.readlink(link)))
        self.assertEqual(link.resolve(), (self.app / sign_mac.CACHE_HOME).resolve())
        facts = sign_mac._plugin_facts(self.app)
        self.assertEqual({size for _time, size in facts.values()}, {len(MACHO + b"signature")})
        self.assertEqual(link.read_bytes(), cache_of(facts))

    def test_ad_hoc_is_under_the_same_rules_without_a_clock(self):
        calls = self.signed(Signer("-"))
        self.assertIn("--entitlements", calls[-1])
        self.assertNotIn("--requirements", calls[-1])  # it could not meet them
        for call in calls:
            self.assertIn("--timestamp=none", call)
            self.assertEqual(call[call.index("--options") + 1], "runtime")

    def test_another_app_is_not_signed(self):
        app = fake_app(self.folder)
        info = {"CFBundleIdentifier": "org.example.other", "CFBundleExecutable": "QiTV"}
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        with self.assertRaisesRegex(Failed, "not QiTV.app"):
            sign_mac.sign_app(app, Signer("-"))


class ClockTests(unittest.TestCase):
    def tries(self, *answers: tuple[int, str]) -> tuple[int, bool]:
        """(how often codesign was asked, whether it signed) when it answers so."""
        done = [subprocess.CompletedProcess([], code, text) for code, text in answers]
        with mock.patch.object(sign_mac, "run", side_effect=done) as run:
            with mock.patch.object(sign_mac.time, "sleep"):
                try:
                    sign_mac.sign([Path("a.dylib")], Signer(CERTIFICATE))
                    signed = True
                except Failed:
                    signed = False
        return run.call_count, signed

    def test_apples_clock_is_asked_again_and_nothing_else_is(self):
        missed = (1, "a.dylib: A timestamp was expected but was not found.")
        self.assertEqual(self.tries(missed, missed, (0, "")), (3, True))
        self.assertEqual(self.tries(*[missed] * 9), (sign_mac.CLOCK_TRIES, False))
        self.assertEqual(self.tries((1, "a.dylib: no identity found")), (1, False))


class PluginCacheTests(unittest.TestCase):
    BEFORE = {name: (1_700_000_000 + i, 1000 + i) for i, name in enumerate(PLUGINS)}
    AFTER = {name: (1_800_000_000 + i, 9000 + i) for i, name in enumerate(PLUGINS)}

    def test_only_the_times_and_sizes_change(self):
        fresh = sign_mac.refreshed(cache_of(self.BEFORE), self.BEFORE, self.AFTER)
        self.assertEqual(fresh, cache_of(self.AFTER))

    def test_what_is_not_as_it_should_be_is_an_error(self):
        cache = cache_of(self.BEFORE)
        first = PLUGINS[0]
        whole, odd = entry(first, self.BEFORE[first]), entry(first, self.BEFORE[first], 7)
        for name, broken, words in (
            ("another VLC's", b"cache vlc 4.0.0" + cache, "not VLC 3's"),
            ("stale already", cache_of(self.BEFORE | {first: (1, 2)}), f"was not {first}'s"),
            ("named twice", cache + whole, "more than once"),
            ("no bool where one is", cache.replace(whole, odd), f"was not {first}'s"),
            ("empty", b"cache vlc 3.0.24", "names 0 of 4"),
        ):
            with self.subTest(name), self.assertRaisesRegex(Failed, words):
                sign_mac.refreshed(broken, self.BEFORE, self.AFTER)

    def test_a_plugin_libvlc_could_not_load_stays_unnamed(self):
        # VLC's own window and Growl notices, two of ~340.
        many = {f"lib{i}_plugin.dylib": (i, i) for i in range(40)}
        later = {name: (time + 1, size + 2) for name, (time, size) in many.items()}
        none = {"libmacosx_plugin.dylib": (5, 5)}
        self.assertEqual(
            sign_mac.refreshed(cache_of(many), many | none, later | none), cache_of(later)
        )


class ApplesWordTests(unittest.TestCase):
    WHO = Signer(CERTIFICATE, *KEY.values())

    def asked(self, code: int, answer: str) -> tuple[str, bool]:
        """(why it failed or "", whether Apple's log was asked for)."""
        done = subprocess.CompletedProcess([], code, answer)
        said, why = io.StringIO(), ""
        with (
            mock.patch.object(sign_mac.subprocess, "run", return_value=done) as submit,
            mock.patch.object(sign_mac, "run", return_value=done) as log,
            contextlib.redirect_stdout(said),
            contextlib.redirect_stderr(said),
        ):
            try:
                sign_mac.notarize(Path("QiTV.zip"), self.WHO)
            except Failed as reason:
                why = str(reason)
        command = submit.call_args.args[0]
        self.assertEqual(command[command.index("--key") + 1], KEY["QITV_NOTARY_KEY"])
        self.assertIn("--wait", command)
        return why, log.called

    def test_only_accepted_is_a_yes(self):
        self.assertEqual(self.asked(0, '{"id": "1", "status": "Accepted"}'), ("", False))
        why, log = self.asked(0, '{"id": "1", "status": "Invalid"}')  # it ends well all the same
        self.assertIn("did not accept", why)
        self.assertTrue(log)
        self.assertTrue(self.asked(1, '{"id": "1", "status": "Accepted"}')[0])
        for answer in ("", "not json", '{"id": "1", "status": "In Progress"}'):
            why, log = self.asked(1, answer)
            self.assertIn("No answer", why)
            self.assertFalse(log)


class HandedOutTests(Folder):
    def main(self, environ, fails: str = "") -> int:
        """sign_mac's main with every step stood in for; `fails`: the step that fails."""
        app = fake_app(self.folder)
        for name in ("q.zip", "q.dmg", "window.dmg"):
            (self.folder / name).write_text("an older one")
        words = [str(app), "--zip", str(self.folder / "q.zip")]
        words += ["--window", str(self.folder / "window.dmg"), "--dmg", str(self.folder / "q.dmg")]
        self.did: list[str] = []

        def stand_in(step: str):
            def does(*args, **_kwargs):
                self.did.append(step)
                if step == fails:
                    raise Failed("no")
                if step in ("make_zip", "make_dmg"):
                    args[1 if step == "make_zip" else 2].write_text("made")

            return does

        with contextlib.ExitStack() as stack:
            for step in ("sign_app", "notarize", "staple", "check_copies", "make_zip", "make_dmg"):
                stack.enter_context(mock.patch.object(sign_mac, step, stand_in(step)))
            stack.enter_context(mock.patch.object(sign_mac, "run", stand_in("run")))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            code = sign_mac.main(words, environ)
        shutil.rmtree(app)
        return code

    def handed_out(self) -> list[str]:
        return [name for name in ("q.zip", "q.dmg") if (self.folder / name).exists()]

    def test_apple_sees_the_app_and_the_image_and_its_word_goes_into_both(self):
        self.assertEqual(self.main({"QITV_SIGN": CERTIFICATE, **KEY}), 0)
        self.assertEqual(self.handed_out(), ["q.zip", "q.dmg"])
        self.assertEqual(
            self.did,
            ["sign_app", "make_zip", "notarize", "staple", "make_zip", "make_dmg"]
            + ["run", "notarize", "staple", "check_copies"],  # (run: the image is signed)
        )

    def test_ad_hoc_asks_nobody(self):
        self.assertEqual(self.main({}), 0)
        self.assertEqual(self.did, ["sign_app", "make_zip", "make_dmg", "check_copies"])

    def test_when_anything_fails_nothing_is_handed_out(self):
        for step in ("sign_app", "notarize", "staple", "make_dmg", "run", "check_copies"):
            with self.subTest(step):
                self.assertEqual(self.main({"QITV_SIGN": CERTIFICATE, **KEY}, step), 1)
                self.assertEqual(self.handed_out(), [])
        self.assertEqual(self.main(KEY), 1)  # a key and no certificate
        self.assertEqual(self.handed_out(), [])


@unittest.skipUnless(sys.platform == "darwin", "macOS's codesign")
class SignedForRealTests(Folder):
    """A small app of real libraries, signed ad hoc by macOS's own tools."""

    def test_a_small_app_is_whole_after_its_zip(self):
        app = fake_app(self.folder)
        module = next(Path(os.__file__).parent.glob("lib-dynload/_bisect*.so"))  # any code does
        for path in sign_mac.code_in(app)[2]:
            shutil.copy(module, path)
        # (its own program a real one: entitlements are for programs)
        shutil.copy(os.path.realpath(sys.executable), app / "Contents/MacOS/QiTV")
        for name in (
            "PySide6/Qt/lib/QtCore.framework/Versions/A",
            "Python.framework/Versions/3.14",
        ):
            version = app / "Contents/Frameworks" / name
            framework = version.parent.parent
            (version / "Resources").mkdir()
            (version / "Resources/Info.plist").write_bytes(
                plistlib.dumps(
                    {"CFBundleIdentifier": "org.example.any", "CFBundleExecutable": framework.stem}
                )
            )
            (version.parent / "Current").symlink_to(version.name)
            for link in (framework.stem, "Resources"):
                (framework / link).symlink_to(f"Versions/Current/{link}")
        cache = app / sign_mac.PLUGINS / "plugins.dat"
        cache.write_bytes(cache_of(sign_mac._plugin_facts(app)))
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = sign_mac.main([str(app), "--zip", str(self.folder / "q.zip")], {})
        self.assertEqual(code, 0, said.getvalue())
        self.assertTrue((self.folder / "q.zip").is_file())
        shown = sign_mac.run(["/usr/bin/codesign", "-dv", str(app)]).stdout
        self.assertRegex(shown, r"flags=0x10002\(adhoc,runtime\)")
        # Signed again without what it needs, or a byte of a plugin changed: it says so.
        sign_mac.sign([app], Signer("-"))
        with self.assertRaisesRegex(Failed, "other entitlements"):
            sign_mac.check_app(app, Signer("-"))
        sign_mac.sign([app], Signer("-"), "--entitlements", str(sign_mac.ENTITLEMENTS))
        sign_mac.check_app(app, Signer("-"))
        plugin = app / sign_mac.PLUGINS / PLUGINS[0]
        data = bytearray(plugin.read_bytes())
        data[len(data) // 3] ^= 1
        plugin.write_bytes(data)
        with self.assertRaises(Failed):
            sign_mac.check_app(app, Signer("-"))


if __name__ == "__main__":
    unittest.main()
