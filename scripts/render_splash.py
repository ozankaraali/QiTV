"""The build's splash image: QiTV's mark (ui.opening_mark) at DRAWN_AT, its tile and its
glyph's outline drawn whole, not yet filled, which PyInstaller's bootloader shows on Windows and
Linux from the double-click while the one-file app unpacks, before Python runs
(qitv-windows.spec, qitv-linux.spec). The splash helper's first frame has the same tile and
outline in the same place (ui/splash_helper.py); it then fills and blooms, its light and shadow
coming in, and stays lit until the window opens (ruling P2-12).

    uv run python scripts/render_splash.py [--style windows|linux] [OUT]   # build/splash.png
                                               # and, for Linux, build/splash.tcl beside it
    uv run python scripts/render_splash.py --check-tcl-tk

The tile's own square (TILE_PX, the tile's 400 of the mark's 416 grid units: 100 px of
MARK_PX), one pixel per pixel, with no light and no shadow: Tk can't show them. On Windows it
keys out one colour, so every pixel is opaque or transparent (a partly transparent one would
show that colour as a fringe); on Linux it shows no transparency, so the tile's colour fills the
still's corners and a script for the end of PyInstaller's own (rounding_script, written beside
the image; qitv-linux.spec adds it) shows the still through a few windows that together are the
tile's rounded shape, the same pixels as on Windows. The style is this system's unless given. It
draws offscreen, with no screen. --check-tcl-tk says whether this Python has the Tcl/Tk that
PyInstaller's splash needs (tkinter, a threaded Tcl, shared libraries) and exits 1 if not: CI
runs both before packaging.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any, Optional, Sequence

Rectangle = tuple[int, int, int, int]  # x, y, width, height

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = ROOT / "build" / "splash.png"
_APP: list[Any] = []  # the QGuiApplication the painting needs, for the run


STYLES = ("windows", "linux")


def _tile_px() -> int:
    """The tile's side in pixels: 100 (of MARK_PX 104), on whole pixels, so the still's edges
    are the tile's own."""
    from ui.opening_mark import GRID, MARK_PX, TILE

    side = TILE.width() * MARK_PX / GRID
    offset = TILE.x() * MARK_PX / GRID
    if side != round(side) or offset != round(offset):
        raise ValueError("the tile is not on whole pixels")
    return round(side)


TILE_PX = _tile_px()
OPAQUE_FROM = 128  # Windows: a pixel at least half covered is opaque, any other transparent
STILL_NAME = "qitv-still"  # Linux: the title of each of the still's windows (rounding_script)


def system_style() -> str:
    return "windows" if sys.platform == "win32" else "linux"


def render(out: Path, style: Optional[str] = None) -> Path:
    """Paints the drawn outline's tile and glyph (DRAWN_AT) into `out` (a PNG) in `style` (by
    default this system's), its folders made as needed; on Linux the script that rounds the
    tile's corners goes beside it (the image's name, ending .tcl)."""
    style = style or system_style()
    image = _still(style)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(out), "PNG"):
        raise OSError(f"could not write {out}")
    if style == "linux":
        from ui.opening_mark import TILE_COLOR

        script = rounding_script(tile_rectangles(), TILE_COLOR.name())
        script_path(out).write_text(script, encoding="utf-8")
    return out


def script_path(out: Path) -> Path:
    """Where render() writes the Linux still's rounding script."""
    return out.with_suffix(".tcl")


def _still(style: str) -> Any:
    """The still in `style`, a QImage."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

    from ui.opening_mark import DRAWN_AT, GRID, MARK_PX, TILE, TILE_COLOR, paint_mark

    if style not in STYLES:
        raise ValueError(f"no style {style!r}")
    if QGuiApplication.instance() is None:
        _APP.append(QGuiApplication(["render_splash"]))
    image = QImage(MARK_PX, MARK_PX, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(TILE_COLOR if style == "linux" else QColor(Qt.GlobalColor.transparent))
    painter = QPainter(image)
    try:
        # As the helper's window paints its mark (MARK_PX in the middle of its stage), bare.
        paint_mark(painter, QRectF(image.rect()), DRAWN_AT, bare=True)
    finally:
        painter.end()
    inset = round(TILE.x() * MARK_PX / GRID)  # the tile's own square, 2 px in
    image = image.copy(inset, inset, TILE_PX, TILE_PX)
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    if style == "windows":
        for y in range(image.height()):
            for x in range(image.width()):
                color = image.pixelColor(x, y)
                if color.alpha() >= OPAQUE_FROM:
                    color.setAlpha(255)
                    image.setPixelColor(x, y, color)
                else:
                    image.setPixelColor(x, y, QColor(0, 0, 0, 0))
    return image


def rectangles(spans: Sequence[tuple[int, int]]) -> list[Rectangle]:
    """The rectangles that together are exactly the shape whose row y is the pixels from
    spans[y][0] up to, not including, spans[y][1]: for each extent a row has, the rows that
    reach at least as far on both sides, which must lie together (ValueError for a shape with
    a waist). The largest first."""
    found = []
    for first, end in sorted(set(spans)):
        rows = [y for y, (a, b) in enumerate(spans) if a <= first and end <= b]
        if end <= first or rows != list(range(rows[0], rows[-1] + 1)):
            raise ValueError(f"no rectangles for a shape with rows {first} to {end} apart")
        found.append((first, rows[0], end - first, len(rows)))
    return sorted(found, key=lambda part: (-part[2] * part[3], part))


def tile_rectangles() -> list[Rectangle]:
    """The tile's rounded shape, the Windows still's opaque pixels, as rectangles(): 14 of
    them, each a window of the Linux still (rounding_script)."""
    image = _still("windows")
    spans = []
    for y in range(image.height()):
        opaque = [x for x in range(image.width()) if image.pixelColor(x, y).alpha()]
        if not opaque or opaque != list(range(opaque[0], opaque[-1] + 1)):
            raise ValueError(f"the tile's row {y} is not one run of pixels")
        spans.append((opaque[0], opaque[-1] + 1))
    return rectangles(spans)


_ROUNDING = """\
# QiTV: Tk on X11 can't leave the still's corners out, so the still shows through windows
# that together are the tile's rounded shape (_parts: x y width height in the still), and
# PyInstaller's own window goes under them all (_under). Its change comes last, so that a
# Tk that refuses a window leaves the square still.
catch {
    set _tile %(colour)s
    set _parts {%(parts)s}
    set _under {%(under)s}
    set _n 0
    foreach _part $_parts {
        lassign $_part _x _y _w _h
        set _top .part[incr _n]
        toplevel $_top -background $_tile -borderwidth 0 -highlightthickness 0
        wm title $_top %(name)s
        wm overrideredirect $_top 1
        wm attributes $_top -topmost 1
        wm geometry $_top +[expr {$x_position + $_x}]+[expr {$y_position + $_y}]
        canvas $_top.canvas -width $_w -height $_h -background $_tile \\
            -borderwidth 0 -highlightthickness 0
        $_top.canvas create image \\
            [expr {$image_width / 2 - $_x}] [expr {$image_height / 2 - $_y}] -image splash_image
        pack $_top.canvas
    }
    lassign $_under _x _y _w _h
    wm title . %(name)s
    . configure -background $_tile
    .root configure -background $_tile
    .root.canvas configure -width $_w -height $_h -background $_tile
    .root.canvas coords 1 [expr {$image_width / 2 - $_x}] [expr {$image_height / 2 - $_y}]
    wm geometry . +[expr {$x_position + $_x}]+[expr {$y_position + $_y}]
}
"""


def rounding_script(parts: Sequence[Rectangle], colour: str) -> str:
    """Tcl for the end of PyInstaller's splash script on Linux (its always-on-top one, whose
    window, canvas, image and place the script uses by their names there): a window with no
    frame, on top, on each of `parts` (the still's rectangles to show), each with the still in
    register, on `colour` (the tile's, so that none of Tk's grey shows first). PyInstaller's
    own window, which shows first in Tk's grey, shrinks to what all of `parts` share and so
    lies under them. All of them are titled STILL_NAME."""
    left = max(x for x, _y, _width, _height in parts)
    top = max(y for _x, y, _width, _height in parts)
    right = min(x + width for x, _y, width, _height in parts)
    bottom = min(y + height for _x, y, _width, height in parts)
    if right <= left or bottom <= top:
        raise ValueError("the rectangles share no pixel")
    listed = " ".join("{%d %d %d %d}" % part for part in parts)
    under = "%d %d %d %d" % (left, top, right - left, bottom - top)
    return _ROUNDING % {"colour": colour, "parts": listed, "under": under, "name": STILL_NAME}


def tcl_tk_problems(info: Any) -> list[str]:
    """What PyInstaller's Splash target would refuse in this Python's Tcl/Tk (`info`, its
    PyInstaller.utils.hooks.tcl_tk.tcltk_info); empty when the splash can be built."""
    if not info.available:
        return ["no tkinter (Tcl/Tk) in this Python"]
    problems = []
    if not info.tcl_threaded:
        problems.append("its Tcl is not threaded")
    if not info.tcl_shared_library or not info.tk_shared_library:
        problems.append("its Tcl/Tk is not in shared libraries (a static _tkinter)")
    return problems


def check_tcl_tk() -> int:
    """Prints this Python's Tcl/Tk; 0 when PyInstaller's splash can be built with it."""
    from PyInstaller.utils.hooks.tcl_tk import tcltk_info

    print(f"Python: {sys.executable} {sys.version.split()[0]}")
    problems = tcl_tk_problems(tcltk_info)
    if tcltk_info.available:
        print(f"Tcl {tcltk_info.tcl_version}, Tk {tcltk_info.tk_version}")
        print(f"Tcl: {tcltk_info.tcl_shared_library}")
        print(f"Tk: {tcltk_info.tk_shared_library}")
    for problem in problems:
        print(f"::error::The splash cannot be built: {problem} ({sys.executable}).")
    return 1 if problems else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--check-tcl-tk"]:
        return check_tcl_tk()
    style = None
    if args[:1] == ["--style"] and len(args) >= 2 and args[1] in STYLES:
        style, args = args[1], args[2:]
    if len(args) > 1 or (args and args[0].startswith("-")):
        print(__doc__, file=sys.stderr)
        return 2
    style = style or system_style()
    out = render(Path(args[0]) if args else DEFAULT_OUT, style)
    script = f" and {script_path(out)}" if style == "linux" else ""
    print(f"Wrote {out}{script} ({style})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
