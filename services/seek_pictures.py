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
"""

from __future__ import annotations

from collections import OrderedDict
import logging
import os
import threading
import time
from typing import Callable, Optional
import urllib.error
import urllib.request

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from services import recording_thumbs

logger = logging.getLogger(__name__)

CACHE_PICTURES = 32
READ_BYTES = 3 * 1024 * 1024  # a segment's start is enough for its first frame
READ_S = 1.5
READ_TIMEOUT_S = 0.5  # one read waits this long at most (the connect too)
GRAB_S = 3.0
RETRY_S = 30.0  # a segment that gave nothing for now may be asked again this much later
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
        self._made.connect(self._on_made)

    def picture(self, key: tuple, url: str, fetch: bool) -> Optional[QImage]:
        """The cached image of segment `key`, else None; with `fetch`, it is made (one job
        waits at most, a newer replaces it; one that failed is not asked again, one that gave
        nothing for now not before RETRY_S)."""
        image = self._cache.get(key)
        if image is not None:
            self._cache.move_to_end(key)
            return image
        if fetch and not self._closed and url:
            with self._lock:
                if key in self._asked:
                    return None
                again = self._again.get(key)
                if again is not None:
                    if self._clock() < again:
                        return None
                    del self._again[key]
                if self._waiting is not None:
                    self._asked.discard(self._waiting[0])  # replaced: may be asked later
                self._asked.add(key)
                self._waiting = (key, url)
            self._wake.set()
            self._start()
        return None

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

    def _on_made(self, key: object, image: object) -> None:
        if not isinstance(image, QImage) or image.isNull() or self._closed:
            return
        self._cache[key] = image  # type: ignore[index]
        while len(self._cache) > CACHE_PICTURES:
            old, _ = self._cache.popitem(last=False)
            with self._lock:
                self._asked.discard(old)  # gone from the cache: may be made again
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
                if image is not None and not self._closed:
                    try:
                        self._made.emit(key, image)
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
