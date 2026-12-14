import contextlib
import itertools
import logging
import math
import os
import random
import re
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication
from timer_fixtures import pause

from services import revive
from services.live import learned_target, source as live_source, stay_live, worker
from services.live.kept import KeptRing, Where
from services.live.learned_target import ArrivalModel, Learned, LearnedTarget
import services.live.live_session as live_session
from services.live.live_session import (
    PART_FAILED,
    PART_NOT_RECORDED,
    PART_RECORDING,
    WINDOW_BAR_S,
    LiveSession,
)
from services.live.server_part import RecordingRoute
from services.live.source import STREAM_LIMIT, STREAM_REFUSED
from services.live.stay_live import AUTO, TARGETS, Decision, StayLive
from services.live.timeline import Span
from services.live.tuning import LiveTuning, Tuning
from services.picture import stats_rows
from services.playback import PlaybackState
from services.vlc_profile import PlayKind
from ui.overlays.transport import Transport

app = QApplication.instance() or QApplication([])

URL = "http://provider.example/live/user/secret/42.ts"
UNAVAILABLE = "Time-shift isn't available for this channel"
LOST = "Lost the time-shift buffer; playing live"
BUFFERED = "Lost the connection; playing what's buffered"
DISK = "Disk time-shift isn't available; using memory"
REWOUND = "Rewound past the buffer"
LOADING = "Still loading…"
RECONNECTING = "Reconnecting…"
NO_STREAM = "This item has no stream address"
NOT_LIVE = "The provider sent a recording, not the channel. Trying again…"
AD_BREAK = "Ad break skipped"
KEPT_ONLY = "This channel can't open right now. Playing what was kept."
KEPT_END = "That's all that was kept. The channel can't open right now."
KEPT_DISK = "The disk buffer failed. Playing what was kept; Go live plays the channel again."
DIRECT = (URL, PlayKind.LIVE, "normal")
MiB = 1024 * 1024


def segments(first_seq, count, *, start=0.0, length=2.0):
    """`count` closed spans of `length` seconds from `first_seq`, the first at `start`."""
    return [
        Span(first_seq + i, start + i * length, start + (i + 1) * length, False)
        for i in range(count)
    ]


class FakeEngine(QObject):
    """LiveEngine's GUI-side surface; the test drives its buffer and its signals."""

    available = Signal(bool)
    sessionReady = Signal(str)
    sessionUpdated = Signal(str, dict)
    sessionFailed = Signal(str, str, str)
    sessionEnded = Signal(str)
    sessionClosed = Signal(str)
    recordingEnded = Signal(str, str, str, int)  # 2.3: (rid, reason, path, written)
    sessionParked = Signal(str)  # 2.6
    sessionResumed = Signal(str)

    def __init__(self):
        super().__init__()
        self.parks = []  # 2.6: sids parked
        self.resumes = []  # (sid, url, keyword arguments)
        self.labels = []  # (sid, label): a disk buffer's channel (2.6)
        self.adopting = set()  # kept folders being taken back: held, spans to come
        self.wheres = []  # (sid, where): where the user was in it
        self.up = True
        self.gave_up = False  # an engine that gave up before this LiveSession existed
        self.opened = []  # (sid, url, keyword arguments)
        self.closed = []
        self.resizes = []  # (sid, max_bytes): a multiview tile's buffer grew or shrank
        self.recordings = []  # (rid, sid, path, seq, keyword arguments)
        self.record_stops = []  # sids
        self.untils = []  # (sid, seq): a server part's stop moved (2.7)
        self.junctions = []  # (sid, seconds): what a session's next restart is asked (2.8.5)
        self.retry_nows = []  # sids asked to try their channel's stream again now
        self.joins = []  # (part sid, live sid, seq): a recording part's stream goes on (2.15)
        self.stops = []  # (part sid, stop date, stop place): its stop moved (2.15)
        self.events = []  # ("open", sid) as sessions open
        self._answered = set()
        self._spans = {}
        self._snapshots = {}

    @property
    def last_sid(self):
        return self.opened[-1][0]

    def is_available(self):
        return self.up

    def open_session(self, url, **kwargs):
        sid = f"s{len(self.opened) + 1}"
        self.opened.append((sid, url, kwargs))
        self.events.append(("open", sid))
        if self.gave_up:  # the engine's answer after its give-up, queued like a relay
            QTimer.singleShot(
                0, lambda: self.sessionFailed.emit(sid, "unavailable", "Not available.")
            )
        return sid

    def close_session(self, sid):
        self.closed.append(sid)
        if self.gave_up:
            QTimer.singleShot(0, self.answer)

    def resize_session(self, sid, max_bytes):
        self.resizes.append((sid, max_bytes))

    def park_session(self, sid):
        self.parks.append(sid)
        self.events.append(("park", sid))

    def holds(self, sid):
        return sid in self._spans or sid in self.adopting

    def keep_session(self, sid, label):
        self.labels.append((sid, label))

    def note_where(self, sid, where):
        self.wheres.append((sid, where))

    def resume_session(self, sid, url, **kwargs):
        self.resumes.append((sid, url, kwargs))
        self.events.append(("resume", sid))

    def set_until(self, sid, seq):
        self.untils.append((sid, seq))  # 2.7: a server part's stop moved

    def set_junction(self, sid, seconds):
        self.junctions.append((sid, seconds))  # 2.8.5

    def retry_now(self, sid):
        self.retry_nows.append(sid)  # the picture's Try now while the channel is down

    def join(self, sid, live_sid, seq):
        self.joins.append((sid, live_sid, seq))  # 2.15

    def set_stop(self, sid, stop_date, stop_s):
        self.stops.append((sid, stop_date, stop_s))  # 2.15: a recording part's stop moved

    def start_recording(self, sid, path, seq, **kwargs):
        rid = f"r{len(self.recordings) + 1}"
        self.recordings.append((rid, sid, path, seq, kwargs))
        self.events.append(("record", sid, seq))
        return rid

    def stop_recording(self, sid):
        self.record_stops.append(sid)
        self.events.append(("record_stop", sid))

    def answer(self):
        """The helper confirms every close so far."""
        for sid in self.closed:
            if sid not in self._answered:
                self._answered.add(sid)
                self.sessionClosed.emit(sid)

    def lose(self):
        """A second helper death: time-shift is off for the run."""
        self.up = False
        self.available.emit(False)

    def spans(self, sid):
        return list(self._spans.get(sid, []))

    def snapshot(self, sid):
        return dict(self._snapshots.get(sid, {}))

    def stream_url(self, sid, seq, side=False):
        route = "side" if side else "stream"
        return f"http://127.0.0.1:9/token/{sid}/{route}/{seq}.ts" if self.up else ""

    def buffer(
        self,
        sid,
        spans,
        *,
        live_edge=None,
        open_seq=None,
        burst=0.0,
        hls=False,
        breaks=(),
        caught_up=None,
        end=None,
        backlog=None,
        finite=False,
        open_quality=None,
        video=None,
        parts=None,
        window=None,
        part_wall=None,
        part_media=None,
        until_dropped=None,
        secure=None,
        heights=None,
        height=0,
        restarts=None,
        steered=None,
        settled=None,
        prefetching=None,
        ad_break=None,
        dates=None,
        piece=None,
        part_date=None,
        part_start=None,
    ):
        """Closed `spans` plus an optional open segment, as the helper's state reports them;
        `breaks`: (timeline position, seconds) of timestamp jumps it left out. `caught_up`
        (HLS: every listed segment arrived) defaults to `hls`; `end` (where the open segment
        starts) to the closed spans' end, or 0.0; `backlog`, the listed media an HLS source
        has still to deliver, is left out when None; `finite`: a finished (ENDLIST) playlist;
        `open_quality`: how cleanly the open segment starts; `video`: whether the stream has
        a video PID (left out when None, as an older helper does); `prefetching`: an HLS
        source reads its playlist's prefetch pieces as they are made, `ad_break`: it skips a
        live site's ad break now, `dates`: [timeline second, a piece's date less it] from where
        each holds, `piece`: the length of the pieces its playlist lists (each left out when
        None)."""
        end = spans[-1].end if spans else (end or 0.0)
        oldest = spans[0].seq if spans else open_seq
        self._spans[sid] = list(spans)
        self._snapshots[sid] = {
            "oldest": oldest,
            "newest": open_seq if open_seq is not None else (spans[-1].seq if spans else None),
            "open": open_seq,
            "start": spans[0].start if spans else end,
            "end": end,
            "live_edge": end if live_edge is None else live_edge,
            "bytes": 0,
            "ended": False,
            "burst_s": burst,
            "hls": hls,
            "breaks": list(breaks),
            "caught_up": hls if caught_up is None else caught_up,
            "finite": finite,
            "open_quality": open_quality,
        }
        if backlog is not None:
            self._snapshots[sid]["backlog_s"] = backlog
        if prefetching is not None:  # a live site's prefetch pieces, read as they are made
            self._snapshots[sid]["prefetching"] = prefetching
        if ad_break is not None:  # a live site's ad break, its pieces skipped
            self._snapshots[sid]["ad_break"] = ad_break
        if dates is not None:  # a dated source's dates on the timeline
            self._snapshots[sid]["dates"] = [list(entry) for entry in dates]
        if piece is not None:  # an HLS source's piece length (its EXTINF)
            self._snapshots[sid]["piece_s"] = piece
        if part_date is not None:  # 2.15: a recording part's first piece's date
            self._snapshots[sid]["part_date"] = part_date
        if part_start is not None:  # ... and its place in the recording's listing
            self._snapshots[sid]["part_start_s"] = part_start
        if video is not None:
            self._snapshots[sid]["video"] = video
        if parts is not None:  # 2.6: [first_seq, start, wall] of each part
            self._snapshots[sid]["parts"] = [list(part) for part in parts]
        if window is not None:  # 2.7: how long the server keeps the channel
            self._snapshots[sid]["window_s"] = window
        if part_wall is not None:  # 2.7: a server part's first segment's time of day
            self._snapshots[sid]["part_wall"] = part_wall
        if part_media is not None:  # and the media before its stop
            self._snapshots[sid]["part_media_s"] = part_media
        if until_dropped is not None:  # its stop dropped (another encoding persisted)
            self._snapshots[sid]["until_dropped"] = until_dropped
        if secure is not None:  # 2.7.1: its stream came over HTTPS
            self._snapshots[sid]["secure"] = secure
        if heights is not None:  # 2.8: an HLS master's picture sizes, the playing one's
            self._snapshots[sid].update(heights=list(heights), height=height)
        if restarts is not None:  # 2.8.5: raw TS restarts so far, those that took an ask
            self._snapshots[sid].update(restarts=restarts, steered=steered or 0)
        if settled is not None:  # 2.8.11: the guard held the tune until its arrival settled
            self._snapshots[sid]["settled_s"] = settled
        self.sessionUpdated.emit(sid, dict(self._snapshots[sid]))

    def receive(self, sid, count):
        """`count` bytes arrived, but nothing is playable yet: the helper's state before ready."""
        self._snapshots[sid] = {
            "oldest": None,
            "newest": None,
            "open": None,
            "start": 0.0,
            "end": 0.0,
            "live_edge": 0.0,
            "bytes": 0,
            "ended": False,
            "burst_s": 0.0,
            "received": count,
        }
        self.sessionUpdated.emit(sid, dict(self._snapshots[sid]))

    def answered(self, sid, hls=False):
        """The source answered, but no byte came yet: the helper's state before them (2.1);
        with `hls`, its open found a playlist."""
        self.receive(sid, 0)
        self._snapshots[sid]["answered"] = True
        self._snapshots[sid]["hls"] = hls
        self.sessionUpdated.emit(sid, dict(self._snapshots[sid]))

    def reset(self, sid):
        """The helper holding `sid` died: its spans and snapshot are gone."""
        self._spans.pop(sid, None)
        self._snapshots.pop(sid, None)


class FakePlayback(QObject):
    """PlaybackSession's surface: records calls; `ms` and `current` are set by the test."""

    stateChanged = Signal(str)
    positionChanged = Signal(int, int)
    errorOccurred = Signal(str)
    ended = Signal()
    inputEnded = Signal()
    pictureFroze = Signal()
    soundLost = Signal()

    def __init__(self):
        super().__init__()
        self.holding = False  # a stop leaves libVLC's input open until the test ends it
        self.plays = []  # (url, kind, latency)
        self.software = []  # each play's software decoding
        self.stops = 0
        self.paused = []
        self.rates = []
        self.toggles = 0
        self.ms = 0
        self.current = PlaybackState.IDLE
        self.fail_on_play = False
        self.http = []  # (user_agent, referrer) of each play
        self.caps = []  # the size cap of each play (2.8)
        self.held = False  # paused for the pipeline, reported as buffering (2.8.8)
        self.holds = []  # each hold(held)

    def play(
        self,
        url,
        *,
        kind,
        latency="normal",
        user_agent=None,
        start_ms=None,
        referrer=None,
        software=False,
        max_height=0,
    ):
        self.plays.append((url, kind, latency))
        self.http.append((user_agent, referrer))
        self.caps.append(max_height)
        self.software.append(software)
        self.ms = 0
        self.held = False
        self.set_state(PlaybackState.OPENING)
        if self.fail_on_play:
            self.set_state(PlaybackState.ERROR)
            self.errorOccurred.emit("VLC could not start playback")

    def set_state(self, state):
        self.current = state
        self.stateChanged.emit(state.value)

    def stop(self):
        self.stops += 1
        self.held = False
        self.set_state(PlaybackState.IDLE)

    def state(self):
        return self.current

    def holds_input(self):
        return self.holding

    def let_go(self):
        """The worker ended libVLC's input."""
        self.holding = False
        self.inputEnded.emit()

    def time_ms(self):
        return self.ms

    def set_paused(self, paused):
        self.paused.append(paused)
        held, self.held = self.held, False
        if paused and (self.current is PlaybackState.PLAYING or held):
            self.set_state(PlaybackState.PAUSED)
        elif not paused and (self.current is PlaybackState.PAUSED or held):
            self.set_state(PlaybackState.PLAYING)

    def hold(self, held):
        if held == self.held:
            return
        self.holds.append(held)
        self.held = held
        if held and self.current is PlaybackState.PLAYING:
            self.set_state(PlaybackState.BUFFERING)
        elif not held and self.current is PlaybackState.BUFFERING:
            self.set_state(PlaybackState.PLAYING)

    def toggle_pause(self):
        self.toggles += 1

    def set_rate(self, rate):
        self.rates.append(rate)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Feed:
    """A simulated live source and VLC around a test's fakes.

    Media arrives `burst` seconds at a time every `burst` seconds (raw TS when 0: a quarter
    second at a time), each arrival optionally jittered, cut into `gop` second segments
    whose newest stays open until the next arrival, as in the real segmenter. The state
    reports `burst` as `burst_s` (HLS: its target duration; with `hls` the state says the
    source is HLS, as the helper does, 2.0.2), or with `metered` what the
    helper's BurstMeter measures from the arrivals (raw TS; `edge` arrived at connect). VLC plays at
    the last rate set while it has data; at the edge it reports `starved` (BUFFERING; real
    libVLC 3 keeps reporting PLAYING with its clock standing still). With `crawl` it cannot
    play at any rate but 1x, as on a real channel (2.0.2): at another rate its clock stands
    still and moves a quarter second every two seconds, while it reports PLAYING; with
    `crawl_1x` it crawls so at 1x too (measured on an HLS channel through the pipeline). With
    `recover`, VLC needs that long to restart after it ran dry (it refills its caching: its
    clock stands still while it says Playing; as modelled in 2.0.2). While
    `stalled` the source sends nothing: the edge stands still and no state arrives. With
    `sizes` (an iterator) each arrival brings the next size instead of `burst` seconds, at
    the same rhythm (a public HLS channel: 6 s every 7 s, every sixth time 12 s), and with
    `gaps` (an iterator) each next one comes that many seconds later (two sparse-PCR channels:
    10 s batches 12, 12 and 6 s apart). With `pcr`
    VLC's get_time() moves only at the stream's timestamps, one each `pcr` seconds of media
    (2.1, measured on sparse-PCR HLS channels: 2000 ms steps every 2 s); with
    `speed` VLC plays at that share of the rate set when it is not 1x, with `speed_1x` at 1x
    (a real crawl, on that clock). On that clock `missing(k)` drops the k-th stamp (a step
    twice as long now and then). Once VLC plays past `jump_at` its stamps jump by `jump_by`:
    an HLS discontinuity or a reconnect whose timestamps jump, so VLC's clock moves while what
    it plays does not; with `media_step` the timeline kept the step as media (under 3 s), so
    VLC's place on it moves too. `reported` is the helper's list of the jumps it left out of
    its timeline: (position, seconds). With `clock_lost` VLC's get_time() reads 0 while it
    plays on, until the next open (libVLC 3.0.20 after a stream's clock stepped back below
    where it opened, measured). LiveSession ticks every 0.25 s.
    """

    DT = 0.05
    CRAWL = (2.0, 0.25)  # at a rate other than 1x: this much media every this many seconds

    def __init__(
        self,
        case,
        sid,
        *,
        burst,
        edge=60.0,
        gop=2.0,
        jitter=0.0,
        seed=1,
        first=None,
        starved=PlaybackState.BUFFERING,
        metered=False,
        crawl=False,
        crawl_1x=False,
        hls=False,
        recover=0.0,
        pcr=0.0,
        speed=1.0,
        speed_1x=1.0,
        open_s=0.0,
    ):
        self.case, self.sid, self.burst, self.gop = case, sid, burst, gop
        self.open_s, self.opening_until = open_s, None  # VLC takes this long to play an open
        self.crawl, self.crawled = crawl, 0.0  # wall seconds at another rate since a step
        self.crawl_1x = crawl_1x
        self.hls = hls
        self.recover, self.frozen_until, self.dry, self.recoveries = recover, -1.0, False, 0
        self.pcr, self.speed, self.speed_1x = pcr, speed, speed_1x
        self.missing, self.reported = None, []
        self.lead = 0.0  # after each open, VLC's clock reads this far ahead (`sync`)
        self.clock_lost = False
        self.jump_at, self.jump_by, self.media_step = math.inf, 0.0, False
        self.stamp = self.stamp_offset = self.pending_jump = 0.0
        self.meter = worker.BurstMeter() if metered else None
        self.edge, self.chunk = edge, (burst if burst > 0 else 0.25)
        self.jitter, self.rng = jitter, random.Random(seed)
        self.nominal = case.clock.now + (self.chunk if first is None else first)
        self.next_arrival = self.nominal
        self.next_tick = case.clock.now + 0.25
        self.position, self.media, self.plays_seen = None, 0.0, 0
        self.starved, self.stalled = starved, False
        self.sizes = None  # an iterator of arrival sizes (None: `chunk` each)
        self.gaps = None  # an iterator of the seconds to each next arrival (None: `chunk`)
        self.starved_s = 0.0  # how long VLC had nothing to play
        self.before = []  # the lag right before each arrival
        self.restarts = self.steered = None  # 2.8.5: the helper's restart counts, if any
        self.ad_break = None  # the helper skips a live site's ad break (None: not said)
        self.prefetching = None  # a live site's prefetch pieces, read as made (None: not said)
        self.piece = None  # the length of the pieces its playlist lists (None: not said)
        self.push()

    def push(self):
        closed = math.ceil(self.edge / self.gop - 1e-9) - 1  # the newest segment is open
        spans = segments(0, closed, length=self.gop)
        burst = self.burst
        if self.meter is not None:
            self.meter.add(self.case.clock.now, self.edge)
            burst = self.meter.burst_s
        self.case.engine.buffer(
            self.sid,
            spans,
            live_edge=self.edge,
            open_seq=closed,
            burst=burst,
            hls=self.hls,
            breaks=self.reported,
            restarts=self.restarts,
            steered=self.steered,
            ad_break=self.ad_break,
            prefetching=self.prefetching,
            piece=self.piece,
        )

    def ready(self, backlog_after_start=True):
        """`backlog_after_start`: the session starts at the oldest segment and the rest of
        `edge` lands after it, as drift (see `LiveSessionCase.ready`); else all of it is there
        at ready."""
        burst = self.burst if self.meter is None else self.meter.burst_s
        case = self.case
        if backlog_after_start and case.ready_at_oldest(
            self.sid, 0, 0.0, self.edge, burst, self.hls
        ):
            self.push()  # the rest lands after the start
        else:
            self.case.engine.sessionReady.emit(self.sid)
        self.sync()
        return self

    def sync(self):
        """A new pipeline play opens at once (and is paused again if it should be)."""
        playback = self.case.playback
        if len(playback.plays) > self.plays_seen:
            self.plays_seen = len(playback.plays)
            if playback.plays[-1][1] is PlayKind.LIVE_PIPELINE:
                self.position, self.media = self.case.live.position(), 0.0
                self.stamp = self.pending_jump = 0.0
                self.clock_lost = False
                self.stamp_offset = self.lead  # VLC's clock may start ahead of its picture
                if self.open_s > 0:
                    self.opening_until = self.case.clock.now + self.open_s
                    return
                playback.set_state(PlaybackState.PLAYING)
        if self.opening_until is not None and self.case.clock.now >= self.opening_until - 1e-9:
            self.opening_until = None
            playback.set_state(PlaybackState.PLAYING)

    def run(self, seconds):
        case, playback = self.case, self.case.playback
        for _ in range(round(seconds / self.DT)):
            case.clock.now = now = round(case.clock.now + self.DT, 6)
            if now >= self.next_arrival - 1e-9:
                if self.position is not None and not self.stalled:
                    self.before.append(self.edge - self.position)
                while now >= self.next_arrival - 1e-9:
                    if not self.stalled:
                        self.edge += self.chunk if self.sizes is None else next(self.sizes)
                    self.nominal += self.chunk if self.gaps is None else next(self.gaps)
                    self.next_arrival = self.nominal + self.rng.uniform(-self.jitter, self.jitter)
                if not self.stalled:
                    self.push()
            self.sync()
            if (
                self.position is not None
                and playback.current in (PlaybackState.PLAYING, PlaybackState.BUFFERING)
                and not playback.held  # held at the edge (2.8.8): VLC paused
            ):
                rate = (playback.rates or [1.0])[-1]
                wanted = rate * self.DT * (self.speed_1x if rate == 1.0 else self.speed)
                if (self.crawl and rate != 1.0) or self.crawl_1x:
                    every, media = self.CRAWL
                    self.crawled += self.DT
                    wanted = 0.0
                    if self.crawled >= every - 1e-9:
                        self.crawled -= every
                        wanted = media
                if self.dry and self.edge - self.position > 1e-6:  # data again: restart
                    self.dry, self.frozen_until = False, now + self.recover
                    self.recoveries += 1
                if now < self.frozen_until:
                    wanted = 0.0
                advance = max(0.0, min(wanted, self.edge - self.position))
                state = PlaybackState.PLAYING
                if advance < wanted - 1e-9:
                    state = self.starved
                    self.starved_s += self.DT
                    self.dry = True
                if state is not playback.current:
                    playback.set_state(state)
                if self.position < self.jump_at <= self.position + advance:
                    self.pending_jump += self.jump_by  # the next stamp VLC reads carries it
                    if self.media_step:  # and its place on the timeline, which kept it
                        self.position += self.jump_by
                self.position += advance
                self.media += advance
                stamp = self.media
                if self.pcr > 0:
                    k = math.floor(self.media / self.pcr + 1e-9)
                    while k > 0 and self.missing is not None and self.missing(k):
                        k -= 1
                    stamp = max(self.stamp, k * self.pcr)
                if stamp != self.stamp and self.pending_jump:
                    self.stamp_offset += self.pending_jump
                    self.pending_jump = 0.0
                self.stamp = stamp
                playback.ms = 0 if self.clock_lost else round((stamp + self.stamp_offset) * 1000)
            if now >= self.next_tick - 1e-9:
                self.next_tick += 0.25
                case.live._tick()
                self.sync()
        return self


def reversals(rates):
    """How often the rate turns around (up after down, or down after up)."""
    rates = [1.0] + list(rates)
    return sum(1 for a, b, c in zip(rates, rates[1:], rates[2:]) if (b - a) * (c - b) < 0)


def changes(rates):
    """Rate changes between 1x and another rate (2.1: a nudge ramps in steps, counted once
    each way)."""
    rates = [1.0] + list(rates)
    return sum(1 for a, b in zip(rates, rates[1:]) if (a == 1.0) != (b == 1.0))


class LiveSessionCase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.live = self.make()

    def make(self, **kwargs):
        """A LiveSession on fresh fakes: an earlier one stays wired only to its own."""
        self.engine = FakeEngine()
        self.playback = FakePlayback()
        kwargs.setdefault("tick_ms", 3_600_000)  # ticks are driven by the test
        kwargs.setdefault("clock", self.clock)
        live = LiveSession(self.engine, self.playback, **kwargs)
        self.modes, self.notices, self.failures = [], [], []
        self.releases, self.timelines, self.retries = [], [], []
        live.retrying.connect(self.retries.append)
        live.modeChanged.connect(self.modes.append)
        live.notice.connect(self.notices.append)
        live.failed.connect(self.failures.append)
        live.released.connect(lambda: self.releases.append(True))
        live.released.connect(lambda: self.engine.events.append(("released",)))
        live.timelineChanged.connect(self.timelines.append)
        self.addCleanup(self.engine.answer)  # runs after live.stop (cleanups are LIFO)
        self.addCleanup(live.stop)
        return live

    def patch(self, name, value):
        self.enterContext(mock.patch.object(live_session, name, value))

    def patch_revive(self, waits, healthy=None):
        """The revive's waits (`services.revive.REVIVE_S`), and what playing well takes."""
        self.enterContext(mock.patch.object(revive, "REVIVE_S", tuple(waits)))
        if healthy is not None:
            self.enterContext(mock.patch.object(revive, "HEALTHY_S", healthy))

    # ---- helpers ----------------------------------------------------------------------
    def start(
        self, latency="normal", disk=False, max_bytes=128 * MiB, channel=None, one_stream=None
    ):
        extra = {} if channel is None else {"channel": channel}
        if one_stream is not None:
            extra["one_stream"] = one_stream
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency=latency,
            user_agent="QiTV-Test",
            disk=disk,
            max_bytes=max_bytes,
            **extra,
        )
        return self.engine.last_sid if self.engine.opened else None

    def ready(
        self,
        spans,
        *,
        live_edge=None,
        open_seq=None,
        burst=0.0,
        latency="normal",
        backlog_after_start=True,
        channel=None,
    ):
        """Start, and get ready with `spans` buffered (and an open segment after them).

        `backlog_after_start` (the start most tests assume: they test stay-live from a lag,
        not the start): the session starts at the oldest segment, and the rest lands after
        it as drift (a reconnect's backlog, say), not as part of the start's landing. Ready
        comes with only that segment buffered, as far back as the target (since 2.1 a tune
        starts at the target), and the rest follows. Without it, or when the oldest segment
        cannot be that far back, all of it is buffered at ready and the start policy picks."""
        sid = self.start(latency=latency, channel=channel)
        first = (spans[0].seq, spans[0].start) if spans else (open_seq, 0.0)
        limit = live_edge if live_edge is not None else (spans[-1].end if spans else 0.0)
        early = backlog_after_start and first[0] is not None
        if early and self.ready_at_oldest(sid, *first, limit, burst):
            self.engine.buffer(sid, spans, live_edge=live_edge, open_seq=open_seq, burst=burst)
            return sid
        self.engine.buffer(sid, spans, live_edge=live_edge, open_seq=open_seq, burst=burst)
        self.engine.sessionReady.emit(sid)
        return sid

    def ready_at_oldest(self, sid, seq, start, limit, burst=0.0, hls=False):
        """Get ready with only segment `seq` (from `start`) buffered, as far behind the live
        edge as the target: the session starts there. False (nothing sent) when that edge
        would be past `limit`, the edge the test buffers next."""
        live = self.live
        target = live._target({"burst_s": burst})
        edge = start + target + burst / 2 - live._open_s  # the mean lag once VLC plays it
        if edge > limit + 1e-9:
            return False
        self.engine.buffer(sid, [], open_seq=seq, live_edge=edge, end=start, burst=burst, hls=hls)
        self.engine.sessionReady.emit(sid)
        # What lands next is drift: the start's re-landing window (a backlog step within
        # 10 s of it is part of the landing, within 5 s re-picks the start) is over.
        live._reland_until = live._repick_until = -math.inf
        return True

    def stream(self, sid, seq):
        return (self.engine.stream_url(sid, seq), PlayKind.LIVE_PIPELINE, "normal")

    def step(self, seconds, media=None):
        """Let `seconds` of wall time pass while VLC advances by `media` (default: as much)."""
        self.clock.now += seconds
        self.playback.ms += round((seconds if media is None else media) * 1000)
        self.live._tick()

    def wait_until(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                self.fail("timed out")
            pause(10)

    def active_timers(self):
        return [timer for timer in self.live.findChildren(QTimer) if timer.isActive()]

    def assert_falls_back(self, sid, notice, plays_before):
        """Closed, nothing direct until the close is confirmed, then direct play."""
        self.assertIn(sid, self.engine.closed)
        self.assertEqual(len(self.playback.plays), plays_before)
        self.assertNotIn("direct", self.modes)
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.assertEqual(self.notices[-1], notice)
        self.assertEqual(self.modes[-1], "direct")
        self.assertFalse(self.live.is_pipeline())


class KeptTests(LiveSessionCase):
    """2.6: leaving a channel parks its buffer; coming back resumes where it was."""

    def setUp(self):
        super().setUp()
        self.live._wall = lambda: 20_000.0  # the time of day the parts are placed against

    def resume(self, kept, disk=False, **kwargs):
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=disk,
            max_bytes=128 * MiB,
            channel="k1",
            kept=kept,
            **kwargs,
        )

    @staticmethod
    def seq_of(play):
        return int(play[0].rsplit("/", 1)[1].split(".")[0])

    def test_park_remembers_a_paused_position(self):
        sid = self.ready(segments(0, 30), channel="k1")
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        kept = self.live.park()
        self.assertEqual(self.engine.parks, [sid])
        self.assertNotIn(sid, self.engine.closed)
        self.assertEqual((kept.sid, kept.channel, kept.disk), (sid, "k1", False))
        self.assertTrue(kept.where.paused)
        self.assertAlmostEqual(kept.where.position, 20.0, delta=2.0)
        self.assertEqual(self.releases, [])
        self.engine.sessionParked.emit(sid)
        self.assertEqual(self.releases, [True])

    def test_live_when_parked_is_live(self):
        self.ready(segments(0, 30), channel="k1")
        self.playback.set_state(PlaybackState.PLAYING)
        kept = self.live.park()
        self.assertEqual(kept.where, Where(None, False))

    def test_without_a_channel_key_it_stops(self):
        sid = self.ready(segments(0, 30))
        self.assertIsNone(self.live.park())
        self.assertIn(sid, self.engine.closed)
        self.assertEqual(self.engine.parks, [])

    def back_offers(self):
        offers = []
        self.live.backOffered.connect(lambda t, wall: offers.append((t, wall)))
        return offers

    def come_back(self, kept, parts=((0, 0.0, 1_000.0), (30, 60.0, 19_000.0))):
        """Take `kept` back: the new run (30 s after 60 s kept) comes, and it plays live."""
        self.engine.buffer("k", segments(0, 30), parts=[list(parts[0])])
        self.resume(kept)
        self.engine.buffer("k", segments(0, 45), parts=[list(p) for p in parts])
        self.engine.sessionResumed.emit("k")
        self.step(2.0)
        self.playback.set_state(PlaybackState.PLAYING)

    def test_coming_back_plays_live_and_offers_where_it_was(self):
        # The owner's choice (2.6): live first, and where it was a click away.
        offers = self.back_offers()
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(20.0, True)))
        self.assertEqual(self.engine.opened, [])
        self.assertEqual([r[0] for r in self.engine.resumes], ["k"])
        self.assertEqual(self.playback.plays, [])  # it waits for the new run: live
        self.engine.buffer("k", segments(0, 45), parts=[[0, 0.0, 1_000.0], [30, 60.0, 19_000.0]])
        self.engine.sessionResumed.emit("k")
        self.step(2.0)
        self.assertGreaterEqual(self.seq_of(self.playback.plays[-1]), 30)
        self.assertEqual(offers, [(20.0, 1_020.0)])  # 20 s into the part kept from 1,000

    def test_going_back_plays_from_where_it_was(self):
        self.come_back(KeptRing("k", "k1", False, Where(20.0, True)))
        self.live.go_back_to(20.0)
        self.assertEqual(self.playback.plays[-1], self.stream("k", 10))
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertNotEqual(self.playback.paused[-1:], [True])  # it plays on from there

    def test_nothing_is_offered_when_it_was_live(self):
        offers = self.back_offers()
        self.come_back(KeptRing("k", "k1", False, Where(None, False)))
        self.assertEqual(offers, [])

    def test_resume_live_starts_on_the_newest_part(self):
        self.engine.buffer("k", segments(0, 10), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(None, False)))
        self.assertEqual(self.playback.plays, [])
        # The new run: two segments after the gap, shorter than the target and a GOP.
        parts = [[0, 0.0, 1_000.0], [10, 20.0, 9_000.0]]
        self.engine.buffer("k", segments(0, 12), parts=parts)
        self.engine.sessionResumed.emit("k")
        self.step(2.0)
        self.assertTrue(self.playback.plays)
        self.assertGreaterEqual(self.seq_of(self.playback.plays[-1]), 10)

    def test_go_live_takes_only_the_newest_part(self):
        parts = [[0, 0.0, 1_000.0], [10, 20.0, 9_000.0]]
        self.engine.buffer("k", segments(0, 12), parts=parts)
        self.resume(KeptRing("k", "k1", False, Where(5.0, True)))
        self.engine.sessionResumed.emit("k")
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.go_live()
        self.assertGreaterEqual(self.seq_of(self.playback.plays[-1]), 10)

    def test_a_seek_near_an_older_parts_end_is_no_go_live(self):
        parts = [[0, 0.0, 1_000.0], [10, 20.0, 9_000.0]]
        self.engine.buffer("k", segments(0, 12), parts=parts)
        self.resume(KeptRing("k", "k1", False, Where(5.0, False)))
        self.engine.sessionResumed.emit("k")
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(19.0)
        self.assertEqual(self.playback.plays[-1], self.stream("k", 9))

    def test_a_failed_resume_plays_what_was_kept_from_where_it_was(self):
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(20.0, True)))
        self.engine.sessionFailed.emit("k", "http", "The channel refused the stream.")
        self.assertEqual(self.notices[-1], KEPT_ONLY)
        self.assertEqual(self.playback.plays[-1], self.stream("k", 10))  # no live: where it was
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused[-1], True)  # as it was left
        self.assertNotIn("k", self.engine.closed)
        self.assertEqual(self.modes, ["pipeline"])
        self.live.go_live()
        self.assertEqual(len(self.engine.resumes), 2)  # Go live tries the channel again

    def test_a_failed_live_resume_plays_what_was_kept(self):
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(None, False)))
        self.engine.sessionFailed.emit("k", "network", "The channel did not answer.")
        self.assertEqual(self.notices[-1], KEPT_ONLY)
        self.assertTrue(self.playback.plays)
        self.assertEqual(self.playback.plays[-1][1], PlayKind.LIVE_PIPELINE)

    def test_why_what_was_kept_plays_is_logged(self):  # 2.8.2: the notice's reason, logged
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(None, False)))
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.engine.sessionFailed.emit(
                "k", "network", "The channel's server refused the connection."
            )
        self.assertIn(
            "INFO:services.live.live_session:What was kept plays on: its channel did not open"
            " again (network: The channel's server refused the connection).",
            logs.output,
        )

    def test_why_what_was_kept_plays_after_the_wait_is_logged(self):  # 2.8.2
        self.slow()
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.resume(KeptRing("k", "k1", False, Where(20.0, True)))
            self.wait_until(lambda: self.notices)
        self.assertIn(
            "INFO:services.live.live_session:What was kept plays on: the channel did not answer"
            " within 0 s.",
            logs.output,
        )

    def slow(self):
        """A LiveSession whose ready wait ends at once, and is extended while bytes flow."""
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=60_000)
        self.live._wall = lambda: 20_000.0

    def new_run(self):
        self.engine.buffer("k", segments(0, 45), parts=[[0, 0.0, 1_000.0], [30, 60.0, 19_000.0]])
        self.engine.sessionResumed.emit("k")
        self.step(2.0)

    def test_a_channel_slow_to_come_back_waits_as_a_tune_does(self):
        # Final review I1: bytes flow but no segment yet: "Still loading…" as at a tune's
        # start, then live, not "can't open" and what was kept.
        self.slow()
        offers = self.back_offers()
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(20.0, True)))
        self.engine.receive("k", 188 * 20)
        self.wait_until(lambda: self.notices)
        self.assertEqual(self.notices, [LOADING])
        self.assertEqual(self.playback.plays, [])
        self.new_run()
        self.assertGreaterEqual(self.seq_of(self.playback.plays[-1]), 30)
        self.assertEqual(offers, [(20.0, 1_020.0)])
        self.assertEqual(self.notices, [LOADING])

    def test_a_channel_back_after_the_wait_plays_live(self):
        # Final review I1: the new run that comes after "can't open" plays live, where the
        # user was a click away, as it would have in time.
        self.slow()
        offers = self.back_offers()
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(20.0, True)))
        self.wait_until(lambda: self.notices)
        self.assertEqual(self.notices, [KEPT_ONLY])
        self.assertEqual(self.playback.plays[-1], self.stream("k", 10))  # where it was
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True])
        self.new_run()
        self.assertGreaterEqual(self.seq_of(self.playback.plays[-1]), 30)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True])  # not paused again
        self.step(0.25)
        self.assertFalse(self.timelines[-1]["paused"])
        self.assertEqual(offers, [(20.0, 1_020.0)])

    def test_a_late_channel_leaves_a_user_who_moved_where_they_are(self):
        self.slow()
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(20.0, True)))
        self.wait_until(lambda: self.notices)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()  # plays on from where it was
        plays = len(self.playback.plays)
        self.new_run()
        self.assertEqual(len(self.playback.plays), plays)

    def test_go_live_before_the_channel_came_back_waits_for_its_new_run(self):
        # 2.8 (review of 2.6): played from where it was before the new run came (Resume),
        # Go live picked within the old run, at its stale edge.
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(20.0, True)))
        self.live.go_back_to(20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        plays = len(self.playback.plays)
        self.live.go_live()
        self.assertEqual(len(self.playback.plays), plays)  # nothing within the old run
        self.new_run()
        self.assertGreaterEqual(self.seq_of(self.playback.plays[-1]), 30)

    def test_a_helper_death_after_taking_back_reopens_a_fresh_session(self):
        # 2.8 (review of 2.6): the reopen is no kept buffer's: a disk failure then goes on in
        # memory as any session's does, not "playing what was kept".
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", True, Where(None, False)), disk=True)
        self.new_run()
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit("k", "internal", "The live buffer stopped unexpectedly.")
        self.engine.buffer("k", segments(0, 10))  # the session reopened afresh
        self.engine.sessionReady.emit("k")
        self.engine.sessionFailed.emit("k", "disk", "The disk buffer failed.")
        self.assertEqual(self.notices[-1], DISK)

    def test_the_end_of_what_was_kept_says_so(self):
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(50.0, False)))
        self.engine.sessionFailed.emit("k", "http", "The channel refused the stream.")
        self.playback.set_state(PlaybackState.PLAYING)
        plays = len(self.playback.plays)
        self.playback.ended.emit()
        self.assertEqual(self.notices[-1], KEPT_END)
        self.assertEqual(len(self.playback.plays), plays)

    def test_a_kept_ring_still_being_taken_back_is_resumed(self):
        # Review B I2: its spans are on their way.
        self.engine.adopting.add("k")
        self.resume(KeptRing("k", "k1", True, Where(20.0, True)), disk=True)
        self.assertEqual([r[0] for r in self.engine.resumes], ["k"])
        self.assertEqual(self.engine.opened, [])

    def test_a_kept_ring_that_is_gone_starts_afresh(self):
        self.resume(KeptRing("gone", "k1", False, Where(20.0, True)))
        self.assertIn("gone", self.engine.closed)
        self.assertEqual(len(self.engine.opened), 1)
        self.assertEqual(self.engine.resumes, [])

    def test_leaving_while_taking_back_from_live_keeps_it(self):
        # Review I1: a double scroll leaves before the new run's first segment came.
        self.engine.buffer("k", segments(0, 10), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(None, False)))
        kept = self.live.park()
        self.assertEqual(kept, KeptRing("k", "k1", False, Where(None, False)))
        self.assertEqual(self.engine.parks, ["k"])
        self.assertNotIn("k", self.engine.closed)

    def test_a_taken_back_buffer_keeps_its_own_kind(self):
        # Review I3: a memory buffer taken back by a disk tune parks as memory.
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", False, Where(20.0, True)), disk=True)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertFalse(self.live.park().disk)

    def test_a_disk_failure_after_taking_back_then_go_live(self):
        # Review C1: what was kept plays on and says why; Go live tries the channel again,
        # and after a second disk failure starts it afresh (the helper's own memory fallback).
        self.engine.buffer("k", segments(0, 30), parts=[[0, 0.0, 1_000.0]])
        self.resume(KeptRing("k", "k1", True, Where(20.0, False)), disk=True)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionResumed.emit("k")
        self.engine.sessionFailed.emit("k", "disk", "The disk buffer failed.")
        self.assertEqual(self.notices[-1], KEPT_DISK)
        self.live.go_live()
        self.assertEqual(len(self.engine.resumes), 2)
        self.engine.sessionFailed.emit("k", "disk", "The disk buffer failed.")
        self.live.go_live()
        self.assertIn("k", self.engine.closed)
        self.engine.answer()
        self.assertEqual(len(self.engine.opened), 1)  # a fresh session for the channel

    def test_a_provider_drop_after_taking_back_keeps_the_history(self):
        # Review I6: a final failure at the live edge plays the channel directly, as before,
        # but hours of kept history are not thrown away with the session.
        kept_aside = []
        self.live.set_keeper(kept_aside.append)
        parts = [[0, 0.0, 1_000.0], [10, 20.0, 9_000.0]]
        self.engine.buffer("k", segments(0, 30), parts=parts)
        self.resume(KeptRing("k", "k1", False, Where(None, False)))
        self.engine.sessionResumed.emit("k")
        self.step(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit("k", "network", "The channel stopped answering.")
        self.assertEqual(self.engine.parks, ["k"])
        self.assertNotIn("k", self.engine.closed)
        self.assertEqual([(r.sid, r.channel) for r in kept_aside], [("k", "k1")])
        self.engine.sessionParked.emit("k")
        self.assertEqual(self.playback.plays[-1], DIRECT)

    def stopping_when_the_recording_ends(self):
        """As SessionManager does for a recording in the background (Stage C review I2)."""
        self.live.recordingChanged.connect(lambda recording: recording or self.live.stop())

    def test_a_recording_names_its_file_while_it_records(self):  # 2.9.7: its end, at quit
        self.ready([], open_seq=4, live_edge=3.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertIsNone(self.live.recording_path())
        self.assertTrue(self.live.start_recording("/Movies/QiTV/One.ts"))
        self.assertEqual(self.live.recording_path(), "/Movies/QiTV/One.ts")
        self.live.stop_recording()
        self.assertIsNone(self.live.recording_path())

    def test_a_stop_at_the_recordings_end_in_a_fall_back_plays_nothing(self):
        sid = self.ready([], open_seq=4, live_edge=3.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertTrue(self.live.start_recording("/Movies/QiTV/One.ts"))
        self.stopping_when_the_recording_ends()
        plays = len(self.playback.plays)
        self.engine.sessionFailed.emit(sid, "network", "x")  # a final failure at the edge
        self.engine.answer()
        self.assertNotIn(DIRECT, self.playback.plays[plays:])
        self.assertNotIn("direct", self.modes)

    def test_a_stop_at_the_recordings_end_in_a_refusal_reports_nothing(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertTrue(self.live.start_recording("/Movies/QiTV/One.ts"))
        self.stopping_when_the_recording_ends()
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
        self.engine.answer()
        self.assertEqual(self.failures, [])  # it was stopped, not refused
        self.assertFalse(self.live.is_pipeline())

    def test_a_recording_set_aside_pauses_and_comes_back_live_offering_where_it_was(self):
        offers = self.back_offers()
        self.ready(segments(0, 30), channel="k1")
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.set_aside()  # its channel was left while it records: it waits, paused
        self.assertEqual(self.playback.paused[-1], True)
        self.live.bring_back()
        self.assertGreaterEqual(self.seq_of(self.playback.plays[-1]), 25)  # live
        self.assertEqual(len(offers), 1)
        self.assertAlmostEqual(offers[0][0], 20.0, delta=2.0)

    def test_a_disk_buffer_is_labelled_and_where_the_user_was_noted(self):
        sid = self.start(disk=True, channel="k1")
        self.assertEqual(self.engine.labels, [(sid, {"channel": "k1"})])
        self.engine.buffer(sid, segments(0, 30))
        self.engine.sessionReady.emit(sid)
        self.step(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.live.park()
        [(noted, where)] = self.engine.wheres
        self.assertEqual(noted, sid)
        self.assertTrue(where["paused"])
        self.assertAlmostEqual(where["position"], 20.0, delta=2.0)

    def test_a_memory_buffer_is_not_labelled(self):
        self.start(disk=False, channel="k1")
        self.assertEqual(self.engine.labels, [])

    def test_the_timeline_says_how_far_behind_in_real_time(self):
        parts = [[0, 0.0, 1_000.0], [10, 20.0, 19_000.0]]
        self.engine.buffer("k", segments(0, 30), parts=parts)
        self.resume(KeptRing("k", "k1", False, Where(10.0, True)))
        self.engine.sessionResumed.emit("k")
        self.step(2.0)
        self.live.go_back_to(10.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live._emit_timeline()
        state = self.timelines[-1]
        self.assertEqual(state["parts"], parts)
        self.assertAlmostEqual(state["behind"], 20_000.0 - 1_010.0, delta=2.0)


class ResizeTests(LiveSessionCase):
    """2.2, the multiview: a tile's memory buffer grows with the focus and shrinks without."""

    def test_a_running_memory_buffer_is_resized_and_a_later_open_takes_the_size(self):
        sid = self.start(max_bytes=256 * MiB)
        self.live.resize(64 * MiB)
        self.assertEqual(self.engine.resizes, [(sid, 64 * MiB)])
        self.live.resize(0)  # never an empty buffer
        self.assertEqual(len(self.engine.resizes), 1)
        self.assertEqual(self.live._open_args["max_bytes"], 64 * MiB)

    def test_a_disk_buffer_keeps_the_users_size(self):
        self.start(disk=True, max_bytes=4096 * MiB)
        self.live.resize(64 * MiB)
        self.assertEqual(self.engine.resizes, [])
        self.assertEqual(self.live._open_args["max_bytes"], 4096 * MiB)

    def test_before_a_start_only_the_size_is_kept(self):
        self.live.resize(64 * MiB)
        self.assertEqual(self.engine.resizes, [])

    def test_a_smaller_buffer_waits_while_it_plays_behind_live(self):
        # A paused (or rewound) tile losing the focus keeps the minutes it plays
        # until it is back at live; a larger buffer comes at once.
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.live.resize(64 * MiB)
        self.step(0.25, media=0)
        self.assertEqual(self.engine.resizes, [])
        self.assertEqual(self.live._open_args["max_bytes"], 128 * MiB)  # a reopen's too
        self.live.go_live()
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.engine.resizes, [(sid, 64 * MiB)])
        self.live.toggle_pause()
        self.live.resize(256 * MiB)
        self.assertEqual(self.engine.resizes[-1], (sid, 256 * MiB))
        self.live.resize(32 * MiB)  # waits again, and a later larger one cancels it
        self.live.resize(256 * MiB)
        self.live.go_live()
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.engine.resizes[-1], (sid, 256 * MiB))


class BackgroundTests(LiveSessionCase):
    """2.2, the multiview: a tile without the focus plays at 1x; stay-live only goes live."""

    def test_a_rate_stay_live_set_goes_back_to_1x_and_it_holds_for_later_tunes(self):
        self.start()
        self.live._set_rate(1.03)  # a nudge under way
        self.live.set_background(True)
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.assertTrue(self.live._stay.background)
        self.start()  # a later tune of the tile: still without the focus
        self.assertTrue(self.live._stay.background)
        self.live.set_background(False)
        self.assertFalse(self.live._stay.background)

    def test_a_speed_the_user_chose_is_left_alone(self):
        self.start()
        self.live._stay.user_paused()
        self.live._set_rate(1.5)
        rates = len(self.playback.rates)
        self.live.set_background(True)
        self.assertEqual(len(self.playback.rates), rates)


class NoRewindReasonTests(LiveSessionCase):
    def test_a_channel_that_cannot_be_time_shifted_says_so(self):
        sid = self.start()
        self.engine.sessionFailed.emit(sid, "unsupported", "Not MPEG-TS.")
        self.engine.answer()
        self.assertEqual(self.modes[-1], "direct")
        self.assertEqual(self.live.no_rewind_reason, UNAVAILABLE)


class StartTests(LiveSessionCase):
    def test_a_channels_referrer_goes_with_its_direct_play_only(self):
        # 2.1: the M3U's http-referrer reaches the provider; the loopback stream needs none.
        for referrer in ("https://site.test/", None):
            with self.subTest(referrer=referrer):
                self.live = self.make(ready_timeout_ms=50)
                extra = {} if referrer is None else {"referrer": referrer}
                self.live.start(
                    URL,
                    headers={"User-Agent": "QiTV-Test"},
                    verify_ssl=True,
                    latency="normal",
                    user_agent="QiTV-Test",
                    disk=False,
                    max_bytes=128 * MiB,
                    **extra,
                )
                sid = self.engine.last_sid
                self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
                self.engine.sessionReady.emit(sid)
                self.engine.sessionFailed.emit(sid, "network", "x")  # at the edge: direct
                self.wait_until(lambda: sid in self.engine.closed)
                self.engine.answer()
                self.assertEqual(self.playback.plays[-1], DIRECT)
                self.assertEqual(self.playback.http[0], ("QiTV-Test", None))  # the loopback
                self.assertEqual(self.playback.http[-1], ("QiTV-Test", referrer))

    def test_a_disk_buffer_carries_its_memory_fallback_size(self):
        # The helper's disk-failure fallback follows timeshift_ram_mib, not 128 MiB.
        self.live.start(
            URL,
            headers={},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=True,
            max_bytes=2048 * MiB,
            ram_bytes=512 * MiB,
        )
        self.assertEqual(self.engine.opened[0][2]["ram_bytes"], 512 * MiB)

    def test_ready_plays_the_loopback_stream_through_the_pipeline(self):
        sid = self.start(disk=True, max_bytes=2048 * MiB)
        _, url, kwargs = self.engine.opened[0]
        self.assertEqual(url, URL)
        self.assertEqual(
            kwargs,
            {
                "headers": {"User-Agent": "QiTV-Test"},
                "verify_ssl": True,
                "disk": True,
                "max_bytes": 2048 * MiB,
                "live_delay": 6.0,
                "target": 2.5,  # 2.1: an HLS source starts far enough back for it
                "extra": 0.0,
            },
        )
        self.assertEqual(self.playback.plays, [])  # nothing plays before ready

        modes_at_open = []
        self.playback.stateChanged.connect(
            lambda state: modes_at_open.append(self.live.mode) if state == "opening" else None
        )
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)  # the first segment, still open
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(modes_at_open, ["pipeline"])  # set before the first play
        self.assertEqual(self.modes, ["pipeline"])
        self.assertTrue(self.live.is_pipeline())
        self.assertEqual(self.live.mode, "pipeline")
        self.assertEqual(self.live.position(), 0.0)
        self.assertEqual(self.notices, [])

    def test_it_names_what_the_helper_reads_for_the_statistics(self):
        # 2.3: raw TS, HLS, or HLS of fragmented MP4 (remuxed to TS); "" until it plays.
        self.assertEqual(self.live.source_kind(), "")
        sid = self.start()
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        snapshot = self.engine.snapshot(sid)
        for fields, kind in (
            ({"answered": True}, "ts"),
            ({"answered": True, "hls": True}, "hls"),
            ({"answered": True, "hls": True, "fmp4": True}, "fmp4"),
        ):
            self.engine._snapshots[sid] = {**snapshot, **fields}
            self.assertEqual(self.live.source_kind(), kind)

    def test_ready_bases_the_position_on_the_oldest_closed_segment(self):
        sid = self.ready(segments(7, 3, start=14.0), live_edge=20.5)
        self.assertEqual(self.playback.plays, [self.stream(sid, 7)])
        self.assertEqual(self.live.position(), 14.0)
        self.assertEqual(self.live.buffered_range(), (14.0, 20.5))

    def test_low_and_normal_start_at_their_targets_at_once(self):
        # 2.1 (before: the oldest segment under any latency but Stable).
        for latency, seq in (("low", 1), ("normal", 0)):
            with self.subTest(latency=latency):
                self.live = self.make()
                spans = segments(0, 1)
                sid = self.ready(
                    spans, live_edge=2.5, open_seq=1, latency=latency, backlog_after_start=False
                )
                url = self.engine.stream_url(sid, seq)  # 1 s and 3 s behind once playing
                self.assertEqual(self.playback.plays, [(url, PlayKind.LIVE_PIPELINE, latency)])

    def test_stable_waits_until_the_buffer_holds_its_target(self):
        sid = self.start(latency="stable")
        self.engine.buffer(sid, segments(0, 1), live_edge=2.5, open_seq=1)
        self.engine.sessionReady.emit(sid)
        self.assertEqual((self.playback.plays, self.modes), ([], []))
        for edge in (3.0, 3.5, 4.0, 4.5, 5.0):  # at real time
            self.clock.now += 0.5
            self.engine.buffer(sid, segments(0, 2), live_edge=edge, open_seq=2)
        self.assertEqual(self.playback.plays, [])  # 5.5 s once VLC opened: under 5.75
        self.clock.now += 0.5
        self.engine.buffer(sid, segments(0, 2), live_edge=5.5, open_seq=2)
        stable = (self.engine.stream_url(sid, 0), PlayKind.LIVE_PIPELINE, "stable")
        self.assertEqual(self.playback.plays, [stable])  # 6.0 s: on target
        self.assertEqual(self.modes, ["pipeline"])
        self.assertEqual(self.engine.closed, [])

    def test_stable_starts_at_its_target_when_the_buffer_holds_more(self):
        sid = self.ready(
            segments(0, 6), live_edge=12.0, burst=6.0, latency="stable", backlog_after_start=False
        )
        # A burst just landed: from 2.0 the mean lag is 7.5 s once playing, from 4.0 5.5 s.
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 1))

    def test_stables_wait_for_its_cushion_is_bounded_by_the_ready_timeout(self):
        self.live = self.make(ready_timeout_ms=50)
        sid = self.ready(segments(0, 1), live_edge=2.5, open_seq=1, latency="stable")
        self.assertEqual(self.playback.plays, [])
        self.wait_until(lambda: self.playback.plays)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 0))
        self.assertEqual(self.modes, ["pipeline"])
        self.assertEqual((self.engine.closed, self.notices), ([], []))

    def test_live_delay_follows_the_latency_setting(self):
        for latency, delay in (("low", 3.0), ("normal", 6.0), ("stable", 12.0)):
            with self.subTest(latency=latency):
                self.start(latency=latency)
                self.assertEqual(self.engine.opened[-1][2]["live_delay"], delay)
                self.live.stop()
                self.engine.answer()

    def test_opens_before_the_helper_says_hello(self):
        self.engine.up = False  # spawning: no hello yet, but no available(False) either
        sid = self.start()
        self.assertEqual([opened[0] for opened in self.engine.opened], [sid])
        self.assertEqual(self.playback.plays, [])
        self.engine.up = True
        self.engine.available.emit(True)
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(self.modes, ["pipeline"])

    def test_a_dead_engine_plays_directly_at_once(self):
        self.engine.lose()
        self.start(latency="low")
        self.assertEqual(self.engine.opened, [])
        self.assertEqual(self.playback.plays, [(URL, PlayKind.LIVE, "low")])
        self.assertEqual(self.notices, [UNAVAILABLE])
        self.assertEqual(self.modes, ["direct"])
        self.assertFalse(self.live.is_pipeline())

    def test_an_unsupported_source_falls_back_once_the_session_closed(self):
        sid = self.start()
        self.engine.sessionFailed.emit(sid, "unsupported", "This stream format isn't supported.")
        self.assert_falls_back(sid, UNAVAILABLE, 0)
        self.assertEqual(self.notices, [UNAVAILABLE])
        self.assertEqual(self.modes, ["direct"])

    def test_not_ready_in_time_falls_back(self):
        self.live = self.make(ready_timeout_ms=50)
        sid = self.start()
        self.wait_until(lambda: self.engine.closed)
        self.assert_falls_back(sid, UNAVAILABLE, 0)
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)  # too late
        self.assertEqual(len(self.playback.plays), 1)

    def test_a_source_that_sends_nothing_falls_back_at_the_ready_timeout(self):
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=60_000)
        sid = self.start()
        self.wait_until(lambda: self.engine.closed)  # not 60 s later
        self.assert_falls_back(sid, UNAVAILABLE, 0)
        self.assertEqual(self.notices, [UNAVAILABLE])

    def test_bytes_without_anything_playable_extend_the_wait_with_a_hint(self):
        """An on-demand restream starting up (2.0.1): bytes flow, no keyframe yet."""
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=60_000)
        sid = self.start()
        self.engine.receive(sid, 188 * 20)
        self.wait_until(lambda: self.notices)
        self.assertEqual(self.notices, [LOADING])
        self.assertEqual(self.engine.closed, [])  # still waiting
        self.assertEqual(self.playback.plays, [])
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(self.modes, ["pipeline"])
        self.assertEqual(self.notices, [LOADING])

    def test_the_extended_wait_is_bounded(self):
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=250)
        sid = self.start()
        self.engine.receive(sid, 188 * 20)
        self.wait_until(lambda: self.notices)
        self.assertEqual(self.engine.closed, [])
        self.wait_until(lambda: self.engine.closed)
        self.assert_falls_back(sid, UNAVAILABLE, 0)
        self.assertEqual(self.notices, [LOADING, UNAVAILABLE])

    def test_an_answer_without_bytes_yet_extends_the_wait_with_a_hint(self):
        """An on-demand restream answers at once and starts its body seconds later (2.1, a
        raw-TS channel VLC played at once right after the fallback)."""
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=60_000)
        sid = self.start()
        self.engine.answered(sid)
        self.wait_until(lambda: self.notices)
        self.assertEqual(self.notices, [LOADING])
        self.assertEqual(self.engine.closed, [])  # still waiting
        self.engine.receive(sid, 188 * 20)
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(self.notices, [LOADING])

    def test_an_answer_alone_is_waited_for_a_bounded_time(self):
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=250)
        sid = self.start()
        self.engine.answered(sid)
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.wait_until(lambda: self.engine.closed)
        self.assert_falls_back(sid, UNAVAILABLE, 0)
        self.assertEqual(self.notices, [LOADING, UNAVAILABLE])
        self.assertTrue(any("answered but sent nothing" in line for line in logs.output))

    def test_an_hls_playlist_that_answered_without_segment_bytes_waits_only_the_timeout(self):
        """The longer wait is raw TS's (cold restreams): an HLS channel gets it only once
        segment bytes flow, as 2.0.1's not-playable-yet rule."""
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=60_000)
        sid = self.start()
        self.engine.answered(sid, hls=True)
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.wait_until(lambda: self.engine.closed)  # not 60 s later
        self.assert_falls_back(sid, UNAVAILABLE, 0)
        self.assertEqual(self.notices, [UNAVAILABLE])
        self.assertTrue(any("no segment" in line for line in logs.output), logs.output)
        # Once segment bytes flow, an HLS channel waits as before.
        self.engine.answer()
        sid = self.start()
        self.engine.answered(sid, hls=True)
        self.engine.receive(sid, 188 * 20)
        self.wait_until(lambda: self.notices[-1] == LOADING)
        self.assertNotIn(sid, self.engine.closed)

    def test_a_fallback_before_ready_says_why_in_the_log(self):
        cases = (
            ("nothing", None, "did not answer"),
            ("bytes", lambda sid: self.engine.receive(sid, 188 * 20), "nothing playable"),
            ("failure", lambda sid: self.engine.sessionFailed.emit(sid, "http", "x"), "(http)"),
        )
        for name, step, reason in cases:
            with self.subTest(name):
                self.live = self.make(ready_timeout_ms=50, ready_max_ms=150)
                with self.assertLogs("services.live.live_session", "INFO") as logs:
                    sid = self.start()
                    if step is not None:
                        step(sid)
                    self.wait_until(lambda sid=sid: sid in self.engine.closed)
                self.engine.answer()
                lines = [line for line in logs.output if "directly" in line]
                self.assertEqual(len(lines), 1, logs.output)
                self.assertIn(reason, lines[0])
                self.assertNotIn("://", lines[0])

    def test_the_next_channel_waits_only_the_ready_timeout_again(self):
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=250)
        sid = self.start()
        self.engine.receive(sid, 188 * 20)
        self.wait_until(lambda: self.engine.closed)
        self.engine.answer()
        started = time.monotonic()
        sid = self.start()  # the next channel sends nothing
        self.wait_until(lambda: sid in self.engine.closed)
        self.assertLess(time.monotonic() - started, 0.24)  # not the extended 0.25 s
        self.assertEqual(self.notices[-1], UNAVAILABLE)

    def test_a_fallback_plays_directly_after_the_close_cap(self):
        self.patch("_CLOSE_CAP_MS", 50)
        sid = self.start()
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.engine.sessionFailed.emit(sid, "network", "The stream could not be reached.")
            self.assertEqual(self.playback.plays, [])
            self.wait_until(lambda: self.playback.plays)
        self.assertEqual(self.playback.plays, [DIRECT])
        self.assertEqual(self.notices, [UNAVAILABLE])
        self.engine.answer()  # a late confirmation changes nothing
        self.assertEqual(len(self.playback.plays), 1)

    def test_a_disk_failure_before_ready_keeps_waiting(self):
        sid = self.start(disk=True)
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.assertEqual(self.notices, [DISK])
        self.assertEqual(self.playback.plays, [])
        self.assertEqual(self.engine.closed, [])
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(self.modes, ["pipeline"])

    def test_a_late_ready_after_stop_is_ignored(self):
        sid = self.start()
        self.live.stop()
        self.assertEqual(self.engine.closed, [sid])
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [])
        self.assertEqual(self.modes, [])

    def test_zapping_waits_for_the_old_session_to_close(self):
        first = self.start()
        self.start()
        self.assertEqual(self.engine.closed, [first])
        self.assertEqual(len(self.engine.opened), 1)  # the new one opens after the close
        self.engine.buffer(first, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(first)
        self.engine.sessionFailed.emit(first, "network", "The stream could not be reached.")
        self.assertEqual(self.playback.plays, [])
        self.assertEqual(self.releases, [])
        self.engine.answer()
        second = self.engine.last_sid
        self.assertEqual(self.engine.events, [("open", first), ("released",), ("open", second)])
        self.engine.buffer(second, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(second)
        self.assertEqual(self.playback.plays, [self.stream(second, 0)])

    def test_zapping_opens_after_the_close_cap(self):
        self.patch("_CLOSE_CAP_MS", 50)
        self.start()
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.start()
            self.wait_until(lambda: len(self.engine.opened) == 2)
        self.assertEqual(self.engine.events[1:], [("released",), ("open", "s2")])

    def test_start_resets_the_position(self):
        self.ready(segments(5, 3, start=10.0), live_edge=16.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.live.stop()
        self.engine.answer()
        self.start()
        self.assertEqual(self.live.position(), 0.0)


class StartPolicyTests(LiveSessionCase):
    """2.1: a tune starts where Go live would land (the start nearest the target from
    above), once the backlog a source sends at connect has landed, never from the oldest
    backlog when a start nearer the target exists."""

    def setUp(self):
        super().setUp()
        # What the session tells stay-live about each start (its lag above the target); the
        # real method runs.
        real = StayLive.landed
        spy = mock.patch.object(StayLive, "landed", autospec=True, side_effect=real)
        self.landed = self.enterContext(spy)

    def test_the_start_is_the_one_go_live_would_pick(self):
        # Once VLC opened them (0.5 s): 19, 12, 5 and 2.4 s behind, the last one 0.1 s
        # short of the 2.5 s target, which counts as at it.
        spans = [Span(0, 1.5, 8.5, False), Span(1, 8.5, 15.5, False), Span(2, 15.5, 18.1, False)]
        sid = self.ready(spans, live_edge=20.0, open_seq=3, backlog_after_start=False)
        self.assertEqual(self.playback.plays, [self.stream(sid, 3)])
        self.assertEqual(self.live.position(), 18.1)
        self.assertAlmostEqual(self.landed.call_args.args[1], -0.1)

    def test_never_the_oldest_backlog_when_a_start_nearer_the_target_exists(self):
        sid = self.ready(
            [Span(0, 1.5, 11.5, False)], live_edge=20.0, open_seq=1, backlog_after_start=False
        )
        self.assertEqual(self.playback.plays, [self.stream(sid, 1)])
        self.assertAlmostEqual(self.landed.call_args.args[1], 9.0 - 2.5)

    def test_a_backlog_that_lands_in_pieces_is_waited_for(self):
        """The 1-stream raw-TS provider: ~20 s at connect, two keyframe intervals of 10 s,
        once a second apart (measured), then real time."""
        sid = self.start()
        self.engine.buffer(sid, [], open_seq=0, live_edge=0.0)  # the first keyframe
        self.engine.sessionReady.emit(sid)
        self.clock.now += 0.1
        self.engine.buffer(sid, segments(0, 1, length=10.0), live_edge=10.0)
        for _ in range(3):  # the first 10 s alone: a start 10.5 s behind, not yet
            self.step(0.25)
        self.clock.now += 0.2
        self.engine.buffer(sid, segments(0, 2, length=10.0), live_edge=20.0)
        self.assertEqual(self.playback.plays, [])
        for _ in range(4):
            self.step(0.25)
        # Held at most a second and a half: from the newest keyframe at or above the target.
        self.assertEqual(self.playback.plays, [self.stream(sid, 1)])
        self.assertAlmostEqual(self.landed.call_args.args[1], 10.5 - 2.5)

    def test_a_backlog_that_landed_is_started_from_at_once(self):
        sid = self.start()
        self.engine.buffer(sid, [], open_seq=0, live_edge=0.0)  # the first keyframe
        self.engine.sessionReady.emit(sid)
        self.clock.now += 0.1
        self.engine.buffer(sid, segments(0, 2, length=10.0), live_edge=20.0, open_seq=2)
        self.step(0.5)  # then about real time
        self.engine.buffer(sid, segments(0, 2, length=10.0), live_edge=20.6, open_seq=2)
        self.step(0.25)
        self.assertEqual(self.playback.plays, [])
        self.step(0.25)  # 0.6 s more in the last second: it landed
        self.assertEqual(self.playback.plays, [self.stream(sid, 1)])  # 1.1 s from 20.0: short

    def test_a_backlog_the_helper_held_till_it_settled_is_started_from_at_once(self):
        # 2.8.11: the helper held the tune's bytes until their arrival settled (a second at
        # about real time after the backlog): they land at once, and that is their landing.
        sid = self.start()
        self.engine.receive(sid, 188 * 20)  # its bytes held: nothing in the buffer yet
        self.clock.now += 1.6
        self.engine.buffer(
            sid, segments(0, 2, length=10.0), live_edge=20.6, open_seq=2, settled=1.6
        )
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 1)])

    def test_a_tune_held_till_it_settled_counts_that_as_its_steady_wait(self):
        sid = self.start()
        self.engine.receive(sid, 188 * 20)
        self.clock.now += 1.0
        self.engine.buffer(sid, [], open_seq=0, live_edge=1.4, settled=1.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])  # from the oldest

    def test_a_tune_the_helper_let_go_unsettled_waits_for_its_own_landing(self):
        sid = self.start()
        self.engine.buffer(sid, [], open_seq=0, live_edge=0.0, settled=0.0)
        self.engine.sessionReady.emit(sid)
        self.clock.now += 0.1
        self.engine.buffer(
            sid, segments(0, 2, length=10.0), live_edge=20.0, open_seq=2, settled=0.0
        )
        self.step(0.25)
        self.assertEqual(self.playback.plays, [])

    def test_a_steady_source_with_nothing_far_enough_back_starts_within_a_second(self):
        sid = self.start()
        self.engine.buffer(sid, [], open_seq=0, live_edge=0.4)
        self.engine.sessionReady.emit(sid)
        self.step(0.75)
        self.assertEqual(self.playback.plays, [])
        self.step(0.25)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])  # from the oldest
        self.assertLess(self.landed.call_args.args[1], 0)  # short of the target
        self.assertEqual(self.notices, [])

    def test_a_prefetch_source_plays_without_waiting_for_a_backlog(self):
        # A live site's playlist read at its prefetch pieces (`prefetching`): the backlog the
        # start fetched has landed before them (`caught_up`), and what follows comes as it is
        # made, no burst at a time. A start within the band plays at once, whatever the
        # playlist lists still to come (`backlog_s`: the prefetch pieces' lengths); with
        # nothing far enough back it plays within a second, as a steady source. HLS without
        # them waits for a start far enough back, and says so.
        streaming = {"burst": 0.0, "hls": True, "caught_up": True, "backlog": 8.3}
        sid = self.start(latency="normal")
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.6, prefetching=True, **streaming)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])  # 3.1 s behind: in band
        for prefetching in (True, None):
            with self.subTest(prefetching=prefetching):
                self.live = self.make()
                self.notices.clear()
                sid = self.start(latency="normal")
                self.engine.buffer(
                    sid, [], open_seq=0, live_edge=1.2, prefetching=prefetching, **streaming
                )
                self.engine.sessionReady.emit(sid)
                self.step(0.75)
                self.assertEqual(self.playback.plays, [])
                self.step(0.25)
                if prefetching:
                    self.assertEqual(self.playback.plays, [self.stream(sid, 0)])  # the oldest
                    self.assertEqual(self.notices, [])
                else:
                    self.assertEqual(self.playback.plays, [])
                    self.assertEqual(self.notices, [LOADING])

    def test_only_stable_starts_its_target_behind_a_playlists_prefetch_pieces(self):
        # The source starts at a playlist's prefetch pieces for a live delay up to its bound
        # (Low, Normal, Auto); Stable's starts its 6 s target back from them (2026-11-25,
        # replacing ruling R4's 3 target durations: `PrefetchTargetTests`).
        from services.live import source

        for latency, delay in live_session.LIVE_DELAY.items():
            with self.subTest(latency=latency):
                self.assertEqual(delay <= source._PREFETCH_DELAY_MAX_S, latency != "stable")

    def test_hls_starts_on_the_edge_its_backlog_will_reach_once_that_start_is_final(self):
        # A sparse-PCR channel's 10 s segments (2 s keyframe intervals), 36 s fetched: the
        # start need not wait for all of it (a slow segment of a public HLS channel held
        # the picture back 4 s): the helper says what is still to come.
        # (Under Normal: the segments' target. Auto aims a second higher at first, its
        # learned need: LearnedTargetTests.)
        sid = self.start(latency="normal")
        hls = {"burst": 10.0, "hls": True, "caught_up": False}
        self.engine.buffer(sid, [], open_seq=0, backlog=36.0, **hls)
        self.engine.sessionReady.emit(sid)
        self.engine.buffer(sid, segments(0, 10), live_edge=20.0, open_seq=10, backlog=16.0, **hls)
        self.step(0.25)
        # From 20.0 (the open segment): 11.5 s behind 36.0 once playing; but a newer start
        # may yet be nearer the 10 s target.
        self.assertEqual(self.playback.plays, [])
        self.engine.buffer(sid, segments(0, 12), live_edge=24.0, open_seq=12, backlog=12.0, **hls)
        # From 22.0: 9.5 s, under the floor: 20.0 is final, the rest of the backlog on its way.
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 10))
        self.assertAlmostEqual(self.landed.call_args.args[1], 1.5)

    def test_hls_is_held_past_a_second_and_a_half_until_its_start_is_final(self):
        # Seen on a public HLS channel: held at most 1.5 s like raw TS, it started with 18 s
        # of 24 buffered, the rest landed after it, and stay-live ran 1.10x for 2 minutes.
        # (Under Normal: the segments' target. Auto aims a second higher at first, its
        # learned need: LearnedTargetTests.)
        sid = self.start(latency="normal")
        hls = {"burst": 7.0, "hls": True, "caught_up": False}
        self.engine.buffer(sid, [], open_seq=0, backlog=24.0, **hls)
        self.engine.sessionReady.emit(sid)
        self.engine.buffer(sid, segments(0, 4), live_edge=8.0, open_seq=4, backlog=16.0, **hls)
        for _ in range(12):  # 3 s: the open segment (8.0) is 13.5 s behind 24.0, the newest
            self.step(0.25)
        self.assertEqual(self.playback.plays, [])
        self.assertEqual(self.notices, [LOADING])  # after a second
        # 14.0 would be 7 s behind 24.0, but a segment or less is still to come: a wrong
        # EXTINF or a missing segment could move it, so it waits for it.
        self.engine.buffer(sid, segments(0, 9), live_edge=18.0, open_seq=9, backlog=6.0, **hls)
        self.assertEqual(self.playback.plays, [])
        hls["caught_up"] = True
        self.engine.buffer(sid, segments(0, 11), live_edge=24.0, open_seq=11, **hls)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 7))  # 14.0: 7 s
        self.assertEqual(self.notices, [LOADING])

    def test_hls_takes_a_start_inside_stay_lives_band_at_once(self):
        # A start already within the band is not held for a nearer one.
        # (Under Normal: the segments' target. Auto aims a second higher at first, its
        # learned need: LearnedTargetTests.)
        sid = self.start(latency="normal")
        hls = {"burst": 7.0, "hls": True, "caught_up": False}
        self.engine.buffer(sid, [], open_seq=0, backlog=24.0, **hls)
        self.engine.sessionReady.emit(sid)
        # From 14.0 (the open segment, the newest): 7 s behind 24.0, the target.
        self.engine.buffer(sid, segments(0, 7), live_edge=16.0, open_seq=7, backlog=8.0, **hls)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 7))
        self.assertAlmostEqual(self.landed.call_args.args[1], 0.0)

    def test_a_finished_playlist_fetched_at_once_plays_from_its_beginning(self):
        # A 60 s clip (ENDLIST) played its last 4 s.
        sid = self.start(latency=AUTO)
        clip = {"burst": 2.0, "hls": True, "finite": True}
        self.engine.buffer(sid, segments(0, 30), live_edge=60.0, **clip)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 0))
        self.assertFalse(self.landed.called)  # nothing live to land near

    def test_a_finished_playlist_still_downloading_plays_from_its_beginning_at_once(self):
        # A long one waited the whole ready timeout, then started at the newest
        # segment fetched, with a landing an hour above the target.
        sid = self.start(latency=AUTO)
        clip = {"burst": 2.0, "hls": True, "finite": True, "caught_up": False, "backlog": 0.0}
        self.engine.buffer(sid, segments(0, 3), live_edge=6.5, open_seq=3, **clip)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 0))
        self.assertFalse(self.landed.called)
        self.assertEqual(self.notices, [])

    def test_a_clip_still_downloading_is_not_steered_as_live(self):
        # A finished playlist downloading at ~8x started at 0, then ramped to
        # 1.067x and reopened at its newest segment after the 5 s hold.
        sid = self.start(latency=AUTO)
        clip = {"burst": 2.0, "hls": True, "finite": True, "caught_up": False, "backlog": 0.0}
        self.engine.buffer(sid, segments(0, 3), live_edge=6.5, open_seq=3, **clip)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        edge = 6.5
        for _ in range(80):  # 20 s, 2 s of the clip every 0.25 s
            edge += 2.0
            count = int(edge // 2)
            self.engine.buffer(sid, segments(0, count), live_edge=edge, open_seq=count, **clip)
            self.step(0.25)
        self.assertEqual(self.playback.rates, [])
        self.assertEqual(len(self.playback.plays), 1)

    def test_an_input_that_ends_mid_catch_up_plays_on_at_normal_speed(self):
        # A download that ended mid-ramp kept 1.033x for the rest of the clip.
        for how in ("ended", "finished"):
            with self.subTest(how=how):
                self.live = self.make()
                sid = self.ready(segments(0, 7), live_edge=14.0)
                self.playback.set_state(PlaybackState.PLAYING)
                for k in range(1, 16):  # the source sends on, 11.5 s more than the target
                    self.engine.buffer(sid, segments(0, 7), live_edge=14.0 + 0.25 * k)
                    self.step(0.25)
                self.assertGreater(self.playback.rates[-1], 1.0)  # far behind: catching up
                if how == "ended":
                    self.engine.sessionEnded.emit(sid)
                else:  # the playlist turned finished (ENDLIST)
                    self.engine.buffer(sid, segments(0, 7), live_edge=18.0, finite=True)
                self.step(0.25)
                self.assertEqual(self.playback.rates[-1], 1.0)
                self.step(5.0)
                self.assertEqual(self.playback.rates[-1], 1.0)
                # And it shows so: no nudge left, no "catching up".
                self.assertEqual(self.timelines[-1]["nudge"], 1.0)
                transport = Transport(None, idle_ms=3000)
                self.addCleanup(transport.deleteLater)
                transport.update_timeline(self.timelines[-1], [])
                self.assertNotIn("catching up", transport.indicator_text())

    def test_a_clip_at_a_chosen_speed_plays_on_at_1x_near_its_download_edge(self):
        # A finished playlist still downloading, played faster after a
        # seek back, never came back to 1x (stay-live no longer runs for it) and could run
        # dry on a slow download. As a video player does near its download, it hands back
        # at the target behind the download edge.
        sid = self.start()
        clip = {"burst": 2.0, "hls": True, "finite": True, "caught_up": False, "backlog": 0.0}
        self.engine.buffer(sid, segments(0, 10), live_edge=20.0, open_seq=10, **clip)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.set_speed(2.0)
        self.assertEqual(self.playback.rates, [2.0])
        edge = 20.0
        lags = []
        for _ in range(120):  # 30 s; the download brings 1.2 s a second
            edge += 0.3
            count = int(edge // 2)
            self.engine.buffer(sid, segments(0, count), live_edge=edge, open_seq=count, **clip)
            self.step(0.25, media=0.5 if self.playback.rates[-1] == 2.0 else 0.25)
            lags.append(edge - self.live.position())
        self.assertEqual(self.playback.rates, [2.0, 1.0])
        handed = next(i for i, rate in enumerate(self.timelines) if rate["rate"] == 1.0)
        at = next(i for i, lag in enumerate(lags) if lag <= TARGETS["normal"] + 0.5)
        self.assertGreater(lags[at], TARGETS["normal"] - 0.5)  # handed back at the target
        self.assertGreater(min(lags), 1.0)  # never run dry
        self.assertEqual(self.timelines[-1]["mode"], "live")  # the transport: no chosen speed
        self.assertEqual(self.timelines[handed]["nudge"], 1.0)

    def test_an_ended_input_plays_from_the_oldest_segment(self):
        sid = self.start()
        self.engine.sessionEnded.emit(sid)
        self.engine.buffer(sid, segments(0, 10), live_edge=20.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 0))

    def test_the_tune_prefers_a_keyframe_start(self):
        # A cut without a keyframe (a forced one) starts broken; a keyframe 2 s further back
        # first, an intra picture after it.
        cases = (
            (("none", "key"), 8),  # 16.0 (4.5 s behind) over 18.0 (2.5 s), a forced cut
            (("none", "open"), 8),  # an intra picture before no keyframe at all
            (("open", "key"), 9),  # a keyframe 2 s further back is beyond stay-live's band
            (("none", "none"), 9),  # nothing better far enough back: the target's
        )
        for (newest, older), seq in cases:
            with self.subTest(newest=newest, older=older):
                self.live = self.make()
                spans = [Span(k, 2.0 * k, 2.0 * k + 2.0, False, "none") for k in range(8)]
                spans += [Span(8, 16.0, 18.0, False, older), Span(9, 18.0, 20.0, False, newest)]
                sid = self.ready(spans, live_edge=20.0, backlog_after_start=False)
                self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, seq))
        # The open segment's quality as the helper knows it.
        self.live = self.make()
        sid = self.start()
        spans = [Span(k, 2.0 * k, 2.0 * k + 2.0, False, "none") for k in range(8)]
        spans.append(Span(8, 16.0, 18.0, False, "key"))
        self.engine.buffer(sid, spans, live_edge=20.0, open_seq=9, open_quality="none")
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 8))

    def test_a_keyframe_is_preferred_only_within_stay_lives_band(self):
        # One IDR at the oldest segment, intra-picture starts every 2 s
        # (HEVC CRA, an open GOP): the tune started there, 18 s above its 2.5 s target.
        spans = [Span(0, 0.0, 2.0, False, "key")]
        spans += [Span(k, 2.0 * k, 2.0 * k + 2.0, False, "open") for k in range(1, 10)]
        sid = self.ready(spans, live_edge=20.0, backlog_after_start=False)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 9))  # 2.5 s
        self.assertAlmostEqual(self.landed.call_args.args[1], 0.0)
        # A keyframe within the band (3 s behind, the band reaching 3.25 s) is taken over the
        # intra picture nearer the target: it costs no steering.
        self.live = self.make()
        spans = [Span(k, 2.0 * k, 2.0 * k + 2.0, False, "none") for k in range(8)]
        spans += [Span(8, 16.0, 17.5, False, "none"), Span(9, 17.5, 18.0, False, "key")]
        spans.append(Span(10, 18.0, 20.0, False, "open"))
        sid = self.ready(spans, live_edge=20.0, backlog_after_start=False)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 9))

    def test_a_go_live_merged_into_stay_lives_reopen_keeps_its_landing(self):
        # The merged Go live opened nothing but wiped the reopen's landing (9 s
        # above the target on 10 s keyframe intervals): 1.10x came back.
        spans = segments(0, 3, length=10.0)
        sid = self.ready(spans, live_edge=31.0, backlog_after_start=False)
        self.live._go_live(unpause=False, reopen=True)  # stay-live's own, far behind
        self.live.go_live()  # the user's, a moment later: merged
        self.assertEqual(len(self.playback.plays), 2)
        self.playback.set_state(PlaybackState.PLAYING)
        edge = 31.0
        for _ in range(40):  # 10 s, the lag held 9 s above the target
            edge += 0.25
            self.engine.buffer(sid, spans, live_edge=edge)
            self.step(0.25)
        self.assertEqual(self.playback.rates, [])

    def test_a_first_open_without_a_helper_picks_its_start_again_once_one_serves(self):
        # Before, it reopened at the position (the oldest segment), with no landing.
        sid = self.start()
        self.engine.up = False  # the helper is not serving yet: no stream URL
        self.engine.buffer(sid, segments(0, 10), live_edge=20.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [])
        self.engine.up = True
        self.engine.buffer(sid, segments(0, 10), live_edge=20.5)
        self.step(0.25)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 9))
        self.assertTrue(self.landed.called)

    def test_a_backlog_step_right_after_the_start_is_part_of_the_landing(self):
        # Raw TS whose backlog came after the 1.5 s hold ran 1.10x for ~100 s;
        # the start takes it in as part of the landing (a gentle nudge). Picked again as the
        # arrivals settle (2026-11-22), the 10 s keyframes' next start gains 5 s on it: the
        # tune's one skip (`RepickTests`), and gentle after it too.
        for repick, opens in ((False, 1), (True, 2)):
            with self.subTest(repick=repick), mock.patch.object(live_session, "REPICK", repick):
                self.live = self.make()
                plays = len(self.playback.plays)
                sid = self.start(channel="r%d" % repick)
                feed = Feed(self, sid, burst=0.0, edge=13.5, gop=10.0)
                feed.ready(backlog_after_start=False)
                self.assertEqual(self.playback.plays[plays][0], self.engine.stream_url(sid, 1))
                rates = len(self.playback.rates)
                feed.run(3.0)
                feed.edge += 9.0  # the rest of the backlog
                feed.push()
                feed.run(45.0)  # within the landing's window
                self.assertLessEqual(max(self.playback.rates[rates:] or [1.0]), 1.03)
                self.assertEqual(len(self.playback.plays) - plays, opens)
                self.live.stop()
                self.engine.answer()

    def test_hls_that_does_not_say_what_is_to_come_waits_until_every_segment_arrived(self):
        # A sparse-PCR channel's 10 s segments (2 s keyframe intervals), 36 s fetched.
        # (Under Normal: the segments' target. Auto aims a second higher at first, its
        # learned need: LearnedTargetTests.)
        sid = self.start(latency="normal")
        self.engine.buffer(sid, [], open_seq=0, burst=10.0, hls=True, caught_up=False)
        self.engine.sessionReady.emit(sid)
        self.engine.buffer(
            sid, segments(0, 10), live_edge=20.0, open_seq=10, burst=10.0, hls=True, caught_up=False
        )
        self.step(0.25)
        self.assertEqual(self.playback.plays, [])  # more of the backlog is on its way
        self.engine.buffer(sid, segments(0, 17), live_edge=36.0, open_seq=17, burst=10.0, hls=True)
        # The mean over a 10 s batch: from 20.0, 11.5 s behind once playing; from 22.0, 9.5.
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 10))
        self.assertAlmostEqual(self.landed.call_args.args[1], 1.5)

    def test_hls_with_nothing_far_enough_back_waits_and_says_so(self):
        self.live = self.make(ready_timeout_ms=400)
        sid = self.start(latency=AUTO)
        self.engine.buffer(sid, segments(0, 1), live_edge=4.0, open_seq=1, burst=6.0, hls=True)
        self.engine.sessionReady.emit(sid)
        self.step(0.75)
        self.assertEqual((self.playback.plays, self.notices), ([], []))
        self.step(0.5)
        self.assertEqual(self.notices, [LOADING])  # after a second
        self.wait_until(lambda: self.playback.plays)  # bounded by the ready timeout
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 0))
        self.assertEqual(self.notices, [LOADING])

    def test_the_source_is_told_the_target_it_steers_to(self):
        # Under Auto the learned one (here a 2.0.2 extra of 3 s read as its prior); nothing
        # extra on top: the learned target holds what was added.
        tuning = LiveTuning(None)
        tuning.remember("ch", Tuning(3.0, False, False))
        for latency, target, extra in ((AUTO, 5.5, 0.0), ("stable", 6.0, 0.0), ("low", 1.0, 0.0)):
            with self.subTest(latency=latency):
                self.live = self.make(tuning=tuning)
                self.start(latency=latency, channel="ch")
                kwargs = self.engine.opened[-1][2]
                self.assertEqual((kwargs["target"], kwargs["extra"]), (target, extra))
                self.assertEqual(kwargs["live_delay"], live_session.LIVE_DELAY[latency])

    def test_no_catch_up_or_reopen_after_a_start_from_a_20_s_backlog(self):
        """The 1-stream raw-TS provider: a 20 s backlog, one keyframe every 10 s. Stay-live's
        first version started 19 s behind, ran 1.10x for a minute and reopened at live 5 s in.
        Now: from the newest keyframe at or above the target, 9 s above it (8 s is far
        behind), nudged gently."""
        sid = self.start(latency=AUTO)
        feed = Feed(self, sid, burst=0.0, edge=21.0, gop=10.0).ready(backlog_after_start=False)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 1))  # not 21 s
        self.assertAlmostEqual(self.landed.call_args.args[1], 11.5 - 2.5)
        feed.run(60.0)
        self.assertEqual(len(self.playback.plays), 1)  # no reopen
        self.assertLessEqual(max(self.playback.rates or [1.0]), 1.03)  # gently, if at all
        self.assertEqual(feed.starved_s, 0.0)

    def test_a_start_short_of_the_target_builds_at_0_97_for_20_s_at_most(self):
        # 6 s bursts and 4 s buffered: nothing as far back as the burst came within the
        # ready timeout, so it starts from the oldest, short (2.0.1: 0.95x for minutes).
        self.live = self.make(ready_timeout_ms=50)
        sid = self.start()
        feed = Feed(self, sid, burst=6.0, edge=4.0).ready()
        self.wait_until(lambda: self.playback.plays)
        self.assertLess(self.landed.call_args.args[1], -1.0)
        rates = []
        for _ in range(100):  # 25 s
            feed.run(0.25)
            rates.append(self.timelines[-1]["rate"])
        self.assertEqual(min(rates), 0.97)
        slow = sum(1 for rate in rates if rate < 1.0) * 0.25
        self.assertLessEqual(slow, 20.0 + feed.starved_s)  # 20 s of playing (VLC ran dry)
        self.assertEqual(rates[-1], 1.0)


class ReleaseTests(LiveSessionCase):
    def test_released_follows_session_closed(self):
        sid = self.ready(segments(0, 2))
        self.live.stop()
        self.assertEqual(self.playback.stops, 1)
        self.assertEqual(self.engine.closed, [sid])
        self.assertEqual(self.releases, [])
        self.engine.sessionClosed.emit("other")
        self.assertEqual(self.releases, [])
        self.engine.answer()
        self.assertEqual(self.releases, [True])
        self.engine.sessionClosed.emit(sid)
        self.assertEqual(self.releases, [True])
        self.assertEqual(self.live.mode, "")
        self.assertEqual(self.active_timers(), [])

    def test_released_after_the_close_cap(self):
        self.patch("_CLOSE_CAP_MS", 50)
        self.ready(segments(0, 2))
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.live.stop()
            self.wait_until(lambda: self.releases)
        self.engine.answer()
        self.assertEqual(self.releases, [True])
        self.assertEqual(self.active_timers(), [])

    def test_direct_mode_releases_right_after_stopping_playback(self):
        self.engine.lose()
        self.start()
        stops = []
        self.live.released.connect(lambda: stops.append(self.playback.stops))
        self.live.stop()
        self.assertEqual(stops, [1])
        self.live.stop()  # idle: nothing more
        self.assertEqual(self.releases, [True])
        self.assertEqual(self.active_timers(), [])

    def test_a_stop_during_the_fallback_wait_releases_on_that_close(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.engine.sessionFailed.emit(sid, "network", "The stream could not be reached.")
        self.live.stop()
        self.assertEqual(self.releases, [])
        self.engine.answer()
        self.assertEqual(self.releases, [True])
        self.assertEqual(len(self.playback.plays), 1)  # the fallback was cancelled
        self.assertEqual(self.notices, [])
        self.assertEqual(self.active_timers(), [])

    def test_after_a_completed_fallback_stop_releases_at_once(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.engine.sessionFailed.emit(sid, "network", "The stream could not be reached.")
        self.engine.answer()
        self.assertEqual(self.active_timers(), [])
        self.live.stop()
        self.assertEqual(self.releases, [True])

    def test_timers_are_idle_after_a_fallback(self):
        sid = self.start()
        self.engine.sessionFailed.emit(sid, "unsupported", "This stream format isn't supported.")
        self.engine.answer()
        self.assertEqual(self.playback.plays, [DIRECT])
        self.assertEqual(self.active_timers(), [])


class SeekTests(LiveSessionCase):
    def test_seek_maps_to_the_segment_and_keeps_the_pause(self):
        sid = self.ready(segments(0, 10), live_edge=20.5)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.assertEqual(self.playback.paused, [True])
        self.playback.set_state(PlaybackState.PAUSED)

        self.live.seek_to(5.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 2))
        self.assertEqual(self.live.position(), 4.0)
        self.playback.set_state(PlaybackState.PLAYING)  # the reopened stream starts
        self.assertEqual(self.playback.paused, [True, True])

        self.live.seek_to(9.0)  # a second seek is still paused
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 4))
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True, True, True])

        self.step(0.25, media=0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.assertTrue(self.timelines[-1]["paused"])

    def test_seek_relative_moves_from_the_position(self):
        sid = self.ready(segments(0, 10), live_edge=20.5)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.step(1.0)
        self.step(1.0)  # 3.0
        self.live.seek_relative(10.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 6))
        self.assertEqual(self.live.position(), 12.0)
        self.live.seek_relative(-10.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 1))

    def test_seek_clamps_to_the_closed_segments(self):
        # A 10 s open segment follows the closed ones: it is not addressable.
        sid = self.ready(segments(3, 3, start=6.0), live_edge=22.0)
        self.live.seek_to(-50.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 3))
        self.live.seek_to(15.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 5))

    def test_seek_with_nothing_closed_yet_is_ignored(self):
        self.ready([], open_seq=0, live_edge=10.0)
        self.live.seek_to(0.0)
        self.assertEqual(len(self.playback.plays), 1)

    def test_seeking_back_leaves_live(self):
        self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(4.0)
        self.step(0.25)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")

    def test_a_seek_near_live_goes_live(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(4.0)
        self.live.seek_to(18.0)  # within the 2.5 s target of the edge
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))
        self.step(0.25)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.live.seek_to(4.0)
        self.live.seek_relative(30.0)  # past the edge
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))
        self.step(0.25)
        self.assertEqual(self.timelines[-1]["mode"], "live")

    def test_go_live_picks_the_start_nearest_the_target_once_vlc_plays(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(3.0)
        self.live.set_speed(1.5)
        self.assertEqual(self.playback.rates, [1.5])
        self.live.go_live()
        # Normal (2.5 s): segment 9 starts 2.0 s behind 20.0, about 2.35 s once VLC opened
        # it (the instant open above brought its open time from 0.5 to 0.35 s); 8: 4.35 s.
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))
        self.assertEqual(self.playback.rates, [1.5, 1.0])
        self.assertEqual(self.live.position(), 18.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)  # back in LIVE, on target: no nudge
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertEqual(self.playback.rates, [1.5, 1.0])

    def test_go_live_with_bursts_aims_the_mean_lag_at_the_target(self):
        sid = self.ready(segments(0, 10), live_edge=20.0, burst=6.0)
        # A burst just landed: the mean lag is the current one less half a burst. Starts
        # 10 and 12 give means of 7 and 5: 5 is under the 5.75 s floor, and 7 is the
        # nearest above stay-live's band (5.75-6.75): "behind live" for a moment.
        self.live.go_live()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 5))
        self.clock.now += 3.0  # halfway to the next burst: the current lag is the mean
        self.live.go_live()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 7))  # 6.0: at once

    def test_go_live_with_bursts_keeps_headroom_before_the_next_burst(self):
        sid = self.ready(segments(5, 2, start=10.0), live_edge=14.0)
        self.engine.buffer(sid, segments(5, 2, start=10.0), live_edge=14.0, burst=6.0)
        self.live.go_live()  # neither start reaches the 5.75 s floor: the most buffer
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 5))

    def test_go_live_takes_the_most_buffer_when_none_is_far_enough_behind(self):
        sid = self.ready(segments(5, 2, start=10.0), live_edge=14.0)
        self.live.set_latency("stable")
        self.live.go_live()  # 4.5 s and 2.5 s once playing, both under 5.75 s: the oldest
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 5))

    def test_raw_ts_go_live_lands_within_stay_lives_band(self):
        # Normal: 2.25-3.25 s behind. 0.3 s short of the target still counts as at it.
        sid = self.ready(segments(0, 10), live_edge=20.3)
        self.live.go_live()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))  # 2.3 s behind
        # The open segment is a start too: from 20.0, 2.5 s behind 22.5.
        self.engine.buffer(sid, segments(0, 10), live_edge=22.5, open_seq=10)
        self.live.go_live()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 10))

    def test_go_live_counts_vlcs_open_time_seeded_at_half_a_second(self):
        # The edge moves on while VLC opens: from 18.0, 2.0 s behind 20.0 now, 2.5 s once
        # playing (on target); without the open time, 16.0 (4.5 s) would win.
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.live.go_live()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))

    def test_go_live_learns_how_long_vlc_takes_to_open(self):
        sid = self.ready(segments(0, 10), live_edge=21.2, open_seq=10)
        for _ in range(10):  # every open takes 1.5 s from play() to Playing
            self.live.go_live()
            self.clock.now += 1.5
            self.playback.set_state(PlaybackState.PLAYING)
        self.engine.buffer(sid, segments(0, 10), live_edge=21.2, open_seq=10)
        self.live.go_live()
        # From 20.0: 1.2 s behind now, about 2.7 s once it plays; from 18.0 it would be 4.7.
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 10))

    def test_a_resume_is_no_open(self):
        sid = self.ready(segments(0, 10), live_edge=21.0, open_seq=10)
        self.clock.now += 0.5
        self.playback.set_state(PlaybackState.PLAYING)  # the open took the seed's 0.5 s
        for _ in range(10):  # Playing again 30 s after each pause: not an open
            self.live.toggle_pause()
            self.clock.now += 30.0
            self.live.toggle_pause()
        self.live.go_live()
        # From 20.0 (1.0 s): 1.5 s once playing, under the floor; from 18.0: 3.5 s.
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))

    def test_a_slow_open_counts_for_two_seconds_at_most(self):
        sid = self.ready(segments(0, 10), live_edge=20.0, open_seq=10)
        for _ in range(10):  # a stalled source: Playing a minute after play()
            self.live.go_live()
            self.clock.now += 60.0
            self.playback.set_state(PlaybackState.PLAYING)
        self.engine.buffer(sid, segments(0, 10), live_edge=20.0, open_seq=10)
        self.live.go_live()  # 2.0 + 2 s: 18.0 lands 4 s behind, not 20.0 for a minute's open
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))

    def test_a_seek_near_live_keeps_the_pause(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.live.seek_to(19.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True, True])  # paused again at the edge
        self.step(0.25, media=0)
        self.assertTrue(self.timelines[-1]["paused"])
        self.assertEqual(self.timelines[-1]["mode"], "shifted")  # only Go live sets LIVE

    def test_go_live_resumes_a_paused_session(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.live.go_live()
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True])  # not paused again
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 9))
        self.step(0.25)
        self.assertFalse(self.timelines[-1]["paused"])

    def test_speed_while_shifted_catches_up(self):
        self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(2.0)
        self.live.set_speed(1.5)
        self.step(0.25, media=0.375)
        self.assertEqual(self.timelines[-1]["mode"], "catching_up")
        self.assertEqual(self.timelines[-1]["rate"], 1.5)
        self.assertEqual(self.playback.rates, [1.5])

    def test_a_pause_keeps_a_chosen_speed(self):
        # 2.15, the owner: "my speed resets to 1x". As in a video player, play after a pause
        # goes on at the speed the viewer chose (2.0 to 2.14: at 1x), and the chip says so.
        self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.set_speed(1.5)
        self.step(0.25, media=0.375)
        self.live.toggle_pause()
        self.step(0.25, media=0)
        self.live.toggle_pause()
        self.step(0.25, media=0.375)
        self.assertEqual(self.playback.rates, [1.5])
        state = self.timelines[-1]
        self.assertEqual((state["mode"], state["rate"]), ("catching_up", 1.5))
        transport = Transport(None, idle_ms=3000)
        self.addCleanup(transport.deleteLater)
        transport.update_timeline(state, [])
        self.assertEqual(transport._speed, 1.5)

    def test_a_pause_still_ends_stay_lives_own_catch_up(self):
        sid = self.ready(segments(0, 7), live_edge=14.0)
        self.playback.set_state(PlaybackState.PLAYING)
        for k in range(1, 16):  # the source sends on, 11.5 s more than the target
            self.engine.buffer(sid, segments(0, 7), live_edge=14.0 + 0.25 * k)
            self.step(0.25)
        self.assertGreater(self.playback.rates[-1], 1.0)  # far behind: stay-live's catch-up
        self.live.toggle_pause()
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.step(0.25, media=0)
        self.live.toggle_pause()  # resumes at 1x, time-shifted
        self.step(0.25)
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.assertEqual((self.timelines[-1]["mode"], self.timelines[-1]["rate"]), ("shifted", 1.0))

    def test_a_pause_while_easing_into_live_keeps_the_eased_rate(self):
        # Review: eased to 1.10x near live, a pause set the full 3x again (the chip said 3x).
        self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.set_speed(3.0)
        self.live._stay.update(self.live._stay.target + 0.7, False, now=self.clock.now)  # eased
        self.live.toggle_pause()
        self.assertEqual(self.playback.rates, [3.0, 1.10])
        self.step(0.25, media=0)
        self.assertEqual(self.timelines[-1]["rate"], 1.10)

    def test_a_paused_seek_to_live_ends_a_chosen_speed(self):
        # Review: the picture went to live (paused): the speed ends there, as at live.
        self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.set_speed(1.5)
        self.step(0.25, media=0.375)
        self.live.toggle_pause()
        self.live.seek_to(19.5)  # the edge
        self.live.toggle_pause()
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.assertNotEqual(self.timelines[-1]["mode"], "catching_up")
        self.assertEqual(self.timelines[-1]["rate"], 1.0)

    def test_a_pause_while_waiting_applies_once_it_plays(self):
        sid = self.start()
        self.live.toggle_pause()
        self.engine.buffer(sid, segments(0, 3), live_edge=6.0)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True])
        self.assertIs(self.playback.current, PlaybackState.PAUSED)
        self.step(0.25, media=0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.assertTrue(self.timelines[-1]["paused"])

    def test_a_pause_and_resume_while_waiting_plays(self):
        sid = self.start()
        self.live.toggle_pause()
        self.live.toggle_pause()
        self.engine.buffer(sid, segments(0, 3), live_edge=6.0)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [])
        self.step(0.25)
        self.assertEqual(self.timelines[-1]["mode"], "live")  # nothing was time-shifted

    def test_a_pause_while_a_zap_waits_for_the_old_close_applies(self):
        self.start()
        sid = self.start()  # the old session is still closing: the new one waits
        self.assertEqual(len(self.engine.opened), 1)
        self.live.toggle_pause()
        self.engine.answer()
        sid = self.engine.last_sid
        self.engine.buffer(sid, segments(0, 3), live_edge=6.0)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertIs(self.playback.current, PlaybackState.PAUSED)
        self.step(0.25, media=0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")

    def test_speed_at_live_is_ignored(self):
        self.ready(segments(0, 2), live_edge=4.0)
        self.live.set_latency("stable")  # 6 s: stay-live leaves the rate alone at 4 s
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.set_speed(1.5)
        self.assertEqual(self.playback.rates, [])
        self.step(0.25)
        self.assertEqual(self.playback.rates, [])
        self.assertEqual(self.timelines[-1]["mode"], "live")

    def test_direct_mode_passes_pause_through_and_ignores_seeks(self):
        self.engine.lose()
        self.start()
        self.live.toggle_pause()
        self.live.seek_to(5.0)
        self.live.set_speed(2.0)
        self.live.go_live()
        self.assertEqual(self.playback.toggles, 1)
        self.assertEqual(len(self.playback.plays), 1)
        self.assertEqual(self.playback.rates, [])


class StayLiveTests(LiveSessionCase):
    def test_the_timeline_says_where_it_plays_and_how_it_steers(self):
        self.ready(segments(0, 2), live_edge=4.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)  # position 0.25, lag 3.75: 1.25 s above the target, no nudge yet
        self.assertEqual(self.playback.rates, [])
        last = self.timelines[-1]
        self.assertAlmostEqual(last["position"], 0.25)
        self.assertAlmostEqual(last["lag"], 3.75)
        self.assertEqual(last["shown"], 4.0)  # as the Stay live indicator shows it
        self.assertEqual((last["rate"], last["nudge"]), (1.0, 1.0))
        self.assertEqual(last["live_edge"], 4.0)
        self.assertEqual((last["start"], last["end"]), (0.0, 4.0))
        self.assertEqual(last["mode"], "live")
        self.assertFalse(last["paused"])
        self.assertFalse(last["ended"])
        self.assertEqual(last["target"], 2.5)

    def test_ai_captions_wait_once_for_their_distance_then_play_at_1x(self):
        # 2.9: not minutes at 0.97x: the picture waits where it is ("Starting captions…")
        # until it is the floor behind live, then plays on at 1x.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(30.0)
        rates, holds = len(self.playback.rates), len(self.playback.holds)
        self.live.set_caption_floor(8.0)
        feed.run(1.0)
        self.assertTrue(self.playback.held)
        self.assertTrue(self.live.caption_waiting())
        self.assertTrue(self.timelines[-1]["captions_wait"])
        self.assertEqual(self.timelines[-1]["mode"], "live")
        feed.run(10.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertFalse(self.timelines[-1]["captions_wait"])
        self.assertEqual(self.playback.holds[holds:], [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        feed.run(300.0)
        self.assertEqual(self.playback.holds[holds:], [True, False])  # once
        self.assertEqual([r for r in self.playback.rates[rates:] if r != 1.0], [])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertEqual(len(self.playback.plays), 1)

    def test_a_caption_floor_raised_whole_is_waited_for_however_little_short(self):
        # 2.13.1: AI captions' translation lead grown by a second: within stay-live's band (and
        # short by no more than _CAPTION_SHORT_S) the picture never got there, and the captions
        # process could not have the second
        self.assertIsNone(self.live.caption_lag())  # nothing plays from the buffer
        for kind in ({"burst": 0.0, "edge": 2.5}, {"burst": 2.0}, {"burst": 6.0, "edge": 6.0}):
            with self.subTest(**kind):
                self.live = self.make()
                sid = self.start()
                feed = Feed(self, sid, **kind).ready()
                feed.run(30.0)
                self.live.set_caption_floor(10.5)
                feed.run(60.0)
                self.assertAlmostEqual(self.live.caption_lag(), 10.5, delta=0.3)
                lag = self.timelines[-1]["lag"]
                self.assertAlmostEqual(self.live.caption_lag(), lag, delta=0.05)
                holds = len(self.playback.holds)
                self.live.set_caption_floor(11.5)  # a second more, as before
                feed.run(120.0)
                self.assertEqual(self.playback.holds[holds:], [])
                self.assertAlmostEqual(self.live.caption_lag(), 10.5, delta=0.3)  # never there
                self.live.set_caption_floor(10.5, shift=False)
                self.live.set_caption_floor(11.5, shift=False, whole=True)
                feed.run(0.5)
                self.assertTrue(self.live.caption_waiting())
                waited = 0.0
                while self.live.caption_waiting() and waited < 5.0:
                    feed.run(0.25)
                    waited += 0.25
                self.assertFalse(self.live.caption_waiting())
                feed.run(0.5)  # (the captions' tick after it)
                # ... far enough for the captions process to have the second (the controller's
                # _LEAD_REACHED_S), and it stays there
                self.assertGreaterEqual(self.live.caption_lag(), 11.5 - 0.2)
                self.assertEqual(self.playback.holds[holds:], [True, False])  # once
                feed.run(120.0)
                self.assertAlmostEqual(self.live.caption_lag(), 11.5, delta=0.3)
                self.assertEqual(self.playback.holds[holds:], [True, False])

    def reached(self, feed, floor):
        """The picture at the AI captions' `floor` (10.5 s), playing at 1x."""
        self.live.set_caption_floor(floor)
        feed.run(60.0)
        self.assertAlmostEqual(self.live.caption_lag(), floor, delta=0.3)

    def test_a_whole_raise_leaves_a_time_shifted_picture_where_it_is(self):
        # 2.13.1 (the review): a translation lead grown mid-playback is not captions coming on:
        # a picture paused and played on stays time-shifted, Go live showing
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(30.0)
        self.reached(feed, 10.5)
        self.live.toggle_pause()
        feed.run(2.0)
        self.live.toggle_pause()
        feed.run(1.0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.live.set_caption_floor(11.5, shift=False, whole=True)
        feed.run(5.0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.assertFalse(self.live.caption_waiting())  # far enough back already
        self.live.set_caption_floor(10.5, shift=False)
        self.live.set_caption_floor(11.5)  # captions on (as before): live again there
        feed.run(1.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")

    def test_a_reopen_during_a_whole_wait_waits_for_all_of_it_again(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(30.0)
        self.reached(feed, 10.5)
        self.live.set_caption_floor(11.5, shift=False, whole=True)
        feed.run(0.5)
        self.assertTrue(self.live.caption_waiting())
        self.assertTrue(self.live.reopen_player())  # (a cast begins, say) mid-wait
        waited = 0.0
        while waited < 10.0 and (waited < 1.0 or self.live.caption_waiting()):
            feed.run(0.25)
            waited += 0.25
        self.assertFalse(self.live.caption_waiting())
        feed.run(0.5)
        self.assertGreaterEqual(self.live.caption_lag(), 11.5 - 0.2)
        feed.run(60.0)
        self.assertAlmostEqual(self.live.caption_lag(), 11.5, delta=0.3)

    def test_the_whole_floor_is_waited_for_again_when_asked(self):
        # 2.13.1 (the review): a picture left short of a raised floor (a landing in its band, a
        # swap) waits for the whole of it once more when the captions ask
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(30.0)
        self.reached(feed, 10.5)
        self.live.set_caption_floor(11.5)  # (a second short: within the band, no wait)
        feed.run(30.0)
        self.assertAlmostEqual(self.live.caption_lag(), 10.5, delta=0.3)
        holds = len(self.playback.holds)
        self.live.reach_caption_floor()
        feed.run(0.5)
        self.assertTrue(self.live.caption_waiting())
        feed.run(5.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.playback.holds[holds:], [True, False])
        self.assertGreaterEqual(self.live.caption_lag(), 11.5 - 0.2)
        self.live.set_caption_floor(0.0)
        self.live.reach_caption_floor()  # captions off: nothing to reach
        feed.run(2.0)
        self.assertFalse(self.live.caption_waiting())

    def test_ai_captions_still_loading_hold_the_picture_only_to_their_distance(self):
        # 2.10.1, the owner: the wait went on past the floor while the models loaded ("then
        # suddenly we are too behind"), and stay-live kept what it left. Only the distance is
        # waited for: they join when ready, where the picture is.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(30.0)
        rates, holds = len(self.playback.rates), len(self.playback.holds)
        self.live.set_caption_floor(8.0)
        feed.run(1.0)
        self.assertTrue(self.live.caption_waiting())
        feed.run(7.0)
        self.assertFalse(self.live.caption_waiting())  # at the floor, the models loading still
        self.assertEqual(self.playback.holds[holds:], [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        feed.run(300.0)
        self.assertEqual(self.playback.holds[holds:], [True, False])  # nothing more behind
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        self.assertEqual([r for r in self.playback.rates[rates:] if r != 1.0], [])
        self.assertEqual(self.timelines[-1]["mode"], "live")

    def test_ai_captions_loading_after_a_tune_hold_it_only_to_their_distance(self):
        # captions on, a channel tuned while their models load: its first picture waits for
        # the floor, once, and plays on there
        self.live.set_caption_floor(8.0)
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.playback.holds, [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)

    def test_ai_captions_loading_never_hold_a_picture_at_their_distance(self):
        # Go live lands at the floor: nothing to wait for, loaded or not
        self.live.set_caption_floor(8.0)
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.toggle_pause()
        feed.run(30.0)
        self.live.toggle_pause()
        feed.run(2.0)
        holds = len(self.playback.holds)
        self.live.go_live()
        feed.run(10.0)
        self.assertEqual(self.playback.holds[holds:], [])
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=1.0)

    def test_ai_captions_loading_never_hold_a_picture_further_behind_than_their_distance(self):
        # 2026-11-15, the owner's log: "waiting 29.2 s behind live until 8.0 s and they are
        # ready", 16.3 s, then about 45 s behind. Time-shifted further back than the floor, it
        # stays where the viewer put it, the bar and Go live showing.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.toggle_pause()
        feed.run(26.7)
        self.live.toggle_pause()
        feed.run(2.0)
        lag = self.timelines[-1]["lag"]
        self.assertAlmostEqual(lag, 29.2, delta=0.5)
        rates, holds = len(self.playback.rates), len(self.playback.holds)
        self.live.set_caption_floor(8.0)
        feed.run(1.0)
        self.assertFalse(self.live.caption_waiting())
        feed.run(20.0)
        self.assertEqual(self.playback.holds[holds:], [])
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.assertAlmostEqual(self.timelines[-1]["lag"], lag, delta=0.5)
        self.assertEqual([r for r in self.playback.rates[rates:] if r != 1.0], [])
        self.live.go_live()  # for the pause's time: live at the floor
        feed.run(10.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=1.0)
        self.assertEqual(self.playback.holds[holds:], [])

    def test_ai_captions_loading_release_the_wait_at_their_distance_not_later(self):
        # 2026-11-15, the owner's log: "waiting 7.3 s behind live until 13.0 s and they are
        # ready", 11.7 s, then about 19 s behind. It waits the 5.7 s to the floor, and says so.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.toggle_pause()
        feed.run(4.8)
        self.live.toggle_pause()
        feed.run(0.5)
        holds = len(self.playback.holds)
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.live.set_caption_floor(13.0)  # translated: 5 s more
            feed.run(10.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.playback.holds[holds:], [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 13.0, delta=0.5)
        said = [r.getMessage() for r in logs.records if r.getMessage().startswith("AI captions")]
        self.assertEqual(len(said), 2, said)
        waiting = re.fullmatch(
            r"AI captions: waiting (\d+\.\d) s behind live until 13\.0 s\.", said[0]
        )
        self.assertIsNotNone(waiting, said[0])
        self.assertAlmostEqual(float(waiting.group(1)), 7.3, delta=0.5)
        waited = re.fullmatch(r"AI captions: waited (\d+\.\d) s; playing on\.", said[1])
        self.assertIsNotNone(waited, said[1])
        self.assertAlmostEqual(float(waited.group(1)), 13.0 - float(waiting.group(1)), delta=0.5)
        feed.run(120.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertAlmostEqual(self.timelines[-1]["lag"], 13.0, delta=0.5)

    def test_ai_captions_loading_never_hold_a_live_picture_further_back_than_their_distance(self):
        # live further back than the floor (here: steered back from an 8 s floor when another
        # floor of 5 s comes): no wait, stay-live steers it to the floor as before
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.set_caption_floor(8.0)
        feed.run(15.0)
        self.live.set_caption_floor(0.0, shift=False)  # no longer large: steered back
        feed.run(0.5)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertGreater(self.timelines[-1]["lag"], 7.0)
        holds = len(self.playback.holds)
        self.live.set_caption_floor(5.0)
        feed.run(1.0)
        self.assertFalse(self.live.caption_waiting())
        feed.run(120.0)
        self.assertEqual(self.playback.holds[holds:], [])
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertAlmostEqual(self.timelines[-1]["lag"], 5.0, delta=0.75)

    def test_ai_captions_loading_translated_wait_live_only_to_their_new_distance(self):
        # translation turned on while live at the floor: 5 s more, waited once, then on at 1x
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.set_caption_floor(8.0)
        feed.run(30.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        rates, holds = len(self.playback.rates), len(self.playback.holds)
        self.live.set_caption_floor(13.0, shift=False)
        feed.run(10.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.playback.holds[holds:], [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 13.0, delta=0.5)
        feed.run(120.0)
        self.assertEqual(self.playback.holds[holds:], [True, False])
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertAlmostEqual(self.timelines[-1]["lag"], 13.0, delta=0.5)
        self.assertEqual([r for r in self.playback.rates[rates:] if r != 1.0], [])

    def test_ai_captions_off_leave_the_picture_where_it_is_time_shifted(self):
        # 2.9: turned off, nothing catches up by itself: time-shifted as after a pause, the
        # bar and Go live showing; Go live goes back to the latency's target.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        self.live.set_caption_floor(8.0)
        feed.run(40.0)
        rates = len(self.playback.rates)
        self.live.set_caption_floor(0.0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        feed.run(120.0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        self.assertEqual([r for r in self.playback.rates[rates:] if r != 1.0], [])
        self.live.go_live()
        feed.run(10.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertLess(self.timelines[-1]["lag"], 4.0)

    def test_ai_captions_off_at_their_floor_while_waiting_play_on_at_once(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.set_caption_floor(8.0)
        feed.run(2.0)
        self.assertTrue(self.playback.held)
        self.live.set_caption_floor(0.0)
        self.assertFalse(self.playback.held)
        self.assertFalse(self.live.caption_waiting())

    def test_ai_captions_wait_after_a_tune_that_lands_short_of_their_floor(self):
        # A zap with captions on: the new channel's first picture waits for the floor, once.
        self.live.set_caption_floor(8.0)  # captions already on, then a channel is tuned
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.assertEqual(self.playback.holds, [True, False])
        feed.run(300.0)
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        self.assertEqual([r for r in self.playback.rates if r < 1.0], [])
        self.assertEqual(len(self.playback.plays), 1)

    def test_ai_captions_zap_from_a_translated_channel_waits_for_the_lower_floor(self):
        # 2.11.2: a zap from a channel translated (13 s) to one with no rule: the tune aims at
        # 13 s and lands short, then the captions' tick lowers the floor to 8 s before VLC
        # plays. The new channel's wait is kept, for the 8 s.
        self.live.set_caption_floor(13.0)
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5, open_s=0.5).ready()
        for _ in range(100):
            if self.playback.plays:
                break
            feed.run(0.05)
        self.assertEqual(len(self.playback.plays), 1)  # the tune opened, short of 13 s
        self.assertIsNot(self.playback.current, PlaybackState.PLAYING)  # VLC not playing yet
        self.live.set_caption_floor(8.0, shift=False)
        feed.run(20.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.playback.holds, [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        feed.run(120.0)
        self.assertEqual(self.playback.holds, [True, False])  # once
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        self.assertEqual([r for r in self.playback.rates if r < 1.0], [])
        self.assertEqual(self.timelines[-1]["mode"], "live")

    def test_ai_captions_wait_going_on_waits_for_a_lower_floor(self):
        # 2.11.2: lowered while the picture waits (the translation's 5 s no longer needed), the
        # wait goes on and ends at the lower floor, not at once short of it
        self.live.set_caption_floor(13.0)
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(1.0)
        self.assertTrue(self.live.caption_waiting())
        self.live.set_caption_floor(8.0, shift=False)
        self.assertTrue(self.live.caption_waiting())
        self.assertTrue(self.playback.held)
        feed.run(10.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.playback.holds, [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        feed.run(120.0)
        self.assertEqual(self.playback.holds, [True, False])
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        self.assertEqual([r for r in self.playback.rates if r < 1.0], [])

    def test_ai_captions_off_before_a_tunes_wait_waits_for_nothing(self):
        # off (0) still ends a wait to come at once, as one going on (below)
        self.live.set_caption_floor(13.0)
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5, open_s=0.5).ready()
        for _ in range(100):
            if self.playback.plays:
                break
            feed.run(0.05)
        self.assertEqual(len(self.playback.plays), 1)  # the tune opened, short of 13 s
        self.assertIsNot(self.playback.current, PlaybackState.PLAYING)
        self.live.set_caption_floor(0.0)
        feed.run(20.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertEqual(self.playback.holds, [])
        feed.run(2.0)
        self.live.set_caption_floor(13.0)
        feed.run(1.0)
        self.assertTrue(self.live.caption_waiting())
        self.live.set_caption_floor(0.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertFalse(self.playback.held)

    def test_ai_captions_go_live_lands_at_their_floor_when_the_buffer_holds_it(self):
        self.live.set_caption_floor(8.0)
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.toggle_pause()
        feed.run(30.0)
        self.live.toggle_pause()
        feed.run(2.0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        holds = len(self.playback.holds)
        self.live.go_live()
        feed.run(10.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=1.0)
        self.assertEqual(self.playback.holds[holds:], [])  # no wait: it landed there

    def test_ai_captions_off_and_on_again_are_live_again_where_it_is(self):
        # Turned off, it stays where it is, time-shifted; on again about there: live again.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        self.live.set_caption_floor(8.0)
        feed.run(30.0)
        self.live.set_caption_floor(0.0)
        feed.run(5.0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        holds = len(self.playback.holds)
        self.live.set_caption_floor(10.0)  # the larger model, say
        feed.run(10.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertEqual(self.playback.holds[holds:], [True, False])  # the 2 s more, waited
        self.assertAlmostEqual(self.timelines[-1]["lag"], 10.0, delta=0.5)

    def test_ai_captions_leaving_a_picture_that_is_no_longer_large_steer_it_back(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        self.live.set_caption_floor(8.0)
        feed.run(30.0)
        self.live.set_caption_floor(0.0, shift=False)
        feed.run(5.0)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        feed.run(300.0)
        self.assertLess(self.timelines[-1]["lag"], 4.0)

    def test_ai_captions_wait_again_after_an_interruption_during_it(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.set_caption_floor(8.0)
        feed.run(1.0)
        self.assertTrue(self.live.caption_waiting())
        self.playback.ended.emit()
        self.live._on_interrupted()  # VLC's input ended meanwhile: it opens again
        feed.run(20.0)
        self.assertAlmostEqual(self.timelines[-1]["lag"], 8.0, delta=0.5)
        self.assertGreaterEqual(min(self.playback.rates or [1.0]), 1.0)  # never 0.97x for it

    def test_a_pause_while_ai_captions_wait_is_the_viewers(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=2.5).ready()
        feed.run(20.0)
        self.live.set_caption_floor(8.0)
        feed.run(1.0)
        self.assertTrue(self.live.caption_waiting())
        self.live.toggle_pause()
        self.assertFalse(self.live.caption_waiting())
        self.assertIs(self.playback.current, PlaybackState.PAUSED)
        feed.run(20.0)
        self.assertIs(self.playback.current, PlaybackState.PAUSED)
        self.live.toggle_pause()
        feed.run(2.0)
        self.assertFalse(self.live.caption_waiting())  # 20 s behind now: nothing to wait for
        self.assertIs(self.playback.current, PlaybackState.PLAYING)

    def test_ai_captions_read_from_the_segment_before_the_one_that_holds_the_picture(self):
        # 2026-11-07: from the picture's own segment, a sentence going on there was read from
        # mid-word ("O beslediği takdirde" lost); from the one before, it is read whole
        self.ready(segments(0, 4), live_edge=8.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        source = self.live.caption_source()
        self.assertIsNotNone(source)
        url, seq, start = source
        self.assertIn("/side/", url)
        self.assertTrue(url.endswith(f"/{seq}.ts"))
        self.assertEqual(start, 0.0)  # in the first segment: none before it
        for _ in range(16):
            self.step(0.25)
        position = self.live.position()
        url, seq, start = self.live.caption_source()
        self.assertGreaterEqual(position, 4.0)
        self.assertTrue(start + 2.0 <= position < start + 4.0, (start, position))

    def test_a_lasting_lag_above_the_band_gets_one_gentle_nudge_then_settles(self):
        # 2.1: not within a tick (2.0 did, and flapped on a public HLS channel): after 15 s outside
        # the band, one nudge to 1.03x and back (one step each way), sized to end at the target.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready()
        feed.run(14.0)
        self.assertEqual(self.playback.rates, [])
        feed.run(200.0)
        rates = self.playback.rates
        self.assertEqual(rates, [1.03, 1.0])
        nudging = [state for state in self.timelines if state["rate"] != 1.0]
        self.assertTrue(all(state["nudge"] == 1.03 for state in nudging))
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=0.3)
        self.assertEqual(self.timelines[-1]["shown"], 2.5)
        self.assertEqual(len(self.playback.plays), 1)

    def test_a_steady_hls_channel_short_of_its_12_s_target_by_little_changes_no_rate(self):
        # 2026-11-22 19:27 and 19:46: a steady HLS channel, its target 12 s: 0.97x for a
        # second or so short of it, four times an evening, each rate step heard (VLC 3's
        # audio output corrects a 40-100 ms drift at each). Within 15% of the target short
        # (1.8 s) a source without a kept burst is left as it is; 2 s and more is built back,
        # in one step in and one out.
        for late, rates in ((1.3, []), (2.2, [0.97, 1.0])):
            with self.subTest(late=late):
                self.live = self.make()
                sid = self.start(channel="h%g" % late)
                feed = Feed(self, sid, burst=12.0, edge=36.0, hls=True).ready()
                feed.run(400.0)  # (its start's backlog caught up, the budget free)
                self.assertEqual(self.timelines[-1]["target"], 12.0)
                seen = len(self.playback.rates)
                feed.gaps = itertools.chain([12.0 + late], itertools.repeat(12.0))
                feed.run(600.0)
                self.assertEqual(self.playback.rates[seen:], rates)
                self.live.stop()
                self.engine.answer()

    def test_a_nudge_is_said_as_it_starts_and_as_it_ends(self):
        # 2.13.4: the log says each nudge as it starts (its rate, why, the lag and the target)
        # and as it ends, at INFO, and with the detailed log each rate VLC is set to, so a
        # moment the viewer names lines up with the rate it played at.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready()
        with self.assertLogs("services.live.live_session", "DEBUG") as logs:
            feed.run(214.0)
        said = [(record.levelname, record.getMessage()) for record in logs.records]
        info = [text for level, text in said if level == "INFO"]
        starts = [text for text in info if text.startswith("Stay-live nudges the rate")]
        ends = [text for text in info if text.startswith("Stay-live's 1.03x nudge ends")]
        self.assertEqual(len(starts), 1)
        self.assertRegex(
            starts[0],
            r"^Stay-live nudges the rate to 1\.03x \d+\.\d s behind \(target 2\.5 s\): "
            r"behind the target\.$",
        )
        self.assertEqual(len(ends), 1)
        self.assertRegex(ends[0], r" ends \d+\.\d s behind \(target 2\.5 s\) after \d+ s\.$")
        rates = [text for level, text in said if level == "DEBUG" and "VLC's rate" in text]
        self.assertEqual(
            rates,
            ["VLC's rate is now 1.03x (was 1x).", "VLC's rate is now 1x (was 1.03x)."],
        )
        texts = [text for _, text in said]
        self.assertLess(texts.index(starts[0]), texts.index(rates[0]))  # the start, then its rate
        self.assertLess(texts.index(rates[0]), texts.index(ends[0]))
        self.assertLess(texts.index(ends[0]), texts.index(rates[-1]))  # it ends back at 1x

    def test_the_rate_lines_are_capped_each_minute(self):
        self.patch("_RATE_LINES", 1)
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready()
        with self.assertLogs("services.live.live_session", "DEBUG") as logs:
            feed.run(20.0)  # the nudge starts, then its rate (one step)
        texts = [record.getMessage() for record in logs.records]
        self.assertEqual(texts.count(live_session._RATE_CUT), 1)
        cut = texts.index(live_session._RATE_CUT)
        self.assertEqual(
            [text for text in texts[:cut] if "Stay-live" in text or "VLC's rate" in text],
            [texts[cut - 1]],
        )
        self.assertFalse(any("VLC's rate" in text for text in texts[cut + 1 :]))

    def test_a_burst_stay_live_takes_in_is_said(self):
        # 2.13.4: the source's burst as stay-live counts it (with its hysteresis), as it
        # changes, with what the helper measures then.
        sid = self.start()
        feed = Feed(self, sid, burst=10.0, edge=12.0, metered=True).ready()
        with self.assertLogs("services.live.live_session", "DEBUG") as logs:
            feed.run(60.0)
        said = [record.getMessage() for record in logs.records if "burst as" in record.getMessage()]
        self.assertEqual(
            said,
            [
                # With the detailed log, what the helper measures as it changes ...
                "The helper measures the source's burst as 10.0 s now (was 0.0 s).",
                # ... and once its hysteresis took it in, what stay-live counts.
                "Stay-live counts the source's burst as 10.0 s now (was 0.0 s; the helper "
                "measures 10.0 s).",
            ],
        )

    def test_segmented_hls_arrivals_change_the_rate_once_at_most(self):
        """Reported on a public HLS channel: every 7 s a batch of 6 s, every sixth
        12 s, so the lag saws by 6-12 s around a mean that wanders by itself. 2.0.x changed the
        rate 18 times in 5 minutes there. Now: at its target, the rate never changes; a second
        under it nothing either (2026-11-22: a steady source within 15% of its target, 1.05 s
        here; further short it is built back, `CalmBandTests`); and the indicator's text
        barely moves."""
        for edge, nudges in ((13.0, 0), (12.0, 0)):  # mean lags of 7.0 and 6.0 s (7 s target)
            with self.subTest(edge=edge):
                self.live = self.make()
                # Under Normal (the 7 s target 2.0.x had): Auto's learned target moves with
                # what the channel needs (LearnedTargetTests: one gentle build at most).
                sid = self.start(latency="normal")
                feed = Feed(self, sid, burst=7.0, edge=edge, hls=True).ready()
                feed.sizes = iter([12.0 if k % 6 == 5 else 6.0 for k in range(1000)])
                feed.run(300.0)
                rates = self.playback.rates
                self.assertEqual((changes(rates), reversals(rates)), (2 * nudges, nudges))
                self.assertTrue(all(0.97 <= rate <= 1.0 for rate in rates))
                shown = [state["shown"] for state in self.timelines[4 * 30 :]]
                text = sum(1 for a, b in zip(shown, shown[1:]) if a != b)
                self.assertLessEqual(text, 270 / 10)  # at most one change per 10 s
                self.assertEqual(len(self.playback.plays), 1)
                self.live.stop()
                self.engine.answer()

    def test_bursts_raise_the_target(self):
        # A source that reports its burst without being HLS (raw TS the helper measured).
        # Nothing as far back as the burst came within the ready timeout: from the oldest.
        self.live = self.make(ready_timeout_ms=50)
        self.ready(segments(0, 2), live_edge=4.0, burst=6.0)
        self.wait_until(lambda: self.playback.plays)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)  # lag 3.75 is under the 6 s burst: no catch-up
        self.assertEqual(self.timelines[-1]["target"], 6.0)
        self.assertEqual(self.playback.rates, [])
        # A mean lag of 1 s is under half a burst of room: after 3 s the start's room is
        # built, at 0.97x for 20 s at most (2.1; 2.0.1 built it at 0.95x until half
        # a burst, for minutes).
        for _ in range(25):
            self.step(0.25)
        self.assertEqual(self.playback.rates[:1], [0.97])  # in one step
        self.assertEqual(self.timelines[-1]["nudge"], 0.97)

    def test_a_frame_more_at_a_segments_close_is_no_burst_landing(self):
        # 2.1: the helper reports a batch's end at once, so the next batch's first
        # state (its last segment closing) moves the edge by one frame, 0.04 s, a moment
        # before the batch. Taken for the batch, it dropped the mean lag by a burst and, on a
        # public sparse-PCR channel, made the lag filter start afresh.
        sid = self.ready(segments(0, 7), live_edge=14.5, burst=10.0)
        self.playback.set_state(PlaybackState.PLAYING)
        for _ in range(39):  # 9.75 s: the mean lag holds while the next burst is due
            self.step(0.25)
        before = self.timelines[-1]["lag"]
        self.engine.buffer(sid, segments(0, 7), live_edge=14.54, burst=10.0)
        self.step(0.25)
        self.assertAlmostEqual(self.timelines[-1]["lag"], before, delta=0.1)
        self.engine.buffer(sid, segments(0, 12), live_edge=24.5, burst=10.0)  # the burst
        self.step(0.25)
        self.assertAlmostEqual(self.timelines[-1]["lag"], before, delta=0.3)

    def test_bursts_settle_without_rate_flapping(self):
        sid = self.start()
        feed = Feed(self, sid, burst=6.0, edge=12.0).ready().run(120.0)
        self.assertEqual(len(self.playback.plays), 1)  # no reopen
        rates = self.playback.rates
        self.assertLessEqual(changes(rates), 2)  # one nudge at most, ramped in and out
        self.assertLessEqual(reversals(rates), 1)
        self.assertEqual(rates[-1], 1.0)
        self.assertGreater(min(feed.before[-4:]), 2.0)  # headroom before every burst
        reported = [timeline["lag"] for timeline in self.timelines[-24:]]
        self.assertLess(max(reported) - min(reported), 0.5)  # the mean, not the sawtooth

    def test_bursts_settle_after_reopening_at_live(self):
        sid = self.start()
        feed = Feed(self, sid, burst=6.0, edge=60.0).ready().run(120.0)  # 60 s behind
        self.assertEqual(len(self.playback.plays), 2)  # one reopen at live, no loop
        rates = self.playback.rates
        self.assertLessEqual(changes(rates), 2)
        self.assertLessEqual(reversals(rates), 1)
        self.assertGreater(min(feed.before[-4:]), 2.0)

    def go_live_at_every_phase(self, burst, latency, *, step=0.5, jitter=0.0, seconds=60.0):
        """Go live at points through a burst (GOPs as long as a burst, the newest open).

        Per phase: the seconds the transport would show "behind live" (lag at least the
        target plus 1 s), the least lag before a burst, the rates set, the plays after Go
        live, and the target.
        """
        rows = []
        for phase in [i * step for i in range(int(burst / step))]:
            self.live = self.make()
            sid = self.start(latency=latency)
            feed = Feed(self, sid, burst=burst, gop=burst, jitter=jitter).ready()
            feed.run(0.25)
            self.live.seek_to(20.0)
            feed.run(3 * burst + phase)
            plays, rates, timelines = (
                len(self.playback.plays),
                len(self.playback.rates),
                len(self.timelines),
            )
            arrivals = len(feed.before)
            self.live.go_live()
            feed.sync()
            feed.run(seconds)
            target = self.timelines[-1]["target"]
            after = self.timelines[timelines:]
            rows.append(
                (
                    phase,
                    0.25 * sum(1 for t in after if t["lag"] >= target + 1.0),
                    min(feed.before[arrivals:]),
                    self.playback.rates[rates:],
                    len(self.playback.plays) - plays,
                    target,
                )
            )
            self.live.stop()
            self.engine.answer()
        return rows

    def test_go_live_on_bursts_keeps_the_buffer_at_every_phase(self):
        """GOPs of 2-6 s arriving whole: never below the target less a quarter second."""
        for burst in (2.0, 3.0, 4.0, 6.0):
            for latency in ("low", "normal", "stable"):
                rows = self.go_live_at_every_phase(burst, latency)
                for phase, behind, before, rates, plays, target in rows:
                    with self.subTest(burst=burst, latency=latency, phase=phase):
                        self.assertGreaterEqual(before, max(0.5, target - burst / 2 - 0.25))
                        self.assertEqual(plays, 1)
                        self.assertLessEqual(reversals(rates), 1)

    def test_go_live_on_jittery_bursts_never_stalls(self):
        """Arrivals up to a second early or late: the landing leaves room for them."""
        for burst in (2.0, 3.0, 4.0, 6.0):
            for latency in ("low", "normal", "stable"):
                if max(TARGETS[latency], burst) - burst / 2 - 0.25 <= 1.0:
                    continue  # Low at 2 s bursts: its target leaves under a second
                rows = self.go_live_at_every_phase(
                    burst, latency, step=1.0, jitter=1.0, seconds=120.0
                )
                for phase, _, before, _, _, _ in rows:
                    with self.subTest(burst=burst, latency=latency, phase=phase):
                        self.assertGreater(before, 0.0)

    def test_go_live_can_start_at_the_open_segment(self):
        sid = self.ready(segments(0, 10), live_edge=23.0, open_seq=10, burst=2.0)
        self.clock.now += 0.5  # half a second after the last burst landed
        # The open segment (from 20.0) gives a mean lag of 3.0 + 0.5 - 1.0 = 2.5: the target.
        self.live.go_live()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 10))
        self.assertEqual(self.live.position(), 20.0)

    def test_paused_sessions_stay_time_shifted(self):
        """No stay-live while paused, whatever reopened the stream; no catch-up after."""
        for burst in (0.0, 6.0):
            for scenario in ("near-live seek", "recovery", "disk failure"):
                with self.subTest(burst=burst, scenario=scenario):
                    self.live = self.make()
                    sid = self.start()
                    feed = Feed(self, sid, burst=burst).ready()
                    feed.run(1.0)
                    self.live.seek_to(30.0)
                    feed.run(1.0)
                    self.live.toggle_pause()
                    feed.run(1.0)
                    if scenario == "near-live seek":
                        self.live.seek_to(feed.edge - 0.5)
                    elif scenario == "recovery":
                        self.engine.up = False
                        self.engine.reset(sid)
                        self.engine.sessionFailed.emit(sid, "internal", "The helper died.")
                        feed.run(1.0)
                        self.engine.up = True
                        self.engine.available.emit(True)
                        feed.push()  # the reopened session's first state
                        self.engine.sessionReady.emit(sid)
                    else:
                        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
                        feed.push()  # the RAM ring's first state
                    feed.sync()
                    plays, rates = len(self.playback.plays), len(self.playback.rates)
                    feed.run(90.0)
                    self.assertEqual(len(self.playback.plays), plays)  # no reopen at live
                    self.assertEqual(len(self.playback.rates), rates)  # no rate while paused
                    self.assertEqual(self.timelines[-1]["mode"], "shifted")
                    self.assertTrue(self.timelines[-1]["paused"])
                    lag = self.timelines[-1]["lag"]
                    self.live.toggle_pause()
                    feed.run(20.0)
                    self.assertEqual(len(self.playback.rates), rates)  # no catch-up
                    self.assertEqual(self.timelines[-1]["mode"], "shifted")
                    self.assertAlmostEqual(self.timelines[-1]["lag"], lag, delta=0.5)
                    self.live.go_live()
                    feed.sync()
                    feed.run(1.0)
                    self.assertEqual(self.timelines[-1]["mode"], "live")
                    self.assertFalse(self.timelines[-1]["paused"])

    def test_catching_up_on_bursts_never_chatters(self):
        """Cases that chattered: from a far start, one way down to 1.0."""
        cases = [(6.0, 12.0, 5.0, 0.0, 1), (10.0, 40.0, 4.5, 0.0, 1)]  # burst, edge, first
        cases += [
            (burst, edge, first, 1.0, seed)  # arrivals jittered by up to a second
            for burst in (2.0, 6.0)
            for edge in (burst * 2 + 1, 16.0)
            for first in (0.5, burst - 0.25)
            for seed in (1, 2, 3)
        ]
        for burst, edge, first, jitter, seed in cases:
            with self.subTest(burst=burst, edge=edge, first=first, jitter=jitter, seed=seed):
                self.live = self.make()
                sid = self.start(latency="stable")
                feed = Feed(self, sid, burst=burst, edge=edge, first=first, jitter=jitter)
                feed.rng.seed(seed)
                feed.ready().run(120.0)
                self.assertLessEqual(reversals(self.playback.rates), 1)
                self.assertGreater(min(feed.before[5:]), 0.0)  # no underrun

    def test_bursty_lag_follows_a_pause_without_delay(self):
        sid = self.ready(segments(0, 30), live_edge=60.0, burst=6.0)
        self.live.seek_to(40.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.live.toggle_pause()
        self.playback.set_state(PlaybackState.PAUSED)
        before = self.timelines[-1]["lag"]
        edge = 60.0
        for tick in range(1, 49):  # 12 s paused, two bursts landing
            if tick % 24 == 0:
                edge += 6.0
                self.engine.buffer(sid, segments(0, int(edge // 2)), live_edge=edge, burst=6.0)
            self.step(0.25, media=0)
        # Paused, the mean lag grows with the wall clock, the transport's "behind live" too.
        self.assertAlmostEqual(self.timelines[-1]["lag"], before + 12.0, delta=0.3)

    def test_raw_ts_bursts_are_handled_as_hls_bursts_from_the_second_burst(self):
        """A measured channel (2.0.1): raw TS, 12 s at connect, then 10 s at once every
        10 s, measured as the helper does. From the second burst on: no stall shown between
        bursts, the burst is the target (never the 12 s backlog), no catch-up into the next
        gap and nothing starves; Go live keeps a burst's room."""
        sid = self.start()
        feed = Feed(self, sid, burst=10.0, edge=12.0, metered=True).ready()
        feed.run(10.0)  # the second burst lands at its end
        self.assertEqual(self.timelines[-2]["target"], TARGETS["normal"])  # not known yet
        self.assertEqual(self.timelines[-1]["target"], 10.0)
        timelines = len(self.timelines) - 1
        feed.run(60.0)
        after = self.timelines[timelines:]
        self.assertTrue(all(state["target"] == 10.0 for state in after))
        self.assertFalse(any(state["stalled"] for state in after))
        self.assertTrue(all(state["rate"] <= 1.05 for state in after))
        self.assertEqual(max(state["target"] for state in self.timelines), 10.0)
        self.assertEqual(len(self.playback.plays), 1)  # nothing reopened
        self.assertEqual(feed.starved_s, 0.0)
        arrivals = len(feed.before)
        self.live.go_live()
        feed.sync()
        feed.run(60.0)
        self.assertEqual(len(self.playback.plays), 2)
        # The mean lag lands at the target: about half a burst of room before every landing
        # (less the open time Go live allows for: this VLC opens at once).
        self.assertGreater(min(feed.before[arrivals + 1 :]), 10.0 / 2 - 0.25 - 0.5)
        self.assertFalse(any(state["stalled"] for state in self.timelines[timelines:]))
        self.assertEqual(feed.starved_s, 0.0)

    def test_a_steady_raw_ts_source_shows_a_hiccup_only_while_it_lasts(self):
        """30 s at connect, then real time with one 3 s hiccup: never taken for bursts."""
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=30.0, metered=True).ready()
        self.live.go_live()
        feed.sync()
        feed.run(20.0)
        feed.stalled = True
        feed.run(3.0)
        self.assertTrue(self.timelines[-1]["stalled"])  # "Waiting for the channel…" meanwhile
        self.assertFalse(self.timelines[-1]["reconnecting"])
        self.engine._snapshots[sid]["reconnecting"] = True  # the helper opens a new connection
        feed.run(0.5)
        self.assertTrue(self.timelines[-1]["reconnecting"])  # "Reconnecting…"
        self.engine._snapshots[sid]["reconnecting"] = False
        feed.stalled = False
        # The source sends again: after a reconnect, VLC (run dry) is held until what came
        # shows real time and its cushion (2 s at least) is back (2026-11-22: a reconnect's
        # trickle played in fits).
        feed.run(2.5)
        self.assertFalse(self.timelines[-1]["stalled"])
        timelines = len(self.timelines)
        feed.run(40.0)
        self.assertFalse(any(state["stalled"] for state in self.timelines[timelines:]))
        self.assertEqual({state["target"] for state in self.timelines}, {TARGETS["normal"]})
        self.assertEqual(feed.meter.burst_s, 0.0)

    def test_a_bursty_source_slows_a_little_to_build_its_room(self):
        """A bursty channel re-measured (2.0.1): 3.84 s at connect (in the helper's view),
        the first 10 s burst 8.5 s later, then 10 s every 10 s. Once the bursts are measured
        the position met the edge just before each burst; now it slows (2.1: once the burst
        counts, gently, then at 0.95x as it leaves under half a second of room) until half a
        burst of room is built, then plays at 1x, without flapping, and nothing starves after."""
        sid = self.start()
        feed = Feed(self, sid, burst=10.0, edge=3.84, first=8.5, metered=True).ready()
        feed.run(8.5)  # the first 10 s burst landed: its 8.5 s gap is the provisional burst
        first = len(self.timelines) - 1
        self.assertEqual(self.timelines[first]["target"], 8.5)
        feed.run(20.0)  # the third burst landed: two alike 10 s bursts
        self.assertEqual(self.timelines[-1]["target"], 10.0)
        timelines = len(self.timelines) - 1
        feed.run(150.0)
        after = self.timelines[timelines:]
        self.assertEqual(min(state["rate"] for state in after), 0.95)
        self.assertTrue(all(0.95 <= state["rate"] <= 1.0 for state in after))
        # From the first burst on: slowed once, then normal speed for good, no flapping, no
        # catch-up and no stall shown in the gaps.
        rates = self.playback.rates
        self.assertEqual((changes(rates), reversals(rates)), (2, 1))
        early = self.timelines[first:]
        self.assertTrue(all(0.95 <= state["rate"] <= 1.0 for state in early))
        self.assertFalse(any(state["stalled"] for state in early))
        self.assertGreaterEqual(min(state["target"] for state in early), 8.5)
        built = feed.before[-3:]  # the room when each of the last bursts landed
        self.assertGreaterEqual(min(built), 10.0 / 2 - 0.5)
        starved, arrivals = feed.starved_s, len(feed.before)
        feed.run(60.0)
        self.assertEqual(feed.starved_s, starved)  # the edge is never met again
        self.assertGreater(min(feed.before[arrivals:]), 4.0)
        self.assertEqual(self.timelines[-1]["rate"], 1.0)
        self.assertEqual(len(self.playback.plays), 1)

    def test_a_steady_source_never_slows(self):
        for edge in (3.0, 30.0):  # at its target, and behind it
            with self.subTest(edge=edge):
                self.live = self.make()
                sid = self.start()
                feed = Feed(self, sid, burst=0.0, edge=edge, metered=True).ready()
                feed.run(120.0)
                self.assertTrue(all(rate >= 1.0 for rate in self.playback.rates))
                self.assertTrue(all(state["rate"] >= 1.0 for state in self.timelines))

    def test_a_steady_source_that_paused_after_connect_is_not_bursty_for_long(self):
        """Found in 2.0.1: a steady source sends 4 s at connect, nothing for 12 s while it
        starts up, then real time. Its connect burst counts for its gap, at most 10 s, until a
        second burst confirms it, and none comes: steady again after 10 s (it was 12 s for
        36 s), so it never builds a burst's room (2.1: the burst does not count for stay-live
        before two bursts' worth; VLC, which played the connect burst out, builds Normal's
        room once), then a stall shows within the steady bound and Go live lands at the
        target, not ~17 s behind."""
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=4.0, first=12.0, metered=True).ready()
        feed.run(12.0)  # the source sends again: its connect burst counts for 10 s
        self.assertEqual(feed.meter.burst_s, 10.0)
        start = len(self.timelines)
        feed.run(10.5)
        self.assertEqual(feed.meter.burst_s, 0.0)
        self.assertTrue(all(state["target"] <= 10.0 for state in self.timelines[start:]))
        timelines = len(self.timelines)
        feed.run(60.0)
        after = self.timelines[timelines:]
        self.assertEqual({state["target"] for state in after}, {TARGETS["normal"]})
        self.assertFalse(any(state["stalled"] for state in after))
        # Normal's room, built once, never a 10 s burst's.
        self.assertEqual(changes(self.playback.rates), 2)
        self.assertEqual(self.timelines[-1]["rate"], 1.0)
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=0.5)
        feed.stalled = True
        feed.run(2.5)  # "Reconnecting…" after the steady bound (2 s), not a 10 s burst's 12 s
        self.assertTrue(self.timelines[-1]["stalled"])
        feed.stalled = False
        feed.run(5.0)
        self.live.go_live()
        feed.sync()
        feed.run(5.0)
        self.assertEqual(len(self.playback.plays), 2)
        # A segment start within a GOP (2 s) of the target, not ~17 s behind.
        self.assertLess(self.timelines[-1]["lag"], TARGETS["normal"] + 2.0)

    def test_bursts_measured_for_moments_move_neither_the_lag_nor_the_rate(self):
        """A raw TS source in ~1 s chunks that the helper measures as bursty for a few
        seconds at a time (one provider, measured in 2.1: 15 times in 5 minutes). 2.0.x moved
        the target and the lag formula with each, and changed the rate 40 times."""
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=3.0).ready()
        feed.run(30.0)
        lags, rates = [], len(self.playback.rates)
        for k in range(20):
            feed.burst = 3.2 if k % 2 else 0.0  # reported for 7 s, then not for 7 s
            feed.run(7.0)
            lags += [state["lag"] for state in self.timelines[-28:]]
        self.assertEqual(self.playback.rates[rates:], [])
        self.assertLess(max(lags) - min(lags), 0.5)
        self.assertEqual(len({state["shown"] for state in self.timelines[-4 * 140 :]}), 1)

    def test_no_rate_change_while_buffering(self):
        self.ready(segments(0, 2), live_edge=4.0)
        self.playback.set_state(PlaybackState.BUFFERING)
        self.step(0.25, media=0)
        self.assertEqual(self.playback.rates, [])

    def test_far_behind_reopens_at_live_once(self):
        sid = self.ready(segments(0, 20), live_edge=40.0)
        self.playback.set_state(PlaybackState.PLAYING)
        for k in range(1, 20):  # 40 s behind (> 2.5 + 20), the source sending on
            self.engine.buffer(sid, segments(0, 20), live_edge=40.0 + 0.25 * k)
            self.step(0.25)
        # Not within 5 s of the stream's open (its lag is not known before): then once.
        self.assertEqual(len(self.playback.plays), 1)
        self.engine.buffer(sid, segments(0, 20), live_edge=45.0)
        self.step(0.25)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 19))
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.go_live()  # the viewer's Go live a moment after it: merged, one open
        for _ in range(8):
            self.step(0.25)
        self.assertEqual(len(self.playback.plays), 2)

    def test_a_reopen_the_tick_retried_is_merged_with_a_go_live(self):
        """Stay-live's reopen at live could not open (no stream from
        the helper for a moment) and the tick made it later, but not as a reopen: a Go live
        right after it opened a second time."""
        sid = self.ready(segments(0, 20), live_edge=40.0)
        self.playback.set_state(PlaybackState.PLAYING)
        for k in range(1, 20):  # 40 s behind; not within 5 s of the open
            self.engine.buffer(sid, segments(0, 20), live_edge=40.0 + 0.25 * k)
            self.step(0.25)
        self.assertEqual(len(self.playback.plays), 1)
        self.engine.up = False  # the helper serves no stream for a moment
        self.engine.buffer(sid, segments(0, 20), live_edge=45.0)
        self.step(0.25)  # stay-live reopens at live: it cannot yet
        self.assertEqual(len(self.playback.plays), 1)
        self.engine.up = True
        self.step(0.25)  # the tick makes it
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 19))
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.live.go_live()  # the viewer's Go live a moment after it: merged, one open
        for _ in range(8):
            self.step(0.25)
        self.assertEqual(len(self.playback.plays), 2)

    def test_a_recovery_or_the_ram_ring_opens_even_just_after_a_reopen(self):
        # The merge (one open, not two) is for the Go live button and a seek to the edge:
        # a helper's restart and the RAM ring after a disk failure always open.
        for case in ("recovery", "disk"):
            with self.subTest(case=case):
                self.live = self.make()
                sid = self.ready(segments(0, 20), live_edge=40.0)
                self.playback.set_state(PlaybackState.PLAYING)
                for k in range(1, 22):  # far behind: stay-live reopens at live after 5 s
                    self.engine.buffer(sid, segments(0, 20), live_edge=40.0 + 0.25 * k)
                    self.step(0.25)
                self.assertEqual(len(self.playback.plays), 2)
                self.playback.set_state(PlaybackState.PLAYING)
                if case == "recovery":
                    self.engine.sessionFailed.emit(sid, "internal", "The helper died.")
                    self.engine.buffer(sid, segments(0, 20), live_edge=46.0)
                    self.engine.sessionReady.emit(sid)
                else:
                    self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
                    self.engine.buffer(sid, segments(10, 13, start=20.0), live_edge=46.0)
                self.assertEqual(len(self.playback.plays), 3)

    def test_a_catch_up_from_far_behind_goes_on_through_stalls(self):
        """A stall while catching up from far behind ended the catch-up (it
        counted as trouble, the cushion having existed), and it started again 3 s later, at
        every stall; a gentle one spent the budget and left the lag behind. A steady source
        20 s behind with three 3 s stalls: one catch-up, as in 4577a9e."""
        for latency in ("normal", AUTO):
            with self.subTest(latency=latency):
                self.live = self.make()
                sid = self.start(latency=latency)
                feed = Feed(self, sid, burst=0.0, edge=20.0).ready()
                for _ in range(3):  # each one while still far behind (Auto raises its target)
                    feed.run(10.0)
                    feed.stalled = True
                    feed.run(3.0)
                    feed.stalled = False
                feed.run(240.0)
                rates = self.playback.rates
                self.assertLessEqual(changes(rates), 2)
                self.assertTrue(all(rate >= 1.0 for rate in rates))  # never slowed down
                self.assertEqual(len(self.playback.plays), 1)
                self.live.stop()
                self.engine.answer()

    def test_go_live_then_a_backlog_is_one_open_not_two(self):
        """One provider (2.1): after a stall it sent 21 s at once just after the
        viewer's Go live, and stay-live reopened at live 1.2 s later, measuring the new lag
        against the old position. Now an open waits for VLC to play it and 5 s before another
        reopen at live, so a Go live and stay-live's reopen are never two opens in a row."""
        sid = self.ready(segments(0, 30), live_edge=60.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.live.seek_to(16.0)  # time-shifted, 44 s behind
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        plays = len(self.playback.plays)
        self.live.go_live()  # the viewer's Go live
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.buffer(sid, segments(0, 40), live_edge=81.0)  # a backlog lands at once
        for k in range(1, 19):  # 4.5 s, the source sending on
            self.engine.buffer(sid, segments(0, 40), live_edge=81.0 + 0.25 * k)
            self.step(0.25)
        self.assertEqual(len(self.playback.plays), plays + 1)  # no second open
        for k in range(19, 41):
            self.engine.buffer(sid, segments(0, 40), live_edge=81.0 + 0.25 * k)
            self.step(0.25)
        self.assertLessEqual(len(self.playback.plays), plays + 2)  # then at most one more

    def test_latency_change_moves_the_target(self):
        self.ready(segments(0, 2), live_edge=4.0)
        self.live.set_latency("stable")
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.playback.rates, [])
        self.assertEqual(self.timelines[-1]["target"], 6.0)


def spans_at(*starts, end=20.0):
    """Closed spans from (start, start quality) pairs, oldest first, the last up to `end`."""
    ends = [start for start, _ in starts[1:]] + [end]
    return [
        Span(k, start, stop, False, quality)
        for k, ((start, quality), stop) in enumerate(zip(starts, ends))
    ]


class SafeJumpTests(LiveSessionCase):
    """Safe jumps (2.1): Go live, stay-live's reopen at live and seeks open where
    playback starts cleanly (a keyframe, else an intra picture; a start without either only
    when nothing else is in reach, which a debug log says), and far behind one such jump
    replaces a long 1.10x catch-up, never two within a minute."""

    def go_live_over(self, *starts, video=None):
        """Go live over closed spans starting at `starts` ((start, quality), oldest first) up
        to a live edge at 20.0 (each lag once VLC plays it: 20.5 less its start); the URL
        opened and what the session logged at debug level."""
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.engine.buffer(sid, spans_at(*starts), live_edge=20.0, video=video)
        log = mock.Mock()
        with mock.patch.object(live_session, "_LOG", log):
            self.live.go_live()
        debug = " ".join(str(call.args[0]) for call in log.debug.call_args_list)
        return self.playback.plays[-1][0], self.engine.stream_url(sid, 0)[:-4], debug

    def test_go_live_prefers_a_keyframe_then_an_intra_picture_never_a_start_without(self):
        cases = (
            # A keyframe within the band (3.0 s) over an intra picture at the target.
            (((0.0, "none"), (17.5, "key"), (18.0, "open"), (18.4, "none")), 1),
            # An intra picture at the target (3.0) over a keyframe beyond the band (4.1).
            (((0.0, "none"), (16.4, "key"), (17.5, "open"), (17.9, "none")), 2),
            # The keyframe 2 s further back (4.5) over a start without one at the target.
            (((0.0, "none"), (16.0, "key"), (18.0, "none")), 1),
        )
        for starts, seq in cases:
            with self.subTest(starts=starts):
                self.live = self.make()
                url, base, debug = self.go_live_over(*starts)
                self.assertEqual(url, f"{base}{seq}.ts")
                self.assertNotIn("keyframe", debug)

    def test_with_only_starts_without_a_keyframe_go_live_takes_the_targets_and_says_so(self):
        starts = ((0.0, "none"), (16.0, "none"), (18.0, "none"))
        url, base, debug = self.go_live_over(*starts)
        self.assertEqual(url, f"{base}2.ts")  # 2.5 s: the target's
        self.assertIn("keyframe", debug)
        # An audio-only stream has nothing else to start at: nothing to say.
        self.live = self.make()
        url, base, debug = self.go_live_over(*starts, video=False)
        self.assertEqual(url, f"{base}2.ts")
        self.assertNotIn("keyframe", debug)

    def test_a_seek_opens_where_playback_starts_cleanly(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        kinds = ("key", "none", "none", "open", "key", "none", "none", "none", "none", "none")
        spans = [Span(k, 2.0 * k, 2.0 * k + 2.0, False, kind) for k, kind in enumerate(kinds)]
        self.engine.buffer(sid, spans, live_edge=20.0)
        for t, seq in (
            (0.5, 0),  # a keyframe start holds it
            (5.0, 0),  # no clean start holds it: the one before it (never after)
            (6.5, 3),  # an intra picture holds it (the keyframe start after it waits)
            (7.9, 3),
            (13.0, 4),  # the clean start before it, 5 s back
        ):
            with self.subTest(t=t):
                self.live.seek_to(t)
                self.assertEqual(self.playback.plays[-1], self.stream(sid, seq))
        # Nothing clean at or before it within 10 s: a clean start just after it (2 s).
        spans = [Span(k, 2.0 * k, 2.0 * k + 2.0, False, "none") for k in range(10)]
        spans[6] = Span(6, 12.0, 14.0, False, "key")
        self.engine.buffer(sid, spans, live_edge=20.0)
        self.live.seek_to(10.5)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 6))

    def gop20(self):
        """A keyframe every 20 s, a forced cut ("none") 10 s after each, to 100 s."""
        sid = self.ready(segments(0, 10, length=10.0), live_edge=100.0)
        kinds = ("key", "none")
        spans = [Span(k, 10.0 * k, 10.0 * k + 10.0, False, kinds[k % 2]) for k in range(10)]
        self.engine.buffer(sid, spans, live_edge=100.0)
        return sid

    def play(self, seconds):
        self.playback.set_state(PlaybackState.PLAYING)
        for _ in range(round(seconds / 0.25)):
            self.clock.now += 0.25
            self.playback.ms += 250
            self.live._tick()

    def test_back_steps_on_long_keyframe_intervals_always_move_back(self):
        # 20 s GOPs, playing at 42: ← asked for 32 (no clean start there), and the
        # keyframe at 40, 8 s on, won every time: four presses, four opens at 40.
        sid = self.gop20()
        self.live.seek_to(45.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 4))  # from 40
        landed = []
        for _ in range(4):
            self.play(2.0)
            before = self.live.position()
            self.live.seek_relative(-10.0)
            landed.append(self.live.position())
            self.assertLess(landed[-1], before - 5.0)  # back, roughly 10 s each
        self.assertEqual(landed, [30.0, 20.0, 10.0, 0.0])

    def test_a_forward_step_never_lands_at_or_behind_where_it_plays(self):
        sid = self.gop20()
        self.live.seek_to(41.0)
        self.play(1.0)  # at 42
        self.live.seek_relative(10.0)  # 52: the start after it is a forced cut
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 5))  # not back at 40
        self.assertEqual(self.live.position(), 50.0)

    def test_an_evicted_position_reopens_no_earlier_than_the_margin(self):
        # A keyframe at the oldest point, starts without one after it: the reopen a margin
        # past the oldest point went back to it, which the next eviction may beat.
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        spans = [Span(50, 100.0, 102.0, False, "key")]
        spans += [Span(50 + k, 100.0 + 2 * k, 102.0 + 2 * k, False, "none") for k in range(1, 6)]
        self.engine.buffer(sid, spans, live_edge=112.0)
        self.playback.set_state(PlaybackState.ENDED)
        self.playback.ended.emit()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 53))  # holding 106
        self.assertEqual(self.notices, [REWOUND])

    def test_on_an_audio_only_stream_far_behind_jumps(self):
        # Every start is "none" there, so it never jumped (1.10x every time).
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        none = [Span(s.seq, s.start, s.end, False, "none") for s in self.engine.spans(sid)]
        self.engine.buffer(sid, none, live_edge=feed.edge, open_seq=2, video=False)
        feed.push = lambda: self.engine.buffer(  # every state: audio only
            sid,
            [Span(k, 2.0 * k, 2.0 * k + 2.0, False, "none") for k in range(int(feed.edge // 2))],
            live_edge=feed.edge,
            open_seq=int(feed.edge // 2),
            open_quality="none",
            video=False,
        )
        feed.run(65.0)
        self.assertIsNotNone(self.far_behind(feed, 10.0))
        feed.run(20.0)
        self.assertEqual(self.playback.rates, [])

    def test_go_live_lands_where_stay_live_then_measures_it(self):
        # Measured on a sparse-PCR channel (8 landings): Go live and jumps landed
        # 1.7-2.3 s off their pick either way. The pick read the mean lag from the arrival
        # now (the helper's 12 s target duration; the batches were 10 s, some 6 s apart),
        # stay-live from the lag filter's mean over a dozen of them. The pick reads the
        # filter's mean edge too, once it has one.
        real = StayLive.landed
        spy = mock.patch.object(StayLive, "landed", autospec=True, side_effect=real)
        landed = self.enterContext(spy)
        for phase in (0.0, 1.5, 3.0, 4.5, 6.0, 7.5, 9.0):
            with self.subTest(phase=phase):
                self.live = self.make()
                sid = self.start(latency=AUTO)
                # Batches 7-13 s apart (no stall: one would restart the filter's mean).
                feed = Feed(self, sid, burst=10.0, edge=40.0, hls=True, jitter=3.0, seed=3)
                feed.ready(backlog_after_start=False)
                feed.burst = 12.0  # reported: the playlist's target duration
                feed.run(60.0 + phase)
                self.live._open_s = 0.0  # VLC opens at once here
                self.live.go_live()
                feed.sync()
                predicted = landed.call_args.args[1] + self.live._target(self.live._snapshot())
                feed.run(8.0)
                # The mean wanders a little as batches land (before: up to 2.2 s off).
                self.assertAlmostEqual(self.timelines[-1]["lag"], predicted, delta=0.6)
                self.live.stop()
                self.engine.answer()

    def test_what_landings_miss_by_is_learned_for_the_tune(self):
        # Measured after the pick read the filter's mean: 8 landings on a
        # sparse-PCR channel, every one 0.1-0.7 s short (mean 0.3). Learned from each clean
        # landing (picked while playing, then 8 s at 1x), half of it at a time, bounded; and
        # afresh at each tune (not kept with the channel).
        real = StayLive.landed
        landed = self.enterContext(
            mock.patch.object(StayLive, "landed", autospec=True, side_effect=real)
        )
        for lead, latency, settled in ((0.4, "normal", 0.1), (3.0, "stable", 1.6)):
            with self.subTest(lead=lead):
                self.live = self.make()
                sid = self.start(latency=latency)
                feed = Feed(self, sid, burst=0.0, edge=12.0).ready(backlog_after_start=False)
                feed.lead = lead  # VLC's clock reads this much ahead after each open
                feed.run(20.0)
                errors = []
                for _ in range(5):
                    self.live.go_live()
                    feed.sync()
                    target = self.live._target(self.live._snapshot())
                    predicted = landed.call_args.args[1] + target
                    feed.run(15.0)
                    errors.append(self.timelines[-1]["lag"] - predicted)
                self.assertLess(errors[0], -lead + 0.15)  # the first misses by all of it
                self.assertLess(abs(errors[-1]), settled)  # later ones by less (bounded)
                self.assertLessEqual(abs(self.live._land_offset), live_session._LAND_OFFSET_MAX_S)
                self.assertLess(self.live._land_offset, -0.1)  # learned
                self.start(latency=latency)  # a re-tune of the same channel, the same session
                self.assertEqual(self.live._land_offset, 0.0)
                self.live.stop()
                self.engine.answer()

    def test_only_the_picks_own_error_is_learned(self):
        # A 5 s backlog 5.5 s after a Go live (no stall) was learned as a miss
        # (+1.5 s, the cap), and picks right after the lag filter started afresh (a stall's
        # end, a step, a burst reclassified: when jumps happen) taught it its own wander.
        for case in ("a step inside the check", "a pick right after a restart"):
            with self.subTest(case=case):
                self.live = self.make()
                sid = self.start()
                feed = Feed(self, sid, burst=0.0, edge=12.0).ready(backlog_after_start=False)
                feed.run(30.0)
                if case == "a pick right after a restart":
                    feed.stalled = True  # the filter starts afresh once it sends again
                    feed.run(3.0)
                    feed.stalled = False
                    feed.run(3.0)
                self.live.go_live()
                feed.sync()
                if case == "a step inside the check":
                    feed.run(5.5)
                    feed.edge += 5.0  # a reconnect's backlog, at once
                    feed.push()
                feed.run(15.0)
                self.assertEqual(self.live._land_offset, 0.0)
                self.live.stop()
                self.engine.answer()

    def test_a_tune_then_a_higher_latency_is_built_to_it(self):
        # The start's build and what it accepts are for the start's own shortfall: Normal to
        # Stable 30 s after a tune at the target was built for 20 s, then 3.0 s behind a 6 s
        # target was accepted for good.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=12.0).ready(backlog_after_start=False)
        feed.run(30.0)
        self.live.set_latency("stable")
        feed.run(300.0)
        self.assertEqual((min(self.playback.rates), changes(self.playback.rates)), (0.97, 2))
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["stable"], delta=0.5)

    def test_a_backlog_inside_the_check_on_a_bursty_source_teaches_nothing(self):
        # On a bursty source a backlog under its burst moves the lag
        # filter's level without starting it afresh (a step there is beyond the burst); 5 s
        # 5.5 s into the check taught +1.78. The check is dropped on such a step, and what the
        # filter's mean edge moved meanwhile is no miss of the pick's either.
        cases = (
            (7.0, True, 5.0, 5.5, False),
            (7.0, True, 6.5, 5.5, False),
            (10.0, False, 6.0, 5.5, False),
            (7.0, True, 5.0, 1.0, True),  # on a filter that settled a moment ago
            (6.0, True, 6.0, 3.0, True),
        )
        for burst, hls, step, at, fresh in cases:
            with self.subTest(burst=burst, step=step, at=at, fresh=fresh):
                self.live = self.make()
                sid = self.start()
                feed = Feed(self, sid, burst=burst, edge=40.0, hls=hls)
                feed.ready(backlog_after_start=False)
                self.live._open_s = 0.0
                feed.run(40.0)
                if fresh:  # the filter starts afresh after a stall, and has just settled
                    feed.stalled = True
                    feed.run(burst + 3.0)
                    feed.stalled = False
                    feed.run(20.0)
                else:
                    feed.run(20.0)
                self.live.go_live()
                feed.sync()
                feed.run(at)
                feed.edge += step
                feed.push()
                feed.run(15.0)
                self.assertLess(abs(self.live._land_offset), 0.05)
                self.live.stop()
                self.engine.answer()

    def test_go_live_then_a_higher_latency_is_built_as_without_it(self):
        # After a Go live the shortfall a higher target left was tolerated for
        # good (2.0 s behind a 6 s target for 5 minutes).
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=12.0).ready(backlog_after_start=False)
        feed.run(30.0)
        self.live.go_live()
        feed.sync()
        feed.run(20.0)
        self.live.set_latency("stable")
        feed.run(300.0)
        self.assertEqual(min(self.playback.rates), 0.97)
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["stable"], delta=1.0)

    def test_stay_live_hears_when_a_stall_ends(self):
        # Seen on a public sparse-PCR channel: Go live during a stall that went on after it
        # left the lag 7 s short; that is the source's step, not the pick's (no tolerance).
        stepped = self.enterContext(mock.patch.object(StayLive, "source_stepped", autospec=True))
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.run(10.0)
        feed.stalled = True
        self.live.go_live()
        feed.sync()
        feed.run(5.0)
        self.assertFalse(stepped.called)
        feed.stalled = False
        feed.run(1.0)
        self.assertEqual(stepped.call_count, 1)

    def test_a_jump_that_lands_short_changes_no_rate(self):
        # Each jump on a sparse-PCR channel read 1.2-1.4 s short once VLC played,
        # and 0.97x for 20 s followed (six rate changes).
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.run(66.0)  # (the phase where the pick is at the target: 2.65 s)
        self.live._open_s += 1.3  # VLC opens at once: the jump lands 1.1-1.3 s short of it
        self.assertIsNotNone(self.far_behind(feed, 10.0))
        feed.run(120.0)
        self.assertEqual(self.playback.rates, [])  # before: 0.97x for 20 s
        lag = self.timelines[-1]["lag"]
        self.assertLess(lag, TARGETS["normal"] - 0.9)  # short, as it landed
        self.assertGreater(lag, 0.5)  # with room: no 0.95x

    def test_a_seek_with_no_clean_start_near_opens_where_it_was_asked_and_says_so(self):
        sid = self.ready(segments(0, 20), live_edge=40.0)
        spans = [
            Span(k, 2.0 * k, 2.0 * k + 2.0, False, "key" if k == 0 else "none") for k in range(20)
        ]
        self.engine.buffer(sid, spans, live_edge=40.0)
        log = mock.Mock()
        with mock.patch.object(live_session, "_LOG", log):
            self.live.seek_to(25.0)  # the keyframe at 0 is 25 s away
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 12))
        debug = " ".join(str(call.args[0]) for call in log.debug.call_args_list)
        self.assertIn("keyframe", debug)

    def far_behind(self, feed, step):
        """VLC `step` seconds further behind as a stall leaves it (a jump's case: a backlog is
        caught up instead, 2026-11-22): the source sends nothing until VLC has waited `step`
        s, then comes back at live (what it would have sent is gone; the live edge kept real
        time); then 0.25 s at a time until a new open, at most 30 s. Returns when it opened
        (None: it did not)."""
        plays = len(self.playback.plays)
        lag = self.timelines[-1]["live_edge"] - self.timelines[-1]["position"]
        feed.stalled = True
        feed.run(lag + step)  # VLC plays out what it had, then waits `step`
        feed.stalled = False
        feed.edge += lag + step
        feed.push()
        for _ in range(120):
            feed.run(0.25)
            if len(self.playback.plays) > plays:
                return self.clock.now
        return None

    def test_far_behind_one_jump_replaces_the_catch_up(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        self.assertEqual(self.playback.plays, [self.stream(sid, 2)])  # at the target
        feed.run(65.0)  # past the tune's minute
        at = self.far_behind(feed, 10.0)
        self.assertIsNotNone(at)
        feed.run(30.0)
        self.assertEqual(len(self.playback.plays), 2)
        self.assertEqual(self.playback.rates, [])  # no catch-up: never another rate
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=0.5)

    def test_a_restarting_source_takes_its_lag_back_at_its_restarts_not_by_a_jump(self):
        # 2.8.5: a raw TS source restarting every ~20 s; 10 s of backlog lands at once
        # (drift). No jump, no rate: its next restart is asked to take it back.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.restarts = 2
        feed.run(65.0)
        self.assertEqual(self.engine.junctions, [])  # at the target: nothing to ask
        feed.restarts = 3
        feed.edge += 10.0
        feed.push()
        feed.run(30.0)
        self.assertEqual(len(self.playback.plays), 1)  # no jump
        self.assertEqual(self.playback.rates, [])  # no catch-up
        asked = [seconds for s, seconds in self.engine.junctions if s == sid]
        self.assertTrue(asked)
        self.assertAlmostEqual(asked[-1], 10.0, delta=1.0)
        # The next restart took it: the helper is told 0 (an ask that came while it was held
        # goes too), and asked afresh only once the lag filter, started afresh, settled.
        feed.restarts, feed.steered = 4, 1
        feed.push()
        feed.run(5.0)
        self.assertEqual(self.engine.junctions[-1], (sid, 0.0))
        asks = len(self.engine.junctions)
        feed.run(15.0)
        self.assertGreater(len(self.engine.junctions), asks)  # (the fake took nothing)

    def test_what_was_asked_stands_through_the_silence_before_a_restart(self):
        # The provider falls silent before each restart: the stall must not take the ask
        # back (it did, seen live, at every restart meant to take it).
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.restarts = 2
        feed.run(20.0)
        feed.restarts = 3
        feed.edge += 10.0
        feed.push()
        feed.run(20.0)
        asked = self.engine.junctions[-1][1]
        self.assertGreater(asked, 8.0)
        feed.stalled = True
        feed.run(8.0)
        self.assertEqual(self.engine.junctions[-1], (sid, asked))

    def test_restarts_three_minutes_ago_steer_no_more(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.restarts = 2
        feed.run(125.0)  # two minutes without a quick restart (seen live): still steering
        self.assertTrue(self.live._stay.junctions)
        feed.run(60.0)  # the last restart was seen at the start: over three minutes ago
        self.assertFalse(self.live._stay.junctions)
        at = self.far_behind(feed, 10.0)
        self.assertIsNotNone(at)  # a jump, as before

    def test_a_paused_restarting_source_asks_nothing(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.restarts = 2
        feed.run(20.0)
        feed.restarts = 3
        feed.edge += 10.0
        feed.push()
        feed.run(20.0)
        self.assertGreater(self.engine.junctions[-1][1], 0.0)
        self.live.toggle_pause()
        feed.run(1.0)
        self.assertEqual(self.engine.junctions[-1], (sid, 0.0))

    def test_again_within_a_minute_it_catches_up_then_jumps_once_the_minute_passed(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.run(65.0)
        first = self.far_behind(feed, 10.0)
        feed.run(5.0)
        self.assertIsNone(self.far_behind(feed, 14.0))  # within the minute: no open ...
        self.assertEqual(max(self.playback.rates), 1.10)  # ... but a catch-up
        for _ in range(4 * 15):
            feed.run(0.25)
            if len(self.playback.plays) == 3:
                break
        # The catch-up's rest: one jump, a minute after the first.
        self.assertEqual(len(self.playback.plays), 3)
        self.assertGreaterEqual(self.clock.now - first, 60.0)
        self.assertEqual(self.playback.rates[-1], 1.0)
        feed.run(30.0)
        self.assertEqual(len(self.playback.plays), 3)

    def test_a_landing_a_long_keyframe_interval_above_the_target_never_gets_1_10(self):
        """One keyframe every 10 s (the 1-stream raw-TS provider's 4K
        channel), the tune 9.7 s above the target (the newer keyframe just short of the
        floor): nudged gently for its minute, then 1.10x; since 2.1, gently, then one jump
        on a keyframe that helps. Since 2026-11-22 its nudge goes on to the target: no jump
        (on that channel each open lands with a backlog of its own again)."""
        self.live._open_s = 0.0  # VLC opens at once here: the landing is the lag picked
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=22.2, gop=10.0).ready(backlog_after_start=False)
        self.assertEqual(self.playback.plays, [self.stream(sid, 1)])  # 12.2 s behind
        feed.run(420.0)
        self.assertEqual(len(self.playback.plays), 1)
        self.assertEqual((max(self.playback.rates), changes(self.playback.rates)), (1.03, 2))
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.0)
        self.assertEqual(feed.starved_s, 0.0)

    def test_go_live_right_after_stay_lives_jump_opens_nothing_more(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=6.0).ready(backlog_after_start=False)
        feed.run(65.0)
        self.assertIsNotNone(self.far_behind(feed, 10.0))
        feed.run(1.0)
        self.live.go_live()  # the viewer's, a second after it: merged
        feed.run(30.0)
        self.assertEqual(len(self.playback.plays), 2)


class RateHealthTests(LiveSessionCase):
    """2.0.2: on some channels VLC cannot play at any rate but 1x; its position crawls (4.5 s
    of media in 37 s, measured). Stay-live sees it within its window (3 s counted, from two
    seconds after VLC plays) and keeps that channel at 1x: no rate change and no jump after.
    Since 2.1 the window runs from VLC's first step after counting starts to a step at
    least 3 s on and two steps later; this simulated crawl steps every 2 s, so it is seen 6 s
    after the rate changed (2.0.2 judged each tick: 3 s)."""

    def test_a_bursty_channel_that_cannot_slow_down_plays_at_normal_speed(self):
        # The measured channel: 10 s segments and 8 s buffered at the start, so stay-live
        # slows down (after 3 s); in 2.0.1 VLC crawled and stay-live jumped to live twice.
        # (2.1: such a start comes only after the ready timeout, its room built at
        # 0.97x.)
        self.live = self.make(ready_timeout_ms=50)
        sid = self.start()
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            feed = Feed(self, sid, burst=10.0, edge=8.0, crawl=True).ready()
            self.wait_until(lambda: self.playback.plays)
            feed.run(10.0)
            rates = list(self.playback.rates)
            self.assertEqual((rates[0], rates[-1], changes(rates)), (0.97, 1.0, 2))
            slowed = [state for state in self.timelines if state["rate"] != 1.0]
            self.assertLessEqual(len(slowed) * 0.25, 6.0 + 0.25)  # its first window
            feed.run(120.0)
        self.assertEqual(self.playback.rates, rates)  # never changed again
        self.assertEqual(len(self.playback.plays), 1)  # and no jump to live
        self.assertEqual(self.timelines[-1]["rate"], 1.0)
        # Said once (shown when not), beside stay-live's own lines about its nudge (2.13.4).
        said = [line for line in logs.output if "Stay-live" not in line]
        self.assertEqual(len(said), 1, logs.output)
        for line in logs.output:
            self.assertNotIn("provider.example", line)
            self.assertNotIn("://", line)

    def test_a_steady_channel_that_cannot_catch_up_plays_at_normal_speed(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=12.0, crawl=True).ready().run(10.0)
        rates = list(self.playback.rates)
        self.assertEqual((rates[0], rates[-1], changes(rates)), (1.1, 1.0, 2))  # far: 1.10x
        self.assertGreater(self.timelines[-1]["lag"], TARGETS["normal"] + 8.0)  # far behind
        feed.run(120.0)
        self.assertEqual(self.playback.rates, rates)
        # 2.1: far behind, once a minute passed since the tune, one jump
        # to live, which changes no rate (before, it stayed far behind until 20 s beyond).
        self.assertEqual(len(self.playback.plays), 2)
        self.assertLess(abs(self.timelines[-1]["lag"] - TARGETS["normal"]), 1.0)

    def test_a_channel_that_plays_any_rate_keeps_stay_live_as_before(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=12.0).ready().run(120.0)
        rates = list(self.playback.rates)
        self.assertEqual((max(rates), rates[-1], changes(rates)), (1.10, 1.0, 2))  # far behind
        feed.edge += 6.0  # a backlog arrives: behind again, and caught up again (gently)
        feed.push()
        feed.run(240.0)
        after = self.playback.rates[len(rates) :]
        self.assertEqual((max(after), after[-1], changes(after)), (1.03, 1.0, 2))
        self.assertFalse(self.live._stay.rate_locked)
        self.assertEqual(len(self.playback.plays), 1)

    def test_vlc_waiting_out_a_timestamp_jump_is_not_taken_for_a_crawl(self):
        """2.8.8: at a forward timestamp jump the helper left out of its timeline (`breaks`)
        VLC's clock stood still as long as the jump, with media ahead and saying Playing:
        stay-live read it as a crawl to 21% and kept the channel at 1x for a day."""
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=12.0).ready().run(6.0)
        self.assertGreater(self.playback.rates[-1], 1.0)  # catching up
        where = feed.position + 2.0
        feed.reported = [(where, 6.0)]
        feed.jump_at, feed.jump_by = where, 6.0
        while feed.position < where:
            feed.run(Feed.DT)
        feed.frozen_until = self.clock.now + 6.0  # VLC waits out the jump
        feed.run(30.0)
        self.assertFalse(self.live._stay.rate_locked)

    def test_vlc_waiting_at_the_live_edge_is_not_taken_for_a_crawl(self):
        """VLC meets the edge before the next burst and waits there, its clock standing still
        while it reports Playing (libVLC 3), as stay-live builds the room: no crawl. (2.1: a
        start this short comes only after the ready timeout.)"""
        self.live = self.make(ready_timeout_ms=50)
        sid = self.start()
        feed = Feed(self, sid, burst=10.0, edge=3.0, starved=PlaybackState.PLAYING).ready()
        self.wait_until(lambda: self.playback.plays)
        feed.run(30.0)
        self.assertGreater(feed.starved_s, 5.0)  # it waited at the edge for the first burst
        self.assertLess(min(self.playback.rates), 1.0)  # building the room
        self.assertFalse(self.live._stay.rate_locked)


class HlsRateTests(LiveSessionCase):
    """2.0.2: an HLS source changes speed as any other (the measured crawl was not the rate;
    rate health still guards it), and a speed the user chooses applies."""

    def test_behind_the_target_it_catches_up(self):
        sid = self.start()
        Feed(self, sid, burst=6.0, edge=12.0, hls=True).ready().run(120.0)
        self.assertEqual(max(self.playback.rates), 1.03)
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.assertEqual(len(self.playback.plays), 1)

    def test_short_of_its_room_it_waits_until_a_start_is_far_enough_back(self):
        # The measured channel's shape: 10 s segments and 8 s buffered at the start. 2.0.1
        # started there and slowed to 0.95x. 2.1 waits for a start as far back as
        # the 10 s target (its mean over a batch); the ready timeout comes first: from the
        # oldest then, 9.5 s behind once playing, 8.5 s of room to the next batch.
        sid = self.start(latency=AUTO)
        feed = Feed(self, sid, burst=10.0, edge=8.0, hls=True).ready()
        feed.run(5.75)
        self.assertEqual(self.playback.plays, [])
        self.assertEqual(self.notices, [LOADING])
        self.live._on_ready_timeout()  # 6 s after the start (a QTimer in the app)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 0))
        feed.run(60.0)
        self.assertEqual(feed.starved_s, 0.0)
        self.assertTrue(all(rate >= 0.97 for rate in self.playback.rates))

    def test_a_crawl_at_another_rate_still_locks_1x(self):
        sid = self.start()
        Feed(self, sid, burst=6.0, edge=12.0, hls=True, crawl=True).ready().run(30.0)
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.assertTrue(self.live._stay.rate_locked)


class RestartTests(LiveSessionCase):
    """2.0.2: after VLC ran dry at the live edge it needs a moment to restart: it
    refills its caching while its clock stands still and libVLC 3 says Playing. That restart
    is no crawl: it never locks 1x or plays directly, on jittery raw TS or HLS."""

    def test_a_frozen_restart_after_running_dry_is_no_crawl(self):
        sources = ((False, 2.0, 1.0), (True, 6.0, 3.5), (True, 4.0, 2.5))
        for hls, burst, jitter in sources:
            for recover in (0.8, 1.6):
                for seed in (1, 2):
                    with self.subTest(hls=hls, burst=burst, recover=recover, seed=seed):
                        self.live = self.make(tuning=LiveTuning(None))
                        sid = self.start(channel="A")
                        feed = Feed(
                            self,
                            sid,
                            burst=burst,
                            edge=1.0,
                            jitter=jitter,
                            seed=seed,
                            hls=hls,
                            starved=PlaybackState.PLAYING,
                            recover=recover,
                        ).ready()
                        feed.run(300.0)
                        self.assertGreaterEqual(feed.recoveries, 1)  # it ran dry, restarted
                        self.assertFalse(self.live._stay.rate_locked)
                        self.assertNotIn("direct", self.modes)


class CrawlFallbackTests(LiveSessionCase):
    """2.0.2: on some HLS channels VLC crawls through the pipeline even at 1x (measured: about
    0.8x with a jump every ~23 s), while VLC's own HLS plays them at 1x. Under 70% progress
    over 8 s at 1x with at least 3 s buffered ahead, the channel plays directly, with one
    notice, and is remembered for a day: its next tune plays directly at once."""

    CRAWLING = "Plays without rewind for smoother playback"

    def setUp(self):
        self.now = [1_000_000.0]
        self.tuning = LiveTuning(None, now=lambda: self.now[0])
        super().setUp()

    def make(self, **kwargs):
        kwargs.setdefault("tuning", self.tuning)
        return super().make(**kwargs)

    def tune(self, channel="A", *, hls=True, edge=12.0, **kwargs):
        plays = len(self.playback.plays)
        self.start(channel=channel)
        self.engine.answer()  # the channel before closes
        if len(self.playback.plays) > plays:
            return None  # played directly at once
        return Feed(self, self.engine.last_sid, burst=6.0, edge=edge, hls=hls, **kwargs).ready()

    def test_an_hls_channel_that_crawls_at_1x_plays_directly_once(self):
        feed = self.tune(crawl_1x=True)
        sid = self.engine.last_sid
        # 2.1: each 8 s window ends at a step of VLC's clock (2 s apart in this
        # simulated crawl): direct play at 32 s (2.0.2, judged each tick: 30 s).
        feed.run(33.0)
        # Its nudge crawled first: 1x for good (rate health), and it still crawled at 1x.
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.assertIn(sid, self.engine.closed)  # the pipeline's upstream closes first
        self.assertNotIn("direct", self.modes)
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.assertEqual(self.modes[-1], "direct")
        self.assertEqual(self.notices, [self.CRAWLING])  # said once
        self.assertEqual(self.tuning.get("A"), Tuning(rate_locked=True, direct=True))
        self.assertEqual(self.live.no_rewind_reason, self.CRAWLING)  # why, on a rewind
        feed.run(30.0)
        self.assertEqual(self.notices, [self.CRAWLING])
        self.assertEqual(self.playback.plays[-1], DIRECT)

    def test_a_single_freeze_does_not_send_it_to_direct_play(self):
        # A healthy HLS channel whose VLC stands still for 5 s once, with plenty buffered (a
        # decoder or audio restart): one bad window, never two in a row (2.0.2).
        feed = self.tune(edge=20.0)
        feed.run(30.0)
        feed.frozen_until = self.clock.now + 5.0
        feed.run(60.0)
        self.assertEqual(self.engine.closed, [])
        self.assertEqual(self.modes, ["pipeline"])
        self.assertNotIn(self.CRAWLING, self.notices)
        self.assertFalse(self.tuning.get("A").direct)

    def test_its_next_tune_plays_directly_at_once_and_a_day_later_tries_again(self):
        self.tuning.remember("A", Tuning(direct=True))
        opened = len(self.engine.opened)
        self.assertIsNone(self.tune())
        self.assertEqual(len(self.engine.opened), opened)  # no pipeline session at all
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.assertEqual(self.notices[-1], UNAVAILABLE)  # not toasted at tune
        self.assertNotIn(self.CRAWLING, self.notices)
        self.assertEqual(self.live.no_rewind_reason, self.CRAWLING)  # a rewind says why
        self.now[0] += 24 * 60 * 60
        feed = self.tune()
        self.assertIsNotNone(feed)  # the pipeline again
        feed.run(20.0)
        self.assertEqual(self.modes[-1], "pipeline")

    def test_a_healthy_hls_channel_stays_on_the_pipeline_with_its_nudges(self):
        feed = self.tune()
        feed.run(120.0)
        self.assertIn(1.03, self.playback.rates)
        self.assertEqual(self.modes, ["pipeline"])
        self.assertEqual(self.engine.closed, [])
        self.assertEqual(self.notices, [])
        self.assertEqual(self.tuning.get("A"), Tuning())

    def test_raw_ts_is_left_as_it_was(self):
        feed = self.tune(hls=False, crawl_1x=True)
        feed.run(60.0)
        self.assertEqual(self.modes, ["pipeline"])
        self.assertEqual(self.engine.closed, [])
        self.assertFalse(self.tuning.get("A").direct)

    def test_waiting_at_the_live_edge_is_no_crawl(self):
        # 1x for good, a short buffer and a source that keeps stalling: VLC waits at the edge
        # with under 3 s ahead, and plays at 1x in between.
        self.tuning.remember("A", Tuning(rate_locked=True))
        feed = self.tune(edge=3.0, starved=PlaybackState.PLAYING)
        for _ in range(6):
            feed.stalled = True
            feed.run(9.0)
            feed.stalled = False
            feed.run(6.0)
        # It waited at the edge: dry, then held at each stall after (2.8.8).
        self.assertGreater(feed.starved_s, 5.0)
        self.assertIn(True, self.playback.holds)
        self.assertEqual(self.modes, ["pipeline"])
        self.assertNotIn(self.CRAWLING, self.notices)


class SoftwareFallbackTests(LiveSessionCase):
    """2.1: hardware decoding froze the channel's picture while its sound played
    (`PlaybackSession.pictureFroze`, tests/test_video_decoding.py): the channel decodes in
    software from then on, and for a day (`LiveTuning`): a time-shift stream opens again where
    it plays; a direct play opened itself again."""

    def setUp(self):
        self.now = [1_000_000.0]
        self.tuning = LiveTuning(None, now=lambda: self.now[0])
        super().setUp()

    def make(self, **kwargs):
        kwargs.setdefault("tuning", self.tuning)
        return super().make(**kwargs)

    def tune(self, channel="A", *, edge=20.0):
        self.start(channel=channel)
        self.engine.answer()  # the channel before closes
        return Feed(self, self.engine.last_sid, burst=0.0, edge=edge).ready()

    def test_a_time_shift_stream_opens_again_where_it_plays_in_software(self):
        feed = self.tune()
        feed.run(10.0)
        self.assertEqual(set(self.playback.software), {False})  # hardware first
        plays, before = len(self.playback.plays), self.live.position()
        self.playback.pictureFroze.emit()
        self.assertEqual(len(self.playback.plays), plays + 1)
        url, kind, _ = self.playback.plays[-1]
        self.assertIs(kind, PlayKind.LIVE_PIPELINE)
        self.assertTrue(self.playback.software[-1])
        # Where it played: the segment holding the position (a keyframe start).
        self.assertLessEqual(before - self.live.position(), 2.0)
        self.assertGreaterEqual(before - self.live.position(), 0.0)
        self.assertEqual(self.tuning.get("A"), Tuning(software=True))
        feed.run(5.0)
        self.live.go_live()  # every later open of the tune too
        self.assertTrue(all(self.playback.software[plays:]))
        self.assertEqual(self.modes, ["pipeline"])
        self.assertEqual(self.notices, [])

    def test_its_next_tune_decodes_in_software_and_a_day_later_tries_hardware(self):
        self.tuning.remember("A", Tuning(software=True))
        self.tune().run(5.0)
        self.assertEqual(set(self.playback.software), {True})
        self.tune("B").run(5.0)  # another channel: hardware
        self.assertFalse(self.playback.software[-1])
        self.now[0] += 24 * 60 * 60
        plays = len(self.playback.plays)
        self.tune().run(5.0)
        self.assertEqual(set(self.playback.software[plays:]), {False})

    def test_a_direct_play_that_froze_stays_in_software(self):
        self.engine.lose()  # no helper: the channel plays directly
        self.start(channel="A")
        self.assertEqual((self.playback.plays[-1], self.playback.software[-1]), (DIRECT, False))
        plays = len(self.playback.plays)
        self.playback.pictureFroze.emit()
        self.assertEqual(len(self.playback.plays), plays)  # it opened itself again
        self.assertEqual(self.tuning.get("A"), Tuning(software=True))
        self.start(channel="A")  # its next tune
        self.assertEqual((self.playback.plays[-1], self.playback.software[-1]), (DIRECT, True))

    def test_a_direct_reopen_refused_at_once_is_tried_again(self):
        # The reopen in software closes the stream first, and a provider allowing
        # one stream may still count it: refused at once, it is tried again, as after a
        # fallback, and only then reported.
        self.live = self.make(retry_ms=(20, 30, 40))
        self.engine.lose()
        self.start(channel="A")
        self.playback.set_state(PlaybackState.PLAYING)  # it played: errors reported at once
        self.playback.pictureFroze.emit()  # PlaybackSession opened it again in software
        plays = len(self.playback.plays)
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.failures, [])
        self.assertEqual(self.notices[-1], RECONNECTING)
        self.wait_until(lambda: len(self.playback.plays) == plays + 1)
        self.assertEqual((self.playback.plays[-1], self.playback.software[-1]), (DIRECT, True))

    def test_what_the_channel_taught_before_is_kept(self):
        self.tuning.remember("A", Tuning(extra=1.5, rate_locked=True))
        feed = self.tune()
        feed.run(5.0)
        self.playback.pictureFroze.emit()
        self.assertEqual(self.tuning.get("A"), Tuning(1.5, True, software=True))

    def test_auto_s_learned_target_and_software_decoding_are_both_kept(self):
        # Auto saves the learned target on its own (trouble, a move, the tune's end):
        # the flag the store holds goes with it, as the lock and direct play do.
        self.start(latency=AUTO, channel="A")
        feed = Feed(self, self.engine.last_sid, burst=0.0, edge=20.0).ready()
        feed.run(10.0)
        self.playback.pictureFroze.emit()
        feed.run(5.0)
        self.live.stop()  # the tune's end saves the learned target (Auto's own save)
        self.engine.answer()
        self.assertTrue(self.tuning.get("A").software)

    def test_a_later_lesson_keeps_software_decoding(self):
        # A channel in software whose VLC then crawls at another rate: the lock's save keeps
        # the software flag (MemoryTests' crawl).
        self.tuning.remember("A", Tuning(software=True))
        self.start(latency=AUTO, channel="A")
        self.engine.answer()
        Feed(self, self.engine.last_sid, burst=0.0, edge=12.0, crawl=True).ready().run(10.0)
        kept = self.tuning.get("A")
        self.assertEqual((kept.rate_locked, kept.software), (True, True))

    def test_a_freeze_heard_before_the_stream_plays_changes_nothing(self):
        self.start(channel="A")
        plays = len(self.playback.plays)
        self.playback.pictureFroze.emit()  # a stale signal: nothing plays yet
        self.assertEqual((len(self.playback.plays), self.tuning.get("A")), (plays, Tuning()))


class StartCushionTests(LiveSessionCase):
    """A tune started at a pick chosen for the target has its cushion, so VLC
    running dry right after it is trouble (Auto adds its step, the owed slow-down runs). A
    start that deliberately took less (a steady source's oldest segment after a second, the
    ready timeout's) has not."""

    def test_running_dry_after_a_start_chosen_for_the_target_is_trouble(self):
        # Measured on a public HLS channel: started for the 7 s target, the lag read 6.2 s
        # once its rhythm was learned (never the 6.75 s the cushion needed); VLC ran dry
        # before a 12 s batch, and Auto learned nothing. (Here Auto's target as the channel
        # left it, 8 s.)
        tuning = LiveTuning(None)
        tuning.remember("ch", Tuning(learned=Learned(need=8.0)))
        self.live = self.make(tuning=tuning)
        sid = self.start(latency=AUTO, channel="ch")
        feed = Feed(self, sid, burst=7.0, edge=25.0, hls=True).ready(backlog_after_start=False)
        target = self.live._target(self.live._snapshot())  # (Auto: 7 s segments, a second more)
        feed.sizes = iter([4.0, 4.0, 4.0, 12.0] + [7.0] * 100)  # short batches, then 12 s
        feed.run(20.0)
        lags = [state["lag"] for state in self.timelines]
        self.assertLess(max(lags), target - 0.25)  # no cushion read
        self.assertGreater(feed.starved_s, 0.5)  # VLC ran dry before the 12 s batch
        self.assertGreater(self.timelines[-1]["target"], target + 1.0)  # the learned rise
        feed.run(30.0)
        self.assertEqual(min(self.playback.rates), 0.95)  # the owed slow-down

    def test_a_start_short_within_the_calm_band_has_its_cushion(self):
        # Review R1: an unaimed start (nothing further back) landed 1.3 s short of Auto's
        # 10 s target on a steady source: inside the calm band, so its room is never built
        # (nor its shortfall accepted), and VLC running dry later was no trouble: no owed
        # slow-down, nothing learned. The lag in that band is at the target, as for stay-live.
        tuning = LiveTuning(None)
        tuning.remember("ch", Tuning(learned=Learned(need=10.0)))
        self.live = self.make(tuning=tuning)
        sid = self.start(latency=AUTO, channel="ch")
        feed = Feed(self, sid, burst=0.0, edge=7.7, starved=PlaybackState.PLAYING)
        feed.ready(backlog_after_start=False)
        feed.run(30.0)
        target, lag = self.timelines[-1]["target"], self.timelines[-1]["lag"]
        self.assertGreater(target - lag, 1.0)  # beyond the band as wide as its wander ...
        self.assertLess(target - lag, 0.15 * target)  # ... inside the calm band
        self.assertEqual(self.playback.rates, [])  # left as it is
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            feed.stalled = True
            feed.run(lag + 3.0)  # VLC runs dry
            feed.stalled = False
            feed.run(10.0)
        self.assertGreater(feed.starved_s, 1.0)
        said = [record.getMessage() for record in logs.records]
        nudges = [text for text in said if text.startswith("Stay-live nudges the rate")]
        self.assertTrue(nudges and nudges[0].endswith(": VLC ran dry."), said)  # trouble

    def test_a_timeout_start_that_took_less_has_no_cushion(self):
        # Nothing as far back as the 7 s target came within the ready timeout: from the
        # oldest, 0 s behind once playing; VLC runs dry before the next batch.
        self.live = self.make(ready_timeout_ms=50)
        sid = self.start(latency=AUTO)
        feed = Feed(self, sid, burst=7.0, edge=3.0, hls=True).ready()
        target = self.live._target(self.live._snapshot())
        self.wait_until(lambda: self.playback.plays)
        feed.run(12.0)
        self.assertGreater(feed.starved_s, 0.5)
        self.assertEqual(self.timelines[-1]["target"], target)  # nothing ran out


class BackOffTests(LiveSessionCase):
    """Auto latency's trouble (2.0.2; since 2.1 the learned target's,
    `LearnedTarget`): VLC running dry once a cushion existed raises the channel's target at
    once (its starvation prior's margin, about 1.6 s for the first), up to today's cap
    (Stable's plus 4 s; a segmented source: its burst plus 2 s); a steady source's stall is
    noted, a segmented one's is trouble at once; quiet takes it down slowly, after it
    held for a while. A rise never jumps back: the room grows at 0.95x where the rate may
    change, else as VLC waits at 1x."""

    def stall(self, feed, seconds=4.0, after=20.0):
        """The source sends nothing for `seconds`, then sends on; the target after."""
        feed.stalled = True
        feed.run(seconds)
        feed.stalled = False
        feed.run(after)
        return self.timelines[-1]["target"]

    def dry_stall(self, feed, after=120.0):
        """A stall that runs VLC dry for a second and a half (its lag and that much more)."""
        return self.stall(feed, seconds=self.timelines[-1]["lag"] + 1.5, after=after)

    def settled(self, *, latency=AUTO, **kwargs):
        """A steady source, played 20 s from 3 s behind (within Normal's band: 1x)."""
        sid = self.start(latency=latency)
        feed = Feed(self, sid, burst=0.0, edge=3.0, **kwargs).ready().run(20.0)
        self.assertEqual(self.timelines[-1]["target"], TARGETS.get(latency, TARGETS["normal"]))
        return feed

    def test_each_dry_run_raises_the_target_up_to_the_cap(self):
        feed = self.settled()
        plays, rates = len(self.playback.plays), len(self.playback.rates)
        # Each stall runs VLC dry once its cushion was built again at 0.95x (3 minutes): the
        # slow-down owed starts as soon as VLC plays, beyond the budget.
        targets = [self.dry_stall(feed, after=180.0) for _ in range(8)]
        top = next(k for k, target in enumerate(targets) if target >= 9.9)
        self.assertEqual(targets[: top + 1], sorted(set(targets[: top + 1])))  # each higher ...
        self.assertGreater(top, 2)
        self.assertGreaterEqual(targets[-1], 9.9)  # ... up to Stable + 4 s
        self.assertLessEqual(max(state["target"] for state in self.timelines), 10.0)
        self.assertEqual(len(self.playback.plays), plays)  # never a jump back for room
        built = self.playback.rates[rates:]
        self.assertTrue(all(0.95 <= rate <= 1.0 for rate in built))  # room built slowly
        self.assertEqual(min(built), 0.95)

    def test_a_starvation_that_runs_out_a_full_cushion_raises_the_target(self):
        # At the target, the source sends nothing for 1.6 s three times with a quarter second
        # between: never a stall (under 2 s), but VLC runs dry and waits, its clock standing
        # still while it says Playing (libVLC 3): one dry run.
        feed = self.settled(starved=PlaybackState.PLAYING)
        timelines = len(self.timelines)
        for _ in range(3):
            feed.stalled = True
            feed.run(1.6)
            feed.stalled = False
            feed.run(0.25)
        feed.run(10.0)
        self.assertGreater(feed.starved_s, 0.5)
        self.assertFalse(any(state["stalled"] for state in self.timelines[timelines:]))
        target = self.timelines[-1]["target"]
        self.assertGreater(target, TARGETS["normal"] + 1.0)  # a margin, at once ...
        self.assertLess(target, TARGETS["normal"] + 3.0)  # ... once

    def test_starvations_before_the_first_cushion_do_not_raise_it(self):
        # Played from a second behind the edge, under the target (silent for the second the
        # start waits); the source is 1.9 s late at once, so VLC runs dry before any cushion
        # existed: nothing ran one out.
        sid = self.start(latency=AUTO)
        feed = Feed(self, sid, burst=0.0, edge=1.0, starved=PlaybackState.PLAYING).ready()
        self.stall(feed, seconds=1.0, after=0.25)
        self.assertEqual(len(self.playback.plays), 1)
        self.assertEqual(self.stall(feed, seconds=1.9, after=10.0), TARGETS["normal"])
        self.assertGreater(feed.starved_s, 0.5)
        self.assertFalse(any(state["stalled"] for state in self.timelines))

    def test_a_long_stall_is_one_rise(self):
        feed = self.settled()
        target = self.stall(feed, seconds=60.0)
        self.assertGreater(target, TARGETS["normal"] + 1.0)
        self.assertLess(target, TARGETS["normal"] + 3.0)

    def quick_quiet(self):
        """The learned target's hold and half-life cut to two minutes each."""
        self.enterContext(mock.patch.object(learned_target, "HOLD_S", 120.0))
        self.enterContext(mock.patch.object(learned_target, "HALF_LIFE_S", 120.0))

    def test_quiet_playing_takes_it_down_slowly_once_it_held(self):
        self.quick_quiet()
        feed = self.settled()
        raised = self.dry_stall(feed, after=60.0)
        self.assertGreater(raised, TARGETS["normal"] + 1.0)
        feed.run(30.0)  # within the hold: as it was
        self.assertEqual(self.timelines[-1]["target"], raised)
        targets = []
        for _ in range(4 * 1200):  # 20 minutes of quiet playing
            feed.run(0.25)
            targets.append(self.timelines[-1]["target"])
        self.assertTrue(all(a >= b - 1e-9 for a, b in zip(targets, targets[1:])))  # never up
        steps = [a - b for a, b in zip(targets, targets[1:])]
        self.assertLess(max(steps), 0.01)  # never a step down: Auto's quiet pace at most
        self.assertLess(targets[-1], raised - 1.0)
        self.assertEqual(len(self.playback.plays), 1)
        self.assertNotIn(1.10, self.playback.rates)

    def test_paused_minutes_are_not_quiet_ones(self):
        self.quick_quiet()
        feed = self.settled()
        raised = self.dry_stall(feed, after=10.0)
        self.live.toggle_pause()
        feed.run(600.0)
        self.live.go_live()
        feed.sync()
        feed.run(20.0)  # 30 s of playing in all since: still within the hold
        self.assertEqual(self.timelines[-1]["target"], raised)

    def test_a_bursty_source_goes_up_to_two_seconds_above_what_it_needs(self):
        # 10 s segments (the helper's burst): a batch 13 s late runs VLC dry, trouble; the
        # margin takes the target 2 s above the larger of the burst and what its batches need
        # at most (2.0.2: the burst plus 2 s). Batches 23 s apart now and then are part of the
        # rhythm the need learns (not 3 cycles: no stall to the arrival model).
        sid = self.start(latency=AUTO)
        feed = Feed(self, sid, burst=10.0, edge=20.0).ready().run(60.0)
        self.assertEqual(self.timelines[-1]["target"], 10.0)  # its burst: a regular rhythm
        targets = []
        for _ in range(3):  # 18 s late: what it owes comes after (lost, it would be a need)
            missed = feed.nominal
            feed.stalled = True
            feed.run(18.0)
            feed.stalled = False
            feed.edge += round((feed.nominal - missed) / feed.chunk) * feed.chunk
            feed.push()
            feed.run(150.0)
            targets.append(self.timelines[-1]["target"])
        learned = self.live._learned
        need = max(10.0, learned.need(10.0))
        self.assertAlmostEqual(learned.target(10.0), need + 2.0, delta=0.01)  # at the cap
        self.assertGreater(targets[0], 11.0)

    def test_a_channel_that_cannot_change_speed_builds_its_room_by_waiting(self):
        sid = self.start(latency=AUTO)
        # (Behind by more than the calm band: a nudge to find the rate cannot change.)
        feed = Feed(self, sid, burst=0.0, edge=5.0, crawl=True).ready().run(24.0)
        rates = list(self.playback.rates)
        self.assertEqual(rates[-1], 1.0)  # rate health: 1x for good
        self.assertGreater(self.dry_stall(feed, after=60.0), TARGETS["normal"] + 1.0)
        self.assertEqual(self.playback.rates, rates)  # no 0.95x to build the room
        self.assertEqual(len(self.playback.plays), 1)  # and no jump back

    def test_fixed_latencies_never_back_off(self):
        for latency in ("low", "normal", "stable"):
            with self.subTest(latency=latency):
                self.live = self.make()
                feed = self.settled(latency=latency)
                for _ in range(3):
                    self.stall(feed)
                self.assertEqual({state["target"] for state in self.timelines}, {TARGETS[latency]})

    def test_auto_can_be_chosen_while_a_channel_plays_and_left_again(self):
        feed = self.settled(latency="normal")
        self.live.set_latency(AUTO)
        self.assertGreater(self.dry_stall(feed), TARGETS["normal"] + 1.0)
        self.live.set_latency("stable")
        feed.run(1.0)
        self.assertEqual(self.timelines[-1]["target"], TARGETS["stable"])

    def test_the_timeline_says_auto_and_whether_trouble_raised_its_target(self):
        feed = self.settled()
        self.assertEqual(
            (self.timelines[-1]["auto"], self.timelines[-1]["adjusted"]), (True, False)
        )
        self.assertGreater(self.dry_stall(feed), TARGETS["normal"] + 1.0)
        self.assertTrue(self.timelines[-1]["adjusted"])
        self.live.set_latency("normal")
        feed.run(0.25)
        self.assertEqual(
            (self.timelines[-1]["auto"], self.timelines[-1]["adjusted"]), (False, False)
        )

    def test_adjusted_means_trouble_raised_the_target_not_its_segments(self):
        # Most HLS channels' segments are longer than Normal's 2.5 s: their target is the
        # burst from the start under any latency, and that is no adjustment. A stall there
        # that runs VLC dry is trouble.
        sid = self.start(latency=AUTO)
        feed = Feed(self, sid, burst=6.0, edge=20.0).ready(backlog_after_start=False)
        feed.run(30.0)
        self.assertEqual(self.timelines[-1]["target"], 6.0)
        self.assertFalse(self.timelines[-1]["adjusted"])
        feed.stalled = True
        feed.run(9.0)  # a stall (the burst plus 2 s) after a full cushion: VLC runs dry
        feed.stalled = False
        feed.run(10.0)
        self.assertGreater(self.timelines[-1]["target"], 7.5)
        self.assertTrue(self.timelines[-1]["adjusted"])

    def test_auto_opens_the_buffer_as_normal_does(self):
        self.start(latency=AUTO)
        self.assertEqual(self.engine.opened[-1][2]["live_delay"], live_session.LIVE_DELAY["normal"])


class MemoryTests(LiveSessionCase):
    """2.0.2: what a channel taught (Auto's target, "can't change speed") is kept per channel
    (`LiveTuning`, shared by the players): the channel's next tune starts there."""

    def setUp(self):
        self.tuning = LiveTuning(None)  # in memory; tests/test_live_tuning.py has the file
        super().setUp()

    def make(self, **kwargs):
        kwargs.setdefault("tuning", self.tuning)
        return super().make(**kwargs)

    def tune(self, channel, *, latency=AUTO, edge=4.0, **kwargs):
        """Tune `channel` (a zap: the channel before closes first) and play it."""
        self.start(latency=latency, channel=channel)
        self.engine.answer()
        return Feed(self, self.engine.last_sid, burst=0.0, edge=edge, **kwargs).ready()

    def stall(self, feed):
        feed.stalled = True
        feed.run(4.0)
        feed.stalled = False
        feed.run(5.0)

    def test_tunes_that_starve_right_after_the_start_leave_the_target_where_it_was(self):
        # Each tune plays from the oldest buffered point, a second behind the edge, and the
        # source is 1.9 s late at once: VLC runs dry before any cushion was built (2.0.2).
        self.tuning.remember("A", Tuning(extra=1.5))
        for channel, target in (("A", 4.0), ("B", TARGETS["normal"])):
            for _ in range(5):
                with self.subTest(channel=channel, tune=_):
                    feed = self.tune(channel, edge=1.0, starved=PlaybackState.PLAYING)
                    feed.stalled = True  # silent for the second the start waits (2.1)
                    feed.run(1.0)
                    feed.stalled = False
                    feed.run(0.25)
                    feed.stalled = True
                    feed.run(1.9)
                    feed.stalled = False
                    feed.run(5.0)
                    self.assertGreater(feed.starved_s, 0.5)
                    self.assertAlmostEqual(self.timelines[-1]["target"], target, delta=0.05)
        # A's 2.0.2 extra became what it learned (the prior it was read as), B learned nothing.
        kept = self.tuning.get("A")
        self.assertIsNone(kept.extra)
        self.assertAlmostEqual(LearnedTarget(kept.learned).target(), 4.0, delta=0.05)
        self.assertEqual(self.tuning.get("B"), Tuning())

    def test_a_sites_tunes_that_starve_right_after_the_start_teach_no_margin(self):
        # The same on a live site's channel, its prefetch pieces read as made, at Auto's second
        # (`PREFETCH_FLOOR_S`): each tune plays from the oldest point, 0.2 s on (0.7 s behind
        # once VLC opened it, so no start aimed at the second), and the source is 1.9 s late
        # at once. VLC never held a cushion: the batches after the dry run find it as close
        # to dry as the start left it, and no near-miss counts, as no dry run does. Before,
        # the dry run's own wander widened the band past the second, and the mean lag (carried
        # on through the silence) read 0.9 s while VLC held 0.2 s: each tune taught a second
        # more, the target 1, 2, then 3 s.
        floor = learned_target.PREFETCH_FLOOR_S
        for shape in ("flow", "pieces"):
            self.tuning = LiveTuning(None)
            self.live = self.make()
            for tune in range(5):
                with self.subTest(shape=shape, tune=tune):
                    self.start(latency=AUTO, channel="B")
                    self.engine.answer()
                    sid = self.engine.last_sid
                    if shape == "pieces":  # 0.3 s more where each 4.25 s piece ends
                        feed = site_feed(self, sid, edge=0.2)
                        feed.starved = PlaybackState.PLAYING
                    else:  # at real time, a quarter second at a time
                        feed = Feed(self, sid, burst=0.0, edge=0.2, hls=True)
                        feed.starved, feed.prefetching = PlaybackState.PLAYING, True
                        feed.push()
                    feed.ready(backlog_after_start=False)
                    feed.stalled = True  # silent for the second the start waits (2.1)
                    feed.run(1.0)
                    feed.stalled = False
                    feed.run(0.25)
                    feed.stalled = True
                    feed.run(1.9)
                    feed.stalled = False
                    feed.run(5.0)
                    self.assertGreater(feed.starved_s, 0.5)
                    self.assertEqual(self.live._learned.prior.margin(), 0.0)
                    self.assertAlmostEqual(self.timelines[-1]["target"], floor, delta=0.05)
            with self.subTest(shape=shape):
                self.assertEqual(self.tuning.get("B"), Tuning())  # nothing learned, none kept

    def test_a_channel_that_cannot_change_speed_plays_at_1x_from_its_next_tune(self):
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.tune("A", edge=12.0, crawl=True).run(10.0)
            tried = list(self.playback.rates)
            self.assertEqual((tried[0], tried[-1], changes(tried)), (1.1, 1.0, 2))
            self.assertEqual(self.tuning.get("A"), Tuning(rate_locked=True))
            rates = len(self.playback.rates)
            self.tune("A", edge=12.0, crawl=True).run(30.0)
            self.assertEqual(self.playback.rates[rates:], [])  # no other rate asked for
            self.assertGreater(self.timelines[-1]["lag"], TARGETS["normal"] + 3.0)
            self.tune("B", edge=12.0).run(5.0)
            self.assertEqual(self.playback.rates[rates], 1.1)  # another channel: as before
        # Said once for the channel, beside stay-live's own lines about its nudges (2.13.4).
        said = [line for line in logs.output if "Stay-live" not in line]
        self.assertEqual(len(said), 1, logs.output)

    def test_a_channel_that_could_not_change_speed_is_tried_again_after_a_day(self):
        now = [1_000_000.0]
        self.tuning = LiveTuning(None, now=lambda: now[0])
        self.live = self.make()
        self.tune("A", edge=12.0, crawl=True).run(10.0)
        tried = list(self.playback.rates)
        self.assertEqual((tried[-1], changes(tried)), (1.0, 2))
        now[0] += 23 * 3600
        self.tune("A", edge=12.0, crawl=True).run(10.0)
        self.assertEqual(self.playback.rates, tried)  # still 1x only
        now[0] += 3600
        # A day on: rate changes are allowed again, and the crawl is seen and locked again.
        self.tune("A", edge=12.0, crawl=True).run(10.0)
        self.assertEqual(self.playback.rates, tried * 2)
        now[0] += 23 * 3600
        self.assertTrue(self.tuning.get("A").rate_locked)  # a day from the new lock
        now[0] += 3600
        # A day on again, and VLC now plays the channel at any rate: as before, no lock.
        rates = len(self.playback.rates)
        self.tune("A", edge=12.0).run(120.0)
        after = self.playback.rates[rates:]
        self.assertEqual((max(after), after[-1], changes(after)), (1.10, 1.0, 2))

    def test_auto_starts_a_channel_where_its_last_tune_left_it(self):
        feed = self.tune("A").run(20.0)
        feed.stalled = True  # VLC runs dry
        feed.run(self.timelines[-1]["lag"] + 1.5)
        feed.stalled = False
        feed.run(5.0)
        target = self.timelines[-1]["target"]
        self.assertGreater(target, TARGETS["normal"] + 1.0)
        self.assertIsNotNone(self.tuning.get("A").learned)
        self.tune("B").run(1.0)
        self.assertEqual(self.timelines[-1]["target"], TARGETS["normal"])
        kept = self.tuning.get("A").learned  # as A's tune left it when B's began
        self.tune("A").run(1.0)
        self.assertGreater(self.timelines[-1]["target"], TARGETS["normal"] + 1.0)
        self.assertAlmostEqual(
            self.timelines[-1]["target"], LearnedTarget(kept).target(), delta=0.05
        )
        self.assertEqual(self.tuning.get("B"), Tuning())  # nothing learned, nothing kept

    def test_a_fixed_latency_keeps_its_own_target_and_the_channels_locked_rate(self):
        self.tuning.remember("A", Tuning(extra=4.5, rate_locked=True))
        self.tune("A", latency="normal", edge=12.0).run(10.0)
        self.assertEqual(self.timelines[-1]["target"], TARGETS["normal"])
        self.assertEqual(self.playback.rates, [])  # far behind, and still 1x
        self.tune("A").run(1.0)  # Auto
        self.assertEqual(self.timelines[-1]["target"], 7.0)
        self.assertEqual(self.tuning.get("A"), Tuning(extra=4.5, rate_locked=True))

    def test_auto_chosen_while_a_channel_plays_starts_where_it_left_it(self):
        self.tuning.remember("A", Tuning(extra=3.0))
        feed = self.tune("A", latency="normal").run(1.0)
        self.assertEqual(self.timelines[-1]["target"], TARGETS["normal"])
        self.live.set_latency(AUTO)
        feed.run(1.0)
        self.assertAlmostEqual(self.timelines[-1]["target"], 5.5, delta=0.01)

    def test_a_target_back_where_auto_starts_is_forgotten(self):
        self.tuning.remember("A", Tuning(extra=0.5))
        self.tune("A").run(301.0)
        self.assertEqual(self.timelines[-1]["target"], TARGETS["normal"])
        self.assertEqual(self.tuning.get("A"), Tuning())

    def test_a_channel_without_a_key_teaches_nothing(self):
        feed = self.tune("").run(20.0)
        feed.stalled = True  # VLC runs dry
        feed.run(self.timelines[-1]["lag"] + 1.5)
        feed.stalled = False
        feed.run(5.0)
        self.assertGreater(self.timelines[-1]["target"], TARGETS["normal"] + 1.0)  # this tune's
        self.assertEqual(self.tuning.get(""), Tuning())


class StallTests(LiveSessionCase):
    """The source stops sending at the live edge; libVLC 3 keeps reporting Playing meanwhile.

    The scenarios (6 s HLS bursts, Normal): stalls of 15, 30 and 60 s.
    """

    def settle(self, *, burst=6.0):
        sid = self.start()
        feed = Feed(self, sid, burst=burst, edge=12.0, starved=PlaybackState.PLAYING).ready()
        feed.run(150.0)  # 3 s behind the target: one gentle nudge to it (2.1)
        self.assertEqual(self.playback.rates[-1:], [1.0] if self.playback.rates else [])
        feed.run(round(feed.next_arrival - self.clock.now, 6) + Feed.DT)  # a burst just came
        return feed

    def test_a_stall_at_the_edge_reopens_nothing_and_does_not_catch_up_after(self):
        # VLC runs dry here: its room as the silence began (the bursts' 1.5 at the target) is
        # the early hold's threshold, which `HoldTests` has (a hold shows the wait sooner).
        self.patch("_HOLD_ROOM_S", math.inf)
        for seconds in (15.0, 30.0, 60.0):
            with self.subTest(stall=seconds):
                self.live = self.make()
                feed = self.settle()
                plays, timelines = len(self.playback.plays), len(self.timelines)
                feed.stalled = True
                feed.run(seconds)
                during = self.timelines[timelines:]
                self.assertEqual(len(self.playback.plays), plays)  # no reopen storm
                # Shown as a stall once the edge is a burst plus 2 s late, never before.
                late = [state["stalled"] for state in during[4 * 9 :]]
                self.assertTrue(all(late))
                self.assertFalse(any(state["stalled"] for state in during[: 4 * 8]))
                self.assertLess(max(state["lag"] for state in during), 12.0)
                feed.stalled = False
                rates, timelines = len(self.playback.rates), len(self.timelines)
                feed.run(6.5)  # the first burst after the stall has landed
                self.assertFalse(self.timelines[-1]["stalled"])
                starved = feed.starved_s
                feed.run(30.0)
                self.assertEqual(len(self.playback.plays), plays)
                after = self.playback.rates[rates:]
                self.assertTrue(all(rate <= 1.0 for rate in after), after)  # no catch-up
                # The stall drained the room before each burst: built again at 0.95x.
                self.assertEqual(self.timelines[-1]["rate"], 0.95)
                self.assertLess(feed.starved_s - starved, 0.5)  # no underrun at every burst
                reported = [state["lag"] for state in self.timelines[timelines + 4 * 7 :]]
                self.assertLess(max(reported), 7.0)  # not "59 s behind source" at the edge

    def test_a_long_stall_on_a_bursty_source_is_held_before_vlc_runs_dry(self):
        # Review R3: the case above with the early hold on (VLC had room for more than its
        # usual gap): held before it runs dry, never dry, no reopen, nothing caught up after.
        for seconds in (15.0, 30.0, 60.0):
            with self.subTest(stall=seconds):
                self.live = self.make()
                feed = self.settle()
                plays, timelines = len(self.playback.plays), len(self.timelines)
                holds, starved = len(self.playback.holds), feed.starved_s
                feed.stalled = True
                feed.run(seconds)
                during = self.timelines[timelines:]
                self.assertEqual(self.playback.holds[holds:], [True])  # held, not dry
                feed.stalled = False
                rates, timelines = len(self.playback.rates), len(self.timelines)
                feed.run(36.5)
                self.assertEqual(self.playback.holds[holds:], [True, False])
                self.assertEqual(feed.starved_s, starved)  # never dry
                self.assertEqual(len(self.playback.plays), plays)  # no reopen
                after = self.playback.rates[rates:]
                self.assertTrue(all(rate <= 1.0 for rate in after), after)  # no catch-up
                self.assertLess(max(state["lag"] for state in during), 7.0)
                self.assertLess(max(state["lag"] for state in self.timelines[timelines:]), 7.0)

    def test_a_raw_ts_stall_is_shown_without_nudging_or_reopening(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=30.0, starved=PlaybackState.PLAYING).ready()
        self.live.go_live()
        feed.sync()
        feed.run(20.0)
        plays, rates, timelines = (
            len(self.playback.plays),
            len(self.playback.rates),
            len(self.timelines),
        )
        feed.stalled = True
        feed.run(40.0)
        during = self.timelines[timelines:]
        self.assertFalse(any(state["stalled"] for state in during[:7]))  # up to 2 s: a hiccup
        self.assertTrue(all(state["stalled"] for state in during[9:]))
        self.assertEqual(len(self.playback.plays), plays)
        self.assertTrue(all(rate <= 1.0 for rate in self.playback.rates[rates:]))  # no nudge
        feed.stalled = False
        feed.run(1.0)
        self.assertFalse(self.timelines[-1]["stalled"])
        self.assertEqual(len(self.playback.plays), plays)

    def test_a_frozen_vlc_clock_counts_as_buffering(self):
        sid = self.ready(segments(0, 2), live_edge=4.0)
        self.live.set_latency("stable")
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)  # 3.75 s behind a 6 s target: nothing to do
        self.step(0.25, media=0)
        self.step(0.25, media=0)  # VLC says Playing, but its clock stood still for 0.5 s
        self.engine.buffer(sid, segments(0, 20), live_edge=40.0)  # the edge moves on
        self.step(0.25, media=0)
        self.assertEqual(self.playback.rates, [])
        self.assertEqual(len(self.playback.plays), 1)  # no reopen at live either
        self.assertFalse(self.timelines[-1]["stalled"])  # the source is fine
        for k in range(1, 21):  # the clock moves again: 39 s behind, so back to live, once
            self.engine.buffer(sid, segments(0, 20), live_edge=40.0 + 0.25 * k)
            self.step(0.25)  # (5 s after the open: before, its lag was not known)
        self.assertEqual(len(self.playback.plays), 2)

    def test_the_timeline_is_not_stalled_once_the_source_ended(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionEnded.emit(sid)
        for _ in range(12):
            self.step(0.25)
        self.assertFalse(self.timelines[-1]["stalled"])


class HoldTests(LiveSessionCase):
    """2.8.8: a source that leaves gaps again and again (one restarting every minute or two,
    its repeats dropped) ran VLC dry at each, and libVLC 3 drops pictures and sound when media
    comes late after that. Once VLC ran dry within five minutes, it is held (paused, saying
    buffering) before it runs dry again, and plays again once the source sends and 70% of
    the target (at least 2 s) is ahead. A one-off hiccup, and a bursty source's wait for its
    next burst, stay as they were; the viewer's pause ends a hold."""

    def live_feed(self, **kwargs):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=30.0, starved=PlaybackState.PLAYING, **kwargs)
        feed.ready()
        self.live.go_live()
        feed.sync()
        feed.run(20.0)
        return feed

    def gap(self, feed, seconds):
        feed.stalled = True
        feed.run(seconds)
        feed.stalled = False

    def test_a_one_off_hiccup_is_not_held(self):
        feed = self.live_feed()
        self.gap(feed, 6.0)
        feed.run(60.0)
        self.assertGreater(feed.starved_s, 2.0)  # it ran dry, as before
        self.assertEqual(self.playback.holds, [])

    def test_the_next_gap_holds_vlc_before_it_runs_dry_until_the_cushion_is_back(self):
        feed = self.live_feed()
        self.gap(feed, 6.0)  # VLC runs dry once
        feed.run(60.0)
        starved, plays = feed.starved_s, len(self.playback.plays)
        self.gap(feed, 6.0)
        self.assertEqual(self.playback.holds, [True])
        self.assertLess(feed.starved_s - starved, 0.1)  # held before it ran dry
        self.assertTrue(self.timelines[-1]["stalled"])  # "Waiting for the channel…"
        self.assertEqual(self.playback.current, PlaybackState.BUFFERING)  # not paused
        feed.run(1.0)
        self.assertEqual(self.playback.holds, [True])  # the source sends: the cushion builds
        while self.playback.held:
            feed.run(Feed.DT)
        self.assertEqual(self.playback.holds, [True, False])
        target = self.timelines[-1]["target"]
        lag = self.timelines[-1]["lag"]
        self.assertGreaterEqual(lag, max(2.0, 0.7 * target) - 0.3)
        feed.run(1.0)
        self.assertFalse(self.timelines[-1]["stalled"])
        self.assertEqual(len(self.playback.plays), plays)  # no reopen
        self.assertEqual(self.playback.paused, [])  # never the viewer's pause

    def test_holds_stop_five_minutes_after_vlc_last_ran_dry(self):
        feed = self.live_feed()
        self.gap(feed, 6.0)
        feed.run(301.0)
        self.gap(feed, 6.0)
        self.assertEqual(self.playback.holds, [])

    def test_the_viewers_pause_ends_a_hold(self):
        feed = self.live_feed()
        self.gap(feed, 6.0)
        feed.run(60.0)
        feed.stalled = True
        feed.run(6.0)
        self.assertTrue(self.playback.held)
        self.live.toggle_pause()
        self.assertFalse(self.playback.held)
        self.assertEqual(self.playback.current, PlaybackState.PAUSED)
        feed.stalled = False
        feed.run(10.0)
        self.assertEqual(self.playback.current, PlaybackState.PAUSED)  # still the viewer's
        self.live.toggle_pause()
        feed.run(1.0)
        self.assertEqual(self.playback.current, PlaybackState.PLAYING)

    def test_after_a_stall_a_trickle_keeps_vlc_held_until_the_source_flows(self):
        # Seen live on 2026-11-22 (17:05-17:07): the connection broke off, VLC was held, the
        # reconnect then sent 0.2-0.5x real time; the hold played again at its cushion, and
        # VLC played in fits at the edge, dropping sound at each restart (16, then 24
        # buffers). Held through the trickle, it plays again once the source flows.
        feed = self.live_feed()
        self.gap(feed, 6.0)  # VLC runs dry once: a hold may come
        feed.run(60.0)
        starved = feed.starved_s
        feed.stalled = True
        feed.run(8.0)  # the connection broke off
        feed.stalled = False
        self.assertEqual(self.playback.holds, [True])  # held before it ran dry
        trickle = [0.25 * 0.3] * round(20.0 / 0.25)  # 20 s at 0.3x ...
        flood = [0.25 * 6.0] * round(5.0 / 0.25)  # ... then the backlog at 6x
        feed.sizes = itertools.chain(trickle, flood, itertools.repeat(0.25))
        feed.gaps = itertools.repeat(0.25)
        feed.run(20.0)
        self.assertEqual(self.playback.holds, [True])  # held all through the trickle
        feed.run(20.0)
        self.assertEqual(self.playback.holds, [True, False])  # it flows: it plays again
        self.assertLess(feed.starved_s - starved, 0.5)  # never in fits at the edge

    def test_a_silence_past_its_bursts_holds_vlc_in_time_and_a_reconnects_trickle_too(self):
        # Seen live on 2026-11-22 (17:45:30-17:46:12): on ~10 s bursts the edge stood still
        # 15 s (the connection broke off), VLC 15 s behind ran dry the first time (not held:
        # it waited for 1.5 bursts and 5 s of silence), then played the reconnect's first
        # trickle in fits for 18 s (pictures and sound dropped) until a hold came. Held in
        # time now, and through the trickle until the source shows real time.
        sid = self.start()
        feed = Feed(self, sid, burst=10.0, edge=10.0, metered=True).ready()
        feed.run(120.0)  # ~10 s bursts, counted
        self.assertEqual(self.timelines[-1]["target"], 10.0)
        starved, holds = feed.starved_s, len(self.playback.holds)
        feed.stalled = True
        self.engine._snapshots[sid]["reconnecting"] = True
        feed.run(15.0)  # the next burst does not come: the connection broke off
        self.assertEqual(self.playback.holds[holds:], [True])  # held before VLC ran dry
        feed.stalled = False
        self.engine._snapshots[sid]["reconnecting"] = False
        trickle = [0.25 * 0.4] * round(15.0 / 0.25)  # the reconnect: 15 s at 0.4x ...
        backlog = [0.25 * 6.0] * round(5.0 / 0.25)  # ... then its backlog at 6x
        feed.sizes = itertools.chain(trickle, backlog, itertools.repeat(0.25))
        feed.gaps = itertools.repeat(0.25)
        feed.run(15.0)
        self.assertEqual(self.playback.holds[holds:], [True])  # held all through the trickle
        feed.run(30.0)
        self.assertEqual(self.playback.holds[holds:], [True, False])  # real time: it plays
        self.assertLess(feed.starved_s - starved, 0.5)  # never dry, never in fits

    def test_after_a_long_silence_the_burst_that_ends_it_plays_the_hold_again(self):
        # Review I2: on 10 s bursts the edge stood still 15 s (no reconnect), then the bursts
        # came on time again: VLC, held in time, played again only at the second burst after
        # the silence, 10 s more of a still picture with a burst ahead (what came since the
        # source sent again left the burst that ended the silence out).
        sid = self.start()
        feed = Feed(self, sid, burst=10.0, edge=10.0, metered=True).ready()
        feed.run(120.0)
        holds, began = len(self.playback.holds), self.clock.now
        self.gap(feed, 15.0)
        self.assertEqual(self.playback.holds[holds:], [True])  # held in time
        released = None
        for _ in range(4 * 30):
            feed.run(0.25)
            if released is None and not self.playback.held:
                released = self.clock.now
        self.assertIsNotNone(released)
        self.assertLess(released - began, 25.0)  # the first burst after it came at 20 s

    def test_under_stable_a_hiccup_a_steady_source_has_room_for_is_not_held(self):
        # Review I3: Stable, steady raw TS 6 s ahead, VLC never dry: the early hold held VLC
        # 2.75 and 3.75 s in silences of 4.5 and 5.5 s it plays through (each a starvation to
        # the learned target). It is for a source that showed bursts this tune.
        for silence in (3.5, 4.5, 5.5):
            with self.subTest(silence=silence):
                self.live = self.make()
                sid = self.start(latency="stable", channel="s%g" % silence)
                feed = Feed(self, sid, burst=0.0, edge=30.0, starved=PlaybackState.PLAYING)
                feed.ready()
                self.live.go_live()
                feed.sync()
                feed.run(90.0)
                holds, starved = len(self.playback.holds), feed.starved_s
                self.gap(feed, silence)
                feed.run(30.0)
                self.assertEqual(self.playback.holds[holds:], [])
                self.assertEqual(feed.starved_s, starved)
                self.live.stop()
                self.engine.answer()

    def test_after_a_silence_vlc_had_room_for_a_steady_sources_trickle_is_held_in_time(self):
        # Review N2: since I3 a steady source lost its proof of real time after a silence VLC
        # had room for (its early hold stays off): a trickle then ran VLC dry until the rate
        # over 4 s showed it.
        sid = self.start(latency="stable")
        feed = Feed(self, sid, burst=0.0, edge=30.0, starved=PlaybackState.PLAYING)
        feed.ready()
        self.live.go_live()
        feed.sync()
        feed.run(30.0)
        self.gap(feed, 12.0)  # VLC runs dry once: a hold may come
        feed.run(200.0)
        ahead = self.timelines[-1]["live_edge"] - self.timelines[-1]["position"]
        self.assertGreater(ahead, 5.0)
        starved, holds = feed.starved_s, len(self.playback.holds)
        self.gap(feed, ahead - 1.5)  # VLC had room for it: 1.5 s left as it ends ...
        feed.sizes = itertools.repeat(0.15)  # ... then 0.3x at once
        feed.gaps = itertools.repeat(0.5)
        feed.nominal = feed.next_arrival = self.clock.now + 0.05
        feed.run(10.0)
        self.assertEqual(self.playback.holds[holds:], [True])  # held before it ran dry
        self.assertLess(feed.starved_s - starved, 0.1)

    def test_a_long_trickle_plays_its_cushion_after_30_s_held_then_holds_again(self):
        # The bound: a held picture beats choppy sound, but not for ever. After 30 s held with
        # the cushion back VLC plays it, and is held again at the edge: never in fits.
        feed = self.live_feed()
        self.gap(feed, 6.0)
        feed.run(60.0)
        starved = feed.starved_s
        feed.stalled = True
        feed.run(8.0)
        feed.stalled = False
        held = self.clock.now
        feed.sizes = itertools.repeat(0.25 * 0.3)  # 0.3x for good
        feed.gaps = itertools.repeat(0.25)
        released = None
        for _ in range(4 * 60):
            feed.run(0.25)
            if released is None and not self.playback.held:
                released = self.clock.now
        self.assertIsNotNone(released)
        self.assertAlmostEqual(released - held, 30.0, delta=8.5)  # (it held from the gap)
        self.assertEqual(self.playback.holds[:3], [True, False, True])  # held again
        self.assertLess(feed.starved_s - starved, 0.5)

    def test_a_bursty_sources_wait_for_its_next_burst_is_not_held(self):
        # A start this short comes only after the ready timeout (2.1).
        self.live = self.make(ready_timeout_ms=50)
        sid = self.start()
        feed = Feed(self, sid, burst=10.0, edge=3.0, starved=PlaybackState.PLAYING).ready()
        self.wait_until(lambda: self.playback.plays)
        feed.run(120.0)
        self.assertGreater(feed.starved_s, 5.0)  # it met the edge before bursts, again
        self.assertEqual(self.playback.holds, [])

    def test_lost_sound_opens_the_stream_again_where_it_plays(self):
        feed = self.live_feed()
        plays, before = len(self.playback.plays), self.live.position()
        self.playback.soundLost.emit()
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertIs(self.playback.plays[-1][1], PlayKind.LIVE_PIPELINE)
        self.assertLessEqual(before - self.live.position(), 2.0)  # the segment holding it
        self.assertGreaterEqual(before - self.live.position(), 0.0)
        feed.run(5.0)
        self.assertEqual(self.modes, ["pipeline"])


class PositionTests(LiveSessionCase):
    def test_position_follows_vlc_time(self):
        self.ready(segments(5, 3, start=10.0), live_edge=16.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.step(0.25, media=0.3)
        # 2.1: a clock at the rate, moved half way to each new reading of VLC's.
        self.assertAlmostEqual(self.live.position(), 10.525)
        for _ in range(8):
            self.step(0.25)
        self.assertAlmostEqual(self.live.position(), 10.55 + 2.0, delta=0.001)

    @staticmethod
    def clocked(leads, *, first_seq=5, start=10.0):
        """Closed 2 s spans whose first clock reference comes each of `leads` seconds before
        their first picture (None: not known)."""
        return [
            Span(
                first_seq + i,
                start + 2.0 * i,
                start + 2.0 * i + 2.0,
                False,
                "key",
                None,
                900_000 + 180_000 * i,
                None if lead is None else (900_000 + 180_000 * i - round(lead * 90_000)),
            )
            for i, lead in enumerate(leads)
        ]

    def test_the_shown_position_is_the_clock_lead_behind_vlcs_time(self):
        # 2.17.6 (the owner: captions "run faster"): VLC counts its time from the first clock
        # reference of the segment it opened, 0.7 s before that segment's first picture here:
        # what it shows is 0.7 s behind the position. The other segments' leads do not count.
        sid = self.ready(self.clocked([0.7, 1.0, 1.2]), live_edge=16.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.playback.plays, [self.stream(sid, 5)])
        self.assertAlmostEqual(self.live.clock_lead(), 0.7)
        self.assertAlmostEqual(self.live.shown_position(), self.live.position() - 0.7)
        # Known once, it stays when the buffer lets go of that segment.
        self.engine.buffer(sid, self.clocked([1.0, 1.2], first_seq=6, start=12.0), live_edge=18.0)
        self.assertAlmostEqual(self.live.clock_lead(), 0.7)

    def lead_with(self, spans):
        self.ready(spans, live_edge=16.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.live.shown_position(), self.live.position() - self.live.clock_lead())
        return self.live.clock_lead()

    def test_no_clock_lead_where_it_is_not_known(self):
        self.assertEqual(self.live.clock_lead(), 0.0)  # nothing plays
        # An older helper's span or a kept buffer's: no clock reference.
        self.assertEqual(self.lead_with(self.clocked([None, 0.7, 0.7])), 0.0)

    def test_no_clock_lead_from_spans_without_times(self):
        self.assertEqual(self.lead_with(segments(5, 3, start=10.0)), 0.0)

    def test_a_clock_far_from_its_pictures_is_no_lead(self):
        # 9 s before the first picture is no encoder's delay: the two are on different lines.
        self.assertEqual(self.lead_with(self.clocked([9.0, 0.7, 0.7])), 0.0)

    def test_a_clock_after_its_picture_is_no_lead(self):
        self.assertEqual(self.lead_with(self.clocked([-0.5, 0.7, 0.7])), 0.0)

    def test_a_vlc_time_jump_falls_back_to_wall_clock(self):
        # Stable's 6 s target: stay-live leaves the rate alone at this lag.
        self.ready(segments(0, 3), live_edge=6.0, latency="stable")
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertAlmostEqual(self.live.position(), 0.25)
        self.step(0.25, media=30.25)  # get_time jumps by 30 s
        self.assertAlmostEqual(self.live.position(), 0.5)
        self.step(0.25)
        self.assertAlmostEqual(self.live.position(), 0.75)
        self.assertAlmostEqual(self.timelines[-1]["position"], 0.75)

    def test_wall_clock_counts_the_rate(self):
        self.ready(segments(0, 30), live_edge=60.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(10.0)
        self.live.set_speed(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0, media=40.0)
        self.assertAlmostEqual(self.live.position(), 12.0)

    def test_a_paused_player_does_not_advance(self):
        self.ready(segments(0, 30), live_edge=60.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.playback.set_state(PlaybackState.PAUSED)
        self.step(30.0, media=0)
        self.assertEqual(self.live.position(), 0.0)


class SparseClockTests(LiveSessionCase):
    """2.1, measured on two public sparse-PCR HLS channels: VLC's get_time() stands
    still and steps by 2000 ms every 2 s. The old position rule took each step for a jump and
    counted a tick's wall time instead (0.09-0.16 of what VLC played): the lag read far too
    high (false catch-ups, a reopen at live every ~22 s), rate health saw a crawl and locked
    1x within seconds, the crawl check played the channel directly, and VLC's clock counted as
    frozen (starved) between its steps."""

    def setUp(self):
        super().setUp()
        self.live = self.make(tuning=LiveTuning(None))

    def tune(self, *, edge=12.0, burst=6.0, **kwargs):
        # Under Normal (the 6 s segments' target): the clock is the subject here; Auto's
        # learned target on such channels is tested in LearnedTargetTests and on the air.
        sid = self.start(latency="normal", channel="A")
        return Feed(self, sid, burst=burst, edge=edge, hls=True, pcr=2.0, **kwargs).ready()

    def errors(self, feed, seconds):
        """The position less VLC's real one at every tick for `seconds`."""
        out = []
        for _ in range(round(seconds / 0.25)):
            feed.run(0.25)
            out.append(self.live.position() - feed.position)
        return out

    def test_the_position_follows_vlc_between_its_steps(self):
        feed = self.tune(edge=8.0)  # within its band of a 6 s target: nothing to steer
        feed.run(10.0)
        errors = self.errors(feed, 120.0)
        self.assertLess(max(abs(e) for e in errors), 0.5)
        self.assertLess(abs(sum(errors) / len(errors)), 0.25)
        self.assertEqual(self.playback.rates, [])  # no false catch-up
        self.assertEqual(len(self.playback.plays), 1)  # and no reopen at live

    def test_a_channel_at_its_target_is_left_alone_for_minutes(self):
        feed = self.tune(edge=8.0)
        feed.run(300.0)
        self.assertLessEqual(changes(self.playback.rates), 2)
        self.assertEqual(len(self.playback.plays), 1)
        self.assertFalse(self.live._stay.rate_locked)
        self.assertEqual(self.modes, ["pipeline"])
        self.assertEqual(self.notices, [])
        self.assertEqual(self.live._tuning.get("A"), Tuning())

    def test_a_seek_back_and_go_live_start_the_clock_at_their_segment(self):
        feed = self.tune(edge=30.0, burst=2.0)
        feed.run(20.0)
        for action in ("back", "live"):
            with self.subTest(action=action):
                plays = len(self.playback.plays)
                if action == "back":
                    self.live.seek_relative(-20.0)
                else:
                    self.live.go_live()
                feed.sync()
                self.assertEqual(len(self.playback.plays), plays + 1)
                errors = self.errors(feed, 20.0)
                self.assertLess(max(abs(e) for e in errors), 0.5)
                self.assertEqual(len(self.playback.plays), plays + 1)  # nothing more opened

    def test_a_late_or_missing_step_never_locks_a_healthy_channels_rate(self):
        # One 4 s step closed a window with nothing played at the clock's
        # hold, and a healthy channel at 1.10x was locked at 1x for a day. Here stay-live
        # holds 1.10x for 5 minutes while every 5th-10th of VLC's 2 s stamps is missing.
        rng, gaps, k = random.Random(5), set(), 0
        while k < 400:
            k += rng.randint(5, 10)
            gaps.add(k)
        feed = self.tune(edge=60.0, burst=0.0)
        feed.missing = gaps.__contains__
        with mock.patch.object(self.live._stay, "update", return_value=Decision(1.10)):
            feed.run(300.0)
        self.assertFalse(self.live._stay.rate_locked)
        self.assertEqual(self.playback.rates[-1], 1.10)

    def test_a_cadence_turning_coarse_at_another_rate_locks_nothing(self):
        # Fine quanta, then 2 s stamps mid-channel while at 1.10x or
        # 0.95x, one of the first three new stamps missing: its clock stood still longer than
        # the old cadence's holds, a window counted nothing played, and rate health locked a
        # healthy channel at 1x for a day.
        for rate in (1.10, 0.95):
            for missing in (1, 2, 3):
                with self.subTest(rate=rate, missing=missing):
                    self.live = self.make(tuning=LiveTuning(None))
                    sid = self.start(latency="normal", channel="A")
                    feed = Feed(self, sid, burst=0.0, edge=60.0, hls=True).ready()
                    decision = Decision(rate)
                    with mock.patch.object(self.live._stay, "update", return_value=decision):
                        feed.run(30.0)
                        feed.pcr = 2.0
                        first = math.floor(feed.media / 2.0 + 1e-9) + missing
                        feed.missing = {first}.__contains__
                        feed.run(60.0)
                    self.assertFalse(self.live._stay.rate_locked)
                    self.assertEqual(self.live._tuning.get("A"), Tuning())

    def test_a_real_crawl_with_missing_steps_still_locks_1x(self):
        feed = self.tune(edge=60.0, burst=0.0, speed=0.6)
        feed.missing = lambda k: k % 7 == 0
        with mock.patch.object(self.live._stay, "update", return_value=Decision(1.10)):
            feed.run(15.0)
        self.assertTrue(self.live._stay.rate_locked)

    def stamps_jump(
        self, feed, by, *, ahead=4.0, reported=None, late=0.0, media=False, newer=0, every=30.0
    ):
        """A few seconds ahead of VLC its stamps jump by `by`; the helper reports `reported`
        seconds left out there, `late` seconds further on (or nothing), and `newer` more
        breaks `every` seconds after it (a flaky source: VLC far behind them). With `media` the
        timeline kept the step (under 3 s; or VLC really skipped): the media after it, already
        buffered, is that much later on the timeline. The position's errors from then on."""
        at = feed.position + ahead
        feed.jump_at, feed.jump_by, feed.media_step = at, by, media
        if media:
            feed.edge += by
        if reported is not None:
            feed.reported = [(at + late + every * k, reported) for k in range(newer + 1)]
        feed.push()
        errors = self.errors(feed, 30.0)
        self.assertEqual(feed.stamp_offset, by)  # VLC's clock did jump
        return errors

    def test_a_dropped_ten_second_jump_the_helper_reports_leaves_the_lag(self):
        # An HLS discontinuity whose PCR jumps forward 10 s moves VLC's
        # get_time with it, but neither the helper's timeline nor what VLC plays: taken for a
        # skip, the lag would read 10 s short (a false 0.95x until the next open).
        feed = self.tune(edge=8.0)
        feed.run(30.0)
        lag = self.timelines[-1]["lag"]
        errors = self.stamps_jump(feed, 10.0, reported=10.0)
        self.assertLess(max(abs(e) for e in errors), 0.5)
        self.assertAlmostEqual(self.timelines[-1]["lag"], lag, delta=1.0)
        self.assertTrue(all(rate >= 1.0 for rate in self.playback.rates))

    def test_a_viewer_far_behind_still_matches_its_break_among_many(self):
        # The helper kept the last eight breaks only, so a viewer minutes
        # behind on a flaky reconnecting source took older jumps for skips.
        feed = self.tune(edge=8.0)
        feed.run(30.0)
        lag = self.timelines[-1]["lag"]
        errors = self.stamps_jump(feed, 10.0, reported=10.0, newer=19)
        self.assertLess(max(abs(e) for e in errors), 0.5)
        self.assertAlmostEqual(self.timelines[-1]["lag"], lag, delta=1.0)

    def test_a_two_second_step_the_timeline_kept_is_followed(self):
        # The segmenter keeps a step under 3 s as media (a quick
        # reconnect, an HLS sequence gap on 2 s segments): VLC's clock and the timeline agree,
        # so the position moves with it and the lag stays the timeline's.
        feed = self.tune(edge=8.0)
        feed.run(30.0)
        lag = self.timelines[-1]["lag"]
        errors = self.stamps_jump(feed, 2.0, media=True)
        # (VLC's clock shows the step with its next stamp, up to 2 s after VLC is past it.)
        self.assertLess(max(abs(e) for e in errors[16 + 12 :]), 0.5)
        self.assertAlmostEqual(self.timelines[-1]["lag"], lag, delta=1.0)

    def test_a_reconnect_reported_a_gop_late_still_matches(self):
        # A steady raw-TS channel reconnects after an outage: its timestamps jump 10 s and the
        # segmenter's report may sit up to a GOP (here 1 s) from where VLC's clock jumps.
        sid = self.start(latency=AUTO, channel="A")
        feed = Feed(self, sid, burst=0.0, edge=3.0).ready()  # within its band: no steering
        feed.run(30.0)
        lag = self.timelines[-1]["lag"]
        errors = self.stamps_jump(feed, 10.0, reported=10.0, late=1.0)
        self.assertLess(max(abs(e) for e in errors), 0.5)
        self.assertAlmostEqual(self.timelines[-1]["lag"], lag, delta=1.0)

    def test_a_real_skip_unlike_a_reported_break_is_taken(self):
        feed = self.tune(edge=8.0)
        feed.run(30.0)
        feed.reported = [(feed.position + 4.0, 10.0)]  # a 10 s break ahead ...
        errors = self.stamps_jump(feed, 5.0, media=True)  # ... and VLC skips 5 s there
        self.assertLess(max(abs(e) for e in errors[16 + 16 :]), 0.5)

    def test_vlcs_clock_is_frozen_only_well_past_its_steps(self):
        feed = self.tune(edge=8.5)  # from the oldest segment, 6 s behind: the target
        feed.run(10.0)
        frozen = []
        for _ in range(80):
            feed.run(0.25)
            frozen.append(self.live._clock_frozen())
        self.assertFalse(any(frozen))  # never between its 2 s steps
        while self.playback.ms == round(feed.media * 1000):  # until just after a step
            feed.run(0.25)
        for _ in range(8):
            if self.playback.ms != round(feed.media * 1000):
                break
            feed.run(0.25)
        feed.speed_1x = 0.0  # VLC stands still while it says Playing
        waited = 0.0
        while not self.live._clock_frozen() and waited < 10.0:
            feed.run(0.25)
            waited += 0.25
        self.assertGreater(waited, 2.0)  # not at its own interval ...
        self.assertLessEqual(waited, 1.5 * 2.0 + 0.25 + 0.5)  # ... but soon after it

    def test_a_catch_up_on_a_two_second_clock_is_not_taken_for_a_crawl(self):
        feed = self.tune(edge=20.0, burst=2.0)  # 18 s behind a 2.5 s target: 1.10x
        feed.run(200.0)
        self.assertEqual(max(self.playback.rates), 1.10)
        self.assertFalse(self.live._stay.rate_locked)
        self.assertEqual(self.modes, ["pipeline"])
        self.assertLess(self.timelines[-1]["lag"], TARGETS["normal"] + 1.5)

    def test_a_real_crawl_on_a_two_second_clock_still_locks_1x(self):
        feed = self.tune(edge=20.0, burst=2.0, speed=0.6)
        feed.run(20.0)
        self.assertTrue(self.live._stay.rate_locked)
        self.assertEqual(self.playback.rates[-1], 1.0)
        self.assertEqual(self.modes, ["pipeline"])  # at 1x it plays as it should

    def test_the_crawl_check_leaves_a_healthy_two_second_clock_alone(self):
        feed = self.tune()
        feed.run(120.0)
        self.assertEqual(self.modes, ["pipeline"])
        self.assertNotIn(CrawlFallbackTests.CRAWLING, self.notices)
        self.assertFalse(self.live._tuning.get("A").direct)

    def test_a_real_crawl_at_1x_on_a_two_second_clock_still_plays_directly(self):
        feed = self.tune(edge=8.0, speed=0.6, speed_1x=0.6)
        feed.run(60.0)
        self.engine.answer()
        self.assertEqual(self.modes[-1], "direct")
        self.assertEqual(self.notices, [CrawlFallbackTests.CRAWLING])
        self.assertTrue(self.live._tuning.get("A").direct)


class InterruptionTests(LiveSessionCase):
    def pause_past_the_ring(self, sid):
        """Pause for 5 minutes, while the ring moves on to 300-312 s."""
        self.live.toggle_pause()
        self.playback.set_state(PlaybackState.PAUSED)
        self.step(300.0, media=0)
        self.engine.buffer(sid, segments(150, 6, start=300.0), live_edge=312.5)

    def test_a_long_pause_past_the_ring_reopens_at_a_chosen_speed(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(0.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.set_speed(1.5)
        self.step(0.25, media=0.375)
        self.pause_past_the_ring(sid)
        plays = len(self.playback.plays)
        self.live.toggle_pause()
        self.assertEqual(len(self.playback.plays), plays + 1)  # reopened in the ring
        self.assertEqual(self.playback.rates[-1], 1.5)  # (for the new media too)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25, media=0.375)
        self.assertEqual(self.timelines[-1]["rate"], 1.5)

    def test_a_long_pause_past_the_ring_rewinds_a_margin_past_the_oldest(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.pause_past_the_ring(sid)
        self.live.toggle_pause()
        # Half way into this short ring, so the next eviction does not beat VLC's request.
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 153))
        self.assertEqual(self.notices, [REWOUND])
        self.assertEqual(self.live.position(), 306.0)
        self.assertEqual(self.playback.paused, [True])  # reopened, not unpaused in place
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True])

    def test_a_pause_past_a_long_ring_resumes_30_s_inside_it(self):
        # 9 minutes held, paused for 15: a bitrate that rises a little or a wait took a 5 s
        # margin away within minutes, and every time the picture broke and rewound again.
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.live.toggle_pause()
        self.playback.set_state(PlaybackState.PAUSED)
        self.step(900.0, media=0)
        self.engine.buffer(sid, segments(200, 270, start=400.0), live_edge=940.5)
        self.live.toggle_pause()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 215))
        self.assertEqual(self.live.position(), 430.0)
        self.assertEqual(self.notices, [REWOUND])

    def test_a_short_ring_rewinds_half_way_into_it(self):
        # A ring under a minute (a 4K channel in the smallest memory) keeps half of it ahead.
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.engine.buffer(sid, segments(150, 20, start=300.0), live_edge=340.0)
        self.playback.set_state(PlaybackState.ENDED)
        self.playback.ended.emit()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 160))  # 320: 20 s in
        self.assertEqual(self.notices, [REWOUND])

    def test_a_resume_inside_the_buffer_unpauses_in_place(self):
        self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.live.toggle_pause()
        self.assertEqual(self.playback.paused, [True, False])
        self.assertEqual(len(self.playback.plays), 1)

    def test_an_ended_stream_past_the_ring_reopens_a_margin_past_the_oldest(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.engine.buffer(sid, segments(50, 6, start=100.0), live_edge=112.0)
        self.playback.set_state(PlaybackState.ENDED)
        self.playback.ended.emit()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 53))
        self.assertEqual(self.notices, [REWOUND])

    def test_a_short_ring_rewinds_to_its_newest_closed_segment_at_most(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.engine.buffer(sid, segments(50, 2, start=100.0), live_edge=104.5)
        self.playback.set_state(PlaybackState.ENDED)
        self.playback.ended.emit()
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 51))

    def test_a_rewind_is_said_once_per_resume(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.pause_past_the_ring(sid)
        self.live.toggle_pause()
        # The ring moved on again before VLC's request: a 404, and the retry rewinds too.
        self.engine.buffer(sid, segments(156, 6, start=312.0), live_edge=324.5)
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 159))
        self.assertEqual(self.notices, [REWOUND])
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.live.toggle_pause()  # a second long pause is news again
        self.playback.set_state(PlaybackState.PAUSED)
        self.step(300.0, media=0)
        self.engine.buffer(sid, segments(300, 6, start=600.0), live_edge=612.5)
        self.live.toggle_pause()
        self.assertEqual(self.notices, [REWOUND, REWOUND])

    def test_an_error_inside_the_buffer_reopens_at_the_position(self):
        sid = self.ready(segments(0, 5), live_edge=10.5)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(1.0)
        self.step(1.0)
        self.step(1.0)  # 3.0: segment 1
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be played")
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 1))
        self.assertEqual(self.notices, [])
        self.assertEqual(self.failures, [])

    def test_errors_without_playing_end_in_direct_play(self):
        self.live = self.make(ready_timeout_ms=1000)
        sid = self.ready(segments(0, 5), live_edge=10.5)
        with self.assertLogs("services.live.live_session", "WARNING"):
            for _ in range(3):
                self.clock.now += 0.6
                self.playback.errorOccurred.emit("The stream could not be opened")
        self.assert_falls_back(sid, LOST, 3)  # ready, two reopens
        self.assertEqual(self.notices, [LOST])
        self.assertEqual(self.modes, ["pipeline", "direct"])

    def test_a_synchronous_open_error_retries_on_the_tick_without_recursion(self):
        self.live = self.make(ready_timeout_ms=1000)
        self.playback.fail_on_play = True
        sid = self.ready(segments(0, 5), live_edge=10.5)
        self.assertEqual(len(self.playback.plays), 1)
        self.step(0.5)
        self.assertEqual(len(self.playback.plays), 2)
        timelines = len(self.timelines)
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.step(1.1)  # over a second of failures since the first retry
        self.assertEqual(len(self.timelines), timelines)  # nothing after the fallback
        self.playback.fail_on_play = False
        self.assert_falls_back(sid, LOST, 2)

    def test_after_the_session_ended_an_error_does_not_reopen(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)  # a tick: the session knows the buffer up to 6 s
        self.engine.sessionEnded.emit(sid)
        self.engine.reset(sid)  # a helper death took the ended buffer
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be played")
        self.assertEqual(len(self.playback.plays), 1)
        self.assertTrue(self.timelines[-1]["ended"])
        self.assertEqual(self.notices, [])
        self.assertEqual(self.engine.closed, [])
        self.step(0.25, media=0)
        self.assertTrue(self.timelines[-1]["ended"])
        self.assertEqual(self.timelines[-1]["live_edge"], 6.0)

    def test_a_disk_failure_after_ready_goes_live_on_the_ram_ring(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.live.seek_to(2.0)
        # The failure arrives before any state of the swapped-in RAM ring.
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.assertEqual(self.notices, [DISK])
        self.assertEqual(len(self.playback.plays), 2)
        self.playback.errorOccurred.emit("The stream could not be played")  # cut off
        self.assertEqual(len(self.playback.plays), 2)  # not reopened on the old spans
        self.engine.buffer(sid, segments(10, 1, start=20.0), live_edge=23.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 10))
        self.assertEqual(self.notices, [DISK])
        self.assertEqual(self.modes, ["pipeline"])

    def test_a_disk_failure_without_a_new_state_falls_back(self):
        self.live = self.make(ready_timeout_ms=1000)
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.step(0.25)
        self.step(1.5)  # past the ready timeout, but under the 2 s floor
        self.assertEqual(self.engine.closed, [])
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.step(0.6)
        self.assert_falls_back(sid, LOST, 1)

    def test_an_ad_break_does_not_count_toward_the_disk_deferral(self):
        # Task 4 M6: a live site's break sends nothing; the RAM ring's first state is waited
        # for from the break's end, never played directly (the ads) meanwhile.
        self.live = self.make(ready_timeout_ms=1000)
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionUpdated.emit(sid, dict(self.engine._snapshots[sid], ad_break=True))
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        for _ in range(40):  # 10 s of the break
            self.step(0.25)
        self.assertEqual(self.engine.closed, [])
        self.engine.sessionUpdated.emit(sid, dict(self.engine._snapshots[sid], ad_break=False))
        self.assertEqual(self.engine.closed, [])  # (a state: the RAM ring's, it goes on)

    def test_the_helper_starts_back_by_the_captions_floor(self):
        # Task 9 M6: a tune with AI captions on (their floor known from the channel before)
        # asks the helper for a start that far back at least, never Stable's 6 s alone.
        for floor in (0.0, 8.0):
            with self.subTest(floor=floor):
                self.live = self.make()
                self.live.set_caption_floor(floor)
                self.start(latency="stable")
                target = self.engine.opened[-1][2]["target"]
                if floor:
                    self.assertGreaterEqual(target, floor)
                else:
                    self.assertEqual(target, live_session.start_target("stable"))

    def test_a_pause_does_not_extend_the_disk_deferral(self):
        self.live = self.make(ready_timeout_ms=1000)
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.step(0.25)
        self.step(1.5)
        self.live.toggle_pause()  # VLC reports "paused"
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.step(0.5)  # 2.25 s since the failure: past the 2 s bound
        self.assert_falls_back(sid, LOST, 1)

    def test_an_interruption_during_the_disk_deferral_waits_for_its_bound(self):
        self.live = self.make(ready_timeout_ms=1000)
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.step(0.25)
        self.step(1.1)  # over the 1 s ready timeout, within the 2 s deferral bound
        self.playback.errorOccurred.emit("The stream could not be played")  # cut off
        self.assertEqual(self.engine.closed, [])
        self.engine.buffer(sid, segments(10, 3, start=20.0), live_edge=26.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 12))

    def test_the_disk_deferral_waits_a_burst_for_hls(self):
        self.live = self.make(ready_timeout_ms=1000)
        sid = self.ready(segments(0, 10), live_edge=20.0, burst=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.step(0.25)
        self.step(7.5)  # the next burst may take 6 s to bring the RAM ring's first state
        self.assertEqual(self.engine.closed, [])
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.step(0.6)
        self.assert_falls_back(sid, LOST, 1)

    def test_user_actions_during_the_disk_deferral_wait_for_the_fresh_state(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.live.seek_to(6.0)
        self.live.toggle_pause()  # resume
        self.assertEqual(self.playback.paused, [True])
        self.assertEqual(len(self.playback.plays), 1)  # nothing on the lost disk ring
        self.engine.buffer(sid, segments(10, 3, start=20.0), live_edge=26.0)
        # The seek runs on the RAM ring: 6.0 is gone, so its oldest point, playing.
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 10))
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.playback.paused, [True])

    def test_go_live_during_the_disk_deferral_waits_for_the_fresh_state(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.live.seek_to(4.0)
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.live.go_live()
        self.assertEqual(len(self.playback.plays), 2)
        self.engine.buffer(sid, segments(10, 3, start=20.0), live_edge=26.0)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 12))

    def test_the_source_giving_up_before_the_ram_ring_reports_falls_back(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.live.seek_to(4.0)
        self.engine.sessionFailed.emit(sid, "disk", "The disk buffer failed.")
        self.engine.sessionFailed.emit(sid, "network", "The stream could not be reached.")
        self.assert_falls_back(sid, LOST, 2)  # no history is left to play
        self.assertEqual(self.notices, [DISK, LOST])

    def test_the_source_giving_up_at_live_falls_back(self):
        for kind in ("network", "timeout", "http", "tls", "unsupported", "crashed", "new-kind"):
            with self.subTest(kind=kind):
                self.notices.clear()
                self.modes.clear()
                sid = self.ready(segments(0, 7), live_edge=14.0)
                self.playback.set_state(PlaybackState.PLAYING)
                for k in range(1, 16):  # the source sends on, 11.5 s more than the target
                    self.engine.buffer(sid, segments(0, 7), live_edge=14.0 + 0.25 * k)
                    self.step(0.25)
                self.assertGreater(self.playback.rates[-1], 1.0)  # far behind: after 3 s
                plays = len(self.playback.plays)
                self.engine.sessionFailed.emit(sid, kind, "The stream could not be reached.")
                self.assert_falls_back(sid, LOST, plays)
                self.assertEqual(self.playback.rates[-1], 1.0)
                self.assertEqual(self.notices, [LOST])
                self.assertEqual(self.modes, ["pipeline", "direct"])
                self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped.")
                self.assertEqual(self.notices, [LOST])  # one fallback only

    def test_the_source_giving_up_while_shifted_plays_the_buffer_to_its_end(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(4.0)
        self.playback.set_state(PlaybackState.PLAYING)
        plays = len(self.playback.plays)
        self.engine.sessionFailed.emit(sid, "network", "The stream could not be reached.")
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped.")  # ignored
        self.assertEqual(self.notices, [BUFFERED])
        self.assertTrue(self.timelines[-1]["ended"])
        self.assertEqual(self.engine.closed, [])
        self.assertEqual(len(self.playback.plays), plays)
        self.live.seek_to(8.0)  # the buffer is still there
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 4))
        self.step(0.25)
        self.assertTrue(self.timelines[-1]["ended"])
        self.playback.set_state(PlaybackState.ENDED)
        self.playback.ended.emit()  # the end of what was buffered
        self.assert_falls_back(sid, LOST, plays + 1)
        self.assertEqual(self.notices, [BUFFERED, LOST])

    def test_go_live_after_the_source_gave_up_falls_back(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.live.seek_to(4.0)
        self.engine.sessionFailed.emit(sid, "http", "The provider refused the stream.")
        self.assertEqual(self.notices, [BUFFERED])
        self.live.go_live()
        self.assert_falls_back(sid, LOST, 2)

    def test_a_session_crash_while_shifted_plays_the_buffer(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.live.seek_to(4.0)
        self.engine.sessionFailed.emit(sid, "crashed", "The live buffer stopped unexpectedly.")
        self.assertEqual(self.notices, [BUFFERED])
        self.assertTrue(self.timelines[-1]["ended"])
        self.playback.errorOccurred.emit("The stream could not be played")
        self.assert_falls_back(sid, LOST, 2)

    def test_direct_play_errors_are_reported(self):
        # Without a buffer before it, a direct play's error is reported at once.
        self.engine.lose()
        self.start()
        plays = len(self.playback.plays)
        self.playback.errorOccurred.emit("The stream could not be played")
        self.assertEqual(self.failures, ["The stream could not be played"])
        self.assertEqual(len(self.playback.plays), plays)

    def fall_back_on_one_stream(self, kind="network"):
        """Plays from the buffer until the source gives up at the live edge; the direct play
        opens once the buffer's upstream is closed. The plays before it."""
        self.live = self.make(retry_ms=(20, 30, 40))
        self.failures.clear()
        self.notices.clear()
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        plays = len(self.playback.plays)
        self.engine.sessionFailed.emit(sid, kind, "The stream could not be reached.")
        self.assertIn(sid, self.engine.closed)
        self.assertEqual(len(self.playback.plays), plays)  # the buffer still holds it
        self.engine.answer()  # its upstream is closed
        self.assertEqual(self.playback.plays[-1], DIRECT)
        return plays

    def test_a_fallback_on_a_one_stream_provider_tries_its_direct_play_again(self):
        """A provider that allows one stream (2.1): its source gave up at the
        live edge, the direct play failed at once ("The stream could not be opened": the
        provider still counted the buffer's connection) and nothing played for minutes. The
        direct play opens only once the buffer's upstream is closed (never two connections),
        and a failure right after is tried again up to three times (3, 5 and 10 s apart),
        "Reconnecting…" each time. A channel that played in the tune (through the buffer, here)
        then comes back by itself (`ReviveTests`): never reported, never given up on."""
        self.patch_revive((5.0,))
        for kind in ("network", "crashed"):
            with self.subTest(kind=kind):
                plays = self.fall_back_on_one_stream(kind)
                self.playback.set_state(PlaybackState.ERROR)
                for tries in range(1, 4):
                    self.playback.errorOccurred.emit("The stream could not be opened")
                    self.assertEqual(self.failures, [])  # not yet: again after a while
                    self.assertEqual(self.notices[-1], RECONNECTING)
                    self.wait_until(lambda: len(self.playback.plays) == plays + 1 + tries)
                    self.assertEqual(self.playback.plays[-1], DIRECT)
                self.playback.errorOccurred.emit("The stream could not be opened")
                self.assertEqual(self.failures, [])
                self.assertEqual(self.retries[-1], 5.0)  # the revive's wait, said
                pause(80)
                self.assertEqual(len(self.playback.plays), plays + 4)  # four tries, then waits
                self.assertEqual(self.notices.count(RECONNECTING), 3)

    def test_a_direct_play_that_timed_out_is_not_tried_again_quickly(self):
        """A provider that does not answer times out after VLC's open
        timeout (20 s), and retrying that showed "Reconnecting…" for a minute and a half.
        Only a failure within a few seconds of its play call is tried again so; a channel
        that played in the tune waits for its revive instead (`ReviveTests`)."""
        self.patch_revive((5.0,))
        plays = self.fall_back_on_one_stream()
        self.clock.now += 20.0  # VLC gave up opening it
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("Timed out opening the stream")
        self.assertEqual(self.failures, [])
        self.assertEqual(self.retries, [5.0])
        self.assertNotIn(RECONNECTING, self.notices)
        pause(80)
        self.assertEqual(len(self.playback.plays), plays + 1)

    def test_a_retry_that_times_out_waits_for_the_revive(self):
        self.patch_revive((5.0,))
        plays = self.fall_back_on_one_stream()
        self.clock.now += 4.0  # refused within a few seconds: tried again
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.failures, [])
        self.wait_until(lambda: len(self.playback.plays) == plays + 2)
        self.clock.now += 20.0  # the retry timed out
        self.playback.errorOccurred.emit("Timed out opening the stream")
        self.assertEqual((self.failures, self.retries), ([], [5.0]))
        pause(80)
        self.assertEqual(len(self.playback.plays), plays + 2)
        self.assertEqual(self.notices.count(RECONNECTING), 1)

    def test_a_fallback_that_played_opens_again_after_a_later_error(self):
        self.patch_revive((0.02, 5.0))
        plays = self.fall_back_on_one_stream()
        self.playback.set_state(PlaybackState.PLAYING)  # it played
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be played")
        self.assertEqual(self.failures, [])
        self.wait_until(lambda: len(self.playback.plays) == plays + 2)
        self.assertEqual(self.playback.plays[-1], DIRECT)


class ReviveTests(LiveSessionCase):
    """A channel that played in the tune comes back by itself while it stays chosen
    (`services.revive`). The owner's channel (2026-11-09): its source gave up, the direct
    play ended twice, "The stream ended", and the picture stayed dead for 74 minutes."""

    def direct_that_played(self, revive=True):
        """Time-shift is off: the channel plays directly, and played. The plays so far."""
        self.engine.lose()
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            revive=revive,
        )
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.playback.set_state(PlaybackState.PLAYING)
        return len(self.playback.plays)

    def end(self):
        self.playback.set_state(PlaybackState.ENDED)
        self.playback.ended.emit()

    def test_an_ended_direct_play_opens_again_after_growing_waits_forever(self):
        self.patch_revive((0.02, 0.05, 0.08))
        plays = self.direct_that_played()
        stops = self.playback.stops
        self.assertTrue(self.live.revives())
        waits = []
        for count in range(1, 6):
            self.end()
            waits.append(self.retries[-1])
            self.assertIsNotNone(self.live.retry_in())
            self.wait_until(lambda: len(self.playback.plays) == plays + count)
            self.assertEqual(self.playback.plays[-1], DIRECT)  # the same stream
            self.assertEqual(self.retries[-1], 0.0)  # it opens now
        self.assertEqual(waits, [0.02, 0.05, 0.08, 0.08, 0.08])  # the last, each time on
        # The same player, so the same budget slot: nothing stopped, no session opened.
        self.assertEqual(self.playback.stops, stops)
        self.assertEqual(self.engine.opened, [])
        self.assertEqual(self.failures, [])

    def test_failing_to_open_again_keeps_waiting(self):
        self.patch_revive((0.02, 0.05))
        plays = self.direct_that_played()
        self.end()
        self.wait_until(lambda: len(self.playback.plays) == plays + 1)
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")  # still down
        self.assertEqual(self.failures, [])
        self.assertEqual(self.retries[-1], 0.05)
        self.wait_until(lambda: len(self.playback.plays) == plays + 2)

    def test_playing_again_ends_the_wait_and_playing_well_starts_the_waits_anew(self):
        self.patch_revive((0.02, 0.05, 0.08), healthy=0.1)
        plays = self.direct_that_played()
        self.end()
        self.wait_until(lambda: len(self.playback.plays) == plays + 1)
        self.end()  # it opened, but ended before it played
        self.assertEqual(self.retries[-1], 0.05)
        self.wait_until(lambda: len(self.playback.plays) == plays + 2)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.retries[-1], -1.0)  # no wait any more
        self.assertIsNone(self.live.retry_in())
        self.assertFalse(self.live.retry_now())  # nothing to try
        self.end()  # briefly: the waits go on growing
        self.assertEqual(self.retries[-1], 0.08)
        self.wait_until(lambda: len(self.playback.plays) == plays + 3)
        self.playback.set_state(PlaybackState.PLAYING)
        self.clock.now += 0.2  # it played well
        self.end()
        self.assertEqual(self.retries[-1], 0.02)

    def test_retry_now_opens_at_once(self):
        self.patch_revive((60.0,))
        plays = self.direct_that_played()
        self.end()
        self.assertEqual(self.retries[-1], 60.0)
        self.assertTrue(self.live.retry_now())
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertEqual(self.retries[-1], 0.0)

    def test_a_channel_change_or_a_stop_ends_the_wait(self):
        self.patch_revive((0.05,))
        plays = self.direct_that_played()
        self.end()
        self.live.stop()
        self.assertEqual(self.retries[-1], -1.0)
        self.assertEqual(self.active_timers(), [])
        pause(120)
        self.assertEqual(len(self.playback.plays), plays)

    def test_a_tune_that_never_played_is_reported_as_before(self):
        self.engine.lose()
        self.start()
        self.assertFalse(self.live.revives())
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.failures, ["The stream could not be opened"])
        self.assertEqual(self.retries, [])

    def test_an_address_no_player_is_handed_is_final(self):
        plays = self.direct_that_played()
        self.playback.errorOccurred.emit(NO_STREAM)
        self.assertEqual(self.failures, [NO_STREAM])
        pause(30)
        self.assertEqual(len(self.playback.plays), plays)

    def test_without_revive_an_end_is_the_callers(self):
        # An STB portal's channel: its link is made again instead (ui.live_controls).
        self.patch_revive((0.02,))
        plays = self.direct_that_played(revive=False)
        self.assertFalse(self.live.revives())
        self.end()
        self.playback.errorOccurred.emit("The stream could not be played")
        self.assertEqual(self.failures, ["The stream could not be played"])
        pause(60)
        self.assertEqual((len(self.playback.plays), self.retries), (plays, []))

    def helper_says(self, sid, **fields):
        self.engine._snapshots[sid].update(fields)
        self.engine.sessionUpdated.emit(sid, dict(self.engine._snapshots[sid]))

    def test_the_helpers_wait_for_the_channel_is_said_and_retry_now_asks_it(self):
        self.live._wall = lambda: 50_000.0
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertFalse(self.live.retry_now())  # nothing waits
        self.helper_says(sid, reconnecting=True, retry_at=50_030.0)
        self.assertEqual(self.retries, [30.0])
        self.assertEqual(self.live.retry_in(), 30.0)
        self.helper_says(sid, reconnecting=True, retry_at=50_030.0)  # the same wait: once
        self.assertEqual(self.retries, [30.0])
        self.assertTrue(self.live.retry_now())
        self.assertEqual(self.engine.retry_nows, [sid])
        self.helper_says(sid, reconnecting=False, retry_at=None)  # it came back
        self.assertEqual(self.retries, [30.0, -1.0])
        self.assertTrue(self.live.is_pipeline())
        self.assertEqual(self.engine.closed, [])

    def test_vlc_never_falls_back_while_the_helper_waits_for_the_channel(self):
        self.live = self.make(ready_timeout_ms=1000)
        self.live._wall = lambda: 50_000.0
        sid = self.ready(segments(0, 5), live_edge=10.5)
        self.playback.set_state(PlaybackState.PLAYING)
        self.helper_says(sid, reconnecting=True, retry_at=50_120.0)
        for _ in range(5):  # VLC ran out and kept failing, far past the ready timeout
            self.clock.now += 0.6
            self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertNotIn(sid, self.engine.closed)
        self.assertNotIn(DIRECT, self.playback.plays)
        self.assertEqual(self.modes, ["pipeline"])

    def test_a_refusal_while_waiting_ends_the_wait_and_is_never_asked_again(self):
        self.live._wall = lambda: 50_000.0
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.helper_says(sid, reconnecting=True, retry_at=50_030.0)
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
        self.assertEqual(self.retries, [30.0, -1.0])
        self.assertEqual(self.failures, [STREAM_LIMIT])
        self.assertNotIn(DIRECT, self.playback.plays)


class InputReleaseTests(LiveSessionCase):
    """A provider stream VLC played directly counts as released once libVLC let go of it."""

    def direct(self):
        self.engine.lose()
        self.start()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.playback.holding = True

    def test_a_direct_channel_is_released_once_vlc_let_go_of_it(self):
        self.direct()
        self.live.stop()
        self.assertEqual(self.releases, [])  # VLC may still hold the provider connection
        self.playback.let_go()
        self.assertEqual(self.releases, [True])
        self.playback.let_go()
        self.assertEqual(self.releases, [True])
        self.assertEqual(self.active_timers(), [])

    def test_the_wait_for_vlc_is_capped(self):
        self.patch("_CLOSE_CAP_MS", 50)
        self.direct()
        with self.assertLogs("services.live.live_session", "WARNING"):
            self.live.stop()
            self.wait_until(lambda: self.releases)
        self.assertEqual(self.active_timers(), [])

    def test_a_start_after_a_direct_channel_waits_for_vlc_to_let_go(self):
        self.direct()
        self.engine.up = True
        self.live.use_engine(self.engine)  # time-shift is back (a restarted engine)
        self.live.stop()
        self.start()
        self.assertEqual(self.engine.opened, [])  # the old provider stream is still open
        self.playback.let_go()
        self.assertEqual(len(self.engine.opened), 1)
        self.assertEqual(self.releases, [True])

    def test_a_pipeline_stop_does_not_wait_for_vlc(self):
        self.ready(segments(0, 2))  # VLC plays the loopback stream, not the provider
        self.playback.holding = True
        self.live.stop()
        self.engine.answer()
        self.assertEqual(self.releases, [True])


class LostClockTests(LiveSessionCase):
    """VLC plays on while its clock reads 0 (2.4.2: 8732 s behind with the dot green): the
    position stood still, stay-live waited as for a starved VLC, and the lag grew a second
    a second. Past `_CLOCK_LOST_S` with media ahead it opens again."""

    def tune(self, edge=20.0):
        self.start(channel="A")
        self.engine.answer()  # the channel before closes
        return Feed(self, self.engine.last_sid, burst=0.0, edge=edge).ready()

    def test_a_clock_lost_at_live_opens_at_live_again(self):
        feed = self.tune()
        feed.run(20.0)
        plays = len(self.playback.plays)
        feed.clock_lost = True
        feed.run(9.0)
        self.assertEqual(len(self.playback.plays), plays)  # a while, as for a starved VLC
        feed.run(2.0)
        self.assertEqual(len(self.playback.plays), plays + 1)
        feed.run(10.0)
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertEqual(self.timelines[-1]["mode"], "live")
        self.assertLess(self.timelines[-1]["lag"], 5.0)

    def test_a_clock_lost_while_time_shifted_opens_where_vlc_got_to(self):
        feed = self.tune(edge=80.0)
        feed.run(5.0)
        self.live.seek_to(20.0)
        feed.sync()
        feed.run(5.0)
        before, plays = self.live.position(), len(self.playback.plays)
        feed.clock_lost = True
        feed.run(11.0)  # (counted once it stood still past its steps)
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.assertAlmostEqual(self.live.position(), before + 10.0, delta=2.5)

    def test_a_clock_that_never_moved_since_the_open_is_left_alone(self):
        # Nothing says VLC's clock works on this stream: opening again would not help, and it
        # would open again and again.
        feed = self.tune()
        plays = len(self.playback.plays)
        feed.clock_lost = True
        feed.run(40.0)
        self.assertEqual(len(self.playback.plays), plays)

    def test_a_clock_standing_still_while_the_source_stalls_is_waited_out(self):
        # As libVLC 3 does: Playing while it ran dry, and a few seconds to refill once data
        # comes again, its clock still standing; the stall's time counts for nothing.
        for starved in (PlaybackState.BUFFERING, PlaybackState.PLAYING):
            with self.subTest(starved=starved):
                self.live = self.make()
                self.start(channel="A")
                self.engine.answer()
                feed = Feed(
                    self, self.engine.last_sid, burst=0.0, edge=20.0, starved=starved, recover=3.0
                ).ready()
                feed.run(20.0)
                plays = len(self.playback.plays)
                feed.stalled = True
                feed.run(30.0)  # VLC ran dry at the edge and waits there
                feed.stalled = False
                feed.run(8.0)
                self.assertEqual(len(self.playback.plays), plays)


class EngineShutdownTests(LiveSessionCase):
    def test_after_the_engine_shut_down_nothing_waits_for_its_close(self):
        self.ready(segments(0, 2))
        self.live.stop()
        self.assertEqual(self.releases, [])
        with self.assertNoLogs("services.live.live_session", "WARNING"):
            self.live.engine_shut_down()
            pause(10)
        self.assertEqual(self.releases, [True])  # at once, not after the close cap
        self.assertEqual(self.active_timers(), [])

    def test_starts_play_directly_until_another_engine_is_used(self):
        old = self.engine
        self.live.engine_shut_down()
        self.start()
        self.assertEqual(old.opened, [])
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.live.stop()
        self.engine = FakeEngine()
        self.live.use_engine(self.engine)
        sid = self.ready(segments(0, 2))
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 0))
        old.available.emit(False)  # the old engine is no longer heard
        old.sessionFailed.emit(sid, "network", "The stream could not be reached.")
        self.assertTrue(self.live.is_pipeline())
        self.live.stop()
        self.engine.answer()  # the cleanup answers only the first engine
        self.assertEqual(self.active_timers(), [])


class StreamLimitTests(LiveSessionCase):
    """The provider refused for its connection limit: playing directly would be refused too."""

    def assert_refused(self, sid, plays, message=STREAM_LIMIT):
        self.assertIn(sid, self.engine.closed)
        self.engine.answer()
        self.assertEqual(len(self.playback.plays), plays)  # nothing direct
        self.assertEqual(self.failures, [message])
        self.assertNotIn("direct", self.modes)
        self.assertFalse(self.live.is_pipeline())
        self.assertEqual(self.active_timers(), [])
        self.live.stop()
        self.assertEqual(self.releases, [True])

    def test_before_ready(self):
        sid = self.start()
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
        self.assertEqual(self.notices, [])  # not "Time-shift isn't available"
        self.assert_refused(sid, 0)

    def test_at_the_live_edge(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        stops = self.playback.stops
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
        self.assertEqual(self.playback.stops, stops + 1)
        self.assertEqual(self.modes, ["pipeline", ""])  # nothing plays any more
        self.assert_refused(sid, 1)

    def test_a_plain_403_is_reported_as_such(self):
        sid = self.start()
        self.engine.sessionFailed.emit(sid, "http", STREAM_REFUSED)
        self.assertEqual(self.modes, [])  # it never played
        self.assert_refused(sid, 0, STREAM_REFUSED)

    def test_while_shifted_the_buffer_plays_to_its_end_first(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(4.0)
        self.playback.set_state(PlaybackState.PLAYING)
        plays = len(self.playback.plays)
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
        self.assertEqual(self.notices, [BUFFERED])
        self.assertEqual(self.failures, [])
        self.playback.set_state(PlaybackState.ENDED)
        self.playback.ended.emit()
        self.assertEqual(self.notices, [BUFFERED])
        self.assert_refused(sid, plays)

    def test_another_http_failure_still_plays_directly(self):
        sid = self.start()
        self.engine.sessionFailed.emit(sid, "http", "The channel could not be reached over HTTP.")
        self.assert_falls_back(sid, UNAVAILABLE, 0)

    def not_live(self, sid, count):
        """The helper dropped `count` answers as recordings since one was live (2.8.11)."""
        self.engine.receive(sid, 188 * 20)
        self.engine._snapshots[sid]["not_live"] = count
        self.engine.sessionUpdated.emit(sid, dict(self.engine._snapshots[sid]))

    def test_a_tune_answered_with_a_recording_waits_while_the_helper_asks_again(self):
        # 2.8.11: played directly, the provider would answer with its clip too.
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=250)
        sid = self.start()
        self.not_live(sid, 1)
        self.assertEqual(self.notices, [NOT_LIVE])
        pause(600)  # past the longest wait for a start
        self.assertEqual((self.engine.closed, self.playback.plays), ([], []))
        self.not_live(sid, 2)  # asked again: the same answer
        self.assertEqual(self.notices, [NOT_LIVE, NOT_LIVE])
        self.not_live(sid, 0)  # then the channel itself
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(self.notices, [NOT_LIVE, NOT_LIVE])

    def test_a_tune_answered_with_recordings_till_the_helper_gives_up_is_refused(self):
        sid = self.start()
        self.not_live(sid, 1)
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
        self.assertEqual(self.notices, [NOT_LIVE])
        self.assert_refused(sid, 0)

    def test_a_reconnect_answered_with_a_recording_is_said_while_playing(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        snapshot = dict(self.engine._snapshots[sid], not_live=1)
        self.engine.sessionUpdated.emit(sid, snapshot)
        self.engine.sessionUpdated.emit(sid, snapshot)  # said once per answer
        self.assertEqual(self.notices, [NOT_LIVE])


class HelperDeathTests(LiveSessionCase):
    def die(self, sid):
        self.engine.up = False
        self.engine.reset(sid)
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped unexpectedly.")

    def test_helper_death_reopens_at_live_then_a_second_death_plays_directly(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        ticks = len(self.timelines)

        self.die(sid)
        self.playback.errorOccurred.emit("The stream could not be played")  # the dead server
        self.step(0.25)
        self.assertEqual(len(self.playback.plays), 1)
        self.assertEqual(len(self.timelines), ticks)

        self.engine.up = True
        self.engine.available.emit(True)
        self.assertEqual(len(self.playback.plays), 1)
        self.engine.buffer(sid, segments(0, 5), live_edge=10.0)  # the reopened session
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 4))
        self.assertEqual(self.engine.closed, [])
        self.assertEqual(self.modes, ["pipeline"])

        self.die(sid)
        self.engine.lose()  # no helper is left, so neither is an upstream: at once
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.assertEqual(self.notices, [LOST])
        self.assertEqual(self.modes, ["pipeline", "direct"])
        self.assertEqual(self.engine.closed, [sid])
        self.assertEqual(self.active_timers(), [])

        self.engine.up = True  # never again in this run
        self.start()
        self.assertEqual(len(self.engine.opened), 1)
        self.assertEqual(self.notices, [LOST, UNAVAILABLE])

    def test_a_backlog_step_right_after_a_recovery_is_part_of_its_landing(self):
        # The restarted helper's session went live at the target, then its
        # raw-TS backlog landed and was caught up at 1.10x as drift.
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped unexpectedly.")
        self.engine.available.emit(True)
        self.engine.buffer(sid, segments(0, 2), live_edge=4.0)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        edge = 14.0  # 10 s more at once: the backlog
        for _ in range(80):
            self.engine.buffer(sid, segments(0, 7), live_edge=edge)
            self.step(0.25)
            edge += 0.25
        self.assertLessEqual(max(self.playback.rates or [1.0]), 1.03)

    def test_internal_always_waits_for_the_reopen(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped unexpectedly.")
        self.assertEqual(self.engine.closed, [])  # no is_available() guess: it is a death
        self.assertEqual(self.notices, [])
        self.engine.available.emit(True)
        self.engine.buffer(sid, segments(0, 5), live_edge=10.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 4))

    def test_internal_before_ready_waits_for_the_reopen(self):
        sid = self.start()
        self.engine.up = False
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped unexpectedly.")
        self.assertEqual(self.engine.closed, [])
        self.engine.up = True
        self.engine.available.emit(True)
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(self.notices, [])

    def test_go_live_during_recovery_applies_after_the_reopen(self):
        for paused_before_death in (True, False):
            with self.subTest(paused_before_death=paused_before_death):
                self.live = self.make()
                sid = self.ready(segments(0, 10), live_edge=20.0)
                self.playback.set_state(PlaybackState.PLAYING)
                self.live.seek_to(2.0)
                self.playback.set_state(PlaybackState.PLAYING)
                if paused_before_death:
                    self.live.toggle_pause()
                self.die(sid)
                if not paused_before_death:
                    self.live.toggle_pause()  # remembered
                self.live.go_live()  # remembered too: playing, at live
                self.engine.up = True
                self.engine.available.emit(True)
                self.engine.buffer(sid, segments(0, 12), live_edge=24.0)
                self.engine.sessionReady.emit(sid)
                self.playback.set_state(PlaybackState.PLAYING)
                self.assertIs(self.playback.current, PlaybackState.PLAYING)
                self.step(0.25)
                self.assertEqual(self.timelines[-1]["mode"], "live")
                self.assertFalse(self.timelines[-1]["paused"])

    def test_a_helper_death_while_time_shifted_says_the_buffer_is_lost(self):
        for how in ("seeked back", "paused"):
            with self.subTest(how=how):
                self.live = self.make()
                sid = self.ready(segments(0, 10), live_edge=20.0)
                self.playback.set_state(PlaybackState.PLAYING)
                if how == "paused":
                    self.live.toggle_pause()
                else:
                    self.live.seek_to(4.0)
                self.die(sid)
                self.assertEqual(self.notices, [LOST])  # the reopen will play live
                self.engine.up = True
                self.engine.available.emit(True)
                self.engine.buffer(sid, segments(0, 5), live_edge=10.0)
                self.engine.sessionReady.emit(sid)
                self.assertEqual(self.notices, [LOST])

    def test_a_helper_death_at_the_live_edge_says_nothing(self):
        sid = self.ready(segments(0, 10), live_edge=20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.die(sid)
        self.assertEqual(self.notices, [])

    def test_a_pause_during_recovery_is_kept_after_the_reopen(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.die(sid)
        self.live.toggle_pause()  # nothing plays: remembered
        self.engine.up = True
        self.engine.available.emit(True)
        self.engine.buffer(sid, segments(0, 5), live_edge=10.0)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays[-1], self.stream(sid, 4))
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertIs(self.playback.current, PlaybackState.PAUSED)
        self.step(0.25, media=0)
        self.assertEqual(self.timelines[-1]["mode"], "shifted")
        self.assertTrue(self.timelines[-1]["paused"])

    def test_recovery_is_bounded(self):
        self.patch("_RECOVERY_MS", 50)
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.die(sid)
        self.engine.up = True
        self.engine.available.emit(True)  # but the reopened session never gets ready
        self.wait_until(lambda: self.engine.closed)
        self.assert_falls_back(sid, LOST, 1)

    def test_recovery_is_bounded_without_a_new_helper(self):
        self.patch("_RECOVERY_MS", 50)
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.die(sid)
        self.wait_until(lambda: self.engine.closed)
        self.assert_falls_back(sid, LOST, 1)

    def test_a_reopen_that_fails_falls_back(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.die(sid)
        self.engine.up = True
        self.engine.available.emit(True)
        self.engine.sessionFailed.emit(sid, "network", "The stream could not be reached.")
        self.assert_falls_back(sid, LOST, 1)

    def test_a_crash_of_the_reopened_session_falls_back(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.die(sid)
        self.engine.up = True
        self.engine.available.emit(True)
        self.engine.sessionFailed.emit(sid, "crashed", "The live buffer stopped unexpectedly.")
        self.assert_falls_back(sid, LOST, 1)

    def test_internal_while_recovering_keeps_waiting_until_the_cap(self):
        self.patch("_RECOVERY_MS", 200)
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.die(sid)
        self.engine.up = True
        self.engine.available.emit(True)
        self.die(sid)  # the restarted helper died too: still waiting, but bounded
        self.assertEqual(self.engine.closed, [])
        self.wait_until(lambda: self.engine.closed)
        self.assert_falls_back(sid, LOST, 1)

    def test_stop_while_recovering(self):
        self.patch("_RECOVERY_MS", 50)
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.die(sid)
        self.live.stop()
        self.assertEqual(self.engine.closed, [sid])
        self.engine.answer()
        self.assertEqual(self.releases, [True])
        self.assertEqual(self.active_timers(), [])
        self.engine.up = True
        self.engine.available.emit(True)
        self.engine.buffer(sid, segments(0, 5), live_edge=10.0)
        self.engine.sessionReady.emit(sid)
        pause(100)
        self.assertEqual(len(self.playback.plays), 1)
        self.assertEqual(self.notices, [])

    def test_an_ended_session_falls_back_when_the_helper_is_gone(self):
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.engine.sessionEnded.emit(sid)
        self.engine.lose()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.assertEqual(self.notices, [LOST])
        self.assertEqual(self.engine.closed, [sid])
        self.assertEqual(self.active_timers(), [])

    def test_a_session_made_after_the_engine_gave_up_falls_back_at_once(self):
        self.engine.gave_up = True  # this LiveSession never saw available(False)
        self.engine.up = False
        sid = self.start()
        started = time.monotonic()
        self.wait_until(lambda: self.playback.plays, timeout=1.0)  # not the 6 s ready wait
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(self.engine.closed, [sid])
        self.assertEqual(self.playback.plays, [DIRECT])
        self.assertEqual(self.notices, [UNAVAILABLE])

    def test_engine_lost_during_the_wait_plays_directly_at_once(self):
        sid = self.start()
        self.engine.up = False
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer is not available.")
        self.assertEqual(self.playback.plays, [])  # waiting for the reopen
        self.engine.lose()
        self.assertEqual(self.notices, [UNAVAILABLE])
        self.assertEqual(self.playback.plays, [DIRECT])
        self.assertEqual(self.active_timers(), [])

    def test_available_outside_recovery_is_harmless(self):
        sid = self.start()
        self.engine.available.emit(True)  # waiting
        self.engine.buffer(sid, segments(0, 3), live_edge=6.0)
        self.engine.sessionReady.emit(sid)
        self.engine.available.emit(True)  # playing
        self.assertEqual(self.playback.plays, [self.stream(sid, 2)])  # at the target
        self.engine.sessionFailed.emit(sid, "unsupported", "This stream format isn't supported.")
        self.engine.answer()
        self.engine.available.emit(True)  # direct
        self.assertEqual(len(self.playback.plays), 2)
        self.assertEqual(self.notices, [LOST])
        self.assertEqual(self.modes, ["pipeline", "direct"])


class RepickTests(LiveSessionCase):
    """A tune's start picked again (`REPICK`): only a dump right after the open
    that the source then flows on from at about real time, never a burst (which flows at 3x
    and more, then stands still), however it lands or is spread, never long after the open or
    when VLC is slow to play it. Each case against 4bb2d7c's: one
    open and VLC never dry, where that ran dry 4-7 s."""

    def tune(self, latency, **kwargs):
        self.live = self.make(tuning=LiveTuning(None))
        sid = self.start(latency=latency, channel="A")
        return Feed(self, sid, metered=True, starved=PlaybackState.PLAYING, **kwargs)

    def opened(self, feed):
        for _ in range(40):
            if self.playback.plays:
                return
            feed.run(0.05)
        self.fail("the tune never opened")

    def outcome(self, feed, seconds=60.0):
        feed.run(seconds)
        out = (len(self.playback.plays), round(feed.starved_s, 2))
        self.live.stop()
        self.engine.answer()
        return out

    def unchanged(self, play):
        """`play()` (a case: its plays and dry seconds) as it goes without the re-pick: one
        open, and VLC as dry (its start's own, 4bb2d7c's) as there."""
        with mock.patch.object(live_session, "REPICK", False):
            without = play()
        self.assertEqual(without[0], 1)
        self.assertEqual(play(), without)

    @staticmethod
    def segmented(late, split=1):
        """10 s bursts every 10 s as five 2 s segments within 0.2 s, the last `split` of them
        `late` s after the rest: a tick can hold the step and the next one a 2.0 s segment
        (the 1-stream raw-TS provider's recordings: [6.08, 2.0] and [2.08, 4.0, 2.0])."""
        sizes, gaps = [], []
        for _ in range(100):
            first = 5 - split
            parts = [0.05] * (first - 1) + [late] + [0.05] * (split - 1)
            sizes += [2.0] * 5
            gaps += parts + [10.0 - sum(parts)]
        return iter(sizes), iter(gaps)

    @staticmethod
    def spread(rate, seed, every=0.1):
        """10 s bursts every 10 s arriving at `rate` x real time in jittered pieces."""
        rng = random.Random(seed)
        sizes, gaps = [], []
        for _ in range(100):
            count = max(1, math.ceil(10.0 / rate / every - 1e-9))
            parts = [rng.uniform(0.5, 1.5) for _ in range(count)]
            sizes += [10.0 * part / sum(parts) for part in parts]
            gaps += [every] * (count - 1) + [10.0 - (count - 1) * every]
        return iter(sizes), iter(gaps)

    def test_a_bursts_late_tail_at_every_phase_picks_nothing_again(self):
        for latency, phases in (
            (AUTO, range(25)),
            ("normal", range(25)),
            ("low", range(0, 25, 4)),
            ("stable", range(0, 25, 4)),
        ):
            for k in phases:
                for late, split in ((0.25, 1), (0.15, 1), (0.25, 2)):
                    first = 0.5 + 0.17 * k
                    with self.subTest(latency=latency, first=first, late=late, split=split):

                        def play(first=first, late=late, split=split):
                            feed = self.tune(latency, burst=10.0, edge=2.0, first=first)
                            feed.sizes, feed.gaps = self.segmented(late, split)
                            feed.ready(backlog_after_start=False)
                            return self.outcome(feed)

                        self.unchanged(play)

    def test_spread_bursts_pick_nothing_again(self):
        for latency in (AUTO, "normal"):
            for rate in (7.0, 8.0, 10.0):
                for seed in range(3):
                    for first in (0.5, 1.0, 2.0):
                        with self.subTest(latency=latency, rate=rate, seed=seed, first=first):

                            def play(rate=rate, seed=seed, first=first):
                                feed = self.tune(latency, burst=10.0, edge=12.0, first=first)
                                feed.sizes, feed.gaps = self.spread(rate, seed)
                                feed.ready(backlog_after_start=False)
                                return self.outcome(feed)

                            self.unchanged(play)

    def test_spread_bursts_behind_a_dump_pick_nothing_again(self):
        # (At 3-5x the flood detector says the arrivals settled a moment after a burst ends.)
        for latency in (AUTO, "normal"):
            for rate in (3.0, 5.0, 7.0, 10.0):
                for seed in range(3):
                    with self.subTest(latency=latency, rate=rate, seed=seed):

                        def play(rate=rate, seed=seed):
                            feed = self.tune(latency, burst=10.0, edge=2.0, first=1.7)
                            feed.sizes, feed.gaps = self.spread(rate, seed)
                            feed.ready(backlog_after_start=False)
                            self.opened(feed)
                            feed.run(0.7)
                            feed.edge += 20.0
                            feed.push()
                            return self.outcome(feed, 50.0)

                        self.unchanged(play)

    def test_a_vlc_slow_to_play_its_first_open_gets_no_late_re_pick(self):
        for latency in (AUTO, "normal"):
            for burst in (4.0, 6.0, 10.0):
                for slow in (5.0, 8.0, 15.0):
                    for first in (1.0, 2.0, 3.0):
                        with self.subTest(latency=latency, burst=burst, slow=slow, first=first):

                            def play(burst=burst, slow=slow, first=first):
                                feed = self.tune(
                                    latency, burst=burst, edge=burst + 2.0, first=first
                                )
                                feed.ready(backlog_after_start=False)
                                self.opened(feed)
                                feed.frozen_until = self.clock.now + slow  # VLC's clock still
                                return self.outcome(feed, 50.0)

                            self.unchanged(play)

    def test_a_dump_then_a_flow_is_still_picked_again_once_early(self):
        # The re-pick's own case: 2 s at the open, a 20 s dump 0.7 s later, then 1x (0.25 s
        # pieces, or 2 s every 2 s as the provider's random channel sends it).
        for latency in (AUTO, "normal", "low"):
            for chunk in (0.0, 2.0):
                with self.subTest(latency=latency, chunk=chunk):
                    feed = self.tune(latency, burst=chunk, edge=2.0)
                    feed.ready(backlog_after_start=False)
                    self.opened(feed)
                    opened = self.clock.now
                    feed.run(0.7)
                    feed.edge += 20.0
                    feed.push()
                    for _ in range(80):
                        feed.run(0.25)
                        if len(self.playback.plays) > 1:
                            break
                    self.assertLess(self.clock.now - opened, 10.0)  # early
                    lag = self.timelines[-1]["lag"]
                    self.assertEqual(self.outcome(feed), (2, 0.0))
                    self.assertLess(lag, 22.0)

    def test_a_dump_then_a_flow_is_picked_again_when_vlcs_first_reading_comes_late(self):
        # VLC slow to open (1.5 s) a sparse-PCR channel, whose clock reads
        # its first time only at its next PCR (2 s): more than `_REPICK_PLAY_S` after the
        # open, within it of the playing. The dump then flow is picked again all the same.
        for latency in (AUTO, "normal"):
            with self.subTest(latency=latency):
                feed = self.tune(latency, burst=0.0, edge=2.0, pcr=2.0, open_s=1.5)
                feed.ready(backlog_after_start=False)
                self.opened(feed)
                opened = self.clock.now
                feed.run(0.7)
                feed.edge += 20.0
                feed.push()
                for _ in range(80):
                    feed.run(0.25)
                    if len(self.playback.plays) > 1:
                        break
                self.assertLess(self.clock.now - opened, 12.0)
                self.assertEqual(self.outcome(feed)[0], 2)

    def test_a_dump_after_a_slow_open_is_judged_from_vlcs_playing(self):
        # VLC reaches Playing only 4 s after the open (past `_REPICK_PLAY_S` and `_REPICK_S`
        # from it), and the dump comes a second after that, then 1x: the windows count from
        # the playing, so it is picked again; the deadline still bounds them.
        for latency in (AUTO, "normal"):
            with self.subTest(latency=latency):
                feed = self.tune(latency, burst=0.0, edge=2.0, open_s=4.0)
                feed.ready(backlog_after_start=False)
                self.opened(feed)
                opened = self.clock.now
                feed.run(5.0)  # 4 s opening, 1 s playing
                feed.edge += 20.0
                feed.push()
                for _ in range(80):
                    feed.run(0.25)
                    if len(self.playback.plays) > 1:
                        break
                self.assertLess(self.clock.now - opened, live_session._REPICK_DEADLINE_S)
                self.assertEqual(self.outcome(feed)[0], 2)

    def test_a_reopen_in_software_and_the_re_pick_are_never_two_opens_in_a_row(self):
        # Hardware decoding froze the picture right after the dump: the stream opened again
        # in software where it played; the re-pick still comes, but not within the reopen
        # hold of that open (never two opens in a row).
        feed = self.tune("normal", burst=0.0, edge=2.0)
        feed.ready(backlog_after_start=False)
        self.opened(feed)
        opens = [self.clock.now]
        feed.run(0.7)
        feed.edge += 20.0
        feed.push()
        feed.run(2.2)
        self.playback.pictureFroze.emit()
        self.assertEqual(len(self.playback.plays), 2)
        opens.append(self.clock.now)
        for _ in range(80):
            feed.run(0.25)
            if len(self.playback.plays) > len(opens):
                opens.append(self.clock.now)
        self.assertEqual(len(opens), 3)  # the re-pick came
        self.assertTrue(all(self.playback.software[1:]))
        self.assertGreaterEqual(opens[2] - opens[1], live_session._REOPEN_HOLD_S)

    def test_an_hls_start_is_never_picked_again(self):
        # A public HLS channel (6 s segments 7 s apart, every sixth
        # batch 12 s) whose 12 s batch landed 2 s after the open and the next 3.24 s later
        # read as a dump, then a flow: picked again 7 s behind, VLC ran dry twice. HLS never.
        for latency in ("low", "normal", "stable", AUTO):
            with self.subTest(latency=latency):

                def play():
                    feed = self.tune(latency, burst=7.0, edge=20.0, first=2.0, hls=True)
                    sizes = [12.0, 6.0] + [12.0 if k % 6 == 5 else 6.0 for k in range(200)]
                    feed.sizes = iter(sizes)
                    feed.gaps = iter([3.24] + [7.0] * 201)
                    feed.ready(backlog_after_start=False)
                    return self.outcome(feed)

                self.unchanged(play)

    def test_a_flow_that_stands_still_three_seconds_is_no_flow(self):
        # Raw TS: a dump, then batches 2.95 s apart (about real time over the window): the
        # edge stands still about 3 s between them, which ticks a quarter second apart read
        # as 3 s at some phases and 2.75 s at others: either way no flow (tick granularity
        # works against qualifying); the first of them before the arrivals settle too.
        for first in (0.5, 1.0, 1.5, 2.95):
            for phase in (0.0, 0.05, 0.1, 0.15, 0.2):
                with self.subTest(first=first, phase=phase):

                    def play(first=first, phase=phase):
                        feed = self.tune("normal", burst=0.0, edge=2.0)
                        feed.ready(backlog_after_start=False)
                        self.opened(feed)
                        feed.run(0.7)
                        feed.edge += 20.0
                        feed.push()
                        feed.sizes = itertools.repeat(2.95)
                        feed.gaps = itertools.repeat(2.95)
                        feed.nominal = feed.next_arrival = self.clock.now + first + phase
                        return self.outcome(feed, 30.0)

                    self.unchanged(play)

    def test_a_reopen_aims_at_least_at_the_measured_burst(self):
        # Auto, bursty raw TS (a dump, then 10 s bursts), VLC's clock
        # still 25 s after the open: stay-live's reopen at live aimed 4.7 s behind though
        # the helper had measured a 10 s burst, and VLC ran dry 3.7-4.7 s. The timeline's
        # target (Go live's, a reopen's, a jump's) is never under the burst floor.
        for first in (1.0, 2.0, 3.0):
            with self.subTest(first=first):
                feed = self.tune(AUTO, burst=10.0, edge=2.0, first=first + 0.7)
                feed.ready(backlog_after_start=False)
                self.opened(feed)
                feed.frozen_until = self.clock.now + 25.0
                feed.run(0.7)
                feed.edge += 20.0
                feed.push()
                lowest = []
                for _ in range(240):
                    feed.run(0.25)
                    snapshot = self.live._snapshot()
                    if snapshot.get("burst_s", 0.0) > 0:
                        lowest.append(self.live._target(snapshot) - snapshot["burst_s"])
                self.assertGreaterEqual(min(lowest), 0.0)
                self.assertEqual(feed.starved_s, 0.0)
                self.live.stop()
                self.engine.answer()

    def test_the_re_pick_can_be_switched_off(self):
        self.enterContext(mock.patch.object(live_session, "REPICK", False))
        feed = self.tune("normal", burst=0.0, edge=2.0)
        feed.ready(backlog_after_start=False)
        self.opened(feed)
        feed.run(0.7)
        feed.edge += 20.0
        feed.push()
        self.assertEqual(self.outcome(feed, 30.0)[0], 1)  # (stay-live's jump: after a minute)


class LearnedTargetTests(LiveSessionCase):
    """2.1: under Auto the channel's learned target (`LearnedTarget`) in place of 2.0.2's
    `AutoTarget`, wired by its integration contract;
    Low, Normal and Stable stay as they were."""

    def setUp(self):
        self.tuning = LiveTuning(None)
        super().setUp()

    def make(self, **kwargs):
        kwargs.setdefault("tuning", self.tuning)
        return super().make(**kwargs)

    def spy(self, cls, name):
        real = getattr(cls, name)
        return self.enterContext(mock.patch.object(cls, name, autospec=True, side_effect=real))

    def tune(self, *, burst=0.0, edge=6.0, latency=AUTO, channel="ch", **kwargs):
        """Tune `channel` (a zap: the channel before closes first) and play it from the start
        Go live would pick."""
        self.start(latency=latency, channel=channel)
        self.engine.answer()
        feed = Feed(self, self.engine.last_sid, burst=burst, edge=edge, **kwargs)
        return feed.ready(backlog_after_start=False)

    def late(self, feed, seconds):
        """The source sends nothing for `seconds`, then all it owes at once (late, not lost)."""
        feed.stalled = True
        feed.run(seconds)
        feed.stalled = False
        feed.edge += seconds
        feed.push()

    def played(self, feed, plays):
        """Run `feed` until the tune opened (more than `plays` plays), at most 3 s."""
        for _ in range(12):
            if len(self.playback.plays) > plays:
                return
            feed.run(0.25)
        self.fail("the tune never opened")

    def starve(self, feed, times=3):
        """VLC runs dry and waits (its clock still while it says Playing): the source sends
        nothing for 1.6 s `times` times, a quarter second apart (never a stall)."""
        for _ in range(times):
            feed.stalled = True
            feed.run(1.6)
            feed.stalled = False
            feed.run(0.25)

    # ---- contract 1, 9: one per tune, from what the channel taught; kept for the next ----
    def test_one_learned_target_per_tune_from_what_the_channel_taught(self):
        self.tuning.remember("ch", Tuning(learned=Learned(need=6.0)))
        self.tune(edge=10.0).run(0.25)
        first = self.live._learned
        self.assertIsInstance(first, LearnedTarget)
        self.assertEqual((first.floor, first.arrivals.remembered), (TARGETS["normal"], 6.0))
        self.assertEqual(first.segment_floor, live_session.SEGMENT_FLOOR)
        self.assertEqual(self.timelines[-1]["target"], 6.0)  # its next tune starts there
        self.tune(edge=10.0)
        self.assertIsNot(self.live._learned, first)  # one per tune
        for latency in ("low", "normal", "stable"):
            with self.subTest(latency=latency):
                self.tune(latency=latency, edge=10.0).run(2.0)
                self.assertIsNone(self.live._learned)
                self.assertEqual(self.timelines[-1]["target"], TARGETS[latency])

    def test_a_prefetch_source_is_not_held_up_by_a_need_remembered_from_whole_pieces(self):
        # A channel tuned before its pieces were read as they are made remembered the need
        # its whole pieces made (Kick's 6 s target durations: a 6 s target, ~6 s behind its
        # edge): a tune that now reads them so (`prefetching`) starts at the floor's target and
        # learns its own need. A source that does not keeps what it remembered.
        self.tuning.remember("ch", Tuning(learned=Learned(need=6.0)))
        # Starts 11, 9, 7, 5, 3 and 1 s behind once VLC opened them (0.5 s); a prefetch
        # source's floor is a second (2026-11-25: `PREFETCH_FLOOR_S`).
        spans = segments(0, 5)
        for prefetching, target, seq in ((True, 1.0, 5), (False, 6.0, 2)):
            with self.subTest(prefetching=prefetching):
                self.live = self.make()
                sid = self.start(latency=AUTO, channel="ch")
                for edge in (10.5, 10.75):  # ready, then a quarter second on at real time
                    self.engine.buffer(
                        sid,
                        spans,
                        live_edge=edge,
                        open_seq=5,
                        hls=True,
                        caught_up=True,
                        prefetching=prefetching,
                    )
                    if edge == 10.5:
                        self.engine.sessionReady.emit(sid)
                    self.clock.now += 0.25
                self.assertAlmostEqual(self.live._target(self.engine.snapshot(sid)), target)
                self.assertEqual(len(self.playback.plays), 1)
                self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, seq))
                remembered = self.live._learned.arrivals.remembered
                self.assertEqual(remembered, None if prefetching else 6.0)

    def test_the_burst_floor_switch_is_read_once_per_run(self):
        self.enterContext(mock.patch.object(live_session, "SEGMENT_FLOOR", False))
        self.tune()
        self.assertFalse(self.live._learned.segment_floor)

    def test_a_2_0_2_extra_is_a_prior_and_is_kept_as_what_was_learned(self):
        self.tuning.remember("ch", Tuning(extra=3.0))
        self.tune(edge=8.0).run(0.25)
        self.assertEqual(self.timelines[-1]["target"], TARGETS["normal"] + 3.0)
        self.live.stop()
        kept = self.tuning.get("ch")
        self.assertIsNone(kept.extra)  # read as the prior: never read so again
        self.assertIsNotNone(kept.learned)
        self.assertEqual(LearnedTarget(kept.learned).target(), TARGETS["normal"] + 3.0)

    def test_a_tune_that_learned_nothing_leaves_nothing(self):
        self.tuning.remember("ch", Tuning(extra=0.4))  # under half a second: no margin
        feed = self.tune()
        feed.run(30.0)
        self.live.stop()
        self.assertEqual(self.tuning.get("ch"), Tuning())

    # ---- contract 2: the edge every tick; arrivals start afresh only with a new stream ----
    def test_the_edge_every_tick_and_a_vlc_reopen_restarts_no_arrivals(self):
        add = self.spy(ArrivalModel, "add")
        reset = self.spy(ArrivalModel, "reset")
        feed = self.tune(edge=40.0)
        feed.run(0.25)
        calls, resets = add.call_count, reset.call_count  # (the first edge: one of its own)
        feed.run(10.0)
        self.assertEqual(add.call_count - calls, 40)  # every tick
        self.live.toggle_pause()  # paused: the source goes on arriving
        feed.run(5.0)
        self.live.toggle_pause()
        self.live.seek_relative(-20.0)  # VLC reopens
        feed.sync()
        feed.run(5.0)
        self.live.go_live()
        feed.sync()
        feed.run(5.0)
        self.assertEqual(add.call_count - calls, 40 + 20 + 20 + 20)
        self.assertEqual(reset.call_count, resets)
        self.engine.sessionFailed.emit(self.engine.last_sid, "internal", "The helper died.")
        self.assertEqual(reset.call_count, resets + 1)  # the helper's stream starts afresh

    # ---- contract 3: the steering target from the filter's burst ----
    def test_a_burst_the_helper_reports_for_a_moment_steers_nothing(self):
        feed = self.tune(edge=6.0)
        feed.run(60.0)
        target = self.timelines[-1]["target"]
        steered = []
        # 15 s of a measured "burst" (a backlog's), then none again: longer than a rise must
        # hold to be steered by, shorter than the filter takes a larger burst in.
        feed.burst = 10.0  # what the helper reports with each state (it arrives as before)
        for _ in range(60):
            feed.run(0.25)
            steered.append(self.live._stay.target)
        # Go live, the start and the timeline count with the helper's burst at once (the
        # slack), so stay-live never speeds up towards a target it may be about to raise.
        self.assertGreaterEqual(self.timelines[-1]["target"], 10.0)
        feed.burst = 0.0
        for _ in range(120):
            feed.run(0.25)
            steered.append(self.live._stay.target)
        self.assertEqual(set(steered), {target})
        self.assertEqual(self.timelines[-1]["target"], target)

    # ---- contract 4, 7: a stall once when it begins; absorbed when it ends with room ----
    def test_a_stall_is_told_once_when_it_begins_with_the_bounds_burst(self):
        stalled = self.spy(LearnedTarget, "stalled")
        absorbed = self.spy(LearnedTarget, "absorbed")
        self.tuning.remember("ch", Tuning(extra=3.0))  # a 5.5 s target: room for a stall
        feed = self.tune(edge=12.0)
        feed.run(30.0)
        lag = self.timelines[-1]["lag"]
        feed.stalled = True
        feed.run(1.75)
        self.assertFalse(stalled.called)  # under the bound (a steady source: 2 s)
        feed.run(1.0)
        self.assertEqual(stalled.call_count, 1)
        self.assertEqual(stalled.call_args.args[1:], (0.0,))  # the 2 s bound's burst
        feed.run(1.0)  # still the same stall
        self.late(feed, 0.0)
        feed.run(1.0)
        self.assertEqual(stalled.call_count, 1)
        # It ended with VLC still playing: the least headroom it had meanwhile, the lag less
        # the 3.75 s it lasted.
        self.assertEqual(absorbed.call_count, 1)
        self.assertAlmostEqual(absorbed.call_args.args[1], lag - 3.75, delta=0.5)

    def test_a_stall_is_not_told_while_paused_or_before_the_cushion(self):
        stalled = self.spy(LearnedTarget, "stalled")
        feed = self.tune(edge=8.0)
        feed.run(30.0)
        self.live.toggle_pause()
        feed.stalled = True
        feed.run(5.0)
        feed.stalled = False
        feed.run(1.0)
        self.assertFalse(stalled.called)
        self.live = self.make()
        sid = self.start(latency=AUTO, channel="ch")  # from the oldest, short of the target
        feed = Feed(self, sid, burst=0.0, edge=1.0, starved=PlaybackState.PLAYING).ready()
        feed.stalled = True
        feed.run(3.0)
        self.assertFalse(stalled.called)

    def test_a_stall_the_2_s_bound_found_is_told_without_a_burst(self):
        # The helper's burst went (a raw TS meter's estimate) while the filter still holds it.
        stalled = self.spy(LearnedTarget, "stalled")
        feed = self.tune(burst=6.0, edge=20.0)
        feed.run(60.0)
        feed.burst = 0.0  # the helper reports none now (the filter keeps 6 for 30 s)
        feed.push()
        feed.run(0.25)
        self.assertEqual(self.live._filter.burst, 6.0)
        feed.stalled = True
        feed.run(8.0)
        self.assertEqual(stalled.call_count, 1)
        self.assertEqual(stalled.call_args.args[1:], (0.0,))

    # ---- contract 5: VLC running dry, once per dry run ----
    def test_running_dry_is_told_once_per_dry_run(self):
        starved = self.spy(LearnedTarget, "starved")
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        self.starve(feed)  # three dry spells a quarter second apart: VLC refilling
        self.assertEqual(starved.call_count, 1)
        feed = self.tune(edge=8.0, channel="other", starved=PlaybackState.PLAYING)
        feed.run(30.0)
        calls = starved.call_count
        for _ in range(2):  # dry runs with the cushion built back between them
            self.late(feed, self.timelines[-1]["lag"] + 1.0)  # a second dry, then all of it
            feed.run(240.0)  # the owed slow-down builds the room back (a cushion again)
        self.assertEqual(starved.call_count, calls + 2)

    def test_a_refills_flicker_is_one_dry_run(self):
        # At the cap (a 2.0.2 extra of 7.5 s: 10 s), so running dry raises nothing and every
        # dry spell would count were they not one.
        starved = self.spy(LearnedTarget, "starved")
        self.tuning.remember("ch", Tuning(extra=7.5))
        feed = self.tune(edge=14.0)
        feed.run(30.0)
        lag = self.timelines[-1]["lag"]
        feed.stalled = True
        feed.run(lag + 0.25)  # VLC runs dry ...
        for _ in range(3):  # ... and refills in pieces: dry, playing, dry
            feed.edge += 0.25
            feed.push()
            feed.run(0.25)
            feed.run(0.5)
        feed.stalled = False
        feed.edge += lag
        feed.push()
        feed.run(5.0)
        self.assertEqual(starved.call_count, 1)

    # ---- contract 6: near-misses ----
    def test_a_near_miss_is_the_headroom_before_a_batch_less_vlcs_caching(self):
        near = self.spy(LearnedTarget, "near_miss")
        feed = self.tune(burst=6.0, edge=20.0)
        feed.run(60.0)
        self.assertGreater(near.call_count, 5)  # one per batch
        before = feed.before[-1]  # the headroom just before the last batch
        # On the tick before it (a quarter second earlier, when VLC had a little more).
        self.assertAlmostEqual(near.call_args.args[1], before - 0.3, delta=0.3)

    def test_no_near_miss_while_the_start_fills_its_cushion(self):
        near = self.spy(LearnedTarget, "near_miss")
        self.live = self.make(ready_timeout_ms=50)
        sid = self.start(latency=AUTO, channel="ch")
        feed = Feed(self, sid, burst=6.0, edge=4.0, first=6.0).ready(backlog_after_start=False)
        self.wait_until(lambda: self.playback.plays)
        feed.run(20.0)  # the lag short of the target the whole time
        self.assertLess(self.timelines[-1]["lag"], self.timelines[-1]["target"])
        self.assertFalse(near.called)

    # ---- contract 8: playing at the live edge only ----
    def test_only_playing_at_the_live_edge_counts(self):
        played = self.spy(LearnedTarget, "played")
        feed = self.tune(edge=40.0)
        feed.run(20.0)
        self.assertAlmostEqual(sum(c.args[1] for c in played.call_args_list), 20.0, delta=0.5)
        for step in ("paused", "time-shifted"):
            calls = played.call_count
            if step == "paused":
                self.live.toggle_pause()
                feed.run(10.0)
                self.live.toggle_pause()
            else:
                self.live.seek_relative(-20.0)
                feed.sync()
                feed.run(10.0)
            self.assertEqual(played.call_count, calls, step)
            self.live.go_live()
            feed.sync()
            feed.run(1.0)

    # ---- contract 10: "· adjusted" means trouble raised it ----
    def test_adjusted_says_trouble_raised_the_target_not_a_burst(self):
        feed = self.tune(burst=6.0, edge=20.0, hls=True, starved=PlaybackState.PLAYING)
        feed.run(60.0)
        self.assertEqual(self.timelines[-1]["target"], 6.0)  # at its burst: no adjustment
        self.assertEqual(
            (self.timelines[-1]["auto"], self.timelines[-1]["adjusted"]), (True, False)
        )
        feed.stalled = True
        feed.run(10.0)  # a stall of a segmented source, VLC dry before its end: trouble
        feed.stalled = False
        feed.run(1.0)
        self.assertTrue(self.timelines[-1]["adjusted"])

    # ---- late bursts, dry runs, stalls and starts picked again ----
    def test_a_burst_the_helper_measures_late_reaches_the_target_at_once(self):
        # Raw TS a meter measures (10 s bursts every 10 s), its first clear burst well after
        # the start, as on the 1-stream raw-TS provider: the timeline, Go live and the
        # start count with it at once, and stay-live never speeds up towards a target the
        # burst is about to raise (2.0.1's bursty handling, stay-live's slack).
        sid = self.start(latency=AUTO, channel="ch")
        feed = Feed(
            self, sid, burst=10.0, edge=12.0, metered=True, starved=PlaybackState.PLAYING
        ).ready()
        measured = None
        for _ in range(240 * 4):
            feed.run(0.25)
            if measured is None and feed.meter.burst_s > 0:
                measured = feed.meter.burst_s
                self.assertGreaterEqual(self.timelines[-1]["target"], measured)
        self.assertIsNotNone(measured)
        self.assertLessEqual(max(self.playback.rates or [1.0]), 1.0)
        self.assertEqual(feed.starved_s, 0.0)
        self.assertGreaterEqual(self.live._stay.target, measured)  # steered by it since

    def test_a_one_off_first_burst_comes_back_down_within_a_minute(self):
        # A steady source whose helper measured its backlog as a "burst" in its first states,
        # dropped by its next estimate: down as the lag filter drops it, not at Auto's
        # quiet pace (it held ~10.5 s for over an hour).
        sid = self.start(latency=AUTO, channel="ch")
        feed = Feed(self, sid, burst=0.0, edge=12.0, starved=PlaybackState.PLAYING)
        feed.burst = 10.0
        feed.push()
        feed.ready(backlog_after_start=False)
        feed.run(8.0)
        feed.burst = 0.0
        feed.run(60.0)
        self.assertLessEqual(self.timelines[-1]["target"], 3.5)

    def test_the_batch_that_ends_a_dry_run_is_no_near_miss(self):
        # Its headroom on the tick before was the dry run's: one starvation, told once.
        near = self.spy(LearnedTarget, "near_miss")
        starved = self.spy(LearnedTarget, "starved")
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(60.0)
        calls = near.call_count
        self.late(feed, self.timelines[-1]["lag"] + 3.0)  # VLC dry 3 s, then all of it
        feed.run(0.5)
        self.assertEqual(starved.call_count, 1)
        self.assertEqual([c for c in near.call_args_list[calls:] if c.args[1] < 0.5], [])
        self.assertAlmostEqual(self.live._learned.prior.margin(), 1.58, delta=0.05)

    def test_running_dry_inside_a_counted_stall_is_told(self):
        # A segmented source stalls beyond its bound, then VLC runs dry: both told.
        stalled = self.spy(LearnedTarget, "stalled")
        starved = self.spy(LearnedTarget, "starved")
        self.tuning.remember("ch", Tuning(learned=Learned(need=10.0)))
        feed = self.tune(burst=6.0, edge=30.0, hls=True, starved=PlaybackState.PLAYING)
        feed.run(60.0)
        feed.stalled = True
        feed.run(18.0)  # the bound at 8 s, VLC dry from about 10 s
        feed.stalled = False
        feed.run(2.0)
        self.assertEqual((stalled.call_count, starved.call_count), (1, 1))

    def test_a_stall_vlc_got_through_is_no_trouble(self):
        # A source late by a stall the target covered (VLC never ran dry): nothing holds the
        # target up for it (earlier in 2.1 every segmented source's stall counted at once,
        # 2.0.2 every stall: a raw TS stall 23 s behind took the target from 2.5 to 5.5;
        # now it is absorbed, a near-miss at most).
        for burst, late, channel in ((6.0, 9.0, "hls"), (0.0, 5.0, "raw")):
            with self.subTest(burst=burst):
                self.tuning.remember(channel, Tuning(learned=Learned(need=10.0)))
                feed = self.tune(
                    burst=burst,
                    edge=30.0,
                    hls=burst > 0,
                    starved=PlaybackState.PLAYING,
                    channel=channel,
                )
                feed.run(60.0)
                target = self.timelines[-1]["target"]
                self.late(feed, late)  # the bound passed; VLC had about 10 s
                feed.run(1.0)
                self.assertEqual(feed.starved_s, 0.0)
                self.assertEqual(self.live._learned.prior.margin(), 0.0)
                self.assertFalse(self.timelines[-1]["adjusted"])
                self.assertLessEqual(self.timelines[-1]["target"], target)

    def test_one_late_reload_is_a_near_miss_at_most(self):
        # A reload missed on a 6 s HLS channel at its burst (9 s silent,
        # beyond the 8 s stall bound, VLC never dry) raised the target 1.3 s for about an
        # hour. A stall the target held out is no starvation: a near-miss at most.
        starved = self.spy(LearnedTarget, "starved")
        feed = self.tune(burst=6.0, edge=20.0, hls=True, starved=PlaybackState.PLAYING)
        feed.run(60.0)
        target = self.timelines[-1]["target"]
        arrivals = len(feed.before)
        while len(feed.before) == arrivals:  # right after a batch: the most room
            feed.run(0.25)
        self.late(feed, 8.5)
        feed.run(1.0)
        self.assertEqual(feed.starved_s, 0.0)
        self.assertFalse(starved.called)
        self.assertLess(self.live._learned.prior.margin(), 1.0)  # a starvation's is 1.6 s
        self.assertLess(self.timelines[-1]["target"], target + 1.0)

    def test_a_backlog_right_after_the_open_picks_the_start_again(self):
        # The 1-stream raw-TS provider's random channel: the tune opened with 2 s buffered,
        # then 20 s came at once 0.7 s later and the source flowed on at 1x; stay-live nudged
        # from 17 s and jumped only once the tune's 60 s had passed, a minute some 23 s
        # behind. Now the start is picked again, once, after 2.5 s of flow.
        for latency in (AUTO, "normal"):
            with self.subTest(latency=latency):
                plays = len(self.playback.plays)
                feed = self.tune(edge=2.0, latency=latency, channel=latency)
                self.played(feed, plays)
                feed.run(0.75)
                feed.edge += 20.0
                feed.push()
                feed.run(10.0)
                self.assertEqual(len(self.playback.plays), plays + 2)  # the open, once more
                target = self.timelines[-1]["target"]
                self.assertLess(self.timelines[-1]["lag"], target + 2.5)
                rates = len(self.playback.rates)
                feed.run(60.0)
                self.assertEqual(len(self.playback.plays), plays + 2)
                # A gentle nudge at most (the pick's keyframe grain): no catch-up.
                self.assertTrue(all(r <= 1.03 for r in self.playback.rates[rates:]))
                self.assertEqual(feed.starved_s, 0.0)

    def test_a_bursty_sources_first_burst_right_after_the_open_picks_nothing_again(self):
        # Raw TS the meter has not measured yet (it can at the second burst),
        # its first regular burst 1-4 s after the open, looked like a late backlog: the start
        # was picked again 2.5 s behind and VLC ran dry 4-7 s until the next burst. Under any
        # latency it plays on as before: no second open, no longer dry than before the re-pick.
        for latency in ("normal", AUTO):
            for burst, edge, first, most in (
                (10.0, 12.0, 1.0, 0.0),
                (10.0, 12.0, 2.0, 0.0),
                (10.0, 12.0, 3.0, 0.95),
                (10.0, 12.0, 4.0, 1.95),
                (6.0, 8.0, 1.0, 0.0),
            ):
                with self.subTest(latency=latency, burst=burst, first=first):
                    plays = len(self.playback.plays)
                    self.start(latency=latency, channel="b%s%g" % (latency, first))
                    self.engine.answer()
                    feed = Feed(
                        self,
                        self.engine.last_sid,
                        burst=burst,
                        edge=edge,
                        first=first,
                        metered=True,
                        starved=PlaybackState.PLAYING,
                    ).ready(backlog_after_start=False)
                    feed.run(60.0)
                    self.assertEqual(len(self.playback.plays), plays + 1)
                    self.assertLessEqual(feed.starved_s, most + 0.05)

    def test_a_dump_then_a_bursty_source_is_left_as_it_landed(self):
        # The re-pick's own shape, but bursty: 2 s at the open, 20 s 0.7 s later, then 10 s
        # every 10 s. Nothing flows after the step: no re-pick (it ran VLC dry 6.2 s).
        for latency in ("normal", AUTO):
            with self.subTest(latency=latency):
                plays = len(self.playback.plays)
                self.start(latency=latency, channel="d" + latency)
                self.engine.answer()
                feed = Feed(
                    self,
                    self.engine.last_sid,
                    burst=10.0,
                    edge=2.0,
                    metered=True,
                    starved=PlaybackState.PLAYING,
                ).ready(backlog_after_start=False)
                self.played(feed, plays)
                feed.run(0.7)
                feed.edge += 20.0
                feed.push()
                feed.run(60.0)
                self.assertEqual(len(self.playback.plays), plays + 1)
                self.assertEqual(feed.starved_s, 0.0)

    def test_a_bursty_channels_second_tune_does_not_run_dry_either(self):
        # Auto, the same channel again after two minutes (before: 0.95-4.95 s dry; a first
        # tune too short to measure the need kept nothing of the burst, and the next
        # started at the floor and a starvation's margin, 1.95 s dry).
        for first in (1.0, 2.0, 3.0, 6.0):
            with self.subTest(first=first):
                for tune in (1, 2):
                    self.start(latency=AUTO, channel="t%g" % first)
                    self.engine.answer()
                    feed = Feed(
                        self,
                        self.engine.last_sid,
                        burst=10.0,
                        edge=12.0,
                        first=first,
                        metered=True,
                        starved=PlaybackState.PLAYING,
                    ).ready(backlog_after_start=False)
                    feed.run(120.0 if tune == 1 else 60.0)
                self.assertEqual(feed.starved_s, 0.0)

    def test_a_backlog_a_while_after_the_open_is_part_of_the_landing(self):
        # Later than the re-pick's few seconds: as before the re-pick, steered gently.
        plays = len(self.playback.plays)
        feed = self.tune(edge=2.0)
        self.played(feed, plays)
        feed.run(6.0)
        feed.edge += 20.0
        feed.push()
        feed.run(10.0)
        self.assertEqual(len(self.playback.plays), plays + 1)

    def test_an_hls_start_fetches_for_the_learned_target_once(self):
        # The learned target already holds the source's segments: passed as the
        # target, nothing extra on top (the helper adds a segment and a half itself).
        self.tuning.remember("ch", Tuning(learned=Learned(need=13.0)))
        self.start(latency=AUTO, channel="ch")
        kwargs = self.engine.opened[-1][2]
        self.assertEqual((kwargs["target"], kwargs["extra"]), (13.0, 0.0))
        self.start(latency="normal", channel="other")
        self.engine.answer()
        kwargs = self.engine.opened[-1][2]
        self.assertEqual((kwargs["target"], kwargs["extra"]), (TARGETS["normal"], 0.0))

    def test_a_learned_rise_left_in_the_band_still_counts_the_next_dry_run(self):
        # A rise within the band is drift: stay-live builds nothing for it, so the lag
        # never reaches it; VLC running dry then still ran out the cushion.
        starved = self.spy(LearnedTarget, "starved")
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(60.0)
        self.live._learned.prior.at_least(0.8)  # the learned target 0.8 s higher
        feed.run(15.0)
        self.assertAlmostEqual(self.live._stay.target, TARGETS["normal"] + 0.8, delta=0.05)
        self.assertEqual(self.playback.rates, [])  # nothing built
        self.late(feed, self.timelines[-1]["lag"] + 1.0)
        feed.run(0.5)
        self.assertEqual(starved.call_count, 1)

    def test_the_burst_floor_switch_reads_the_environment(self):
        # QITV_SEGMENT_FLOOR=0 (or off, false, no) turns it off; anything else is on.
        for value, on in (
            ("", True),
            ("1", True),
            ("on", True),
            ("yes", True),
            ("0", False),
            ("off", False),
            ("False", False),
            (" no ", False),
        ):
            with self.subTest(value=value):
                self.assertEqual(live_session.segment_floor_from(value), on)

    def test_a_move_of_the_sources_burst_is_said_as_such(self):
        # Not "arrivals" or "quiet": the lag filter took a larger burst in.
        sid = self.start(latency=AUTO, channel="ch")
        feed = Feed(
            self, sid, burst=10.0, edge=12.0, metered=True, starved=PlaybackState.PLAYING
        ).ready()
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            feed.run(60.0)
        self.assertTrue(any("burst" in line for line in logs.output), logs.output)

    # ---- the learned target in play ----
    def test_a_steady_source_learns_its_need_and_the_next_tune_starts_there(self):
        feed = self.tune(burst=2.0, edge=8.0)  # 2 s of media every 2 s
        feed.run(120.0)
        target = self.timelines[-1]["target"]
        self.assertGreaterEqual(target, 2.5)
        self.assertLessEqual(target, 3.5)
        self.assertEqual(changes(self.playback.rates), 0)
        self.tune(burst=2.0, edge=8.0)
        self.assertAlmostEqual(self.timelines[-1]["target"], target, delta=0.1)

    def test_an_uneven_batch_hls_source_holds_what_its_deepest_dip_needs(self):
        # 6 s every 7 s, every sixth 12 s (a public HLS channel, measured; its playlist says 7
        # s): VLC needs about 7 s of mean lag there (the edge falls 6 s below its mean before
        # each 12 s batch). With the 12 s batch at each place in the rhythm: never under its
        # burst, at most a margin above it; a start whose pick read the 12 s batch's dip short
        # may run dry once before that batch, as 2.0.2 did, and is then built at 0.95x; no
        # catch-up ever.
        for phase in range(6):
            with self.subTest(phase=phase):
                feed = self.tune(burst=7.0, edge=20.0, hls=True, channel="ch%d" % phase)
                feed.sizes = iter([12.0 if k % 6 == phase else 6.0 for k in range(1000)])
                rates = len(self.playback.rates)
                feed.run(60.0)
                dry = feed.starved_s
                feed.run(240.0)
                learned = self.live._learned.target(7.0)
                self.assertGreaterEqual(learned, 7.0)
                self.assertLessEqual(learned, 9.5)
                self.assertLessEqual(dry, 1.5)
                self.assertEqual(feed.starved_s, dry)  # only in the first minute
                self.assertTrue(all(r <= 1.0 for r in self.playback.rates[rates:]))

    def test_a_sparse_pcr_rhythm_learns_what_keeps_vlc_from_running_dry(self):
        # Two sparse-PCR channels, measured: 10 s batches 12, 12 and 6 s apart, their
        # playlists' target duration 12 s. A 12 s target kept 4.9 s of headroom before every
        # batch; the learned target had read the regular 12-12-6 rhythm as lateness (16 s).
        feed = self.tune(burst=12.0, edge=30.0, hls=True, pcr=2.0, starved=PlaybackState.PLAYING)
        feed.sizes = itertools.repeat(10.0)
        feed.gaps = itertools.cycle([12.0, 12.0, 6.0])
        feed.run(300.0)
        self.assertLessEqual(self.live._learned.need(12.0), 12.0)
        self.assertLessEqual(self.timelines[-1]["target"], 13.0)
        self.assertEqual(feed.starved_s, 0.0)
        self.assertLessEqual(changes(self.playback.rates), 2)
        self.assertGreater(min(feed.before[3:]), 2.0)  # headroom before every batch

    def test_a_dry_run_raises_the_target_at_once_and_the_slow_down_runs_once(self):
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        before, rates = self.timelines[-1]["target"], len(self.playback.rates)
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.late(feed, 3.0)  # VLC runs dry a second, then all of it arrives
            feed.run(0.25)
        self.assertGreaterEqual(self.timelines[-1]["target"], before + 1.0)
        self.assertTrue(any("trouble" in line for line in logs.output))
        self.assertFalse(any("://" in line for line in logs.output))
        feed.run(120.0)
        built = self.playback.rates[rates:]
        self.assertEqual((min(built), changes(built)), (0.95, 2))

    def test_quiet_brings_it_down_slowly(self):
        self.enterContext(mock.patch.object(learned_target, "HOLD_S", 60.0))
        self.enterContext(mock.patch.object(learned_target, "HALF_LIFE_S", 60.0))
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        self.late(feed, 3.0)
        feed.run(0.25)
        raised = self.timelines[-1]["target"]
        feed.run(1200.0)
        targets = [t["target"] for t in self.timelines[-4800:]]
        self.assertLess(targets[-1], raised - 1.0)
        self.assertTrue(all(a >= b - 1e-9 for a, b in zip(targets, targets[1:])))  # never up
        self.assertNotIn(1.10, self.playback.rates)


class AdBreakTests(LiveSessionCase):
    """A live site's ad break, its pieces skipped by the helper (`ad_break` in its state): VLC
    is held at the edge (its last picture stays), the learned target hears nothing of the
    break, and nothing steers, watches or opens the stream again until the channel comes
    back; the break is said once."""

    def setUp(self):
        self.tuning = LiveTuning(None)
        super().setUp()

    def make(self, **kwargs):
        kwargs.setdefault("tuning", self.tuning)
        return super().make(**kwargs)

    spy = LearnedTargetTests.spy
    tune = LearnedTargetTests.tune

    @staticmethod
    def begin(feed):
        """The helper skips an ad break from now: it says so, and sends nothing meanwhile."""
        feed.ad_break = True
        feed.push()
        feed.stalled = True

    @staticmethod
    def end(feed):
        """The break is over: the helper says so, and the channel's pieces come again (its
        timeline goes on where it stood: the break's media is no part of it)."""
        feed.ad_break = False
        feed.push()
        feed.stalled = False

    def test_the_ad_break_is_a_pipelines_only(self):
        # The UI asks `in_ad_break()` before it opens a stream again: true in a break of the
        # buffer, false once the session plays directly, whatever flag a fall-back left.
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        self.assertFalse(self.live.in_ad_break())
        self.begin(feed)
        feed.run(10.0)
        self.assertTrue(self.live.in_ad_break())
        self.live._phase = live_session._Phase.DIRECT  # fell back during the break
        self.assertTrue(self.live._ad_break)  # (its flag is still set)
        self.assertFalse(self.live.in_ad_break())

    def test_an_ad_break_counts_no_starvation(self):
        # 90 s of a break under Auto: neither the starvation prior, nor a near-miss, nor a
        # stall hears of it, during it or as VLC fills up again after it; the margin is as
        # it was.
        starved = self.spy(LearnedTarget, "starved")
        stalled = self.spy(LearnedTarget, "stalled")
        near = self.spy(LearnedTarget, "near_miss")
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)  # libVLC 3: Playing, dry
        feed.run(60.0)
        learned = self.live._learned
        margin, target = learned.prior.margin(), self.timelines[-1]["target"]
        counts, nears = (starved.call_count, stalled.call_count), near.call_count
        holds, dry = len(self.playback.holds), feed.starved_s
        self.begin(feed)
        feed.run(90.0)
        self.assertTrue(self.playback.held)  # its last picture stays
        self.end(feed)
        feed.run(30.0)  # the channel again, well past VLC's refill
        self.assertEqual((starved.call_count, stalled.call_count), counts)
        close = [c for c in near.call_args_list[nears:] if c.args[1] < learned_target.NEAR_S]
        self.assertEqual(close, [])
        self.assertEqual(learned.prior.margin(), margin)
        self.assertLessEqual(self.timelines[-1]["target"], target + 1e-9)
        self.assertEqual(self.playback.holds[holds:], [True])  # held to the newest's open
        self.assertEqual(feed.starved_s, dry)  # held before it ran dry, played on after
        self.assertEqual(self.notices.count(AD_BREAK), 1)

    def test_after_a_break_the_channel_plays_from_its_newest_never_where_it_waited(self):
        # Owner 2026-11-25: "when the stream comes back, play from the latest". VLC, held at
        # the edge through the break, is never played on from there: once the channel's pieces
        # come again, the start Go live takes of what came after the break opens (Task 4 M3:
        # never at once on the little that came first), held until then; once, at its target.
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        target = self.timelines[-1]["target"]
        self.begin(feed)
        feed.run(20.0)
        stood, waited = feed.edge, feed.position
        plays, dry = len(self.playback.plays), feed.starved_s
        self.end(feed)
        while len(self.playback.plays) == plays:
            self.assertEqual(feed.position, waited)  # held: never played on from there
            self.assertLess(feed.edge - stood, target + 3.0, "no start opened")
            feed.run(Feed.DT)
        self.assertGreaterEqual(self.live.position(), stood - 1e-6)  # what came after it
        feed.run(10.0)
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertEqual(feed.starved_s, dry)
        self.assertLessEqual(feed.edge - feed.position, target + 1.0)

    def test_an_ad_break_triggers_no_watch_and_no_reopen(self):
        # During the break the picture watch's fallback (software decoding) and the sound
        # watch's reopen do nothing, and VLC's stream that ended is opened again only once
        # the channel comes back. The watches' verdicts (they came as VLC played out its
        # cushion) are acted on then: one reopen, in software.
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        plays = len(self.playback.plays)
        self.begin(feed)
        feed.run(10.0)
        self.assertTrue(self.playback.held)
        self.playback.pictureFroze.emit()
        self.playback.soundLost.emit()
        self.playback.ended.emit()
        feed.run(80.0)
        self.assertEqual(len(self.playback.plays), plays)
        self.assertEqual(self.modes[-1], "pipeline")
        self.assertFalse(self.tuning.get("ch").software)  # nor learned meanwhile
        stood = feed.edge
        self.end(feed)
        feed.run(10.0)
        self.assertEqual(len(self.playback.plays), plays + 1)  # once, for all three
        self.assertGreaterEqual(self.live.position(), stood - 2.0)  # at the newest, not before
        self.assertEqual(self.playback.software[-1], True)
        self.assertTrue(self.tuning.get("ch").software)
        self.assertEqual(self.notices.count(AD_BREAK), 1)

    def test_a_watchs_verdict_in_a_break_opens_the_stream_after_it(self):
        # Without a stream that ended: the sound watch's reopen, owed, is made once the
        # break is over (the picture watch's in software, as above).
        for froze in (False, True):
            with self.subTest(froze=froze):
                feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
                feed.run(30.0)
                plays = len(self.playback.plays)
                self.begin(feed)
                feed.run(10.0)
                self.playback.soundLost.emit()
                if froze:
                    self.playback.pictureFroze.emit()
                feed.run(20.0)
                self.assertEqual(len(self.playback.plays), plays)
                self.end(feed)
                feed.run(5.0)
                self.assertEqual(len(self.playback.plays), plays + 1)
                self.assertEqual(self.playback.software[-1], froze)

    def test_a_seek_in_a_break_settles_the_verdicts_owed(self):
        # Final review (Task 4 M4): the stream a seek opened mid-break is a new one, so the
        # watches' verdicts owed for the old one are dropped: the break's end opens nothing.
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        self.begin(feed)
        feed.run(10.0)
        self.playback.soundLost.emit()
        self.playback.pictureFroze.emit()
        plays = len(self.playback.plays)
        self.live.seek_to(10.0)
        self.assertEqual(len(self.playback.plays), plays + 1)  # the seek's own open
        feed.run(10.0)
        self.end(feed)
        feed.run(10.0)
        self.assertEqual(len(self.playback.plays), plays + 1)  # no second one

    def test_a_break_that_ends_after_a_fall_back_owes_nothing(self):
        # Its owed verdicts go with the break whatever plays as it ends: none is acted on at a
        # later break's end.
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        self.begin(feed)
        feed.run(10.0)
        self.playback.soundLost.emit()
        self.playback.pictureFroze.emit()
        self.assertTrue(self.live._froze_owed and self.live._sound_owed)
        self.live._phase = live_session._Phase.DIRECT  # fell back during the break
        self.end(feed)
        self.assertEqual((self.live._froze_owed, self.live._sound_owed), (False, False))

    def test_a_break_that_never_ends_is_a_silence_after_a_while(self):
        # A break the helper says goes on beyond any (`_AD_MAX_S`, here 30 s: a channel gone off
        # mid-break, a stuck edge) is waited for as any silence of the channel from then: the
        # stream that stopped in it opens again, and the stall counts. Said once; a break the
        # helper still says goes on is not taken up again.
        self.assertEqual(live_session._AD_MAX_S, live_source._AD_MAX_S)
        self.patch("_AD_MAX_S", 30.0)
        stalled = self.spy(LearnedTarget, "stalled")
        feed = self.tune(edge=8.0, starved=PlaybackState.PLAYING)
        feed.run(30.0)
        plays = len(self.playback.plays)
        self.begin(feed)
        feed.run(10.0)
        self.playback.ended.emit()
        feed.run(19.0)
        self.assertEqual((len(self.playback.plays), stalled.call_count), (plays, 0))
        feed.run(2.0)
        self.assertEqual(len(self.playback.plays), plays + 1)  # past the bound
        feed.push()  # the helper still says it goes on
        feed.run(15.0)  # past VLC's filling up again (`_AD_AFTER_S`)
        self.assertEqual(stalled.call_count, 1)
        self.assertEqual(self.notices.count(AD_BREAK), 1)
        self.assertFalse(self.timelines[-1]["ad_break"])

    def test_a_pre_roll_that_never_ends_is_waited_for_as_ever_after_a_while(self):
        # A tune into a break that goes on beyond `_AD_MAX_S` (here 60 s): the start's own
        # fallback then (nothing arrived: the channel plays directly).
        self.patch("_AD_MAX_S", 60.0)
        sid = self.start()
        self.engine.answered(sid, hls=True)
        self.engine.sessionUpdated.emit(sid, dict(self.engine._snapshots[sid], ad_break=True))
        for _ in range(9):  # 54 s: the ready timer's 6 s (a QTimer in the app)
            self.clock.now += 6.0
            self.live._on_ready_timeout()
        self.assertEqual((self.engine.closed, self.playback.plays), ([], []))
        self.clock.now += 6.0
        self.live._on_ready_timeout()
        self.assert_falls_back(sid, UNAVAILABLE, 0)

    def test_a_pre_roll_at_tune_in_waits_for_the_channel(self):
        # A tune into an ad break: nothing arrives for as long as it lasts, and the session
        # waits (played directly, the channel would show the ads) and plays the channel's
        # first piece once it comes. Said once.
        sid = self.start()
        self.engine.answered(sid, hls=True)
        self.engine.sessionUpdated.emit(sid, dict(self.engine._snapshots[sid], ad_break=True))
        for _ in range(20):  # two minutes of ads: the ready timer's 6 s (a QTimer in the app)
            self.live._on_ready_timeout()
        self.assertEqual((self.engine.closed, self.playback.plays), ([], []))
        self.assertNotIn("direct", self.modes)
        self.engine.buffer(sid, [], open_seq=0, live_edge=2.0, ad_break=False)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.playback.plays, [self.stream(sid, 0)])
        self.assertEqual(self.notices, [AD_BREAK])


if __name__ == "__main__":
    unittest.main()


class ComingAndGoingBurstTests(LiveSessionCase):
    """Seen live on 2026-11-21 (the owner's log): a raw TS channel under Auto sent ~10 s
    bursts for one to three minutes at a time and steadily between, six times in 45 minutes.
    Each time the bursts stopped, the burst stay-live counted fell, the target with it by 6-8
    s at once, the lag rose by half a burst (the lag filter's mean no longer takes half a
    burst off), and 3-5 s later stay-live jumped to live 13-17 s behind: 8-13 s of the
    programme skipped. Each time the bursts came back, the room for them was built again at
    0.95x. A burst taken in after the start is kept for the tune now (`LagFilter.kept`)."""

    # (start, end, burst) of each bursty stretch, seconds after the tune, from the log's
    # lines (19:05:07 the tune): the burst stay-live counted rose about 40 s after the
    # stretch began (the helper measures it from the second burst, the filter takes it 20 s
    # later) and fell about 60 s after it ended (the helper's 30 s, then the filter's), to
    # the targets the log shows (the burst plus a 0.6 s margin over a 3.0 s need).
    STRETCHES = (
        (428.0, 521.0, 10.0),  # 19:12:55 10.6 s, 19:14:48 3.6 s
        (661.0, 828.0, 11.0),  # 19:16:48 11.6 s, 19:19:55 3.6 s (19:19:59 a jump, 16.9 s)
        (2077.0, 2204.0, 9.5),  # 19:40:24 10.1 s, 19:42:51 4.9 s (19:43:32 a jump, 13.0 s)
        (2595.0, 2637.0, 8.6),  # 19:49:02 9.2 s, 19:50:04 4.1 s
        (2731.0, 2775.0, 6.2),  # 19:51:18 6.8 s, 19:52:22 3.8 s
        (2908.0, 3072.0, 9.1),  # 19:54:15 9.7 s, 19:57:19 3.3 s (19:57:22 a jump, 16.8 s)
    )
    END_S = 3150.0  # 19:57:37: the owner turned to another channel at 19:57:31

    def setUp(self):
        self.tuning = LiveTuning(None)
        super().setUp()

    def make(self, **kwargs):
        kwargs.setdefault("tuning", self.tuning)
        return super().make(**kwargs)

    @classmethod
    def arrivals(cls, *, first=1.0, give_back=False):
        """(media, seconds to the next) of each arrival: a quarter second at a time between
        the stretches; in one, a burst a burst apart, steadily again right after the last one
        (the lag at each jump was the target before the fall plus about half a burst). The
        first burst comes `first` of a burst after the source's last steady data: a whole
        burst later, the provider's delay is the same in both ways of sending (the report's
        reading of the log); sooner, it brings that much ahead of real time, and with
        `give_back` the steady stretch after gives it back by the next one (the last over ten
        minutes), so the source keeps real time over all."""
        out, t = [], 0.0
        ahead = 0.0  # what the stretch before brought ahead, to give back meanwhile
        for start, end, burst in cls.STRETCHES:
            gap = 0.25 * (1.0 + ahead / (start - t)) if out and give_back else 0.25
            while t + gap <= start:
                out.append((0.25, gap))
                t += gap
            out[-1] = (0.25, first * burst)
            t += first * burst
            while t < end:
                out.append((burst, burst))
                t += burst
            out[-1] = (burst, 0.25)
            t += 0.25 - burst
            ahead = (1.0 - first) * burst
        gap = 0.25 * (1.0 + ahead / 600.0) if give_back else 0.25
        return out + [(0.25, gap)] * round((cls.END_S + 60.0 - t) / gap)

    def evening(self, until, **kwargs):
        """Tune the channel under Auto (its learned need 3.0 s, as that evening's steady
        targets say) and play the evening (`arrivals(**kwargs)`) to `until` seconds after
        the tune, then on to the end; the session's lines, the feed and how long VLC had
        nothing to play by `until`."""
        self.tuning.remember("ch", Tuning(learned=Learned(need=3.0)))
        self.start(latency=AUTO, channel="ch")
        self.engine.answer()
        feed = Feed(self, self.engine.last_sid, burst=0.0, edge=6.0, metered=True)
        pairs = self.arrivals(**kwargs)
        feed.sizes = iter(media for media, _ in pairs)
        feed.gaps = iter(gap for _, gap in pairs)
        feed.ready(backlog_after_start=False)
        with self.assertLogs("services.live.live_session", "DEBUG") as logs:
            feed.run(until)
            dry = feed.starved_s
            feed.run(self.END_S - until)
        return [record.getMessage() for record in logs.records], feed, dry

    def assert_kept(self, lines):
        """The burst stay-live counts came, and once a larger one; it never went, and nothing
        jumped to live."""
        jumps = [line for line in lines if "reopens at live" in line]
        self.assertEqual(jumps, [], lines)
        counted = re.findall(r"counts the source's burst as (\d+\.\d) s now", "\n".join(lines))
        self.assertEqual(counted, ["10.0", "11.0"], lines)

    def test_the_evening_never_jumps_for_the_burst_and_builds_its_room_once(self):
        # As the report reads the log: the burst's room built once (its first burst a burst
        # after the steady data: VLC held before it runs dry, or one 0.95x), and the room is
        # kept: no 0.95x again, VLC never dry again.
        lines, feed, dry = self.evening(self.STRETCHES[1][0])
        self.assert_kept(lines)
        nudges = [line for line in lines if "nudges the rate" in line or "nudge turns" in line]
        self.assertLessEqual(len([line for line in nudges if " 0.95x " in line]), 1, nudges)
        self.assertLessEqual(changes(self.playback.rates), 8, nudges)
        self.assertEqual(feed.starved_s, dry)
        self.assertEqual(len(self.playback.plays), 1)

    def kept(self):
        """Normal latency, steady for a minute, ~10 s bursts for 100 s (the first two seconds
        after the steady data: stay-live jumps to live for it, as the media it brings ahead
        is there), steady again for two minutes: the burst is kept."""
        sid = self.start(channel="ch")
        feed = Feed(self, sid, burst=0.0, edge=6.0, metered=True).ready()
        feed.run(60.0)
        feed.sizes = iter([10.0] * 10 + [0.25] * 100_000)
        feed.gaps = iter([10.0] * 9 + [0.25] * 100_000)
        feed.nominal = feed.next_arrival = self.clock.now + 2.0
        feed.run(220.0)
        self.assertEqual(self.timelines[-1]["target"], 10.0)  # the burst is kept
        self.assertEqual(self.live._snapshot()["burst_s"], 0.0)  # the helper: steady now
        return feed

    def test_under_auto_a_caption_floor_above_a_kept_burst_is_built_back_to(self):
        # Review I4: under Auto a lag half the kept burst short of the target still leaves
        # VLC its margin (`StayLive.spare`), but only where the burst set the target: under
        # the AI captions' floor 3 s above it, a lag 4 s short of the floor was left so (the
        # captions 4 s short of their lead). It is built back, as 2.13.4 builds it.
        sid = self.start(latency=AUTO, channel="ch")
        feed = Feed(self, sid, burst=0.0, edge=6.0, metered=True).ready()
        feed.run(60.0)
        feed.sizes = iter([10.0] * 10 + [0.25] * 100_000)
        feed.gaps = iter([10.0] * 9 + [0.25] * 100_000)
        feed.nominal = feed.next_arrival = self.clock.now + 2.0
        feed.run(220.0)
        floor = self.timelines[-1]["target"] + 3.0
        self.live.set_caption_floor(floor)
        feed.run(30.0)  # the picture waits for the floor once, then plays on at 1x
        self.assertAlmostEqual(self.live.caption_lag(), floor, delta=0.5)
        feed.run(120.0)  # (the budget's gentle nudge free again)
        rates = len(self.playback.rates)
        feed.sizes = itertools.chain([0.2] * 80, itertools.repeat(0.25))  # 0.8x for 20 s
        feed.run(60.0)
        self.assertLess(min(self.playback.rates[rates:] or [1.0]), 1.0)  # built back

    def test_go_live_on_a_kept_burst_lands_in_its_room(self):
        # Go live picks for the target stay-live steers to: never the steady minutes' 2.5 s
        # (stay-live would build 7.5 s back at 0.95x after it).
        feed = self.kept()
        rates, plays = len(self.playback.rates), len(self.playback.plays)
        self.live.go_live()
        feed.sync()
        feed.run(120.0)
        self.assertEqual(len(self.playback.plays), plays + 1)
        last = self.timelines[-1]
        self.assertAlmostEqual(last["lag"], 10.0, delta=1.0)
        # The mean of the burst's sawtooth, as stay-live keeps it: the source is steady now,
        # so the newest media is half a burst more ahead (the room the next burst finds).
        self.assertAlmostEqual(last["live_edge"] - last["position"], last["lag"] + 5.0, delta=0.5)
        self.assertGreaterEqual(min(self.playback.rates[rates:] or [1.0]), 0.97)

    def test_a_kept_burst_takes_its_bound_to_stall(self):
        # The source may send its next burst after as long: only beyond that is it a stall
        # (VLC may be held before then, if its room runs out first: shown as waiting).
        feed = self.kept()
        feed.stalled = True
        feed.run(11.5)
        self.assertFalse(self.live._stalled(self.live._snapshot()))
        feed.run(1.0)
        self.assertTrue(self.live._stalled(self.live._snapshot()))

    def test_on_a_kept_burst_a_backlog_is_caught_up_and_a_freeze_still_jumps(self):
        # A backlog (15 s more at once, a reconnect's, say), VLC playing on, is caught up by
        # one gentle nudge (2026-11-22: a jump skips the programme). A freeze of VLC's (its
        # clock still 25 s while the source goes on) sends nothing ahead: far behind the kept
        # target, stay-live jumps to live as ever. (The freeze's clock is taken for lost
        # first: the stream opens again where it plays, and the jump comes a minute after
        # that open, 1.10x meanwhile, as on a steady source.)
        for how in ("backlog", "freeze"):
            with self.subTest(how=how):
                self.live = self.make()
                feed = self.kept()
                rates = len(self.playback.rates)
                if how == "backlog":
                    feed.edge += 15.0
                    feed.push()
                else:
                    feed.frozen_until = self.clock.now + 25.0
                with self.assertLogs("services.live.live_session", "DEBUG") as logs:
                    feed.run(600.0 if how == "backlog" else 90.0)
                jumps = [line for line in logs.output if "a jump instead of a catch-up" in line]
                self.assertEqual(len(jumps), 0 if how == "backlog" else 1, logs.output)
                if how == "backlog":
                    starts = [line for line in logs.output if "nudges the rate to" in line]
                    self.assertEqual(len(starts), 1, logs.output)
                    self.assertIn("a backlog to catch up", starts[0])
                    self.assertLessEqual(max(self.playback.rates[rates:]), 1.05)
                self.assertAlmostEqual(self.timelines[-1]["lag"], 10.0, delta=1.5)
                self.live.stop()
                self.engine.answer()

    def afternoon(self):
        """Seen live on 2026-11-22 (a dev build of the kept burst, the same channel): VLC ran
        dry at the tune's first bursts, and a slow-down built the room at 0.95x; ~9.4 s
        bursts for 40 s were kept; the source then sent steadily, and 50 s later a backlog,
        46 s of media in 30 s and 2.3 s more in the next 15. Stay-live's lag followed it at
        a fifth of a second a second (the window was the kept burst's 90 s): the 0.95x went
        on 40 s after the room was there, and 40 s later stay-live jumped to live 19.9 s
        behind (target 11.4 s). Then the edge sagged 5 s in two minutes, and a 0.97x "short
        of the target" started with VLC 11 s behind, room for the kept burst and more; bursts
        of 9.8 then 10.5 s came, the kept burst was counted 10.5 s, and that nudge turned
        0.95x. Seconds after the tune: (when,
        media per arrival, seconds to the next arrival) at each change of the source's way;
        the lines said and the timelines, by seconds since the tune."""
        self.tuning.remember("ch", Tuning(learned=Learned(need=3.0)))
        self.start(latency=AUTO, channel="ch")
        self.engine.answer()
        feed = Feed(self, self.engine.last_sid, burst=0.0, edge=3.0, metered=True)
        pairs = []

        def steady(until, *, pace=1.0):  # a quarter second of media at `pace` x real time
            t = pairs[-1][2] if pairs else 0.0
            while t + 0.25 / pace <= until:
                pairs.append((0.25, 0.25 / pace, t + 0.25 / pace))
                t += 0.25 / pace

        def bursts(sizes):  # each lands its own length after the one before (no lead)
            t = pairs[-1][2]
            pairs[-1] = (pairs[-1][0], sizes[0], t + sizes[0])
            t += sizes[0]
            for size, after in zip(sizes, sizes[1:] + [0.25]):
                pairs.append((size, after, t + after))
                t += after

        steady(60.0)
        bursts([9.4] * 5)  # 16:00:20-16:01:07: counted (and kept) at 16:01:00
        steady(151.0, pace=0.86)  # VLC about 6 s behind when the backlog began (lag 2.2 s)
        steady(181.0, pace=45.8 / 30.0)  # 16:01:51-16:02:21: the backlog
        steady(196.0, pace=17.3 / 15.0)  # and 2.3 s more by 16:02:36
        steady(210.0)
        steady(330.0, pace=120.0 / 125.0)  # 16:04:50-16:06:50: 5 s sagged
        steady(395.0)
        bursts([9.8, 9.8, 10.5, 10.5, 10.5, 10.5, 10.5])  # 16:06:15 9.8 s, 16:06:26 10.5 s
        steady(560.0)
        feed.sizes = iter(media for media, _, _ in pairs)
        feed.gaps = iter(gap for _, gap, _ in pairs)
        feed.ready(backlog_after_start=False)
        start, lines, states = self.clock.now, [], []
        clock = self.clock

        class Said(logging.Handler):
            def emit(self, record):
                lines.append((clock.now - start, record.getMessage()))

        log = logging.getLogger("services.live.live_session")
        handler = Said(logging.DEBUG)
        log.addHandler(handler)
        self.addCleanup(log.removeHandler, handler)
        self.addCleanup(log.setLevel, log.level)
        log.setLevel(logging.DEBUG)  # (setLevel clears the logger's cache of levels)
        dry = None
        while self.clock.now - start < 540.0:
            feed.run(1.0)
            states.append((self.clock.now - start, dict(self.timelines[-1])))
            if dry is None and self.clock.now - start >= 150.0:
                dry = feed.starved_s  # the first stretch's
        return lines, states, feed, dry

    def test_a_backlog_and_a_sag_on_a_kept_burst_build_only_for_room(self):
        lines, states, feed, dry = self.afternoon()
        said = [text for _, text in lines]

        def real(state):  # the lag from the real distance, the source steady, 9.4 s kept
            return state["live_edge"] - state["position"] - 9.4 / 2

        # The lag follows the backlog within seconds (the window is the steady source's).
        for when, state in states:
            if 184.0 <= when <= 194.0:
                self.assertAlmostEqual(state["lag"], real(state), delta=2.5, msg=when)
        # The slow-down building the burst's room ends once the backlog brought the room.
        ended = [when for when, text in lines if "0.95x nudge ends" in text and when > 151.0]
        room = next(w for w, s in states if w > 151.0 and real(s) >= s["target"])
        self.assertTrue(ended, said)
        self.assertLessEqual(ended[0] - room, 12.0, said)
        # The backlog (it left the lag 8 s beyond the target): one nudge, no jump, at the
        # target once it ends (2026-11-22: a jump skips the programme).
        self.assertEqual([text for text in said if "reopens at live" in text], [], said)
        after = [(when, text) for when, text in lines if when > ended[0] and "nudge" in text]
        self.assertEqual(len(after), 2, after)  # its start and its end
        self.assertRegex(after[0][1], r"nudges the rate to 1\.0[35]x")  # gently
        self.assertRegex(after[1][1], r"1\.0[35]x nudge ends")
        end = [state for when, state in states if when >= after[1][0]][0]
        self.assertLessEqual(abs(end["lag"] - end["target"]), 1.5)
        # Through the sag and the bursts' return (counted 9.8 s then 10.5 s, a second over
        # the kept 9.4 s): no slow-down, and VLC never runs dry after the first stretch.
        later = [text for when, text in lines if when > 230.0 and "nudge" in text]
        self.assertEqual([text for text in later if re.search(r" 0\.9\d?x", text)], [], later)
        self.assertEqual(feed.starved_s, dry)

    def test_a_start_that_lands_with_a_backlog_is_caught_up_not_jumped(self):
        """Seen live on 2026-11-22 (the same channel, case B): the tune landed 11 s above its
        target (its keyframes 10 s apart), and the source went on sending ahead of real time
        for two minutes (~18 s more). Stay-live nudged at 1.03x for the landing's minute, then
        at 1.10x, and jumped to live 24.6 s behind (target 6.2 s); the jump landed 16.5 s
        behind with a backlog of its own again, 20 s a few seconds on, and jumped again a
        minute later: 8 s of the programme skipped each time for little. Now one nudge goes on
        to the target, past the 20 s bound (a backlog may be 30 s behind), never 1.10x."""
        self.live._open_s = 0.0  # VLC opens at once here: the landing is the lag picked
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=22.2, gop=10.0).ready(backlog_after_start=False)
        self.assertEqual(self.playback.plays, [self.stream(sid, 1)])  # 12.2 s behind
        feed.run(10.0)
        feed.sizes = iter([0.25 * 1.15] * 480 + [0.25] * 100_000)  # 18 s ahead in 120 s
        feed.gaps = iter([0.25] * 100_000)
        with self.assertLogs("services.live.live_session", "DEBUG") as logs:
            feed.run(900.0)
        said = [record.getMessage() for record in logs.records]
        self.assertEqual([text for text in said if "reopens at live" in text], [], said)
        starts = [text for text in said if "nudges the rate to" in text]
        self.assertEqual(len(starts), 1, said)
        self.assertLessEqual(max(self.playback.rates), 1.05)
        self.assertGreater(max(state["lag"] for state in self.timelines), 2.5 + 20.0)
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.0)
        self.assertEqual(feed.starved_s, 0.0)

    def test_a_long_silence_holds_vlc_before_it_runs_dry_the_first_time_too(self):
        # Seen live on 2026-11-22 (16:38, 16:55): the edge stood still 15 s and more with VLC
        # 15-18 s behind on a kept burst; VLC ran dry (not held: it had not run dry within
        # five minutes, and the kept burst asked for 1.5 of its bursts of silence first) and
        # dropped sound as media came again (7 and 13 buffers). Held instead, VLC drops none.
        feed = self.kept()
        holds, dry = len(self.playback.holds), feed.starved_s
        feed.stalled = True
        feed.run(20.0)
        self.assertEqual(self.playback.holds[holds:], [True])
        feed.stalled = False
        feed.edge += 20.0  # it comes back at live
        feed.push()
        feed.run(10.0)
        self.assertEqual(self.playback.holds[holds:], [True, False])
        self.assertEqual(feed.starved_s, dry)  # never dry

    def test_a_short_hiccup_the_first_time_is_not_held(self):
        # 2.8.8, as before: VLC at the live edge, the source silent 3 s once (no dry run within
        # five minutes): VLC rides it out as it would (a hold waits longer).
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=3.0).ready()
        feed.run(30.0)
        feed.stalled = True
        feed.run(3.0)
        feed.stalled = False
        feed.run(10.0)
        self.assertEqual(self.playback.holds, [])
        self.assertGreater(feed.starved_s, 0.0)

    def test_a_burst_that_brings_its_media_early_never_jumps_either(self):
        # The other reading of the log (VLC never ran dry that evening): each stretch's first
        # burst comes two seconds after the steady data, ahead of real time, and the steady
        # stretch gives it back.
        lines, feed, _ = self.evening(self.STRETCHES[1][0], first=0.2, give_back=True)
        self.assert_kept(lines)
        self.assertEqual(feed.starved_s, 0.0)
        self.assertEqual(len(self.playback.plays), 1)


class FloodTests(LiveSessionCase):
    """Seen live on 2026-11-22 (a dev build, the raw TS channel of the bursts): the provider
    hands each new connection its old buffer at network speed, so for a while the live edge
    races ahead (3-6x real time) and the lag reads 40-87 s. Stay-live reopened at live in the
    middle of it, landing the backlog still arriving: three reopens in 23 s; after a reconnect
    it reopened mid-backlog, then caught up at 1.10x and jumped. While a connection's backlog
    arrives (`StayLive.flooding`) its lag is part of the landing: judged once arrivals settle,
    caught up gently, and beyond 30 s one reopen; a reopen that lands far behind again is
    never followed by another. A tune's own backlog is its start's one skip (the re-pick, as
    it settles)."""

    def lines(self, feed, seconds):
        """Run `feed` `seconds`; stay-live's lines, by when (the clock's)."""
        said, clock = [], self.clock

        class Said(logging.Handler):
            def emit(self, record):
                said.append((clock.now, record.getMessage()))

        log = logging.getLogger("services.live.live_session")
        handler = Said(logging.DEBUG)
        log.addHandler(handler)
        self.addCleanup(log.removeHandler, handler)
        self.addCleanup(log.setLevel, log.level)
        log.setLevel(logging.DEBUG)
        feed.run(seconds)
        log.removeHandler(handler)
        return said

    def flood(self, feed, seconds, pace):
        """The source sends at `pace` x real time for `seconds` (a quarter second's arrivals),
        then at real time."""
        feed.sizes = itertools.chain([0.25 * pace] * round(seconds / 0.25), itertools.repeat(0.25))
        feed.gaps = itertools.repeat(0.25)

    def test_a_reconnects_backlog_is_waited_out_then_caught_up_never_reopened_or_jumped(self):
        # 17:05:41-17:07:58: the connection broke off, VLC ran dry, the reconnect sent its
        # backlog at 6x: a reopen 39.6 s behind (target 11.7 s) while it arrived, then 1.10x
        # 26 s behind, and a jump after a minute.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=3.0).ready()
        feed.run(60.0)
        plays = len(self.playback.plays)
        feed.stalled = True
        feed.run(15.0)  # the connection broke off: nothing for 15 s
        feed.stalled = False
        self.flood(feed, 4.0, 6.0)  # the reconnect: 20 s more than real time in 4 s
        said = self.lines(feed, 600.0)
        texts = [text for _, text in said]
        self.assertEqual(len(self.playback.plays), plays, texts)  # no reopen, no jump
        self.assertTrue(any("far faster than real time" in text for text in texts))
        self.assertLessEqual(max(self.playback.rates[-200:] or [1.0]), 1.05)
        starts = [text for text in texts if "nudges the rate to" in text]
        self.assertEqual(len(starts), 1, texts)
        self.assertNotIn("1.10x", " ".join(texts))
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.0)

    def test_a_backlog_arriving_at_network_speed_is_reopened_once_after_it_settles(self):
        # 17:00:28-17:01:28: the edge raced at 3.7x for 50 s (130 s of an old buffer): three
        # reopens at live in 23 s, each landing the backlog still arriving.
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=3.0).ready()
        feed.run(60.0)
        plays = len(self.playback.plays)
        self.flood(feed, 50.0, 3.7)
        said = self.lines(feed, 120.0)
        reopens = [when for when, text in said if "reopens at live" in text]
        settled = [when for when, text in said if "at about real time" in text]
        self.assertEqual(len(reopens), 1, said)
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertGreaterEqual(reopens[0], settled[0])  # judged once arrivals settled
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.0)

    def picked_once(self, feed, *, after, within):
        """Run `feed` 300 s: the start picked again once, between `after` and `within` (the
        clock's), then nothing but gentle: no reopen, no jump, at the target."""
        plays, rates = len(self.playback.plays), len(self.playback.rates)
        said = self.lines(feed, 300.0)
        picked = [when for when, text in said if "picked again" in text]
        self.assertEqual(len(picked), 1, said)
        self.assertGreaterEqual(picked[0], after - 1e-6, said)
        self.assertLessEqual(picked[0], within + 1e-6, said)
        self.assertFalse(any("reopens at live" in text for _, text in said), said)
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertLessEqual(max(self.playback.rates[rates:] or [1.0]), 1.03)
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.0)
        return said

    def test_a_tunes_backlog_streamed_at_network_speed_is_picked_again_once_as_it_settles(self):
        # Review N1, the owner's call ("video playing, then skipping once to live, and live
        # with it at low latency"): the source hands the new connection 20 s of its buffer at
        # 3-6x, none of it at once (the re-pick's dump): it was caught up at 1.05x for minutes.
        # Picked again once too, as the arrivals settle (the proof's 2 s from their peak).
        for pace in (3.0, 4.5, 6.0):
            with self.subTest(pace=pace):
                self.live = self.make()
                sid = self.start(channel="f%g" % pace)
                feed = Feed(self, sid, burst=0.0, edge=3.0, metered=True)
                feed.ready(backlog_after_start=False)
                seconds = 20.0 / (pace - 1.0)
                self.flood(feed, seconds, pace)
                peak = self.clock.now + seconds
                self.picked_once(feed, after=peak + 2.0 - 0.25, within=peak + 2.25)
                self.live.stop()
                self.engine.answer()

    def test_a_tunes_dump_with_a_long_fast_tail_is_picked_again_once_as_it_settles(self):
        # Review N1: the 17:30 dump, then 2x for 6 s: the 6 s proof, counted from the dump,
        # dropped it, and the start was caught up at 1.05x from 32.5 s behind.
        feed = self.tune_and_dump()
        feed.sizes = itertools.chain([12.0, 12.0], [0.5] * 24, itertools.repeat(0.25))
        peak = self.clock.now + 6.5
        self.picked_once(feed, after=peak + 2.0 - 0.25, within=peak + 2.25)

    def test_an_hls_tune_start_is_no_flood(self):
        # Review M3: an HLS channel's start (its backlog landing after the start) read as a
        # flood, a second each way: two INFO lines in every HLS tune's log. Raw TS only.
        # (Its next reload brought 12 s two seconds after the start, as `RepickTests` has it.)
        sid = self.start()
        feed = Feed(self, sid, burst=7.0, edge=20.0, first=2.0, hls=True)
        feed.sizes = iter([12.0, 6.0] + [12.0 if k % 6 == 5 else 6.0 for k in range(200)])
        feed.gaps = iter([3.24] + [7.0] * 201)
        feed.ready(backlog_after_start=False)
        said = self.lines(feed, 60.0)
        self.assertFalse(any("real time" in text for _, text in said), said)

    def tune_and_dump(self, piece=0.25):
        """17:30:20-17:30:32: the picture at once; 4.5 s after it the new connection's old
        buffer, 24 s in half a second, then real time, `piece` s at a time (the helper says
        the edge each 0.5 s of it at least). Returns the feed."""
        sid = self.start(channel="d%g" % piece)
        feed = Feed(self, sid, burst=0.0, edge=3.0, metered=True)
        feed.ready(backlog_after_start=False)
        self.assertEqual(len(self.playback.plays), 1)  # the picture at once
        feed.run(4.0)
        feed.sizes = itertools.chain([12.0, 12.0], itertools.repeat(piece))
        feed.gaps = itertools.chain([0.25, 0.25], itertools.repeat(piece))
        return feed

    def test_a_tunes_dump_is_picked_again_as_it_settles_at_the_helpers_pace_too(self):
        feed = self.tune_and_dump(piece=0.5)
        said = self.lines(feed, 5.0)
        settled = [when for when, text in said if "at about real time" in text]
        picked = [when for when, text in said if "picked again" in text]
        self.assertEqual(len(picked), 1, said)
        self.assertLessEqual(abs(picked[0] - settled[0]), 0.25 + 1e-6, said)
        self.assertEqual(len(self.playback.plays), 2)

    def test_a_tunes_dump_is_picked_again_once_as_it_settles_then_only_caught_up(self):
        # The source sent far faster than real time at 25.8, at about real time at 28.1, and
        # the start was picked again 27 s behind at 32.3, a skip 11 s after the picture
        # showed. The owner's call: the picture at once, one skip at most, as the backlog
        # settles; then no other reopen or jump at the start: the source's next 35 s a moment
        # later is caught up gently. A backlog past 30 s later in the tune reopens once as
        # ever (the ruling: 40 s at 1.05x is over 13 minutes), never in a loop.
        feed = self.tune_and_dump()
        said = self.lines(feed, 5.0)
        settled = [when for when, text in said if "at about real time" in text]
        picked = [when for when, text in said if "picked again" in text]
        self.assertEqual(len(picked), 1, said)
        self.assertLessEqual(abs(picked[0] - settled[0]), 0.25 + 1e-6, said)  # as it settled
        self.assertEqual(len(self.playback.plays), 2)
        self.flood(feed, 10.0, 4.5)  # 35 s more
        said = self.lines(feed, 900.0)
        texts = [text for _, text in said]
        self.assertFalse(any("reopens at live" in text for text in texts), texts)
        self.assertFalse(any("picked again" in text for text in texts), texts)
        self.assertEqual(len(self.playback.plays), 2)
        self.assertLessEqual(max(self.playback.rates), 1.05)
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.0)
        self.flood(feed, 10.0, 5.0)  # 40 s more, the start long over
        said = self.lines(feed, 300.0)
        texts = [text for _, text in said]
        self.assertEqual(len([text for text in texts if "reopens at live" in text]), 1, texts)
        self.assertEqual(len(self.playback.plays), 3)
        # (where the reopen landed: within the calm band of a steady source, 1.5 s behind)
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.6)

    def test_after_the_re_pick_a_stall_far_behind_still_jumps(self):
        # A stall sends nothing ahead: it jumps as ever, the re-pick or not.
        feed = self.tune_and_dump()
        feed.run(90.0)
        self.assertEqual(len(self.playback.plays), 2)  # picked again, once
        lag = self.timelines[-1]["live_edge"] - self.timelines[-1]["position"]
        feed.stalled = True
        feed.run(lag + 10.0)  # VLC plays out what it had, then waits 10 s
        feed.stalled = False
        feed.edge += lag + 10.0  # back at live: what it would have sent is gone
        feed.push()
        feed.run(30.0)
        self.assertEqual(len(self.playback.plays), 3)
        self.assertAlmostEqual(self.timelines[-1]["lag"], TARGETS["normal"], delta=1.0)


class ServerWindowTests(LiveSessionCase):
    """2.7: a channel whose own HLS playlist keeps far more than the buffer offers it: the
    bar reaches past the buffer, as catch-up's does for an archive."""

    SPANS = [Span(n, 6.0 * n, 6.0 * n + 6.0, False, media_seq=100 + n) for n in range(100)]

    def playing(self, window, *, hls=True, channel=None, one_stream=None):
        """A 600 s buffer (100 segments of 6 s, HLS media sequences 100 on) that began at
        10,000 (Unix seconds); its live edge is now, 10,600."""
        self.live._wall = lambda: 10_600.0
        sid = self.start(channel=channel, one_stream=one_stream)
        self.engine.buffer(sid, self.SPANS, hls=hls, window=window, parts=[[0, 0.0, 10_000.0]])
        self.engine.sessionReady.emit(sid)
        return sid

    def in_part(self, at=-300.0, *, channel=None, one_stream=None):
        """Playing the server part opened by a seek to `at` (two 6 s segments from there)."""
        sid = self.playing(86400.0, channel=channel, one_stream=one_stream)
        self.live.seek_to(at)
        if one_stream:
            self.engine.sessionParked.emit(sid)  # the live upstream closed first
        part = self.engine.opened[-1][0]
        own = [Span(0, 0.0, 6.0, False, media_seq=40), Span(1, 6.0, 12.0, False, media_seq=41)]
        self.engine.buffer(part, own, hls=True, part_wall=10_000.0 + at)
        self.engine.sessionReady.emit(part)
        return sid, part

    def test_a_long_server_window_is_offered_on_the_bar(self):
        self.playing(86400.0)
        self.assertEqual(self.live.server_window(), 85800.0)  # the buffer spans 600 s
        self.live._emit_timeline()
        state = self.timelines[-1]
        self.assertEqual(state["buffer_start"], 0.0)
        self.assertEqual(state["start"], -85800.0)  # the whole window, as the server keeps it
        self.assertEqual(state["window_start"], -85800.0)

    def test_a_short_window_is_not_offered(self):
        self.playing(700.0)
        self.assertEqual(self.live.server_window(), 0.0)
        self.live._emit_timeline()
        self.assertNotIn("buffer_start", self.timelines[-1])
        self.assertEqual(self.timelines[-1]["start"], 0.0)

    def test_raw_ts_offers_no_window(self):
        self.playing(86400.0, hls=False)
        self.assertEqual(self.live.server_window(), 0.0)

    def test_a_seek_before_the_buffer_opens_a_server_part(self):
        sid, part = self.in_part(-300.0)
        self.assertNotEqual(part, sid)
        window = self.engine.opened[-1][2]["window"]
        self.assertEqual(
            window,
            {"back_s": 900.0, "until_seq": 100, "ahead_s": 60.0, "before_s": 300.0},  # (2.15 too)
        )
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 0))
        self.assertTrue(self.live.in_server_part())
        self.assertAlmostEqual(self.live.position(), -300.0)
        self.live._emit_timeline()
        state = self.timelines[-1]
        self.assertAlmostEqual(state["position"], -300.0)
        self.assertEqual(state["start"], -85800.0)  # the whole window still
        self.assertEqual(state["buffer_start"], 0.0)

    def test_a_seek_within_the_part_is_local(self):
        _sid, part = self.in_part(-300.0)
        opens = len(self.engine.opened)
        self.live.seek_to(-294.0)
        self.assertEqual(len(self.engine.opened), opens)  # nothing opens anew
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))

    def test_a_seek_into_the_buffer_closes_the_part(self):
        sid, part = self.in_part(-300.0)
        self.live.seek_to(30.0)
        self.assertIn(part, self.engine.closed)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 5))
        self.assertFalse(self.live.in_server_part())

    def test_stay_live_leaves_a_server_part_alone(self):
        self.in_part(-300.0)
        plays, rates = len(self.playback.plays), list(self.playback.rates)
        self.playback.set_state(PlaybackState.PLAYING)
        for _ in range(40):  # ten seconds
            self.clock.now += 0.25
            self.playback.ms += 250
            self.live._tick()
        self.assertEqual(len(self.playback.plays), plays)  # no jump to live
        self.assertEqual(self.playback.rates, rates)  # no nudge
        self.assertAlmostEqual(self.live.position(), -290.0, delta=0.5)

    def test_the_part_ends_in_a_hop_to_the_buffer(self):
        sid, part = self.in_part(-300.0)
        self.engine.sessionEnded.emit(part)  # it reached its stop, media sequence 100
        self.playback.ended.emit()  # VLC read it to its end
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 0))
        self.assertNotIn(part, self.engine.closed)  # kept: what came plays again locally
        self.assertFalse(self.live.in_server_part())

    def test_ai_captions_read_the_server_part_then_the_buffer_after_its_hop(self):
        # 2.15: from the part's own session, on the live timeline (2.7 said "Not available")
        sid, part = self.in_part(-300.0)
        side = self.engine.stream_url(part, 0, side=True)
        self.assertEqual(self.live.caption_source(), (side, 0, -300.0))
        self.assertIsNone(self.live.caption_end())
        self.engine.sessionEnded.emit(part)
        self.assertEqual(self.live.caption_end(), -288.0)  # what it fetched ends there
        self.playback.ended.emit()  # VLC read it to its end: the buffer plays (the part kept)
        self.assertIn(f"/{sid}/side/", self.live.caption_source()[0])
        self.assertIsNone(self.live.caption_end())

    def test_go_live_from_a_part_closes_it(self):
        sid, part = self.in_part(-300.0)
        self.live.go_live()
        self.assertIn(part, self.engine.closed)
        self.assertTrue(self.playback.plays[-1][0].startswith(self.engine.stream_url(sid, 0)[:-5]))
        self.assertFalse(self.live.in_server_part())

    def test_leaving_the_channel_closes_the_part_and_keeps_the_buffer(self):
        # Review Focus 4: the part is never labelled, parked or kept.
        sid, part = self.in_part(-300.0, channel="k1")
        kept = self.live.park()
        self.assertEqual(kept.sid, sid)
        self.assertIn(part, self.engine.closed)
        self.assertEqual(self.engine.parks, [sid])
        self.assertNotIn(part, [label[0] for label in self.engine.labels])

    def test_a_moving_buffer_start_moves_the_parts_stop(self):
        # Review Focus 3: eviction took the buffer's first five segments.
        sid, part = self.in_part(-300.0)
        self.engine.buffer(
            sid, self.SPANS[5:], hls=True, window=86400.0, parts=[[5, 30.0, 10_030.0]]
        )
        self.assertEqual(self.engine.untils, [(part, 105)])

    def test_a_one_stream_provider_parks_live_for_the_part(self):
        # Review Focus 5: never two connections; the live upstream resumes after the part.
        self.playing(86400.0, one_stream=True)
        sid = self.engine.opened[-1][0]
        self.live.seek_to(-300.0)
        self.assertEqual(self.engine.parks, [sid])
        self.assertEqual(len(self.engine.opened), 1)  # the part waits for the park
        self.engine.sessionParked.emit(sid)
        self.assertEqual(len(self.engine.opened), 2)
        part = self.engine.opened[-1][0]
        self.live.seek_to(30.0)  # back into the buffer
        self.assertIn(part, self.engine.closed)
        # 2.8.12: the live upstream resumes once the part's connection let go, not before.
        self.assertEqual(self.engine.resumes, [])
        self.engine.answer()
        self.assertEqual([resume[0] for resume in self.engine.resumes], [sid])

    def test_a_recording_records_the_live_session_while_a_part_plays(self):
        sid, _part = self.in_part(-300.0)
        self.assertTrue(self.live.start_recording("/tmp/qitv-test.ts"))
        self.assertEqual(self.engine.recordings[-1][1], sid)

    def test_a_second_step_back_while_parking_still_waits_for_the_park(self):
        self.playing(86400.0, one_stream=True)
        sid = self.engine.opened[-1][0]
        self.live.seek_to(-300.0)
        self.live.seek_to(-400.0)  # ← again before the park is confirmed
        self.assertEqual(len(self.engine.opened), 1)  # still one connection
        self.engine.sessionParked.emit(sid)
        self.assertEqual(len(self.engine.opened), 2)
        self.assertEqual(self.engine.opened[-1][2]["window"]["back_s"], 1000.0)  # the newest

    def test_a_part_ending_at_the_buffer_is_placed_flush_against_it(self):
        # Its stop is the buffer's first HLS segment (media sequence 100, at 0.0): the media
        # before the stop places it, whatever its time of day says (measured: 6 s off).
        sid = self.playing(86400.0)
        self.live.seek_to(-12.0)
        part = self.engine.opened[-1][0]
        own = [Span(0, 0.0, 6.0, False, media_seq=98), Span(1, 6.0, 12.0, False, media_seq=99)]
        self.engine.buffer(part, own, hls=True, part_wall=10_000.0 - 100.0, part_media=12.0)
        self.engine.sessionReady.emit(part)
        self.assertAlmostEqual(self.live.position(), -12.0)
        self.engine.sessionEnded.emit(part)
        self.playback.ended.emit()
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 0))

    # ---- the Stage 1-2 review's findings ------------------------------------------------
    def test_pause_and_play_in_a_part_stays_in_it(self):  # C1
        _sid, part = self.in_part(-300.0)
        plays = len(self.playback.plays)
        self.live.toggle_pause()
        self.live.toggle_pause()
        self.assertTrue(self.live.in_server_part())
        self.assertEqual(len(self.playback.plays), plays)  # VLC just played on
        self.assertNotIn(REWOUND, self.notices)
        self.assertNotIn(part, self.engine.closed)

    def test_a_chosen_speed_holds_in_a_part_through_a_pause_and_a_step(self):
        # 2.15: a provider's part as a site's recording (its pace is the player's media ahead)
        self.in_part(-300.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.live.set_speed(1.5)
        self.live.toggle_pause()
        self.step(1.0, media=0)
        self.live.toggle_pause()
        self.step(0.25, media=0.375)
        self.live.seek_to(-294.0)  # a step within it
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25, media=0.375)
        self.assertTrue(self.live.in_server_part())
        self.assertEqual(self.playback.rates[-1], 1.5)
        self.assertEqual(
            (self.timelines[-1]["rate"], self.timelines[-1]["mode"]), (1.5, "catching_up")
        )

    def test_a_second_step_back_past_the_part_waits_for_the_new_one(self):  # I1
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-600.0)  # beyond what the part holds: a new part
        new = self.engine.opened[-1][0]
        self.assertNotEqual(new, part)
        plays = len(self.playback.plays)
        self.playback.ended.emit()  # the old part's stream ended under VLC
        self.assertEqual(len(self.playback.plays), plays)  # no flash of the live buffer
        self.assertNotIn(REWOUND, self.notices)
        own = [Span(0, 0.0, 6.0, False, media_seq=10)]
        self.engine.buffer(new, own, hls=True, part_wall=10_000.0 - 600.0)
        self.engine.sessionReady.emit(new)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(new, 0))

    def test_setting_the_channel_aside_closes_the_part(self):  # I6
        _sid, part = self.in_part(-300.0)
        self.live.set_aside()
        self.assertIn(part, self.engine.closed)

    def test_a_fallback_closes_the_part(self):  # I6
        _sid, part = self.in_part(-300.0)
        self.engine.lose()  # time-shift is off for the run: the channel plays directly
        self.assertIn(part, self.engine.closed)

    def test_a_refusal_closes_the_part(self):  # I6
        _sid, part = self.in_part(-300.0)
        self.live._limited = STREAM_LIMIT
        self.live._refuse()
        self.assertIn(part, self.engine.closed)

    def test_go_live_on_one_stream_waits_for_the_resumed_run(self):  # I7a
        sid, part = self.in_part(-300.0, one_stream=True)
        plays = len(self.playback.plays)
        self.live.go_live()
        self.assertIn(part, self.engine.closed)
        self.assertEqual(self.engine.resumes, [])  # 2.8.12: once the part's connection let go
        self.engine.answer()
        self.assertEqual([resume[0] for resume in self.engine.resumes], [sid])
        self.playback.ended.emit()  # the part's stream ended under VLC
        self.assertEqual(len(self.playback.plays), plays)  # not the stale edge
        self.engine.sessionResumed.emit(sid)
        self.assertGreater(len(self.playback.plays), plays)  # live on the new run
        self.assertTrue(self.playback.plays[-1][0].startswith(f"http://127.0.0.1:9/token/{sid}/"))

    def test_a_recording_on_one_stream_keeps_its_stream(self):  # I7b
        sid = self.playing(86400.0, one_stream=True)
        self.assertTrue(self.live.start_recording("/tmp/qitv-test.ts"))
        self.live.seek_to(-300.0)
        self.assertEqual(self.engine.parks, [])  # the recording session is never parked
        self.assertEqual(len(self.engine.opened), 1)
        self.assertIn(PART_RECORDING, self.notices)
        self.assertEqual(self.engine.recordings[-1][1], sid)

    def test_a_refused_part_is_tried_again_once(self):  # I7c
        self.live._part_retry_ms = 0
        sid = self.playing(86400.0)
        self.live.seek_to(-300.0)
        first = self.engine.opened[-1][0]
        self.engine.sessionFailed.emit(first, "http", STREAM_LIMIT)
        pause(20)
        second = self.engine.opened[-1][0]
        self.assertNotEqual(second, first)  # a closed stream may still count: once more
        self.assertNotIn(PART_FAILED, self.notices)
        self.engine.sessionFailed.emit(second, "http", STREAM_LIMIT)
        pause(20)
        self.assertEqual(self.engine.opened[-1][0], second)
        self.assertIn(PART_FAILED, self.notices)
        self.assertEqual(self.failures, [])
        self.assertEqual(self.engine.opened[0][0], sid)

    def test_a_refused_live_resume_after_a_part_plays_what_was_kept(self):  # I7c
        self.live._part_retry_ms = 0
        sid, _part = self.in_part(-300.0, one_stream=True)
        self.live.seek_to(30.0)  # back into the buffer: the live upstream resumes
        self.engine.answer()  # once the part's connection let go (2.8.12)
        for _ in range(2):  # refused, and once more (the part's connection may still count)
            self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
            pause(20)
        self.assertIn(KEPT_ONLY, self.notices)  # Go live tries again
        self.assertEqual(self.failures, [])

    def test_a_dropped_stop_is_not_armed_again_and_hops_by_time(self):  # I5
        # The other origin group persisted at the part's open: its numbering is another
        # encoding's, so no stop is armed again, and it hops once it plays into the buffer.
        sid, part = self.in_part(-12.0)
        own = self.engine.spans(part)
        self.engine.buffer(part, own, hls=True, part_wall=10_000.0 - 12.0, until_dropped=True)
        self.engine.buffer(
            sid, self.SPANS[5:], hls=True, window=86400.0, parts=[[5, 30.0, 10_030.0]]
        )
        self.assertEqual(self.engine.untils, [])
        self.playback.set_state(PlaybackState.PLAYING)
        for _ in range(4 * 45):  # 45 s: from -12 past the buffer's start, now 30
            self.clock.now += 0.25
            self.playback.ms += 250
            self.live._tick()
            if not self.live.in_server_part():
                break
        self.assertFalse(self.live.in_server_part())
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 5))

    def test_a_part_starts_back_from_its_stop(self):  # I8
        self.playing(86400.0)
        self.live.seek_to(-300.0)
        window = self.engine.opened[-1][2]["window"]
        self.assertEqual(window["before_s"], 300.0)  # from the buffer's first HLS segment

    # ---- 2.15.2: a step just past what a young part fetched waits for it ------------------
    @staticmethod
    def young(count):
        """The part's first `count` segments of 6 s (`in_part`'s two, and on), from -300."""
        return [Span(n, 6.0 * n, 6.0 * n + 6.0, False, media_seq=40 + n) for n in range(count)]

    def test_a_step_on_just_past_what_the_part_fetched_waits_for_it(self):
        # The owner: "it loads with friction". A part a second old holds a segment or two: a
        # step on past them opened a part anew, though the part fetches it within a second.
        _sid, part = self.in_part(-300.0)  # it holds -300 to -288
        self.live.seek_to(-294.0)  # its second segment
        opens, plays = len(self.engine.opened), len(self.playback.plays)
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.live.seek_relative(10.0)  # -284
        self.assertIn("Waiting for the server part to fetch 284 s", "\n".join(logs.output))
        self.assertEqual(len(self.engine.opened), opens)  # no part anew
        self.assertNotIn(part, self.engine.closed)
        self.assertEqual(len(self.playback.plays), plays)  # VLC plays on meanwhile
        self.assertAlmostEqual(self.timelines[-1]["position"], -284.0)  # the point asked
        self.live.seek_relative(10.0)  # held: on from the point waiting, never stacked
        self.assertAlmostEqual(self.timelines[-1]["position"], -274.0)
        self.engine.buffer(part, self.young(4), hls=True)  # to -276: not there yet
        self.assertEqual(len(self.playback.plays), plays)
        self.engine.buffer(part, self.young(5), hls=True)  # -276 to -270 holds it
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 4))
        self.assertAlmostEqual(self.live.position(), -276.0)
        self.engine.buffer(part, self.young(6), hls=True)
        self.assertEqual(len(self.playback.plays), plays + 1)  # played once
        self.assertEqual(len(self.engine.opened), opens)

    def test_a_step_on_in_a_part_with_nothing_closed_yet_waits_for_it(self):
        # Ready with its first segment still open: VLC plays that one as it comes.
        self.playing(86400.0)
        self.live.seek_to(-300.0)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, [], hls=True, part_wall=10_000.0 - 300.0, open_seq=0)
        self.engine.sessionReady.emit(part)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 0))
        opens, plays = len(self.engine.opened), len(self.playback.plays)
        self.live.seek_relative(10.0)  # -290
        self.assertEqual(len(self.engine.opened), opens)
        self.engine.buffer(part, self.young(1), hls=True)  # -300 to -294: not there yet
        self.assertEqual(len(self.playback.plays), plays)
        self.engine.buffer(part, self.young(2), hls=True)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.assertEqual(len(self.engine.opened), opens)

    def test_a_short_step_on_within_the_last_segment_waits_for_the_next_keyframe(self):
        # As a step on in the buffer: from a keyframe after the point it played, never back.
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-294.0)  # its second segment, the last that closed
        opens, plays = len(self.engine.opened), len(self.playback.plays)
        self.live.seek_relative(3.0)  # -291: within it, and nothing starts after -294 yet
        self.assertEqual((len(self.engine.opened), len(self.playback.plays)), (opens, plays))
        self.engine.buffer(part, self.young(3), hls=True)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 2))
        self.assertEqual(len(self.engine.opened), opens)

    def test_a_step_back_into_what_the_part_holds_ends_the_wait(self):
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-294.0)
        self.live.seek_relative(10.0)  # -284: waits
        plays = len(self.playback.plays)
        self.live.seek_relative(-10.0)  # -294, from the point waiting: held, played at once
        self.assertEqual(len(self.playback.plays), plays + 1)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.assertAlmostEqual(self.timelines[-1]["position"], -294.0)
        self.engine.buffer(part, self.young(5), hls=True)
        self.assertEqual(len(self.playback.plays), plays + 1)  # nothing waits any more

    def test_a_point_past_what_the_part_fetches_ahead_opens_a_part(self):
        _sid, part = self.in_part(-300.0)  # VLC plays from -300: it fetches past -240
        self.live.seek_to(-255.0)  # within it, less the slack: waits
        self.assertEqual(self.engine.opened[-1][0], part)
        self.live.seek_to(-245.0)  # past it: a part anew there
        new, _url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(new, part)
        self.assertIn(part, self.engine.closed)
        self.assertEqual(kwargs["window"]["before_s"], 245.0)
        self.live._emit_timeline()
        self.assertAlmostEqual(self.timelines[-1]["position"], -245.0)

    def test_a_step_past_a_part_whose_input_ended_opens_a_part(self):
        _sid, part = self.in_part(-300.0)
        self.engine.sessionEnded.emit(part)  # its input ended (VLC still plays it)
        self.live.seek_to(-284.0)
        self.assertNotEqual(self.engine.opened[-1][0], part)
        self.assertIn(part, self.engine.closed)

    def test_a_part_breaking_off_while_a_point_waits_opens_a_part_there(self):
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-284.0)  # waits
        self.assertEqual(self.engine.opened[-1][0], part)
        self.engine.sessionFailed.emit(part, "network", "The channel did not answer.")
        new, _url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(new, part)
        self.assertEqual(kwargs["window"]["before_s"], 284.0)
        self.assertAlmostEqual(self.live._asked_point(), -284.0)  # (the new part's, on its way)

    def test_a_part_starting_well_after_the_point_asked_is_replaced_before_any_closed(self):
        # The owner's log: "Opening 1564", "Playing from 1584", "Opening 1576". Ready with no
        # segment closed, the part played from its own start, 18 s after the point asked, and
        # the next ← counted from there: a part opened at a point after the one asked.
        self.playing(86400.0)
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.live.seek_to(-1564.0)
            first = self.engine.opened[-1][0]
            self.live.seek_relative(-10.0)  # on its way: -1574
            self.live.seek_relative(-10.0)  # -1584
            self.engine.buffer(first, [], hls=True, part_wall=10_000.0 - 1566.0, open_seq=0)
            self.engine.sessionReady.emit(first)  # it starts at -1566, 18 s after -1584
            self.assertIn(first, self.engine.closed)
            second = self.engine.opened[-1][0]
            self.assertNotEqual(second, first)
            self.live.seek_relative(-10.0)  # from the point asked: -1594, waiting for it
            self.assertEqual(self.engine.opened[-1][0], second)
            self.engine.buffer(second, [], hls=True, part_wall=10_000.0 - 1596.0, open_seq=0)
            self.engine.sessionReady.emit(second)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(second, 0))
        self.assertNotIn(
            self.engine.stream_url(first, 0), [play[0] for play in self.playback.plays]
        )
        backs = [opened[2]["window"]["before_s"] for opened in self.engine.opened[1:]]
        self.assertEqual(backs, [1564.0, 1584.0])  # never a point after the one asked
        text = "\n".join(logs.output)
        self.assertIn("Playing the server part from 1596 s before the buffer.", text)  # (where)

    # ---- the review of 2.15.2 ----------------------------------------------------------------
    def test_a_point_waiting_for_a_stalled_part_opens_a_part_in_time(self):  # I1
        # Its upstream stalls (or reconnects) without ending: the knob sat at the point asked
        # while VLC played out what came.
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-284.0)  # waits
        self.playback.set_state(PlaybackState.PLAYING)
        for _ in range(4 * 7):  # seven seconds: VLC plays on in what the part holds
            self.step(0.25)
        self.assertEqual(self.engine.opened[-1][0], part)
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            for _ in range(4 * 2):
                self.step(0.25)
                if self.engine.opened[-1][0] != part:
                    break
        self.assertIn("did not fetch the point asked in time", "\n".join(logs.output))
        new, _url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(new, part)
        self.assertEqual(kwargs["window"]["before_s"], 284.0)

    def test_a_point_waiting_near_what_an_evicted_part_holds_plays_from_there(self):  # I2
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-294.0)
        self.live.seek_relative(3.0)  # -291: waits for a keyframe after -294
        self.engine.buffer(part, self.young(3)[2:], hls=True)  # the first two went meanwhile
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 2))
        self.assertEqual(self.engine.opened[-1][0], part)

    def test_a_point_waiting_far_before_what_an_evicted_part_holds_opens_a_part(self):  # I2
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-284.0)  # waits
        self.engine.buffer(part, self.young(6)[5:], hls=True)  # it holds -270 on alone
        new, _url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(new, part)
        self.assertEqual(kwargs["window"]["before_s"], 284.0)

    def test_go_live_or_leaving_lets_a_waiting_point_go(self):  # M3
        _sid, part = self.in_part(-300.0, channel="k1")
        self.live.seek_to(-284.0)  # waits
        self.live.go_live()
        self.assertIsNone(self.live._part_point())
        opens = len(self.engine.opened)
        self.step(10.0)  # its deadline passes: nothing opens
        self.assertEqual(len(self.engine.opened), opens)
        self.live.seek_to(-300.0)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, self.young(2), hls=True, part_wall=10_000.0 - 300.0)
        self.engine.sessionReady.emit(part)
        self.live.seek_to(-284.0)  # waits again
        self.live.park()  # the channel is left
        self.assertIn(part, self.engine.closed)
        self.assertIsNone(self.live._part_ahead)

    def test_a_part_breaking_off_opens_a_part_whatever_its_states_end_says(self):  # I3
        _sid, part = self.in_part(-300.0)
        self.live.seek_to(-284.0)  # waits
        self.engine._snapshots[part]["end"] = 18.0  # a segment it never closed counted
        self.engine.sessionFailed.emit(part, "network", "The channel did not answer.")
        new, _url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(new, part)
        self.assertEqual(kwargs["window"]["before_s"], 284.0)

    def test_a_part_starting_late_for_the_point_it_was_opened_for_plays_from_its_first(self):
        # M1: replaced at the same point, it would come back the same, again and again.
        self.playing(86400.0)
        self.live.seek_to(-300.0)
        first = self.engine.opened[-1][0]
        self.engine.buffer(first, [], hls=True, part_wall=10_000.0 - 285.0, open_seq=0)
        self.engine.sessionReady.emit(first)  # it starts at -285, 15 s after the point
        self.assertEqual(len(self.engine.opened), 2)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(first, 0))
        self.live.seek_to(-400.0)  # a part anew there, and a step back while on its way
        second = self.engine.opened[-1][0]
        self.live.seek_relative(-10.0)  # -410
        self.engine.buffer(second, [], hls=True, part_wall=10_000.0 - 385.0, open_seq=0)
        self.engine.sessionReady.emit(second)  # it starts 25 s after -410: replaced, once
        third = self.engine.opened[-1][0]
        self.assertNotIn(third, (first, second))
        self.engine.buffer(third, [], hls=True, part_wall=10_000.0 - 385.0, open_seq=0)
        self.engine.sessionReady.emit(third)  # as late again: played from its first
        self.assertEqual(len(self.engine.opened), 4)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(third, 0))


class ArchivePartTests(LiveSessionCase):
    """2.7: a provider archive past the buffer plays through it: a server part of the
    archive's address, placed by its time of day, hopping into the buffer by time of day."""

    playing = ServerWindowTests.playing
    SPANS = ServerWindowTests.SPANS

    def archive(self, moment, *, one_stream=None):
        """A raw TS buffer of 600 s from 10,000 (Unix seconds; now 10,600) and its provider's
        archive from `moment`, whose addresses begin at the whole minute."""
        sid = self.playing(None, hls=False, one_stream=one_stream)
        self.built, self.fallbacks = [], []

        def build(wall):
            self.built.append(wall)
            begins = wall - wall % 60
            return f"http://archive.test/{int(begins)}.ts", begins

        self.assertTrue(self.live.play_archive(moment, build, self.fallbacks.append))
        return sid

    def test_an_archive_part_ends_at_the_buffers_time_of_day(self):
        sid = self.archive(9_100.0)
        part, url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(part, sid)
        self.assertEqual(url, "http://archive.test/9060.ts")
        self.assertEqual(kwargs["window"], {"until_s": 940.0, "ahead_s": 60.0})  # (2.15 too)
        self.assertEqual(self.built, [9_100.0])
        own = [Span(n, 30.0 * n, 30.0 * n + 30.0, False) for n in range(3)]
        self.engine.buffer(part, own)
        self.engine.sessionReady.emit(part)
        # Placed by its start, 9,060: its second 0 is the live timeline's -940.
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.assertAlmostEqual(self.live.position(), -910.0)
        self.assertTrue(self.live.in_server_part())
        self.live._emit_timeline()
        self.assertTrue(self.timelines[-1]["archive_part"])
        self.assertNotIn("server_start", self.timelines[-1])  # (no window of its own)

    def test_an_archive_part_past_the_channels_window_says_where_the_window_begins(self):
        # 2.16: the seek bar's card reads "from the channel's server" over the channel's own
        # window and "from the provider's archive" before it: the state says where it begins.
        self.playing(1_800.0)  # its server keeps 1,800 s: 1,200 s past the 600 s buffer
        self.assertEqual(self.live.server_window(), 1_200.0)

        def build(wall):
            begins = wall - wall % 60
            return f"http://archive.test/{int(begins)}.ts", begins

        self.assertTrue(self.live.play_archive(8_000.0, build, lambda _kind: True))
        self.live._emit_timeline()
        state = self.timelines[-1]
        self.assertTrue(state["archive_part"])
        self.assertEqual(state["server_start"], -1_200.0)
        self.assertLess(state["window_start"], -1_200.0)  # (the archive's reach, beyond it)

    def test_the_archive_hops_into_the_buffer_by_time_of_day(self):
        sid = self.archive(9_990.0)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, [Span(0, 0.0, 30.0, False), Span(1, 30.0, 45.0, False)])
        self.engine.sessionReady.emit(part)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))  # at -10
        self.playback.set_state(PlaybackState.PLAYING)
        for _ in range(4 * 15):
            self.clock.now += 0.25
            self.playback.ms += 250
            self.live._tick()
            if not self.live.in_server_part():
                break
        self.assertFalse(self.live.in_server_part())
        self.assertIn(part, self.engine.closed)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 0))

    def test_an_archive_part_that_does_not_open_falls_back(self):
        # Not TS or HLS (or refused, or no data): catch-up plays the address as before.
        self.archive(9_100.0)
        part = self.engine.opened[-1][0]
        self.engine.sessionFailed.emit(part, "unsupported", "Not a stream.")
        self.assertEqual(self.fallbacks, ["unsupported"])
        self.assertIn(part, self.engine.closed)
        self.assertFalse(self.live.in_server_part())

    def test_an_archive_part_ending_early_goes_on_with_the_next_address(self):
        # Its address covered two minutes (or its connection broke): the next one opens at
        # its end, not a jump to the buffer.
        self.archive(9_000.0)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, [Span(0, 0.0, 60.0, False), Span(1, 60.0, 120.0, False)])
        self.engine.sessionReady.emit(part)
        self.engine.sessionEnded.emit(part)
        self.playback.ended.emit()  # VLC read it to its end
        self.assertEqual(self.built, [9_000.0, 9_120.0])
        self.assertIn(part, self.engine.closed)
        nxt, url, kwargs = self.engine.opened[-1]
        self.assertEqual(url, "http://archive.test/9120.ts")
        self.assertEqual(kwargs["window"]["until_s"], 880.0)
        self.assertTrue(self.live.in_server_part())

    def test_ai_captions_read_each_archive_part_not_while_the_next_is_on_its_way(self):
        self.archive(9_000.0)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, [Span(0, 0.0, 60.0, False), Span(1, 60.0, 120.0, False)])
        self.engine.sessionReady.emit(part)
        side = self.engine.stream_url(part, 0, side=True)
        self.assertEqual(self.live.caption_source(), (side, 0, -1_000.0))  # placed at 9,000
        self.engine.sessionEnded.emit(part)
        self.playback.ended.emit()  # the next address opens
        self.assertTrue(self.live.in_server_part())
        self.assertIsNone(self.live.caption_source())  # ("Not available" for that moment)
        nxt = self.engine.opened[-1][0]
        self.engine.buffer(nxt, [Span(0, 0.0, 60.0, False)])
        self.engine.sessionReady.emit(nxt)
        self.assertEqual(
            self.live.caption_source(), (self.engine.stream_url(nxt, 0, side=True), 0, -880.0)
        )

    def test_a_seek_past_an_archive_part_builds_its_address(self):
        self.archive(9_100.0)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, [Span(n, 30.0 * n, 30.0 * n + 30.0, False) for n in range(3)])
        self.engine.sessionReady.emit(part)
        self.live.seek_to(-1_500.0)  # 8,500: before what the part holds
        self.assertEqual(self.built[-1], 8_500.0)
        self.assertIn(part, self.engine.closed)
        self.assertEqual(self.engine.opened[-1][1], "http://archive.test/8460.ts")
        self.assertEqual(self.engine.opened[-1][2]["window"]["until_s"], 1_540.0)

    def test_a_moment_within_the_buffer_is_not_an_archives(self):
        self.playing(None, hls=False)
        self.assertFalse(self.live.play_archive(10_100.0, lambda wall: None, lambda kind: None))
        self.assertEqual(len(self.engine.opened), 1)

    def test_a_one_stream_provider_parks_live_for_the_archive(self):
        sid = self.archive(9_100.0, one_stream=True)
        self.assertEqual(self.engine.parks, [sid])
        self.assertEqual(len(self.engine.opened), 1)  # the archive waits for the park
        self.engine.sessionParked.emit(sid)
        self.assertEqual(self.engine.opened[-1][1], "http://archive.test/9060.ts")


class SiteRecordingTests(LiveSessionCase):
    """2.15 (the owner: "a fluid back and forth"): a Kick or Twitch channel's site keeps the
    running broadcast's recording: the bar runs from the broadcast's start through it and the
    buffer to live; a rewind past the buffer plays it, placed by its pieces' dates on the
    buffer's own; playing forward goes on into the buffer as one stream (nothing reopens)."""

    SPANS = [Span(n, 2.0 * n, 2.0 * n + 2.0, False, media_seq=500 + n) for n in range(100)]
    URL = "https://rec.test/abc/1080p60/playlist.m3u8"

    def playing(self, *, dated=True, spans=None, disk=False, max_bytes=128 * MiB, size=0):
        """A dated 200 s buffer (2 s pieces from media sequence 500) whose second 0 is dated
        10,000 (Unix seconds; now 10,200), and its site's recording from 6,400 on; `size`: the
        bytes the buffer holds."""
        self.live._wall = lambda: 10_200.0
        sid = self.start(disk=disk, max_bytes=max_bytes)
        self.engine.buffer(
            sid,
            spans or self.SPANS,
            hls=True,
            window=28.0,
            parts=[[0, 0.0, 10_000.0]],
            dates=[[0.0, 10_000.0]],
        )
        self.engine._snapshots[sid]["bytes"] = size
        self.engine.sessionReady.emit(sid)
        self.live.set_site_recording(RecordingRoute(self.URL, 6_400.0, dated=dated, steps=True))
        return sid

    def in_recording(self, at, own, **placed):
        """A seek to `at` opened the recording: its own spans `own`, placed by `placed`."""
        self.live.seek_to(at)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, own, hls=True, **placed)
        self.engine.sessionReady.emit(part)
        return part

    def test_the_bar_covers_the_whole_broadcast(self):
        self.playing()
        self.assertEqual(self.live.server_window(), 3_600.0)
        self.live._emit_timeline()
        state = self.timelines[-1]
        self.assertEqual((state["start"], state["window_start"]), (-3_600.0, -3_600.0))
        self.assertEqual(state["buffer_start"], 0.0)
        self.assertNotIn("archive_part", state)

    def test_a_rewind_opens_the_recording_from_its_moment_to_the_buffers_start(self):
        sid = self.playing(disk=True)
        self.live.seek_to(-1_800.0)
        part, url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(part, sid)
        self.assertEqual(url, self.URL)
        self.assertEqual(
            kwargs["window"],
            {
                "from_s": 1_800.0,
                "stop_s": 3_600.0,
                "stop_date": 10_000.0,
                "late_s": 70.0,
                "grows": True,
                "ahead_s": 180.0,  # 2.15: for AI captions (`RECORDING_AHEAD_S`) ...
                "stop_ahead_s": 60.0,  # ... and a minute from its stop on, as before
                "reload_s": 30.0,
            },
        )

    def test_it_is_placed_by_its_first_pieces_date(self):
        self.playing()
        own = [Span(n, 10.0 * n, 10.0 * n + 10.0, False, media_seq=n) for n in range(3)]
        part = self.in_recording(-1_800.0, own, part_date=8_195.0, part_start=1_795.0)
        # Its piece holding 8,200 (the moment asked) plays, from -1,805 on the bar.
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 0))
        self.assertAlmostEqual(self.live.position(), -1_805.0)
        self.assertTrue(self.live.in_server_part())

    def test_an_undated_one_is_placed_by_its_start_and_what_comes_before(self):
        self.playing(dated=False)
        own = [Span(0, 0.0, 10.0, False, media_seq=0), Span(1, 10.0, 20.0, False, media_seq=1)]
        part = self.in_recording(-1_800.0, own, part_start=1_790.0)
        # 6,400 + 1,790 = 8,190: its second 0 is the bar's -1,810; -1,800 is its second piece's.
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.assertAlmostEqual(self.live.position(), -1_800.0)

    def advance(self, seconds, step=0.25):
        for _ in range(round(seconds / step)):
            self.clock.now += step
            self.playback.ms += round(step * 1000)
            self.live._tick()

    def test_playing_forward_goes_on_into_the_buffer_as_one_stream(self):
        sid = self.playing()
        own = [Span(0, 0.0, 10.0, False, media_seq=359), Span(1, 10.0, 20.0, False, media_seq=360)]
        part = self.in_recording(-15.0, own, part_date=9_980.0, part_start=3_580.0)
        self.engine.sessionEnded.emit(part)  # its input reached its stop: the buffer's start
        self.assertEqual(self.engine.joins, [(part, sid, 0)])  # the buffer's second 0
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 0))
        self.playback.set_state(PlaybackState.PLAYING)
        plays = len(self.playback.plays)
        positions = []
        for _ in range(4):
            self.advance(6.0)
            positions.append(self.live.position())
        self.assertEqual(len(self.playback.plays), plays)  # nothing reopened at the join
        self.assertEqual(positions, sorted(positions))  # never back
        self.assertFalse(self.live.in_server_part())  # in the buffer now
        self.assertGreater(positions[-1], 0.0)
        self.assertNotIn(part, self.engine.closed)  # kept: a seek back plays it again
        opens = len(self.engine.opened)
        self.live.seek_to(-8.0)  # back across the join
        self.assertEqual(len(self.engine.opened), opens)  # locally, from what it brought
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.assertTrue(self.live.in_server_part())

    def test_a_recording_is_fetched_further_ahead_for_ai_captions(self):
        # 2.15, the owner: "just fetch further ... so we can get subs". Past what the captions
        # read ahead (60 s of media past the picture) and their lead at 3x with translation
        # (3 x (LEAD_S 10 s + 7 s)); from its stop on a minute, as before: less than its join's
        # room in the buffer. (A provider's window and archive keep a minute: their tests.)
        self.playing(max_bytes=512 * MiB)
        self.live.seek_to(-1_800.0)
        window = self.engine.opened[-1][2]["window"]
        self.assertEqual((window["ahead_s"], window["stop_ahead_s"]), (180.0, 60.0))
        self.assertGreater(window["ahead_s"], 60.0 + 3 * (10.0 + 7.0))
        self.assertLess(window["stop_ahead_s"], window["late_s"])
        self.assertEqual(len(self.engine.opened), 2)  # the buffer's and the part's, no other

    def test_in_memory_a_recordings_reach_ahead_fits_its_ring(self):
        # Review: what a part holds ahead is never evicted, and 180 s at 6 Mbit/s or more is
        # over 60 % of a 128 MiB ring: nothing behind the picture would stay. Scaled to the
        # buffer's own bitrate (else 8 Mbit/s), never under a minute; on disk all of it.
        six = 200 * 750_000  # the 200 s buffer at 6 Mbit/s
        for disk, ring, size, ahead in (
            (False, 128 * MiB, six, 0.6 * 128 * MiB / 750_000),  # 107 s
            (False, 512 * MiB, six, 180.0),
            (False, 128 * MiB, 0, 0.6 * 128 * MiB / 1_000_000),  # not measured: 80 s
            (False, 128 * MiB, 5 * six, 60.0),  # 30 Mbit/s: a minute still
            (True, 128 * MiB, six, 180.0),
        ):
            with self.subTest(disk=disk, ring=ring, size=size):
                self.live = self.make()
                self.playing(disk=disk, max_bytes=ring, size=size)
                self.live.seek_to(-1_800.0)
                window = self.engine.opened[-1][2]["window"]
                self.assertAlmostEqual(window["ahead_s"], ahead, places=3)
                self.assertEqual(window["stop_ahead_s"], 60.0)

    def test_ai_captions_read_the_recording_from_its_own_session_on_the_timeline(self):
        # 2.15, the owner: "why i cannot use subs in kick streams?" ("Not available" there)
        sid = self.playing()
        self.live.seek_to(-1_800.0)
        part = self.engine.opened[-1][0]
        self.assertIn(f"/{sid}/side/", self.live.caption_source()[0])  # VLC plays there yet
        own = [Span(n, 10.0 * n, 10.0 * n + 10.0, False, media_seq=n) for n in range(3)]
        self.engine.buffer(part, own, hls=True, part_date=8_195.0, part_start=1_795.0)
        self.engine.sessionReady.emit(part)
        side = lambda seq: self.engine.stream_url(part, seq, side=True)  # noqa: E731
        self.assertEqual(self.live.caption_source(), (side(0), 0, -1_805.0))
        self.playback.set_state(PlaybackState.PLAYING)
        self.advance(21.0)  # at -1,784: its third piece; read from the one before
        self.assertEqual(self.live.caption_source(), (side(1), 1, -1_795.0))
        self.assertEqual(self.live.caption_source(-1_790.0), (side(2), 2, -1_785.0))  # `after`
        self.assertIsNone(self.live.caption_end())  # it fetches on

    def test_ai_captions_go_on_from_the_recording_into_the_buffer(self):
        sid = self.playing()
        own = [Span(0, 0.0, 10.0, False, media_seq=359), Span(1, 10.0, 20.0, False, media_seq=360)]
        part = self.in_recording(-15.0, own, part_date=9_980.0, part_start=3_580.0)
        self.engine.sessionEnded.emit(part)  # its stream joins the buffer's second 0
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertEqual(self.live.caption_source()[0], self.engine.stream_url(part, 0, side=True))
        self.assertEqual(self.live.caption_end(), 0.0)  # its side stream ends there
        self.advance(24.0)  # from -20 (its first piece), past the join at 0
        self.assertFalse(self.live.in_server_part())
        url, _seq, start = self.live.caption_source()
        self.assertIn(f"/{sid}/side/", url)  # the buffer's, as the part stays kept
        self.assertTrue(start <= self.live.position() < start + 4.0)
        self.assertIsNone(self.live.caption_end())

    def test_ai_captions_turned_on_in_the_recording_hold_nothing(self):
        # Their floor holds the picture `LEAD_S` behind live: one far behind already plays on.
        self.playing()
        own = [Span(n, 10.0 * n, 10.0 * n + 10.0, False, media_seq=n) for n in range(3)]
        self.in_recording(-1_800.0, own, part_date=8_195.0, part_start=1_795.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.advance(1.0)
        plays, before = len(self.playback.plays), self.live.position()
        self.live.set_caption_floor(10.0)
        self.advance(2.0)
        self.assertFalse(self.live.caption_waiting())
        self.assertNotIn(True, self.playback.holds)
        self.assertEqual(len(self.playback.plays), plays)  # nothing moved it
        self.assertAlmostEqual(self.live.position(), before + 2.0, delta=0.3)
        self.assertTrue(self.live.in_server_part())

    def chosen(self):
        """VLC's rate, the bar's and stay-live's mode."""
        self.live._emit_timeline()
        return self.playback.rates[-1], self.timelines[-1]["rate"], self.timelines[-1]["mode"]

    def test_a_chosen_speed_holds_in_the_recording(self):
        # 2.15, the owner: "when i seek back, i realize my speed resets to 1x". It holds until
        # the viewer changes it, Go live, or the picture reaches live.
        self.playing()
        own = [Span(n, 10.0 * n, 10.0 * n + 10.0, False, media_seq=n) for n in range(6)]
        self.in_recording(-1_800.0, own, part_date=8_195.0, part_start=1_795.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.advance(1.0)
        self.live.set_speed(1.5)
        held = (1.5, 1.5, "catching_up")
        self.advance(60.0)  # to what the part fetched (-1,745): VLC waits there for more
        self.playback.set_state(PlaybackState.BUFFERING)
        for _ in range(20):
            self.clock.now += 0.25
            self.live._tick()
        self.assertEqual(self.chosen(), held)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()  # a pause and play
        self.advance(2.0)
        self.live.toggle_pause()
        self.advance(1.0)
        self.assertEqual(self.chosen(), held)
        self.live.seek_to(-2_400.0)  # back past it: another part opens ...
        self.advance(2.0)
        self.assertEqual(self.chosen(), held)
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, own, hls=True, part_date=7_595.0, part_start=1_195.0)
        self.engine.sessionReady.emit(part)  # ... and plays
        self.playback.set_state(PlaybackState.PLAYING)
        self.advance(1.0)
        self.assertAlmostEqual(self.live.position(), -2_404.0, delta=0.5)
        self.assertEqual(self.chosen(), held)
        self.live.seek_to(50.0)  # into the buffer
        self.playback.set_state(PlaybackState.PLAYING)
        self.advance(1.0)
        self.assertFalse(self.live.in_server_part())
        self.assertEqual(self.chosen(), held)

    def test_a_chosen_speed_holds_across_the_join(self):
        self.playing()
        own = [Span(0, 0.0, 10.0, False, media_seq=359), Span(1, 10.0, 20.0, False, media_seq=360)]
        part = self.in_recording(-15.0, own, part_date=9_980.0, part_start=3_580.0)
        self.engine.sessionEnded.emit(part)
        self.playback.set_state(PlaybackState.PLAYING)
        self.advance(1.0)
        self.live.set_speed(1.5)
        self.advance(24.0)
        self.assertFalse(self.live.in_server_part())
        self.assertEqual(self.chosen(), (1.5, 1.5, "catching_up"))

    def test_a_chosen_speed_holds_while_a_seek_replaces_the_recordings_part(self):
        # The owner's log (2026-11-26 22:32:59): at 1.5x in the recording, a seek outside the
        # part (still before the buffer) opens another; 1.8 s later "VLC's rate is now 1x",
        # before it played. A click on the bar and a step back take this path alike.
        transport = Transport(None, idle_ms=3000)
        self.addCleanup(transport.deleteLater)
        for name, seek in (
            ("a click on the bar", lambda: self.live.seek_to(-1_880.0)),
            ("a step back", lambda: self.live.seek_relative(-30.0)),
        ):
            with self.subTest(name):
                self.live = self.make()
                self.timelines.clear()
                self.playing()
                own = [Span(n, 2.0 * n, 2.0 * n + 2.0, False, media_seq=n) for n in range(60)]
                old = self.in_recording(-1_800.0, own, part_date=8_195.0, part_start=1_795.0)
                self.playback.set_state(PlaybackState.PLAYING)
                self.advance(1.0)
                self.live.set_speed(1.5)
                self.live.set_caption_floor(10.0)  # (AI captions were on)
                self.advance(5.0)
                shown = len(self.timelines)
                seek()
                new = self.engine.opened[-1][0]
                self.assertNotEqual(new, old)  # replaced, not a seek inside it
                self.engine.answer()  # the old part's connection closed
                self.advance(2.0)  # on its way
                self.assertTrue(self.live.in_server_part())
                self.assertIsNone(self.live.caption_source())
                self.engine.buffer(new, own, hls=True, part_date=8_110.0, part_start=1_710.0)
                self.engine.sessionReady.emit(new)  # it plays
                self.playback.set_state(PlaybackState.PLAYING)
                self.advance(2.0)
                self.assertIn(f"/{new}/stream/", self.playback.plays[-1][0])
                self.assertEqual(self.chosen(), (1.5, 1.5, "catching_up"))
                self.assertNotIn(1.0, self.playback.rates)
                for state in self.timelines[shown:]:  # the chip: 1.5x throughout
                    transport.update_timeline(state, [])
                    self.assertEqual(transport._speed, 1.5)

    def test_where_no_buffer_segment_begins_there_vlc_opens_the_buffer_at_its_end(self):
        spans = [Span(n, 6.0 * n, 6.0 * n + 6.0, False, media_seq=500 + n) for n in range(30)]
        sid = self.playing(spans=spans)
        own = [Span(0, 0.0, 10.0, False, media_seq=359), Span(1, 10.0, 23.0, False, media_seq=360)]
        part = self.in_recording(-15.0, own, part_date=9_980.0, part_start=3_580.0)
        self.engine.sessionEnded.emit(part)  # it ends at 3.0: no buffer segment begins there
        self.assertEqual(self.engine.joins, [(part, "", -1)])  # (its stream ends there at once)
        self.playback.set_state(PlaybackState.PLAYING)
        self.playback.ended.emit()  # VLC read it to its end
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 0))
        self.assertFalse(self.live.in_server_part())

    def test_where_the_recording_does_not_reach_yet_is_a_hole_that_fills_as_it_grows(self):
        # Right after a tune its listing may end short of the buffer's start: the bar shows
        # that stretch as not there yet; a part's reload that lists more fills it.
        self.playing()
        self.live.set_site_recording(
            RecordingRoute(self.URL, 6_400.0, dated=True, steps=True, until=9_985.0)
        )
        self.live._emit_timeline()
        self.assertEqual(self.timelines[-1]["window_end"], -15.0)
        own = [Span(0, 0.0, 10.0, False, media_seq=0)]
        part = self.in_recording(-1_800.0, own, part_date=8_195.0)
        snapshot = dict(self.engine.snapshot(part), listed_s=3_600.0)  # it reaches the buffer
        self.engine._snapshots[part] = snapshot
        self.engine.sessionUpdated.emit(part, snapshot)
        self.live._emit_timeline()
        self.assertNotIn("window_end", self.timelines[-1])

    def test_a_seek_into_where_it_does_not_reach_yet_lands_where_something_is(self):
        # Live 2026-11-25: a rewind right after the tune asked for a moment the recording did
        # not list yet; its part waited for the listing to grow, half a minute, nothing playing.
        sid = self.playing()
        self.live.set_site_recording(
            RecordingRoute(self.URL, 6_400.0, dated=True, steps=True, until=9_985.0)
        )
        self.live.seek_to(-8.0)  # back from live, into the hole: just inside the recording
        part, url, kwargs = self.engine.opened[-1]
        self.assertEqual(url, self.URL)
        self.assertEqual(kwargs["window"]["from_s"], 3_583.0)  # 9,983: two seconds before its end
        own = [Span(0, 0.0, 10.0, False, media_seq=357), Span(1, 10.0, 20.0, False, media_seq=358)]
        self.engine.buffer(part, own, hls=True, part_date=9_965.0)
        self.engine.sessionReady.emit(part)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.live.seek_to(-6.0)  # on from there, into the hole: the buffer's start
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 0))
        self.assertFalse(self.live.in_server_part())

    def test_a_part_that_ended_before_its_last_segments_came_waits_for_them(self):
        # Live 2026-11-25: its end came before the state with its last segments, and it played
        # from its first, 25 s before the point asked.
        self.playing()
        self.live.seek_to(-6.0)
        part = self.engine.opened[-1][0]
        first = [Span(0, 0.0, 10.0, False, media_seq=357)]
        self.engine.buffer(part, first, hls=True, part_date=9_970.0, end=40.0)
        self.engine._snapshots[part]["end"] = 40.0  # its helper fetched 40 s already
        self.engine.sessionReady.emit(part)
        self.engine.sessionEnded.emit(part)
        plays = len(self.playback.plays)
        self.live._play_part()
        self.assertEqual(len(self.playback.plays), plays)  # never from its first: it waits
        whole = [Span(n, 10.0 * n, 10.0 * n + 10.0, False, media_seq=357 + n) for n in range(4)]
        self.engine.buffer(part, whole, hls=True, part_date=9_970.0)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 2))  # -10 on

    def test_a_join_not_flush_with_a_segment_moves_the_position_to_its_picture(self):
        # Live, Twitch 2026-11-25: the buffer's segment it joined began 0.82 s from where the
        # recording ended; the stream's clock runs on from the part's end, its picture at that
        # segment's start: the position follows the picture.
        sid = self.playing()
        own = [Span(0, 0.0, 10.0, False, media_seq=359), Span(1, 10.0, 20.6, False, media_seq=360)]
        part = self.in_recording(-15.0, own, part_date=9_980.0)
        self.engine.sessionEnded.emit(part)  # it ends at 0.6: the segment at 0.0 is joined
        self.assertEqual(self.engine.joins, [(part, sid, 0)])
        self.playback.set_state(PlaybackState.PLAYING)
        self.advance(24.0)  # from -20 (its piece), past its end at 0.6
        self.assertFalse(self.live.in_server_part())
        self.assertAlmostEqual(self.live.position(), 3.4, delta=0.01)  # -20 + 24, less 0.6

    def test_what_the_recording_reaches_grows_with_the_clock(self):
        # It is known as the site answered, then grows: a minute (Kick's longest step) after,
        # the stretch it did not reach is there.
        self.playing()
        self.live.set_site_recording(
            RecordingRoute(self.URL, 6_400.0, dated=True, steps=True, until=9_985.0)
        )
        self.live._emit_timeline()
        self.assertIn("window_end", self.timelines[-1])
        self.live._wall = lambda: 10_200.0 + 130.0
        self.live._emit_timeline()
        self.assertNotIn("window_end", self.timelines[-1])
        self.live.seek_to(-5.0)
        self.assertEqual(self.engine.opened[-1][2]["window"]["from_s"], 3_595.0)

    def test_a_join_is_asked_again_as_the_buffer_grows_to_where_the_recording_ends(self):
        # Live, Twitch 2026-11-25: its last piece ended 9 s past the buffer's start 2 s after
        # the tune, where the buffer held nothing yet: no join was asked, and VLC stood 6 s.
        sid = self.playing(spans=self.SPANS[:4])  # 8 s buffered
        own = [Span(0, 0.0, 10.0, False, media_seq=359), Span(1, 10.0, 30.0, False, media_seq=360)]
        part = self.in_recording(-15.0, own, part_date=9_980.0)
        self.engine.sessionEnded.emit(part)  # it ends at 10.0: the buffer reaches 8.0
        self.assertEqual(self.engine.joins, [])
        self.engine.buffer(sid, self.SPANS[:10], hls=True, dates=[[0.0, 10_000.0]])
        self.live._tick()
        self.assertEqual(self.engine.joins, [(part, sid, 5)])  # its segment at 10.0, once there

    def test_a_recording_parts_stop_follows_the_buffers_start_as_it_evicts(self):
        # Review (2026-11-25): a rewind an hour back played on while the buffer evicted; the
        # part reached its old stop, where the buffer no longer had a segment: a reopen.
        sid = self.playing()
        self.live.seek_to(-1_800.0)
        part = self.engine.opened[-1][0]
        self.live._tick()
        self.assertEqual(self.engine.stops, [])  # the buffer's start has not moved
        self.engine.buffer(sid, self.SPANS[10:], hls=True, dates=[[0.0, 10_000.0]])
        self.live._tick()
        self.assertEqual(self.engine.stops, [(part, 10_020.0, 3_620.0)])
        self.live._tick()
        self.assertEqual(len(self.engine.stops), 1)  # once per move

    def test_the_join_follows_the_timestamps_when_both_run_on_one_line(self):
        # Brief 2, 7: Twitch placed by its start (to the second) joined 0.82 s off; where the
        # recording's and the buffer's timestamps run on one line, the picture that follows.
        spans = [
            Span(
                n,
                2.0 * n,
                2.0 * n + 2.0,
                False,
                media_seq=500 + n,
                first_pts=9_000_000 + n * 180_000,
            )
            for n in range(100)
        ]
        sid = self.playing(spans=spans)
        own = [
            Span(0, 0.0, 10.0, False, media_seq=359, first_pts=7_299_000),
            Span(1, 10.0, 20.9, False, media_seq=360, first_pts=8_199_000),
        ]
        part = self.in_recording(-15.0, own, part_date=9_980.0)
        self.engine.sessionEnded.emit(part)  # it ends at 0.9 by its date; at 2.0 by its PTS
        self.assertEqual(self.engine.joins, [(part, sid, 1)])

    def test_the_timestamps_win_even_seconds_off_the_recordings_start(self):
        # Live, Twitch fMP4 (2026-11-25): its recording lay 4-5 s off by the video's start;
        # the nearest segment by date was joined, its timestamps 4 s on: the content skipped.
        spans = [
            Span(
                n,
                2.0 * n,
                2.0 * n + 2.0,
                False,
                media_seq=500 + n,
                first_pts=9_000_000 + n * 180_000,
            )
            for n in range(100)
        ]
        sid = self.playing(spans=spans)
        own = [
            Span(0, 0.0, 10.0, False, media_seq=359, first_pts=7_839_000),
            Span(1, 10.0, 20.9, False, media_seq=360, first_pts=8_739_000),
        ]  # it ends, by its PTS, where the buffer's segment at 8.0 begins: 7 s past its date
        part = self.in_recording(-15.0, own, part_date=9_980.0)
        self.engine.sessionEnded.emit(part)
        self.assertEqual(self.engine.joins, [(part, sid, 4)])
        # Placed by its timestamps, not its date: its position steps nowhere at the join.
        self.assertAlmostEqual(self.live._join_shift, 0.0, places=6)

    def test_a_part_placed_by_its_date_after_one_by_timestamps_drops_the_shift(self):
        # Third review: a later part placed by its date kept the earlier part's shift.
        self.playing(dated=False)
        self.live._rec_shift = -3.0  # (an earlier part's timestamps put it 3 s before)
        self.live.seek_to(-30.0)
        part = self.engine.opened[-1][0]
        own = [Span(0, 0.0, 10.0, False, media_seq=357)]  # no timestamps: by its date
        self.engine.buffer(part, own, hls=True, part_start=3_573.0)
        self.engine.sessionReady.emit(part)
        self.assertEqual(self.live._rec_shift, 0.0)
        self.assertEqual(self.engine.stops[-1], (part, 10_000.0, 3_600.0))

    def test_a_part_placed_by_its_timestamps_stops_where_they_put_the_buffers_start(self):
        # Live, Twitch fMP4 (2026-11-25): its stop, set by its dates, lay 3 s before the buffer
        # by its timestamps; it ended short of the buffer, joined nothing, and reopened.
        spans = [
            Span(
                n,
                2.0 * n,
                2.0 * n + 2.0,
                False,
                media_seq=500 + n,
                first_pts=9_000_000 + n * 180_000,
            )
            for n in range(100)
        ]
        self.playing(spans=spans, dated=False)
        self.live.seek_to(-30.0)
        part = self.engine.opened[-1][0]
        self.assertEqual(self.engine.opened[-1][2]["window"]["stop_s"], 3_600.0)
        own = [Span(0, 0.0, 10.0, False, media_seq=357, first_pts=9_000_000 - 33 * 90_000)]
        self.engine.buffer(part, own, hls=True, part_start=3_570.0)  # by its date: at -30
        self.engine.sessionReady.emit(part)
        self.assertAlmostEqual(self.live._part.offset, -33.0)  # by its timestamps: 3 s before
        self.assertEqual(self.engine.stops[-1], (part, 10_003.0, 3_603.0))

    def short_buffer_with_backfill(self):
        """8 s buffered (from media sequence 500), the live playlist listing 28 s: the site's
        recording known, its backfill (20 s, 490-499) fetched whole and joined to the buffer."""
        sid = self.playing(spans=self.SPANS[:4])
        self.engine.buffer(
            sid, self.SPANS[:4], hls=True, window=28.0, parts=[[0, 0.0, 10_000.0]],
            dates=[[0.0, 10_000.0]],
        )  # fmt: skip
        self.live.set_site_recording(RecordingRoute(self.URL, 6_400.0, dated=True, steps=True))
        backfill, url, kwargs = self.engine.opened[-1]
        self.assertEqual(url, URL)  # the channel's own playlist
        self.assertEqual(
            kwargs["window"],
            {"back_s": 28.0, "until_seq": 500, "ahead_s": 600.0, "joins": True},
        )
        own = [Span(n, 2.0 * n, 2.0 * n + 2.0, False, media_seq=490 + n) for n in range(10)]
        self.engine.buffer(backfill, own, hls=True, part_media=20.0, part_wall=9_980.0)
        self.engine.sessionEnded.emit(backfill)
        self.assertEqual(self.engine.joins, [(backfill, sid, 0)])
        return sid, backfill

    def test_right_after_a_tune_the_recording_joins_the_backfill_which_joins_the_buffer(self):
        # Brief 2, 8: what the channel still listed before the buffer is fetched at once in
        # the background; a rewind's recording ends where it begins and joins it, then on into
        # the buffer: one stream, nothing opened at either join.
        sid, backfill = self.short_buffer_with_backfill()
        self.live.seek_to(-45.0)
        part, url, kwargs = self.engine.opened[-1]
        self.assertEqual((url, kwargs["window"]["stop_date"]), (self.URL, 9_980.0))
        own = [Span(n, 10.0 * n, 10.0 * n + 10.0, False, media_seq=354 + n) for n in range(3)]
        self.engine.buffer(part, own, hls=True, part_date=9_950.0)
        self.engine.sessionReady.emit(part)
        self.engine.sessionEnded.emit(part)  # it ends at -20: where the backfill begins
        self.assertIn((part, backfill, 0), self.engine.joins)
        self.playback.set_state(PlaybackState.PLAYING)
        plays = len(self.playback.plays)
        self.advance(16.0)  # -50 + 16: into the backfill
        self.assertTrue(self.live.in_server_part())
        self.assertAlmostEqual(self.live.position(), -34.0, delta=0.01)
        self.advance(20.0)  # past -20, the recording's end
        self.assertTrue(self.live.in_server_part())  # in the backfill now
        self.advance(20.0)  # past 0, the buffer's start
        self.assertFalse(self.live.in_server_part())
        self.assertEqual(len(self.playback.plays), plays)  # nothing opened at either join
        self.assertIn(part, self.engine.closed)  # the recording's part went; the backfill stays
        self.assertNotIn(backfill, self.engine.closed)
        self.live.seek_to(-10.0)  # back into the backfill: from it
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(backfill, 5))

    def test_the_backfill_opens_once_the_buffers_first_piece_is_known(self):
        # Live 2026-11-25: the site's recording came before the buffer's first piece closed,
        # and no backfill was fetched.
        self.live._wall = lambda: 10_200.0
        sid = self.start()
        self.engine.buffer(sid, [], hls=True, window=28.0, end=0.0, open_seq=0)
        self.engine.sessionReady.emit(sid)
        self.live._phase = live_session._Phase.PIPELINE  # (it plays: its first piece opens)
        opened = len(self.engine.opened)
        self.live.set_site_recording(RecordingRoute(self.URL, 6_400.0, dated=True, steps=True))
        self.assertEqual(len(self.engine.opened), opened)  # nothing to fetch back from yet
        self.engine.buffer(sid, self.SPANS[:2], hls=True, window=28.0, dates=[[0.0, 10_000.0]])
        self.assertEqual(self.engine.opened[-1][2]["window"]["until_seq"], 500)

    def test_the_backfill_goes_once_the_buffer_lets_go_of_where_it_joins(self):
        # Second review: the buffer evicted the piece the backfill joins; a recording part
        # still stopped where the backfill began, joined it, and ran into nothing.
        sid, backfill = self.short_buffer_with_backfill()
        self.assertEqual(self.live._join_target(), -20.0)
        self.engine.buffer(sid, self.SPANS[1:6], hls=True, window=28.0, dates=[[0.0, 10_000.0]])
        self.assertIn(backfill, self.engine.closed)
        self.assertEqual(self.live._join_target(), 2.0)  # the buffer's start again
        self.live.seek_to(-30.0)
        self.assertEqual(self.engine.opened[-1][2]["window"]["stop_date"], 10_002.0)
        self.live._emit_timeline()
        self.assertEqual(self.timelines[-1]["buffer_start"], 2.0)

    def test_a_join_whose_segment_was_let_go_of_joins_the_buffers_start(self):
        # Second review: a pause longer than the part reads into the buffer; the segment its
        # stream joins was evicted: it joins the buffer's first segment instead (no stop).
        sid = self.playing()
        own = [Span(0, 0.0, 10.0, False, media_seq=359), Span(1, 10.0, 20.0, False, media_seq=360)]
        part = self.in_recording(-15.0, own, part_date=9_980.0)
        self.engine.sessionEnded.emit(part)
        self.assertEqual(self.engine.joins, [(part, sid, 0)])
        self.engine.buffer(sid, self.SPANS[3:], hls=True, dates=[[0.0, 10_000.0]])  # evicted
        self.live._tick()
        # (a couple of segments past the first: the next to go would be asked again soon)
        self.assertEqual(self.engine.joins[-1], (part, sid, 5))
        self.assertAlmostEqual(self.live._join_shift, 10.0)
        self.engine.buffer(sid, self.SPANS[4:], hls=True, dates=[[0.0, 10_000.0]])
        self.live._tick()
        self.assertEqual(len(self.engine.joins), 2)  # its segment is still there: not again
        self.live._tick()
        self.assertEqual(len(self.engine.joins), 2)  # once

    def test_at_where_the_recording_does_not_reach_yet_play_waits_and_goes_on(self):
        # Brief 2, 8: at 1x and at 2x, play into the stretch the recording does not list yet
        # waits there (buffering), never jumps and never reopens; it goes on as it grows.
        for rate in (1.0, 2.0):
            with self.subTest(rate=rate):
                self.live = self.make()
                self.playing()
                self.live.seek_to(-30.0)
                part = self.engine.opened[-1][0]
                own = [
                    Span(0, 0.0, 10.0, False, media_seq=357),
                    Span(1, 10.0, 20.0, False, media_seq=358),
                ]
                self.engine.buffer(part, own, hls=True, part_date=9_965.0)  # it lists to -15
                self.engine.sessionReady.emit(part)
                self.playback.set_state(PlaybackState.PLAYING)
                if rate != 1.0:
                    self.live.set_speed(rate)
                self.advance(19.0 / rate)  # to -16, near its listing's end
                plays, opens = len(self.playback.plays), len(self.engine.opened)
                for _ in range(120):  # 30 s there: VLC waits, its time standing
                    self.clock.now += 0.25
                    self.live._tick()
                self.assertEqual(
                    (len(self.playback.plays), len(self.engine.opened)), (plays, opens)
                )
                self.assertTrue(self.live.in_server_part())
                self.assertEqual(self.live._rate, rate)
                more = own + [Span(2, 20.0, 30.0, False, media_seq=359)]
                self.engine.buffer(part, more, hls=True, part_date=9_965.0)  # it grew
                before = self.live.position()
                self.advance(2.0)
                self.assertGreater(self.live.position(), before)

    def test_go_live_leaves_the_recording_and_a_new_tune_forgets_it(self):
        sid = self.playing()
        own = [Span(0, 0.0, 10.0, False, media_seq=0)]
        part = self.in_recording(-1_800.0, own, part_date=8_195.0)
        self.live.go_live()
        self.assertIn(part, self.engine.closed)
        self.assertFalse(self.live.in_server_part())
        self.assertEqual(self.live.server_window(), 3_600.0)  # it stands: the bar still reaches
        self.engine.answer()
        self.start()
        self.engine.buffer(self.engine.last_sid, self.SPANS, hls=True, dates=[[0.0, 10_000.0]])
        self.engine.sessionReady.emit(self.engine.last_sid)
        self.assertNotEqual(self.engine.last_sid, sid)
        self.assertEqual(self.live.server_window(), 0.0)  # another tune: its own, once asked


class ServerWindowFixTests(LiveSessionCase):
    """The final review's fixes to the server window and the archive parts."""

    playing = ServerWindowTests.playing
    in_part = ServerWindowTests.in_part
    SPANS = ServerWindowTests.SPANS

    def test_a_kept_buffers_gap_is_not_counted_as_the_servers(self):  # I3
        # Its first part was kept two hours ago: the server keeps 24 h back from now, so
        # what lies beyond the buffer is less by the time away.
        self.live._wall = lambda: 10_600.0
        sid = self.start()
        parts = [[0, 0.0, 10_000.0 - 7_200.0], [50, 300.0, 10_300.0]]
        self.engine.buffer(sid, self.SPANS, hls=True, window=86400.0, parts=parts)
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.live.server_window(), 86400.0 - 7_800.0)

    def test_a_held_step_back_opens_one_part_at_a_time(self):  # C1
        # ← held (or the phone's ⏪, 25 steps a second): while a part is on its way the
        # newest point waits for it, and each step counts from the point asked.
        sid = self.playing(86400.0)
        self.live.seek_to(5.0)  # it plays from the segment holding it: from 0.0
        for _ in range(5):
            self.live.seek_relative(-10.0)
        self.assertEqual(len(self.engine.opened), 2)  # the live session and one part
        first = self.engine.opened[-1][0]
        own = [Span(0, 0.0, 6.0, False, media_seq=99)]
        self.engine.buffer(first, own, hls=True, part_wall=10_000.0 - 6.0, part_media=6.0)
        self.engine.sessionReady.emit(first)  # it holds -6 to 0: the newest point, -50, not
        self.assertIn(first, self.engine.closed)
        second, url, kwargs = self.engine.opened[-1]
        self.assertNotEqual(second, first)
        self.assertEqual(url, URL)
        self.assertEqual(kwargs["window"]["before_s"], 50.0)
        self.assertEqual(len(self.engine.opened), 3)
        self.assertNotIn(
            self.engine.stream_url(first, 0), [play[0] for play in self.playback.plays]
        )
        self.assertEqual(self.engine.opened[0][0], sid)

    def test_a_new_part_opens_once_the_old_ones_connection_closed(self):  # C1 (M5)
        _sid, part = self.in_part(-300.0, one_stream=True)
        self.live.seek_to(-600.0)  # beyond what it holds
        self.assertIn(part, self.engine.closed)
        opens = len(self.engine.opened)
        self.assertEqual(self.engine.opened[-1][0], part)  # not before its close came
        self.engine.answer()
        self.assertEqual(len(self.engine.opened), opens + 1)

    def test_what_came_from_the_server_plays_again_locally(self):  # I7
        sid, part = self.in_part(-300.0)
        self.engine.sessionEnded.emit(part)  # it reached its stop
        self.playback.ended.emit()  # and VLC read it to its end: on into the buffer
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, 0))
        self.assertNotIn(part, self.engine.closed)  # kept: it holds no connection now
        opens = len(self.engine.opened)
        self.live.seek_to(-294.0)
        self.assertEqual(len(self.engine.opened), opens)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.live.go_live()
        self.assertIn(part, self.engine.closed)

    def test_r_while_live_parks_for_a_part_is_refused(self):  # I5
        self.in_part(-300.0, one_stream=True)
        self.assertFalse(self.live.start_recording("/tmp/qitv-test.ts"))
        self.assertIn(PART_NOT_RECORDED, self.notices)
        self.assertEqual(self.engine.recordings, [])

    def test_a_refused_resume_after_go_live_is_tried_again_then_plays_what_was_kept(self):  # I1
        self.live._part_retry_ms = 0
        sid, _part = self.in_part(-300.0, one_stream=True)
        self.live.go_live()
        self.engine.answer()  # the part's connection let go (2.8.12: the resume waits for it)
        self.playback.ended.emit()  # the part's stream ended under VLC
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)  # its connection still counts
        pause(20)
        self.assertEqual([resume[0] for resume in self.engine.resumes], [sid, sid])
        self.assertNotIn(KEPT_ONLY, self.notices)
        plays = len(self.playback.plays)
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
        pause(20)
        self.assertIn(KEPT_ONLY, self.notices)
        self.assertGreater(len(self.playback.plays), plays)  # the newest of what was kept
        self.assertTrue(self.playback.plays[-1][0].startswith(f"http://127.0.0.1:9/token/{sid}/"))

    def test_beyond_the_window_the_archive_stays_on_the_bar(self):  # I2
        # A channel whose server keeps an hour, and an archive played before that.
        self.playing(3600.0)  # 3,000 s beyond the buffer
        self.built = []

        def build(wall):
            self.built.append(wall)
            begins = wall - wall % 60
            return f"http://archive.test/{int(begins)}.ts", begins

        self.assertTrue(self.live.play_archive(5_000.0, build, lambda kind: False))
        part = self.engine.opened[-1][0]
        self.engine.buffer(part, [Span(n, 30.0 * n, 30.0 * n + 30.0, False) for n in range(3)])
        self.engine.sessionReady.emit(part)
        self.live._emit_timeline()
        state = self.timelines[-1]
        self.assertLessEqual(state["start"], state["position"] - WINDOW_BAR_S)
        self.assertEqual(state["window_start"], state["start"])
        self.live.seek_to(-300.0)  # within the server's own window: its part, not the archive
        _new, url, kwargs = self.engine.opened[-1]
        self.assertEqual(url, URL)
        self.assertIn("back_s", kwargs["window"])
        self.assertEqual(len(self.built), 1)

    def test_an_archive_part_waits_for_the_point_asked(self):  # (archive starts on the minute)
        self.live._wall = lambda: 10_600.0
        sid = self.start()
        self.engine.buffer(sid, self.SPANS, parts=[[0, 0.0, 10_000.0]])
        self.engine.sessionReady.emit(sid)

        def build(wall):
            begins = wall - wall % 60
            return f"http://archive.test/{int(begins)}.ts", begins

        self.assertTrue(self.live.play_archive(9_100.0, build, lambda kind: False))
        part = self.engine.opened[-1][0]
        plays = len(self.playback.plays)
        self.engine.buffer(part, [Span(0, 0.0, 30.0, False)])  # -940 to -910; asked -900
        self.engine.sessionReady.emit(part)
        self.assertEqual(len(self.playback.plays), plays)  # not 40 s early
        self.engine.buffer(part, [Span(0, 0.0, 30.0, False), Span(1, 30.0, 60.0, False)])
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))

    def test_a_part_played_by_a_seek_is_played(self):
        # A part VLC plays through a seek (its state came before its ready)
        # counts as played: a seek outside it opens a new part, steps count from where it plays.
        sid = self.playing(86400.0)
        self.live.seek_to(-300.0)
        part = self.engine.opened[-1][0]
        own = [Span(0, 0.0, 6.0, False, media_seq=40), Span(1, 6.0, 12.0, False, media_seq=41)]
        self.engine.buffer(part, own, hls=True, part_wall=10_000.0 - 300.0)  # placed, not ready
        self.live.seek_to(-294.0)
        self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(part, 1))
        self.live.seek_to(-600.0)  # outside it: a new part
        self.assertNotEqual(self.engine.opened[-1][0], part)
        self.assertIn(part, self.engine.closed)
        self.assertEqual(self.engine.opened[0][0], sid)

    def test_the_knob_shows_the_point_asked_while_its_part_opens(self):
        # A click on the bar seemed to wait for a confirmation before it went.
        self.playing(86400.0)
        self.live.seek_to(-300.0)
        self.live._emit_timeline()
        self.assertAlmostEqual(self.timelines[-1]["position"], -300.0)
        self.live.seek_relative(-10.0)  # a step meanwhile: from there
        self.live._emit_timeline()
        self.assertAlmostEqual(self.timelines[-1]["position"], -310.0)

    def test_a_part_waiting_for_its_next_segment_is_not_opened_again(self):
        # The same few seconds replayed with sound. VLC waited at what the part
        # had fetched (its helper slow) and the lost-clock watchdog, reading the live
        # stream's state, opened it again there, again and again.
        sid, _part = self.in_part(-300.0)  # the part holds -300 to -288
        self.playback.set_state(PlaybackState.PLAYING)
        edge = 600.0

        def tick():
            nonlocal edge
            self.clock.now += 0.25
            edge += 0.25  # the live stream arrives meanwhile: no stall of the live session
            self.engine.buffer(
                sid,
                self.SPANS,
                hls=True,
                window=86400.0,
                parts=[[0, 0.0, 10_000.0]],
                live_edge=edge,
            )
            self.live._tick()

        for _ in range(4 * 12):  # it plays to what the part holds
            self.playback.ms = min(self.playback.ms + 250, 12_000)
            tick()
        plays, opens = len(self.playback.plays), len(self.engine.opened)
        with self.assertNoLogs("services.live.live_session", "WARNING"):
            for _ in range(4 * 20):  # and waits there 20 s for its next segment
                tick()
        self.assertEqual(len(self.playback.plays), plays)
        self.assertEqual(len(self.engine.opened), opens)  # nor a part opened anew

    def test_a_parts_steps_are_logged_without_addresses(self):
        # For the terminal: where a part opens and plays, and its hop; no address.
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            sid, part = self.in_part(-300.0)
            self.engine.sessionEnded.emit(part)
            self.playback.ended.emit()
        text = "\n".join(logs.output)
        self.assertIn("server part 300 s before the buffer", text)
        self.assertIn("Playing the server part", text)
        self.assertIn("into the buffer", text)
        self.assertNotIn("http", text)
        self.assertNotIn("secret", text)

    def test_a_part_refused_after_it_played_goes_on_from_what_it_fetched(self):
        # A part refused a few seconds after it played was asked again from
        # the point first asked, so the same seconds played again. What it fetched now plays
        # on, and a new part goes on from where that ends.
        sid, part = self.in_part(-300.0)  # it holds -300 to -288
        with self.assertLogs("services.live.live_session", "INFO") as logs:
            self.engine.sessionFailed.emit(part, "http", STREAM_REFUSED)
        self.assertIn("refused", "\n".join(logs.output))
        self.assertNotIn(part, self.engine.closed)  # VLC plays on what it holds
        opens, plays = len(self.engine.opened), len(self.playback.plays)
        pause(20)
        self.assertEqual((len(self.engine.opened), len(self.playback.plays)), (opens, plays))
        self.playback.ended.emit()  # VLC played what it fetched
        self.assertIn(part, self.engine.closed)
        _new, _url, kwargs = self.engine.opened[-1]
        self.assertEqual(kwargs["window"]["before_s"], 288.0)  # on from -288, not -300
        self.assertEqual(self.engine.opened[0][0], sid)

    def test_a_part_is_placed_by_where_its_stop_was_at_its_open(self):
        # A full disk amount: the buffer's first segments go while the part opens. The part
        # is placed by where its stop began then, not by the segment the stop moved to.
        sid = self.playing(86400.0)
        self.live.seek_to(-12.0)
        part = self.engine.opened[-1][0]
        self.engine.buffer(  # the buffer's first five went meanwhile
            sid, self.SPANS[5:], hls=True, window=86400.0, parts=[[5, 30.0, 10_030.0]]
        )
        own = [Span(0, 0.0, 6.0, False, media_seq=98), Span(1, 6.0, 12.0, False, media_seq=99)]
        self.engine.buffer(part, own, hls=True, part_wall=10_000.0 - 100.0, part_media=12.0)
        self.engine.sessionReady.emit(part)
        self.assertAlmostEqual(self.live.position(), -12.0)

    def test_a_seek_says_where_it_went_at_once(self):
        # The bar jumped back and forth: on release it drew the old position
        # until the session's next tick said the new one.
        self.playing(86400.0)
        self.timelines.clear()
        self.live.seek_to(-300.0)  # into the server's window
        self.assertAlmostEqual(self.timelines[-1]["position"], -300.0)
        self.live.seek_to(30.0)  # within the buffer
        self.assertAlmostEqual(self.timelines[-1]["position"], 30.0)
        self.live.seek_relative(-10.0)
        self.assertAlmostEqual(self.timelines[-1]["position"], 18.0)  # the segment holding 20

    # ---- 2.13.4: a start afresh lets the server part go too ------------------------------
    def assert_fresh_after_the_part(self, sid, part):
        """The old live session and the part are closed, and the fresh session opens only
        once both closes are answered."""
        self.assertIn(sid, self.engine.closed)
        self.assertIn(part, self.engine.closed)
        self.assertFalse(self.live.in_server_part())
        opens = len(self.engine.opened)
        self.engine._answered.add(sid)
        self.engine.sessionClosed.emit(sid)  # the old live session's close alone
        self.assertEqual(len(self.engine.opened), opens)  # the part's still counts
        self.engine.answer()
        self.assertEqual(len(self.engine.opened), opens + 1)
        return self.engine.last_sid

    def test_a_recovered_sessions_failure_after_a_part_closes_the_part_it_kept(self):
        # One stream: the part ran into the buffer (kept: what came plays again locally) and
        # the live upstream was asked back; the helper died meanwhile (the buffer went) and
        # the reopened channel failed for good. As any recovered session's failure (no part
        # resume is pending after a recovery), it plays directly once the old session and
        # the part's both closed.
        sid, part = self.in_part(-300.0, one_stream=True)
        self.engine.sessionEnded.emit(part)
        self.playback.ended.emit()  # VLC read it to its end: on in the buffer
        self.assertNotIn(part, self.engine.closed)
        self.assertEqual([resume[0] for resume in self.engine.resumes], [sid])
        self.engine.reset(sid)  # the helper died: its buffer went
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped unexpectedly.")
        self.engine.sessionFailed.emit(sid, "network", "The channel did not answer.")
        self.assertEqual((sid in self.engine.closed, part in self.engine.closed), (True, True))
        plays = len(self.playback.plays)
        self.engine._answered.add(sid)
        self.engine.sessionClosed.emit(sid)  # the old live session's close alone
        self.assertEqual(len(self.playback.plays), plays)  # the part's still counts
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.assertEqual(len(self.engine.opened), 2)  # never a session afresh
        self.assertNotIn(KEPT_ONLY, self.notices)

    def test_a_start_afresh_never_opens_beside_a_reopened_part(self):
        # One stream: back into the buffer the live upstream was asked back, and a step back
        # before its first segment came parked it again for a new part. The helper died: the
        # part was reopened (an upstream of its own), the parked memory buffer was not (it
        # went). The fresh session never opens beside the part's upstream, and nothing of
        # the part stays: a recording of the fresh session is not refused as a parked one's.
        sid, part = self.in_part(-300.0, one_stream=True)
        self.live.seek_to(30.0)  # into the buffer: the part goes
        self.engine.answer()  # its connection let go: the live upstream is asked back
        self.assertEqual([resume[0] for resume in self.engine.resumes], [sid])
        self.live.seek_to(-300.0)  # ← before the new run came: parked again for a part
        self.engine.sessionParked.emit(sid)
        second = self.engine.last_sid
        self.assertNotIn(second, (sid, part))
        own = [Span(0, 0.0, 6.0, False, media_seq=40), Span(1, 6.0, 12.0, False, media_seq=41)]
        self.engine.buffer(second, own, hls=True, part_wall=10_000.0 - 300.0)
        self.engine.sessionReady.emit(second)
        self.assertTrue(self.live.in_server_part())
        # The helper died: the part is reopened under its sid, the parked buffer is gone.
        self.engine.sessionFailed.emit(second, "internal", "The live buffer stopped unexpectedly.")
        self.engine.reset(sid)
        self.engine.sessionFailed.emit(sid, "crashed", "The live buffer stopped unexpectedly.")
        fresh = self.assert_fresh_after_the_part(sid, second)
        self.engine.buffer(fresh, segments(0, 10))
        self.engine.sessionReady.emit(fresh)
        self.step(2.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.assertTrue(self.live.start_recording("/tmp/qitv-test.ts"))
        self.assertEqual(self.engine.recordings[-1][1], fresh)
        self.assertNotIn(PART_NOT_RECORDED, self.notices)

    def test_a_recovered_session_is_no_part_resume_any_more(self):
        # One stream: back from a part the live upstream was asked back, and the helper died
        # before the new run came: the engine reopened the session (it answers ready, never
        # resumed). Its refusal then is any session's: nothing plays, never a resume asked
        # again of a live session, nor a start afresh on a provider that refused.
        self.live._part_retry_ms = 0
        sid, _part = self.in_part(-300.0, one_stream=True)
        self.live.seek_to(30.0)  # into the buffer: the part goes
        self.engine.answer()  # its connection let go: the live upstream is asked back
        self.assertEqual([resume[0] for resume in self.engine.resumes], [sid])
        self.engine.reset(sid)  # the helper died: its buffer went
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped unexpectedly.")
        self.engine.buffer(sid, self.SPANS[:10], hls=True, window=86400.0)  # the reopened one
        self.engine.sessionReady.emit(sid)
        opens = len(self.engine.opened)
        for _ in range(2):
            self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)
            pause(20)
        self.assertEqual(len(self.engine.resumes), 1)
        self.assertNotIn(KEPT_ONLY, self.notices)
        self.assertEqual(len(self.engine.opened), opens)
        self.assertTrue(self.failures)  # refused: nothing plays


class SizeCapTests(LiveSessionCase):
    """2.8, the live ⚙: an HLS channel's picture sizes reach the timeline, and the user's cap
    reaches every stream the session opens and stays the channel's."""

    playing = ServerWindowTests.playing
    SPANS = ServerWindowTests.SPANS

    def setUp(self):
        super().setUp()
        self.store = LiveTuning(None)
        self.live = self.make(tuning=self.store)

    def begin(self, **kwargs):
        kwargs.setdefault("latency", "normal")
        self.live.start(
            URL,
            headers={},
            verify_ssl=True,
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            channel="c",
            **kwargs,
        )
        return self.engine.last_sid

    def test_the_timeline_names_the_sizes_and_the_cap(self):
        sid = self.begin(max_height=720)
        self.engine.buffer(sid, self.SPANS, hls=True, heights=[1080, 720, 360], height=720)
        self.engine.sessionReady.emit(sid)
        self.live._emit_timeline()
        state = self.timelines[-1]
        self.assertEqual(
            (state["heights"], state["height"], state["max_height"]), ([1080, 720, 360], 720, 720)
        )
        self.assertEqual(self.live.max_height(), 720)

    def test_without_sizes_the_timeline_names_none(self):
        sid = self.begin()
        self.engine.buffer(sid, self.SPANS, hls=True)
        self.engine.sessionReady.emit(sid)
        self.live._emit_timeline()
        self.assertNotIn("heights", self.timelines[-1])

    def test_a_cap_is_remembered_for_the_channel(self):
        self.begin(max_height=720)
        self.assertEqual(self.engine.opened[-1][2]["max_height"], 720)
        self.assertEqual(self.store.get("c").max_height, 720)
        self.live.stop()
        self.engine.answer()
        self.begin()  # the channel's next tune
        self.assertEqual(self.engine.opened[-1][2]["max_height"], 720)
        self.live.stop()
        self.engine.answer()
        self.begin(max_height=0)  # back to the best
        self.assertNotIn("max_height", self.engine.opened[-1][2])
        self.assertEqual(self.store.get("c").max_height, 0)

    def test_what_the_channel_teaches_keeps_its_cap(self):
        self.begin(latency="auto", max_height=480)
        self.live.stop()  # Auto keeps what the tune learned
        self.engine.answer()
        self.assertEqual(self.store.get("c").max_height, 480)

    def test_a_new_size_resumes_the_kept_buffer_with_its_cap(self):
        # The ⚙'s choice tunes the channel again: the tuner parks it, then takes it back.
        sid = self.begin()
        self.engine.buffer(sid, segments(0, 30), hls=True, heights=[1080, 720], height=1080)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        kept = self.live.park()
        self.engine.sessionParked.emit(sid)
        self.begin(kept=kept, max_height=720)
        self.assertEqual(self.engine.resumes[-1][0], sid)  # its buffer, not a new one
        self.assertEqual(self.engine.resumes[-1][2]["max_height"], 720)
        self.assertEqual(len(self.engine.opened), 1)

    def test_a_rewound_viewers_buffer_resumes_after_its_old_run(self):  # review I1
        # Taken back for a viewer who was rewound, the new run goes on after the old one
        # (nothing plays twice where they join); at live it starts as any tune (no flag).
        for rewound in (True, False):
            with self.subTest(rewound=rewound):
                sid = self.begin()
                self.engine.buffer(sid, segments(0, 30), hls=True)
                self.engine.sessionReady.emit(sid)
                self.playback.set_state(PlaybackState.PLAYING)
                if rewound:
                    self.live.seek_to(20.0)
                    self.playback.set_state(PlaybackState.PLAYING)
                kept = self.live.park()
                self.engine.sessionParked.emit(sid)
                self.begin(kept=kept)
                self.assertEqual(self.engine.resumes[-1][2].get("join", False), rewound)
                self.live.stop()
                self.engine.answer()

    def test_a_paused_viewers_place_offered_says_it_was_paused(self):  # review M5
        sid = self.begin()
        self.engine.buffer(sid, segments(0, 30), hls=True)
        self.engine.sessionReady.emit(sid)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.seek_to(20.0)
        self.playback.set_state(PlaybackState.PLAYING)
        self.live.toggle_pause()
        kept = self.live.park()
        self.engine.sessionParked.emit(sid)
        offers = []
        self.live.backOffered.connect(lambda t, wall: offers.append(t))
        self.begin(kept=kept)
        self.engine.buffer(sid, segments(0, 40), hls=True, parts=[[0, 0.0, 1_000.0]])
        self.engine.sessionResumed.emit(sid)
        self.assertEqual(len(offers), 1)
        self.assertTrue(self.live.back_paused())

    def test_the_sizes_seen_stay_the_channels(self):  # review M11
        # Kept with what the channel taught: a later tune that plays it directly (no helper
        # state names them then) still offers them in the ⚙, with the cap.
        sid = self.begin()
        self.engine.buffer(sid, self.SPANS, hls=True, heights=[1080, 720], height=1080)
        self.assertEqual(self.store.get("c").heights, (1080, 720))
        self.live.stop()
        self.engine.answer()
        self.begin(max_height=720)
        self.assertEqual(self.live.channel_key(), "c")
        self.assertEqual(
            self.live.known_sizes(), {"heights": [1080, 720], "height": 0, "max_height": 720}
        )

    def test_what_the_channel_teaches_keeps_its_sizes(self):
        self.begin(latency="auto")
        sid = self.engine.last_sid
        self.engine.buffer(sid, self.SPANS, hls=True, heights=[1080, 720], height=1080)
        self.live.stop()  # Auto keeps what the tune learned
        self.engine.answer()
        self.assertEqual(self.store.get("c").heights, (1080, 720))

    def test_a_channel_played_directly_keeps_its_cap_in_vlc(self):  # Stage 3
        sid = self.begin(max_height=720)
        self.engine.sessionFailed.emit(sid, "unsupported", "This stream format isn't supported.")
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1][1], PlayKind.LIVE)
        self.assertEqual(self.playback.caps, [720])

    def test_a_server_part_and_a_resume_take_the_cap(self):
        self.live._wall = lambda: 10_600.0
        sid = self.begin(max_height=720, one_stream=True)
        self.engine.buffer(sid, self.SPANS, hls=True, window=86400.0, parts=[[0, 0.0, 10_000.0]])
        self.engine.sessionReady.emit(sid)
        self.live.seek_to(-300.0)  # a server part: the live upstream parks first
        self.engine.sessionParked.emit(sid)
        self.assertEqual(self.engine.opened[-1][2]["max_height"], 720)
        self.live.go_live()  # the parked upstream resumes
        self.engine.answer()  # once the part's connection let go
        self.assertEqual(self.engine.resumes[-1][2]["max_height"], 720)


class NightAuditSessionTests(LiveSessionCase):
    """2.8.12: what a review of the session found: a part's resume carried into the next
    channel; a recovery that played the clip directly; a dry run remembered across tunes."""

    playing = ServerWindowTests.playing
    in_part = ServerWindowTests.in_part
    SPANS = ServerWindowTests.SPANS

    def test_a_channel_whose_address_is_gone_is_tried_directly_once(self):
        # A missing channel (HTTP 404) failed for good at once, then three "Reconnecting…"
        # over ~19 s before "Couldn't open the stream": its direct play is tried once.
        self.live = self.make(retry_ms=(20, 30, 40))
        sid = self.start()
        self.engine.failure_status = lambda failed: 404 if failed == sid else None
        self.engine.sessionFailed.emit(sid, "http", "The channel could not be reached over HTTP.")
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.failures, ["The stream could not be opened"])
        self.assertNotIn(RECONNECTING, self.notices)

    def test_a_link_refused_by_its_buffer_is_tried_directly_once(self):
        # Plan 4: a link opened with Open Link (`once`) that answers 401 is not tried three
        # times more: the direct play after its buffer is its one try again. Why it failed
        # is kept for the player's words until the next tune.
        self.live = self.make(retry_ms=(20, 30, 40))
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            revive=False,
            once=True,
        )
        sid = self.engine.last_sid
        self.assertTrue(self.engine.opened[-1][2]["once"])  # its source asks no more either
        self.assertEqual(self.live.failure(), ("", None))
        self.engine.failure_status = lambda failed: 401 if failed == sid else None
        self.engine.sessionFailed.emit(sid, "http", "The channel could not be reached over HTTP.")
        self.assertEqual(self.live.failure(), ("http", 401))
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.failures, ["The stream could not be opened"])
        self.assertNotIn(RECONNECTING, self.notices)
        self.assertEqual(self.live.failure(), ("http", 401))
        self.start()  # the next tune: a channel, which keeps its quick tries
        self.assertEqual(self.live.failure(), ("", None))
        sid = self.engine.last_sid
        self.engine.sessionFailed.emit(sid, "http", "The channel could not be reached over HTTP.")
        self.engine.answer()
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(len(self.failures), 1)
        self.assertIn(RECONNECTING, self.notices)

    def test_a_link_whose_buffer_failed_otherwise_is_tried_directly_once_too(self):
        # Nothing counts a link no provider owns: no failure of its buffer earns the quick
        # tries a provider's closed connection is waited out with.
        self.live = self.make(retry_ms=(20, 30, 40))
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            revive=False,
            once=True,
        )
        sid = self.engine.last_sid
        self.engine.sessionFailed.emit(sid, "network", "The channel could not be reached.")
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.failures, ["The stream could not be opened"])
        self.assertNotIn(RECONNECTING, self.notices)

    def test_a_link_whose_buffer_ran_out_after_a_refusal_is_tried_directly_once(self):
        # Plan 4: a link refused mid-play (its token ran out) plays on what its buffer held;
        # once that runs out, its direct play is tried once, not three times more.
        self.live = self.make(retry_ms=(20, 30, 40))
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            revive=False,
            once=True,
        )
        sid = self.engine.last_sid
        self.engine.failure_status = lambda failed: 401 if failed == sid else None
        self.live._failure = ("http", 401)  # as its failure left it, the buffer playing on
        self.live._fall_back(UNAVAILABLE)  # what it held ran out
        self.engine.answer()
        self.assertEqual(self.playback.plays[-1], DIRECT)
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit("The stream could not be opened")
        self.assertEqual(self.failures, ["The stream could not be opened"])
        self.assertNotIn(RECONNECTING, self.notices)

    def test_a_link_that_never_answers_is_said_to_have_timed_out(self):
        self.live = self.make(ready_timeout_ms=30, ready_max_ms=60)
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            revive=False,
            once=True,
        )
        self.wait_until(lambda: self.live.failure() != ("", None))
        self.assertEqual(self.live.failure(), ("timeout", None))

    def test_back_before_the_buffer_while_leaving_a_part_waits_for_its_close(self):
        # Review: one stream; leaving a part makes the live resume wait for its close; going
        # back before the buffer meanwhile opened the new part at once (two connections), and
        # the owed resume then came under it.
        sid, part = self.in_part(-300.0, one_stream=True)
        opened = len(self.engine.opened)
        self.live.seek_to(30.0)  # back into the buffer: part A closes, the resume waits
        self.live.seek_to(-200.0)  # and before the buffer again: part B
        self.assertEqual(len(self.engine.opened), opened)  # not while A's close is unanswered
        self.engine.answer()  # A let go
        self.assertEqual(len(self.engine.opened), opened + 1)  # B opens now
        self.assertEqual(self.engine.resumes, [])  # live stays parked for B

    def test_an_address_no_player_is_handed_is_reported_at_once(self):
        # Review: a refused address (stream_address.playable) in direct play got three
        # "Reconnecting…" over ~18 s.
        self.live = self.make(retry_ms=(20, 30, 40))
        self.engine.lose()
        self.start()
        self.playback.set_state(PlaybackState.ERROR)
        self.playback.errorOccurred.emit(NO_STREAM)
        self.assertEqual(self.failures, [NO_STREAM])
        self.assertNotIn(RECONNECTING, self.notices)

    def zap_during_part_resume(self):
        sid, _part = self.in_part(-300.0, one_stream=True)
        self.live.go_live()  # the parked live upstream resumes; sessionResumed not yet here
        self.engine.answer()
        self.start()  # another channel of the same provider meanwhile
        self.engine.answer()
        new = self.engine.last_sid
        self.assertNotEqual(new, sid)
        return new

    def test_a_refusal_of_the_next_tune_is_not_taken_for_an_old_parts_resume(self):
        self.live = self.make(ready_timeout_ms=50, ready_max_ms=120)
        self.live._part_retry_ms = 10
        new = self.zap_during_part_resume()
        self.engine.sessionFailed.emit(new, "http", STREAM_LIMIT)
        pause(300)
        self.engine.answer()
        self.assertEqual(self.failures, [STREAM_LIMIT])  # said, and nothing plays directly
        self.assertNotIn("direct", self.modes)

    def test_a_later_final_failure_falls_back_as_any_channels(self):
        new = self.zap_during_part_resume()
        self.engine.buffer(new, self.SPANS[:10], hls=True)
        self.engine.sessionReady.emit(new)
        self.playback.set_state(PlaybackState.PLAYING)
        self.engine.sessionFailed.emit(new, "network", "The channel could not be reached.")
        self.assertNotIn(KEPT_ONLY, self.notices)

    def test_a_recovery_answered_with_a_recording_waits_while_the_helper_asks_again(self):
        self.patch("_RECOVERY_MS", 50)  # 10 s in the app; the helper asks again every 15 s
        sid = self.ready(segments(0, 3), live_edge=6.0)
        self.playback.set_state(PlaybackState.PLAYING)
        plays = len(self.playback.plays)
        self.engine.up = False
        self.engine.reset(sid)
        self.engine.sessionFailed.emit(sid, "internal", "The live buffer stopped unexpectedly.")
        self.engine.up = True
        self.engine.available.emit(True)
        self.engine.receive(sid, 188 * 20)  # the reopened session's first answer: the clip
        self.engine._snapshots[sid]["not_live"] = 1
        self.engine.sessionUpdated.emit(sid, dict(self.engine._snapshots[sid]))
        self.assertEqual(self.notices, [NOT_LIVE])
        pause(200)  # past the recovery cap, several times
        self.engine.answer()
        self.assertEqual(len(self.playback.plays), plays)  # not the provider directly
        self.engine.sessionFailed.emit(sid, "http", STREAM_LIMIT)  # it gave up
        self.engine.answer()
        self.assertEqual(self.failures, [STREAM_LIMIT])
        self.assertNotIn("direct", self.modes)

    def test_a_new_channels_first_gap_is_not_held_for_the_last_channels(self):
        sid = self.start()
        feed = Feed(self, sid, burst=0.0, edge=30.0, starved=PlaybackState.PLAYING)
        feed.ready()
        self.live.go_live()
        feed.sync()
        feed.run(20.0)
        feed.stalled = True
        feed.run(6.0)  # channel A ran dry once
        feed.stalled = False
        feed.run(5.0)
        self.live.stop()
        self.engine.answer()
        sid = self.start()  # channel B, healthy so far
        feed = Feed(self, sid, burst=0.0, edge=30.0, starved=PlaybackState.PLAYING)
        feed.ready()
        self.live.go_live()
        feed.sync()
        feed.run(20.0)
        feed.stalled = True
        feed.run(6.0)  # its first, one-off hiccup
        feed.stalled = False
        self.assertEqual(self.playback.holds, [])  # plays on as data returns


class HttpsFirstTests(LiveSessionCase):
    """2.7.1: a provider preferring HTTPS has every stream the session opens asked over HTTPS
    first: its channel, a server part, a parked upstream's resume."""

    playing = ServerWindowTests.playing
    SPANS = ServerWindowTests.SPANS

    def test_the_session_asks_its_streams_over_https_first(self):
        self.live._wall = lambda: 10_600.0
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            one_stream=True,
            https_first=True,
        )
        sid = self.engine.last_sid
        self.assertIs(self.engine.opened[-1][2]["https_first"], True)
        self.engine.buffer(sid, self.SPANS, hls=True, window=86400.0, parts=[[0, 0.0, 10_000.0]])
        self.engine.sessionReady.emit(sid)
        self.live.seek_to(-300.0)  # a server part: the live upstream parks first
        self.engine.sessionParked.emit(sid)
        self.assertIs(self.engine.opened[-1][2]["https_first"], True)
        self.live.go_live()  # the parked upstream resumes
        self.engine.answer()  # once the part's connection let go
        self.assertIs(self.engine.resumes[-1][2]["https_first"], True)

    def test_without_it_nothing_changes(self):
        sid = self.start()
        self.assertNotIn("https_first", self.engine.opened[-1][2])
        self.assertEqual(self.engine.opened[0][0], sid)

    def test_the_log_says_once_whether_the_stream_came_over_https(self):
        # The terminal shows it: the helper's own lines do not reach it.
        for secure, words in ((True, "over HTTPS"), (False, "over HTTP")):
            with self.subTest(secure=secure):
                self.live = self.make()
                self.live.start(
                    URL,
                    headers={},
                    verify_ssl=True,
                    latency="normal",
                    user_agent="QiTV-Test",
                    disk=False,
                    max_bytes=128 * MiB,
                    https_first=True,
                )
                sid = self.engine.last_sid
                with self.assertLogs("services.live.live_session", "INFO") as logs:
                    for _ in range(3):
                        self.engine.buffer(sid, ServerWindowTests.SPANS[:3], secure=secure)
                said = [line for line in logs.output if "stream comes" in line]
                self.assertEqual(len(said), 1)
                self.assertTrue(said[0].endswith(words + "."), said[0])


class RadioTests(LiveSessionCase):
    """2.14: a radio list's station: every stream the session opens has the helper read its
    sound (`radio`), and its songs, as the helper read them, show where it plays."""

    playing = ServerWindowTests.playing
    SPANS = ServerWindowTests.SPANS

    def test_every_stream_of_the_session_reads_a_stations_sound(self):
        self.live._wall = lambda: 10_600.0
        self.live.start(
            URL,
            headers={},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            one_stream=True,
            radio=True,
        )
        sid = self.engine.last_sid
        self.assertIs(self.engine.opened[-1][2]["radio"], True)
        self.engine.buffer(sid, self.SPANS, hls=True, window=86400.0, parts=[[0, 0.0, 10_000.0]])
        self.engine.sessionReady.emit(sid)
        self.live.seek_to(-300.0)  # a server part: the live upstream parks first
        self.engine.sessionParked.emit(sid)
        self.live.go_live()  # the parked upstream resumes
        self.engine.answer()
        self.assertIs(self.engine.resumes[-1][2]["radio"], True)

    def test_a_song_in_no_utf_8_reads_in_the_code_page_asked(self):
        sid = self.playing(None)
        title = "Mira Sol - Gökyüzü Şarkısı"
        raw = title.encode("cp1254").decode("latin-1")  # as the helper keeps it
        snapshot = self.engine._snapshots[sid]
        snapshot["titles"] = [[0.0, raw, True]]
        self.engine.sessionUpdated.emit(sid, dict(snapshot))
        self.live.position = lambda: 10.0
        self.assertEqual(self.live.stream_title("cp1254"), title)
        self.assertEqual(self.live.stream_title(), raw.encode("latin-1").decode("cp1252"))

    def test_a_channels_session_reads_no_station(self):
        self.start()
        self.assertNotIn("radio", self.engine.opened[-1][2])

    def test_ai_captions_read_a_stations_sound_from_the_buffer(self):
        # The owner (2.14): "radio subtitles, cannot be used in this stream". Played from the
        # buffer, a station's sound has the captions' side output, as a channel's.
        self.live.start(
            URL,
            headers={},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            radio=True,
        )
        sid = self.engine.last_sid
        self.engine.buffer(sid, self.SPANS, hls=True)
        self.engine.sessionReady.emit(sid)
        source = self.live.caption_source()
        self.assertIsNotNone(source)
        self.assertIn(f"/{sid}/side/", source[0])

    def test_the_song_is_the_one_named_where_it_plays(self):
        sid = self.playing(None)
        self.assertEqual(self.live.stream_title(), "")  # the stream names none
        snapshot = self.engine._snapshots[sid]
        snapshot["titles"] = [[100.0, "First - Song"], [300.0, ""], [400.0, "Third - Song"]]
        self.engine.sessionUpdated.emit(sid, dict(snapshot))
        for position, song in (
            (50.0, ""),  # before the first one named: none known
            (100.0, "First - Song"),
            (250.0, "First - Song"),
            (350.0, ""),  # the station named none from 300 s
            (590.0, "Third - Song"),
        ):
            with self.subTest(position=position):
                self.live.position = lambda at=position: at
                self.assertEqual(self.live.stream_title(), song)
        self.live.stop()
        self.assertEqual(self.live.stream_title(), "")  # nothing plays from the buffer


class BorrowedTests(LiveSessionCase):
    """2.9.7: a scheduled recording's session played as it is: no second stream."""

    LENT = "lent1"

    def borrow(self, **kwargs):
        self.given = []
        self.records = True
        self.engine.buffer(self.LENT, segments(0, 15), open_seq=15, live_edge=30.0)
        borrowed = live_session.Borrowed(
            self.LENT, lambda: self.given.append(True), recording=lambda: self.records
        )
        self.live.start(
            URL,
            headers={"User-Agent": "QiTV-Test"},
            verify_ssl=True,
            latency="normal",
            user_agent="QiTV-Test",
            disk=False,
            max_bytes=128 * MiB,
            borrowed=borrowed,
            **kwargs,
        )
        for _ in range(5):  # the start policy may hold a moment for the edge to move
            if self.playback.plays:
                break
            self.engine.buffer(self.LENT, segments(0, 16), open_seq=16, live_edge=32.0)
            self.step(1.0)

    def test_it_plays_the_session_and_opens_none(self):
        self.borrow()
        self.assertEqual(self.engine.opened, [])
        self.assertTrue(self.playback.plays)
        self.assertIn(f"/{self.LENT}/", self.playback.plays[-1][0])
        self.assertTrue(self.live.borrowed())
        self.assertTrue(self.live.lender_records())
        self.records = False
        self.assertFalse(self.live.lender_records())

    def test_a_stop_gives_it_back_closes_nothing_and_releases_at_once(self):
        self.borrow()
        self.live.stop()
        self.assertEqual(self.given, [True])
        self.assertEqual((self.engine.closed, self.engine.parks), ([], []))
        self.assertEqual(self.releases, [True])  # nothing upstream of its own to wait for
        self.assertFalse(self.live.borrowed())

    def test_its_failure_never_plays_the_channel_directly(self):
        self.borrow()
        plays = len(self.playback.plays)
        self.engine.sessionFailed.emit(self.LENT, "network", "x")
        self.assertEqual(self.failures, [live_session.LENT_ENDED])
        self.assertNotIn(DIRECT, self.playback.plays[plays:])
        self.assertEqual((self.given, self.engine.closed), ([True], []))

    def test_its_owner_closing_it_ends_the_picture(self):
        self.borrow()
        self.engine.sessionClosed.emit(self.LENT)
        self.assertEqual(self.failures, [live_session.LENT_ENDED])
        self.assertEqual(self.given, [True])

    def test_it_is_never_recorded_parked_resized_or_kept(self):
        self.borrow()
        self.assertFalse(self.live.recordable())
        self.assertFalse(self.live.keepable())
        self.live.resize(8 * MiB)
        self.assertEqual(self.engine.resizes, [])
        self.assertIsNone(self.live.park())  # it stops, given back, nothing parked
        self.assertEqual((self.engine.parks, self.given), ([], [True]))

    def test_it_never_reaches_past_its_buffer_with_a_second_stream(self):
        # The channel's server keeps a day, but a part or an archive would be a stream of the
        # channel beside the recording's, which no budget slot counts.
        self.borrow()
        self.engine.buffer(
            self.LENT, segments(0, 16), open_seq=16, live_edge=32.0, hls=True, window=86400.0
        )
        self.assertEqual(self.live.server_window(), 0.0)
        build = lambda moment: ("http://example.test/archive.m3u8", moment)  # noqa: E731
        self.assertFalse(self.live.play_archive(1.0, build, lambda kind: False))
        self.live.seek_to(-600.0)  # ← past the buffer: within it, no part
        self.assertEqual(self.engine.opened, [])

    def test_a_new_start_gives_the_last_one_back(self):
        self.borrow()
        self.start()  # another channel, opened as usual
        self.assertEqual(self.given, [True])
        self.assertEqual(len(self.engine.opened), 1)


def site_feed(case, sid, *, edge, wait=0.3, piece=4.25, open_s=0.3):
    """A live site's source read at its prefetch pieces (`prefetching`): media at real time
    a quarter second at a time, the edge standing still `wait` s more where each `piece`
    ends (the next piece's request), what was made meanwhile coming at once. VLC takes
    `open_s` to play what it opens (its 300 ms caching: a start timed to the moment,
    `_timed_start`, counts on it)."""
    feed = Feed(case, sid, burst=0.0, edge=edge, hls=True, open_s=open_s)
    feed.prefetching = True
    quarters = round(piece / 0.25)
    feed.gaps = itertools.cycle([0.25] * (quarters - 1) + [0.25 + wait])
    feed.sizes = itertools.cycle([0.25] * (quarters - 1) + [0.25 + wait])
    feed.push()
    return feed


class PrefetchTargetTests(LiveSessionCase):
    """2026-11-25 (the owner, next to the site's own player: QiTV ~1 s behind it; "people
    enjoy when they sync with the chat"): a source that reads its playlist's prefetch pieces
    as they are made (`prefetching`) plays half a second behind its edge under Low
    (`PREFETCH_TARGETS`), a second under Auto (`PREFETCH_FLOOR_S`, rising only after
    trouble) and 6 s under Stable, from a start that far back (the source's); Normal stays
    at 2.5 s. Held that close (`StayLive.close`), its band is narrow, a landing's excess (up
    to a keyframe interval) is taken off within seconds, and a hold at the edge plays again
    at the target. Any other source keeps today's numbers."""

    def tune(self, latency, *, prefetching=True, **kwargs):
        """Ready at `live_edge` (6.15 s), then at real time a quarter second at a time until
        the tune played (a start timed to the moment, `_timed_start`, waits for the source
        to flow so, and for its moment)."""
        sid = self.start(latency=latency, channel="ch")
        kwargs.setdefault("live_edge", 6.15)
        self.engine.buffer(
            sid, segments(0, 3), open_seq=3, hls=True, prefetching=prefetching, **kwargs
        )
        self.engine.sessionReady.emit(sid)
        while not self.playback.plays and kwargs["live_edge"] < 7.9:
            self.clock.now += 0.25
            kwargs["live_edge"] += 0.25
            self.engine.buffer(
                sid, segments(0, 3), open_seq=3, hls=True, prefetching=prefetching, **kwargs
            )
        return sid

    def lags(self, feed, seconds):
        """The mean lag the session steers by, each tick over `seconds` of `feed` (from its
        first, once the tune played)."""
        lags = []
        for _ in range(round(seconds / 0.25)):
            feed.run(0.25)
            if self.timelines:
                lags.append(self.timelines[-1]["lag"])
        return lags

    def test_a_prefetch_source_under_low_targets_half_a_second(self):
        sid = self.tune("low")
        self.assertEqual(self.live._target(self.engine.snapshot(sid)), 0.5)
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.timelines[-1]["target"], 0.5)
        self.assertEqual(self.live._stay.target, 0.5)
        self.assertTrue(self.live._stay.close)

    def test_a_prefetch_source_under_auto_floors_at_one_second(self):
        # A flow at real time, 0.3 s more between its pieces: the learned target with no
        # trouble is the floor's (no near-miss, its need under it), the lag held at it.
        # After a starvation it rises as today.
        sid = self.start(latency=AUTO, channel="ch")
        feed = site_feed(self, sid, edge=7.3).ready(backlog_after_start=False)
        feed.run(2.0)  # the start, timed to the moment (`_timed_start`)
        self.assertAlmostEqual(self.timelines[-1]["target"], 1.0)
        lags = self.lags(feed, 180.0)
        self.assertAlmostEqual(self.timelines[-1]["target"], 1.0, delta=0.15)
        self.assertFalse(self.timelines[-1]["adjusted"])  # no margin: no trouble
        self.assertTrue(self.live._stay.close)
        tail = lags[-240:]  # the last minute
        self.assertLessEqual(sum(tail) / len(tail), 1.3)
        self.assertEqual(feed.starved_s, 0.0)
        before = self.timelines[-1]["target"]
        feed.stalled = True
        feed.run(3.0)  # VLC runs dry
        feed.stalled = False
        feed.run(5.0)
        self.assertGreater(self.timelines[-1]["target"], before + 1.0)
        self.assertTrue(self.timelines[-1]["adjusted"])

    def test_once_settled_a_near_miss_and_a_dry_run_still_teach(self):
        # The cushion's guard (`_ran_out`): settled at Auto's second, the lag and the media VLC
        # had ahead of it have both reached it, so trouble now teaches a margin. The source
        # goes silent, then sends all it owed (late, never lost, never a stall): left within
        # 0.15 s of running dry, VLC was all but dry (a near-miss); silent 1.9 s, it runs dry.
        for dry in (False, True):
            with self.subTest(dry=dry):
                self.live = self.make()
                sid = self.start(latency=AUTO, channel="ch")
                feed = site_feed(self, sid, edge=7.3).ready(backlog_after_start=False)
                feed.run(180.0)
                learned, starved = self.live._learned, feed.starved_s
                self.assertEqual(learned.prior.margin(), 0.0)
                before, timelines = self.timelines[-1]["target"], len(self.timelines)
                quiet = 1.9 if dry else self.timelines[-1]["lag"] - 0.15
                quiet = round(quiet / Feed.DT) * Feed.DT
                feed.stalled = True
                feed.run(quiet)
                feed.stalled = False
                feed.edge += quiet
                feed.push()
                feed.run(10.0)
                self.assertEqual(feed.starved_s > starved, dry)
                self.assertFalse(any(state["stalled"] for state in self.timelines[timelines:]))
                self.assertGreater(learned.prior.margin(), 0.0)
                self.assertGreater(self.timelines[-1]["target"], before + 0.5)

    def test_normal_is_unchanged_for_a_prefetch_source(self):
        sid = self.tune("normal")
        self.assertEqual(self.live._target(self.engine.snapshot(sid)), TARGETS["normal"])
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.timelines[-1]["target"], 2.5)
        self.assertFalse(self.live._stay.close)

    def test_stable_on_a_prefetch_source_starts_about_six_seconds_back_and_targets_six(self):
        # What the source's start brings (its 6 s target back from the prefetch pieces: from
        # 8 s behind here): the start nearest 6 s plays at once (5.9 s once VLC opened it).
        sid = self.start(latency="stable", channel="ch")
        self.engine.buffer(
            sid, segments(0, 4), live_edge=9.4, open_seq=4, hls=True, prefetching=True
        )
        self.engine.sessionReady.emit(sid)
        self.assertEqual(self.live._target(self.engine.snapshot(sid)), 6.0)
        self.assertEqual(self.playback.plays[0][0], self.engine.stream_url(sid, 2))
        self.assertEqual(self.notices, [])
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.assertEqual(self.timelines[-1]["target"], 6.0)
        self.assertFalse(self.live._stay.close)

    def test_go_live_lands_within_the_low_target_band(self):
        # Starts 6.65, 4.65, 2.65 and 0.65 s behind once VLC opened them (0.5 s): Low's 0.5 s
        # on a prefetch source takes the newest (a quarter second short at most,
        # `_BELOW_TARGET_S`; `_LAND_ABOVE_S` over); today's 1 s takes the one 2.65 s behind.
        # So does Go live (the open measured at once: 0.35 s), at 0.5 s against 2.5 s: on the
        # prefetch source a moment later, once the newest start lands there (`_timed_start`:
        # with VLC's 0.3 s caching, at 0.45 s it lands short of the aim, 0.6 s; the source's
        # next state a quarter second on takes it there).
        for prefetching, first, again in ((True, 3, 5), (None, 2, 4)):
            with self.subTest(prefetching=prefetching):
                self.live = self.make()
                sid = self.tune("low", prefetching=prefetching)
                self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, first))
                self.playback.set_state(PlaybackState.PLAYING)
                self.live.seek_to(1.0)
                self.engine.buffer(
                    sid,
                    segments(0, 5),
                    live_edge=10.15,
                    open_seq=5,
                    hls=True,
                    prefetching=prefetching,
                )
                self.live.go_live()
                self.clock.now += 0.25
                self.engine.buffer(
                    sid,
                    segments(0, 5),
                    live_edge=10.4,
                    open_seq=5,
                    hls=True,
                    prefetching=prefetching,
                )
                self.assertEqual(self.playback.plays[-1][0], self.engine.stream_url(sid, again))

    def test_a_close_source_holds_its_target_through_its_piece_waits(self):
        # Under Low: the newest keyframe is 1.3 s back at the tune, so the start waits for the
        # next one and its moment (`_timed_start`), lands at the target and holds there
        # through the 0.3 s waits between pieces: no catch-up (before the timed start, one at
        # 1.10x took the landing's excess off), no stall (the 2 s bound), no trouble, no
        # hold, no slow-down for room (under 0.3 s), no nudge at all.
        sid = self.start(latency="low", channel="ch")
        feed = site_feed(self, sid, edge=7.3).ready(backlog_after_start=False)
        lags = self.lags(feed, 120.0)
        self.assertEqual(changes(self.playback.rates), 0)
        tail = lags[-240:]
        self.assertLessEqual(sum(tail) / len(tail), 0.8)
        self.assertGreaterEqual(min(tail), 0.3)
        self.assertEqual(feed.starved_s, 0.0)
        self.assertEqual(self.playback.holds, [])
        self.assertFalse(any(state["stalled"] for state in self.timelines[-480:]))

    def test_a_close_source_held_at_the_edge_plays_again_at_its_target(self):
        # A hold (2.8.8: VLC ran dry within five minutes, then a silence) plays again once
        # the target is ahead, not 2 s (four times Low's), which would then be caught up.
        sid = self.start(latency="low", channel="ch")
        feed = site_feed(self, sid, edge=7.3).ready(backlog_after_start=False)
        feed.run(60.0)
        feed.stalled = True
        feed.run(2.0)  # VLC runs dry (unheld: once is a hiccup)
        feed.stalled = False
        feed.run(30.0)
        self.assertEqual(self.playback.holds, [])
        feed.stalled = True
        feed.run(2.0)  # the next silence is held
        feed.stalled = False
        self.assertEqual(self.playback.holds, [True])
        while self.playback.held:
            feed.run(Feed.DT)
        state = self.timelines[-1]
        self.assertLess(state["live_edge"] - state["position"], 1.0)  # not 2 s

    def test_a_source_without_prefetch_keeps_todays_targets(self):
        for latency in ("low", "normal", "stable", AUTO):
            for prefetching in (None, False):
                with self.subTest(latency=latency, prefetching=prefetching):
                    self.live = self.make()
                    sid = self.tune(latency, prefetching=prefetching)
                    expected = TARGETS["normal" if latency == AUTO else latency]
                    snapshot = self.engine.snapshot(sid)
                    self.assertEqual(self.live._target(snapshot), expected)
                    self.playback.set_state(PlaybackState.PLAYING)
                    self.step(0.25)
                    self.assertEqual(self.timelines[-1]["target"], expected)
                    self.assertFalse(self.live._stay.close)
                    if latency == AUTO:
                        learned = self.live._learned
                        self.assertEqual(learned.floor, learned_target.FLOOR_S)
                        self.assertFalse(learned.arrivals.streaming)

    def test_a_source_that_stops_listing_prefetch_pieces_has_todays_targets_again(self):
        for latency, close, today in (("low", 0.5, 1.0), (AUTO, 1.0, 2.5)):
            with self.subTest(latency=latency):
                self.live = self.make()
                sid = self.tune(latency)
                self.playback.set_state(PlaybackState.PLAYING)
                self.step(0.25)
                self.assertAlmostEqual(self.timelines[-1]["target"], close)
                self.engine.buffer(
                    sid, segments(0, 3), live_edge=6.4, open_seq=3, hls=True, prefetching=False
                )
                self.step(0.25)
                self.assertAlmostEqual(self.timelines[-1]["target"], today)
                self.assertFalse(self.live._stay.close)

    def test_auto_chosen_while_a_prefetch_source_plays_floors_at_one_second(self):
        self.tune("normal")
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        self.live.set_latency(AUTO)
        self.step(0.25)
        self.assertEqual(self.live._learned.floor, learned_target.PREFETCH_FLOOR_S)
        self.assertAlmostEqual(self.timelines[-1]["target"], 1.0)

    def test_a_raised_target_or_the_captions_floor_ends_the_close_mode(self):
        # Ruling R21: held close only at a target in force of about 1.5 s or less and no AI
        # captions' floor. Trouble raising Auto's 1.0 s (a struggling source: fewer nudges,
        # not more) and the captions' floor get today's band, cushion allowance and
        # near-misses at that target; back at a second, the close ones.
        sid = self.start(latency=AUTO, channel="ch")
        feed = site_feed(self, sid, edge=7.3).ready(backlog_after_start=False)
        feed.run(30.0)
        learned = self.live._learned
        self.assertTrue(self.live._stay.close and learned.close)
        self.assertEqual(self.live._stay.dead_band(), stay_live._CLOSE_BAND_S)
        learned.starved()  # trouble: Auto's target rises 1.6 s (its step held 10 s)
        feed.run(11.0)
        self.assertGreater(self.timelines[-1]["target"], 2.5)
        self.assertFalse(self.live._stay.close or learned.close)
        self.assertEqual(self.live._stay.dead_band(), stay_live._BAND_S)
        learned.prior = learned_target.StarvationPrior()  # the margin gone (it fades so) ...
        self.live._steered = live_session.SteeredTarget()  # ... and the steered target with it
        feed.run(1.0)
        self.assertAlmostEqual(self.timelines[-1]["target"], 1.0, delta=0.15)
        self.assertTrue(self.live._stay.close and learned.close)
        self.live.set_caption_floor(8.0)
        feed.run(0.5)
        self.assertFalse(self.live._stay.close or learned.close)
        self.live.set_caption_floor(0.0)
        feed.run(0.5)
        self.assertTrue(self.live._stay.close and learned.close)


def piece_feed(
    case, sid, *, made, open_s, piece=2.0, prefetching=True, said=True, stand=False, piece_s=None
):
    """A live site's tune as Kick's pieces come (2 s each, each beginning with a keyframe:
    the feed's `gop`; the state says their length unless not `said`): what was made of the
    piece being made, `made` seconds, comes at once in half-second states 20 ms apart (the
    first with the ready, as the helper says ready on its first keyframe), then media at real
    time a quarter second at a time; with `stand`, the edge stands a quarter second more
    where each piece ends and the next brings half a second at once. VLC takes `open_s` to
    play what it opens (its 300 ms caching; more on a slower computer)."""
    feed = Feed(case, sid, burst=0.0, edge=min(made, 0.25), gop=piece, hls=True, open_s=open_s)
    feed.plays_seen = len(case.playback.plays)  # an earlier tune's play is not this one's
    feed.prefetching = prefetching
    feed.piece = (piece if piece_s is None else piece_s) if said else None
    if stand:  # from where `made` leaves the piece, a quarter second at a time
        quarters = round(piece / 0.25)
        sizes, gaps = [0.5] + [0.25] * (quarters - 2), [0.25] * (quarters - 2) + [0.5]
        done = round((made - 0.5) / 0.25) + 1 if made >= 0.5 else 0
        feed.sizes = itertools.islice(itertools.cycle(sizes), done, None)
        feed.gaps = itertools.islice(itertools.cycle(gaps), done, None)
    feed.push()
    case.engine.sessionReady.emit(sid)
    while feed.edge < made - 1e-9:
        case.clock.now = round(case.clock.now + 0.02, 6)
        feed.edge = min(made, feed.edge + 0.5)
        feed.push()
    feed.nominal = feed.next_arrival = case.clock.now + 0.25  # at real time from here
    return feed


class TimedStartTests(LiveSessionCase):
    """2026-11-25 (the owner, next to Kick's own player: a tune came in 3.7 s behind Auto's
    second and took 25 s at 1.10x to get there, Go live 2.6 s and 14 s). A source held close
    to live (`_close_to_live`) has a keyframe a piece (2 s), so which start plays settles
    its landing to a piece; when it opens settles it to the moment. A tune and Go live open
    the newest start once it lands at the target (VLC's open as measured), never one a piece
    older; one that lands further above waits for the next keyframe, a piece at most. The
    tune first lets what the piece being made already held land (it comes at once, and the
    start's age is not known before). Any other source starts as today."""

    def landing(self, feed, plays):
        """Run until the session opens its next stream and VLC has played it a second and a
        half: (the lag then, VLC's edge less its position; the wait for the open)."""
        waited = 0.0
        while len(self.playback.plays) == plays:
            feed.run(Feed.DT)
            waited += Feed.DT
            self.assertLess(waited, 6.0, "no start opened")
        while self.playback.current is not PlaybackState.PLAYING:
            feed.run(Feed.DT)
        feed.run(1.5)
        return feed.edge - feed.position, waited

    def tune_at(self, latency, made, open_s, prefetching=True, piece=2.0, **kwargs):
        self.start(latency=latency, channel="ch")
        self.engine.answer()
        sid = self.engine.last_sid
        return piece_feed(
            self, sid, made=made, open_s=open_s, piece=piece, prefetching=prefetching, **kwargs
        )

    def run_to(self, feed, piece, phase):
        """Run until the edge is `phase` seconds into a piece (a reachable one)."""
        for _ in range(round(4 * piece / Feed.DT)):
            if abs(feed.edge % piece - phase) < 1e-6:
                return
            feed.run(Feed.DT)
        self.fail(f"the edge never came {phase} s into a piece")

    def today(self, timed):
        """Today's start, picked at once (`_live_start`), where not `timed`: for comparison."""
        if timed:
            return contextlib.nullcontext()
        return mock.patch.object(LiveSession, "_aiming", lambda self, build=False: False)

    def test_a_tune_lands_at_its_target_whatever_the_piece_being_made_held(self):
        # Eight phases of the piece being made at the tune, VLC's open 0.3 s (not measured
        # before the first): each lands a quarter second short of the target to half a second
        # beyond it, a quarter second off it on average, never a piece further back; the open
        # comes within a piece and a bit, and VLC never runs dry after it.
        for latency, target in (("low", 0.5), (AUTO, 1.0)):
            self.live, misses = self.make(), []
            for made in (0.1, 0.35, 0.6, 0.85, 1.1, 1.35, 1.6, 1.85):
                with self.subTest(latency=latency, made=made):
                    plays = len(self.playback.plays)
                    feed = self.tune_at(latency, made, 0.3)
                    lag, waited = self.landing(feed, plays)
                    self.assertGreaterEqual(lag, target - 0.25)
                    self.assertLessEqual(lag, target + 0.55)
                    misses.append(abs(lag - target))
                    self.assertLessEqual(waited, 2.75)
                    feed.run(20.0)
                    self.assertEqual(feed.starved_s, 0.0)
            self.assertLessEqual(sum(misses) / len(misses), 0.25)

    def test_go_live_lands_at_its_target_whatever_the_piece_being_made_held(self):
        # Go live at eight phases of the newest piece: the start then is a quarter piece
        # older each time. Each lands a quarter second short of the target to half a second
        # beyond it, or of VLC's open where that is longer (1.5 s: nothing lands nearer), a
        # quarter second off it on average, never a piece further back; the open waits a
        # piece and a bit at most; VLC never runs dry, and Auto's second holds (a wait taken
        # for one of the source's would raise it).
        for latency, target in (("low", 0.5), (AUTO, 1.0)):
            for open_s in (0.3, 1.5):
                with self.subTest(latency=latency, open_s=open_s):
                    self.live = self.make()
                    feed = self.tune_at(latency, 1.0, open_s)
                    self.landing(feed, 0)
                    feed.run(20.0)
                    best, misses = max(target, open_s), []
                    for phase in (0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75):
                        while abs(feed.edge % 2.0 - phase) > 1e-6:
                            feed.run(Feed.DT)
                        plays = len(self.playback.plays)
                        self.live.go_live()
                        lag, waited = self.landing(feed, plays)
                        self.assertGreaterEqual(lag, best - 0.25, f"phase {phase}")
                        self.assertLessEqual(lag, best + 0.55, f"phase {phase}")
                        misses.append(abs(lag - best))
                        self.assertLessEqual(waited, 2.75, f"phase {phase}")
                        feed.run(15.0)
                    self.assertLessEqual(sum(misses) / len(misses), 0.25)
                    self.assertEqual(feed.starved_s, 0.0)
                    self.assertTrue(self.live._stay.close)  # no wait read as the source's

    def test_a_silence_while_a_start_waits_is_met_as_without_the_wait(self):
        # Go live pressed at live where the start waits for the next keyframe (Auto, 2 s
        # pieces), and the source then sends nothing for a second and a half: VLC runs dry no
        # longer than under today's start at once, and Auto's learned target takes the silence
        # in, rising most of the way today's does (review I1: the old picture ran dry 0.7 s and
        # the target stayed at 1.0 s, where today's rose to 3 s). The wait gives way to the
        # silence, today's start opens further back, and the batch after it tells the learned
        # target what the picture at live would have had left (here: none, a starvation; today's
        # picture, landed 1.8 s back, told two near-misses and rose to 2.99 s, this to 2.58 s).
        results = {}
        for timed in (True, False):
            with self.subTest(timed=timed), self.today(timed):
                self.live = self.make()
                feed = self.tune_at(AUTO, 1.0, 0.3, stand=True)
                self.landing(feed, 0)
                feed.run(20.0)
                self.run_to(feed, 2.0, 1.5)
                starved = feed.starved_s
                self.live.go_live()
                feed.stalled = True
                feed.run(1.5)
                feed.stalled = False
                feed.run(10.0)
                results[timed] = (feed.starved_s - starved, self.timelines[-1]["target"])
        (dry, target), (dry_today, target_today) = results[True], results[False]
        self.assertLessEqual(dry, dry_today + 0.05)
        self.assertGreater(target_today, 2.0)  # (today's start does take it in)
        self.assertGreaterEqual(target - 1.0, 0.75 * (target_today - 1.0))

    def test_go_live_on_longer_pieces_lands_no_further_back_than_today(self):
        # Pieces of 3.5 and 4 s, the edge standing a quarter second where each ends: at every
        # phase Go live lands no further back than today's start at once (but for a quarter
        # second, a state's), and nearer the target where the next keyframe comes in time
        # (review I2: once it waited out its bound, 3.95 s against today's 1.45 s, 4.45
        # against 1.95 s).
        for piece in (3.5, 4.0):
            # (a piece's first half second comes at once: a quarter second in is never seen)
            phases = [0.0] + [round(0.25 * k, 2) for k in range(2, round(piece / 0.25))]
            landings = {}
            for timed in (True, False):
                with self.today(timed):
                    self.live = self.make()
                    feed = self.tune_at(AUTO, 1.0, 0.3, piece=piece, stand=True)
                    self.landing(feed, 0)
                    feed.run(20.0)
                    landings[timed] = []
                    for phase in phases:
                        self.run_to(feed, piece, phase)
                        plays = len(self.playback.plays)
                        self.live.go_live()
                        landings[timed].append(self.landing(feed, plays)[0])
                        feed.run(12.0)
            for phase, lag, today in zip(phases, landings[True], landings[False]):
                with self.subTest(piece=piece, phase=phase):
                    self.assertLessEqual(lag, max(today + 0.25, 1.0 + 0.55))

    def test_a_tune_on_long_or_unsaid_pieces_lands_no_further_back_than_today(self):
        # Pieces of 6 s (the next keyframe further off than a start waits, but where the
        # piece held 5 s already), and 2 s pieces whose length the state does not say (nor any
        # closed segment yet): the tune takes today's start once what the first piece held has
        # landed (a state or two later), never waits out its bound, and lands no further back
        # than today's but for that (review I2: 3.95 s against today's 1.2 s, 5.7 against
        # 3.2 s); where the keyframe comes in time it waits for it and lands near the target.
        # (piece, made at the tune, the length said, the next keyframe comes in time)
        cases = (
            (6.0, 1.0, True, False),
            (6.0, 3.0, True, False),
            (6.0, 5.0, True, True),
            (2.0, 1.0, False, False),
        )
        for piece, made, said, in_time in cases:
            landings = {}
            for timed in (True, False):
                with self.today(timed):
                    self.live = self.make()
                    feed = self.tune_at(AUTO, made, 0.3, piece=piece, said=said)
                    landings[timed] = self.landing(feed, 0)
            with self.subTest(piece=piece, made=made, said=said):
                (lag, waited), (today, _) = landings[True], landings[False]
                self.assertLessEqual(lag, today + 0.35)
                if in_time:  # it waits for that keyframe, and lands nearer the target
                    self.assertLessEqual(lag, 1.0 + 0.55)
                    self.assertLessEqual(waited, live_session._AIM_WAIT_S + 0.5)
                else:  # today's start, once what the first piece held landed
                    self.assertLessEqual(waited, 0.75)

    def test_a_start_waits_for_the_next_keyframe_a_bounded_while_at_most(self):
        # Keyframes 6 s apart (a channel whose pieces are longer than Kick's): a tune and Go
        # live at phases whose next keyframe is further off than `_AIM_WAIT_S` open within it
        # (then the start nearest the aim), never hang; VLC never runs dry.
        bound = live_session._AIM_WAIT_S
        self.live = self.make()
        plays = len(self.playback.plays)
        feed = self.tune_at(AUTO, 3.0, 0.3, piece=6.0)
        _lag, waited = self.landing(feed, plays)
        self.assertLessEqual(waited, bound + 0.5)
        feed.run(20.0)
        for phase in (1.5, 2.5, 3.5, 4.5, 5.5):
            while abs(feed.edge % 6.0 - phase) > 1e-6:
                feed.run(Feed.DT)
            plays = len(self.playback.plays)
            self.live.go_live()
            _lag, waited = self.landing(feed, plays)
            self.assertLessEqual(waited, bound + 0.3, f"phase {phase}")
            feed.run(15.0)
        self.assertEqual(feed.starved_s, 0.0)

    def test_vlcs_picture_time_is_read_from_its_freshest_step(self):
        # VLC's clock reads in steps, each behind it by up to a step (libVLC 3.0.23 through the
        # pipeline: 25 ms from its start, then a step each quarter second, in step with the
        # session's own quarter-second look, so the reading it sees stays as stale on every
        # look; hel, Kick: 0.48 s read for a 0.29 s open). VLC's time to its picture is measured
        # within 0.05 s of it all the same: from the earliest its readings give (steps each
        # 0.3 s, out of step with the look), or from when libVLC stepped its clock
        # (`clock_step`, steps in step with the look). So the timed starts it places land where
        # they aim, never short of it: what this tune's landings missed their picks by
        # (`_land_offset`, learned from each Go live) is not short, and the session reads each
        # at its target or above. (The feed's VLC plays its first step of media as its open
        # ends: its clock starts `open_s` less a step after play().)
        for every, says in ((0.3, False), (0.25, True)):

            def stepped(every=every):  # VLC's reading of what it played: 25 ms, then steps
                played = self.playback.ms
                step_ms = round(every * 1000)
                return 0 if played <= 0 else max(25, played // step_ms * step_ms)

            def step(stepped=stepped):  # when libVLC stepped to its reading, and to what
                value = stepped()
                if value <= 0:
                    return None
                return self.clock.now - (self.playback.ms - value) / 1000, value

            for latency, target in ((AUTO, 1.0), ("low", 0.5)):
                with self.subTest(every=every, latency=latency):
                    self.live = self.make()
                    self.playback.time_ms = stepped
                    if says:
                        self.playback.clock_step = step
                    feed = self.tune_at(latency, 1.0, 0.3)
                    self.landing(feed, 0)
                    feed.run(20.0)
                    for phase in (0.0, 0.5, 1.0, 1.5, 0.25, 0.75, 1.25, 1.75):
                        self.run_to(feed, 2.0, phase)
                        plays = len(self.playback.plays)
                        self.live.go_live()
                        self.landing(feed, plays)
                        lag = self.timelines[-1]["lag"]
                        self.assertGreaterEqual(lag, target - 0.05, f"phase {phase}")
                        feed.run(12.0)
                    self.assertGreaterEqual(self.live._land_offset, -0.05)  # (not short)
                    self.assertAlmostEqual(self.live._picture_s(), 0.3 - Feed.DT, delta=0.05)
                    self.assertEqual(feed.starved_s, 0.0)

    def test_a_tune_whose_pieces_do_not_each_begin_with_a_keyframe_takes_todays_start(self):
        # A Twitch channel's 1 s pieces with keyframes 3 s apart: the piece length the helper
        # says is no keyframe spacing. Its first keyframe came 1.5 s before the first byte,
        # older than a piece, so the tune does not wait for a keyframe "due" a piece on: it
        # takes today's start once what came at once landed, and lands no further back than
        # it (batch 2: it waited out its second and landed a second further back).
        landings = {}
        for timed in (True, False):
            with self.today(timed):
                self.live = self.make()
                feed = self.tune_at(AUTO, 1.5, 0.3, piece=3.0, piece_s=1.0)
                landings[timed] = self.landing(feed, 0)
        (lag, waited), (today, _) = landings[True], landings[False]
        self.assertLessEqual(lag, today + 0.35)
        self.assertLessEqual(waited, 0.75)

    def test_go_live_times_its_start_at_a_raised_auto_target_too(self):
        # Auto's target raised above close mode's 1.5 s (a channel whose arrivals need more,
        # batch 2: a Twitch channel's 1.6 s), keyframes 3 s apart: Go live still opens the newest
        # keyframe at its moment, near the target in force, where today's pick on 3 s keyframes
        # landed up to a keyframe off it (that channel: 4.55 s at 1.6 s).
        self.live = self.make()
        feed = self.tune_at(AUTO, 1.0, 0.3, piece=3.0)
        self.landing(feed, 0)
        feed.run(20.0)
        self.live._learned.starved()  # trouble: Auto's target rises (its step held 10 s)
        feed.run(15.0)
        target = self.timelines[-1]["target"]
        self.assertGreater(target, live_session._CLOSE_MAX_S)
        self.assertFalse(self.live._stay.close)
        for phase in (0.5, 1.25, 2.0, 2.75):
            self.run_to(feed, 3.0, phase)
            plays = len(self.playback.plays)
            self.live.go_live()
            lag, waited = self.landing(feed, plays)
            self.assertGreaterEqual(lag, target - 0.25, f"phase {phase}")
            self.assertLessEqual(lag, target + 0.55, f"phase {phase}")
            self.assertLessEqual(waited, live_session._AIM_WAIT_S + 0.5, f"phase {phase}")
            feed.run(15.0)
        self.assertEqual(feed.starved_s, 0.0)

    def test_a_pause_while_go_live_waits_holds_the_picture_where_it_was(self):
        # Go live waiting for its moment, then a pause: the paused picture stays where the
        # viewer saw it, nothing opens under the pause (review M4: the wait went on and opened
        # the live stream paused).
        self.live = self.make()
        feed = self.tune_at(AUTO, 1.0, 0.3)
        self.landing(feed, 0)
        feed.run(20.0)
        self.run_to(feed, 2.0, 1.5)  # the newest keyframe 1.5 s back: the start waits
        plays = len(self.playback.plays)
        self.live.go_live()
        self.assertEqual(len(self.playback.plays), plays)
        self.live.toggle_pause()
        feed.run(3.0)
        self.assertEqual(len(self.playback.plays), plays)
        self.assertIsNone(self.live._retry)

    def test_a_silence_a_wait_gave_way_to_ends_with_the_wait(self):
        # Review 2: the silence a wait gave way to is kept for the open it gave way to; a
        # wait that ends otherwise (a pause, a recovery's retry) drops it, so a later open
        # counts no starvation that never was.
        self.live = self.make()
        self.live._aim_quiet = (0.0, 1.0)
        self.live._end_aim()
        self.assertIsNone(self.live._aim_quiet)

    def test_the_aim_is_where_stay_lives_own_landing_ends(self):
        self.assertEqual(live_session._AIM_ABOVE_S, stay_live._CLOSE_LAND_S)

    def test_a_source_not_held_close_starts_as_today(self):
        # Plain HLS (no prefetch pieces) under Low and Auto, and Normal on a prefetch source:
        # Go live opens at once, at today's pick, at every phase.
        for latency, prefetching in (("low", None), (AUTO, None), ("normal", True)):
            with self.subTest(latency=latency, prefetching=prefetching):
                self.live = self.make()
                feed = self.tune_at(latency, 1.0, 0.3, prefetching=prefetching)
                self.landing(feed, 0)
                feed.run(20.0)
                for phase in (0.0, 0.5, 1.0, 1.5):
                    while abs(feed.edge % 2.0 - phase) > 1e-6:
                        feed.run(Feed.DT)
                    pick = self.live._live_start()
                    plays = len(self.playback.plays)
                    self.live.go_live()
                    self.assertEqual(len(self.playback.plays), plays + 1)  # at once
                    url = self.engine.stream_url(self.engine.last_sid, pick[0])
                    self.assertEqual(self.playback.plays[-1][0], url)
                    feed.run(15.0)


class BroadcasterTests(LiveSessionCase):
    """2026-11-25 (the owner: stats for nerds; whether QiTV keeps up with a site's own player
    is judged by eye, side by side): a dated source's state says how far its picture plays
    behind the broadcaster (`behind_broadcaster`), by this computer's clock: the time of day
    less the date the site stamped on the piece playing, plus how far into it the position
    is. The helper places its dates on the timeline (`dates`: [timeline second, a piece's
    date less that second] from where each holds; None: undated from there)."""

    DAY = 1_795_000_000.0  # the date of the media at timeline second 0

    def test_a_dated_source_reports_how_far_its_picture_is_behind_the_broadcaster(self):
        # Pieces dated from DAY; then at timeline second 2 a 30 s ad break skipped (its
        # pieces never fetched): the dates jump on, the timeline does not.
        sid = self.ready(segments(0, 2), live_edge=4.0)
        self.engine.buffer(sid, segments(0, 2), live_edge=4.0, dates=[[0.0, self.DAY]])
        wall = [self.DAY + 3.25]
        self.live._wall = lambda: wall[0]
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)  # position 0.25: its piece's date DAY plus 0.25 into it
        self.assertAlmostEqual(self.timelines[-1]["position"], 0.25)
        self.assertAlmostEqual(self.timelines[-1]["behind_broadcaster"], 3.0)
        wall[0] += 1.0
        self.step(1.0)  # at 1x it stands
        self.assertAlmostEqual(self.timelines[-1]["behind_broadcaster"], 3.0)
        wall[0] += 1.0
        self.step(0.0)  # the picture stood while the broadcaster went on
        self.assertAlmostEqual(self.timelines[-1]["behind_broadcaster"], 4.0)
        dates = [[0.0, self.DAY], [2.0, self.DAY + 30.0]]
        self.engine.buffer(sid, segments(0, 2), live_edge=4.0, dates=dates)
        wall[0] = self.DAY + 36.0
        self.step(1.5)  # position 2.75, after the break: dated DAY + 32.75
        self.assertAlmostEqual(self.timelines[-1]["position"], 2.75)
        self.assertAlmostEqual(self.timelines[-1]["behind_broadcaster"], 3.25)
        self.assertLess(self.timelines[-1]["lag"], 2.0)  # "Behind live", its own yardstick

    def test_dates_far_off_this_computers_clock_give_no_figure(self):
        # Ruling R30: the newest piece's date more than 30 s off the clock (an encoder's start
        # time, a clock set wrong) gives no figure, an hour behind it or 40 s ahead alike. It
        # is the source that is judged, not the picture: one paused while fresh pieces come
        # says how far behind it is, past a minute.
        sid = self.ready(segments(0, 2), live_edge=4.0)
        wall = [self.DAY + 3.0]
        self.live._wall = lambda: wall[0]
        self.playback.set_state(PlaybackState.PLAYING)
        for day in (self.DAY - 3600.0, self.DAY + 40.0):
            with self.subTest(newest=day + 4.0 - wall[0]):
                self.engine.buffer(sid, segments(0, 2), live_edge=4.0, dates=[[0.0, day]])
                self.step(0.25)
                self.assertIsNone(self.timelines[-1]["behind_broadcaster"])
        self.engine.buffer(sid, segments(0, 2), live_edge=4.0, dates=[[0.0, self.DAY]])
        self.step(0.25)  # position 0.75, the newest piece 1 s ahead of the clock
        self.assertAlmostEqual(self.timelines[-1]["behind_broadcaster"], 2.25)
        self.live.toggle_pause()
        for k in range(1, 61):  # a minute paused while the channel's pieces come on
            wall[0] += 1.0
            self.engine.buffer(
                sid, segments(0, 2), open_seq=2, live_edge=4.0 + k, dates=[[0.0, self.DAY]]
            )
            self.step(1.0, media=0.0)
        state = self.timelines[-1]
        self.assertAlmostEqual(state["position"], 0.75)
        self.assertAlmostEqual(state["behind_broadcaster"], 62.25)
        shown = dict(stats_rows({"lag": state["lag"], "behind_broadcaster": 62.25}))
        self.assertEqual(shown["Behind the broadcaster"], "62.2 s")

    def test_an_undated_source_reports_no_broadcaster_figure(self):
        sid = self.ready(segments(0, 2), live_edge=4.0)
        self.live._wall = lambda: self.DAY + 3.0
        self.playback.set_state(PlaybackState.PLAYING)
        self.step(0.25)
        state = self.timelines[-1]
        self.assertIsNone(state["behind_broadcaster"])
        shown = dict(stats_rows({"lag": state["lag"], "behind_broadcaster": None}))
        self.assertIn("Behind live", shown)
        self.assertNotIn("Behind the broadcaster", shown)
        # Nor where its dates do not reach: before the first placed (a run's first piece's
        # start on the timeline is its first keyframe, not where its date is), or from a
        # piece undated on. Dated where it plays, it says.
        cases = (
            ([[1.0, self.DAY]], None),
            ([[0.0, self.DAY], [0.2, None]], None),
            ([[0.0, self.DAY]], 3.0 - 1.0),  # (at position 1.0 by then)
        )
        for dates, behind in cases:
            with self.subTest(dates=dates):
                self.engine.buffer(sid, segments(0, 2), live_edge=4.0, dates=dates)
                self.step(0.25)
                if behind is None:
                    self.assertIsNone(self.timelines[-1]["behind_broadcaster"])
                else:
                    self.assertAlmostEqual(self.timelines[-1]["behind_broadcaster"], behind)


class ComeBackTests(LiveSessionCase):
    """2026-11-25 (the owner: "when the stream comes back, play from the latest"): a live
    site's stream that drops while VLC plays at live (its source silent `_AWAY_S` and more)
    plays from its newest once it comes back, through Go live's start (timed under Low and
    Auto), never from where VLC waited (held meanwhile, its last picture on); a short hiccup,
    and a viewer who paused, are as ever."""

    landing = TimedStartTests.landing
    tune_at = TimedStartTests.tune_at

    def drop(self, feed, seconds, *, missed=True):
        """The source sends nothing for `seconds`, then what it missed at once (`missed`), and
        on at real time."""
        feed.stalled = True
        feed.run(seconds)
        feed.stalled = False
        if missed:
            feed.edge += seconds
        feed.push()

    def test_a_drop_comes_back_at_the_newest_never_where_it_waited(self):
        # It lands at the target in force (Auto's learned one took the drop in, as ever; a
        # keyframe above it at most where starts are not timed, Stable's), never the drop's
        # 8 s further back, as played on from where VLC waited.
        for latency, above in (("low", 0.6), (AUTO, 0.6), ("stable", 2.6)):
            with self.subTest(latency=latency):
                self.live = self.make()
                feed = self.tune_at(latency, 1.0, 0.3)
                self.landing(feed, 0)
                feed.run(30.0)
                plays = len(self.playback.plays)
                feed.stalled = True
                feed.run(8.0)
                self.assertEqual(len(self.playback.plays), plays)  # nothing opens meanwhile
                waited = feed.position
                feed.stalled = False
                feed.edge += 8.0  # what it missed, at once
                feed.push()
                spent = 0.0
                while len(self.playback.plays) == plays:
                    self.assertEqual(feed.position, waited)  # held, never played on
                    self.assertLess(spent, 3.5, "no start opened")
                    feed.run(Feed.DT)
                    spent += Feed.DT
                feed.run(3.0)
                lag, target = feed.edge - feed.position, self.timelines[-1]["target"]
                self.assertGreaterEqual(lag, target - 0.3)
                self.assertLessEqual(lag, target + above)
                self.assertLess(lag, 8.6)
                self.assertEqual(len(self.playback.plays), plays + 1)

    def test_a_restart_with_nothing_missed_plays_what_came_after_it(self):
        # The stream comes back with nothing of the silence (an encoder's restart): its first
        # piece, once it lands at the target, never what VLC played before.
        self.live = self.make()
        feed = self.tune_at(AUTO, 1.0, 0.3)
        self.landing(feed, 0)
        feed.run(30.0)
        plays = len(self.playback.plays)
        self.drop(feed, 6.0, missed=False)
        stood = feed.edge
        lag, _waited = self.landing(feed, plays)
        self.assertGreaterEqual(self.live.position(), stood - 1e-6)
        self.assertLessEqual(lag, self.timelines[-1]["target"] + 0.6)
        self.assertEqual(len(self.playback.plays), plays + 1)

    spy = LearnedTargetTests.spy

    def test_after_a_twitch_ad_break_a_close_source_plays_its_newest_at_its_target(self):
        # Under Low and Auto on a live site's pieces as made: VLC is held through the break and
        # until the timed start of what came after it opens, at its target; the learned target
        # hears nothing of the break, nor of VLC filling up after it.
        starved = self.spy(LearnedTarget, "starved")
        stalled = self.spy(LearnedTarget, "stalled")
        near = self.spy(LearnedTarget, "near_miss")
        for latency in ("low", AUTO):
            with self.subTest(latency=latency):
                self.live = self.make()
                feed = self.tune_at(latency, 1.0, 0.3)
                self.landing(feed, 0)
                feed.run(30.0)
                target = self.timelines[-1]["target"]
                counts = (starved.call_count, stalled.call_count, near.call_count)
                AdBreakTests.begin(feed)
                feed.run(20.0)
                stood, waited = feed.edge, feed.position
                plays = len(self.playback.plays)
                AdBreakTests.end(feed)
                spent = 0.0
                while len(self.playback.plays) == plays:
                    self.assertEqual(feed.position, waited)  # held, never played on
                    self.assertLess(spent, 3.5, "no start opened")
                    feed.run(Feed.DT)
                    spent += Feed.DT
                self.assertGreaterEqual(self.live.position(), stood - 1e-6)
                feed.run(3.0)
                lag = feed.edge - feed.position
                self.assertGreaterEqual(lag, target - 0.3)
                self.assertLessEqual(lag, target + 0.6)
                feed.run(20.0)
                self.assertEqual((starved.call_count, stalled.call_count), counts[:2])
                nears = near.call_args_list[counts[2] :]
                self.assertEqual([c for c in nears if c.args[1] < learned_target.NEAR_S], [])
                self.assertEqual(self.timelines[-1]["target"], target)
                self.assertEqual(len(self.playback.plays), plays + 1)

    def test_a_short_hiccup_and_a_paused_viewer_are_as_ever(self):
        for paused in (False, True):
            with self.subTest(paused=paused):
                self.live = self.make()
                feed = self.tune_at(AUTO, 1.0, 0.3)
                self.landing(feed, 0)
                feed.run(30.0)
                if paused:
                    self.live.toggle_pause()
                plays = len(self.playback.plays)
                self.drop(feed, 8.0 if paused else 2.0)
                feed.run(10.0)
                self.assertEqual(len(self.playback.plays), plays)


class PictureSourceTests(LiveSessionCase):
    """Task 8: what the bar's card draws its picture from: the closed segment QiTV holds at a
    moment (memory only), named by its helper session and seq, read on the side URL."""

    SPANS = ServerWindowTests.SPANS
    playing = ServerWindowTests.playing
    in_part = ServerWindowTests.in_part

    def held(self, spans, **kwargs):
        sid = self.start()
        self.engine.buffer(sid, spans, hls=True, parts=[[0, 0.0, 10_000.0]], **kwargs)
        self.engine.sessionReady.emit(sid)
        return sid

    def test_picture_source_names_the_held_segment(self):
        sid = self.held([Span(6, 98.0, 100.0, False), Span(7, 100.0, 102.0, False)])
        self.assertEqual(
            self.live.picture_source(101.0),
            ((sid, 7), self.engine.stream_url(sid, 7, side=True)),
        )

    def test_picture_source_steps_back_to_a_keyframe_segment(self):
        sid = self.held(
            [
                Span(6, 98.0, 101.0, False, start_quality="none"),
                Span(7, 101.0, 102.0, False, start_quality="key"),
                Span(8, 102.0, 104.0, False, start_quality="none"),
            ]
        )
        self.assertEqual(self.live.picture_source(103.0)[0], (sid, 7))

    def test_picture_source_gives_up_past_the_step_back_limit(self):
        self.held(
            [
                Span(0, 0.0, 2.0, False, start_quality="open"),
                Span(1, 2.0, 30.0, False, start_quality="none"),
                Span(2, 30.0, 40.0, False, start_quality="none"),
            ]
        )
        self.assertIsNone(self.live.picture_source(35.0))  # seq 0 is 30 s before seq 2
        self.assertEqual(self.live.picture_source(1.0)[0][1], 0)

    def test_picture_source_is_none_outside_what_is_held(self):
        sid = self.held([Span(7, 100.0, 102.0, False)])
        self.assertIsNone(self.live.picture_source(99.0))
        self.assertIsNone(self.live.picture_source(102.5))  # the open segment: not closed yet
        self.assertEqual(self.live.picture_source(100.0)[0], (sid, 7))

    def test_picture_source_is_none_in_the_server_window_without_a_part(self):
        self.playing(86400.0)
        self.assertIsNone(self.live.picture_source(-300.0))

    def test_picture_source_is_none_without_video(self):
        self.held([Span(7, 100.0, 102.0, False)], video=False)
        self.assertIsNone(self.live.picture_source(101.0))

    def test_picture_source_names_the_part_that_holds_it(self):
        sid, part = self.in_part(-300.0)
        self.assertEqual(
            self.live.picture_source(-297.0),
            ((part, 0), self.engine.stream_url(part, 0, side=True)),
        )
        self.assertEqual(self.live.picture_source(-293.0)[0], (part, 1))
        self.assertEqual(self.live.picture_source(30.0)[0], (sid, 5))  # the ring's own
        self.assertIsNone(self.live.picture_source(-200.0))  # neither holds it

    def test_picture_held_gives_a_buffer_segments_start_and_none_for_a_parts(self):
        # 2.17.11: a picture of the buffer's own segment stands in for the seconds around it
        sid, part = self.in_part(-300.0)
        url = self.engine.stream_url(sid, 5, side=True)
        self.assertEqual(self.live.picture_held(30.0), ((sid, 5), url, 30.0))
        held = self.live.picture_held(-297.0)
        self.assertEqual(held[:2], self.live.picture_source(-297.0))
        self.assertIsNone(held[2])  # the part's: it stands in for nothing
        self.assertIsNone(self.live.picture_held(-200.0))

    def test_picture_held_gives_the_start_of_the_segment_it_stepped_back_to(self):
        sid = self.held(
            [
                Span(7, 101.0, 102.0, False, start_quality="key"),
                Span(8, 102.0, 104.0, False, start_quality="none"),
            ]
        )
        self.assertEqual(self.live.picture_held(103.0)[0], (sid, 7))
        self.assertEqual(self.live.picture_held(103.0)[2], 101.0)

    def test_picture_newest_names_the_buffers_newest_segment_that_starts_with_a_picture(self):
        # 2.17.11: as the buffer grows a picture of it is kept every so often
        sid = self.held(
            [
                Span(6, 98.0, 100.0, False),
                Span(7, 100.0, 102.0, False, start_quality="open"),
                Span(8, 102.0, 104.0, False, start_quality="none"),
            ]
        )
        self.assertEqual(
            self.live.picture_newest(),
            ((sid, 7), self.engine.stream_url(sid, 7, side=True), 100.0),
        )

    def test_picture_newest_looks_back_a_few_segments_only(self):
        spans = [Span(0, 0.0, 2.0, False)]
        spans += [
            Span(n, 2.0 * n, 2.0 * n + 2.0, False, start_quality="none") for n in range(1, 40)
        ]
        self.held(spans)
        self.assertIsNone(self.live.picture_newest())

    def test_picture_newest_is_none_without_video_or_a_buffer(self):
        self.assertIsNone(self.live.picture_newest())  # nothing plays
        self.held([Span(7, 100.0, 102.0, False)], video=False)
        self.assertIsNone(self.live.picture_newest())

    def test_picture_buffer_is_the_buffers_session_from_its_oldest_segment_on(self):
        # 2.17.11: where a kept picture of the buffer may stand in
        sid = self.held([Span(6, 98.0, 100.0, False), Span(7, 100.0, 102.0, False)])
        self.assertEqual(self.live.picture_buffer(98.0), sid)
        self.assertEqual(self.live.picture_buffer(103.5), sid)  # the open segment at live
        self.assertIsNone(self.live.picture_buffer(97.9))  # before it: not the buffer's

    def test_picture_buffer_is_none_in_a_server_part_and_without_video(self):
        sid, part = self.in_part(-300.0)
        self.assertIsNone(self.live.picture_buffer(-297.0))
        self.assertEqual(self.live.picture_buffer(30.0), sid)

    def test_picture_buffer_is_none_without_video_or_a_buffer(self):
        self.assertIsNone(self.live.picture_buffer(1.0))  # nothing plays
        self.held([Span(7, 100.0, 102.0, False)], video=False)
        self.assertIsNone(self.live.picture_buffer(101.0))

    def test_picture_newest_is_the_buffers_while_a_part_plays(self):
        sid, part = self.in_part(-300.0)
        newest = self.live.picture_newest()
        self.assertEqual(newest[0][0], sid)
        self.assertEqual(newest[0][1], self.engine.spans(sid)[-1].seq)
