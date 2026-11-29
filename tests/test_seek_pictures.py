"""Task 8: the cache and worker behind the seek bar's card pictures (fakes: no VLC, no
network)."""

import logging
import os
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QImage

from services import recording_thumbs, seek_pictures
from services.seek_pictures import SeekPictures, SegmentGone

app = QCoreApplication.instance() or QCoreApplication([])


def image() -> QImage:
    img = QImage(8, 6, QImage.Format.Format_RGB32)
    img.fill(0x336699)
    return img


def wait_for(check, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if check():
            return True
        time.sleep(0.01)
    return False


class SeekPicturesTests(unittest.TestCase):
    def make(self, fetch=None, grab=None, clock=None):
        self.fetches, self.grabs = [], []

        def default_fetch(url, *_):
            self.fetches.append(url)
            return b"ts"

        def default_grab(path, *_):
            self.grabs.append(path)
            return image()

        folder = tempfile.mkdtemp()
        kwargs = {"clock": clock} if clock is not None else {}
        pictures = SeekPictures(folder, fetch or default_fetch, grab or default_grab, **kwargs)
        self.readies = []
        pictures.ready.connect(lambda: self.readies.append(True))
        self.addCleanup(pictures.close)
        return pictures

    def test_a_rested_hover_fetches_once_and_caches(self):
        pictures = self.make()
        k = ("s1", 7)
        self.assertIsNone(pictures.picture(k, "u7", True))
        self.assertIsNone(pictures.picture(k, "u7", True))
        self.assertTrue(wait_for(lambda: self.readies))
        self.assertEqual(self.fetches, ["u7"])
        got = pictures.picture(k, "u7", False)
        self.assertIsNotNone(got)
        self.assertFalse(got.isNull())
        self.assertEqual(self.fetches, ["u7"])

    def test_without_fetch_nothing_is_queued(self):
        pictures = self.make()
        self.assertIsNone(pictures.picture(("s", 1), "u", False))
        time.sleep(0.1)
        self.assertEqual(self.fetches, [])

    def test_only_the_newest_waiting_job_runs(self):
        release = threading.Event()
        started = threading.Event()

        def grab(path, *_):
            started.set()
            release.wait(3.0)
            return image()

        pictures = self.make(grab=grab)
        pictures.picture(("s", 1), "u1", True)
        self.assertTrue(started.wait(3.0))  # k1 is under way (blocked in its grab)
        pictures.picture(("s", 2), "u2", True)
        pictures.picture(("s", 3), "u3", True)  # replaces k2 while it waits
        release.set()
        self.assertTrue(wait_for(lambda: len(self.fetches) >= 2 and len(self.readies) >= 2))
        time.sleep(0.2)
        self.assertEqual(self.fetches, ["u1", "u3"])

    def test_an_evicted_segment_gives_no_picture_once(self):
        calls = []
        now = [100.0]

        def fetch(url, *_):
            calls.append(url)
            raise SegmentGone()  # 404: gone from the ring

        pictures = self.make(fetch=fetch, clock=lambda: now[0])
        k = ("s", 4)
        with self.assertNoLogs(seek_pictures.logger, level=logging.WARNING):
            self.assertIsNone(pictures.picture(k, "u4", True))
            self.assertTrue(wait_for(lambda: calls))
            time.sleep(0.2)
            app.processEvents()
            self.assertIsNone(pictures.picture(k, "u4", True))
            now[0] += seek_pictures.RETRY_S + 1.0  # (even much later)
            self.assertIsNone(pictures.picture(k, "u4", True))
            time.sleep(0.2)
        self.assertEqual(calls, ["u4"])
        self.assertEqual(self.readies, [])

    def test_a_segment_that_gave_nothing_is_asked_again_after_a_while(self):
        # A read that timed out before any byte, or the server busy: nothing for now. It is
        # not asked again at once (the card asks as the bar slides), but after RETRY_S.
        calls = []
        now = [100.0]

        def fetch(url, *_):
            calls.append(url)
            return None

        pictures = self.make(fetch=fetch, clock=lambda: now[0])
        k = ("s", 5)
        self.assertIsNone(pictures.picture(k, "u5", True))
        self.assertTrue(wait_for(lambda: k in pictures._again))
        self.assertIsNone(pictures.picture(k, "u5", True))
        now[0] += seek_pictures.RETRY_S - 1.0
        self.assertIsNone(pictures.picture(k, "u5", True))
        time.sleep(0.2)
        self.assertEqual(calls, ["u5"])
        now[0] += 2.0
        self.assertIsNone(pictures.picture(k, "u5", True))
        self.assertTrue(wait_for(lambda: len(calls) == 2))
        self.assertEqual(calls, ["u5", "u5"])
        self.assertEqual(self.readies, [])

    def test_the_cache_keeps_the_newest_images(self):
        pictures = self.make()
        for n in range(seek_pictures.CACHE_PICTURES + 3):
            pictures.picture(("s", n), f"u{n}", True)
            self.assertTrue(wait_for(lambda n=n: len(self.fetches) > n))
            self.assertTrue(wait_for(lambda n=n: pictures.picture(("s", n), "x", False)))
        self.assertIsNone(pictures.picture(("s", 0), "x", False))
        self.assertIsNotNone(pictures.picture(("s", seek_pictures.CACHE_PICTURES + 2), "x", False))

    def test_close_stops_the_worker(self):
        pictures = self.make()
        pictures.picture(("s", 1), "u1", True)
        self.assertTrue(wait_for(lambda: self.readies))
        pictures.close()
        self.assertFalse(pictures._worker.is_alive())
        self.assertIsNone(pictures.picture(("s", 2), "u2", True))  # closed: nothing more
        time.sleep(0.1)
        self.assertEqual(self.fetches, ["u1"])


class CloseTests(unittest.TestCase):
    def test_close_while_a_grab_blocks_cancels_it_and_returns_in_time(self):
        seen = []
        started = threading.Event()
        errors = []
        hook = threading.excepthook
        threading.excepthook = lambda args: errors.append(args)
        self.addCleanup(setattr, threading, "excepthook", hook)

        def grab(path, cancelled):
            started.set()
            while not cancelled():
                time.sleep(0.01)
            seen.append(cancelled())
            return image()

        pictures = SeekPictures(tempfile.mkdtemp(), lambda url, *_: b"ts", grab)
        pictures.picture(("s", 1), "u", True)
        self.assertTrue(started.wait(3.0))
        began = time.monotonic()
        pictures.close()
        self.assertLess(time.monotonic() - began, recording_thumbs.QUIT_WAIT_S)
        self.assertEqual(seen, [True])
        self.assertFalse(pictures._worker.is_alive())
        self.assertEqual(errors, [])

    def test_close_removes_the_segment_file(self):
        folder = tempfile.mkdtemp()
        pictures = SeekPictures(folder, lambda url, *_: b"ts", lambda path, *_: image())
        pictures.picture(("s", 1), "u", True)
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(folder, "segment.ts"))))
        pictures.close()
        self.assertFalse(os.path.exists(os.path.join(folder, "segment.ts")))


class FetchTests(unittest.TestCase):
    def test_a_trickling_stream_is_cut_at_the_read_time(self):
        class Slow:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read1(self, _n):
                time.sleep(0.3)
                return b"x"

        began = time.monotonic()
        with mock.patch.object(seek_pictures.urllib.request, "urlopen", lambda *a, **k: Slow()):
            data = seek_pictures.fetch_segment("http://127.0.0.1:9/x.ts")
        margin = seek_pictures.READ_S + seek_pictures.READ_TIMEOUT_S + 0.5
        self.assertLess(time.monotonic() - began, margin)
        self.assertTrue(data)

    def stream(self, *reads):
        """A response whose read1() gives each of `reads` in turn (an exception is raised)."""

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read1(self, _n, _reads=list(reads)):
                item = _reads.pop(0) if _reads else b""
                if isinstance(item, BaseException):
                    raise item
                return item

        return Stream()

    def test_a_read_that_times_out_keeps_what_came(self):
        # At the ring's newest end the side stream waits for the next segment: the read times
        # out after the segment's bytes, and those bytes are the picture's.
        response = self.stream(b"seg", b"ment", TimeoutError())
        with mock.patch.object(seek_pictures.urllib.request, "urlopen", lambda *a, **k: response):
            self.assertEqual(seek_pictures.fetch_segment("http://127.0.0.1:9/x.ts"), b"segment")

    def test_a_read_that_times_out_before_any_byte_gives_none(self):
        response = self.stream(TimeoutError())
        with mock.patch.object(seek_pictures.urllib.request, "urlopen", lambda *a, **k: response):
            self.assertIsNone(seek_pictures.fetch_segment("http://127.0.0.1:9/x.ts"))

    def test_a_404_says_the_segment_is_gone_and_a_503_gives_none(self):
        def refused(code):
            def urlopen(request, timeout=None):
                raise urllib.error.HTTPError(request.full_url, code, "no", {}, None)

            return urlopen

        url = "http://127.0.0.1:9/x.ts"
        with mock.patch.object(seek_pictures.urllib.request, "urlopen", refused(404)):
            with self.assertRaises(SegmentGone):
                seek_pictures.fetch_segment(url)
        with mock.patch.object(seek_pictures.urllib.request, "urlopen", refused(503)):
            self.assertIsNone(seek_pictures.fetch_segment(url))

    def test_the_read_timeout_is_short(self):
        seen = {}

        def urlopen(request, timeout=None):
            seen["timeout"] = timeout
            raise OSError

        with mock.patch.object(seek_pictures.urllib.request, "urlopen", urlopen):
            self.assertIsNone(seek_pictures.fetch_segment("http://127.0.0.1:9/x.ts"))
        self.assertLessEqual(seen["timeout"], 0.5)

    def test_a_bad_address_gives_none(self):
        self.assertIsNone(seek_pictures.fetch_segment("http://127.0.0.1:9/x.ts"))


if __name__ == "__main__":
    unittest.main()
