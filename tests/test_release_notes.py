"""A release's text on GitHub is the version's notes, docs/release-notes-<version>.md, word for
word: the release job reads them (.github/workflows/main.yml). Until 2.17.5 they were copied in
by hand after each release, and five releases went out without."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "main.yml"


def release_job() -> str:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    return workflow[workflow.index("\n  release:\n") :]


def notes_script() -> str:
    """The lines of the job's "Get Version" step that choose the release's text."""
    job = release_job()
    start = job.index('          notes="docs/release-notes-$version.md"')
    end = job.index("          fi\n", start) + len("          fi\n")
    return textwrap.dedent(job[start:end])


class ReleaseTextTests(unittest.TestCase):
    def test_the_release_job_gives_the_notes_to_the_release(self):
        job = release_job()
        self.assertIn("body_path: ${{ env.NOTES }}", job)
        # GitHub's own list of changes only where a version has no notes
        self.assertIn("generate_release_notes: ${{ env.GENERATED_NOTES }}", job)
        # and the line every release had stays for such a version (the action falls back to it)
        self.assertIn("body: |\n            > **Please always download", job)

    @unittest.skipUnless(shutil.which("bash"), "the job's script is bash")
    def test_the_job_names_the_versions_notes_or_says_they_are_missing(self):
        script = notes_script()
        with tempfile.TemporaryDirectory() as folder:
            docs = Path(folder) / "docs"
            docs.mkdir()
            (docs / "release-notes-1.2.3.md").write_text("# QiTV 1.2.3\n", encoding="utf-8")
            (docs / "release-notes-1.2.4.md").write_text("", encoding="utf-8")
            for version, names, generated, warns in (
                ("1.2.3", "docs/release-notes-1.2.3.md", "false", False),
                ("1.2.4", "", "true", True),  # empty notes are none
                ("1.2.5", "", "true", True),
            ):
                with self.subTest(version=version):
                    env_file = Path(folder) / f"env-{version}"
                    done = subprocess.run(
                        ["bash", "-e", "-c", script],
                        cwd=folder,
                        env={"version": version, "GITHUB_ENV": str(env_file), "PATH": "/bin"},
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(
                        env_file.read_text(encoding="utf-8").splitlines(),
                        [f"NOTES={names}", f"GENERATED_NOTES={generated}"],
                    )
                    self.assertEqual("::warning::" in done.stdout, warns, done.stdout)

    def test_no_variable_of_the_job_takes_a_name_github_keeps(self):
        # (GITHUB_ENV refuses names that start with GITHUB_)
        for line in notes_script().splitlines():
            if ">> $GITHUB_ENV" in line:
                name = line.split('echo "', 1)[1].split("=", 1)[0]
                self.assertFalse(name.startswith(("GITHUB_", "RUNNER_")), name)


if __name__ == "__main__":
    unittest.main()
