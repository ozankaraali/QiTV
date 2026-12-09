"""scripts/install-linux.sh installs QiTV (latest release, local binary, dev checkout, or
--uninstall) and writes the desktop entry's Exec= line safely for any path characters."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "install-linux.sh"
TEMPLATE = REPO / "assets" / "qitv.desktop"
# Each in a folder name of its own: those sed and the Exec key read as their own, and plain ones.
NAMES = {
    "ampersand": "This & That",
    "pipe": "a|b",
    "backslash": "back\\slash",
    "backtick": "back`tick",
    "dollar": "pay$HOME",
    "percent": "100%u",
    "quote": 'say "hi"',
    "apostrophe": "it's",
    "space": "My Apps",
    "plain": "apps",
}


def _key_string(value: str) -> str:
    """A desktop entry's string value as read: its escapes (\\s \\n \\t \\r \\\\) undone."""
    out, i = [], 0
    escapes = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            if value[i + 1] not in escapes:
                raise ValueError(f"invalid escape in {value!r}")  # GLib refuses the key
            out.append(escapes[value[i + 1]])
            i += 2
        else:
            out.append(value[i])
            i += 1
    return "".join(out)


def exec_argv(value: str) -> list[str]:
    """The program and arguments an Exec= value starts, read as the Desktop Entry spec (and
    GLib) read it: the string's escapes, the trailing %F field code, then %% as %, then the
    quoting (in double quotes, a backslash escapes " ` $ and itself)."""
    text = _key_string(value)
    if text.endswith(" %F"):
        text = text[:-3]
        trailing = ["%F"]
    else:
        trailing = []
    if "%" in text.replace("%%", ""):
        raise ValueError(f"a field code in {value!r}")
    text = text.replace("%%", "%")
    args: list[str] = []
    arg: list[str] = []
    started = quoted = False
    i = 0
    while i < len(text):
        c = text[i]
        if quoted:
            if c == "\\" and i + 1 < len(text) and text[i + 1] in '"`$\\':
                arg.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                quoted = False
            else:
                arg.append(c)
        elif c == '"':
            quoted = started = True
        elif c == " ":
            if started:
                args.append("".join(arg))
                arg, started = [], False
        elif c in "\t\n'\\><~|&;$*?#()`":
            raise ValueError(f"{c!r} not quoted in {value!r}")  # reserved: quoted or wrong
        else:
            arg.append(c)
            started = True
        i += 1
    if quoted:
        raise ValueError(f"a quote left open in {value!r}")
    if started:
        args.append("".join(arg))
    return args + trailing


@unittest.skipUnless(shutil.which("bash"), "bash required for install-linux.sh")
class InstallLinuxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="qitv-install-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def _run(
        self, home: Path, script: Path | None, *args: str, stdin_text: str | None = None, env=None
    ) -> subprocess.CompletedProcess[str]:
        home.mkdir(parents=True, exist_ok=True)
        run_env = {**os.environ, "HOME": str(home), **(env or {})}
        cmd = ["bash", str(script), *args] if script is not None else ["bash", "-s", "--", *args]
        return subprocess.run(
            cmd,
            input=stdin_text,
            env=run_env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _read_exec(self, home: Path) -> list[str]:
        entry = home / ".local" / "share" / "applications" / "qitv.desktop"
        lines = entry.read_text(encoding="utf-8").splitlines()
        template = TEMPLATE.read_text(encoding="utf-8").splitlines()
        self.assertEqual(  # every other line as the template has it
            [line for line in lines if not line.startswith("Exec=")],
            [line for line in template if not line.startswith("Exec=")],
        )
        execs = [line[len("Exec=") :] for line in lines if line.startswith("Exec=")]
        self.assertEqual(len(execs), 1, lines)
        return exec_argv(execs[0])

    def install(self, home: Path, script: Path, *args: str) -> list[str]:
        done = self._run(home, script, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return self._read_exec(home)

    def test_the_release_binarys_exec_line_names_where_it_was_installed(self):
        binary = self.root / "download" / "qitv-linux"
        binary.parent.mkdir()
        binary.write_text("#!/bin/sh\n", encoding="utf-8")
        for case, name in NAMES.items():
            with self.subTest(case):
                home = self.root / "homes" / case / name
                argv = self.install(home, SCRIPT, str(binary))
                installed = home / ".local" / "bin" / "qitv-linux"
                symlink = home / ".local" / "bin" / "qitv"
                self.assertEqual(argv, [str(installed), "%F"])
                self.assertTrue(installed.is_file())
                self.assertTrue(symlink.is_symlink())
                self.assertEqual(os.readlink(symlink), "qitv-linux")

    def test_a_checkouts_exec_line_names_its_python_and_main_py(self):
        for case, name in NAMES.items():
            with self.subTest(case):
                checkout = self.root / "checkouts" / case / name
                (checkout / "scripts").mkdir(parents=True)
                (checkout / "assets").mkdir()
                (checkout / "venv" / "bin").mkdir(parents=True)
                shutil.copy(SCRIPT, checkout / "scripts" / SCRIPT.name)
                shutil.copy(TEMPLATE, checkout / "assets" / TEMPLATE.name)
                shutil.copy(REPO / "assets" / "qitv.png", checkout / "assets" / "qitv.png")
                (checkout / "venv" / "bin" / "python").write_text("", encoding="utf-8")
                (checkout / "main.py").write_text("", encoding="utf-8")
                argv = self.install(self.root / "home", checkout / "scripts" / SCRIPT.name)
                self.assertEqual(
                    argv,
                    [str(checkout / "venv" / "bin" / "python"), str(checkout / "main.py"), "%F"],
                )

    def test_dev_checkout_also_finds_dot_venv(self):
        checkout = self.root / "uv-checkout"
        (checkout / "scripts").mkdir(parents=True)
        (checkout / "assets").mkdir()
        (checkout / ".venv" / "bin").mkdir(parents=True)
        shutil.copy(SCRIPT, checkout / "scripts" / SCRIPT.name)
        shutil.copy(TEMPLATE, checkout / "assets" / TEMPLATE.name)
        shutil.copy(REPO / "assets" / "qitv.png", checkout / "assets" / "qitv.png")
        (checkout / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
        (checkout / "main.py").write_text("", encoding="utf-8")
        argv = self.install(self.root / "uv-home", checkout / "scripts" / SCRIPT.name)
        self.assertEqual(
            argv,
            [str(checkout / ".venv" / "bin" / "python"), str(checkout / "main.py"), "%F"],
        )

    @unittest.skipUnless(shutil.which("curl"), "curl required for piped remote install test")
    def test_piped_remote_install_and_uninstall(self):
        # Simulate `curl ... | bash` with local file:// URLs (no network in unit tests).
        fake_elf = self.root / "qitv-linux.elf"
        fake_elf.write_bytes(b"\x7fELF" + b"\x00" * 64)
        fake_icon = REPO / "assets" / "qitv.png"
        home = self.root / "piped-home"
        config_dir = home / ".config" / "qitv"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text("{}", encoding="utf-8")
        script_text = SCRIPT.read_text(encoding="utf-8")

        done = self._run(
            home,
            None,
            stdin_text=script_text,
            env={
                "QITV_SKIP_CHECKS": "1",
                "QITV_RELEASE_URL": fake_elf.as_uri(),
                "QITV_ICON_URL": fake_icon.as_uri(),
            },
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        installed = home / ".local" / "bin" / "qitv-linux"
        symlink = home / ".local" / "bin" / "qitv"
        icon = home / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "qitv.png"
        desktop = home / ".local" / "share" / "applications" / "qitv.desktop"
        self.assertEqual(installed.read_bytes(), fake_elf.read_bytes())
        self.assertTrue(symlink.is_symlink())
        self.assertTrue(icon.is_file())
        self.assertEqual(self._read_exec(home), [str(installed), "%F"])

        # Uninstall removes installed files and keeps user settings in ~/.config/qitv.
        removed = self._run(home, None, "--uninstall", stdin_text=script_text)
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(installed.exists())
        self.assertFalse(symlink.exists())
        self.assertFalse(icon.exists())
        self.assertFalse(desktop.exists())
        self.assertTrue((config_dir / "config.json").is_file())

    @unittest.skipUnless(shutil.which("curl"), "curl required for ELF validation test")
    def test_piped_remote_install_rejects_non_elf_payload(self):
        bad_payload = self.root / "not-found.html"
        bad_payload.write_text("<html>404 Not Found</html>", encoding="utf-8")
        home = self.root / "bad-home"
        script_text = SCRIPT.read_text(encoding="utf-8")
        # Override uname in PATH to x86_64 so verify_elf_binary runs on any host architecture.
        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        uname = fake_bin / "uname"
        uname.write_text("#!/bin/sh\necho x86_64\n", encoding="utf-8")
        uname.chmod(0o755)
        done = self._run(
            home,
            None,
            stdin_text=script_text,
            env={
                "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                "QITV_RELEASE_URL": bad_payload.as_uri(),
                "QITV_ICON_URL": (REPO / "assets" / "qitv.png").as_uri(),
            },
        )
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not a valid Linux binary", done.stderr)
        self.assertFalse((home / ".local" / "bin" / "qitv-linux").exists())


if __name__ == "__main__":
    unittest.main()
