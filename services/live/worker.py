"""The live pipeline's helper process: every live session behind one loopback server.

`helper_main` is the `multiprocessing` spawn target. It is ported in spirit from main's
per-recording child (`services/timeshift.py`, `_record_process`): the provider URL and
headers arrive over the pipe, never in argv; fds 1 and 2 point at devnull because native
code and library loggers can print URLs (no logging handler is installed here either);
and a watchdog stops the helper when its owner dies.

The process ends with `os._exit` on every path (after "shutdown", once the owner closed
the pipe or died, after a failure), once its shutdown closed the upstream connections and
removed the disk buffers; after the owner died, within `_OWNER_GRACE` even when that
shutdown is stuck. So nothing keeps a helper running behind the GUI's back with provider
connections: neither a thread that is not a daemon (any imported module's, or one started
by a parent's unguarded `__main__` module, which spawn runs again in the child) nor the
interpreter's own teardown.

Commands (parent to helper):
- `("open", sid, url, headers, verify_ssl, ring, live_delay[, start])`, where `ring` is
  `{"kind": "ram", "max_bytes": n}` or `{"kind": "disk", "root": path, "dir": name,
  "max_bytes": n}` (`root` defaults to the helper's own root) and `start` (2.1) is
  `{"target": seconds, "extra": seconds}`: the session's target and what it adds to it, so an
  HLS source starts far enough back for a start at that target (`HlsSource._depth`); 2.7
  adds `"window": {"back_s", "until_seq", "ahead_s"}`, a server part of an HLS playlist: it
  starts `back_s` from the playlist's end, its input ends before `until_seq`, and it fetches
  no further while what it holds runs `ahead_s` past the segment the player reads (which,
  and what follows, its ring never evicts); a provider archive's, `{"until_s", "ahead_s"}`,
  raw TS or HLS from its start, ends its input once its media reaches `until_s` (where the
  live buffer begins, by time of day); 2.8 adds `"max_height": lines`, the user's cap for an
  HLS master's variants (the best within it plays, `open_source`), which a "resume" takes too,
  as it takes 2.14's `"radio": true` (a radio list's station: its sound is read and its songs
  come in the state's `titles`, `services.live.source.SoundSource`);
  a "resume" may add `"join": true` (2.8, a rewound viewer's): an HLS run goes on after the
  last segment the session's earlier run brought whole, when its playlist lists what follows
  (`HlsSource._start`), so nothing plays twice where the runs join;
- `("close", sid)`, always answered by `("closed", sid)`, once the session's upstream
  connection is closed but at most 0.5 s later;
- `("resize", sid, max_bytes)` (2.2, the multiview): a RAM session holds up to `max_bytes`
  from now on, its open ring at once (a smaller size evicts the oldest segments) and a ring
  made later too; a disk session's size stays the user's. Unanswered; an unknown sid is
  ignored;
- `("park", sid)` (2.6, kept buffers): the session's upstream closes and its buffer stays:
  what the pipeline holds goes into the ring and the open segment completes; ring, timeline,
  segmenter and clock joiner are kept, and the server serves the ring, readers ending at its
  end as after an ended input. Answered by `("parked", sid)` once the upstream connection is
  closed (an unknown sid at once). Parking a session whose input already ended answers at once;
- `("resume", sid, url, headers, verify_ssl, live_delay[, start])` (2.6): a new upstream for a
  parked session. Its first segment begins a new part of the timeline (`Timeline.begin_part`,
  with the time of day) and is a junction: the clock joiner re-bases the new run onto the old
  run's last picture, as for a restart inside one connection, so the timeline and VLC go
  straight across the gap; the counters run on, the segment numbers too, and the ring marks
  the segment so a reader following on into it reads its tables (`Ring.open_segment`).
  Answered by `("resumed", sid)` at that segment. A resume that fails reports its error and
  parks again (`("parked", sid)`): nothing of the buffer goes. A resume of a session that is
  not parked is ignored;
- `("keep", sid, label)` and `("where", sid, where)` (2.6): a disk buffer's label (the
  channel's key) and where the user was in it, written to its folder's index (a v2 folder,
  `services.live.ring`); unanswered, ignored for a memory buffer. A helper going down
  ("shutdown", its owner gone) keeps v2 folders for the next helper; "close" removes them;
- `("adopt", sid, dir_name, max_bytes)` (2.6): take a kept folder back (a v2 folder a helper
  that went down kept, `services.live.ring.DiskRing.adopt`) as parked session `sid`: its ring,
  timeline and parts as they were, its segmenter, codec relabeler (2.8) and clock joiner primed
  with its newest segment so a resume goes on after it, and (2.8) every disk ring fitted into
  the disk amount at once. Answered by a state holding every span, then
  `("parked", sid)` and `("kept", sid, label, where)`; `("unkept", sid)` when it cannot be
  taken back (gone, in use, unreadable);
- `("disk_amount", max_bytes)` (2.8): the user's disk amount changed: every disk ring holds it
  from now on, and what is over it goes at once (not only from the next disk open). Unanswered;
  the sessions whose rings lost segments say so in their states;
- `("record_start", sid, rid, path, seq, limits)` (2.2): recording `rid` (the parent's name for
  it) writes the session's ring to a new file at `path` (a unique name next to it when that
  exists) from segment `seq` on, following the live edge, until "record_stop", the session's
  close or the helper's shutdown, the end of its input, or `limits` (`{"max_s": seconds,
  "min_free": bytes}`, both optional) stop it (`services.live.recorder`). It opens no
  connection. One recording per session at a time (another start is answered as failed);
  a stopped one may still be finishing. Answered by "recorded";
- `("record_stop", sid)`: the session's recording ends at the live edge; an unknown sid, or
  one that records nothing, is ignored;
- `("stop", sid, stop_date, stop_s)` (2.15): a recording part's stop moves (its live buffer's
  start moved on).
- `("join", part_sid, live_sid, seq)` (2.15): a recording part's viewer stream goes on, once
  its ring ends, into the live session's from segment `seq` (`StreamServer.join`), its clock
  re-based so it runs on.
- `("until", sid, seq)` (2.7): a server part's stop moves to media sequence `seq` (the live
  buffer's start moved); unanswered;
- `("shutdown",)`.

Messages (helper to parent): `("hello", base_url)`; `("state", sid, snapshot, first,
additions)`, also before ready while bytes arrive (`received`) and nothing is playable yet,
and once a raw-TS source answered (`answered`, 2.1: its headers came, before its first byte;
taken back once its body failed or turned out a playlist); once a source opened, `secure`
(2.7.1) says whether its address is HTTPS, and an HLS master's (2.8) `heights` its picture
sizes, largest first, and `height` the playing variant's (0: not named),
each addition a newly closed segment's `(seq, start, end, discontinuity, start_quality,
media_seq)` (`Span`'s fields; 2.7 added the HLS media sequence the segment begins, None when
it begins none; the helper and the engine always ship in one build, and the engine still
takes four or five);
`("ready", sid)` once the first segment is open (its state comes first);
`("recording", sid, rid, path, written)` once recording `rid` made its file and every few
seconds while it grows (2.2), and `("recorded", sid, rid, reason, path, written)` once it ended
(`reason` is one of `recorder.REASONS`; `path` the file written, "" when none was). After a
"close" they come before or after the session's "closed", in no set order: the close never
waits for its recording (the next channel opens on "closed"), and the session's teardown lets
the recording reach the live edge meanwhile. A recording outlives its session's cancel, and
these messages are never dropped for it;
`("parked", sid)` and `("resumed", sid)` (2.6, see "park" and "resume");
`("error", sid, kind, message[, status])`, an HTTP failure's status last (2.1: the parent
logs why a channel played directly); `("ended", sid)`; `("closed", sid)`;
`("log", level, logger name, text)` (2.8.1), one of the helper's own log lines for the app's
log (`_LogForwarder`). Error messages are fixed strings. `kind`, one meaning each:
- a `SourceError` kind ("unsupported", "network", "tls", "timeout", "http"; "unsupported"
  also for input the segmenter or the RAM ring cannot take): the input ended for good;
- "crashed": this session failed unexpectedly while the helper stays up (also the reply to
  a malformed or duplicate "open", and, with sid None, to a malformed command);
- "disk": the disk ring failed and the session goes on in RAM, the only non-final error;
  a session that was resumed (2.6) parks instead, its disk ring kept as it stands.
The helper never sends "internal": that is the parent's report of the helper's death. When
the command loop itself fails, the sessions are cancelled without a message and the helper
exits. After a final error or the end of the input the buffer stays playable until "close".

Messages leave through one queue and one writer thread, the only caller of `conn.send`:
the pipe buffers a few KiB, and a parent that stops reading for a while must never block
the command loop or a session. Queued states of one session merge (see `_Outbox`).

Each session runs source, segmenter, ring and timeline on its own thread. `close` never
blocks the command loop: a short-lived thread sends "closed" once the session's thread has
released its source (on Windows a TLS reader notices the close within one 0.25 s slice and
only then closes its socket), waiting at most 0.5 s. It never waits for a DNS lookup or a
TCP connect, which cannot be interrupted: a closed session's thread may linger up to the
60 s connect timeout. Once cancelled it sends nothing and touches no ring except to tear
its own down.

This module stays import-light so that spawn starts fast: the source (requests), the
ring and the server (Qt's QLockFile) are imported only inside the helper.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
import contextlib
import faulthandler
import logging
import multiprocessing
from multiprocessing.connection import Connection, wait as wait_for_connection
import os
from pathlib import Path
import re
import signal
import threading
import time
from typing import TYPE_CHECKING, Any

from services.live.not_live import NotLiveGuard
from services.live.timeline import Span, StartQuality, Timeline
from services.live.ts import (
    ClockJoiner,
    CodecRelabeler,
    Data,
    Event,
    LoopTrimmer,
    Opened,
    ReconnectTrimmer,
    RepeatTrimmer,
    Segmenter,
    SoundClock,
    Unsupported,
    clock_pid,
    first_clock,
)

if TYPE_CHECKING:
    from services.live.recorder import Recorder
    from services.live.ring import DiskBudget, Ring
    from services.live.source import Source

_LOG = logging.getLogger(__name__)
_wall_time = time.time  # a part's time of day (2.6); tests replace the module's clocks
_POLL = 0.1
_EXPIRE_EVERY_S = 60.0  # 2.6: how often a day-old segment is looked for
_NOTIFY_WAIT_S = 0.5  # a kept session's state after its ring lost segments: waited for that long
_NOTIFY_INTERVAL = 0.25
# A live edge this far past the one last reported is reported at once, throttle or not: a burst
# lands in one read, and the throttle held it back until the next read (up to a pause later).
_EDGE_STEP_S = 0.5
# Raw TS: how often a restart the trimmer holds is judged while the source sends nothing.
_HOLD_TICK_S = 0.5
# The parent terminates the helper 0.5 s after "shutdown"; both waits are usually instant.
_SHUTDOWN_GRACE = 0.25  # for session threads to remove their disk buffers
_FLUSH_GRACE = 0.25  # for the writer to deliver what is queued
_RELEASE_WAIT = 0.5  # for a closed session to close its upstream before "closed" is sent
_OWNER_GRACE = 1.0  # after the owner died: for the shutdown to remove the disk buffers
_RECORD_GRACE = 2.0  # at a session's teardown: for its recording to reach the live edge
# 2.8.12: ... and then, its upstream closed, for one still copying what the buffer holds (one
# started far back may have gigabytes to write): its buffer stays until then, at most this long.
_RECORD_FINISH_S = 900.0
# 2.15.2 (the owner: "← loads with friction, doesn't feel like it uses our buffer"): a server
# part keeps this much of what the player read behind it, so a step back plays from what it
# holds. The disk amount took a part's played segments first: a part watched for 9 minutes
# held only its minute ahead, and each ← opened a part anew. Soft (`Ring.keep_from`): it goes
# after the live buffer's oldest, never past the amount or a memory ring's own cap, and first
# once the part holds over half the amount.
KEEP_BEHIND_S = 300.0
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")  # as the stream server requires
_INTERNAL = "The live buffer stopped unexpectedly."
_UNSUPPORTED = "The channel's stream cannot be time-shifted."
_NO_MEDIA = "The channel ended before any video could be buffered."
_NO_DATA = "The channel sent no data."
_DISK_FAILED = "The temporary playback buffer could not be created."

# seq, start, end, discontinuity, start_quality, media_seq (2.7: the HLS media sequence the
# segment begins, or None), first_pts, first_pcr
_Addition = tuple[int, float, float, bool, StartQuality, int | None, int | None, int | None]


def _addition(span: Span) -> _Addition:
    return (
        span.seq,
        span.start,
        span.end,
        span.discontinuity,
        span.start_quality,
        span.media_seq,
        span.first_pts,  # (2.15: a recording's join by timestamps)
        span.first_pcr,  # (2.17.6: how far a player's time runs ahead of its picture)
    )


# PTS jumps the timeline left out, in the state while the ring holds them (2.1; and
# `_BREAK_SLACK_S` after), at
# most this many (a memory bound: a flaky source that reconnects every few seconds)
_BREAKS_KEPT = 64
# A break stays this long after the ring's start passed it (2.1): a player still
# playing evicted media it read before may reach it yet (a sparse-PCR clock's 2 s step and a
# second more).
_BREAK_SLACK_S = 3.0
# 2.14, a radio station's songs as its stream names them, kept while the ring holds them (the
# one playing at its start too; at most this many, a memory bound) and sent with the first state
# after they changed (the engine keeps them)
_TITLES_KEPT = 4096
# ... and a station's sound resumed after a kept buffer was taken back starts this far past
# the newest segment's last PTS: past the longest frame (1152 samples at 8 kHz: 0.144 s)
_SOUND_RESUME_TICKS = 13_500
# HLS (2026-11-25, the statistics' "Behind the broadcaster"): a dated source's pieces' dates on
# the timeline (`_place_date`), kept as runs of one date less timeline second; a new run where
# that moves by this much or more (a skipped ad break, a gap; the encoder's clock drifting a
# tenth of a second), at most this many runs while the ring holds them (a memory bound)
_DATE_STEP_S = 0.1
_DATES_KEPT = 64

# BurstMeter (see its docstring):
_BURST_GAP_S = 1.0  # this long without a byte ends a burst
_BURST_SHARE = 0.5  # a burst's bytes arrive within this share of the time until the next
_FIRST_BURST_S = 1.5  # a burst this long counts at once, before a second one confirms it
# The connect burst counts for its period (up to the next burst) when that is longer than its
# media, but at most this many times its media and this many seconds:
_CONNECT_PERIOD_RATIO = 3.0
_CONNECT_PERIOD_MAX_S = 10.0  # a measured channel's cadence: 10 s bursts (gap read 8.5 s)
_BURST_SPREAD = 1.5  # two bursts in a row are alike when neither is larger by more than this
_BURST_RUN = 3  # the estimate is the largest of this many latest bursts
_STEADY_BURSTS = 3.0  # this many estimates' worth of seconds without a gap: steady again
_STEADY_UNCONFIRMED = 1.0  # the same for an estimate from one burst no other has confirmed
# An HLS backlog's EXTINF is scaled by the media/EXTINF ratio measured, kept within these:
_RATIO_MIN = 0.5
_RATIO_MAX = 2.0


class BurstMeter:
    """How a source delivers its media: steadily (`burst_s` 0.0), or in bursts.

    Some providers' raw MPEG-TS restreams send ~10 s of media at once every ~10 s, as HLS
    sends a segment at a time. `add()` takes each chunk's arrival time and the media position
    after it (the live edge, in seconds; it starts at 0.0).

    A burst ends where `_BURST_GAP_S` passes without a byte, and is measured when the next
    one begins: its period is the time from its first byte to the next burst's first byte.
    It counts only when its bytes arrived within `_BURST_SHARE` of that period (mostly gap),
    so the stretch before a hiccup on a steady stream, which takes about as long to deliver
    as to play, is no burst (it clears the run of bursts), also when a backlog at connect
    came first. It counts for its media, but at most its period: at real time no more plays
    until the next burst lands, so anything beyond that was a backlog. That keeps the
    provider's backlog at connect (12 s, then 10 s every 10 s) or after a reconnect out of
    the estimate without treating the first burst apart.

    The first clear burst (at least `_FIRST_BURST_S`) is the estimate at once, so the target,
    the mean lag and the stall bound follow from the second burst on, before stay-live could
    eat the buffer catching up with a lag that is only the sawtooth. When that is the burst at
    connect and it brought less than its period (2-4 s, then the first 10 s burst ~9 s later),
    the gap says more about the provider's cadence than the media: the estimate is the period,
    though at most `_CONNECT_PERIOD_RATIO` times the media and `_CONNECT_PERIOD_MAX_S`, since
    a steady source that paused after connect (an on-demand restream starting up) looks the
    same; for such a source the bounds keep the slow-down that builds a burst's room short.
    It holds only until bursts are alike: the run counts the media, as for any burst. Once two
    bursts in a row are alike (within `_BURST_SPREAD`), the estimate is the largest of the last
    `_BURST_RUN` alike ones: a burst larger than the estimate would starve the player before the
    next one lands (and count as a stall), one smaller costs nothing. A burst unlike the one before
    starts a new run and leaves the estimate as it was until two are alike again, which corrects a
    first burst that was not typical. Once `_STEADY_BURSTS` estimates' worth of seconds pass without
    a gap, the source is steady again (0.0); for an estimate from a single burst that no second one
    has confirmed yet, once `_STEADY_UNCONFIRMED` estimate's worth has. A bursty source shows its
    next gap within half a period of a burst's first byte, inside an estimate of about its period (a
    measured channel: 2-4 s at connect, then 10 s every 10 s), while a steady source that paused
    after connect (4 s, then 12 s without a byte, then real time) is taken for 10 s bursts for 10 s
    (before 2.0.1: for 12 s ones for 36 s).

    Pure logic: no clock of its own.
    """

    def __init__(self) -> None:
        self._estimate = 0.0
        self._confirmed = False  # the estimate came from alike bursts, not one alone
        self._run: deque[float] = deque(maxlen=_BURST_RUN)
        self._last_wall: float | None = None  # the latest arrival
        self._connect = True  # the burst that ends next is the first since the start
        self._start_wall = 0.0  # the current burst's first arrival
        self._start_media = 0.0  # the media position before it
        self._media = 0.0  # the media position after the latest arrival

    @property
    def burst_s(self) -> float:
        return self._estimate

    def add(self, wall: float, media: float) -> None:
        last = self._last_wall
        if last is None or wall - last >= _BURST_GAP_S:
            if last is not None:
                self._ended(
                    self._media - self._start_media,
                    last - self._start_wall,
                    wall - self._start_wall,
                )
            self._start_wall, self._start_media = wall, self._media
        self._last_wall, self._media = wall, media
        if self._estimate:
            steady = _STEADY_BURSTS if self._confirmed else _STEADY_UNCONFIRMED
            if wall - self._start_wall >= steady * self._estimate:
                self._estimate = 0.0  # no gap for a while: steady after all
                self._confirmed = False
                self._run.clear()

    def _ended(self, media: float, took: float, period: float) -> None:
        """A burst of `media` seconds ended: its bytes arrived over `took` seconds, and the
        next burst began `period` seconds after it did."""
        if media <= 0 or took > _BURST_SHARE * period:
            self._run.clear()  # about as long to deliver as to play: no burst
            self._connect = False
            return
        size = min(media, period)  # more than plays until the next one: a backlog
        run = self._run
        if run and max(size, run[-1]) > _BURST_SPREAD * min(size, run[-1]):
            run.clear()  # unlike the one before: a new run starts
        run.append(size)
        connect, self._connect = self._connect, False
        if len(run) >= 2:
            self._estimate = max(run)
            self._confirmed = True
        elif not self._estimate and size >= _FIRST_BURST_S:
            # The first clear burst, until others confirm or correct it.
            if connect and period > size:
                bound = min(_CONNECT_PERIOD_RATIO * size, _CONNECT_PERIOD_MAX_S)
                size = max(size, min(period, bound))
            self._estimate = size


class _Parking(Exception):
    """The session parks at once (a resumed session's disk ring failed: 2.6)."""


class _Cancelled(Exception):
    """The session was closed: unwind without sending anything or writing to a ring."""


def _error(sid: str, kind: str, text: str, status: int | None) -> tuple[Any, ...]:
    """An "error" message; an HTTP failure's status follows its text (the GUI logs it)."""
    message = ("error", sid, kind, text)
    return message if status is None else (*message, status)


def _close_ring(ring: Ring, *, keep: bool = False) -> None:
    try:
        if keep:
            ring.close(keep=True)
        else:
            ring.close()
    except Exception as error:  # RingError: some disk buffer files could not be removed
        _LOG.warning("A live buffer was not removed completely (%s).", type(error).__name__)


def _merge(older: tuple[Any, ...], newer: tuple[Any, ...]) -> tuple[Any, ...]:
    """One state message with the effect of `older` followed by `newer` on the parent.

    The parent drops spans before `first` and appends the additions at or after it; seqs
    only grow, so applying the newer `first` to both lists of additions is equivalent. A
    seq kept twice keeps its newer span, so a merged message is bounded by the ring.
    """
    _, sid, snapshot, first, additions = newer
    if "titles" in older[2] and "titles" not in snapshot:  # 2.14: sent only as they change
        snapshot = {**snapshot, "titles": older[2]["titles"]}
    kept: dict[int, _Addition] = {}
    if first is not None:
        for item in (*older[4], *additions):
            if item[0] >= first:
                kept[item[0]] = item
    return ("state", sid, snapshot, first, list(kept.values()))


_LOG_LINES = 120  # 2.8.1: the most of the helper's own log lines sent in a minute
_DETAILED_LINES = 1200  # 2.8.2: with the detailed log (its debug lines too)
_LOG_CUT = "More of the helper's lines this minute were left out."


class _LogForwarder(logging.Handler):
    """The helper's own log lines (services.live, INFO and up) as ("log", level, logger name,
    text) messages: the app writes them to its log, where a packaged QiTV keeps it (its
    helper's output goes nowhere). They name no URL, as every line of QiTV's own; the app's
    file masks addresses all the same. At most `_LOG_LINES` a minute, then one note."""

    def __init__(
        self,
        send: Callable[[tuple[Any, ...]], None],
        clock: Callable[[], float],
        level: int = logging.INFO,
        lines: int = _LOG_LINES,
    ):
        super().__init__(level)
        self._send, self._clock, self._lines = send, clock, lines
        self._minute, self._count = -1, 0

    def set_detailed(self, on: bool) -> None:
        """The detailed log turned on or off while the helper runs (2.8.2)."""
        level = logging.DEBUG if on else logging.INFO
        self.setLevel(level)
        self._lines = _DETAILED_LINES if on else _LOG_LINES
        logging.getLogger("services.live").setLevel(level)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            minute = int(self._clock() // 60)
            if minute != self._minute:
                self._minute, self._count = minute, 0
            self._count += 1
            if self._count <= self._lines:
                self._send(("log", record.levelno, record.name, record.getMessage()[:500]))
            elif self._count == self._lines + 1:
                self._send(("log", logging.INFO, record.name, _LOG_CUT))
        except Exception:  # a log line must never break what logged it
            pass


def _forward_logs(
    send: Callable[[tuple[Any, ...]], None],
    clock: Callable[[], float] = time.monotonic,
    *,
    detailed: bool = False,
) -> _LogForwarder:
    """Send the helper's own log lines to the app (`_LogForwarder`); returns the handler.
    `detailed` (2.8.2, the detailed log): its debug lines too, more of them a minute."""
    level = logging.DEBUG if detailed else logging.INFO
    handler = _LogForwarder(send, clock, level, _DETAILED_LINES if detailed else _LOG_LINES)
    package = logging.getLogger("services.live")
    package.setLevel(level)
    package.addHandler(handler)
    return handler


def _sid_of(message: tuple[Any, ...]) -> str | None:
    """The session a message is about; None for "hello" and for a malformed id."""
    return message[1] if len(message) > 1 and isinstance(message[1], str) else None


class _Outbox:
    """The pipe's only writer: messages queue in FIFO order and never block their sender.

    Queued states of one session merge into one (`_merge`), so a parent that stops reading
    cannot make the queue grow without bound. Any other message of that session ends the
    merge, so it keeps its order relative to the states before and after it.
    """

    def __init__(self, conn: Connection) -> None:
        self._conn = conn
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        # One-item lists, so that a queued state can be merged in place.
        self._queue: deque[list[tuple[Any, ...]]] = deque()
        self._states: dict[str, list[tuple[Any, ...]]] = {}  # sid -> its mergeable state
        self._closing = False
        self._broken = False
        self._thread = threading.Thread(target=self._write, name="qitv-live-send", daemon=True)
        self._thread.start()

    def put(self, message: tuple[Any, ...], session: _Session | None = None) -> None:
        """Queue `message`; dropped once `session` is cancelled. Never blocks."""
        with self._wake:
            # Checked under this lock: `close` cancels a session before it queues
            # "closed", so nothing the session queues can follow its "closed".
            if self._closing or self._broken or (session is not None and session.cancelled):
                return
            sid = _sid_of(message)
            if message[0] == "state" and sid is not None:
                entry = self._states.get(sid)
                if entry is not None:
                    entry[0] = _merge(entry[0], message)
                    return
                entry = self._states[sid] = [message]
            else:
                if sid is not None:
                    self._states.pop(sid, None)  # later states queue behind this message
                entry = [message]
            self._queue.append(entry)
            self._wake.notify()

    def close(self, timeout: float) -> None:
        """Queue nothing more and deliver what is queued, waiting at most `timeout`."""
        with self._wake:
            self._closing = True
            self._wake.notify()
        self._thread.join(timeout)

    def _write(self) -> None:
        while True:
            with self._wake:
                while not self._queue and not self._closing:
                    self._wake.wait()
                if not self._queue:
                    return
                entry = self._queue.popleft()
                message = entry[0]
                try:
                    sid = _sid_of(message)
                    if sid is not None and self._states.get(sid) is entry:
                        del self._states[sid]  # a later state queues anew
                except Exception as error:  # one bad message must never stop the writer
                    _LOG.debug("A live helper message was malformed (%s).", type(error).__name__)
            try:
                self._conn.send(message)
            except OSError:
                with self._wake:
                    self._broken = True  # the owner is gone; the command loop sees EOF
                    self._queue.clear()
                    self._states.clear()
                return
            except Exception as error:  # nothing was written: the pickling failed
                _LOG.warning("A live helper message was dropped (%s).", type(error).__name__)


def _lines(value: Any) -> int:
    """A start's `max_height` (2.8): a positive whole number of lines, else 0 (no cap)."""
    return value if type(value) is int and value > 0 else 0


class _Session:
    """One live session: source -> segmenter -> ring and timeline, on its own thread."""

    def __init__(
        self,
        helper: _Helper,
        sid: str,
        url: str,
        headers: dict[str, str],
        verify_ssl: bool,
        ring: dict[str, Any],
        live_delay: float,
        start: dict[str, float] | None = None,
    ) -> None:
        self.sid = sid
        self.stop = threading.Event()
        # Ends the source's open and its reads: a cancel, or a park (2.6) that keeps the rest.
        self._interrupt = threading.Event()
        self._wake = threading.Event()  # a resume came, or the session ends
        # Set under `lock` by the command loop; read under the outbox lock as each message
        # is queued, so nothing from this session follows its "closed".
        self.cancelled = False
        self.lock = threading.Lock()
        # Raw TS: held by whatever moves bytes down the pipeline (the session thread with each
        # item of the source, the hold ticker while the source is silent: `_hold_ticker`).
        self._moving = threading.RLock()
        # What a tick failed with: the session thread raises it with its next item (`_take`).
        self._tick_failed: BaseException | None = None
        self.released = threading.Event()  # the session holds no upstream connection anymore
        self._helper = helper
        self._url = url
        self._headers = headers
        self._verify_ssl = verify_ssl
        self._ring_spec = ring
        self._live_delay = live_delay
        self._start = start or {}
        self._source: Source | None = None
        self._ring: Ring | None = None
        self._disk = False
        self._skipping = False  # after a disk failure: drop data until the next segment
        # 2.17.6: the open segment whose first clock reference (PCR) is still to come in its
        # bytes (None: found, or none open), and the PID its tables name for it
        self._clock_seq: int | None = None
        self._clock_pid: int | None = None
        self._ready = False
        self._ended = False
        self._segmenter = Segmenter()
        # Renames an audio stream the PMT misnames, on the bytes' way to the segmenter.
        self._relabeler = CodecRelabeler()
        self._sound_clock = SoundClock()  # 2.9: a sound whose stamps drift is restamped
        # 2.8: a resumed run joins the earlier one after this HLS media sequence (its first
        # open only).
        self._join_after: int | None = None
        # Raw TS only (`_ingest`): drops what a reconnect sends again in the old timebase.
        self._rejoiner: ReconnectTrimmer | None = None
        # 2.8.10: a connection's bytes until they prove live (2.8.11: the tune's too).
        self._guard: NotLiveGuard | None = None
        # Raw TS only: drops what a restart inside the connection sends twice.
        self._trimmer: RepeatTrimmer | None = None
        self._junction = 0.0  # what stay-live asks the next restart to take (`set_junction`)
        # Raw TS only: drops what a provider replays while its own source is down.
        self._loop_trimmer: LoopTrimmer | None = None
        # Re-bases a restarted run's timestamps (raw TS) and a clock that leaps ahead (raw TS
        # and HLS) so the clock runs on.
        self._clock_joiner: ClockJoiner | None = None
        self._timeline = Timeline()
        self._bursts = BurstMeter()  # raw TS that arrives in bursts (HLS reports its own)
        self._received = 0  # bytes from the source, those before the first keyframe too
        self._answered = False  # the source's response headers came (bytes may not have yet)
        self._caught_up = False  # HLS: every segment its playlist listed was delivered once
        self._ad_break = False  # HLS: a live site's ad break is skipped now (`AdBreak`)
        self._reconnecting = False  # raw TS: the connection broke, a new one is being opened
        # The channel's stream is down past the quick reconnects: the time of day its next try
        # is due (`services.live.source`'s long waits; None: none waits).
        self._retry_at: float | None = None
        # Raw TS (2.8.11): the connections answered with a recording, not the channel, since
        # one last proved live (`NotLiveGuard`): the source asks again meanwhile.
        self._not_live = 0
        # Raw TS (2.8.11): how long the guard held the last connection it let go once its
        # arrival settled (0.0: none was): a tune's start trusts it (`_play_first`).
        self._settled = 0.0
        self._segment = (0, 0.0)  # HLS: the segment being fetched (serial), the edge it began at
        self._measured = (0.0, 0.0)  # HLS: media and EXTINF seconds of the whole segments
        self._piece_s = 0.0  # HLS: the last segment's EXTINF (a live site's piece length)
        self._pending: list[_Addition] = []
        # 2.8: one state at a time (the session thread's, and another thread's after it changed
        # the ring: `notify_soon`), and each span goes once: the newest seq a state carried.
        self._notify_lock = threading.Lock()
        self._sent_seq = -1
        self._media_next: int | None = None  # 2.7: an HLS segment began: the next opened
        # (timeline position, seconds left out) of the latest PTS jumps the segmenter dropped
        self._breaks: deque[tuple[float, float]] = deque(maxlen=_BREAKS_KEPT)
        # 2.14, a station's sound: (timeline position, its song from there; "": none)
        self._titles: deque[tuple[float, str, bool]] = deque(maxlen=_TITLES_KEPT)
        # HLS: (timeline position, a piece's date less it) from there on (None: undated)
        self._dates: deque[tuple[float, float | None]] = deque(maxlen=_DATES_KEPT)
        self._titles_sent: tuple[Any, ...] | None = None  # what the last state's titles were
        self._sound_from: int | None = None  # 2.14: a resumed station's first PTS
        self._last_notify = 0.0
        self._heard_edge = 0.0  # the live edge the latest state reported
        # 2.6, kept buffers: a park asked (the run ends quietly), done (readers end at the
        # ring's end), and the resume waiting for the session thread.
        self._parking = False
        self._parked = False
        self._resume_args: tuple[str, dict[str, str], bool, float, dict[str, float]] | None = None
        self._new_part = True  # the next segment opened begins a part of the timeline
        self._junction_next = False  # the clock joiner's next piece begins a resumed run
        self._open_junction = False  # the ring's next segment begins a resumed run
        self._resuming = False  # "resumed" goes with the resumed run's first segment
        self._kept_history = False  # resumed once: a disk failure parks, never drops it
        self._clock_hls: bool | None = None  # the kind of source the clock joiner is for
        self._label: dict | None = None  # 2.6: "keep" (written once a disk ring exists)
        self._where: dict | None = None  # 2.6: "where"
        self.keep_on_close = False  # 2.6: the helper goes down: a v2 folder stays
        self.adopting: tuple[str, int] | None = None  # 2.6: (folder, size) to take back
        self._recorder: Recorder | None = None  # 2.2: writes the ring to a file (`record`)
        self._finishing: set[Recorder] = set()  # stopped, still writing up to the live edge
        self.thread = threading.Thread(target=self._run, name="qitv-live-session", daemon=True)

    def record(self, rid: str, path: str, seq: int, limits: dict[str, Any]) -> None:
        """Called by the command loop ("record_start"): never blocks; the recorder's thread
        makes the file. Answered by "recorded" once it ends (at once when it cannot start: the
        session records already, or it was closed)."""
        from services.live.recorder import FAILED, Recorder

        kwargs: dict[str, Any] = {}
        if isinstance(limits.get("max_s"), (int, float)):
            kwargs["max_s"] = float(limits["max_s"])
        if isinstance(limits.get("min_free"), int):
            kwargs["min_free"] = limits["min_free"]
        recorder = Recorder(
            lambda: self._ring,
            self._is_ended,
            path,
            seq,
            self._recorded,
            on_progress=self._recording,
            **kwargs,
        )
        recorder.name = rid
        with self.lock:
            busy = self.cancelled or self._recorder is not None
            if not busy:
                self._recorder = recorder
        if busy:
            self._helper.send(("recorded", self.sid, rid, FAILED, "", 0))
            return
        recorder.start()

    def stop_recording(self) -> None:
        """Called by the command loop ("record_stop"); never blocks. The recording writes on
        up to the live edge meanwhile, and a new one may start at once."""
        with self.lock:
            recorder, self._recorder = self._recorder, None
            if recorder is not None:
                self._finishing.add(recorder)
        if recorder is not None:
            recorder.stop()

    def _recording(self, recorder: Recorder) -> None:
        """A recording's file and its size so far (its thread): the parent names the file
        should the helper die."""
        message = ("recording", self.sid, recorder.name, recorder.path, recorder.written)
        self._helper.send(message)

    def _recorded(self, recorder: Recorder) -> None:
        """A recording's end (its own thread): the parent hears it, before or after "closed"."""
        with self.lock:
            if self._recorder is recorder:
                self._recorder = None
            self._finishing.discard(recorder)
        end = (recorder.reason, recorder.path, recorder.written)
        self._helper.send(("recorded", self.sid, recorder.name, *end))

    def resize(self, max_bytes: int) -> None:
        """Called by the command loop: a RAM session's size from now on (see "resize"). A
        disk session's, or one that fell back to RAM after its disk failed, stays."""
        from services.live.ring import RamRing, RingError

        with self.lock:
            if self.cancelled or self._ring_spec.get("kind") != "ram":
                return
            self._ring_spec = dict(self._ring_spec, max_bytes=max_bytes)  # a ring made later
            ring = self._ring
        if isinstance(ring, RamRing):
            try:
                ring.set_max_bytes(max_bytes)
            except RingError:
                _LOG.warning("A live buffer could not change its size.")

    def cancel(self) -> None:
        """Called by the command loop; never blocks and never joins the session thread."""
        with self.lock:
            self.cancelled = True
            source = self._source
        self.stop.set()  # also interrupts a disk-lock wait
        self._interrupt.set()  # and an open in progress
        self._wake.set()
        if source is not None:
            source.close()

    def park(self) -> None:
        """Called by the command loop ("park"); never blocks. The session thread answers
        "parked" once its upstream is closed; a session that reads nothing answers now."""
        with self.lock:
            if self.cancelled:
                return
            source = self._source
            self._resume_args = None  # a resume that has not begun never begins
            reading = not self.released.is_set()
            if reading:
                self._parking = True
            else:
                self._parked = True
        if not reading:
            if self._ring is not None:
                self._helper.ring_parked(self._ring, True)
            self._send(("parked", self.sid))
            return
        self._interrupt.set()
        if source is not None:
            source.close()

    def resume(
        self,
        url: str,
        headers: dict[str, str],
        verify_ssl: bool,
        live_delay: float,
        start: dict[str, float] | None,
    ) -> None:
        """Called by the command loop ("resume"); never blocks: the session thread opens the
        new upstream. Ignored unless the session reads nothing (parked, or its input ended)."""
        with self.lock:
            # Parked, its input ended, or a park still on its way (another player took the
            # buffer back before "parked" came): the resume follows the park.
            taking_back = self.adopting is not None and not self.released.is_set()
            ready = self.released.is_set() or self._parking or taking_back
            accepted = not self.cancelled and ready and self._resume_args is None
            if accepted:
                self._resume_args = (url, headers, verify_ssl, live_delay, start or {})
        if not accepted:
            _LOG.warning("A live session that still reads was asked to resume; ignored.")
            return
        self._wake.set()

    # ---- session thread ---------------------------------------------------------------
    def _run(self) -> None:
        try:
            if self.adopting is not None and not (self._take_back() and self._await_resume()):
                return
            while True:
                try:
                    self._ingest()
                except _Cancelled:
                    pass
                except BaseException as error:
                    _LOG.warning("A live session failed unexpectedly (%s).", type(error).__name__)
                    with contextlib.suppress(_Cancelled):
                        self._fail("crashed", _INTERNAL)
                finally:
                    try:
                        self._close_source()
                    finally:
                        with self.lock:
                            parked = self._parking
                            if parked:
                                self._parking, self._parked = False, True
                            self.released.set()
                if parked or self._resume_failed():
                    if self._ring is not None:
                        self._helper.ring_parked(self._ring, True)  # it gives way first
                    self._send(("parked", self.sid))
                # Keep serving the buffer until the parent closes the session or resumes it.
                if not self._await_resume():
                    return
        finally:
            self._teardown()

    def _take_back(self) -> bool:
        """Take a kept folder back as a parked session (see "adopt"); False (it ends, having
        said "unkept") when it cannot be."""
        from services.live.parts import Part
        from services.live.ring import DiskRing

        assert self.adopting is not None
        directory, max_bytes = self.adopting
        root = Path(self._helper.root)
        try:
            ring, index = DiskRing.adopt(root, directory, max_bytes)
        except Exception as error:  # RingError, OSError: gone, in use, unreadable
            _LOG.info(
                "A kept time-shift buffer could not be taken back (%s).", type(error).__name__
            )
            self._helper.unkept(self)
            return False
        records = index.segments
        spans = [
            Span(
                r["seg"],
                float(r["s"]),
                float(r["e"]),
                bool(r.get("d")),
                r.get("q") or "key",
                r["m"] if type(r.get("m")) is int else None,
            )
            for r in records
        ]
        self._timeline.restore(
            spans, [Part(p["part"], float(p["s"]), float(p["w"])) for p in index.parts]
        )
        # The newest segment primes the segmenter (its program) and the clock joiner (the last
        # picture's timestamps, the counters), so a resume re-bases onto it as after a park.
        newest = records[-1]["seg"]
        segmenter = self._segmenter
        joiner = ClockJoiner(
            program=lambda: (segmenter.video_pid, segmenter.video_type), clock=time.monotonic
        )
        try:
            last = (root / directory / f"segment-{newest}.ts").read_bytes()
            segmenter.feed(last)
            segmenter.finish()
            joiner.feed(last)
            joiner.finish()
            # 2.8: the program map VLC saw last, so a new run's map that changed under the same
            # version is renumbered (`CodecRelabeler`), as after a park in one helper.
            self._relabeler.feed(last)
            self._relabeler.flush()
        except Exception as error:  # a resume then starts its clock afresh
            _LOG.info(
                "A kept buffer's newest segment could not be read (%s).", type(error).__name__
            )
        segmenter.dropped.clear()
        segmenter.seed(newest + 1)
        self._clock_joiner, self._clock_hls = joiner, None
        self._label, self._where = index.label, index.where
        self._kept_history = self._disk = True
        self._ring_spec = {"kind": "disk", "dir": directory, "max_bytes": max_bytes}
        self._pending = [_addition(s) for s in spans]
        self._helper.disk_budget(max_bytes).register(ring, parked=True)
        self._helper.trim_disk(self)  # 2.8: the disk amount holds at once (the state follows)
        try:
            self._adopt(ring)
        except _Cancelled:  # the helper goes down meanwhile: the folder stays
            return False
        with self.lock:
            self._parked = True
            self.released.set()  # no upstream
        self._notify(force=True)
        self._send(("parked", self.sid))
        self._send(("kept", self.sid, index.label or {}, index.where or {}))
        return True

    def _resume_failed(self) -> bool:
        """A resumed run ended without its first segment: the session is parked again."""
        with self.lock:
            failed = self._resuming
            if failed:
                self._resuming = False
                self._parked = True
        return failed

    def _await_resume(self) -> bool:
        """Wait for a resume (True, its run prepared) or the session's end (False)."""
        while True:
            self._wake.wait()
            with self.lock:
                if self.cancelled:
                    return False
                args, self._resume_args = self._resume_args, None
                self._wake.clear()
                if args is not None:  # from here a park interrupts the resumed run
                    self._parked = self._parking = self._ended = False
                    self.released.clear()
                    self._interrupt.clear()
            if args is not None:
                self._begin_run(*args)
                return True

    def _begin_run(
        self,
        url: str,
        headers: dict[str, str],
        verify_ssl: bool,
        live_delay: float,
        start: dict[str, float],
    ) -> None:
        """A resumed run's start: the ring, the timeline, the segmenter and the clock joiner
        stay; what belongs to one connection starts afresh (see "resume")."""
        self._url, self._headers, self._verify_ssl = url, headers, verify_ssl
        self._live_delay, self._start = live_delay, start
        with self.lock:
            earlier, self._source = self._source, None
        # 2.8: the earlier run's last whole HLS segment, for a run that joins it ("join").
        whole = getattr(earlier, "whole_seq", None)
        self._join_after = whole if start.get("join") is True and type(whole) is int else None
        # 2.14: a station's sound goes on where the earlier run's ended; taken back from a
        # helper that went down, past the newest segment's last frame.
        ended = getattr(earlier, "next_pts", None)
        latest = self._segmenter.latest_pts
        if type(ended) is not int and latest is not None:
            ended = (latest + _SOUND_RESUME_TICKS) % (1 << 33)
        radio = start.get("radio") is True
        self._sound_from = ended if radio and type(ended) is int else None
        ring = self._ring
        if ring is not None:
            ring.clear_failure()  # its disk is tried anew
            self._helper.ring_parked(ring, False)
        self._kept_history = self._resuming = True
        self._new_part = self._open_junction = self._junction_next = True
        self._received, self._answered, self._caught_up = 0, False, False
        self._reconnecting = self._skipping = self._ad_break = False
        self._retry_at = None
        self._not_live, self._settled = 0, 0.0
        self._segment, self._measured = (0, 0.0), (0.0, 0.0)
        self._bursts = BurstMeter()
        self._rejoiner = self._trimmer = self._loop_trimmer = None
        self._relabeler.reconnect()
        with self._moving:
            self._discontinuity()  # the segmenter frames the new input afresh
        self._notify(force=True)  # the old run's bytes are not the new run's (`_receiving`)

    def _ingest(self) -> None:
        from services.live.ring import RingError
        from services.live.source import SourceError, open_source

        target = self._start.get("target")
        window = self._start.get("window")  # 2.7: a server part's start and stop
        try:
            source = open_source(
                self._url,
                headers=self._headers,
                verify_ssl=self._verify_ssl,
                stop=self._interrupt,
                live_delay=self._live_delay,
                target=float(target) if isinstance(target, (int, float)) else None,
                extra=float(self._start.get("extra") or 0.0),
                on_answer=self._on_answer,
                window=window if isinstance(window, dict) else None,
                hold=self._hold if isinstance(window, dict) and "ahead_s" in window else None,
                https_first=self._start.get("https") is True,
                max_height=_lines(self._start.get("max_height")),
                once=self._start.get("once") is True,  # plan 4: a link of no provider's
                after_seq=self._join_after,
                radio=self._start.get("radio") is True,  # 2.14: a radio list's station
                sound_from=self._sound_from,
            )
        except SourceError as error:
            if not self._parking:  # a park interrupted the open: nothing to say
                self._send(_error(self.sid, error.kind, str(error), error.status))
            return
        with self.lock:
            cancelled = self.cancelled
            if not cancelled:
                self._source = source
        if cancelled:
            source.close()
            raise _Cancelled()
        listen = getattr(source, "listen_retries", None)
        if callable(listen):
            listen(self._on_retry)  # the channel's stream down: when its next try is due
        if self._ring is None:  # a resumed run goes on in its ring
            self._adopt(self._make_ring())
            if isinstance(window, dict) and self._ring is not None:
                # 2.7: a server part's segments are all unread until the player reads one
                # (`_hold` moves this on): none may go to make room in a full disk amount.
                self._ring.protect_from(0)
        segmenter = self._segmenter
        # A resumed run of the same kind keeps the clock joiner: it re-bases the new run onto
        # the old run's last picture (2.6). Another kind starts afresh.
        kept_clock = self._clock_joiner if self._clock_hls in (None, source.hls) else None
        self._clock_hls = source.hls

        def program() -> tuple[int | None, int | None]:
            return segmenter.video_pid, segmenter.video_type

        trimmer = rejoiner = None
        self._guard = None
        # HLS has its own discontinuities and no such restarts; a station's sound remuxed
        # (2.14, `SoundSource`) runs on by its own clock across reconnects, and its connect
        # burst of a light stream is no recording.
        if not source.hls and getattr(source, "sound", False) is not True:
            if not isinstance(window, dict):  # a provider archive is a recording (2.7)
                # 2.8.10: a connection answered with a recording, not the channel, is
                # dropped; 2.8.11: the tune's as each reconnect's.
                self._guard = NotLiveGuard(time.monotonic)
                self._guard.connected()
            rejoiner = self._rejoiner = ReconnectTrimmer(program=program)
            # Its clock is the arrival a forward jump is measured against.
            self._clock_joiner = kept_clock or ClockJoiner(program=program, clock=time.monotonic)
            # The clock joiner runs the counters on at every junction; without one, the trimmer
            # does where it drops.
            trimmer = self._trimmer = RepeatTrimmer(
                program=program, clock=time.monotonic, join_counters=self._clock_joiner is None
            )
            # Asked before the source opened: this trimmer's now (a later one starts afresh).
            trimmer.extra, self._junction = self._junction, 0.0
            self._loop_trimmer = LoopTrimmer(program=program, clock=time.monotonic)
        else:
            # A clock that leaps ahead inside a segment is re-based too: each segment's EXTINF
            # is its arrival (`_follow`).
            self._clock_joiner = kept_clock or ClockJoiner(program=program)
        ticking = self._hold_ticker(trimmer) if trimmer is not None else None
        try:
            try:
                for item in source.chunks():
                    with self._moving:
                        self._take(item, source, trimmer, rejoiner)
                    if self._past_until():
                        source.close()  # 2.7: an archive reached where the buffer begins
                        break
            finally:
                if ticking is not None:
                    ticking.set()
            with self._moving:
                self._raise_tick_failure()
                self._check()
                if trimmer is not None and rejoiner is not None:
                    if self._guard is not None:
                        self._passed_held(self._guard.finish(), trimmer, rejoiner)
                    self._pass_on(trimmer.feed(rejoiner.finish()))
                    self._pass_on(trimmer.finish())
                self._clock_end(reconnect=False)
                self._finish_segmenter()
        except _Parking:
            return  # its ring stays as it stands (`_write`)
        except SourceError as error:
            if self._parking:  # the park closed the source
                self._drain()
                self._notify(force=True)
                return
            self._fail(error.kind, str(error), error.status)
            return
        except Unsupported:
            self._fail("unsupported", _UNSUPPORTED)
            return
        except RingError as error:
            # Only the RAM ring raises here (a disk failure falls back to RAM): one
            # keyframe interval does not fit, so play the channel directly instead.
            self._fail("unsupported", str(error))
            return
        if self._parking:
            self._notify(force=True)  # what it held is in the ring: parked, not ended
            return
        if not self._ready or self._resuming:
            if self._received:
                self._fail("unsupported", _NO_MEDIA)
            else:
                self._fail("network", _NO_DATA)
            return
        self._ended = True
        self._notify(force=True)
        self._send(("ended", self.sid))

    def _make_ring(self) -> Ring:
        from services.live.ring import DiskRing, RamRing, RingError

        spec = self._ring_spec
        if spec["kind"] == "ram":
            return RamRing(spec["max_bytes"])
        if spec["kind"] != "disk":
            raise ValueError("unknown ring kind")
        self._check()
        root = Path(spec.get("root") or self._helper.root)
        try:
            ring: Ring = DiskRing(root, spec["dir"], spec["max_bytes"], stop=self.stop)
            part = isinstance(self._start.get("window"), dict)  # 2.7: a server part's
            self._helper.disk_budget(spec["max_bytes"]).register(ring, part=part)
            if self._label is not None:
                ring.note_label(self._label)
            if self._where is not None:
                ring.note_where(self._where)
        except (RingError, OSError) as error:
            self._check()
            # An OSError's text names the path; ring errors are fixed strings.
            self._disk_failed(str(error) if isinstance(error, RingError) else _DISK_FAILED)
            return RamRing(self._fallback_bytes())
        self._disk = True
        return ring

    def _fallback_bytes(self) -> int:
        """The memory a failed disk ring goes on in: the spec's ram_bytes (the user's memory
        per stream), else RamRing's default."""
        from services.live.ring import RamRing

        size = self._ring_spec.get("ram_bytes")
        if isinstance(size, int) and size > 0:
            return size
        return RamRing.DEFAULT_MAX_BYTES

    def _adopt(self, ring: Ring) -> None:
        """Serve `ring` from now on; the previous ring (if any) is closed."""
        with self.lock:
            cancelled = self.cancelled
            previous = self._ring
            if not cancelled:
                # Under the lock: `close` removes the session from the server after
                # setting `cancelled`, so a cancelled session is never added back.
                self._ring = ring
                # 2.6: a recording's file serves what the ring let go of while it records.
                from services.live.recorder import RecordedReads

                reads = RecordedReads(ring, lambda: self._recorder)
                window = self._start.get("window")
                joins = isinstance(window, dict) and (
                    isinstance(window.get("from_s"), (int, float)) or window.get("joins") is True
                )
                self._helper.server.add_session(
                    self.sid, reads, self._is_ended, program=self._program, joins=joins
                )
        if cancelled:
            self._helper.forget_ring(ring)
            # 2.6: a helper going down keeps a labelled buffer (one being taken back too).
            _close_ring(ring, keep=self.keep_on_close and self._label is not None)
            raise _Cancelled()
        if previous is not None:
            self._helper.forget_ring(previous)
            _close_ring(previous)

    def _disk_failed(self, message: str) -> None:
        """Spec §9: report the disk failure and keep the session running in RAM."""
        self._disk = False
        self._send(("error", self.sid, "disk", message))

    def _apply(self, events: Sequence[Event]) -> None:
        timeline = self._timeline
        for event in events:
            self._check()
            if isinstance(event, Data):
                if not self._skipping:
                    payload = event.payload
                    self._write(lambda ring: ring.append(payload))
                    if self._clock_seq is not None:  # 2.17.6: the segment's first PCR
                        pcr = first_clock(payload, self._clock_pid)
                        if pcr is not None:
                            timeline.note_clock(self._clock_seq, pcr)
                            self._clock_seq = None
                self._notify()
            elif isinstance(event, Opened):
                began = self._new_part
                if began:  # a run's first segment: the part's time of day (2.6)
                    self._new_part = False
                    timeline.begin_part(_wall_time())
                # 2.7: the first segment cut after an HLS segment's bytes began begins it.
                media, self._media_next = self._media_next, None
                timeline.on_opened(
                    event.seq, event.first_pts, event.wall, event.discontinuity, media
                )
                self._skipping = False
                seq, header = event.seq, event.header
                self._clock_seq, self._clock_pid = seq, clock_pid(header)
                junction, self._open_junction = self._open_junction, False
                self._write(
                    lambda ring: ring.open_segment(seq, header, junction=junction),
                    new_segment=True,
                )
                # 2.8: noted once its segment opened (a failed one leaves no part behind), in
                # the ring that holds it (the RAM fallback's notes nothing).
                if began and timeline.parts() and self._ring is not None:
                    part = timeline.parts()[-1]
                    self._ring.note_part(part.first_seq, part.start, part.wall)
                if self._resuming:
                    with self.lock:
                        self._resuming = False
                    self._ready = True
                    self._notify(force=True)
                    self._send(("resumed", self.sid))
                elif not self._ready:
                    self._ready = True
                    self._notify(force=True)  # the parent starts playback at "oldest"
                    self._send(("ready", self.sid))
            else:
                if not self._skipping:
                    closing = event.seq
                    self._write(lambda ring: ring.complete(closing))
                    if self._disk:
                        self._helper.trim_disk(self)  # 2.6: every disk buffer's total
                span = timeline.on_closed(
                    event.seq, event.next_first_pts, event.wall, event.start_quality
                )
                if not self._skipping and self._ring is not None:
                    self._ring.note_segment(  # 2.6: the index a later helper reads
                        span.seq,
                        span.start,
                        span.end,
                        span.discontinuity,
                        span.start_quality,
                        span.media_seq,
                    )
                with self._notify_lock:
                    self._pending.append(_addition(span))
                self._notify(force=True)
        self._take_breaks()

    def _take_breaks(self) -> None:
        """Where the segmenter left a PTS jump out of the timeline, and how much (the player's
        clock jumps by it there, while the media does not), reported at once."""
        dropped = self._segmenter.dropped
        if not dropped:
            return
        timeline = self._timeline
        starts = {span.seq: span.start for span in timeline.spans()}
        for seq, offset, seconds in dropped:
            # A closed segment's start, else the open one's (where the closed ones end).
            self._breaks.append((starts.get(seq, timeline.end) + (offset or 0.0), seconds))
        dropped.clear()
        self._notify(force=True)

    def _write(self, action: Callable[[Ring], None], *, new_segment: bool = False) -> None:
        from services.live.ring import RamRing, RingError

        ring = self._ring
        assert ring is not None
        try:
            action(ring)
            return
        except RingError as error:
            if not self._disk:
                raise
            message = str(error)
        self._check()
        if self._kept_history:
            # 2.6: a kept history is never given up for a RAM ring, which would remove it:
            # the session parks with the disk ring as it stands, still served. The segment it
            # could not write goes, leaving no span; the next resume writes again.
            self._send(("error", self.sid, "disk", message))
            ring.drop_open()
            self._timeline.drop_open()
            self._segmenter.abandon()
            self._new_part = self._resuming  # a run with nothing written begins none
            with self.lock:
                self._parking = True
            self._interrupt.set()
            raise _Parking()
        self._disk_failed(message)
        fallback = RamRing(self._fallback_bytes())
        self._adopt(fallback)  # readers of the disk ring are cut off; it is removed
        if new_segment:
            action(fallback)  # the segment starts afresh in RAM
        else:
            self._skipping = True  # the open segment lost its start: wait for the next

    def _on_answer(self, answered: bool) -> None:
        """The source's response headers came, before its first byte (2.1): an on-demand
        raw-TS restream may hold its body back for seconds (VLC's second request then finds it
        warm), so the parent waits for it as for bytes that are not playable yet. Taken back
        (False) once that body failed, before the open asks again, or turned out a playlist (an
        HLS channel waits longer only once segment bytes flow). Reported at once, before any
        ring exists."""
        if answered != self._answered:
            self._answered = answered
            self._notify(force=True)

    def _on_retry(self, at: float | None) -> None:
        """The source waits long for the channel's stream (the time of day of its next try),
        or a try answered (None); in the reading thread. The state says so at once."""
        with self._moving:
            if at != self._retry_at:
                self._retry_at = at
                self._notify(force=True)

    def retry_now(self) -> None:
        """Try the channel's stream again now, when the source waits long for it (the
        picture's Try now); any thread."""
        with self.lock:
            source = self._source
        wake = getattr(source, "retry_now", None)
        if callable(wake):
            wake()

    def _take(
        self,
        item: Any,
        source: Source,
        trimmer: RepeatTrimmer | None,
        rejoiner: ReconnectTrimmer | None,
    ) -> None:
        """One item of the source down the pipeline: bytes, or a marker."""
        from services.live.source import AdBreak, CaughtUp, Discontinuity, Reconnecting, Title

        self._raise_tick_failure()
        self._check()
        if isinstance(item, Reconnecting):
            self._reconnecting = True
            self._notify(force=True)
            return
        if isinstance(item, Title):
            # 2.14: a station's song from here on, where the sound before it ends: its live
            # edge, now that the bytes before it went down the pipeline.
            titles = self._titles
            titles.append((self._live_edge(), item.text, item.legacy))
            start = self._timeline.start
            while len(titles) > 1 and titles[1][0] <= start:
                titles.popleft()  # the song after it plays from the buffer's start on
            self._notify(force=True)
            return
        if isinstance(item, AdBreak):
            # A live site's ad break, its pieces skipped: nothing comes meanwhile, and the
            # parent holds its player and counts no starvation until the channel comes again.
            self._ad_break = item.on
            self._notify(force=True)
            return
        self._reconnecting = False
        self._retry_at = None  # the stream came back
        if isinstance(item, Discontinuity):
            self._relabeler.reconnect()
            if trimmer is not None and rejoiner is not None:
                if self._guard is not None:
                    # The last connection's bytes still held go first (2.8.11: a tune's, say,
                    # that broke off before its arrival settled).
                    self._passed_held(self._guard.finish(), trimmer, rejoiner)
                # A reconnect: what they hold passes on untouched.
                self._pass_on(trimmer.feed(rejoiner.reconnect()))
                self._pass_on(trimmer.discontinuity())
            self._clock_end(reconnect=True)  # (HLS: a discontinuity)
            self._discontinuity()
            if self._guard is not None:
                self._guard.connected()  # its bytes are held until they prove live
        elif isinstance(item, CaughtUp):
            # The batch's end, which the throttle may have held back, and the start's
            # backlog has landed: the parent chooses where to start on this.
            self._caught_up = True
            self._notify(force=True)
        else:
            self._follow(source)  # before its bytes: where an HLS segment begins
            self._received += len(item)
            if trimmer is None or rejoiner is None:
                self._rebase([item])
            else:
                guard = self._guard
                pieces = [item] if guard is None else guard.feed(item)
                if guard is not None and guard.not_live and guard.last is not None:
                    media, seconds, size = guard.last
                    guard.last = None
                    _LOG.info(
                        "A connection brought %.0f s of media (%.0f kbit/s) in %.1f s: a"
                        " recording, not the channel; dropped.",
                        media,
                        size * 8 / 1000 / max(media, 1.0),
                        seconds,
                    )
                    self._not_live += 1
                    self._notify(force=True)
                    stop = getattr(source, "not_live", None)
                    if callable(stop):
                        stop()
                self._passed_held(pieces, trimmer, rejoiner)
            self._measure()
            if not self._ready:
                self._notify()  # bytes flow, nothing playable yet: say so

    def _passed_held(
        self, pieces: list[bytes], trimmer: RepeatTrimmer, rejoiner: ReconnectTrimmer
    ) -> None:
        """What the guard let pass, down the pipeline: a connection proved live (2.8.11: the
        state stops saying an answer was a recording)."""
        if pieces and self._guard is not None and not self._guard.holding:
            self._settled = self._guard.settled
        if pieces and self._not_live:
            self._not_live = 0
            self._notify(force=True)
        for piece in pieces:
            self._pass_on(trimmer.feed(rejoiner.feed(piece)))

    def _hold_ticker(self, trimmer: RepeatTrimmer) -> threading.Event:
        """Raw TS: while the session thread waits on a silent source (it reads with a 20 s
        stall timeout), a restart the trimmer holds is still judged every `_HOLD_TICK_S`
        (`RepeatTrimmer.tick`), so a pause in its burst lets it go then, not with the next
        read: VLC plays its cushion meanwhile, and what was held would be missing from it.
        Each tick takes the pipeline as the session thread does (`_moving`), only while
        something is held; returns the event that stops it. A tick that fails (a ring that
        cannot take a segment, say) ends the ticker: what it failed with is logged and the
        session thread raises it with its next item, as if that item had met it, so the
        session ends the way it would have (`_fail`)."""
        stop = threading.Event()

        def held() -> bool:
            guard = self._guard
            return trimmer.holding or (guard is not None and guard.holding)

        def tick() -> None:
            while not stop.wait(_HOLD_TICK_S):
                if not held():
                    continue  # nothing held: the pipeline is left to the session thread
                with self._moving:
                    if stop.is_set() or self.cancelled or not held():
                        continue
                    try:
                        guard, rejoiner = self._guard, self._rejoiner
                        if guard is not None and guard.holding and rejoiner is not None:
                            # 2.8.10: a connection's bytes the guard held (`NotLiveGuard`).
                            self._passed_held(guard.tick(), trimmer, rejoiner)
                        self._pass_on(trimmer.tick())
                        self._measure()
                    except _Cancelled:
                        return
                    except Exception as error:
                        _LOG.warning(
                            "A held restart could not be passed on (%s); the session ends.",
                            type(error).__name__,
                        )
                        self._tick_failed = error
                        return

        threading.Thread(target=tick, name=f"qitv-live-hold-{self.sid}", daemon=True).start()
        return stop

    def _raise_tick_failure(self) -> None:
        """What a hold tick failed with, raised in the session thread (`_hold_ticker`)."""
        failed, self._tick_failed = self._tick_failed, None
        if failed is not None:
            raise failed

    def _fail(self, kind: str, message: str, status: int | None = None) -> None:
        """Report a failure that ends the input; the buffered part stays playable."""
        with self._moving:
            self._end_input(kind, message, status)

    def _end_input(self, kind: str, message: str, status: int | None) -> None:
        self._ad_break = False  # its input is over: no break goes on
        if self._ring is not None:
            self._drain()
            if self._resuming:
                self._parked = True  # a failed resume keeps what was kept (2.6)
            else:
                self._ended = True  # readers stop at the end of the buffer instead of waiting
            self._notify(force=True)
        self._send(_error(self.sid, kind, message, status))

    def _drain(self) -> None:
        """The input ends: what the pipeline holds goes into the ring, the open segment
        completes."""
        if self._ring is None:
            return
        with self._moving:
            self._check()  # a cancelled session never touches its ring again
            try:
                if self._trimmer is not None:
                    if self._rejoiner is not None:
                        self._pass_on(self._trimmer.feed(self._rejoiner.finish()))
                    self._pass_on(self._trimmer.finish())
                self._clock_end(reconnect=False)
                self._finish_segmenter()
            except _Cancelled:
                raise
            except _Parking:
                pass  # the ring could not take it: it stays as it stands
            except Exception as error:
                _LOG.info("The last live segment was dropped (%s).", type(error).__name__)

    def _pass_on(self, pieces: list[bytes]) -> None:
        """The trimmer's output, through the loop trimmer and the clock joiner, to the
        segmenter. Between two of the trimmer's pieces a restarted run starts (and between two
        of the loop trimmer's, the new content after a loop it dropped): the clock joiner
        re-bases it so its timestamps run on, and between two of its pieces (or, without one,
        the trimmer's) the segmenter cuts the new run a segment of its own."""
        loop = self._loop_trimmer
        self._rebase(pieces if loop is None else loop.feed(pieces))

    def _rebase(self, pieces: list[bytes]) -> None:
        """Pieces through the clock joiner to the segmenter (see `_pass_on`; HLS: its bytes,
        one piece at a time)."""
        clock = self._clock_joiner
        for k, piece in enumerate(pieces):
            junction = k > 0 or self._junction_next  # a resumed run's first piece too (2.6)
            self._junction_next = False
            parts = [piece] if clock is None else clock.feed(piece, junction=junction)
            for j, part in enumerate(parts):
                if (j if clock is not None else k) > 0:
                    self._discontinuity()
                if part:
                    self._to_segmenter(part)

    def _clock_end(self, reconnect: bool) -> None:
        """The loop trimmer's and the clock joiner's input ends (a reconnect or an HLS
        discontinuity follows, or the end): what they hold."""
        loop = self._loop_trimmer
        if loop is not None:
            self._rebase(loop.reconnect() if reconnect else loop.finish())
        clock = self._clock_joiner
        if clock is not None:
            tail = clock.discontinuity() if reconnect else clock.finish()
            if tail:
                self._to_segmenter(tail)

    def _to_segmenter(self, data: bytes) -> None:
        """Bytes for the segmenter, through the codec relabeler and the sound's clock."""
        self._apply(self._segmenter.feed(self._sound_clock.feed(self._relabeler.feed(data))))

    def _held_by_stages(self) -> bytes:
        """What the relabeler and the sound's clock hold, passed on (a discontinuity or the
        end comes next)."""
        clock = self._sound_clock
        return clock.feed(self._relabeler.flush()) + clock.flush()

    def _discontinuity(self) -> None:
        """The segmenter's next cut is a discontinuity; what the stages hold goes first."""
        held = self._held_by_stages()
        if held:
            self._apply(self._segmenter.feed(held))
        self._sound_clock.discontinuity()
        self._segmenter.discontinuity()

    def _finish_segmenter(self) -> None:
        held = self._held_by_stages()
        if held:
            self._apply(self._segmenter.feed(held))
        self._apply(self._segmenter.finish())

    def set_junction(self, seconds: float) -> None:
        """Stay-live asks the next restart in the stream to take `seconds` more than its
        repeat (2.8.5, `RepeatTrimmer.extra`); 0 asks nothing. Before the source opened it
        waits for the trimmer; a trimmer that took it forgets it (a resumed run's new trimmer
        never takes it again)."""
        seconds = max(0.0, float(seconds))
        trimmer = self._trimmer
        if trimmer is not None:
            trimmer.extra = seconds
        else:
            self._junction = seconds

    def set_stop(self, stop_date: float | None, stop_s: float | None) -> None:
        """2.15: a recording part's stop moves (the live buffer's start moved on)."""
        window = self._start.get("window")
        if isinstance(window, dict):
            window["stop_date"], window["stop_s"] = stop_date, stop_s
        source = self._source
        if source is not None and hasattr(source, "set_stop"):
            source.set_stop(stop_date, stop_s)

    def set_until(self, seq: int) -> None:
        """A server part's stop moves to media sequence `seq` (2.7, "until")."""
        window = self._start.get("window")
        if isinstance(window, dict):
            window["until_seq"] = seq
        source = self._source
        if source is not None and hasattr(source, "until_seq"):
            source.until_seq = seq

    def _past_until(self) -> bool:
        """A provider archive's server part (2.7) has its `until_s` seconds of media: where
        the live buffer begins, by time of day (an archive shares no media sequence)."""
        window = self._start.get("window")
        until = window.get("until_s") if isinstance(window, dict) else None
        return isinstance(until, (int, float)) and self._timeline.end >= float(until)

    def _hold(self, ahead: float | None = None) -> bool:
        """A server part (2.7) fetches no further while what it holds runs its `ahead_s`
        (2.15: `ahead` when given, a recording part's from its stop on) past the start of the
        segment the player reads (its oldest before any read); its ring keeps that segment and
        what follows (`Ring.protect_from`), and as the disk amount allows `KEEP_BEHIND_S` of
        what came before it (2.15.2, `Ring.keep_from`). Only the player's reads count: a side
        reader's (AI captions') never move `reading`, so they fetch nothing more. Both marks
        move only while the part fetches: one whose input ended, kept after its hop into the
        buffer, keeps them (about six minutes held) until Go live or another part, as far as
        the disk amount's half allows (`DiskBudget`)."""
        window = self._start.get("window")
        if ahead is None:
            ahead = window.get("ahead_s") if isinstance(window, dict) else None
        if not isinstance(ahead, (int, float)):
            return False
        timeline = self._timeline
        spans = timeline.spans()
        if not spans:
            return False
        reading = self._helper.server.reading(self.sid)
        ring = self._ring
        if ring is not None:  # what the player reads and what lies ahead stay
            ring.protect_from(reading if reading is not None else spans[0].seq)
        start = spans[0].start
        fetching_edge = False
        if reading is not None:
            found = next((span.start for span in spans if span.seq == reading), None)
            if found is None:  # the open segment (at the edge) or one evicted: fetch on
                fetching_edge = True
                start = timeline.end if reading > spans[-1].seq else spans[0].start
            else:
                start = found
        if ring is not None:  # from the segment holding the point that far back
            kept = [span.seq for span in spans if span.start <= start - KEEP_BEHIND_S]
            ring.keep_from(kept[-1] if kept else spans[0].seq)
        return False if fetching_edge else timeline.end - start > float(ahead)

    def _follow(self, source: Source) -> None:
        """HLS: note the live edge where each segment's first bytes begin (`_backlog`), and
        measure the one before if it arrived whole: its media against its EXTINF. Not the
        first that brought media (it began at edge 0.0): the timeline starts at its first
        keyframe, so whatever came before that would read as missing media. Its EXTINF is the
        clock joiner's arrival (`ClockJoiner.arrive`). Its date is placed there
        (`_place_date`), not a run's first one's, for the same reason."""
        serial = getattr(source, "segment_serial", 0)
        if serial == self._segment[0]:
            return
        self._media_next = getattr(source, "segment_sequence", None)
        fetching = getattr(source, "segment_s", None)
        if isinstance(fetching, float) and fetching > 0:
            self._piece_s = fetching
        if self._clock_joiner is not None and isinstance(fetching, float):
            self._clock_joiner.arrive(fetching)
        edge = self._live_edge()
        previous, began = self._segment
        whole = getattr(source, "last_whole", None)
        measurable = began > 0.0 and edge > began
        if isinstance(whole, tuple) and whole[0] == previous and whole[1] > 0 and measurable:
            media, extinf = self._measured
            self._measured = (media + edge - began, extinf + whole[1])
        self._segment = (serial, edge)
        date = getattr(source, "segment_date", None)
        self._place_date(edge, date if previous and isinstance(date, float) else None)

    def _place_date(self, t: float, date: float | None) -> None:
        """HLS: the date (Unix seconds; None: not known) of the piece whose media begins at
        timeline second `t`, which the state carries (`dates`) for the parent to read the
        date of any second from (the statistics' "Behind the broadcaster": the time of day
        less the date of the second playing). Kept as that date less `t` from `t` on, a new
        run only where it moves by `_DATE_STEP_S` or more, or the dates end (an undated piece
        after dated ones, a run's first piece after another run); the oldest go once the ring
        no longer holds them."""
        dates = self._dates
        while dates and dates[-1][0] >= t:
            dates.pop()  # a piece that brought no media: the one beginning there now holds
        offset = None if date is None else date - t
        last = dates[-1][1] if dates else None
        if offset is None:
            if last is not None:
                dates.append((t, None))
        elif last is None or abs(offset - last) >= _DATE_STEP_S:
            dates.append((t, offset))
        start = self._timeline.start
        while len(dates) > 1 and dates[1][0] <= start:
            dates.popleft()

    def _backlog(self, source: Source | None) -> float | None:
        """HLS: the media its playlist listed still to come: what the segment being fetched
        holds beyond the live edge and the listed ones after it, by their EXTINF scaled by
        the media/EXTINF ratio of the whole segments so far (2.1: EXTINF 10 on 8 s
        segments moved the start). None until one was measured; 0.0 for a finished playlist
        (it plays from its beginning) and for raw TS."""
        fetching = getattr(source, "segment_s", None)
        rest = getattr(source, "rest_s", None)
        if not isinstance(fetching, float) or not isinstance(rest, float):
            return 0.0
        if getattr(source, "finite", False) is True:
            return 0.0
        media, extinf = self._measured
        if extinf <= 0:
            return None if fetching + rest > 0 else 0.0
        ratio = min(max(media / extinf, _RATIO_MIN), _RATIO_MAX)
        return max(0.0, self._segment[1] + fetching * ratio - self._live_edge()) + rest * ratio

    def _live_edge(self) -> float:
        # On the segment's own PTS axis and the stall-free clock: no stall or jump inflates it.
        return self._timeline.live_edge(self._segmenter.progress_pts, self._segmenter.wall)

    def _measure(self) -> None:
        """Feed the burst meter; a new estimate is reported at once (it moves the parent's
        target and stall bound), and so is a live edge `_EDGE_STEP_S` past the last reported."""
        before = self._bursts.burst_s
        edge = self._live_edge()
        self._bursts.add(time.monotonic(), edge)
        if self._bursts.burst_s != before or edge - self._heard_edge >= _EDGE_STEP_S:
            self._notify(force=True)

    def _notify(self, force: bool = False) -> None:
        with self._notify_lock:
            self._notify_locked(force)

    def _notify_locked(self, force: bool) -> None:
        if self.cancelled:
            return
        now = time.monotonic()
        if not force and now - self._last_notify < _NOTIFY_INTERVAL:
            return
        self._last_notify = now
        ring, timeline, source = self._ring, self._timeline, self._source
        trimmer = self._trimmer
        # No ring yet while the source opens: only its answer can be news then.
        oldest = ring.oldest_seq if ring is not None else None
        recorder = self._recorder
        if recorder is not None and oldest is not None:
            # 2.6: while it records, what it wrote stays on the timeline (its file serves it).
            written = recorder.first_written()
            if written is not None and written < oldest:
                oldest = written
        if ring is not None:
            # Spans of evicted segments leave the timeline (all of them while it is empty).
            evicted = oldest - 1 if oldest is not None else timeline.newest_seq
            first = timeline.oldest_seq
            if first is not None and evicted is not None and first <= evicted:
                timeline.on_evicted(evicted)
        breaks = self._breaks
        edge = self._live_edge()
        while breaks and breaks[0][0] < timeline.start - _BREAK_SLACK_S:
            breaks.popleft()  # its media went a while ago: no player can reach it any more
        titles = list(self._titles)  # (appended by the session thread meanwhile)
        while len(titles) > 1 and titles[1][0] <= timeline.start:
            del titles[0]  # the song after it plays from the buffer's start on
        said = (len(titles), titles[0], titles[-1]) if titles else None
        prefetching = getattr(source, "prefetching", False) is True
        snapshot: dict[str, Any] = {
            "oldest": oldest,
            "newest": ring.newest_seq if ring is not None else None,
            "open": ring.open_seq if ring is not None else None,
            "start": timeline.start,
            "end": timeline.end,
            "live_edge": edge,
            "bytes": ring.bytes if ring is not None else 0,
            "ended": self._ended,
            # HLS: the target duration, which a reload may change; raw TS: what the meter
            # measured (0.0 for a steady source). The larger, should both apply. 0.0 while
            # an HLS source reads prefetch pieces: they come as they are made (the meter
            # would take what the first one had made, sent at once, for a burst).
            "burst_s": (
                0.0
                if prefetching
                else max(source.burst_s if source is not None else 0.0, self._bursts.burst_s)
            ),
            # HLS: its playlist lists prefetch pieces (a live site's newest), read as they are
            # made: the parent starts it as a steady source.
            "prefetching": prefetching,
            # HLS: the EXTINF of the segment fetched last (0.0 before one): a live site's piece
            # length, where its next keyframe is due before the first piece closed (2026-11-25:
            # each of Kick's and Twitch's pieces begins with one; the parent times its start).
            "piece_s": self._piece_s,
            # HLS: a live site's ad break is skipped now (its pieces never fetched): no media
            # comes until the channel's next piece, and no starvation is counted meanwhile.
            "ad_break": self._ad_break,
            # Before ready: bytes arrived, though nothing is playable yet (no keyframe).
            "received": self._received,
            # An HLS source: the parent keeps its player at 1x (VLC crawls once its rate
            # was changed on such a stream; 2.0.2).
            "hls": bool(source is not None and source.hls),
            # HLS of fragmented MP4 segments, remuxed to TS (2.3: the statistics say so).
            "fmp4": bool(source is not None and getattr(source, "fmp4", False) is True),
            # PTS jumps the timeline left out: (timeline position, seconds), the latest last.
            "breaks": list(self._breaks),
            # HLS: every segment its playlist listed has arrived, once at least (the backlog
            # fetched at the start has landed). Never for raw TS, whose end is not known.
            "caught_up": self._caught_up,
            # HLS: the live edge once every listed segment arrived is this much further (2.1:
            # a tune need not wait for all of its backlog); 0.0 for raw TS.
            "backlog_s": self._backlog(source),
            # HLS: the playlist is finished (ENDLIST): a clip, played from its beginning.
            "finite": bool(source is not None and getattr(source, "finite", False) is True),
            # How cleanly playback starts at the open segment ("key", "open", "none"; None:
            # none is open), as `start_quality` tells it for the closed ones.
            "open_quality": self._segmenter.open_quality,
            # The program has a video PID (2.1): an audio-only stream's starts are
            # all "none", which is no reason to say anything.
            "video": self._segmenter.video_pid is not None,
            # The source answered (2.1): its headers came, though no byte may have yet.
            "answered": self._answered,
            # Raw TS: the connection broke and a new one is being opened (a silent but open
            # connection is waited out first: a stall is not a reconnect).
            "reconnecting": self._reconnecting,
            # The channel's stream is down past the quick reconnects (raw TS or an HLS
            # playlist): the time of day (Unix seconds) its next try is due; None: none waits.
            "retry_at": self._retry_at,
            # Raw TS (2.8.11): the connections answered with a recording, not the channel
            # (`NotLiveGuard`), since one last proved live: the source asks again meanwhile.
            "not_live": self._not_live,
            # Raw TS (2.8.11): how long the guard held the last connection it let go once its
            # arrival settled (its backlog landed; 0.0: none was).
            "settled_s": self._settled,
            # 2.6: the buffer's parts, [first_seq, start, wall] each (`services.live.parts`).
            "parts": [[p.first_seq, p.start, p.wall] for p in timeline.parts()],
            # 2.8.5, raw TS: restarts in the connection so far (stay-live steers while they
            # come), and those that took some of what it asked (`RepeatTrimmer.extra`).
            "restarts": trimmer.restarts if trimmer is not None else 0,
            "steered": trimmer.steered if trimmer is not None else 0,
        }
        if said != self._titles_sent:
            # 2.14, a station's, when they changed: [timeline position, its song from there]
            # each, and True third for text that is no UTF-8, as its bytes (`raw_audio.Song`)
            snapshot["titles"] = [
                [at, text, True] if old else [at, text] for at, text, old in titles
            ]
            self._titles_sent = said
        if source is not None:
            snapshot["secure"] = bool(getattr(source, "secure", False))  # 2.7.1: over HTTPS
        heights = getattr(source, "heights", ())
        if heights:  # 2.8: an HLS master's picture sizes (the live ⚙), and the playing one's
            snapshot["heights"] = list(heights)
            snapshot["height"] = int(getattr(source, "height", 0) or 0)
        if source is not None and source.hls:
            # 2.7: how long the server keeps the channel, and its newest media sequence;
            # a server part's first segment's time of day.
            snapshot["window_s"] = float(getattr(source, "window_s", 0.0) or 0.0)
            snapshot["edge_seq"] = getattr(source, "edge_sequence", None)
            part_wall = getattr(source, "part_wall", None)
            if part_wall is not None:
                snapshot["part_wall"] = float(part_wall)
            part_media = getattr(source, "part_media_s", None)
            if part_media is not None:
                snapshot["part_media_s"] = float(part_media)
            # 2.15: a recording part's first piece (its place in the listing, its date) and
            # how much its listing lists now (a growing recording's reach).
            for key in ("part_start_s", "part_date", "listed_s"):
                value = getattr(source, key, None)
                if isinstance(value, (int, float)):
                    snapshot[key] = float(value)
            dates = list(self._dates)  # (placed by the session thread meanwhile)
            if dates:
                # A dated source's dates on the timeline (`_place_date`), the oldest first:
                # [timeline position, a piece's date less it] from there on (None: undated).
                snapshot["dates"] = [[at, offset] for at, offset in dates]
            if getattr(source, "until_dropped", False) is True:
                snapshot["until_dropped"] = True  # another encoding persisted: no stop
        self._heard_edge = edge
        # 2.8: a span another state carried already is not added twice.
        additions = [item for item in self._pending if item[0] > self._sent_seq]
        self._pending = []
        if additions:
            self._sent_seq = max(item[0] for item in additions)
        # Only newly completed segments cross IPC (ported from main's `_notify`): the
        # parent drops spans older than `first` and appends the additions, so a long
        # ring still costs a constant-size message.
        self._send(("state", self.sid, snapshot, timeline.oldest_seq, additions))

    def _check(self) -> None:
        if self.cancelled:
            raise _Cancelled()

    def _is_ended(self) -> bool:
        """Readers end at the ring's end: the input ended, or the session is parked."""
        return self._ended or self._parked

    def _program(self) -> tuple[int | None, int | None]:
        """The stream's video PID and stream type as its segmenter reads them (None: not yet;
        the stream server's join re-bases by them, 2.15)."""
        return self._segmenter.video_pid, self._segmenter.video_type

    def _send(self, message: tuple[Any, ...]) -> None:
        self._helper.send(message, self)

    def _close_source(self) -> None:
        with self.lock:
            source = self._source
        if source is not None:
            source.close()  # a finished or failed session holds no upstream connection
            if not source.wait_closed(_RELEASE_WAIT):
                _LOG.info("A live upstream connection is still closing.")

    def _teardown(self) -> None:
        with self.lock:
            recorders = [r for r in (self._recorder, *self._finishing) if r is not None]
        # A recording writes what the ring holds up to its live edge before the ring goes.
        started = time.monotonic()
        deadline, finish_by = started + _RECORD_GRACE, started + _RECORD_FINISH_S
        for recorder in recorders:
            recorder.stop()
        for recorder in recorders:
            if recorder.join(max(0.0, deadline - time.monotonic())):
                continue
            _LOG.info("A recording is still finishing; its buffer waits for it.")
            if not recorder.join(max(0.0, finish_by - time.monotonic())):
                _LOG.warning("A recording did not finish in time; its buffer closes.")
        with self.lock:
            ring, self._ring = self._ring, None
        if ring is not None:
            self._helper.forget_ring(ring)
            # 2.6: a helper going down keeps a labelled buffer (one a later helper can give
            # back to its channel); any other goes as before.
            _close_ring(ring, keep=self.keep_on_close and self._label is not None)

    def note(self, kind: str, value: dict) -> None:
        """Called by the command loop ("keep", "where"): kept, and written to the ring's index
        (now when it exists, else once it is made)."""
        if kind == "keep":
            self._label = dict(value)
        else:
            self._where = dict(value)
        ring = self._ring
        if ring is not None:
            try:
                (ring.note_label if kind == "keep" else ring.note_where)(dict(value))
            except Exception as error:  # an index is a convenience: never the session's end
                _LOG.warning("A kept buffer's note was not written (%s).", type(error).__name__)

    def expire(self, before: float) -> None:
        """2.6: segments completed before `before` go; the parent hears it."""
        ring = self._ring
        if ring is not None and ring.retire_before(before):
            self.notify_soon()

    def notify_soon(self, wait: bool = True) -> None:
        """Another thread changed the ring (the disk amount, the day's limit): the state says
        so once the pipeline is free, skipped when it stays busy (its own next state will).
        `wait` False (2.8: a session that reads, from another's pipeline): not waited for at
        all, so two pipelines never wait for each other."""
        if self.cancelled:
            return
        if not self._moving.acquire(timeout=_NOTIFY_WAIT_S if wait else 0.0):
            return
        try:
            self._notify(force=True)
        finally:
            self._moving.release()


class _Helper:
    """The command loop: owns the stream server, the sessions and the outbox.

    It never blocks except while waiting for the next command.
    """

    def __init__(
        self, conn: Connection, root: str, owner_gone: threading.Event | None = None
    ) -> None:
        from services.live.server import StreamServer

        self.root = root
        self.server: StreamServer = StreamServer()
        self._conn = conn
        # Set by the watchdog: the owner died, though the pipe may still be open (another
        # process can hold a copy of its end).
        self._owner_gone = owner_gone or threading.Event()
        self._outbox = _Outbox(conn)
        self.log_forwarder: _LogForwarder | None = None  # 2.8.2: helper_main's, when it runs
        self._sessions: dict[str, _Session] = {}
        self._budget: DiskBudget | None = None  # 2.6: the disk rings' shared amount
        self._expiry = threading.Event()  # set: the expiry ticker ends

    # ---- 2.6: the disk amount and the day's limit ----------------------------------------
    def disk_budget(self, max_bytes: int) -> DiskBudget:
        """The disk rings' shared amount: the newest disk session's (the user's setting); 2.8:
        a new one applies to the open rings at once (a session thread's: files may go)."""
        from services.live.ring import DiskBudget

        if self._budget is None:
            self._budget = DiskBudget(max_bytes)
        elif self._budget.max_bytes != max_bytes:
            self._told(self._budget.set_max_bytes(max_bytes), None)
        return self._budget

    def set_disk_amount(self, max_bytes: int) -> None:
        """("disk_amount") The user's disk amount changed (2.8): it applies to every disk ring
        at once, on a thread of its own (files go: never the command loop). Without a disk ring
        yet, the next disk open brings it."""
        budget = self._budget
        if budget is None or budget.max_bytes == max_bytes:
            return

        def apply() -> None:
            try:
                self._told(budget.set_max_bytes(max_bytes), None)
            except Exception as error:  # the next trim tries again
                _LOG.warning("The disk amount could not apply (%s).", type(error).__name__)

        threading.Thread(target=apply, name="qitv-live-disk-amount", daemon=True).start()

    def ring_parked(self, ring: Ring, parked: bool) -> None:
        if self._budget is not None:
            self._budget.set_parked(ring, parked)

    def forget_ring(self, ring: Ring) -> None:
        if self._budget is not None:
            self._budget.unregister(ring)

    def trim_disk(self, writer: _Session) -> None:
        """Fit every disk ring into the amount; the other sessions that lost segments say so
        (2.8: an active one's too)."""
        if self._budget is None:
            return
        self._told(self._budget.trim(), writer)

    def _told(self, changed: list[Ring], writer: _Session | None) -> None:
        """The sessions whose rings lost segments (`changed`), but `writer`, say so: a parked
        one once its pipeline is free, one that reads only when it is free now (a busy one
        says so itself, and two pipelines never wait for each other)."""
        if not changed:
            return
        for session in list(self._sessions.values()):
            if session is not writer and session._ring in changed:
                session.notify_soon(wait=session.released.is_set())

    def expire(self) -> None:
        """Segments over a day old go, from every session's ring (2.6)."""
        from services.live import ring as ring_module

        before = ring_module._wall_time() - ring_module.STALE_S
        for session in list(self._sessions.values()):
            session.expire(before)

    def _expire_ticker(self) -> None:
        while not self._expiry.wait(_EXPIRE_EVERY_S):
            try:
                self.expire()
            except Exception as error:  # the next tick tries again
                _LOG.warning("Old time-shift segments could not go (%s).", type(error).__name__)

    def send(self, message: tuple[Any, ...], session: _Session | None = None) -> None:
        """Queue a message for the parent (dropped once `session` is cancelled)."""
        self._outbox.put(message, session)

    def run(self) -> None:
        """Serve commands until "shutdown", or until the owner closes the pipe or dies."""
        self.send(("hello", self.server.start()))
        threading.Thread(target=self._expire_ticker, name="qitv-live-expiry", daemon=True).start()
        while not self._owner_gone.is_set():
            try:
                if not self._conn.poll(_POLL):
                    continue
                command = self._conn.recv()
            except EOFError, OSError:
                # The owner closed its end; Windows can report that from poll() as
                # BrokenPipeError before recv() could turn it into EOFError.
                return
            if not self._dispatch(command):
                return

    def _dispatch(self, command: Any) -> bool:
        """Run one command; False ends the command loop."""
        name = command[0] if isinstance(command, tuple) and command else None
        try:
            if name in ("open", "close"):
                sizes = (7, 8) if name == "open" else (2,)
                if len(command) not in sizes or not isinstance(command[1], str):
                    # A plain reply: a malformed session id is never echoed back.
                    self.send(("error", None, "crashed", _INTERNAL))
                elif name == "open":
                    self._open(*command[1:])
                else:
                    self._close(command[1])
            elif name == "resize":
                size = command[2] if len(command) == 3 else None
                if not isinstance(command[1], str) or type(size) is not int or size <= 0:
                    raise ValueError("a resize needs a session and a positive size")
                session = self._sessions.get(command[1])
                if session is not None:
                    session.resize(size)
            elif name == "park":
                if len(command) != 2 or not isinstance(command[1], str):
                    raise ValueError("a park needs a session")
                self._park(command[1])
            elif name == "resume":
                if len(command) not in (6, 7) or not isinstance(command[1], str):
                    raise ValueError("a resume needs a session and its source")
                self._resume(*command[1:])
            elif name == "adopt":
                if (
                    len(command) != 4
                    or not all(isinstance(command[k], str) for k in (1, 2))
                    or type(command[3]) is not int
                ):
                    raise ValueError("an adopt needs a session, a folder and a size")
                self._adopt(command[1], command[2], command[3])
            elif name in ("keep", "where"):
                if len(command) != 3 or not isinstance(command[1], str):
                    raise ValueError("a note needs a session")
                if not isinstance(command[2], dict):
                    raise TypeError("a note is a mapping")
                session = self._sessions.get(command[1])
                if session is not None:
                    session.note(name, command[2])
            elif name == "secure_dns":  # 2.9.1: Secure DNS turned on or off
                if len(command) != 2 or type(command[1]) is not bool:
                    raise ValueError("secure DNS needs on or off")
                from services import secure_dns

                secure_dns.enable(command[1])
            elif name == "detailed_log":  # 2.8.2: the detailed log turned on or off
                if len(command) != 2 or type(command[1]) is not bool:
                    raise ValueError("the detailed log needs on or off")
                if self.log_forwarder is not None:
                    self.log_forwarder.set_detailed(command[1])
            elif name == "disk_amount":  # 2.8: the user's disk amount changed
                if len(command) != 2 or type(command[1]) is not int or command[1] <= 0:
                    raise ValueError("a disk amount needs a positive size")
                self.set_disk_amount(command[1])
            elif name == "until":  # 2.7: a server part's stop moved
                if (
                    len(command) != 3
                    or not isinstance(command[1], str)
                    or type(command[2]) is not int
                ):
                    raise ValueError("a stop needs a session and a media sequence")
                session = self._sessions.get(command[1])
                if session is not None:
                    session.set_until(command[2])
            elif name == "stop":  # 2.15: a recording part's stop moved (the buffer evicted)
                if len(command) != 4 or not isinstance(command[1], str):
                    raise ValueError("a stop needs a session and its places")
                if not all(v is None or type(v) is float for v in command[2:]):
                    raise ValueError("a stop's places are seconds")
                session = self._sessions.get(command[1])
                if session is not None:
                    session.set_stop(command[2], command[3])
            elif name == "join":  # 2.15: a recording part's stream goes on into the buffer
                if (
                    len(command) != 4
                    or not isinstance(command[1], str)
                    or not isinstance(command[2], str)
                    or type(command[3]) is not int
                ):
                    raise ValueError("a join needs two sessions and a segment")  # ("", -1): none
                self.server.join(command[1], command[2], command[3])
            elif name == "junction":  # 2.8.5: what stay-live asks the next restart to take
                if (
                    len(command) != 3
                    or not isinstance(command[1], str)
                    or type(command[2]) is not float
                    or not 0.0 <= command[2] < 3600.0
                ):
                    raise ValueError("a junction needs a session and seconds")
                session = self._sessions.get(command[1])
                if session is not None:
                    session.set_junction(command[2])
            elif name == "retry_now":  # the picture's Try now: a long wait for the channel ends
                if len(command) != 2 or not isinstance(command[1], str):
                    raise ValueError("a try needs a session")
                session = self._sessions.get(command[1])
                if session is not None:
                    session.retry_now()
            elif name == "record_start":
                self._record(command)
            elif name == "record_stop":
                if len(command) != 2 or not isinstance(command[1], str):
                    raise ValueError("a recording's stop needs a session")
                session = self._sessions.get(command[1])
                if session is not None:
                    session.stop_recording()
            elif name == "shutdown":
                return False
            else:
                _LOG.warning("The live helper ignored a malformed command.")
        except (TypeError, ValueError) as error:
            _LOG.warning("The live helper ignored a malformed command (%s).", type(error).__name__)
        return True

    def _open(
        self,
        sid: str,
        url: str,
        headers: dict[str, str],
        verify_ssl: bool,
        ring: dict[str, Any],
        live_delay: float,
        start: dict[str, float] | None = None,
    ) -> None:
        if not _SESSION_ID.fullmatch(sid) or sid in self._sessions:
            self.send(("error", sid, "crashed", _INTERNAL))
            return
        if start is not None and not isinstance(start, dict):
            raise TypeError("start must be a mapping")
        session = _Session(self, sid, url, headers, verify_ssl, ring, live_delay, start)
        self._sessions[sid] = session
        session.thread.start()

    def _adopt(self, sid: str, directory: str, max_bytes: int) -> None:
        if not _SESSION_ID.fullmatch(sid) or sid in self._sessions:
            self.send(("unkept", sid))
            return
        spec = {"kind": "disk", "dir": directory, "max_bytes": max_bytes}
        session = _Session(self, sid, "", {}, True, spec, 6.0)
        session.adopting = (directory, max_bytes)
        self._sessions[sid] = session
        session.thread.start()

    def unkept(self, session: _Session) -> None:
        """A kept folder could not be taken back (its session thread): it is no session."""
        if self._sessions.get(session.sid) is session:
            del self._sessions[session.sid]
        self.send(("unkept", session.sid))

    def _park(self, sid: str) -> None:
        session = self._sessions.get(sid)
        if session is None:
            self.send(("parked", sid))
            return
        session.park()

    def _resume(
        self,
        sid: str,
        url: str,
        headers: dict[str, str],
        verify_ssl: bool,
        live_delay: float,
        start: dict[str, float] | None = None,
    ) -> None:
        if start is not None and not isinstance(start, dict):
            raise TypeError("start must be a mapping")
        session = self._sessions.get(sid)
        if session is None:
            self.send(("error", sid, "crashed", _INTERNAL))
            return
        session.resume(url, headers, verify_ssl, live_delay, start)

    def _record(self, command: tuple[Any, ...]) -> None:
        """("record_start", sid, rid, path, seq, limits): the session records, else
        "recorded" says it failed at once."""
        from services.live.recorder import FAILED

        if (
            len(command) != 6
            or not all(isinstance(command[k], str) and command[k] for k in (1, 2, 3))
            or type(command[4]) is not int
            or not isinstance(command[5], dict)
        ):
            raise ValueError("a recording needs a session, a name, a path, a segment, limits")
        sid, rid, path, seq, limits = command[1:]
        session = self._sessions.get(sid)
        if session is None:
            self.send(("recorded", sid, rid, FAILED, "", 0))
            return
        session.record(rid, path, seq, limits)

    def _close(self, sid: str) -> None:
        session = self._sessions.pop(sid, None)
        if session is None:
            self.send(("closed", sid))
            return
        session.cancel()
        self.server.remove_session(sid)  # ends that session's loopback responses
        if session.released.is_set():
            self.send(("closed", sid))
            return
        threading.Thread(
            target=self._closed_once_released, args=(session,), name="qitv-live-close", daemon=True
        ).start()

    def _closed_once_released(self, session: _Session) -> None:
        """The budget opens the next stream on "closed": first let this one close (spec §4.2)."""
        session.released.wait(_RELEASE_WAIT)
        self.send(("closed", session.sid))

    def fail_all(self) -> None:
        """The command loop failed: cancel every session, silently, before exiting.

        The helper is going down: its parent reports that ("down", then "internal" for each
        session still reading), and a failure sent from here would arrive before "down".
        """
        for session in self._sessions.values():
            session.cancel()

    def shutdown(self) -> None:
        self._expiry.set()
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            session.keep_on_close = True  # 2.6: kept buffers stay for the next helper
            session.cancel()
            self.server.remove_session(session.sid)
        self.server.stop()
        # Give the session threads a moment to remove their disk buffers; one stuck in
        # DNS or a TCP connect is left behind (the parent cleans its directories).
        deadline = time.monotonic() + _SHUTDOWN_GRACE
        for session in sessions:
            session.thread.join(max(0.0, deadline - time.monotonic()))
        self._outbox.close(_FLUSH_GRACE)


def _exit_with_owner(owner_gone: threading.Event) -> None:
    parent = multiprocessing.parent_process()
    if parent is not None:
        wait_for_connection([parent.sentinel])
        owner_gone.set()  # the command loop stops; its shutdown removes the disk buffers
        time.sleep(_OWNER_GRACE)
        # A crashed owner cannot close a stalled upstream connection, and the shutdown
        # leaves one stuck in DNS or a TCP connect: exiting closes every socket. The next
        # helper safely reaps a buffer left behind.
        os._exit(0)


def _raise_open_files() -> None:
    """Room for many open files (2.6: each kept buffer holds its folder's lock): the soft limit
    up to 4096, within the hard one (a Mac app started from the Finder gets 256)."""
    try:
        import resource
    except ImportError:  # Windows has no such limit
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        wanted = 4096 if hard == resource.RLIM_INFINITY else min(4096, hard)
        if soft != resource.RLIM_INFINITY and soft < wanted:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    except (OSError, ValueError) as error:
        _LOG.info("The open files limit stays as it is (%s).", type(error).__name__)


def _stacks_on_signal() -> None:
    """2.8.5: `kill -USR1 <helper>` appends every thread's stack to helper-stacks.txt beside
    QiTV's log, so a hang can be read without a debugger (POSIX only; file names and
    functions, no addresses)."""
    if not hasattr(signal, "SIGUSR1"):
        return
    from services.log_file import log_dir

    try:
        stacks = open(log_dir() / "helper-stacks.txt", "a", encoding="utf-8")
    except OSError:
        return
    faulthandler.register(signal.SIGUSR1, file=stacks, all_threads=True)


def _log_thread_death(args: threading.ExceptHookArgs) -> None:
    """A helper thread ended with an exception (2.8.5): its stderr is discarded (native
    libraries may print addresses there), so the log says which thread, what kind of
    exception and where, never its message (it may hold an address)."""
    if args.exc_type is SystemExit:
        return
    tb = args.exc_traceback
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    where = (
        f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno} "
        f"({tb.tb_frame.f_code.co_name})"
        if tb is not None
        else "?"
    )
    name = args.thread.name if args.thread is not None else "?"
    _LOG.error(
        "A live helper thread (%s) ended with %s at %s.", name, args.exc_type.__name__, where
    )


def helper_main(
    conn: Connection, root: str, detailed_log: bool = False, secure_dns_on: bool = False
) -> None:
    """Spawn entry point: arguments travel through multiprocessing IPC, not argv.

    It never returns: the process ends with `os._exit` once the helper has shut down.
    """
    helper: _Helper | None = None
    owner_gone = threading.Event()
    try:
        # Python loggers can be silenced, but native libraries and urllib3 diagnostics may
        # write URL-bearing text straight to fd 1 or 2.
        with open(os.devnull, "wb") as discard:
            os.dup2(discard.fileno(), 1)
            os.dup2(discard.fileno(), 2)
        threading.Thread(
            target=_exit_with_owner, args=(owner_gone,), name="qitv-live-owner", daemon=True
        ).start()
        threading.excepthook = _log_thread_death  # 2.8.5: fd 2 is gone, the log says it
        _stacks_on_signal()
        _raise_open_files()
        if secure_dns_on:  # 2.9.1: the provider's names over HTTPS, as QiTV looks them up
            from services import secure_dns

            secure_dns.enable(True)
        helper = _Helper(conn, root, owner_gone)
        # 2.8.1: into the app's log; 2.8.2: its detail follows the setting while it runs
        helper.log_forwarder = _forward_logs(helper.send, detailed=detailed_log)
        helper.run()
    except BaseException:
        # No traceback crosses IPC: it could disclose provider URLs.
        if helper is not None:
            helper.fail_all()
    finally:
        try:
            if helper is not None:
                helper.shutdown()  # sessions stopped, buffers removed, the server closed
        finally:
            # Not the interpreter's exit: it waits for every thread that is not a daemon,
            # which could keep this process and its upstream sockets alive for good.
            os._exit(0)
