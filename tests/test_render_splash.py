"""The build's splash image (scripts/render_splash.py): the bare tile and the glyph's outline,
drawn whole and not yet filled (the loop at DRAWN_AT, ruling P2-12), the tile's own 100 px
square, which PyInstaller's bootloader shows on Windows (its corners keyed out: every pixel
opaque or transparent) and Linux (its corners the tile's colour: Tk there has no transparency,
so the build's script shows the still through a few windows that together are the tile's
rounded shape) while the one file unpacks; the splash helper's first frame has the same tile and
outline in the same place, then fills, its light and shadow coming in. The macOS app has none,
and CI renders it (and checks for Tcl/Tk) before packaging."""

import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QRegion
from PySide6.QtWidgets import QApplication, QWidget

from scripts import render_splash
from scripts.render_splash import TILE_PX
from ui import splash_helper
from ui.opening_mark import (
    FILL_COLOR,
    MARK_PX,
    REDUCED_MOTION_ENV,
    STAGE_PX,
    STROKE_COLOR,
    TILE_COLOR,
    OpeningMark,
)

app = QApplication.instance() or QApplication([])

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "render_splash.py"
WORKFLOW = ROOT / ".github" / "workflows" / "main.yml"
NO_SCREEN = ("QT_QPA_PLATFORM", "DISPLAY", "WAYLAND_DISPLAY")
INSET = (STAGE_PX - TILE_PX) // 2  # where the tile sits in the helper's window


def render(out: Path, style: str) -> QImage:
    """The script run as CI runs it, with no screen and no Qt platform chosen."""
    env = {k: v for k, v in os.environ.items() if k not in NO_SCREEN}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--style", style, str(out)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    image = QImage(str(out))
    if image.isNull():
        raise AssertionError(f"no image at {out}")
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def near(color: QColor, wanted: QColor, slack: int = 6) -> bool:
    return all(
        abs(a - b) <= slack for a, b in zip(color.getRgb()[:3], wanted.getRgb()[:3], strict=True)
    )


def pixels(image: QImage) -> list[tuple[int, int, QColor]]:
    width, height = image.width(), image.height()
    return [(x, y, image.pixelColor(x, y)) for x in range(width) for y in range(height)]


def helper_first_frame() -> QImage:
    """What the splash helper's window paints first over the bootloader's still: its mark
    started held from now (as _SplashWindow.begin starts it over a still), its light coming in
    from none, onto a transparent window, at one device pixel per pixel."""
    now = 1000.0
    mark = OpeningMark(clock=lambda: now)
    mark.resize(STAGE_PX, STAGE_PX)
    with mock.patch.dict(os.environ, {REDUCED_MOTION_ENV: "0"}):
        mark.start(now, light_in_s=splash_helper.LIGHT_IN_MS / 1000, held=True)
    image = QImage(STAGE_PX, STAGE_PX, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    mark.render(image, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    mark.deleteLater()
    return image.convertToFormat(QImage.Format.Format_ARGB32)


class RenderSplashTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.windows = render(Path(folder.name) / "nested" / "windows.png", "windows")
        cls.linux = render(Path(folder.name) / "linux.png", "linux")
        cls.shown = helper_first_frame()

    def outlined_tile(self, image):
        """The glyph's outline, drawn whole and not filled, on the tile."""
        opaque = [color for _x, _y, color in pixels(image) if color.alpha() == 255]
        self.assertGreater(sum(near(c, STROKE_COLOR) for c in opaque), 300)
        self.assertLess(sum(near(c, FILL_COLOR) for c in opaque), 20)  # no fill yet
        self.assertGreater(sum(near(c, TILE_COLOR) for c in opaque), 6000)

    def test_on_windows_every_pixel_is_opaque_or_keyed_out(self):
        # Tk keys out one colour there: a pixel partly transparent would show it as a fringe.
        image = self.windows
        self.assertEqual((image.width(), image.height()), (TILE_PX, TILE_PX))
        self.assertEqual({color.alpha() for _x, _y, color in pixels(image)}, {0, 255})
        last = TILE_PX - 1
        for x, y in ((0, 0), (last, 0), (0, last), (last, last)):
            self.assertEqual(image.pixelColor(x, y).alpha(), 0, (x, y))
        self.outlined_tile(image)

    def test_on_linux_the_corners_are_the_tiles_colour(self):
        # Tk there shows no transparency: a square dark tile, never a grey box around it (the
        # build's script shows it through windows that leave its corners out, RoundedTileTests).
        image = self.linux
        self.assertEqual((image.width(), image.height()), (TILE_PX, TILE_PX))
        self.assertEqual({color.alpha() for _x, _y, color in pixels(image)}, {255})
        last = TILE_PX - 1
        for x, y in ((0, 0), (last, 0), (0, last), (last, last), (1, 50), (50, last)):
            self.assertEqual(image.pixelColor(x, y).rgb(), TILE_COLOR.rgb(), (x, y))
        self.outlined_tile(image)

    def test_the_helper_first_shows_the_same_tile_and_outline_with_no_light(self):
        # Where the still is opaque and so is the helper's first frame, the pixels are the
        # same; around the tile the helper draws nothing yet (its light and shadow come in).
        for name, still in (("windows", self.windows), ("linux", self.linux)):
            with self.subTest(name):
                compared = []
                for x, y, color in pixels(still):
                    shown = self.shown.pixelColor(INSET + x, INSET + y)
                    if color.alpha() == 255 and shown.alpha() == 255:
                        compared.append(
                            max(abs(a - b) for a, b in zip(color.getRgb(), shown.getRgb()))
                        )
                self.assertGreater(len(compared), 9000)  # the 100 px tile but its corners
                self.assertLessEqual(max(compared), 1)
        outside = [
            color.alpha()
            for x, y, color in pixels(self.shown)
            if not (INSET <= x < INSET + TILE_PX and INSET <= y < INSET + TILE_PX)
        ]
        self.assertEqual(set(outside), {0})

    def test_it_is_the_tiles_own_square(self):
        # The tile is 400 of the mark's 416 grid units: 100 of its MARK_PX, on whole pixels,
        # so the still's edges are the tile's own and only its corners round off at the swap.
        self.assertEqual(TILE_PX, 100)
        self.assertEqual(MARK_PX, 104)
        top, left = self.windows.pixelColor(TILE_PX // 2, 0), self.windows.pixelColor(0, 50)
        self.assertEqual((top.alpha(), left.alpha()), (255, 255))  # the tile reaches its edges

    def test_the_still_sits_where_the_helpers_tile_is(self):
        # Tk centres the still as the helper centres its window (int(x + 0.5 * spare room));
        # 240 - 100 is even, so the still's corner is the helper's tile's on any screen.
        for area in (QRect(0, 0, 1280, 800), QRect(0, 0, 1281, 801), QRect(1920, -40, 1367, 769)):
            with self.subTest(area=area):
                screen = mock.Mock()
                screen.geometry.return_value = area
                with mock.patch.object(QGuiApplication, "primaryScreen", return_value=screen):
                    window = splash_helper.centred_on_primary()
                still = (
                    area.x() + int(0.5 * (area.width() - TILE_PX)),
                    area.y() + int(0.5 * (area.height() - TILE_PX)),
                )
                self.assertEqual((window.x() + INSET, window.y() + INSET), still)


# Tk's commands as the build's script uses them, each call noted (no display, no Tk): the
# variables are those PyInstaller's script has set by then, the three widgets those it made.
FAKE_TK = r"""
set calls {}
proc widget {path} {
    proc $path {args} "lappend ::calls \[linsert \$args 0 $path\]"
}
proc toplevel {path args} { lappend ::calls [linsert $args 0 toplevel $path]; widget $path }
proc canvas {path args} { lappend ::calls [linsert $args 0 canvas $path]; widget $path }
proc pack {args} { lappend ::calls [linsert $args 0 pack] }
proc wm {args} { lappend ::calls [linsert $args 0 wm] }
widget .
widget .root
widget .root.canvas
set image_width 100
set image_height 100
set x_position 910
set y_position 490
"""
STILL_AT = (910, 490)


def run_in_tcl(script: str, before: str = "") -> list[tuple[str, ...]]:
    """The calls `script` makes of Tk, run by a real Tcl over FAKE_TK: Python's own (tkinter),
    else the system's tclsh (the Python of CI's tests has no tkinter). With neither, the test
    is skipped."""
    try:
        import tkinter
    except ImportError:
        return run_in_tclsh(FAKE_TK + before + "\n" + script)
    tcl = tkinter.Tcl()
    tcl.eval(FAKE_TK + before)
    tcl.eval(script)
    return [tuple(tcl.splitlist(call)) for call in tcl.splitlist(tcl.eval("set calls"))]


# Each call's words with a unit separator between them, the calls with a record separator.
TELL_CALLS = """
set told {}
foreach call $calls { lappend told [join $call \\037] }
puts -nonewline [join $told \\036]
"""


def run_in_tclsh(source: str) -> list[tuple[str, ...]]:
    """The calls `source` makes of Tk, run by the system's tclsh."""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        raise unittest.SkipTest("no Tcl here (neither tkinter nor tclsh)")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "splash.tcl"
        path.write_text(source + TELL_CALLS, encoding="utf-8")
        done = subprocess.run(
            [tclsh, str(path)], capture_output=True, text=True, timeout=60, check=False
        )
    if done.returncode != 0:
        raise AssertionError(f"tclsh failed: {done.stderr.strip()}")
    if not done.stdout:
        return []
    return [tuple(record.split("\x1f")) for record in done.stdout.split("\x1e")]


def options(words: tuple[str, ...]) -> dict[str, str]:
    return dict(zip(words[0::2], words[1::2], strict=True))


def note_wm(shown: dict[str, dict], what: str, window: str, values: tuple[str, ...]) -> None:
    """One `wm` call, noted on its window."""
    if what == "geometry":
        x, y = values[0].lstrip("+").split("+")
        shown[window]["at"] = (int(x), int(y))
    elif what == "overrideredirect":
        shown[window]["bypass"] = values[0]
    elif what == "attributes":
        shown[window]["attributes"] = options(values)
    elif what == "title":
        shown[window]["title"] = values[0]


def note_canvas(window: dict, call: tuple[str, ...]) -> None:
    """One call that makes or changes a window's canvas, noted on the window."""
    if call[0] == "canvas" or call[1] == "configure":
        window.setdefault("canvas options", {}).update(options(call[2:]))
    elif call[1:3] == ("create", "image"):
        window["image"] = (int(call[3]), int(call[4]))
        window["picture"] = options(call[5:])
    elif call[1] == "coords":
        window["item"] = call[2]
        window["image"] = (int(call[3]), int(call[4]))


def windows_shown(made: list[tuple[str, ...]]) -> dict[str, dict]:
    """Each window the calls leave: where it is on screen, its canvas's size, where the
    still's top left corner is in it, and how it was set up."""
    shown: dict[str, dict] = {".": {"canvas": ".root.canvas"}}
    for call in made:
        if call[0] == "toplevel":
            shown[call[1]] = {"canvas": call[1] + ".canvas", "made": options(call[2:])}
    canvases = {window["canvas"]: window for window in shown.values()}
    for call in made:
        if call[0] == "wm":
            note_wm(shown, call[1], call[2], call[3:])
        elif call[0] in canvases or (call[0] == "canvas" and call[1] in canvases):
            note_canvas(canvases[call[1] if call[0] == "canvas" else call[0]], call)
    for window in shown.values():
        if "canvas options" in window:
            window["size"] = tuple(int(window["canvas options"][k]) for k in ("-width", "-height"))
        if "image" in window:  # a canvas places an image by its middle
            half = TILE_PX // 2
            window["still"] = (window["image"][0] - half, window["image"][1] - half)
    return shown


class RoundedTileTests(unittest.TestCase):
    """On Linux Tk can't leave the still's corners out, so the build's script shows the still
    through windows: rectangles that together are the tile's rounded shape."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.windows = render(cls.folder / "windows.png", "windows")
        cls.linux = render(cls.folder / "linux.png", "linux")
        cls.shape = {(x, y) for x, y, color in pixels(cls.windows) if color.alpha() == 255}
        cls.parts = render_splash.tile_rectangles()
        cls.script = render_splash.rounding_script(cls.parts, TILE_COLOR.name())

    def test_rectangles_of_a_shape_given_by_its_rows(self):
        # A plus sign, 4 by 4: its bar and its post, each across every row it spans.
        plus = [(1, 3), (0, 4), (0, 4), (1, 3)]
        self.assertEqual(sorted(render_splash.rectangles(plus)), [(0, 1, 4, 2), (1, 0, 2, 4)])
        self.assertEqual(render_splash.rectangles([(2, 7)] * 3), [(2, 0, 5, 3)])
        # Lopsided, a T on its side: the bar is only as long as its one row reaches.
        lopsided = [(0, 2), (0, 4), (0, 2)]
        self.assertEqual(sorted(render_splash.rectangles(lopsided)), [(0, 0, 2, 3), (0, 1, 4, 1)])

    def test_a_shape_with_a_waist_is_refused(self):
        # Rows 0 and 2 are wider than row 1 between them: no rectangle spans the wide rows.
        with self.assertRaises(ValueError):
            render_splash.rectangles([(0, 4), (1, 3), (0, 4)])

    def test_the_tiles_rectangles_are_exactly_its_rounded_shape(self):
        covered = set()
        for x, y, width, height in self.parts:
            self.assertGreater(min(width, height), 0)
            covered |= {(i, j) for i in range(x, x + width) for j in range(y, y + height)}
        self.assertEqual(covered, self.shape)  # the Windows still's opaque pixels
        self.assertNotIn((0, 0), covered)
        self.assertIn((TILE_PX // 2, 0), covered)

    def test_they_are_few_and_the_largest_comes_first(self):
        # Each is a window on the user's screen.
        self.assertLessEqual(len(self.parts), 16)
        areas = [width * height for _x, _y, width, height in self.parts]
        self.assertEqual(areas, sorted(areas, reverse=True))
        self.assertEqual(len(set(self.parts)), len(self.parts))

    def test_the_script_shows_the_still_through_a_window_on_each_rectangle(self):
        shown = windows_shown(run_in_tcl(self.script))
        on_screen = {}
        for name, window in shown.items():
            with self.subTest(name):
                x, y = window["at"][0] - STILL_AT[0], window["at"][1] - STILL_AT[1]
                on_screen[name] = (x, y, *window["size"])
                # The still in register: its corner where the single window's corner was.
                self.assertEqual(window["still"], (-x, -y))
                self.assertEqual(window["canvas options"]["-background"], TILE_COLOR.name())
        own = on_screen.pop(".")
        self.assertEqual(len(on_screen), len(self.parts))
        self.assertEqual(set(on_screen.values()), set(self.parts))
        # PyInstaller's own window lies under every one of them, its image (the canvas's first
        # item) moved with it: nothing of it shows alone (its first paint is Tk's grey).
        self.assertEqual(shown["."]["item"], "1")
        self.assertEqual(shown["."]["title"], render_splash.STILL_NAME)
        left, top, width, height = own
        self.assertGreater(min(width, height), 0)
        for x, y, w, h in self.parts:
            self.assertTrue(x <= left and y <= top, (own, x, y))
            self.assertTrue(left + width <= x + w and top + height <= y + h, (own, x, y, w, h))

    def test_each_of_its_windows_is_set_up_as_pyinstallers_own(self):
        shown = windows_shown(run_in_tcl(self.script))
        del shown["."]
        self.assertEqual(len(shown), len(self.parts))
        for name, window in shown.items():
            with self.subTest(name):
                self.assertEqual(window["bypass"], "1")  # no frame, placed where asked
                # One name for all the still's windows, for whoever lists a screen's windows.
                self.assertEqual(window["title"], render_splash.STILL_NAME)
                self.assertEqual(window["attributes"], {"-topmost": "1"})
                self.assertEqual(window["made"]["-background"], TILE_COLOR.name())
                self.assertEqual(window["picture"], {"-image": "splash_image"})
                for option in ("-borderwidth", "-highlightthickness"):
                    self.assertEqual(window["canvas options"][option], "0")

    def test_a_tk_that_refuses_a_window_leaves_the_square_still(self):
        # The script fails as a whole or not at all: PyInstaller's window is changed last.
        refusing = 'proc toplevel {path args} { error "no window" }\n'
        made = run_in_tcl(self.script, before=refusing)
        self.assertEqual(made, [])
        third = (
            "rename toplevel made_toplevel\n"
            "proc toplevel {path args} {\n"
            '    if {[incr ::count] == 3} { error "no window" }\n'
            "    made_toplevel $path {*}$args\n"
            "}\n"
        )
        made = run_in_tcl(self.script, before=third)
        self.assertEqual(sum(call[0] == "toplevel" for call in made), 2)
        named = (".", ".root", ".root.canvas")
        self.assertEqual([call for call in made if call[0] in named or "." in call[2:3]], [])

    def test_the_script_is_written_beside_the_linux_still_only(self):
        self.assertEqual((self.folder / "linux.tcl").read_text(encoding="utf-8"), self.script)
        self.assertFalse((self.folder / "windows.tcl").exists())

    def test_the_script_counts_on_what_pyinstallers_own_has(self):
        # The names the rounding uses, in the script PyInstaller generates for this build.
        from PyInstaller.building import splash_templates

        script = splash_templates.build_script(text_options={}, always_on_top=True)
        for needed in (
            "frame .root\n",
            "canvas .root.canvas ",
            "set x_position ",
            "set y_position ",
            "set image_width ",
            "set image_height ",
            "wm overrideredirect . 1",
            "wm attributes       . -topmost 1",
        ):
            self.assertIn(needed, script)
        # The image is the canvas's first item, placed by its middle.
        first = script[script.index(".root.canvas create ") :]
        self.assertTrue(first.startswith(".root.canvas create image "), first[:60])
        self.assertIn("[expr {$image_width / 2}]", first)


def calls(spec: str) -> dict:
    tree = ast.parse((ROOT / spec).read_text(encoding="utf-8"))
    return {
        getattr(node.func, "id", ""): node for node in ast.walk(tree) if isinstance(node, ast.Call)
    }


class SpecTests(unittest.TestCase):
    def test_the_windows_and_linux_apps_show_it_while_they_unpack(self):
        for spec in ("qitv-windows.spec", "qitv-linux.spec"):
            with self.subTest(spec):
                found = calls(spec)
                splash = found["RoundedSplash" if "linux" in spec else "Splash"]
                self.assertEqual(ast.literal_eval(splash.args[0]), "build/splash.png")
                keywords = {k.arg: ast.unparse(k.value) for k in splash.keywords}
                self.assertEqual(keywords["binaries"], "a.binaries")
                self.assertEqual(keywords["datas"], "a.datas")
                self.assertEqual(keywords["text_pos"], "None")
                self.assertEqual(keywords["always_on_top"], "True")
                # Centred on the primary screen, as the splash helper centres its window (by
                # default, X11's Tk centres it on the whole virtual screen).
                self.assertEqual(keywords["center"], "'primary'")
                # One file: the splash target and its binaries go into the executable.
                exe = [ast.unparse(arg) for arg in found["EXE"].args]
                self.assertIn("splash", exe)
                self.assertIn("splash.binaries", exe)
                self.assertLess(exe.index("a.scripts"), exe.index("splash"))

    def test_the_linux_apps_script_ends_with_the_rounding(self):
        # The spec's own class, over a stand-in for PyInstaller's: what the bootloader runs is
        # PyInstaller's script, then build/splash.tcl, and the file PyInstaller keeps says so.
        source = (ROOT / "qitv-linux.spec").read_text(encoding="utf-8")
        (rounded,) = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ClassDef) and node.name == "RoundedSplash"
        ]
        self.assertEqual([ast.unparse(base) for base in rounded.bases], ["Splash"])

        class Splash:
            def __init__(self, script_name):
                self.script_name = script_name

            def generate_script(self):
                Path(self.script_name).write_text("wm geometry . +1+2", encoding="utf-8")
                return "wm geometry . +1+2"

        scope = {"Splash": Splash, "Path": Path}
        exec(ast.get_source_segment(source, rounded), scope)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "build").mkdir()
            (Path(folder) / "build" / "splash.tcl").write_text("catch {\n}\n", encoding="utf-8")
            kept = Path(folder) / "splash_script.tcl"
            before = os.getcwd()
            os.chdir(folder)
            try:
                script = scope["RoundedSplash"](str(kept)).generate_script()
            finally:
                os.chdir(before)
            self.assertEqual(script, "wm geometry . +1+2\ncatch {\n}\n")
            self.assertEqual(kept.read_text(encoding="utf-8"), script)
        self.assertNotIn("RoundedSplash", calls("qitv-windows.spec"))
        self.assertNotIn("splash.tcl", (ROOT / "qitv-windows.spec").read_text(encoding="utf-8"))

    def test_the_mac_app_has_none(self):
        # PyInstaller's splash doesn't run in a macOS bundle (Tk on a second thread).
        self.assertNotIn("Splash", calls("qitv-macos.spec"))


class WorkflowTests(unittest.TestCase):
    def test_windows_and_linux_check_tcl_tk_and_render_it_before_packaging(self):
        steps = WORKFLOW.read_text(encoding="utf-8").split("      - name: ")
        packaging = {
            step.split("\n", 1)[0]: index
            for index, step in enumerate(steps)
            if "uv run pyinstaller" in step
        }
        for name, index in packaging.items():
            with self.subTest(name):
                before = "".join(steps[:index])
                job = before.rsplit("runs-on: ", 1)[1]
                checked = "uv run python scripts/render_splash.py --check-tcl-tk" in job
                rendered = "uv run python scripts/render_splash.py\n" in job
                if "macOS" in name:
                    self.assertFalse(checked or rendered)
                else:
                    self.assertTrue(checked, "no Tcl/Tk check before packaging")
                    self.assertTrue(rendered, "no splash image before packaging")
                    self.assertLess(
                        job.index("--check-tcl-tk"), job.index("scripts/render_splash.py\n")
                    )


class CheckTclTkTests(unittest.TestCase):
    def test_the_check_names_what_is_missing(self):
        from scripts import render_splash

        class Missing:
            available = False
            tcl_threaded = False
            tcl_shared_library = None
            tk_shared_library = None
            tcl_version = None
            tk_version = None

        problems = render_splash.tcl_tk_problems(Missing())
        self.assertTrue(problems)
        self.assertIn("tkinter", problems[0])

        class Found(Missing):
            available = True
            tcl_threaded = True
            tcl_shared_library = "/py/lib/libtcl9.0.so"
            tk_shared_library = "/py/lib/libtcl9tk9.0.so"
            tcl_version = (9, 0)
            tk_version = (9, 0)

        self.assertEqual(render_splash.tcl_tk_problems(Found()), [])
        unthreaded = type("Unthreaded", (Found,), {"tcl_threaded": False})
        self.assertEqual(len(render_splash.tcl_tk_problems(unthreaded())), 1)
        static = type("Static", (Found,), {"tk_shared_library": None})
        self.assertEqual(len(render_splash.tcl_tk_problems(static())), 1)


if __name__ == "__main__":
    unittest.main()
