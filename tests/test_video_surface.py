"""The widget libVLC draws into, with nothing of libVLC's on it (ui/video_surface.py)."""

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from ui.video_surface import VideoSurface

# The dark theme's rule for every widget, as main.py's qdarktheme.setup_theme gives the app.
THEME = "QWidget {background:rgba(32, 33, 36, 1.000)}"


class BehindTheVideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def colour_shown(self, platform: str) -> str:
        """The colour in the middle of a surface made on `platform`, on a themed page."""
        page = QWidget()
        page.setStyleSheet(THEME)
        with mock.patch("ui.video_surface.sys.platform", platform):
            surface = VideoSurface(page)
        page.resize(200, 100)
        surface.setGeometry(0, 0, 200, 100)
        page.show()
        self.addCleanup(page.close)
        return page.grab().toImage().pixelColor(100, 50).name()

    def test_on_linux_it_is_black_under_the_dark_theme(self):
        # 2.16.5 gave it a black style sheet there, which a subclass of QWidget does not paint
        # by itself: the video area was the theme's grey with nothing playing, and for a
        # moment at each change of the window's size (the blink of a fullscreen switch).
        self.assertEqual(self.colour_shown("linux"), "#000000")

    def test_elsewhere_it_paints_nothing(self):
        # macOS never repaints under an opaque native view (the module's own words): what is
        # behind it shows.
        self.assertEqual(self.colour_shown("darwin"), "#202124")
        self.assertEqual(self.colour_shown("win32"), "#202124")


if __name__ == "__main__":
    unittest.main()
