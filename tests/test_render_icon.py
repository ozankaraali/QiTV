"""The Windows icon (assets/qitv.ico) and the script that draws it (scripts/render_icon.py).

2026-12-06: the file held one 256 px image in the macOS icon's layout (the tile 80% of its
box, a soft shadow round it), so every size Windows shows was a scaled copy of it: on the
taskbar the tile took 19 of the 24 px and went into a dark taskbar's own colour, and the
glyph's two stems ran together. The file now holds each size Windows shows, drawn at that
size from QiTV's mark: the tile fills the box, and the straight edges are on whole pixels.

Each check runs on the file in the repository and on what the script draws on this machine.
"""

import math
import os
from pathlib import Path
import struct
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QIcon, QImage, QImageReader
from PySide6.QtWidgets import QApplication

from ui.opening_mark import FILL_COLOR, MARK_PATH, TILE, TILE_COLOR, TILE_RADIUS

app = QApplication.instance() or QApplication([])

ROOT = Path(__file__).resolve().parent.parent
ICON = ROOT / "assets" / "qitv.ico"
# What Windows shows an icon at: 16, 24, 32 and 48 px, each times the display's scale (100%,
# 125%, 150%, 200%), and 256 px in Explorer's large views.
WINDOWS_SIZES = [16, 20, 24, 32, 40, 48, 64, 256]
PNG = b"\x89PNG\r\n\x1a\n"
NEAR = 2  # a channel this close is the same colour


def entries(path: Path) -> list[tuple[int, int, bytes]]:
    """The .ico's images in the file's order: (width, height, the image's bytes)."""
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind) == (0, 1), "not an .ico"
    found = []
    for i in range(count):
        width, height, _colors, _zero, _planes, _bits, size, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + 16 * i
        )
        found.append((width or 256, height or 256, data[offset : offset + size]))
    return found


def images(path: Path) -> dict[int, QImage]:
    """The .ico's images as Qt reads them, by their width."""
    reader = QImageReader(str(path))
    found = {}
    for i in range(reader.imageCount()):
        reader.jumpToImage(i)
        image = reader.read().convertToFormat(QImage.Format.Format_ARGB32)
        found[image.width()] = image
    return found


def same(color: QColor, other: QColor) -> bool:
    return all(
        abs(a - b) <= NEAR
        for a, b in zip(color.getRgb(), other.getRgb())  # red, green, blue, alpha
    )


def runs(flags: list[bool]) -> list[tuple[int, int]]:
    """The (first, one past the last) of each run of True."""
    found, start = [], None
    for i, flag in enumerate([*flags, False]):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            found.append((start, i))
            start = None
    return found


class IconFileTests(unittest.TestCase):
    path = ICON

    @classmethod
    def setUpClass(cls):
        cls.entries = entries(cls.path)
        cls.images = images(cls.path)

    def each(self):
        self.assertEqual(sorted(self.images), WINDOWS_SIZES)
        for size in WINDOWS_SIZES:
            with self.subTest(size=size):
                yield size, self.images[size]

    def stems(self, size: int, image: QImage) -> list[tuple[int, int]]:
        """The glyph's runs in the row through the middle: its two stems."""
        row = size // 2
        return runs([same(image.pixelColor(x, row), FILL_COLOR) for x in range(size)])

    def test_it_holds_each_size_windows_shows(self):
        self.assertEqual([(w, h) for w, h, _ in self.entries], [(s, s) for s in WINDOWS_SIZES])

    def test_the_256_is_a_png_and_the_others_are_32_bit_bitmaps(self):
        # the layout every reader of .ico files takes
        for width, height, data in self.entries:
            with self.subTest(size=width):
                if width == 256:
                    self.assertTrue(data.startswith(PNG))
                    continue
                header, wide, tall, planes, bits = struct.unpack_from("<IiiHH", data)
                self.assertEqual((header, wide, planes, bits), (40, width, 1, 32))
                self.assertEqual(tall, 2 * height)  # the picture and its mask

    def test_qt_reads_each_size(self):
        # the windows' icons are made from these (main.py: app.setWindowIcon)
        sizes = sorted({size.width() for size in QIcon(str(self.path)).availableSizes()})
        self.assertEqual(sizes, WINDOWS_SIZES)

    def test_the_tile_fills_the_box(self):
        for size, image in self.each():
            middle, last = size // 2, size - 1
            for x, y in ((0, middle), (last, middle), (middle, 0), (middle, last)):
                self.assertEqual(image.pixelColor(x, y).alpha(), 255, (x, y))
            for x, y in ((0, 0), (last, 0), (0, last), (last, last)):
                self.assertEqual(image.pixelColor(x, y).alpha(), 0, (x, y))

    def test_only_the_round_corners_are_partly_transparent(self):
        # no shadow round the tile
        for size, image in self.each():
            corner = math.ceil(TILE_RADIUS * size / TILE.width()) + 1
            soft = [
                (x, y)
                for y in range(size)
                for x in range(size)
                if 0 < image.pixelColor(x, y).alpha() < 255
                and not ((x < corner or x >= size - corner) and (y < corner or y >= size - corner))
            ]
            self.assertEqual(soft, [])

    def test_the_two_stems_are_alike_and_apart(self):
        for size, image in self.each():
            stems = self.stems(size, image)
            self.assertEqual(len(stems), 2, stems)
            (first, gap), (second, end) = stems
            self.assertEqual(gap - first, end - second)
            self.assertGreaterEqual(second - gap, 1)

    def test_the_stems_edges_are_on_whole_pixels(self):
        # between the glyph's left and right, the row is the glyph's colour or the tile's: no
        # pixel half of each
        for size, image in self.each():
            row = size // 2
            (first, _), (_, end) = self.stems(size, image)
            mixed = [
                x
                for x in range(first - 1, end + 1)
                if not same(image.pixelColor(x, row), FILL_COLOR)
                and not same(image.pixelColor(x, row), TILE_COLOR)
            ]
            self.assertEqual(mixed, [])

    def test_the_base_is_one_bar_with_its_edges_on_whole_pixels(self):
        # down the gap between the stems: the tile, the base, the tile
        for size, image in self.each():
            (_, gap), _ = self.stems(size, image)
            column = [image.pixelColor(gap, y) for y in range(size // 2, size - size // 8)]
            base = runs([same(color, FILL_COLOR) for color in column])
            self.assertEqual(len(base), 1, base)
            self.assertGreaterEqual(base[0][0], 1)
            mixed = [
                y
                for y, color in enumerate(column)
                if not same(color, FILL_COLOR) and not same(color, TILE_COLOR)
            ]
            self.assertEqual(mixed, [])

    def test_the_glyph_sits_in_the_middle(self):
        for size, image in self.each():
            columns = [
                any(same(image.pixelColor(x, y), FILL_COLOR) for y in range(size))
                for x in range(size)
            ]
            left = columns.index(True)
            right = size - (size - columns[::-1].index(True))
            self.assertLessEqual(abs(left - right), 1, (left, right))


class RenderedIconTests(IconFileTests):
    """The same of what scripts/render_icon.py draws here."""

    @classmethod
    def setUpClass(cls):
        from scripts import render_icon

        cls.script = render_icon
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.path = render_icon.render(Path(folder.name) / "made" / "qitv.ico")
        super().setUpClass()

    def test_the_script_draws_windows_sizes(self):
        self.assertEqual(list(self.script.SIZES), WINDOWS_SIZES)

    def test_the_edges_it_fits_are_the_marks_own(self):
        # the mark's file changed: the script's edges are named again
        points = [MARK_PATH.elementAt(i) for i in range(MARK_PATH.elementCount())]
        xs = {round(point.x, 2) for point in points}
        ys = {round(point.y, 2) for point in points}
        self.assertLessEqual(set(self.script.GLYPH_XS), xs)
        self.assertLessEqual(set(self.script.GLYPH_YS), ys)


if __name__ == "__main__":
    unittest.main()
