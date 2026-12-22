"""QiTV for Macs goes out signed by us and with Apple's word, or not at all: the workflow
(.github/workflows/main.yml) and the script that holds the certificate there
(scripts/sign_mac_on_github.sh), run with stand-ins for macOS's keychain. The repository is
public: the certificate must never be where something from outside runs, and no branch, fork or
pull request may reach it."""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
from typing import NamedTuple
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
SCRIPT = ROOT / "scripts" / "sign_mac_on_github.sh"
SECRETS = (
    "APPLE_DEVELOPER_ID_P12_B64",
    "APPLE_DEVELOPER_ID_PASS",
    "APPLE_NOTARY_KEY_B64",
    "APPLE_NOTARY_KEY_ID",
    "APPLE_NOTARY_ISSUER",
)
ARCHS = ("universal", "intel")


def without_comments(path: Path) -> str:
    return re.sub(r"^\s*#.*\n", "", path.read_text(encoding="utf-8"), flags=re.MULTILINE)


def jobs() -> dict[str, str]:
    """main.yml's jobs by name, each as its text."""
    text = without_comments(WORKFLOWS / "main.yml").split("\njobs:\n")[1]
    parts = re.split(r"^  (?=[\w-]+:\n)", text, flags=re.MULTILINE)[1:]
    return {part[: part.index(":")]: part for part in parts}


def steps(job: str) -> list[str]:
    return re.split(r"^      - ", job.split("    steps:\n")[1], flags=re.MULTILINE)[1:]


def step(job: str, name: str) -> str:
    return next(each for each in steps(job) if each.startswith(f"name: {name}"))


class SigningWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs()
        self.sign = self.jobs["sign-macos"]

    def test_the_job_that_signs_runs_nothing_from_outside(self):
        uses = re.findall(r"uses: (\S+)", self.sign)
        self.assertEqual(
            [each.split("@")[0] for each in uses],
            ["actions/checkout", "actions/download-artifact", "actions/upload-artifact"],
        )
        for each in uses:
            self.assertRegex(each, r"@[0-9a-f]{40}$")  # a commit: a tag can be moved
        self.assertIn("persist-credentials: false", self.sign)
        # No cache another run could have filled, no package, and nothing of the app is run.
        self.assertNotRegex(self.sign, r"(?i)cache|\buvx?\b|\bpip\b|\bbrew\b|curl|npm|--smoke")
        self.assertNotIn("cancel", self.sign)
        self.assertIn("runs-on: macos-latest\n", self.sign)  # a computer of its own

    def test_it_may_write_nothing(self):
        self.assertIn("    permissions:\n      contents: read\n    ", self.sign)
        self.assertEqual(self.sign.count("permissions:"), 1)
        self.assertNotIn("github.token", self.sign)

    def test_the_secrets_come_from_an_environment_of_main_alone(self):
        self.assertIn(
            "    environment: ${{ github.ref == 'refs/heads/main' && 'mac-signing' "
            "|| 'mac-trying' }}\n",
            self.sign,
        )
        for name, job in self.jobs.items():
            if name != "sign-macos":
                self.assertNotIn("environment:", job, name)
                self.assertNotIn("APPLE_", job, name)

    def test_the_secrets_are_in_reach_of_one_step_and_gone_before_the_next(self):
        every = steps(self.sign)
        holds = [each for each in every if "secrets." in each]
        self.assertEqual(len(holds), 1)
        for name in SECRETS:
            self.assertIn(f"{name}: ${{{{ secrets.{name} }}}}\n", holds[0])
        self.assertEqual(self.sign.count("secrets."), len(SECRETS))
        self.assertIn('run: sh scripts/sign_mac_on_github.sh "$ARCH"\n', holds[0])
        after = every[every.index(holds[0]) + 1]
        self.assertIn("if: always()\n", after)
        self.assertIn("run: sh scripts/sign_mac_on_github.sh clean\n", after)
        for each in every:  # nothing of GitHub's is pasted into a command
            self.assertNotIn("${{", each.split("run: ")[1] if "run: " in each else "")

    def test_what_is_signed_is_what_was_built(self):
        every = steps(self.sign)
        checks = [i for i, each in enumerate(every) if "shasum -a 256 --check" in each]
        holds = [i for i, each in enumerate(every) if "secrets." in each]
        self.assertEqual(len(checks), 1)
        self.assertLess(checks[0], holds[0])
        self.assertIn("SHA256: ${{ matrix.sha256 }}\n", every[checks[0]])
        self.assertIn("needs: [build-macos-universal, build-macos-intel]\n", self.sign)
        for arch in ARCHS:
            built = self.jobs[f"build-macos-{arch}"]
            self.assertIn("sha256: ${{ steps.unsigned.outputs.sha256 }}\n", built)
            self.assertIn(f"name: unsigned-mac-{arch}\n", built)
            self.assertIn(
                f"- arch: {arch}\n            sha256: "
                f"${{{{ needs.build-macos-{arch}.outputs.sha256 }}}}\n",
                self.sign,
            )
        self.assertIn("name: unsigned-mac-${{ matrix.arch }}\n", self.sign)

    def test_only_the_signing_job_hands_out_an_app_for_macs(self):
        for name, job in self.jobs.items():
            hands_out = [
                s for s in steps(job) if "upload-artifact" in s and "packaged-app-mac" in s
            ]
            self.assertEqual(len(hands_out), int(name == "sign-macos"), name)
        self.assertIn("name: packaged-app-macos-${{ matrix.arch }}\n", steps(self.sign)[-1])
        self.assertIn("if-no-files-found: error\n", steps(self.sign)[-1])
        self.assertNotIn("codesign", self.jobs["build-macos-universal"])

    def test_nothing_goes_out_unless_it_was_signed_and_then_tried(self):
        release, check = self.jobs["release"], self.jobs["check-macos"]
        self.assertRegex(release, r"needs: \[[^\]]*\bsign-macos, check-macos\b[^\]]*\]\n")
        self.assertIn("if: github.ref == 'refs/heads/main'\n", release)
        self.assertNotIn("continue-on-error", self.sign + check)
        self.assertNotRegex(self.sign, r"^    if:")
        # The very files that were signed.
        verify = step(release, "The Mac files are the signed ones")
        for arch in ARCHS:
            self.assertIn(f"needs.sign-macos.outputs.{arch} }}}}", verify)
        names = [each.split("\n")[0] for each in steps(release)]
        self.assertLess(
            names.index("name: The Mac files are the signed ones"),
            names.index("name: Create Release and Upload Assets"),
        )

    @unittest.skipUnless(shutil.which("bash") and shutil.which("shasum"), "the job's script")
    def test_the_release_takes_no_other_mac_files(self):
        script = step(self.jobs["release"], "The Mac files are the signed ones").split("run: |\n")[
            1
        ]
        with tempfile.TemporaryDirectory() as folder:
            sums = {}
            for arch in ARCHS:
                files = Path(folder) / f"packaged-app-macos-{arch}"
                files.mkdir()
                for kind in ("zip", "dmg"):
                    (files / f"qitv-macos-{arch}.{kind}").write_text(f"{arch} {kind}")
                sums[arch.upper()] = "\n".join(
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
                    for path in sorted(files.iterdir())
                )

            def takes(**env: str) -> bool:
                done = subprocess.run(
                    ["bash", "-e", "-c", textwrap.dedent(script)],
                    cwd=folder,
                    env={"PATH": os.environ["PATH"]} | sums | env,
                    capture_output=True,
                )
                return done.returncode == 0

            self.assertTrue(takes())
            self.assertFalse(takes(INTEL=""))  # that Mac's job noted nothing
            self.assertFalse(takes(INTEL="", UNIVERSAL=""))
            (Path(folder) / "packaged-app-macos-intel/qitv-macos-intel.dmg").write_text("another")
            self.assertFalse(takes())

    def test_the_signed_app_is_tried_on_both_macs_as_a_person_gets_it(self):
        check = self.jobs["check-macos"]
        self.assertIn("needs: sign-macos\n", check)
        self.assertNotIn("secrets.", check)
        self.assertRegex(check, r"arch: universal\n\s+runner: macos-latest\n")
        self.assertRegex(check, r"arch: intel\n\s+runner: macos-15-intel\n")
        out = step(check, "Take QiTV out of the disk image")
        self.assertIn("packaged-app/qitv-macos-$ARCH.dmg", out)
        self.assertIn('codesign --verify --deep --strict "$volume/QiTV.app"', out)
        smoke = step(check, "Smoke test the signed app")
        self.assertIn("dist/QiTV.app/Contents/MacOS/QiTV --smoke", smoke)
        self.assertIn("--pipeline --pip", smoke)
        # Its captions probe loads the downloaded libraries, which aren't signed by us.
        order = [each.split("\n")[0] for each in steps(check)]
        self.assertLess(
            order.index("name: Fetch the AI captions runtime"),
            order.index("name: Smoke test the signed app"),
        )
        self.assertIn("name: The packaged app's plugin cache is current", order)

    def test_apple_may_take_its_time(self):
        wait = re.search(r'^WAIT = "(\d+)m"', (ROOT / "scripts/sign_mac.py").read_text(), re.M)
        holds = next(each for each in steps(self.sign) if "secrets." in each)
        of_step = int(re.search(r"timeout-minutes: (\d+)", holds).group(1))
        of_job = int(re.search(r"^    timeout-minutes: (\d+)", self.sign, re.M).group(1))
        self.assertGreaterEqual(of_step, 2 * int(wait.group(1)) + 10)  # the app, then the image
        self.assertGreaterEqual(of_job, of_step + 5)

    def test_no_pull_request_starts_a_workflow(self):
        # A stranger's pull request runs nothing here; pull_request_target and workflow_run
        # would run it as main, which the environment lets in.
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            text = without_comments(path)
            started = re.search(r"^on:\n((?: .*\n|\n)+)", text, re.MULTILINE).group(1)
            self.assertEqual(
                set(re.findall(r"^  (\w+):", started, re.MULTILINE)), {"push", "workflow_dispatch"}
            )
            self.assertNotIn("secrets: inherit", text)


# ---- the script beside the certificate --------------------------------------------------------

GIVEN = {
    "APPLE_DEVELOPER_ID_P12_B64": base64.b64encode(b"the certificate").decode(),
    "APPLE_DEVELOPER_ID_PASS": "pass word $x",
    "APPLE_NOTARY_KEY_B64": base64.b64encode(b"the notary key").decode(),
    "APPLE_NOTARY_KEY_ID": "KEYID12345",
    "APPLE_NOTARY_ISSUER": "00000000-aaaa",
}
MAIN = {"GITHUB_REF": "refs/heads/main"}
BRANCH = {"GITHUB_REF": "refs/heads/tv/vlc"}
ONE = (
    "  1) 0123456789ABCDEF0123456789ABCDEF01234567 "
    '"Developer ID Application: Example Person (ABCDE12345)"\n'
)
SECURITY = """case "$1" in
import) cat "$2" >> "$LOG"; echo >> "$LOG" ;;
create-keychain) for last; do :; done; : > "$last" ;;
delete-keychain) rm "$2" ;;
find-identity) cat "$HERE/identities" ;;
list-keychains) [ "$#" -gt 3 ] || echo '    "/Users/runner/login.keychain-db"' ;;
esac"""
SIGNS = """import os, sys
with open(os.environ["LOG"], "a") as log:
    print("signs", *sys.argv[1:], file=log)
    print("isolated", sys.flags.isolated, file=log)
    for name in sorted(os.environ):
        if name.startswith(("QITV_", "APPLE_")):
            print(f"{name}={os.environ[name]}", file=log)
    if os.environ.get("QITV_NOTARY_KEY"):
        print(open(os.environ["QITV_NOTARY_KEY"]).read(), file=log)
        print(*sorted(os.listdir(os.environ["RUNNER_TEMP"] + "/qitv-signing")), file=log)
raise SystemExit(1 if os.environ["FAILS"] == "signs" else 0)
"""


class Ran(NamedTuple):
    ok: bool
    says: str
    did: str
    cleaned: bool
    clean_did: str
    left: bool


@unittest.skipUnless(shutil.which("sh") and Path("/usr/bin/python3").exists(), "a Mac's script")
class SigningScriptTests(unittest.TestCase):
    def on_github(self, env, identities=ONE, fails="") -> Ran:
        """The script on a made-up runner, then its `clean`. `fails`: the program (with its
        first word) that ends badly."""
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder)
            for name in ("bin", "temp", "scripts"):
                (here / name).mkdir()
            shutil.copy(SCRIPT, here / "scripts")
            (here / "scripts" / "sign_mac.py").write_text(SIGNS)
            (here / "identities").write_text(identities)
            for name, body in (("security", SECURITY), ("openssl", "echo 5ec4e7")):
                program = here / "bin" / name
                program.write_text(
                    f'#!/bin/sh\necho "{name} $*" >> "$LOG"\n{body}\n'
                    f'[ "{name} $1" != "$FAILS" ]\n'
                )
                program.chmod(0o755)
            log = here / "log"
            log.touch()
            kept = {
                name: value
                for name, value in os.environ.items()
                if not name.startswith(("QITV_", "APPLE_", "GITHUB_"))
            }
            kept |= {"HERE": folder, "LOG": str(log), "FAILS": fails}
            kept |= {"RUNNER_TEMP": str(here / "temp"), "PATH": f"{here}/bin:{os.environ['PATH']}"}

            def run(word: str, more: dict) -> subprocess.CompletedProcess:
                return subprocess.run(
                    ["sh", str(here / "scripts" / SCRIPT.name), word],
                    env=kept | more,
                    capture_output=True,
                    text=True,
                )

            ran = run("intel", env)
            did = log.read_text()
            cleaned = run("clean", {})
            return Ran(
                ran.returncode == 0,
                ran.stdout + ran.stderr,
                did.replace(folder, ""),
                cleaned.returncode == 0,
                log.read_text()[len(did) :].replace(folder, ""),
                (here / "temp" / "qitv-signing").exists(),
            )

    def test_on_main_it_signs_with_the_certificate_and_the_key(self):
        ran = self.on_github(GIVEN | MAIN)
        self.assertTrue(ran.ok, ran.says)
        self.assertEqual(
            ran.did[ran.did.index("signs ") :].splitlines(),
            [
                "signs dist/QiTV.app --zip dist/qitv-macos-intel.zip --window dist/window.dmg "
                "--dmg dist/qitv-macos-intel.dmg",
                "isolated 1",
                "QITV_NOTARY_ISSUER=00000000-aaaa",
                "QITV_NOTARY_KEY=/temp/qitv-signing/notary.p8",
                "QITV_NOTARY_KEY_ID=KEYID12345",
                "QITV_SIGN=0123456789ABCDEF0123456789ABCDEF01234567",
                "the notary key",
                "notary.p8 signing.keychain-db",  # the certificate's file is gone by then
            ],
        )
        self.assertRegex(
            ran.did,
            r"security import /temp/qitv-signing/id\.p12 .*-P pass word \$x .*\nthe certificate\n",
        )
        # codesign finds a key only in a keychain on the list; the one that was there stays.
        self.assertIn(
            "security list-keychains -d user -s /temp/qitv-signing/signing.keychain-db "
            "/Users/runner/login.keychain-db\n",
            ran.did,
        )
        for secret in (*GIVEN.values(), "the certificate", "the notary key", "5ec4e7"):
            self.assertNotIn(secret, ran.says)

    def test_on_main_it_signs_or_fails(self):
        for missing in (SECRETS, *((name,) for name in SECRETS)):
            for gone in ({}, dict.fromkeys(missing, "")):  # GitHub gives a missing one as ""
                env = {k: v for k, v in GIVEN.items() if k not in missing} | gone | MAIN
                with self.subTest(missing=missing, gone=gone):
                    ran = self.on_github(env)
                    self.assertFalse(ran.ok)
                    self.assertNotIn("signs ", ran.did)
                    self.assertRegex(ran.says, rf"(?m)^::error::.*{missing[0]}")

    def test_elsewhere_it_is_ad_hoc_and_the_certificate_must_not_be_there(self):
        ran = self.on_github(dict.fromkeys(SECRETS, "") | BRANCH)
        self.assertTrue(ran.ok, ran.says)
        self.assertRegex(ran.says, r"(?m)^::warning::.*ad hoc")
        self.assertIn("signs dist/QiTV.app", ran.did)
        self.assertNotRegex(ran.did, r"QITV_|security")
        for name in SECRETS:  # a secret of the whole repository: any branch could take it
            ran = self.on_github({name: GIVEN[name]} | BRANCH)
            self.assertFalse(ran.ok, name)
            self.assertNotIn("signs ", ran.did)
            self.assertRegex(ran.says, r"(?m)^::error::.*mac-signing")

    def test_without_the_one_certificate_that_is_meant_nothing_is_signed(self):
        apple = ONE.replace("Developer ID Application", "Apple Development")
        for identities in ("     0 valid identities found\n", apple, ONE + ONE.replace("0", "9")):
            with self.subTest(identities=identities):
                ran = self.on_github(GIVEN | MAIN, identities)
                self.assertFalse(ran.ok)
                self.assertNotIn("signs ", ran.did)
                self.assertRegex(ran.says, r"(?m)^::error::")

    def test_whatever_fails_the_keychain_and_the_key_are_taken_away(self):
        for fails in (
            "",
            "security create-keychain",
            "security import",
            "security set-key-partition-list",
            "security find-identity",
            "signs",
        ):
            with self.subTest(fails=fails):
                ran = self.on_github(GIVEN | MAIN, fails=fails)
                self.assertEqual(ran.ok, not fails)
                self.assertTrue(ran.cleaned)
                self.assertFalse(ran.left)
                self.assertIn("security delete-keychain /temp/qitv-signing", ran.clean_did)
        nothing = self.on_github(MAIN)  # also where nothing was made
        self.assertTrue(nothing.cleaned)
        self.assertFalse(nothing.left)


if __name__ == "__main__":
    unittest.main()
