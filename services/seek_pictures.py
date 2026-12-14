"""Pictures of the segments QiTV holds, for the seek bar's card (Task 8).

The helper process holds a live channel's segments; its loopback server hands a session's
segments from one seq on (`side`: a reader that never moves what a server part fetches). A
picture is made on one worker thread: the segment's first bytes are read from that URL (never
the ring's files: on Windows an open handle there would break the helper's eviction), written
to the worker's own file, and one frame of it is decoded by libVLC (muted, no window). The
newest CACHE_PICTURES images stay; a segment gone from the ring (404), or whose bytes gave no
frame, is not asked again this run; one that gave nothing for now (no byte before a read timed
out, the server busy) may be asked again after RETRY_S. The GUI thread never blocks: `picture`
answers from the cache and queues.

2.17.11 (the owner: "the thumbnail skip was a video, instead of that we can periodically take
some frames"): until then a picture was made only once the pointer rested on the bar, about a
second later (a segment read, libVLC opened on it), so a pointer moving along the bar had none.
Now, as the buffer grows, the picture of its newest segment is made every KEEP_EVERY_S
(`keep_due`, `keep`) and kept as a small JPEG, the newest KEPT_PICTURES of them; `near` hands
out the one nearest a second, so the card shows a picture at once anywhere in the buffer and the
rested pointer's own replaces it when it is made (kept too, with its start). One is made at a
time, a rested pointer's job goes first, and a buffer whose segments gave no picture
KEEP_MISSES times in a row is tried every KEEP_AFTER_MISSES_S only. Measured on an Apple M3
Pro with the player's libVLC loaded: a picture takes about 1 s and 0.05 s of one core from a
320×180 stream, 0.3 s from a 1080p50 one at 8 Mbit/s: every half minute, a hundredth of a
core.
"""

from __future__ import annotations

import bisect
from collections import OrderedDict
import logging
import math
import os
import threading
import time
from typing import Callable, Optional
import urllib.error
import urllib.request

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Signal
from PySide6.QtGui import QImage

from services import recording_thumbs

logger = logging.getLogger(__name__)

CACHE_PICTURES = 32
READ_BYTES = 3 * 1024 * 1024  # a segment's start is enough for its first frame
READ_S = 1.5
READ_TIMEOUT_S = 0.5  # one read waits this long at most (the connect too)
GRAB_S = 3.0
RETRY_S = 30.0  # a segment that gave nothing for now may be asked again this much later
KEEP_EVERY_S = 30.0  # as the buffer grows, a picture of it is kept this often
KEEP_LOOK_S = 2.0  # how often the buffer's newest segment is looked at for that
KEEP_NEAR_S = 60.0  # a kept picture stands in for a second this near its own (two steps)
KEEP_MISSES = 3  # a buffer whose segments gave no picture this often in a row is tried
KEEP_AFTER_MISSES_S = 600.0  # only this often, until one gives a picture again
KEPT_PICTURES = 720  # six hours of them, each a JPEG of about 10 KB
KEPT_QUALITY = 70
FILE = "segment.ts"
_CHUNK = 64 * 1024


class SegmentGone(Exception):
    """The loopback server no longer holds the segment (404: evicted from the ring)."""


def fetch_segment(url: str, cancelled: Optional[Callable[[], bool]] = None) -> Optional[bytes]:
    """The start of the stream at the loopback `url`: at most READ_BYTES, or READ_S seconds
    of reading, then the connection closes (the server streams on for ever). A read that times
    out ends it with what came: at the ring's newest end the stream waits for the next segment
    (`services.live.server`). None when nothing came (a timeout before any byte, the server
    busy, any other error: it may be asked again later); SegmentGone on a 404 (a segment gone
    from the ring); `cancelled()` true stops the reading. Each read waits READ_TIMEOUT_S at
    most, so the whole takes READ_S + READ_TIMEOUT_S at most."""
    try:
        end = time.monotonic() + READ_S
        data = bytearray()
        with urllib.request.urlopen(
            urllib.request.Request(url), timeout=READ_TIMEOUT_S
        ) as response:
            while len(data) < READ_BYTES and time.monotonic() < end:
                if cancelled is not None and cancelled():
                    return None
                try:
                    chunk = response.read1(_CHUNK) if hasattr(response, "read1") else b""
                except TimeoutError:
                    break  # the stream waits for more: what came is the segment's start
                if not chunk:
                    break
                data += chunk
        return bytes(data) if data else None
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise SegmentGone() from None
        logger.debug("A segment could not be read: HTTP %s", error.code)
        return None
    except Exception as error:  # no message: it could hold the address
        logger.debug("A segment could not be read: %s", type(error).__name__)
        return None


def grab_segment(path: str, cancelled: Optional[Callable[[], bool]] = None) -> Optional[QImage]:
    """A frame of the segment file at `path` (`cancelled()` true: it stops)."""
    return recording_thumbs.grab_frame(path, 0.0, cancelled=cancelled, timeout_s=GRAB_S)


def small(image: QImage) -> bytes:
    """`image` as a JPEG to keep (b"" when it could not be written). On the GUI thread."""
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        return b""
    written = image.save(buffer, "JPG", KEPT_QUALITY)
    buffer.close()
    return bytes(data.data()) if written else b""


class SeekPictures(QObject):
    ready = Signal()  # a picture was made (the card asks again)

    _made = Signal(object, object)  # (key, QImage or None), from the worker

    def __init__(
        self,
        folder: str,
        fetch: Callable[..., Optional[bytes]] = fetch_segment,
        grab: Callable[..., Optional[QImage]] = grab_segment,
        parent: Optional[QObject] = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`fetch(url, cancelled)`: a segment's first bytes, None when nothing came for now,
        SegmentGone when it is gone; `grab(path, cancelled)`: a frame of the file."""
        super().__init__(parent)
        self._folder = folder
        self._fetch = fetch
        self._grab = grab
        self._clock = clock
        self._cache: "OrderedDict[tuple, QImage]" = OrderedDict()
        self._asked: set[tuple] = set()  # queued, made or failed this run
        self._again: dict[tuple, float] = {}  # gave nothing for now: asked again from then on
        self._lock = threading.Lock()
        self._waiting: Optional[tuple[tuple, str]] = None  # the one job that waits
        self._wake = threading.Event()
        self._closed = False
        self._worker: Optional[threading.Thread] = None
        # 2.17.11, the kept pictures (GUI thread only): each segment's start and JPEG, oldest
        # first; their starts by session, sorted; the starts of those being made
        self._kept: "OrderedDict[tuple, tuple[float, bytes]]" = OrderedDict()
        self._starts: dict[str, list[tuple[float, int]]] = {}
        self._keeping: dict[tuple, float] = {}
        # the growing buffer's: its session, the start of the segment asked last, the job
        # under way, how many in a row gave no picture, and when it is looked at next
        self._keep_sid: Optional[str] = None
        self._keep_start = -math.inf
        self._keep_job: Optional[tuple] = None
        self._keep_misses = 0
        self._keep_look = -math.inf
        self._made.connect(self._on_made)

    def picture(
        self, key: tuple, url: str, fetch: bool, start: Optional[float] = None
    ) -> Optional[QImage]:
        """The image of segment `key` at hand (cached, or kept), else None; with `fetch`, it
        is made (one job waits at most, a newer replaces it; one that failed is not asked
        again, one that gave nothing for now not before RETRY_S). `start` (2.17.11): the
        timeline second the segment starts at, for a segment of the buffer: made, its picture
        is kept as well and stands in for the seconds around it (`near`)."""
        image = self._at_hand(key)
        if image is not None:
            return image
        if fetch and not self._closed and url:
            replaced = None
            with self._lock:
                if key in self._asked:
                    return None
                again = self._again.get(key)
                if again is not None:
                    if self._clock() < again:
                        return None
                    del self._again[key]
                if self._waiting is not None:
                    replaced = self._waiting[0]
                    self._asked.discard(replaced)  # replaced: may be asked later
                self._asked.add(key)
                self._waiting = (key, url)
            if replaced is not None:
                self._let_go(replaced)
            if start is not None:
                self._keeping[key] = start
            self._wake.set()
            self._start()
        return None

    def keep_due(self) -> bool:
        """2.17.11: True once in KEEP_LOOK_S: the caller then tells the growing buffer's
        newest segment (`keep`). Never after `close`."""
        if self._closed:
            return False
        now = self._clock()
        if now < self._keep_look:
            return False
        self._keep_look = now + KEEP_LOOK_S
        return True

    def keep(self, key: tuple, url: str, start: float) -> bool:
        """2.17.11: `key` is the growing buffer's newest segment, starting at timeline second
        `start`: its picture is made and kept when it starts KEEP_EVERY_S or more after the
        one asked before it in its session. One at a time, and never while a job waits (a
        rested pointer's goes first: this one is asked again). A session whose segments gave
        no picture KEEP_MISSES times in a row is tried every KEEP_AFTER_MISSES_S only, until
        one gives a picture. True when it was queued."""
        if self._closed or not url:
            return False
        sid = key[0]
        if sid != self._keep_sid:  # another channel's buffer
            self._keep_sid, self._keep_start, self._keep_misses = sid, -math.inf, 0
        if self._keep_job is not None:
            return False
        every = KEEP_EVERY_S if self._keep_misses < KEEP_MISSES else KEEP_AFTER_MISSES_S
        if 0.0 <= start - self._keep_start < every:
            return False
        if key in self._kept:  # a rested pointer's, kept already
            self._keep_start = start
            return False
        with self._lock:
            if self._waiting is not None or key in self._asked:
                return False  # (asked for a pointer, or it gave none: the next one's turn)
            again = self._again.get(key)
            if again is not None:
                if self._clock() < again:
                    return False
                del self._again[key]
            self._asked.add(key)
            self._waiting = (key, url)
        self._keeping[key] = start
        self._keep_job, self._keep_start = key, start
        self._wake.set()
        self._start()
        return True

    def near(self, sid: str, t: float) -> Optional[QImage]:
        """2.17.11: the kept picture of session `sid` whose segment starts nearest timeline
        second `t`, within KEEP_NEAR_S; None without one. It makes none."""
        starts = self._starts.get(sid)
        if not starts:
            return None
        at = bisect.bisect_left(starts, (t, -1))
        best: Optional[tuple[float, int]] = None
        for index in (at - 1, at):
            if 0 <= index < len(starts):
                away = abs(starts[index][0] - t)
                if away <= KEEP_NEAR_S and (best is None or away < best[0]):
                    best = (away, starts[index][1])
        return None if best is None else self._at_hand((sid, best[1]))

    def close(self) -> None:
        """Nothing more is made; the worker stops within recording_thumbs.QUIT_WAIT_S."""
        self._closed = True
        self._wake.set()
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(recording_thumbs.QUIT_WAIT_S)
        try:
            os.remove(os.path.join(self._folder, FILE))
        except OSError:
            pass  # none was made, or the worker still holds it

    def _is_closed(self) -> bool:
        return self._closed

    def _start(self) -> None:
        if self._worker is None:
            self._worker = threading.Thread(target=self._work, name="seek-pictures", daemon=True)
            self._worker.start()

    def _at_hand(self, key: tuple) -> Optional[QImage]:
        """The image of segment `key` if it is cached, or kept (read from its JPEG, and
        cached: the card is handed the same image while it shows it)."""
        image = self._cache.get(key)
        if image is not None:
            self._cache.move_to_end(key)
            return image
        kept = self._kept.get(key)
        if kept is None:
            return None
        image = QImage.fromData(kept[1])
        if image.isNull():
            return None
        self._remember(key, image)
        return image

    def _remember(self, key: tuple, image: QImage) -> None:
        self._cache[key] = image
        while len(self._cache) > CACHE_PICTURES:
            old, _ = self._cache.popitem(last=False)
            if old not in self._kept:
                with self._lock:
                    self._asked.discard(old)  # gone from the cache: may be made again

    def _store(self, key: tuple, start: float, image: QImage) -> None:
        """Keep `image` small as the picture of segment `key`, which starts at `start`."""
        data = small(image)
        if not data or key in self._kept:
            return
        self._kept[key] = (start, data)
        bisect.insort(self._starts.setdefault(key[0], []), (start, key[1]))
        while len(self._kept) > KEPT_PICTURES:
            old, (old_start, _) = self._kept.popitem(last=False)
            starts = self._starts.get(old[0], [])
            if (old_start, old[1]) in starts:
                starts.remove((old_start, old[1]))
            if not starts:
                self._starts.pop(old[0], None)
            if old not in self._cache:
                with self._lock:
                    self._asked.discard(old)  # gone: may be made again

    def _let_go(self, key: tuple) -> None:
        """A waiting job was replaced: it is not being made; the buffer's is asked again."""
        self._keeping.pop(key, None)
        if key == self._keep_job:
            self._keep_job, self._keep_start = None, -math.inf

    def _on_made(self, key: object, image: object) -> None:
        """A job ended, with its image or with None (it gave none)."""
        if self._closed or not isinstance(key, tuple):
            return
        made = isinstance(image, QImage) and not image.isNull()
        start = self._keeping.pop(key, None)
        periodic = key == self._keep_job
        if periodic:
            self._keep_job = None
            self._keep_misses = 0 if made else self._keep_misses + 1
        if not made:
            return
        assert isinstance(image, QImage)
        if start is not None:
            self._store(key, start, image)
        if not periodic or key not in self._kept:
            # (the growing buffer's own are read from their JPEG when the card wants one:
            # they do not push the rested pointer's out of the cache)
            self._remember(key, image)
        self.ready.emit()

    # ---- the worker ---------------------------------------------------------------------

    def _work(self) -> None:
        while not self._closed:
            self._wake.wait()
            self._wake.clear()
            while not self._closed:
                with self._lock:
                    job, self._waiting = self._waiting, None
                if job is None:
                    break
                key, url = job
                image = self._make(key, url)
                if not self._closed:
                    try:
                        self._made.emit(key, image)  # (None: it gave none)
                    except RuntimeError:  # the owner was deleted: nobody wants it
                        return

    def _make(self, key: tuple, url: str) -> Optional[QImage]:
        """The picture of segment `key`; None when it gave none (a fetch that gave nothing for
        now is let go: `picture` may ask it again after RETRY_S)."""
        try:
            try:
                data = self._fetch(url, self._is_closed)
            except SegmentGone:
                return None  # (it stays asked: gone from the ring)
            if self._closed:
                return None
            if not data:
                with self._lock:
                    self._asked.discard(key)
                    self._again[key] = self._clock() + RETRY_S
                return None
            os.makedirs(self._folder, exist_ok=True)
            path = os.path.join(self._folder, FILE)
            with open(path, "wb") as handle:
                handle.write(data)
            image = self._grab(path, self._is_closed)
            return None if image is None or image.isNull() else image
        except Exception as error:  # a picture is a nicety: none, quietly
            logger.info("A seek picture could not be made: %s", type(error).__name__)
            return None
