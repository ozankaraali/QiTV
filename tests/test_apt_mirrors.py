"""Ubuntu's packages in the workflow (scripts/apt_install_on_github.sh), run with a stand-in for
sudo: a mirror that is too slow gives way to the next one, and a build is not held up by it."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "apt_install_on_github.sh"
MIRRORS = (
    "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
    "https://archive.ubuntu.com/ubuntu/\tpriority:2\n"
    "https://security.ubuntu.com/ubuntu/\tpriority:3\n"
)
# Notes each apt-get with the mirror that is first by then. A download from a slow one ends as
# `timeout` ends it, with 124.
SUDO = r"""
import os, re, subprocess, sys
args = sys.argv[1:]
if args[0] != "timeout":
    sys.exit(subprocess.call(args))
rows = [line.split("\t") for line in open(os.environ["APT_MIRRORS"])]
first = min(rows, key=lambda row: int(row[1].removeprefix("priority:")))[0].split("/")[2]
what = "update" if "update" in args else "download" if "--download-only" in args else "install"
with open(os.environ["NOTES"], "a") as notes:
    notes.write(f"{what} {first} {args[3]}\n")
if what == "download" and first in os.environ["SLOW"].split():
    sys.exit(124)
"""


@unittest.skipIf(os.name == "nt", "a script for Ubuntu")
class AptMirrors(unittest.TestCase):
    def run_script(self, *slow: str) -> tuple[subprocess.CompletedProcess[str], list[str], str]:
        with tempfile.TemporaryDirectory() as folder:
            at = Path(folder)
            (at / "sudo.py").write_text(SUDO, encoding="utf-8")
            (at / "sudo").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{at}/sudo.py" "$@"\n')
            (at / "sudo").chmod(0o755)
            (at / "mirrors").write_text(MIRRORS, encoding="utf-8")
            env = {
                **os.environ,
                "PATH": f"{at}:{os.environ['PATH']}",
                "APT_MIRRORS": str(at / "mirrors"),
                "NOTES": str(at / "notes"),
                "SLOW": " ".join(slow),
            }
            done = subprocess.run(
                ["sh", str(SCRIPT), "vlc", "xvfb"], env=env, capture_output=True, text=True, timeout=60
            )
            return done, (at / "notes").read_text().splitlines(), (at / "mirrors").read_text()

    def test_a_good_mirror_is_kept(self):
        done, notes, mirrors = self.run_script()
        azure = "azure.archive.ubuntu.com"
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(notes, [f"update {azure} 90", f"download {azure} 90", f"install {azure} 1200"])
        self.assertEqual(mirrors, MIRRORS)
        self.assertNotIn("::warning::", done.stdout)

    def test_a_slow_mirror_gives_way_to_the_next(self):
        done, notes, mirrors = self.run_script("azure.archive.ubuntu.com")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([line.split()[1] for line in notes if line.startswith("download")],
                         ["azure.archive.ubuntu.com", "archive.ubuntu.com"])
        self.assertEqual(notes[-1], "install archive.ubuntu.com 1200")
        self.assertIn("azure.archive.ubuntu.com/ubuntu/\tpriority:11\n", mirrors)
        self.assertEqual(done.stdout.count("::warning::"), 1)

    def test_with_every_mirror_slow_the_first_is_asked_again_without_hurry(self):
        slow = ["azure.archive.ubuntu.com", "archive.ubuntu.com", "security.ubuntu.com"]
        done, notes, _ = self.run_script(*slow)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([line.split()[1] for line in notes if line.startswith("download")], slow)
        self.assertEqual(notes[-1], "install azure.archive.ubuntu.com 1200")

    def test_the_workflow_installs_with_it_alone(self):
        text = (ROOT / ".github" / "workflows" / "main.yml").read_text(encoding="utf-8")
        commands = re.sub(r"^\s*#.*\n", "", text, flags=re.MULTILINE)
        self.assertNotRegex(commands, r"apt(-get)?\s.*install")
        self.assertEqual(commands.count("sh scripts/apt_install_on_github.sh "), 2)


if __name__ == "__main__":
    unittest.main()
