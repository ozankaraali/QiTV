"""The GUI's side of the captions process (2.9, AI captions): start it, talk to it, hear it.

Like the time-shift helper (services.live.engine): a "spawn" child (frozen builds stop it at
main.py's freeze_support), a duplex Pipe, and a supervisor QThread that sends what the GUI
queued and relays what the child says as a Qt signal, queued to the GUI thread: the GUI never
waits on the pipe. A child that dies is reported (`failed`), not restarted: the controller
decides. One told to quit is listened to until it ends, for what it still logs (a run's counts).
"""

from __future__ import annotations

import logging
import multiprocessing
import queue
import time
from typing import Any, Optional

from PySide6.QtCore import QObject, Qt, QThread, Signal

logger = logging.getLogger(__name__)

_POLL_S = 0.2
_QUIT_GRACE_S = 3.0


def caption_of(message: tuple) -> tuple[int, float, float, str, list, str]:
    """A ("caption", run, start, end, text[, parts[, original]]) message read by its length, as
    any captions process sends it: (run, start, end, text, parts, original), parts [] and
    original "" where it has none (a None there too). A translated line's text is its
    translation, its parts and original the line as heard (services.captions.worker
    .translated_caption)."""
    parts = list(message[5] or ()) if len(message) > 5 else []
    original = str(message[6] or "") if len(message) > 6 else ""
    return int(message[1]), float(message[2]), float(message[3]), message[4], parts, original


def _log(message: tuple) -> None:
    """A ("log", level, text) of the child's in this process's log."""
    logger.log(int(message[1]), "captions: %s", message[2])


class _Supervisor(QThread):
    message = Signal(int, object)  # its serial, what the child said

    def __init__(
        self, conn: Any, process: Any, outbox: "queue.Queue[Optional[tuple]]", serial: int = 0
    ) -> None:
        super().__init__()
        self._serial = serial
        self._conn = conn
        self._process = process
        self._outbox = outbox

    def run(self) -> None:
        quitting = False
        while True:
            try:
                while True:
                    item = self._outbox.get_nowait()
                    if item is None:
                        quitting = True
                        self._send(("quit",))
                        break
                    self._send(item)
            except queue.Empty:
                pass
            if quitting:
                break
            try:
                if self._conn.poll(_POLL_S):
                    self.message.emit(self._serial, self._conn.recv())
                    continue
            except EOFError, OSError:
                self.message.emit(self._serial, ("failed", "gone"))
                break
            if not self._process.is_alive():
                self.message.emit(self._serial, ("failed", "gone"))
                break
        ends = time.monotonic() + _QUIT_GRACE_S
        if quitting:
            self._last_words(ends)
        self._process.join(max(0.0, ends - time.monotonic()))
        if self._process.is_alive():
            self._process.kill()
            self._process.join(1.0)
        try:
            self._conn.close()
        except OSError:
            pass

    def _last_words(self, ends: float) -> None:
        """What the child logs as it quits, until it has ended or `ends`: a run writes its
        counts as it stops (services.captions.worker's tally), and nothing read them once
        "quit" was sent (2026-12-12: a run closed with the app after three minutes left none
        in the log). They go to the log from here: the GUI may be closing and hears no more
        signals, and nothing else a child says as it quits is passed on."""
        while time.monotonic() < ends:
            try:
                if self._conn.poll(_POLL_S):
                    message = self._conn.recv()
                elif self._process.is_alive():
                    continue
                elif self._conn.poll(0):  # said as it ended
                    message = self._conn.recv()
                else:
                    return
            except EOFError, OSError:
                return
            if message and message[0] == "log":
                _log(message)

    def _send(self, item: tuple) -> None:
        try:
            self._conn.send(item)
        except OSError, ValueError:
            pass


class CaptionsProcess(QObject):
    """The captions process while it runs; `start()` again after `stop()` for a new one."""

    ready = Signal()
    failed = Signal(str)
    # run, start, end, text, and a line of more than one part its parts (2026-11-08,
    # services.captions.parts): [(text, start, end), ...] (else []), and a translated line its
    # original (Plan 4: the line as heard; else ""): caption_of
    caption = Signal(int, float, float, str, object, str)
    # run, newest second decoded, real-time factor, the second the captions are written to
    progress = Signal(int, float, float, float, bool)  # ..., written to, Qwen writes
    resync = Signal(int, float)  # run, newest second: read again from there
    ended = Signal(int, str)  # run, reason
    detected = Signal(int, str)  # run, the language the pieces agreed on (none was given)
    piece = Signal(int, float, float, float)  # run, start, end, speech share (no model loaded)
    # Plan 4: run, start_ms, frame_ms, a chunk of a film's band levels (services.levels.pack)
    levels = Signal(int, int, int, object)
    # 2.13.1: the translator's medium line in seconds (timed as it loaded) and its threads (0:
    # not said); and a run's line late for its translation that had the lead (the lead it had)
    translateSpeed = Signal(float, int)
    translateLate = Signal(int, float)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._supervisor: Optional[_Supervisor] = None
        self._leaving: Optional[_Supervisor] = None  # stopped, its child still ending
        self._serial = 0  # the running child's: a stopped one's last words are not passed on
        self._outbox: "queue.Queue[Optional[tuple]]" = queue.Queue()

    def running(self) -> bool:
        return self._supervisor is not None

    def busy(self) -> bool:
        """A child runs or is still ending (its files are open)."""
        return self._supervisor is not None or self._leaving is not None

    def start(self, load: dict, *, detailed_log: bool = False) -> None:
        """Start the child and have it load the model (`load`: the paths and threads)."""
        if self._supervisor is not None:
            return
        from services.captions.worker import captions_main

        context = multiprocessing.get_context("spawn")
        conn, child = context.Pipe(duplex=True)
        process = context.Process(
            target=captions_main, args=(child, detailed_log), name="qitv-captions", daemon=True
        )
        process.start()
        child.close()
        self._outbox = queue.Queue()
        self._serial += 1
        supervisor = _Supervisor(conn, process, self._outbox, self._serial)
        supervisor.message.connect(self._on_message, Qt.ConnectionType.QueuedConnection)
        supervisor.finished.connect(supervisor.deleteLater)
        supervisor.finished.connect(lambda: self._forget(supervisor))
        self._supervisor = supervisor
        supervisor.start()
        self.send("load", load)

    def send(self, *message: Any) -> None:
        if self._supervisor is not None:
            self._outbox.put(tuple(message))

    def stop(self) -> None:
        """Ask the child to quit; the supervisor waits for it off the GUI thread."""
        supervisor, self._supervisor = self._supervisor, None
        if supervisor is not None:
            self._leaving = supervisor
            self._outbox.put(None)

    def wait(self, ms: int) -> None:
        """Tests and the app's close: wait for the last child to end."""
        supervisor = self._supervisor or self._leaving
        if supervisor is not None:
            supervisor.wait(ms)

    def _forget(self, supervisor: _Supervisor) -> None:
        if self._leaving is supervisor:
            self._leaving = None

    def _on_message(self, serial: int, message: Any) -> None:
        kind = message[0]
        if kind != "log" and (self._supervisor is None or serial != self._serial):
            # A stopped child's (2.9: Automatic's step down starts the other model at once):
            # its "gone" would forget the new one, its "ready" would be the new one's.
            return
        if kind == "caption":
            self.caption.emit(*caption_of(message))
        elif kind == "progress":
            written = message[4] if len(message) > 4 else message[2]
            qwen = bool(message[5]) if len(message) > 5 else True
            self.progress.emit(
                int(message[1]), float(message[2]), float(message[3]), float(written), qwen
            )
        elif kind == "detected":
            self.detected.emit(int(message[1]), str(message[2]))
        elif kind == "levels":
            self.levels.emit(int(message[1]), int(message[2]), int(message[3]), bytes(message[4]))
        elif kind == "piece":
            self.piece.emit(
                int(message[1]), float(message[2]), float(message[3]), float(message[4])
            )
        elif kind == "ready":
            self.ready.emit()
        elif kind == "resync":
            self.resync.emit(int(message[1]), float(message[2]))
        elif kind == "ended":
            self.ended.emit(int(message[1]), str(message[2]))
        elif kind == "translate_speed":
            threads = int(message[2]) if len(message) > 2 else 0
            self.translateSpeed.emit(float(message[1]), threads)
        elif kind == "translate_late":
            self.translateLate.emit(int(message[1]), float(message[2]))
        elif kind == "failed":
            if message[1] == "gone":
                self._supervisor = None
            self.failed.emit(str(message[1]))
        elif kind == "log":
            _log(message)
