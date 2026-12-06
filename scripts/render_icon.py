"""The Windows icon: assets/qitv.ico, each size Windows shows drawn at that size from QiTV's
mark (ui.opening_mark: the tile, and assets/qitv-mark.svg's glyph).

    uv run python scripts/render_icon.py [OUT]   # assets/qitv.ico

The file is kept in the repository (qitv-windows.spec gives it to the .exe, main.py to the
windows): run this again when the mark changes. It draws offscreen, with no screen.

Windows shows an icon small: the taskbar at 24 px times the display's scale, a window's own
at 16 and 32 px times it. So, unlike the macOS icon (assets/qitv.icns: the tile 80% of its
box, a shadow round it), the tile fills the box and has no shadow, and the glyph's straight
edges are on whole pixels (`fitted`): its two stems the same width, the gap between them a
pixel at least. A thin lighter rim keeps the dark tile apart from a dark taskbar. 16 to 64 px
are 32-bit bitmaps and 256 px a PNG, the layout every reader of .ico files takes.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import struct
import sys
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = ROOT / "assets" / "qitv.ico"
_APP: list[Any] = []  # the QGuiApplication the painting needs, for the run

# 16, 24, 32 and 48 px, each times a display's scale (100%, 125%, 150%, 200%), and 256 px for
# Explorer's large views.
SIZES = (16, 20, 24, 32, 40, 48, 64, 256)
PNG_FROM = 256  # this size and larger are PNGs in the file
RIM_COLOR = "#45413e"  # the tile's edge, lighter: a dark taskbar is nearly the tile's colour
RIM_PER_PX = 80  # the rim is a pixel wide, and one more for each this many past the first

# The glyph's straight edges on the mark's 416 grid (assets/qitv-mark.svg), left to right…
HOOK_LEFT, BASE_LEFT, STEM_LEFT, GAP_LEFT = 68.5, 77.5, 107.5, 197.0
GAP_RIGHT, STEM_RIGHT, SERIF_RIGHT, BASE_RIGHT = 229.0, 318.5, 337.5, 348.0
# …and top to bottom.
HOOK_TOP, STEM_TOP, SERIF_BOTTOM, BASE_TOP, BASE_BOTTOM = 84.2, 88.5, 158.5, 255.5, 325.5
GLYPH_XS = (
    HOOK_LEFT,
    BASE_LEFT,
    STEM_LEFT,
    GAP_LEFT,
    GAP_RIGHT,
    STEM_RIGHT,
    SERIF_RIGHT,
    BASE_RIGHT,
)
GLYPH_YS = (HOOK_TOP, STEM_TOP, SERIF_BOTTOM, BASE_TOP, BASE_BOTTOM)

Fit = list[tuple[float, float]]  # (on the grid, in pixels), ascending


def _whole(value: float) -> int:
    """The nearest whole pixel (a half goes up)."""
    return math.floor(value + 0.5)


def fits(size: int) -> tuple[Fit, Fit]:
    """Where the grid's edges go in a `size` px box, across and down: the tile's on the box's,
    the glyph's on whole pixels. The widths are rounded, not the places: both stems
    `STEM_LEFT`…`GAP_LEFT` wide, the gap a pixel at least, the base as thick as the serif."""
    from ui.opening_mark import TILE

    per_unit = size / TILE.width()

    def px(unit: float) -> float:
        return (unit - TILE.x()) * per_unit

    def wide(units: float) -> int:
        return max(1, _whole(units * per_unit))

    gap, stem = wide(GAP_RIGHT - GAP_LEFT), wide(GAP_LEFT - STEM_LEFT)
    gap_left = _whole(px((GAP_LEFT + GAP_RIGHT) / 2) - gap / 2)
    gap_right = gap_left + gap
    stem_left, stem_right = gap_left - stem, gap_right + stem
    hook_left = min(_whole(px(HOOK_LEFT)), stem_left - 1)
    base_left = min(max(_whole(px(BASE_LEFT)), hook_left), stem_left - 1)
    serif_right = max(_whole(px(SERIF_RIGHT)), stem_right + 1)
    base_right = max(_whole(px(BASE_RIGHT)), serif_right)
    across: Fit = [
        (TILE.left(), 0),
        (HOOK_LEFT, hook_left),
        (BASE_LEFT, base_left),
        (STEM_LEFT, stem_left),
        (GAP_LEFT, gap_left),
        (GAP_RIGHT, gap_right),
        (STEM_RIGHT, stem_right),
        (SERIF_RIGHT, serif_right),
        (BASE_RIGHT, base_right),
        (TILE.right(), size),
    ]
    bar = wide(BASE_BOTTOM - BASE_TOP)
    top, bottom = _whole(px(STEM_TOP)), _whole(px(BASE_BOTTOM))
    down: Fit = [
        (TILE.top(), 0),
        (HOOK_TOP, top - _whole((STEM_TOP - HOOK_TOP) * per_unit)),
        (STEM_TOP, top),
        (SERIF_BOTTOM, top + bar),
        (BASE_TOP, bottom - bar),
        (BASE_BOTTOM, bottom),
        (TILE.bottom(), size),
    ]
    return across, down


def _placed(fit: Fit, unit: float) -> float:
    """`unit` in pixels: in a straight line between the two edges of `fit` it lies between."""
    for (low, low_px), (high, high_px) in zip(fit, fit[1:]):
        if unit <= high:
            return low_px + (unit - low) * (high_px - low_px) / (high - low)
    return fit[-1][1]


def fitted(size: int) -> Any:
    """The mark's glyph for a `size` px box (a QPainterPath in pixels), its edges as `fits`
    places them and its curves between them."""
    from PySide6.QtGui import QPainterPath

    from ui.opening_mark import MARK_PATH

    across, down = fits(size)
    kinds = QPainterPath.ElementType
    path = QPainterPath()
    curve: list[float] = []
    for i in range(MARK_PATH.elementCount()):
        element = MARK_PATH.elementAt(i)
        x, y = _placed(across, element.x), _placed(down, element.y)
        if element.type == kinds.MoveToElement:
            path.moveTo(x, y)
        elif element.type == kinds.LineToElement:
            path.lineTo(x, y)
        else:  # a curve's three points, one element each
            curve += [x, y]
            if len(curve) == 6:
                path.cubicTo(*curve)
                curve = []
    path.closeSubpath()
    return path


def draw(size: int) -> Any:
    """The icon at `size` px (a QImage): the tile filling the box, its rim, the glyph."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

    from ui.opening_mark import FILL_COLOR, TILE, TILE_COLOR, TILE_RADIUS

    if QGuiApplication.instance() is None:
        _APP.append(QGuiApplication(["render_icon"]))
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(Qt.GlobalColor.transparent))
    radius = TILE_RADIUS * size / TILE.width()
    rim = 1 + size // RIM_PER_PX
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(RIM_COLOR))
        painter.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
        painter.setBrush(TILE_COLOR)
        inner = QRectF(rim, rim, size - 2 * rim, size - 2 * rim)
        painter.drawRoundedRect(inner, radius - rim, radius - rim)
        painter.setBrush(FILL_COLOR)
        painter.drawPath(fitted(size))
    finally:
        painter.end()
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def _png(image: Any) -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise OSError("could not write a PNG")
    return bytes(buffer.data().data())


def _bitmap(image: Any) -> bytes:
    """`image` as an .ico's bitmap: the header (its height the picture's and the mask's), the
    32-bit rows from the bottom up, then the mask (a bit per pixel, set where the pixel is
    transparent, its rows padded to 32 bits)."""
    width, height = image.width(), image.height()
    header = struct.pack("<IiiHHIIiiII", 40, width, 2 * height, 1, 32, 0, 0, 0, 0, 0, 0)
    rows, mask = [], []
    for y in range(height - 1, -1, -1):
        pixels = [image.pixel(x, y) for x in range(width)]  # 0xAARRGGBB
        rows.append(struct.pack(f"<{width}I", *pixels))
        bits = bytearray((width + 31) // 32 * 4)
        for x, pixel in enumerate(pixels):
            if not pixel >> 24:
                bits[x // 8] |= 0x80 >> (x % 8)
        mask.append(bytes(bits))
    return header + b"".join(rows) + b"".join(mask)


def pack(pictures: Sequence[Any]) -> bytes:
    """An .ico of `pictures` (square QImages), in their order."""
    bodies = [_png(p) if p.width() >= PNG_FROM else _bitmap(p) for p in pictures]
    offset = 6 + 16 * len(pictures)
    listed = [struct.pack("<HHH", 0, 1, len(pictures))]
    for picture, body in zip(pictures, bodies):
        side = picture.width() % 256  # 0 says 256
        listed.append(struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(body), offset))
        offset += len(body)
    return b"".join(listed + bodies)


def render(out: Path) -> Path:
    """Draws the icon's sizes into `out` (an .ico), its folders made as needed."""
    data = pack([draw(size) for size in SIZES])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out = render(Path(args[0]) if args else DEFAULT_OUT)
    print(f"{out}: {', '.join(str(size) for size in SIZES)} px, {out.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
