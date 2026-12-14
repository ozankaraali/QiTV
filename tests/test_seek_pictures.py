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
from PySide6.QtGui import QColor, QImage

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


def shade(n: int) -> QImage:
    """A picture told from the others by how light it is (a JPEG keeps that)."""
    img = QImage(8, 6, QImage.Format.Format_RGB32)
    img.fill(QColor(40 * n, 40 * n, 40 * n))
    return img


def shade_of(picture: QImage) -> int:
    return round(picture.pixelColor(4, 3).red() / 40)


class KeptPicturesTests(unittest.TestCase):
    """2.17.11 (the owner: "we can periodically take some frames"): as the buffer grows a
    picture of it is kept every so often, small, so the card has one for any second at once."""

    make = SeekPicturesTests.make

    def shades(self, **kwargs):
        """Pictures whose n-th made is `shade(n)` (from 1)."""

        def grab(path, *_):
            self.grabs.append(path)
            return shade(len(self.grabs))

        return self.make(grab=grab, **kwargs)

    def kept(self, pictures, seq, start, sid="s"):
        made = len(self.readies)
        self.assertTrue(pictures.keep((sid, seq), f"u{seq}", start))
        self.assertTrue(wait_for(lambda: len(self.readies) > made))

    def test_a_picture_of_the_growing_buffer_is_kept_every_half_minute(self):
        pictures = self.shades()
        self.kept(pictures, 1, 0.0)
        self.assertFalse(pictures.keep(("s", 2), "u2", 6.0))
        self.assertFalse(pictures.keep(("s", 5), "u5", seek_pictures.KEEP_EVERY_S - 0.5))
        self.kept(pictures, 6, seek_pictures.KEEP_EVERY_S)
        self.assertEqual(self.fetches, ["u1", "u6"])

    def test_a_kept_picture_stands_in_for_the_seconds_around_it(self):
        pictures = self.shades()
        self.assertIsNone(pictures.near("s", 10.0))
        self.kept(pictures, 1, 0.0)
        self.kept(pictures, 6, 30.0)
        self.assertEqual(shade_of(pictures.near("s", 10.0)), 1)
        self.assertEqual(shade_of(pictures.near("s", 20.0)), 2)
        self.assertEqual(shade_of(pictures.near("s", 30.0 + seek_pictures.KEEP_NEAR_S)), 2)
        self.assertIsNone(pictures.near("s", 31.0 + seek_pictures.KEEP_NEAR_S))
        self.assertIsNone(pictures.near("another", 10.0))  # another channel's buffer
        self.assertEqual(self.fetches, ["u1", "u6"])  # (standing in makes none)

    def test_the_same_picture_is_handed_out_while_it_stands_in(self):
        # the card repaints when its picture is another one: a decoded one is kept at hand
        pictures = self.shades()
        self.kept(pictures, 1, 0.0)
        first = pictures.near("s", 3.0)
        self.assertEqual(first.cacheKey(), pictures.near("s", 4.0).cacheKey())

    def test_a_kept_picture_is_its_segments_own_and_is_not_made_again(self):
        pictures = self.shades()
        self.kept(pictures, 1, 0.0)
        got = pictures.picture(("s", 1), "u1", True)
        self.assertEqual(shade_of(got), 1)
        time.sleep(0.1)
        self.assertEqual(self.fetches, ["u1"])

    def test_a_kept_picture_is_a_small_jpeg(self):
        big = QImage(384, 216, QImage.Format.Format_RGB32)
        big.fill(0x336699)
        data = seek_pictures.small(big)
        self.assertEqual(data[:2], b"\xff\xd8")
        self.assertLess(len(data), 384 * 216 * 4 // 20)

    def test_a_rested_pointers_picture_of_the_buffer_is_kept_too(self):
        # nearer than the half minute's: it stands in for the seconds after its segment
        pictures = self.shades()
        self.kept(pictures, 1, 0.0)
        self.assertIsNone(pictures.picture(("s", 4), "u4", True, start=18.0))
        self.assertTrue(wait_for(lambda: len(self.readies) == 2))
        self.assertEqual(shade_of(pictures.near("s", 25.0)), 2)
        self.assertEqual(shade_of(pictures.near("s", 5.0)), 1)
        # without its start (a server part's: its place is not the buffer's) it stands in
        # for nothing
        self.assertIsNone(pictures.picture(("part", 0), "p0", True))
        self.assertTrue(wait_for(lambda: len(self.readies) == 3))
        self.assertIsNone(pictures.near("part", 0.0))
        self.assertEqual(shade_of(pictures.picture(("part", 0), "p0", False)), 3)

    def test_a_rested_pointers_job_goes_first_and_the_kept_one_is_asked_again(self):
        release = threading.Event()
        started = threading.Event()

        def grab(path, *_):
            started.set()
            release.wait(3.0)
            return image()

        pictures = self.make(grab=grab)
        pictures.picture(("part", 1), "p1", True)
        self.assertTrue(started.wait(3.0))  # under way (blocked in its grab)
        self.assertTrue(pictures.keep(("s", 1), "u1", 0.0))  # waits
        pictures.picture(("part", 2), "p2", True)  # the pointer rested: it replaces it
        self.assertFalse(pictures.keep(("s", 1), "u1", 0.0))  # (while the pointer's waits)
        release.set()
        self.assertTrue(wait_for(lambda: len(self.readies) == 2))
        self.assertEqual(self.fetches, ["p1", "p2"])
        self.assertTrue(pictures.keep(("s", 1), "u1", 0.0))  # asked again, not 30 s later
        self.assertTrue(wait_for(lambda: pictures.near("s", 0.0) is not None))
        self.assertEqual(self.fetches, ["p1", "p2", "u1"])

    def test_one_is_kept_at_a_time(self):
        release = threading.Event()

        def grab(path, *_):
            release.wait(3.0)
            return image()

        pictures = self.make(grab=grab)
        self.assertTrue(pictures.keep(("s", 1), "u1", 0.0))
        # the source sent a minute at once: the next waits for the one under way
        self.assertFalse(pictures.keep(("s", 9), "u9", 60.0))
        release.set()
        self.assertTrue(wait_for(lambda: self.readies))
        self.assertTrue(pictures.keep(("s", 9), "u9", 60.0))

    def test_the_oldest_kept_pictures_go_first(self):
        pictures = self.shades()
        with mock.patch.object(seek_pictures, "KEPT_PICTURES", 2):
            for n in range(3):
                self.kept(pictures, n, n * seek_pictures.KEEP_EVERY_S)
        self.assertIsNone(
            pictures.near("s", seek_pictures.KEEP_EVERY_S - 1 - seek_pictures.KEEP_NEAR_S)
        )
        self.assertEqual(shade_of(pictures.near("s", 0.0)), 2)  # the second, half a minute on
        # gone, the first may be made again for a rested pointer
        self.assertIsNone(pictures.picture(("s", 0), "u0", True))
        self.assertTrue(wait_for(lambda: len(self.fetches) == 4))

    def test_a_buffer_that_gives_no_pictures_is_tried_every_ten_minutes_only(self):
        done = []
        gives = [False]

        def grab(path, *_):
            done.append(path)
            return image() if gives[0] else None

        pictures = self.make(grab=grab)
        every, rarely = seek_pictures.KEEP_EVERY_S, seek_pictures.KEEP_AFTER_MISSES_S

        def tried(seq, start, sid="s"):
            before = len(done)
            self.assertTrue(pictures.keep((sid, seq), f"u{seq}", start))
            self.assertTrue(wait_for(lambda: len(done) > before and pictures._keep_job is None))

        for n in range(seek_pictures.KEEP_MISSES):
            tried(n, n * every)
        last = (seek_pictures.KEEP_MISSES - 1) * every
        self.assertFalse(pictures.keep(("s", 50), "u50", last + every))
        self.assertFalse(pictures.keep(("s", 51), "u51", last + rarely - 1.0))
        self.assertEqual(self.readies, [])
        gives[0] = True  # (a trouble that passed)
        tried(52, last + rarely)
        self.assertTrue(wait_for(lambda: self.readies))
        tried(53, last + rarely + every)  # every half minute again
        # another channel's buffer starts anew
        gives[0] = False
        tried(0, 0.0, sid="other")
        tried(1, every, sid="other")

    def test_the_buffer_is_looked_at_once_in_a_while(self):
        now = [100.0]
        pictures = self.make(clock=lambda: now[0])
        self.assertTrue(pictures.keep_due())
        self.assertFalse(pictures.keep_due())
        now[0] += seek_pictures.KEEP_LOOK_S - 0.1
        self.assertFalse(pictures.keep_due())
        now[0] += 0.2
        self.assertTrue(pictures.keep_due())

    def test_closed_nothing_is_kept(self):
        pictures = self.make()
        pictures.close()
        self.assertFalse(pictures.keep(("s", 1), "u1", 0.0))
        self.assertFalse(pictures.keep_due())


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
