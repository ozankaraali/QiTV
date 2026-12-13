"""MPEG-TS scanner and keyframe segmenter for the live pipeline (no remuxing).

The segmenter cuts a raw 188-byte transport stream into keyframe-aligned segments. Packets pass
through byte for byte, but for two repairs: a packet cut short is dropped whole, and a PCR that
steps back without the discontinuity_indicator gets it (see `Segmenter._scan`). Each segment
is announced with copies of the latest PAT and PMT packets, which the consumer prepends so that
VLC can start playback at any segment. Its close says how cleanly playback starts there
(`Closed.start_quality`): at an IDR picture, at an intra picture whose leading pictures may
reach behind it (open GOP), or without a keyframe (a forced cut).

Pure logic: no Qt and no I/O, and the wall clock is injected.

Tests: `uv run python -m unittest discover -s tests -p test_ts_segmenter.py` (the module-path
form cannot import `ts_fixtures`).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
import logging
import math
import time
from typing import Callable
import zlib

from services.live.timeline import START_KEY, START_NONE, START_OPEN, StartQuality

logger = logging.getLogger(__name__)

PACKET = 188
SYNC = 0x47

_CLOCK = 90000  # PTS ticks per second
_PTS_MODULO = 1 << 33
_SYNC_BYTE = b"\x47"
_START_CODE = b"\x00\x00\x01"
_PROBE_BYTES = 64 * 1024  # leading input inspected to tell TS from other content
_PROBE_RUN = 5  # consecutive sync bytes at one stride that prove a packet size
_TABLE_LIMIT = 3 * 1024 * 1024  # input allowed before PAT and PMT must be known
_MAX_SECTION = 1024  # PAT and PMT sections are at most 1024 bytes long
_CRC_REPEATS = 3  # identical bad-CRC sections accepted while no valid one has been seen
# Backward PTS steps up to this size are B-frame reordering, not a reset: with RAI on every
# PES a reordered B-frame must not cut a one-frame "discontinuity" segment.
_REORDER_TICKS = _CLOCK
# A PCR never steps back on its PID: one more than this behind the last starts a new clock,
# which VLC takes only with the discontinuity_indicator (more than any PCR jitter).
_PCR_BACK_TICKS = _CLOCK // 10
# A longer forward step between two of the cut PID's PES (pictures) is a timestamp jump, unless
# the stream's own cadence (its previous forward step) is at least half as long (a slideshow's
# stills seconds apart), or it was a gap in real time: the pictures stopped while the source
# went on, so the other timestamps (sound, a PCR) ran on through it, or the stall-free time
# since the last picture explains it, either to within this much (as `ClockJoiner` tells).
# A jump is left out of the timeline (`Segmenter.dropped`); a shorter step, or a gap, stays media.
JUMP_S = 3.0
_JUMP_TICKS = round(JUMP_S * _CLOCK)
_PCR_RUN = 0x2000  # added to a PID (13 bits): the key of its PCRs' run (`Segmenter._cover`)
_SCRAMBLED_PACKETS = 8  # scrambled cut-PID packets that prove scrambling ...
# ... in total within this much real time from the first input (stalls included: under bursty
# input the stall-free clock barely moves), later in a row
_SCRAMBLED_WINDOW_S = 2.0
_STALL_S = 5.0  # a longer pause between feeds is a stalled source: removed from the clock
# A segment's PTS span may pass the forced cut by this much: the cut lands on the first frame at
# or past it (10.01 s at 29.97 fps).
_FORCED_MARGIN = _CLOCK

_VIDEO_TYPES = (0x1B, 0x24, 0x02, 0x01)  # H.264, HEVC, MPEG-2, MPEG-1
_AUDIO_TYPES = (0x03, 0x04, 0x0F, 0x11, 0x81, 0x87)  # MPEG audio, AAC, LATM, AC-3, E-AC-3
_H264 = 0x1B
_HEVC = 0x24
# Results of `_classify`; the positive ones are keyframes to the cut decision.
_IDR = 4
_OPEN = 3
_INTRA = 2
_PARAM = 1
_UNDECIDED = 0
_NOT_KEY = -1
# A segment start whose picture begins beyond the PES's first packet (behind large SEI, say)
# is read on in the PES's next packets, up to this many ES bytes (16 packets).
_LOOK_AHEAD = 16 * 184
# RepeatTrimmer (a restart that re-sends media inside one connection):
_TRIM_BURST_RATE = 1.25  # a burst has settled once a second brings at most this much media
_TRIM_HOLD_S = 4.0  # a new run is held at most this long: VLC plays from its cushion meanwhile
_TRIM_HOLD_BYTES = 48 * 1024 * 1024  # ... and at most this much: a 15 s burst of 25 Mbit/s 4K
_TRIM_MARGIN_S = 0.25  # R is taken this much short: a frame or two repeated beats new ones lost
_TRIM_MIN_S = 2.0  # a smaller R is a backlog that made up its silence (a control's 0.6 s)
_TRIM_RUNS = 2  # a repeat reaches this many runs back: one upstream's crossed another's 9 s run
# A run held this long that brought no burst is let go (a splice at 1x) ...
_TRIM_NO_BURST_S = 0.5
# ... at most this long while VLC has had no new media for at most `_TRIM_SPENT_S` (the
# silence and the wait: it plays from its cushion meanwhile): an encoder seen live paused a
# second after a quick restart, then sent 7-10 s at once, and 0.5 s let them through; after
# a 9 s silence a 2 s wait froze a picture that had run dry.
_TRIM_NO_BURST_LATE_S = 2.0
_TRIM_SPENT_S = 4.0
_TRIM_EXTRA_MAX_S = 15.0  # stay-live asks a restart to take at most this much more (`extra`)
_TRIM_QUICK_S = 1.5  # ... of one this soon after the run before it last brought media
_TRIM_FAR_S = 8.0  # ... or, asked this much (stay-live far behind) ...
_TRIM_WAIT_S = 60.0  # ... and no quick one for this long, of a slower one ...
_TRIM_SLOW_S = 6.0  # ... this soon (a run that comes in waves 5 s apart)
_TRIMS_KEPT = 64  # the latest trims kept for a look (a memory bound)
# ClockJoiner: a junction's packets wait at most this many for its first picture (a few
# hundred milliseconds at 25 Mbit/s); then they pass on as they are.
_CLOCK_PENDING_PACKETS = 4096
# ClockJoiner's forward jumps (a source whose clock leaps ahead inside one connection or one run
# of HLS segments: measured on a public news channel, every PID 13 s ahead between two pictures
# of one 10 s segment, which VLC 3 sat out as a 15 s still, its clock gap limit being 60 s):
# - a picture whose DTS (its PTS without one) steps more than `JUMP_S` past the last picture's,
#   and more than twice the step before it (a slideshow's stills seconds apart are its cadence),
#   jumped (since 2.8.8 also where arrival explains it); what arrival leaves unexplained, for
#   the log: the pictures' media less the arrival (raw TS: the wall clock; HLS: each segment's
#   EXTINF as it begins) against its highest within this much arrival (a raw TS burst of 10 s
#   every 10 s, or a whole HLS segment's EXTINF, raised to 1.5 times it for longer segments);
_JUMP_WINDOW_S = 15.0
# - no step is judged before the pictures went on this much since the window began (the start,
#   a junction, a discontinuity, a step back): their cadence is known by then, and the window
#   holds a whole 10 s HLS segment or raw TS burst to measure arrival against (a still every
#   5 s without sound, in one burst or in 6 s HLS segments, read as a 5 s jump at its first);
_JUMP_HISTORY_TICKS = 10 * _CLOCK
# - any other timestamp that lands more than `JUMP_S` past where its own last one leads (a PCR,
#   sound, a picture's PTS ahead of its DTS) holds what follows for a picture that jumps, while
#   the pictures advance at most this much (the capture's PTS leapt three pictures, 0.08 s,
#   before its DTS);
_JUMP_WAIT_TICKS = 2 * _CLOCK
# - for this much of the pictures' media after the jump, each timestamp takes the old offset or
#   the new, whichever lands nearer its own PID's last (pictures decoded before the jump but
#   shown after it; sound muxed in blocks of 7 s that crossed 2.3 s after the pictures), and
#   then the new offset alone.
_JUMP_SETTLE_TICKS = 10 * _CLOCK
# A longer step inside a run is a clock of its own, which VLC 3 takes by itself (its clock gap
# limit: a new reference) as the segmenter's timeline does: it passes as it came. (At a
# discontinuity one is re-based: `ClockJoiner._decide`.)
_JUMP_MAX_TICKS = 60 * _CLOCK
_PCR, _PTS, _DTS = 0, 1, 2  # a timestamp's kind: each PID's PCRs, PTSs and DTSs run on apart
_PASS, _LEAP, _JUMP, _REWRITE, _BEGIN = (
    0,
    1,
    2,
    3,
    4,
)  # what `ClockJoiner._watched` makes of a packet
_BITREV = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))
_PUSI_NOERR_LUT = bytes(1 if (b & 0xC0) == 0x40 else 0 for b in range(256))
_PUSI_LUT = bytes(1 if (b & 0x40) else 0 for b in range(256))
_AFC_LUT = bytes(1 if (b & 0x20) else 0 for b in range(256))
_SEG_FLAGS_LUT = bytes(1 if (b & 0xE0) else 0 for b in range(256))
_RT_B3_LUT = bytes(0 if (b & 0x30) == 0x10 else 1 for b in range(256))
_NOT_BYTE_LUT = tuple(bytes(0 if b == v else 1 for b in range(256)) for v in range(256))
_NOT_PID_HI_LUT = tuple(bytes(0 if (b & 0xDF) == v else 1 for b in range(256)) for v in range(32))
# ReconnectTrimmer
_REJOIN_TAIL_BYTES = 8 * 1024 * 1024  # output kept to read the last PTS and pictures from
_REJOIN_WINDOW_TICKS = 60 * _CLOCK  # a new connection's PTS this near the old's: one timebase
_REJOIN_KEY_WAIT_TICKS = 2 * _CLOCK  # past the old connection's end, a keyframe is waited for
_REJOIN_WAIT_PACKETS = 4 * _CLOCK_PENDING_PACKETS  # ... with this many packets held at most
# LoopTrimmer (a provider that replays its last seconds while its own source is down):
_LOOP_MIN_S = 2.0  # a replay this long, of pictures at least this far back, is a loop ...
_LOOP_PICTURES = 10  # ... of at least this many distinct pictures (a still repeated is none)
_LOOP_WINDOW_S = 60.0  # the pictures a replay's copy is looked for in ...
_LOOP_WINDOW_PICTURES = 4096  # ... at most this many (60 s at 60 fps fit)
_LOOP_WINDOW_SOUND = 8192  # the latest sound PES (every other PES) kept to tell repeated sound
_LOOP_SOUND_SHARE = 0.9  # a replay's sound repeats too: at least this share of its PES, ...
_LOOP_SOUND_NEW = 4  # ... and no replay once this many of its PES are new
_LOOP_EARLY_TICKS = _CLOCK  # sound this far before a loop's first picture still passes
_LOOP_HOLD_BYTES = 16 * 1024 * 1024  # a run judged is held at most this much (2 s of 64 Mbit/s)
_LOOP_SOUND_WAIT = 64  # other PES that begin while a picture is read: past it, the video stalled
# A loop dropped this long plays again (from a keyframe): a channel that is itself a short loop
# (an off-air card, a promo) must not freeze for good, while the provider outages measured lasted
# 12 s and 90 s.
_LOOP_GIVE_UP_S = 180.0


class Unsupported(Exception):
    """The input cannot be time-shifted.

    `reason` is one of "not MPEG-TS", "unsupported packet size", "no program tables" and
    "scrambled".
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def pts_delta(a: int, b: int) -> int:
    """Wrap-aware `b - a` in 90 kHz ticks: the shortest signed difference modulo 2**33."""
    d = (b - a) % _PTS_MODULO
    return d - _PTS_MODULO if d >= _PTS_MODULO >> 1 else d


@dataclass(frozen=True, slots=True)
class Opened:
    """A segment starts. `header` is the latest PAT packet followed by the PMT packets.

    `wall` (here and in `Closed`) is on the segmenter's stall-free clock (`Segmenter.wall`).
    """

    seq: int
    first_pts: int | None
    header: bytes
    wall: float
    discontinuity: bool


@dataclass(frozen=True, slots=True)
class Data:
    """Packets of the open segment, in input order."""

    payload: bytes


@dataclass(frozen=True, slots=True)
class Closed:
    """A segment ends.

    `next_first_pts` is the PTS where the next segment starts, or the latest PTS at the end of
    the input. Across a PTS jump it is the segment's own first PTS plus the media it holds:
    the old content up to its last frame's end, then the new content up to the cut. It is None
    when that is unknown (no PTS), or beyond the forced cut plus a margin, so that the segment
    is sized by the stall-free wall clock instead.

    `start_quality` is how cleanly playback starts at this segment (the timeline's START_*
    values). It comes with the close because the first picture may begin in a later packet of
    the segment's first PES.
    """

    seq: int
    next_first_pts: int | None
    wall: float
    start_quality: StartQuality = START_KEY


Event = Opened | Data | Closed


@dataclass(slots=True)
class _Look:
    """Reading the open segment's first PES on while its picture is unknown."""

    es: bytearray  # its ES bytes so far
    cc: int  # the continuity counter of the last packet read
    last: bytes  # that packet: a true duplicate repeats it byte for byte
    rai: bool  # the PES's random access indicator


class Segmenter:
    """Cuts a 188-byte MPEG-TS byte stream into keyframe-aligned segments."""

    def __init__(
        self,
        *,
        target_s: float = 2.0,
        forced_s: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._target = round(target_s * _CLOCK)
        self._target_s = target_s
        self._forced = round(forced_s * _CLOCK)
        self._forced_s = forced_s
        self._clock = clock
        # Input framing.
        self._buf = b""
        self._pos = 0  # absolute input offset of _buf[0]
        self._searching = True  # the next packet start must be proven by three sync bytes
        self._flushed: list[Event] = []  # the old input's last packet, after `discontinuity()`
        self._pcrs: dict[int, int] = {}  # the latest PCR base by PID
        self._probe: bytearray | None = bytearray()
        self._started: float | None = None  # the injected clock at the first input
        self._feed_wall: float | None = None  # the injected clock at the latest input
        self._stalled = 0.0  # stalls so far: removed from every wall time used and reported
        self._wall = 0.0  # the stall-free time of the latest input
        # Program tables.
        self._sections: dict[int, tuple[list[bytes], bytearray]] = {}  # partial PSI by PID
        self._accepted: dict[int, bytes] = {}  # last parsed section by PID
        self._crc_valid: set[int] = set()  # PIDs that delivered a section with a valid CRC
        self._bad_crc: dict[int, tuple[bytes, int]] = {}  # repeated bad-CRC section by PID
        self._bad_crc_logged = False
        self._program: int | None = None
        self._pmt_pid: int | None = None
        self._pat = b""
        self._pmt = b""
        self._video_pid: int | None = None
        self._video_type: int | None = None
        self._cut_pid: int | None = None
        # The cut PID.
        self._rai_seen = False
        self._last_pts: int | None = None
        self._latest_pts: int | None = None
        # The cut PID's current content (since the last PTS jump): its furthest PTS and its
        # shortest forward PTS step (one frame), which give where it ends at a jump.
        self._top: int | None = None
        self._frame: int | None = None
        self._cadence: int | None = None  # its latest forward step; None right after a jump
        self._pusi_wall = 0.0  # wall time of the last cut-PID PES start (or cut)
        # Other PIDs' (first PTS, last PTS) since then: media time while the cut PID is quiet.
        self._quiet: dict[int, tuple[int, int]] = {}
        # Since the latest cut-PID PES with a PTS (a picture): its wall time (None before one,
        # and from a discontinuity until the next), and the other timestamps' runs (`_cover`)
        # with how far the furthest went on: what tells a gap in real time from a jump.
        self._picture_wall: float | None = None
        self._runs: dict[int, tuple[int, int]] = {}
        self._covered = 0
        self._scrambled_total = 0
        self._scrambled_run = 0
        # The open segment.
        self._seq = 0
        self._open = False
        self._seg_quality: StartQuality = START_NONE  # how cleanly the open segment starts
        self._look: _Look | None = None  # its first PES read on while its picture is unknown
        self._seg_pts: int | None = None
        self._seg_wall = 0.0
        self._pending = False
        self._jumped = False  # the pending discontinuity came with a PTS jump
        # The segment's media age is measured from this PTS (moved back by the media carried
        # across a jump).
        self._media_ref: int | None = None
        # Across a jump the segment holds parts of two contents: the current content's part
        # starts at `_part_pts`, after `_carried` ticks of earlier media (None when unknown).
        self._part_pts: int | None = None
        self._carried: int | None = 0
        # Forward PTS jumps left out of the timeline, for the caller to take: (the open
        # segment's seq, seconds of its media before the jump or None, seconds left out).
        self.dropped: list[tuple[int, float | None, float]] = []

    @property
    def video_pid(self) -> int | None:
        return self._video_pid

    @property
    def video_type(self) -> int | None:
        """The video PID's stream type from the PMT (H.264 0x1B, HEVC 0x24, ...)."""
        return self._video_type

    @property
    def latest_pts(self) -> int | None:
        return self._latest_pts

    @property
    def open_quality(self) -> StartQuality | None:
        """How cleanly playback starts at the open segment, as known so far (None: none is
        open); its `Closed.start_quality` once it closes (2.1 stage 3: a tune prefers a key)."""
        return self._seg_quality if self._open else None

    @property
    def progress_pts(self) -> int | None:
        """The latest cut-PID PTS on the open segment's own axis, for its live progress: across
        a PTS jump, the segment's first PTS plus the media since. None when unknown."""
        return self._on_segment_axis(self._latest_pts)

    @property
    def wall(self) -> float:
        """The stall-free time of the latest input (0.0 before any): the clock of `Opened.wall`
        and `Closed.wall`. A pause between two inputs longer than `_STALL_S` is a stalled source
        and is removed whole, so it never counts as media time, silence or segment age."""
        return self._wall

    def discontinuity(self) -> None:
        """Mark the next cut as a discontinuity (the source restarted its timestamps).

        The input starts afresh: the old input's last whole packet is taken as it came (its
        events come with the next `feed` or `finish`), a partial packet it left is dropped, and
        the next packet start must be proven again, so no packet joins the two inputs.
        """
        self._flushed += self._flush()
        self._latch()
        self._media_ref = None  # measure the new content's age from its first PTS
        self._look = None  # the rest of the open segment's first PES never comes
        # The step across it is no gap in real time: nothing measured before it tells.
        self._picture_wall = None
        self._runs.clear()
        self._covered = 0
        self._pos += len(self._buf)
        self._buf = b""
        self._searching = True

    def feed(self, chunk: bytes) -> list[Event]:
        """Consume input bytes; raises `Unsupported` for input that cannot be segmented.

        A whole packet at the end of the input waits for the next input's first byte: only a
        sync byte there proves it was not cut short (see `_scan`)."""
        events, self._flushed = self._flushed, []
        if not chunk:
            return events
        if type(chunk) is not bytes:
            chunk = bytes(chunk)
        wall = self._tick()
        if self._probe is not None:
            self._check_probe(chunk)
        data = self._buf + chunk if self._buf else chunk
        if len(data) < PACKET:
            self._buf = data
            return events
        self._scan(data, wall, events)
        return events

    def seed(self, seq: int) -> None:
        """The next segment opened takes number `seq` (2.6: a kept buffer taken back by a later
        helper goes on after its newest); nothing may be open."""
        self._open = False
        self._seq = seq

    def abandon(self) -> None:
        """Forget the open segment without closing it (2.6: the ring could not take it): the
        next segment opened takes its number, and the input starts afresh."""
        self._open = False
        self.discontinuity()

    def finish(self) -> list[Event]:
        """Close the open segment at the end of the input: the last packet goes first (it
        waited for a next input), then the close."""
        events, self._flushed = self._flushed + self._flush(), []
        if not self._open:
            return events
        self._open = False
        pts = self._on_segment_axis(self._latest_pts)
        events.append(Closed(self._seq, pts, self._tick(), self._seg_quality))
        self._seq += 1
        return events

    def _flush(self) -> list[Event]:
        """The input ends: scan the packet held for the next input's sync byte as its last."""
        events: list[Event] = []
        if len(self._buf) >= PACKET and not self._searching:
            self._scan(self._buf, self._wall, events, last=True)
        return events

    def _tick(self) -> float:
        """The stall-free wall time now (see `wall`)."""
        now = self._clock()
        if self._feed_wall is None:
            self._started = now
        elif now - self._feed_wall > _STALL_S:
            self._stalled += now - self._feed_wall
        self._feed_wall = now
        self._wall = now - self._stalled
        return self._wall

    # -- framing ---------------------------------------------------------------------------

    def _check_probe(self, chunk: bytes) -> None:
        probe = self._probe
        if probe is None:
            return
        probe += chunk[: _PROBE_BYTES - len(probe)]
        if len(probe) < _PROBE_BYTES:
            return
        self._probe = None
        window = bytes(probe)
        if _has_stride(window, PACKET):
            return
        if _has_stride(window, 192) or _has_stride(window, 204):
            raise Unsupported("unsupported packet size")
        raise Unsupported("not MPEG-TS")

    def _scan(self, data: bytes, wall: float, events: list[Event], last: bool = False) -> None:
        """Scan whole packets. A packet passes once the next one's sync byte follows it, so
        the input's last packet waits for the next input (`last`: the input ended, it passes
        as it is). A packet the next one does not follow, while a proven packet start (three
        sync bytes 188 apart) lies within its 188 bytes, was cut short (a provider splicing
        two streams): it is dropped whole, never passed on with the next packet's first bytes
        as its tail. A PCR that steps back by more than `_PCR_BACK_TICKS` without the
        discontinuity_indicator gets it, so VLC takes the new clock (ContinuityJoiner does the
        same at an HLS discontinuity). The segmenter rewrites no timestamp (for raw TS,
        `ClockJoiner` re-bases a restarted run's before it)."""
        # The cut PID went quiet while other packets flow: cut at the next PES start of any PID.
        silent = self._open and wall - self._pusi_wall >= self._forced_s
        n = len(data)
        off = 0
        run = 0 if self._open else -1  # start of the packets not yet emitted as Data
        searching = self._searching
        scrambled = self._scrambled_run

        def emit(start: int, stop: int) -> None:
            if 0 <= start < stop:  # (`data` as it is then: a flagged PCR replaces it)
                events.append(Data(data[start:stop]))

        # A reading of the open segment's first PES that the previous input's end interrupted.
        # (No scan starts out of sync while one goes on: `discontinuity()` ends it, and a sync
        # lost within an input ends it as the reading reaches that packet first.)
        if self._look is not None:
            self._read_ahead(data, 0, last)
        cut_pid = self._cut_pid
        pmt_pid = self._pmt_pid
        # Fast path: when synced and tables are known with no scrambling run, use C-stride
        # tables to jump directly over plain video payload packets (non-PUSI, non-AFC, clear).
        if not searching and cut_pid is not None and scrambled == 0:
            safe = n - n % PACKET
            if not last and safe == n:
                safe -= PACKET
            if (
                safe >= 4 * PACKET
                and data[0:safe:PACKET].count(SYNC) == safe // PACKET
                and (last or data[safe] == SYNC)
            ):
                n_pkts = safe // PACKET
                fast_cut = cut_pid
                m1 = data[1:safe:PACKET].translate(_NOT_PID_HI_LUT[fast_cut >> 8])
                m2 = data[2:safe:PACKET].translate(_NOT_BYTE_LUT[fast_cut & 0xFF])
                m3 = data[3:safe:PACKET].translate(_SEG_FLAGS_LUT)
                mask = (
                    int.from_bytes(m1, "little")
                    | int.from_bytes(m2, "little")
                    | int.from_bytes(m3, "little")
                ).to_bytes(n_pkts, "little")
                idx = mask.find(1, 0)
                broke = False
                while idx >= 0:
                    off = idx * PACKET
                    end = off + PACKET
                    b1 = data[off + 1]
                    pid = ((b1 & 0x1F) << 8) | data[off + 2]
                    b3 = data[off + 3]
                    if b3 & 0x20 and data[off + 4] >= 7 and data[off + 5] & 0x10 and not b1 & 0x80:
                        pcr = _pcr_base(data, off + 6)
                        previous = self._pcrs.get(pid)
                        self._pcrs[pid] = pcr
                        if (
                            previous is not None
                            and pts_delta(previous, pcr) < -_PCR_BACK_TICKS
                            and not data[off + 5] & 0x80
                        ):
                            logger.debug(
                                "flagged a PCR %.2f s back", -pts_delta(previous, pcr) / _CLOCK
                            )
                            data = data[: off + 5] + bytes([data[off + 5] | 0x80]) + data[off + 6 :]
                        if pid != cut_pid or not b1 & 0x40:
                            self._cover(pid | _PCR_RUN, pcr)
                    if pid == cut_pid:
                        if not b1 & 0x80:
                            if b3 & 0xC0:
                                scrambled += 1
                                self._scrambled_total += 1
                                self._check_scrambled(scrambled)
                                off = end
                                broke = True
                                break
                            if b1 & 0x40:
                                silent = False
                                cut = self._on_pusi(data[off:end], wall)
                                if cut:
                                    emit(run, off)
                                    events.extend(cut)
                                    run = off
                                    if self._look is not None:
                                        self._read_ahead(data, end, last)
                    else:
                        if pid == 0 or pid == pmt_pid:
                            if not b1 & 0x80:
                                self._on_psi(pid, data[off:end])
                                cut_pid = self._cut_pid
                                pmt_pid = self._pmt_pid
                                if cut_pid != fast_cut:
                                    off = end
                                    broke = True
                                    break
                        elif (b1 & 0xC0) == 0x40:
                            pts = _pes_times(data, off)[0]
                            if pts is not None and not b3 & 0xC0:
                                self._cover(pid, pts)
                            if self._open and (silent or self._media_quiet(pid, pts)):
                                silent = False
                                logger.debug("PID %#x went quiet; cutting at PID %#x", cut_pid, pid)
                                emit(run, off)
                                events.extend(self._cut(None, wall, True))
                                run = off
                    idx = mask.find(1, idx + 1)
                if not broke:
                    off = safe
        while off + PACKET <= n:
            if searching or data[off] != SYNC:
                emit(run, off)
                run = -1
                found = _find_sync(data, off)
                if found < 0:
                    keep = max(off, n - 2 * PACKET)  # a later sync may still start in the tail
                    if keep > off:
                        logger.debug("no packet sync; skipped %d bytes", keep - off)
                    off = keep
                    searching = True
                    if cut_pid is None and self._pos + off >= _TABLE_LIMIT:
                        raise Unsupported("no program tables")
                    break
                if found > off:
                    logger.debug("packet sync regained after %d bytes", found - off)
                off = found
                searching = False
                if self._open:
                    run = off
                continue
            end = off + PACKET
            if end == n and not last:
                break  # the next input's first byte tells whether this packet is whole
            if end < n and data[end] != SYNC:
                # Within the packet's bytes, three sync bytes 188 apart from where a candidate
                # can still be checked; until then the packet waits for more input.
                found = _find_sync(data, off + 1)
                if found < 0 and n - 2 * PACKET < end and not last:
                    break
                if 0 <= found < end:
                    logger.debug("dropped a packet cut short after %d bytes", found - off)
                    emit(run, off)
                    off = found
                    run = off if self._open else -1
                    continue
                # A whole packet with bytes out of sync after it: those are skipped next.
            b1 = data[off + 1]
            pid = ((b1 & 0x1F) << 8) | data[off + 2]
            b3 = data[off + 3]
            if b3 & 0x20 and data[off + 4] >= 7 and data[off + 5] & 0x10 and not b1 & 0x80:
                pcr = _pcr_base(data, off + 6)
                previous = self._pcrs.get(pid)
                self._pcrs[pid] = pcr
                if (
                    previous is not None
                    and pts_delta(previous, pcr) < -_PCR_BACK_TICKS
                    and not data[off + 5] & 0x80
                ):
                    logger.debug("flagged a PCR %.2f s back", -pts_delta(previous, pcr) / _CLOCK)
                    # Once per new clock: a copy with that one bit set.
                    data = data[: off + 5] + bytes([data[off + 5] | 0x80]) + data[off + 6 :]
                if pid != cut_pid or not b1 & 0x40:  # (a picture's own PCR is its own time)
                    self._cover(pid | _PCR_RUN, pcr)
            if pid == cut_pid:
                if not b1 & 0x80:  # with the transport error flag the header is untrusted
                    if b3 & 0xC0:
                        scrambled += 1
                        self._scrambled_total += 1
                        self._check_scrambled(scrambled)
                    else:
                        scrambled = 0
                        if b1 & 0x40:
                            silent = False
                            cut = self._on_pusi(data[off:end], wall)
                            if cut:
                                emit(run, off)
                                events.extend(cut)
                                run = off
                                if self._look is not None:
                                    self._read_ahead(data, end, last)
            else:
                if pid == 0 or pid == pmt_pid:
                    if not b1 & 0x80:
                        self._on_psi(pid, data[off:end])
                        cut_pid = self._cut_pid
                        pmt_pid = self._pmt_pid
                else:
                    if (b1 & 0xC0) == 0x40:  # a PES start without a transport error
                        pts = _pes_times(data, off)[0]
                        if pts is not None and not b3 & 0xC0:
                            self._cover(pid, pts)
                        if self._open and (silent or self._media_quiet(pid, pts)):
                            silent = False
                            logger.debug("PID %#x went quiet; cutting at PID %#x", cut_pid, pid)
                            emit(run, off)
                            events.extend(self._cut(None, wall, True))
                            run = off
                    if cut_pid is None and self._pos + off >= _TABLE_LIMIT:
                        raise Unsupported("no program tables")
            off = end
        emit(run, off)
        self._buf = data[off:]
        self._pos += off
        self._searching = searching
        self._scrambled_run = scrambled

    def _media_quiet(self, pid: int, pts: int | None) -> bool:
        """Whether another PID's PTS (`pts`, of its PES start) advanced `forced_s` since the
        cut PID's last PES start.

        Media time also notices a silent cut PID when the input arrives in bursts. Each PID is
        measured on its own clock, which may be offset, sparse or jump (then it starts over).
        """
        if pts is None:
            return False
        span = self._quiet.get(pid)
        if span is None:
            self._quiet[pid] = (pts, pts)
            return False
        first, last = span
        step = pts_delta(last, pts)
        if step < -_REORDER_TICKS or step > _JUMP_TICKS:
            self._quiet[pid] = (pts, pts)
            return False
        self._quiet[pid] = (first, pts)
        return pts_delta(first, pts) >= self._forced

    def _cover(self, key: int, value: int) -> None:
        """Another timestamp since the latest picture: a PCR (`key` its PID plus `_PCR_RUN`) or
        another PID's PTS (`key` that PID). Its run goes on from its first since the picture
        while each step is at most `JUMP_S` on (or a reordering back): a leap or a reset starts
        it afresh, so a clock that jumped covers nothing. `_covered` is the furthest any ran."""
        run = self._runs.get(key)
        if run is not None:
            first, last = run
            if -_REORDER_TICKS <= pts_delta(last, value) <= _JUMP_TICKS:
                self._runs[key] = (first, value)
                ran = pts_delta(first, value)
                if ran > self._covered:
                    self._covered = ran
                return
        self._runs[key] = (value, value)

    def _in_real_time(self, step: int, wall: float) -> bool:
        """Whether a picture's forward `step` (in ticks, at stall-free `wall`) was a gap in real
        time (the pictures stopped while the source went on), not a timestamp jump: the other
        timestamps ran on through it to within `JUMP_S` of it (as `ClockJoiner` lets a gap the
        sound fills pass), or the stall-free time since the last picture leaves no more of it
        (up to `_JUMP_MAX_TICKS`: a longer step is a clock of its own). A stalled source's
        pause is no such time, and across a discontinuity nothing tells: those stay jumps."""
        since = self._picture_wall
        if since is None:
            return False
        if step - self._covered <= _JUMP_TICKS:
            return True
        return step <= _JUMP_MAX_TICKS and step - (wall - since) * _CLOCK <= _JUMP_TICKS

    def _check_scrambled(self, run: int) -> None:
        """Isolated scrambling bits are corruption; many mean the stream is encrypted: `run` in
        a row, or as many in total within the first `_SCRAMBLED_WINDOW_S` of real time (stalls
        included: bursty HLS barely moves the stall-free clock)."""
        started, now = self._started, self._feed_wall
        early = started is None or now is None or now - started < _SCRAMBLED_WINDOW_S
        if run >= _SCRAMBLED_PACKETS or (early and self._scrambled_total >= _SCRAMBLED_PACKETS):
            raise Unsupported("scrambled")

    # -- keyframes and cuts ----------------------------------------------------------------

    def _on_pusi(self, pkt: bytes, wall: float) -> list[Event] | None:
        rai, pts, es = _pes_start(pkt)
        if es >= PACKET:
            logger.debug("PES header not readable from its first packet")
        self._pusi_wall = wall
        self._quiet.clear()
        if pts is not None:
            last = self._last_pts
            if last is not None:
                step = pts_delta(last, pts)
                cadence = self._cadence
                if step < -_REORDER_TICKS or (
                    cadence is not None
                    and step > max(_JUMP_TICKS, 2 * cadence)
                    and not self._in_real_time(step, wall)
                ):
                    logger.debug("PTS jumped by %.2f s", step / _CLOCK)
                    self._latch()
                    self._carry()
                    if step > 0 and self._open:
                        self._report_jump(last, pts)
                    self._jumped = True
                    self._part_pts = pts
                    # The segment ages by all of its media, not only the new content's.
                    carried = self._carried
                    self._media_ref = pts if carried is None else (pts - carried) % _PTS_MODULO
                    self._top = self._frame = self._cadence = None
                elif step > 0:
                    self._cadence = step
                    if self._frame is None or step < self._frame:
                        self._frame = step
            self._last_pts = pts
            self._latest_pts = pts
            if self._top is None or pts_delta(self._top, pts) > 0:
                self._top = pts
            if self._media_ref is None:
                self._media_ref = pts
            self._picture_wall = wall  # the other timestamps' runs are measured from here
            self._runs.clear()
            self._covered = 0
        if rai:
            self._rai_seen = True
        if not self._open:  # the first segment, or the first after finish(), which left a gap
            ok, kind = self._check_key(rai, pts, pkt, es)
            if ok:
                return self._cut_pes(pkt, rai, es, pts, wall, self._seq > 0, kind)
            return None
        first = self._seg_pts
        if not self._pending and pts is not None and first is not None:
            delta = pts_delta(first, pts)
            if delta >= -_REORDER_TICKS:
                if delta >= self._target:
                    ok, kind = self._check_key(rai, pts, pkt, es)
                    if ok:
                        return self._cut_pes(pkt, rai, es, pts, wall, False, kind)
                if delta >= self._forced:
                    return self._cut_pes(pkt, rai, es, pts, wall, False)
                return None
        # A pending discontinuity, no PTS, or PTS drifted backwards: time the segment by the
        # wall clock, and bound it by media time where PTS exist (feed stalls do not age it).
        elapsed = wall - self._seg_wall
        due = self._pending or elapsed >= self._target_s
        ref = self._media_ref
        aged = elapsed >= self._forced_s or (
            pts is not None and ref is not None and pts_delta(ref, pts) >= self._forced
        )
        if due:
            ok, kind = self._check_key(rai, pts, pkt, es)
            if ok:
                return self._cut_pes(pkt, rai, es, pts, wall, True, kind)
        if aged:
            return self._cut_pes(pkt, rai, es, pts, wall, True)
        return None

    def _latch(self) -> None:
        """Make the next cut a discontinuity. The new content may lack RAI: until it shows
        one, its keyframes are found by their NAL units."""
        self._pending = True
        self._rai_seen = False

    def _carry(self) -> None:
        """At a PTS jump: add the old content's part, up to its last frame's end, to the media
        of the open segment."""
        part_pts, top, frame = self._part_pts, self._top, self._frame
        if self._carried is None or part_pts is None or top is None or frame is None:
            self._carried = None
            return
        part = pts_delta(part_pts, top + frame)
        self._carried = self._carried + part if part >= 0 else None

    def _report_jump(self, last: int, pts: int) -> None:
        """A forward jump the timeline leaves out: from the old content's end (its furthest PTS
        plus a frame; else the last PTS) to `pts`, after the open segment's media so far."""
        top, frame = self._top, self._frame
        end = (top + frame) % _PTS_MODULO if top is not None and frame is not None else last
        carried = self._carried
        offset = carried / _CLOCK if carried is not None else None
        self.dropped.append((self._seq, offset, max(pts_delta(end, pts), 0) / _CLOCK))

    def _on_segment_axis(self, pts: int | None) -> int | None:
        """`pts` of the current content as a PTS on the open segment's own axis: unchanged
        unless a PTS jump is pending, then the segment's first PTS plus its media up to `pts`."""
        if not self._jumped:
            return pts
        first, part_pts, carried = self._seg_pts, self._part_pts, self._carried
        if pts is None or first is None or part_pts is None or carried is None:
            return None
        return (first + carried + max(pts_delta(part_pts, pts), 0)) % _PTS_MODULO

    def _check_key(
        self, rai: bool, pts: int | None, pkt: bytes, es: int
    ) -> tuple[bool, int | None]:
        if self._video_pid is None:  # audio only: every audio PES with a PTS is a cut point
            return pts is not None, None
        kind = _classify(pkt, es, self._video_type)
        if rai:  # trust the flag unless the picture is visibly not a keyframe
            return kind != _NOT_KEY, kind
        return not self._rai_seen and kind > _UNDECIDED, kind

    def _cut_pes(
        self,
        pkt: bytes,
        rai: bool,
        es: int,
        pts: int | None,
        wall: float,
        discontinuity: bool,
        kind: int | None = None,
    ) -> list[Event]:
        """Cut at this cut-PID PES start; its picture tells how cleanly the segment starts."""
        events = self._cut(pts, wall, discontinuity)
        if self._video_pid is None:  # audio only: no keyframes (START_NONE)
            return events
        if kind is None:
            kind = _classify(pkt, es, self._video_type)
        quality = _quality(kind, rai)
        if quality is not None:
            self._seg_quality = quality
            return events
        # The picture starts beyond this packet: read on in the PES's next packets (the scan
        # calls `_read_ahead`). Until it is found, a random access point (RAI) or parameter
        # sets count as an open start.
        self._seg_quality = START_OPEN if rai or kind == _PARAM else START_NONE
        if es < PACKET:
            self._look = _Look(bytearray(pkt[es:]), pkt[3] & 0x0F, pkt, rai)
        return events

    def _read_ahead(self, data: bytes, off: int, last: bool = False) -> None:
        """Read the open segment's first PES on in `data` from the packet at `off`, until its
        picture is known or `_LOOK_AHEAD` ES bytes were read. The packets are only peeked at
        (the scan forwards them as usual), and when the input ends first the reading goes on
        with the next input: the scan's loop over every packet pays nothing. As in the scan, a
        packet counts once the next one's sync byte follows it (the input's last waits for the
        next input, unless it is the `last`).

        The reading ends, keeping the first packet's fallback, wherever its bytes could belong
        to another picture: at the next PES start, at a lost packet sync or a packet the next
        one does not follow, and at damage on the cut PID (a transport error, scrambling bits,
        a continuity counter that skips, or a repeated counter on a packet that is no true
        duplicate).
        """
        look = self._look
        if look is None:
            return
        cut_pid = self._cut_pid
        n = len(data)
        while off + PACKET < n or (last and off + PACKET == n):
            if data[off] != SYNC or (off + PACKET < n and data[off + PACKET] != SYNC):
                break
            b1 = data[off + 1]
            if ((b1 & 0x1F) << 8) | data[off + 2] == cut_pid:
                b3 = data[off + 3]
                if b1 & 0x80 or b3 & 0xC0:  # a transport error, or scrambled
                    break
                if b3 & 0x10:  # a payload (adaptation-only packets keep the counter)
                    end = off + PACKET
                    cc = b3 & 0x0F
                    if cc == look.cc:  # a true duplicate is skipped (ISO 13818-1, 2.4.3.3)
                        if data[off:end] != look.last:
                            break
                    elif cc != (look.cc + 1) & 0x0F or b1 & 0x40:  # a lost packet, or the next PES
                        break
                    else:
                        look.cc, look.last = cc, data[off:end]
                        start = off + (5 + data[off + 4] if b3 & 0x20 else 4)
                        if start < end:
                            look.es += data[start:end]
                            kind = _classify(look.es, 0, self._video_type)
                            quality = _quality(kind, look.rai)
                            if quality is not None:
                                self._seg_quality = quality
                                self._look = None
                                return
                            if len(look.es) >= _LOOK_AHEAD:
                                break
            off += PACKET
        else:
            return  # the input ended first
        self._look = None  # the fallback stays

    def _cut(self, pts: int | None, wall: float, discontinuity: bool) -> list[Event]:
        events: list[Event] = []
        if self._open:
            end = pts
            if discontinuity:
                # Across a PTS jump the next PTS says nothing about this segment: its end is
                # its first PTS plus the media it holds. Without PTS, or beyond the forced cut,
                # it is sized by wall time.
                end = self._on_segment_axis(pts)
                first = self._seg_pts
                if (
                    end is None
                    or first is None
                    or not 0 < pts_delta(first, end) <= self._forced + _FORCED_MARGIN
                ):
                    end = None
            events.append(Closed(self._seq, end, wall, self._seg_quality))
            self._seq += 1
        events.append(Opened(self._seq, pts, self._pat + self._pmt, wall, discontinuity))
        self._open = True
        self._seg_quality = START_NONE  # a cut without a cut-PID PES (`_cut_pes` learns more)
        self._look = None
        self._seg_pts = pts
        self._seg_wall = wall
        self._pusi_wall = wall
        self._quiet.clear()
        self._pending = False
        self._jumped = False
        self._media_ref = pts
        self._part_pts = pts
        self._carried = 0
        if discontinuity:  # the content may change here: learn again whether it uses RAI
            self._rai_seen = False
        return events

    # -- program tables --------------------------------------------------------------------

    def _on_psi(self, pid: int, pkt: bytes) -> None:
        afc = (pkt[3] >> 4) & 3
        if not afc & 1:
            return
        start = 5 + pkt[4] if afc & 2 else 4
        if start >= PACKET:
            logger.debug("skipped a PSI packet with an oversized adaptation field")
            return
        if pkt[1] & 0x40:
            pointer = pkt[start]
            begin = start + 1 + pointer
            pending = self._sections.pop(pid, None)
            if pending is not None and pointer:  # the pointer bytes end the previous section
                pending[0].append(pkt)
                pending[1].extend(pkt[start + 1 : min(begin, PACKET)])
                self._collect(pid, *pending)
                self._sections.pop(pid, None)
            if begin >= PACKET or pkt[begin] == 0xFF:
                if begin >= PACKET:
                    logger.debug("skipped a PSI packet whose pointer field overruns it")
                return
            self._collect(pid, [pkt], bytearray(pkt[begin:]))
            return
        pending = self._sections.get(pid)
        if pending is not None:
            pending[0].append(pkt)
            pending[1].extend(pkt[start:])
            self._collect(pid, *pending)

    def _collect(self, pid: int, packets: list[bytes], body: bytearray) -> None:
        if len(body) >= 3:
            total = 3 + (((body[1] & 0x0F) << 8) | body[2])
            if total > _MAX_SECTION:
                logger.debug("skipped a PSI section of %d bytes on PID %#x", total, pid)
                self._sections.pop(pid, None)
                return
            if len(body) >= total:
                self._sections.pop(pid, None)
                self._on_section(pid, bytes(body[:total]), packets)
                return
        self._sections[pid] = (packets, body)

    def _on_section(self, pid: int, section: bytes, packets: list[bytes]) -> None:
        if section == self._accepted.get(pid):  # a repeat: only refresh the packet copies
            if pid == 0:
                self._pat = b"".join(packets)
            else:
                self._pmt = b"".join(packets)
            return
        crc_ok = _crc32(section) == 0
        if not crc_ok and not self._tolerate_bad_crc(pid, section):
            return
        if len(section) < 12 or not section[5] & 1:  # truncated, or not yet applicable
            return
        if pid == 0 and section[0] == 0x00:
            accepted = self._on_pat(section, packets)
        elif pid == self._pmt_pid and section[0] == 0x02:
            accepted = self._on_pmt(section, packets)
        else:
            return
        if accepted:
            self._accepted[pid] = section
            if crc_ok:
                self._crc_valid.add(pid)

    def _tolerate_bad_crc(self, pid: int, section: bytes) -> bool:
        """Some muxers write wrong CRCs: until a valid section arrives on this PID, accept a
        section repeated identically `_CRC_REPEATS` times (as FFmpeg tolerates bad CRCs)."""
        if pid in self._crc_valid:
            logger.debug("skipped a PSI section with a bad CRC on PID %#x", pid)
            return False
        last, count = self._bad_crc.get(pid, (b"", 0))
        count = count + 1 if section == last else 1
        self._bad_crc[pid] = (section, count)
        if count < _CRC_REPEATS:
            logger.debug("PSI section with a bad CRC on PID %#x (seen %d times)", pid, count)
            return False
        if not self._bad_crc_logged:
            self._bad_crc_logged = True
            logger.info("Accepting program tables with a bad CRC repeated %d times", count)
        return True

    def _on_pat(self, section: bytes, packets: list[bytes]) -> bool:
        end = len(section) - 4
        for i in range(8, end - 3, 4):
            program = (section[i] << 8) | section[i + 1]
            if program:  # program 0 points at the network table
                pmt_pid = ((section[i + 2] & 0x1F) << 8) | section[i + 3]
                break
        else:
            logger.debug("skipped a PAT without programs")
            return False
        if pmt_pid in (0, 0x1FFF):
            logger.debug("skipped a PAT with an invalid PMT PID")
            return False
        self._pat = b"".join(packets)
        if (program, pmt_pid) != (self._program, self._pmt_pid):
            if self._pmt_pid is not None:
                logger.debug("program map moved to PID %#x", pmt_pid)
                self._sections.pop(self._pmt_pid, None)
                self._accepted.pop(self._pmt_pid, None)
            self._program = program
            self._pmt_pid = pmt_pid
        return True

    def _on_pmt(self, section: bytes, packets: list[bytes]) -> bool:
        if ((section[3] << 8) | section[4]) != self._program:
            return False
        end = len(section) - 4
        i = 12 + (((section[10] & 0x0F) << 8) | section[11])
        video: tuple[int, int] | None = None
        audio: int | None = None
        while i + 5 <= end:
            stream_type = section[i]
            es_pid = ((section[i + 1] & 0x1F) << 8) | section[i + 2]
            if video is None and stream_type in _VIDEO_TYPES:
                video = (es_pid, stream_type)
            elif audio is None and stream_type in _AUDIO_TYPES:
                audio = es_pid
            i += 5 + (((section[i + 3] & 0x0F) << 8) | section[i + 4])
        if video is not None:
            self._video_pid, self._video_type = video
            cut_pid: int | None = video[0]
        elif audio is not None:
            self._video_pid = self._video_type = None
            cut_pid = audio
        else:
            logger.debug("skipped a PMT without supported video or audio")
            return False
        self._pmt = b"".join(packets)
        if cut_pid != self._cut_pid:
            if self._cut_pid is not None:
                logger.debug("cut PID moved from %#x to %#x", self._cut_pid, cut_pid)
            self._cut_pid = cut_pid
            self._rai_seen = False
            self._look = None
        return True


class ContinuityJoiner:
    """Joins separately packaged TS segments (HLS) so each PID's continuity counter runs on.

    Some CDNs package every HLS segment on its own, each PID's counter (PAT's and PMT's too)
    restarting at 0. Joined as they are, VLC sees a counter break on every PID at every
    segment, drops its reference clock and discards late pictures (measured on a public
    channel, 2.0.2). Here the counters continue each PID's last one (ISO 13818-1, 2.4.3.3):
    an adaptation-only packet takes the previous value; the first packet with a payload of a
    PID in a segment takes the next one, and the PID's later payload packets in the segment
    the same shift. A well-formed segment then runs on exactly, and a loss or a repeated
    packet inside one stays as it came. A PID's first counter ever stays; null packets and packets
    with the transport error flag are left alone. Only the counter nibble changes, but for one flag:
    after `discontinuity()` (a real HLS discontinuity, whose counters run on too), the first packet
    carrying a PCR gets the adaptation field's discontinuity_indicator, so VLC takes the new time
    base. A segment out of packet sync passes through from where it lost sync.

    Per segment: `segment()`, then `feed()` its bytes (whole packets come back; a partial one
    is held), then `end()` (the partial packet held, as it came). `counters` are each PID's
    last counter already passed on before the first segment (a join in mid-stream).
    """

    def __init__(self, counters: dict[int, int] | None = None) -> None:
        self._last: dict[int, int] = dict(counters or {})  # PID -> its last counter passed on
        self._shift: dict[int, int] = {}  # PID -> what this segment adds to its counters
        self._held = b""
        self._lost = False  # out of packet sync: the rest of the segment passes through
        self._flag_pcr = False

    @property
    def counters(self) -> dict[int, int]:
        """Each PID's last counter passed on (a copy)."""
        return dict(self._last)

    def segment(self) -> None:
        """A segment starts: each PID's shift is found afresh from its first packet."""
        self._shift.clear()
        self._held = b""
        self._lost = False

    def discontinuity(self) -> None:
        """A real discontinuity comes before the next bytes: flag the first PCR after it."""
        self._flag_pcr = True

    def feed(self, data: bytes) -> bytes:
        if self._lost:
            return data
        data = self._held + data if self._held else data
        whole = len(data) - len(data) % PACKET
        self._held = data[whole:]
        if not whole:
            return b""
        out: bytearray | None = None
        last_map = self._last
        shift_map = self._shift
        flag_pcr = self._flag_pcr
        for at in range(0, whole, PACKET):
            if data[at] != SYNC:
                self._lost = True
                self._flag_pcr = flag_pcr
                rest, self._held = bytes(data[at:]), b""
                return (bytes(out[:at]) if out is not None else data[:at]) + rest
            b1 = data[at + 1]
            b3 = data[at + 3]
            pid = ((b1 & 0x1F) << 8) | data[at + 2]
            afc = (b3 >> 4) & 3
            if b1 & 0x80 or pid == 0x1FFF or afc == 0:
                continue
            orig_cc = b3 & 0x0F
            last = last_map.get(pid)
            if not afc & 1:  # adaptation only: the previous value
                cc = orig_cc if last is None else last
            else:
                shift = shift_map.get(pid)
                if shift is None:
                    shift = 0 if last is None else (last + 1 - orig_cc) & 0x0F
                    shift_map[pid] = shift
                cc = (orig_cc + shift) & 0x0F
            if cc != orig_cc:
                if out is None:
                    out = bytearray(data[:whole])
                out[at + 3] = (b3 & 0xF0) | cc
            last_map[pid] = cc
            if flag_pcr and afc & 2 and data[at + 4] and data[at + 5] & 0x10:
                if out is None:
                    out = bytearray(data[:whole])
                out[at + 5] |= 0x80
                flag_pcr = False
        self._flag_pcr = flag_pcr
        return bytes(out) if out is not None else data[:whole]

    def end(self) -> bytes:
        """The segment ended: the partial packet held, as it came."""
        held, self._held = self._held, b""
        return held


@dataclass(frozen=True, slots=True)
class Rejoin:
    """A reconnect `ReconnectTrimmer` found in the source's own timebase, and what it dropped.

    `offset` is the input offset where the new connection began; `step_s` how far its first
    picture lies from the furthest one before it (negative: it re-sent that much); `dropped`
    the input ranges left out ((offset, bytes)).
    """

    offset: int
    step_s: float
    dropped: tuple[tuple[int, int], ...]

    @property
    def dropped_bytes(self) -> int:
        return sum(size for _, size in self.dropped)


class ReconnectTrimmer:
    """Drops what a raw TS source sends again after a reconnect, in the timebase it had.

    One provider stalls for 9-14 s every 30-60 s; the helper's stall timeout reconnects, and
    the new connection starts at the provider's last keyframe 2-4 s back with the old
    connection's timestamps, so the ring held that stretch twice and it played twice. After
    `reconnect()` the new connection's packets wait for its first video PES with a PTS
    (`_CLOCK_PENDING_PACKETS` at most). It re-sends when that PTS lies at most
    `_REJOIN_WINDOW_TICKS` before the furthest video PTS passed on (modulo 2**33) and its first
    packet's picture bytes are those of the picture passed on with that PTS (a restart's new
    clock may land there too, its picture never matches). Then the picture is dropped up to
    the furthest PTS; past it, it goes on at a keyframe that comes within
    `_REJOIN_KEY_WAIT_TICKS` (the pictures before it dropped too), else at the first picture
    past it (a long GOP or intra refresh: the decoder goes on from the old connection's
    pictures, the same ones), the packets after that picture held meanwhile (a RAI picture
    whose first packet cannot tell is read on in its PES's next packets: `_trim_key`). Every
    other PES PID (the sound) goes on at its first PES after that PID's furthest PTS, a PCR on
    a PID of its own only once past that PID's furthest one, and the tables pass. What a cut
    connection passes goes through `ContinuityJoiner` until the next reconnect, so the
    counters run on (about a microsecond a packet). A new connection that resumes after the
    old one, one in another timebase (a reset: `RepeatTrimmer`'s and the segmenter's, as
    before), one that re-sends further back than the tail holds, and a program without a
    picture pass untouched, as does everything before the first reconnect: the PTS, PCRs,
    pictures and counters before a reconnect are read from the last `_REJOIN_TAIL_BYTES`
    passed on, so bytes pass as they come, at no cost per packet. The program's video PID and
    type are the caller's (the segmenter's).
    """

    def __init__(self, *, program: Callable[[], tuple[int | None, int | None]]) -> None:
        self._program = program
        self._tail: deque[bytes] = deque()  # the latest output, `_REJOIN_TAIL_BYTES` or more
        self._tail_size = 0
        self._joiner: ContinuityJoiner | None = None  # for a cut connection
        self._pos = 0  # the input offset of the next byte fed
        self._armed = False  # a reconnect came: its connection is judged
        self._buf = b""  # while armed: bytes not yet judged (a partial packet)
        self._searching = False
        self._pending: list[tuple[int, bytes]] | None = None  # (offset, packet) before a picture
        self._video: int | None = None
        self._video_type: int | None = None
        self._top: dict[int, int] = {}  # each PES PID's furthest PTS before the reconnect
        self._counters: dict[int, int] = {}  # each PID's last counter before it
        self._pcr_top: dict[int, int] = {}  # each PID's furthest PCR before it
        self._pictures: dict[int, bytes] = {}  # the picture bytes of each video PES start, by PTS
        self._keep: dict[int, bool] = {}  # PES PIDs: whether the PES being read passes
        self._resumed: set[int] = set()  # PIDs that pass for good
        # From the first picture past the furthest PTS (its PTS: `_past`) while a keyframe is
        # waited for: (offset, packet, passes; None: a video packet, decided by the wait).
        self._waiting: list[tuple[int, bytes, bool | None]] | None = None
        self._past = 0
        # While waiting: a RAI picture read on (`_trim_key`), its index in `_waiting`, its PTS.
        self._look: _Look | None = None
        self._look_at = 0
        self._look_pts = 0
        self._after = 0  # packets judged since the picture resumed
        self._at = 0  # where the connection began
        self._step = 0.0
        self._dropped: list[tuple[int, int]] = []
        self.rejoins: deque[Rejoin] = deque(maxlen=_TRIMS_KEPT)

    def feed(self, chunk: bytes) -> bytes:
        """Take input bytes; return what passes on."""
        if not self._armed:
            self._pos += len(chunk)
            return self._out(chunk)
        base = self._pos - len(self._buf)
        self._pos += len(chunk)
        data = self._buf + chunk if self._buf else chunk
        kept: list[bytes] = []
        n = len(data)
        off = 0
        searching = self._searching
        while off + PACKET <= n and self._armed:
            if searching or data[off] != SYNC:
                found = _find_sync(data, off)
                if found < 0:
                    junk = max(off, n - 2 * PACKET)  # a later sync may still start in the tail
                    self._drop(base + off, junk - off)
                    off, searching = junk, True
                    break
                self._drop(base + off, found - off)
                off, searching = found, False
                continue
            self._judge(data[off : off + PACKET], base + off, kept)
            off += PACKET
        if self._armed:
            self._buf, self._searching = data[off:], searching
        else:
            kept.append(data[off:])
            self._buf = b""
        return self._out(b"".join(kept))

    def reconnect(self) -> bytes:
        """A reconnect comes next: what is held passes on as it came (the segmenter drops a
        partial packet), and the next connection is judged against what passed on."""
        out = self._release()
        self._arm()
        return out

    def finish(self) -> bytes:
        """The input ended: what is held passes on as it came."""
        return self._release()

    def _release(self) -> bytes:
        kept: list[bytes] = []
        if self._waiting is not None:
            self._end_wait(kept)
        held = b"".join(kept) + b"".join(p for _, p in self._pending or ()) + self._buf
        self._pending, self._buf = None, b""
        if self._armed:
            self._close()
        out = self._out(held)
        if self._joiner is not None:  # the next connection's counters are its own again
            out += self._joiner.end()
            self._joiner = None
        return out

    def _out(self, data: bytes) -> bytes:
        """Pass `data` on (through the joiner once one runs), keeping the tail."""
        if self._joiner is not None and data:
            data = self._joiner.feed(data)
        if data:
            self._tail.append(data)
            self._tail_size += len(data)
            while self._tail_size - len(self._tail[0]) >= _REJOIN_TAIL_BYTES:
                self._tail_size -= len(self._tail.popleft())
        return data

    def _arm(self) -> None:
        video, video_type = self._program()
        times = _last_times(b"".join(self._tail), video)
        self._top, self._counters, self._pictures, self._pcr_top = times
        self._armed = video is not None and video in self._top
        self._video, self._video_type = video, video_type
        self._pending = [] if self._armed else None
        self._searching = True
        self._keep, self._resumed, self._waiting = {}, set(), None
        self._look = None
        self._after = 0
        self._at, self._step, self._dropped = self._pos, 0.0, []

    def _judge(self, pkt: bytes, at: int, kept: list[bytes]) -> None:
        """Hold a packet until the first picture's PTS tells the timebase, then pass or drop
        it (and those held)."""
        pending = self._pending
        if pending is not None:
            pending.append((at, pkt))
            if (pkt[1] & 0xC0) == 0x40 and ((pkt[1] & 0x1F) << 8 | pkt[2]) == self._video:
                pts = _pes_times(pkt, 0)[0]
                if pts is not None:
                    self._decide(pts, pending, kept)
            elif len(pending) >= _CLOCK_PENDING_PACKETS:  # no picture in reach: as it came
                self._pending = None
                self._armed = False
                kept.extend(packet for _, packet in pending)
            return
        self._cut(pkt, at, kept)
        if self._video in self._resumed:
            self._after += 1
            dropping = any(not keep for pid, keep in self._keep.items() if pid not in self._resumed)
            if not dropping or self._after >= _CLOCK_PENDING_PACKETS:
                self._close()

    def _decide(self, pts: int, pending: list[tuple[int, bytes]], kept: list[bytes]) -> None:
        assert self._video is not None
        self._pending = None
        step = pts_delta(self._top[self._video], pts)
        self._step = step / _CLOCK
        first = pending[-1][1]
        if (
            abs(step) > _REJOIN_WINDOW_TICKS
            or step <= 0
            and self._pictures.get(pts) != first[_pes_start(first)[2] :]
        ):  # another timebase (or a re-send beyond the tail): not this stage's
            self._armed = False
            kept.extend(packet for _, packet in pending)
            return
        if step > 0:
            self._resumed.add(self._video)  # the picture goes on after the old one's
            judged = [self._passes(packet) for _, packet in pending]
            if all(judged):
                self._armed = False  # it resumes where the old connection ended: untouched
                kept.extend(packet for _, packet in pending)
                return
            self._joiner = ContinuityJoiner(self._counters)
            for (at, packet), keep in zip(pending, judged):
                self._place(packet, at, keep, kept)
            return
        self._joiner = ContinuityJoiner(self._counters)
        for at, packet in pending:
            self._cut(packet, at, kept)

    def _cut(self, pkt: bytes, at: int, kept: list[bytes]) -> None:
        """Pass or drop a packet of a connection that re-sends (or hold it: `_wait`)."""
        if self._waiting is not None:
            self._wait(pkt, at, kept)
            return
        keep = self._passes(pkt)
        if self._waiting is not None:  # this picture, the first past the furthest, begins it
            self._waiting.append((at, pkt, None))
        else:
            self._place(pkt, at, keep, kept)

    def _passes(self, pkt: bytes) -> bool:
        """Whether a packet of the new connection passes: other PES from their first after
        their PID's furthest PTS, a PCR of its own PID past that PID's furthest, everything
        else (the tables, null packets); the picture from a keyframe after its furthest PTS
        (the first picture after it begins the wait for one: `_wait`)."""
        b1 = pkt[1]
        pid = ((b1 & 0x1F) << 8) | pkt[2]
        if pid in self._resumed or b1 & 0x80 or pid == 0x1FFF:
            return True
        if b1 & 0x40:
            if not _starts_pes(pkt, 0):
                return True  # a section: the tables pass
            pts = _pes_times(pkt, 0)[0]
            top = self._top.get(pid)
            after = pts is not None and top is not None and pts_delta(top, pts) > 0
            if pid == self._video:
                if after:
                    assert pts is not None
                    rai, _, es = _pes_start(pkt)
                    key = _trim_key(pkt, rai, es, self._video_type)
                    if not key:
                        self._waiting, self._past = [], pts  # `_judge` holds it from here
                        if key is None:  # its next packets tell (`_wait`)
                            self._look, self._look_at, self._look_pts = _starting_look(pkt), 0, pts
                        return False
            elif top is None:
                after = True  # a PID without a PTS before: nothing to repeat
            elif pts is None:
                after = self._keep.get(pid, False)
            if after:
                self._resumed.add(pid)
                return True
            self._keep[pid] = False
            return False
        if pid not in self._top and pkt[3] & 0x20 and pkt[4] >= 7 and pkt[5] & 0x10:
            top = self._pcr_top.get(pid)  # a PCR of its own: the old connection's clock again?
            if top is not None and self._video not in self._resumed:
                return pts_delta(top, _pcr_base(pkt, 6)) > 0
        return self._keep.get(pid, pid not in self._top)  # as its PES (a section passes)

    def _wait(self, pkt: bytes, at: int, kept: list[bytes]) -> None:
        """Past the furthest PTS: hold the packets until a keyframe comes in time (the
        pictures before it go) or none did (from the first picture past it on, they pass)."""
        waiting = self._waiting
        assert waiting is not None and self._video is not None
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        if pid != self._video:
            waiting.append((at, pkt, self._passes(pkt)))
        else:
            look = self._look
            if look is not None:  # a RAI picture read on
                key = _key_on(look, pkt, 0, self._video_type)
                if key:  # a keyframe after all: the pictures before it go
                    self._end_wait(kept, self._look_at)
                    kept.append(pkt)
                    return
                if key is False:
                    self._look = None
                    if pts_delta(self._past, self._look_pts) > _REJOIN_KEY_WAIT_TICKS:
                        self._end_wait(kept)  # none in time: from the first past it on
                        kept.append(pkt)
                        return
            pts = _pes_times(pkt, 0)[0] if (pkt[1] & 0xC0) == 0x40 else None
            if pts is not None:
                rai, _, es = _pes_start(pkt)
                after = pts_delta(self._top[self._video], pts) > 0
                key = _trim_key(pkt, rai, es, self._video_type) if after else False
                if key:
                    self._end_wait(kept, len(waiting))  # a keyframe in time: those before go
                    kept.append(pkt)
                    return
                if key is None:  # its next packets tell
                    self._look, self._look_at = _starting_look(pkt), len(waiting)
                    self._look_pts = pts
                elif pts_delta(self._past, pts) > _REJOIN_KEY_WAIT_TICKS:
                    self._end_wait(kept)  # none in time: from the first past it on
                    kept.append(pkt)
                    return
            waiting.append((at, pkt, None))
        if len(waiting) >= _REJOIN_WAIT_PACKETS:
            self._end_wait(kept)

    def _end_wait(self, kept: list[bytes], start: int = 0) -> None:
        """The wait ends: the held packets pass or go as judged, the pictures from the
        `start`-th held packet on; the picture passes from here."""
        waiting, self._waiting = self._waiting or [], None
        self._look = None
        assert self._video is not None
        self._resumed.add(self._video)
        for k, (at, packet, keep) in enumerate(waiting):
            self._place(packet, at, k >= start if keep is None else keep, kept)

    def _place(self, pkt: bytes, at: int, keep: bool, kept: list[bytes]) -> None:
        if keep:
            kept.append(pkt)
        else:
            self._drop(at, PACKET)

    def _drop(self, at: int, size: int) -> None:
        if size <= 0:
            return
        dropped = self._dropped
        if dropped and dropped[-1][0] + dropped[-1][1] == at:
            dropped[-1] = (dropped[-1][0], dropped[-1][1] + size)
        else:
            dropped.append((at, size))

    def _close(self) -> None:
        """The connection is judged: from here its bytes pass as they come."""
        self._armed = False
        if self._joiner is None and not self._dropped:
            return
        rejoin = Rejoin(self._at, self._step, tuple(self._dropped))
        self.rejoins.append(rejoin)
        logger.info(
            "A reconnect resumed %.1f s from where the old connection was: %d bytes dropped.",
            rejoin.step_s,
            rejoin.dropped_bytes,
        )


def _last_times(
    data: bytes, video: int | None
) -> tuple[dict[int, int], dict[int, int], dict[int, bytes], dict[int, int]]:
    """Each PES PID's furthest PTS (of its latest run: a step back over `_REORDER_TICKS`
    starts it over), each PID's last continuity counter, the picture bytes in the first packet
    of each `video` PES by PTS, and each PID's furthest PCR (as the PTS), in `data` from its
    first sync."""
    top: dict[int, int] = {}
    counters: dict[int, int] = {}
    pictures: dict[int, bytes] = {}
    pcrs: dict[int, int] = {}
    n = len(data)
    off = _find_sync(data, 0)
    while 0 <= off and off + PACKET <= n:
        if data[off] != SYNC:
            off = _find_sync(data, off)
            continue
        b1, b3 = data[off + 1], data[off + 3]
        if not b1 & 0x80:
            pid = ((b1 & 0x1F) << 8) | data[off + 2]
            if b3 & 0x10 and pid != 0x1FFF:
                counters[pid] = b3 & 0x0F
            if b3 & 0x20 and data[off + 4] >= 7 and data[off + 5] & 0x10:
                pcr = _pcr_base(data, off + 6)
                last = pcrs.get(pid)
                if last is None or not -_REORDER_TICKS <= pts_delta(last, pcr) <= 0:
                    pcrs[pid] = pcr
            if b1 & 0x40:
                pts = _pes_times(data, off)[0]
                if pts is not None:
                    last = top.get(pid)
                    if last is None or not -_REORDER_TICKS <= pts_delta(last, pts) <= 0:
                        top[pid] = pts
                    if pid == video:
                        pkt = data[off : off + PACKET]
                        pictures[pts] = pkt[_pes_start(pkt)[2] :]
        off += PACKET
    return top, counters, pictures, pcrs


@dataclass(frozen=True, slots=True)
class Trim:
    """A new run `RepeatTrimmer` held after a timestamp restart, and what became of it.

    `offset` is the input offset where the run began (its first PCR or PES that stepped back,
    or the flagged packets right before it); `held_at` and `released_at` the clock then.
    `excess_s` is R (None without media before the restart to measure from). `dropped_s` is
    the media left out from the run's start (to a keyframe), `dropped` the input ranges left
    out ((offset, bytes)), both empty when it went on untouched; `extra_s` how much of it went
    beyond R's reach because stay-live asked (2.8.5, `RepeatTrimmer.extra`). `reason`:
    "dropped", "small" (R and what was asked below `_TRIM_MIN_S`), "no keyframe" (none in
    reach), "no burst" (none came: released early), "first" (no media before it to measure
    from), "no pictures" (a program without pictures: released at once), "reconnect" or "end"
    (released before its burst settled, untouched).
    """

    offset: int
    held_at: float
    released_at: float
    excess_s: float | None
    dropped_s: float
    dropped: tuple[tuple[int, int], ...]
    reason: str
    extra_s: float = 0.0

    @property
    def dropped_bytes(self) -> int:
        return sum(size for _, size in self.dropped)


class RepeatTrimmer:
    """Drops what a raw TS source sends twice when it restarts its clock in one connection.

    One provider's restream restarts its muxer every 15-60 s without closing the connection:
    PTS and PCR start over, and after a silence of 1-3 s the new run arrives in a burst that
    re-sends seconds already sent (byte for byte, or the same scenes from another encoder), so
    the live edge runs ahead of the wall clock by up to 25 s a minute.

    A new run may begin where a PCR steps back by more than `_PCR_BACK_TICKS` on its PID, or a
    PES of any PID steps back by more than `_REORDER_TICKS` (with the flagged packets right
    before it, its first tables): from there it is held. It is a restart once both the PCR and
    the video PTS stepped back from the clock before it; if either goes on instead, it was
    none and the bytes pass on as they came, as they do when that is not known within
    `_TRIM_HOLD_S` (judged on reads and ticks alike) or `_CLOCK_PENDING_PACKETS` (pictures
    that stopped while the sound and the PCR restarted). A program without pictures (a radio
    channel: AAC with its PCR on the sound's PID) has its sound's PTS judged instead, the first
    PES that comes of a PID that had one before; such a restart has no media to measure R by,
    and passes on at once, untouched, as a run of its own ("no pictures"; once it was never
    confirmed, and the sound was held until the new PCR caught up with the old one or 4096
    packets were held: up to a minute of silence on a low-rate AAC channel). A restart is held
    until its burst settled (a second brought at most `_TRIM_BURST_RATE` s of media),
    `_TRIM_HOLD_S` passed or `_TRIM_HOLD_BYTES` are held, all judged as input arrives, and
    while a source sends nothing on the caller's `tick()`. R, how far the
    restart moved the media ahead of the wall clock, is media minus clock where the burst
    settled (else at the release), less media minus clock where the old run last brought media
    (before the silence: a burst that only makes up its silence is R 0), less `_TRIM_MARGIN_S`.
    A run without media before it to measure from is released at once, and so is one whose
    first `_TRIM_NO_BURST_S` brought no burst (a splice at real time). When R is at least
    `_TRIM_MIN_S`, the run is dropped up to its last keyframe at or before R, and no further
    than the media of the last `_TRIM_RUNS` runs (a repeat reaches no further back): a short
    repeat stays rather than new media go, so a run with a keyframe every 10 s may keep most of
    it. From that keyframe the picture goes on, the sound and every other PES from its PES at
    or after the keyframe's time (wherever it lies in the bytes), and the tables from their
    next section.

    Stay-live may ask the next quick restart to take `extra` seconds more (2.8.5): the
    provider measured restarts every ~20 s; those that come within a second of the run
    before (`_TRIM_QUICK_S`) re-send 7-12 s of re-encoded pictures while R, from the arrival
    alone, sees 4-5 s (the rest comes at real time, from an encoder further behind), and
    those after a longer silence repeat little or nothing. The live edge ran ahead of the
    clock by 4-8 s a minute, and stay-live jumped back to live every minute or two. Taken at
    a quick restart, the seconds it is behind go where the run hides a repeat (it is that
    repeat that goes, at a cut the stream has anyway): the held run is held on until it
    brought R plus the extra (at most `_TRIM_HOLD_S` plus the extra: VLC has that much
    cushion more, or stay-live would not ask), a run without a burst included, and dropped
    to its last keyframe within. What was asked when a restart is confirmed is that
    restart's (an ask that comes or goes while it is held is the next one's), and taken once
    (`extra` goes back to 0, `steered` counts it); a slower restart takes nothing (`quick`
    counts the restarts that could), but as a fallback: far behind (`_TRIM_FAR_S`) with no
    quick restart for `_TRIM_WAIT_S`, one within `_TRIM_SLOW_S` takes the ask less its
    silence beyond a quick one's (VLC played that much of its cushion meanwhile). The
    provider once sent no quick restart for over two minutes, and stay-live jumped; a cut
    at a slower restart skips new pictures where a quick one's drops a repeat, so it waits
    first. A reconnect takes nothing.

    Every restart held passes on as a piece of its own: a new run starts between two pieces
    (`ClockJoiner` re-bases it there, the segmenter cuts it a segment). With `join_counters`
    (when no `ClockJoiner` follows) what passes on after a drop goes through `ContinuityJoiner`:
    counters run on and the first PCR gets the discontinuity_indicator. A reconnect
    (`discontinuity()`), a stall and backlog without a restart, and a forward jump pass
    untouched. Whole packets are judged as the segmenter does (a read's last packet waits for
    the next read), and a packet cut short is dropped here already (`cut_short`). Pure logic:
    the clock and the program's video PID and type (the segmenter's) are the caller's.
    """

    def __init__(
        self,
        *,
        program: Callable[[], tuple[int | None, int | None]],
        clock: Callable[[], float] = time.monotonic,
        join_counters: bool = True,
    ) -> None:
        self._program = program
        self._clock = clock
        self._join_counters = join_counters
        self._buf = b""
        self._pos = 0  # the input offset of _buf[0]
        self._searching = True  # the next packet start must be proven by three sync bytes
        self._pcrs: dict[int, int] = {}  # each PID's latest PCR base
        self._pts: dict[int, int] = {}  # each PES PID's latest PTS
        self._frame = _CLOCK // 25  # the shortest forward PTS step seen: a frame
        # The run being read, passed on or held: its first and furthest video PTS, after
        # `_done` seconds of the runs before it.
        self._first: int | None = None
        self._top: int | None = None
        self._run_ticks = 0
        self._done = 0.0
        # Media minus clock where the run passed on last brought media (its furthest PTS).
        self._ahead: float | None = None
        self._noted: int | None = None  # the furthest PTS `_ahead` was taken at
        self._counters: dict[int, int] = {}  # each PID's last counter passed on
        self._joiner: ContinuityJoiner | None = None  # with join_counters, from the first drop
        # The held run: its bytes from where it began, where that was in the input, and when.
        self._held: bytearray | None = None
        self._held_pos = 0
        self._held_at = 0.0
        self._held_counters: dict[int, int] = {}
        # Until it is a restart: the clock before it (each PID's PCR, the video PTS; without
        # pictures each PES PID's PTS) and what stepped back so far.
        self._confirmed = False
        self._ref_pcrs: dict[int, int] = {}
        self._ref_video: int | None = None
        self._ref_sound: dict[int, int] | None = None  # without pictures: each PES PID's
        self._pcr_back = False
        # The new run's first video PTS (without pictures, its sound's), once it stepped back.
        self._video_back: int | None = None
        self._release_now: str | None = None  # released at the end of this read, untouched
        # (offset in the held bytes, PTS, sure) of keyframes; not sure: a RAI picture its first
        # packet left undecided (`_trim_key`), read on in the held bytes if it is in reach
        self._keys: list[tuple[int, int, bool]] = []
        self._samples: list[tuple[float, float]] = []  # (clock, media held)
        self._before: float | None = None  # media minus clock before the silence
        self._settle: tuple[float, float] | None = None  # (clock, media held) where it settled
        self._runs: deque[float] = deque(maxlen=_TRIM_RUNS)  # the media of the latest runs
        # Seconds stay-live asks the next quick restart to take beyond R (set by the
        # session); the restarts so far, the quick ones, and those that took some of what was
        # asked.
        self.extra = 0.0
        self.restarts = 0
        self.quick = 0
        self.steered = 0
        self._quick_held = False  # the held restart came within `_TRIM_QUICK_S`
        self._latched = 0.0  # what the held restart takes of what was asked at its confirm
        self._asked = 0.0  # ... and what was asked then
        self._quick_at: float | None = None  # when the last quick restart came
        self._noted_at: float | None = None  # when the run passed on last brought media
        self.trims: deque[Trim] = deque(maxlen=_TRIMS_KEPT)
        self.cut_short: deque[tuple[int, int]] = deque(maxlen=_TRIMS_KEPT)  # (offset, bytes)

    @property
    def holding(self) -> bool:
        return self._held is not None

    def feed(self, chunk: bytes) -> list[bytes]:
        """Take input bytes; return what passes on (see the class docstring for the pieces)."""
        now = self._clock()
        pieces = [b""]
        video_pid, video_type = self._program()
        data = self._buf + chunk if self._buf else bytes(chunk)
        n = len(data)
        off = start = 0  # the next packet to read; the first byte not yet passed on or held
        searching = self._searching
        flags: list[tuple[int, int, int | None]] = []  # flagged packets in a row (_run_begins)
        if not searching and self._held is None and video_pid is not None and video_pid != 0x1FFF:
            safe = n - n % PACKET
            if safe == n:
                safe -= PACKET
            if (
                safe >= 4 * PACKET
                and data[0:safe:PACKET].count(SYNC) == safe // PACKET
                and data[safe] == SYNC
            ):
                n_pkts = safe // PACKET
                m1 = data[1:safe:PACKET].translate(_NOT_PID_HI_LUT[video_pid >> 8])
                m2 = data[2:safe:PACKET].translate(_NOT_BYTE_LUT[video_pid & 0xFF])
                m3 = data[3:safe:PACKET].translate(_RT_B3_LUT)
                mask = (
                    int.from_bytes(m1, "little")
                    | int.from_bytes(m2, "little")
                    | int.from_bytes(m3, "little")
                ).to_bytes(n_pkts, "little")
                rt_counters = self._counters
                prev_idx = 0
                idx = mask.find(1, 0)
                broke = False
                while idx >= 0:
                    if idx > prev_idx:
                        rt_counters[video_pid] = data[(idx - 1) * PACKET + 3] & 0x0F
                    off = idx * PACKET
                    end = off + PACKET
                    b1, b3 = data[off + 1], data[off + 3]
                    if not b1 & 0x80:
                        pid = ((b1 & 0x1F) << 8) | data[off + 2]
                        pcr = None
                        if b3 & 0x20 and data[off + 4]:
                            if data[off + 5] & 0x80:
                                if flags and flags[-1][0] + PACKET != off:
                                    flags.clear()
                                flags.append((off, pid, rt_counters.get(pid)))
                            if data[off + 4] >= 7 and data[off + 5] & 0x10:
                                pcr = _pcr_base(data, off + 6)
                        pts = _pes_times(data, off)[0] if b1 & 0x40 else None
                        if pcr is not None or pts is not None:
                            start = self._timed(
                                now, data, off, start, pieces, pid, pcr, pts, video_pid, flags
                            )
                            if pid == video_pid and pts is not None and self._held is not None:
                                if self._confirmed:
                                    self._advance(pts)
                                    rai, _, es = _pes_start(data[off:end])
                                    key = _trim_key(data[off:end], rai, es, video_type)
                                    if key is not False:
                                        self._keys.append(
                                            (len(self._held) + off - start, pts, bool(key))
                                        )
                            if pid == video_pid and pts is not None and self._held is None:
                                self._advance(pts)
                            if pcr is not None:
                                self._pcrs[pid] = pcr
                            if pts is not None:
                                self._pts[pid] = pts
                        if b3 & 0x10 and pid != 0x1FFF:
                            c_map = self._counters if self._held is None else self._held_counters
                            c_map[pid] = b3 & 0x0F
                    prev_idx = idx + 1
                    if self._held is not None:
                        off = end
                        broke = True
                        break
                    idx = mask.find(1, prev_idx)
                if not broke:
                    if n_pkts > prev_idx:
                        rt_counters[video_pid] = data[(n_pkts - 1) * PACKET + 3] & 0x0F
                    off = safe
        while off + PACKET <= n:
            if searching or data[off] != SYNC:
                found = _find_sync(data, off)
                if found < 0:
                    off, searching = max(off, n - 2 * PACKET), True
                    break
                off, searching = found, False
                continue
            end = off + PACKET
            if end == n:
                break  # the next input's first byte tells whether this packet is whole
            if data[end] != SYNC:
                found = _find_sync(data, off + 1)
                if found < 0 and n - 2 * PACKET < end:
                    break
                if 0 <= found < end:  # cut short: dropped whole, as the segmenter would
                    self._put(data[start:off], pieces)
                    self.cut_short.append((self._pos + off, found - off))
                    off = start = found
                    continue
            b1, b3 = data[off + 1], data[off + 3]
            if b1 & 0x80:  # with the transport error flag the header is untrusted
                off = end
                continue
            pid = ((b1 & 0x1F) << 8) | data[off + 2]
            pcr = None
            if b3 & 0x20 and data[off + 4]:
                if data[off + 5] & 0x80:  # discontinuity_indicator
                    if flags and flags[-1][0] + PACKET != off:
                        flags.clear()
                    counters = self._counters if self._held is None else self._held_counters
                    flags.append((off, pid, counters.get(pid)))
                if data[off + 4] >= 7 and data[off + 5] & 0x10:
                    pcr = _pcr_base(data, off + 6)
            pts = _pes_times(data, off)[0] if b1 & 0x40 else None
            if pcr is not None or pts is not None:
                start = self._timed(now, data, off, start, pieces, pid, pcr, pts, video_pid, flags)
                if pid == video_pid and pts is not None and self._held is not None:
                    if self._confirmed:
                        self._advance(pts)
                        rai, _, es = _pes_start(data[off:end])
                        key = _trim_key(data[off:end], rai, es, video_type)
                        if key is not False:
                            self._keys.append((len(self._held) + off - start, pts, bool(key)))
                if pid == video_pid and pts is not None and self._held is None:
                    self._advance(pts)
                if pcr is not None:
                    self._pcrs[pid] = pcr
                if pts is not None:
                    self._pts[pid] = pts
            if b3 & 0x10 and pid != 0x1FFF:  # after _timed: the packet may begin a held run
                counters = self._counters if self._held is None else self._held_counters
                counters[pid] = b3 & 0x0F
            off = end
        self._put(data[start:off], pieces)
        self._buf = data[off:]
        self._pos += off
        self._searching = searching
        if self._held is not None and self._confirmed:
            self._samples.append((now, self._run_media()))
            reason = self._release_now or self._due(now)
            if reason is not None:
                self._release(now, pieces, reason or None)
        elif self._held is not None:
            self._unjudged(now, pieces)
        elif self._first is not None:
            self._note(now)
        return pieces

    def _timed(
        self,
        now: float,
        data: bytes,
        off: int,
        start: int,
        pieces: list[bytes],
        pid: int,
        pcr: int | None,
        pts: int | None,
        video_pid: int | None,
        flags: list[tuple[int, int, int | None]],
    ) -> int:
        """A packet carrying a PCR or starting a PES: where a run may begin, be judged, or a
        held one meet the next restart. Returns where the bytes not yet placed start."""
        last_pcr = self._pcrs.get(pid)
        last_pts = self._pts.get(pid)
        back = (
            pcr is not None and last_pcr is not None and pts_delta(last_pcr, pcr) < -_PCR_BACK_TICKS
        ) or (
            pts is not None and last_pts is not None and pts_delta(last_pts, pts) < -_REORDER_TICKS
        )
        if back and (self._held is None or self._confirmed):
            begin = self._run_begins(off, start, flags)
            self._put(data[start:begin], pieces)
            start = begin
            if self._held is not None:  # the next restart while one is held
                self._samples.append((now, self._run_media()))
                self._release(now, pieces, self._release_now)
            self._suspect(now, self._pos + begin, video_pid)
            for at in range(begin, off, PACKET):
                if data[at + 3] & 0x10:
                    self._held_counters[((data[at + 1] & 0x1F) << 8) | data[at + 2]] = (
                        data[at + 3] & 0x0F
                    )
        if self._held is not None and not self._confirmed:
            if pcr is not None and pid in self._ref_pcrs:
                if pts_delta(self._ref_pcrs[pid], pcr) < -_PCR_BACK_TICKS:
                    self._pcr_back = True
                else:  # the PCR goes on: no restart after all
                    return self._abandon(data, off, start, pieces)
            sound = self._ref_sound
            judged = pid == video_pid or (sound is not None and pid in sound)
            if judged and pts is not None and self._video_back is None:
                ref = self._ref_video if sound is None else sound[pid]  # (without pictures)
                if ref is None or pts_delta(ref, pts) >= -_REORDER_TICKS:
                    return self._abandon(data, off, start, pieces)
                self._video_back = pts
            if self._video_back is not None and (self._pcr_back or not self._ref_pcrs):
                self._confirm(now)
            elif len(self._held) + off - start >= _CLOCK_PENDING_PACKETS * PACKET:
                return self._abandon(data, off, start, pieces)
        return start

    def _run_begins(self, off: int, start: int, flags: list[tuple[int, int, int | None]]) -> int:
        """Where a run whose clock steps back at `off` begins: at the flagged packets in a row
        right before it, when this read still has them (a restarted muxer flags its first
        tables, then its first PCR), so they go with it; their counters are taken back."""
        begin = off
        counters = self._counters if self._held is None else self._held_counters
        for at, pid, previous in reversed(flags):
            if at == begin - PACKET and at >= start:
                begin = at
                if previous is None:
                    counters.pop(pid, None)
                else:
                    counters[pid] = previous
        return begin

    def _suspect(self, now: float, offset: int, video_pid: int | None) -> None:
        """A PCR or a PES stepped back: a new run may begin here; hold it until judged."""
        self._held = bytearray()
        self._held_pos, self._held_at = offset, now
        self._held_counters = {}
        self._confirmed = False
        self._ref_pcrs = dict(self._pcrs)
        self._ref_video = self._pts.get(video_pid) if video_pid is not None else None
        self._ref_sound = dict(self._pts) if video_pid is None else None
        # From here each PID's steps are the new run's own (its first PES steps back from the
        # old run's, as expected).
        self._pcrs.clear()
        self._pts.clear()
        self._pcr_back = False
        self._video_back = None
        self._release_now = None
        self._keys = []

    def _abandon(self, data: bytes, off: int, start: int, pieces: list[bytes]) -> int:
        """No restart after all: what was held passes on as it came."""
        held, self._held = self._held, None
        assert held is not None
        self._put(bytes(held) + data[start:off], pieces)
        self._counters.update(self._held_counters)
        return off

    def _unjudged(self, now: float, pieces: list[bytes]) -> None:
        """A held run not yet judged a restart: held `_TRIM_HOLD_S`, as long as a restart may
        be, it passes on as it came (a picture that never came to judge it by)."""
        if now - self._held_at >= _TRIM_HOLD_S:
            logger.debug("a held run passed on unjudged after %.1f s", now - self._held_at)
            self._abandon(b"", 0, 0, pieces)

    def _confirm(self, now: float) -> None:
        """A restart: the old run ends where the new one began."""
        assert self._video_back is not None
        self._confirmed = True
        if self._ref_sound is not None:  # without pictures there is no R to measure
            self._before, self._quick_held = None, False
            self._samples, self._settle = [(self._held_at, 0.0)], None
            self._release_now = "no pictures"
            return
        self._before = self._ahead  # as noted at an earlier read's end: before the silence
        silence = math.inf if self._noted_at is None else self._held_at - self._noted_at
        self._quick_held = silence <= _TRIM_QUICK_S + 1e-9
        # What stay-live asks now is this restart's: a later ask is the next one's.
        asked = self._asked = min(max(0.0, self.extra), _TRIM_EXTRA_MAX_S)
        quick_at = -math.inf if self._quick_at is None else self._quick_at
        if self._quick_held:
            self._latched, self._quick_at = asked, self._held_at
        elif (
            asked >= _TRIM_FAR_S
            and self._held_at - quick_at >= _TRIM_WAIT_S - 1e-9
            and silence <= _TRIM_SLOW_S + 1e-9
        ):
            self._latched = asked - (silence - _TRIM_QUICK_S)  # the fallback (see the class)
        else:
            self._latched = 0.0
        self._runs.append(self._run_media())
        self._done += self._runs[-1]
        self._first = self._top = self._video_back
        self._run_ticks = 0
        self._samples = [(self._held_at, 0.0)]
        self._settle = None
        if self._before is None:
            self._release_now = "first"  # nothing to measure it from

    def tick(self) -> list[bytes]:
        """Time passed without input (a source that pauses): a held restart is judged as a
        read would judge it, so one whose hold is due (settled: its media stood still, or the
        cap) passes on now, not with the next read or the reconnect after the pause; and so
        does a held run not yet judged a restart once it was held `_TRIM_HOLD_S`."""
        pieces = [b""]
        if self._held is None:
            return pieces
        now = self._clock()
        if not self._confirmed:
            self._unjudged(now, pieces)
            return pieces
        self._samples.append((now, self._run_media()))
        reason = self._release_now or self._due(now)
        if reason is not None:
            self._release(now, pieces, reason or None)
        return pieces

    def discontinuity(self) -> list[bytes]:
        """A reconnect comes next: what is held passes on untouched, and so does the partial
        packet left (the segmenter drops it); no restart is looked for across it."""
        pieces = self._end("reconnect")
        self._searching = True
        self._pcrs.clear()
        self._pts.clear()
        self._runs.append(self._run_media())
        self._done += self._runs[-1]
        self._first = self._top = None
        self._run_ticks = 0
        if self._joiner is not None:
            self._joiner.segment()  # the counters run on across it, too
        return pieces

    def finish(self) -> list[bytes]:
        """The input ended: what is held passes on untouched."""
        return self._end("end")

    def _end(self, reason: str) -> list[bytes]:
        pieces = [b""]
        if self._held is not None:
            if self._confirmed:
                self._release(self._clock(), pieces, reason)
            else:
                self._abandon(b"", 0, 0, pieces)
        self._put(self._buf, pieces)
        self._pos += len(self._buf)
        self._buf = b""
        if self._joiner is not None:
            pieces[-1] += self._joiner.end()
        return pieces

    def _advance(self, pts: int) -> None:
        if self._first is None or self._top is None:
            self._first = self._top = pts
            self._run_ticks = 0
            return
        step = pts_delta(self._top, pts)
        if step > 0:
            self._frame = min(self._frame, step) if step < _CLOCK else self._frame
            self._top = pts
            self._run_ticks += step

    def _run_media(self) -> float:
        """Seconds of the current run from its first PTS to its furthest, plus a frame."""
        if self._first is None or self._top is None:
            return 0.0
        return (self._run_ticks + self._frame) / _CLOCK

    def _note(self, now: float) -> None:
        """Media passed on minus clock, taken when the run's media went further (before a
        silence it is where the old run last brought media)."""
        if self._top is not None and self._top != self._noted:
            self._noted, self._noted_at = self._top, now
            self._ahead = self._done + self._run_media() - now

    def _extra(self) -> float:
        """What stay-live asked of this restart beyond R, as it was when the restart was
        confirmed (0 without a baseline, or for a slower restart but as the fallback)."""
        return 0.0 if self._before is None else self._latched

    def _due(self, now: float) -> str | None:
        """Why to release now: "" for a settled burst or a cap (R decides), "no burst" when
        the first `_TRIM_NO_BURST_S` brought none (up to `_TRIM_NO_BURST_LATE_S` while VLC
        has had no new media for at most `_TRIM_SPENT_S`, a run without a burst yet held on
        meanwhile: one may come late); None to hold on (with `extra` asked: until the run
        brought R and that much more)."""
        assert self._held is not None
        held_for = now - self._held_at
        extra = self._extra()
        if held_for >= _TRIM_HOLD_S + extra or len(self._held) >= _TRIM_HOLD_BYTES:
            return ""
        media = self._run_media()
        if self._before is not None:
            excess = self._done + media - now - self._before - _TRIM_MARGIN_S
            noted = self._held_at if self._noted_at is None else self._noted_at
            spent = _TRIM_SPENT_S - (self._held_at - noted)  # what the wait may take of it
            wait = min(_TRIM_NO_BURST_LATE_S, max(_TRIM_NO_BURST_S, spent))
            if held_for < wait:
                if excess < _TRIM_MIN_S and held_for >= _TRIM_NO_BURST_S:
                    # No burst yet, and no settling either (it may come late; with `extra`
                    # asked a settle point taken now would measure R as 0 and keep it).
                    return None
            elif not extra:
                earlier = [m for at, m in self._samples if at <= now - wait]
                gained = media - earlier[-1] if earlier else media
                if excess < _TRIM_MIN_S and gained <= wait * _TRIM_BURST_RATE:
                    return "no burst"
        earlier_samples = [sample for sample in self._samples if sample[0] <= now - 1.0]
        if earlier_samples and media - earlier_samples[-1][1] <= _TRIM_BURST_RATE:
            if self._settle is None:
                self._settle = earlier_samples[-1]
            if extra:
                assert self._before is not None
                settled, settled_media = self._settle
                excess = self._done + settled_media - settled - self._before - _TRIM_MARGIN_S
                needed = max(0.0, min(excess, sum(self._runs))) + extra
                if media < needed + self._frame / _CLOCK - 1e-9:
                    return None  # what was asked has not come yet (at real time, after R)
            return ""
        return None

    def _put(self, data: bytes, pieces: list[bytes]) -> None:
        """Hold `data`, or pass it on (through the joiner once one runs)."""
        if not data:
            return
        if self._held is not None:
            self._held += data
        else:
            pieces[-1] += self._joiner.feed(data) if self._joiner is not None else data

    def _release(self, now: float, pieces: list[bytes], reason: str | None = None) -> None:
        """Pass the held run on as a piece of its own: from its last keyframe in reach when R
        allows, else whole."""
        held, first = self._held, self._first
        assert held is not None
        self._held = None
        excess = None
        if self._before is not None:
            settled, media = self._settle or (now, self._run_media())
            excess = self._done + media - settled - self._before - _TRIM_MARGIN_S
        drop: tuple[int, int] | None = None  # (offset in the held bytes, PTS) of the keyframe
        extra = self._extra() if reason is None else 0.0
        repeat = max(0.0, min(excess or 0.0, sum(self._runs)))  # what R's reach is
        if reason is None:
            assert first is not None  # (a run without pictures has none: it goes untouched)
            reach = repeat + extra
            video_type = self._program()[1]
            keys = [key for key in self._keys if 0 < pts_delta(first, key[1]) <= reach * _CLOCK]
            if excess is None or max(0.0, excess) + extra < _TRIM_MIN_S:
                reason = "small"
            else:  # the last in reach (one its first packet left undecided, once read on)
                for at, pts, sure in reversed(keys):
                    if sure or _read_on(held, at, video_type):
                        reason, drop = "dropped", (at, pts)
                        break
                else:
                    reason = "no keyframe"
        ranges: list[tuple[int, int]] = []
        if drop is None:
            kept = bytes(held)
            self._counters.update(self._held_counters)
        else:
            at, pts = drop
            kept = _kept_from(bytes(held), at, pts, self._program()[0], self._held_pos, ranges)
            self._first = pts  # what passed on of the run starts here
            if first is not None:
                self._run_ticks = max(0, self._run_ticks - max(0, pts_delta(first, pts)))
        joiner = self._joiner
        if self._join_counters and drop is not None:
            if joiner is None:
                joiner = self._joiner = ContinuityJoiner(self._counters)
            else:
                pieces[-1] += joiner.end()
            joiner.segment()
            joiner.discontinuity()
        if joiner is not None:
            kept = joiner.feed(kept)
        pieces.append(kept)  # a new run starts here
        dropped_s = 0.0 if drop is None or first is None else pts_delta(first, drop[1]) / _CLOCK
        # Where the run last brought media, as passed on: the baseline for the next restart.
        final = self._samples[-1][1] if self._samples else 0.0
        arrived = next((at for at, media in self._samples if media >= final), now)
        self._ahead, self._noted = self._done + final - dropped_s - arrived, self._top
        taken = max(0.0, dropped_s - repeat) if extra else 0.0
        self.restarts += 1
        if self._quick_held:
            self.quick += 1
        self._noted_at = arrived  # (the run's last media as passed on)
        if taken:
            self.steered += 1
            if min(max(0.0, self.extra), _TRIM_EXTRA_MAX_S) == self._asked:
                self.extra = 0.0  # taken: stay-live asks afresh (a newer ask is the next's)
        trim = Trim(
            self._held_pos, self._held_at, now, excess, dropped_s, tuple(ranges), reason, taken
        )
        self.trims.append(trim)
        logger.info(
            "A stream restart was held %.1f s: R %s s, %.1f s dropped%s (%s).",
            now - self._held_at,
            "-" if excess is None else f"{excess:.1f}",
            dropped_s,
            (
                f", {taken:.1f} s of it for stay-live{'' if self._quick_held else ' (slower)'}"
                if taken
                else ""
            ),
            reason,
        )


def _trim_key(pkt: bytes | bytearray, rai: bool, es: int, video_type: int | None) -> bool | None:
    """Whether a video PES start is a picture VLC can start decoding at: an IDR or an open
    intra picture, or with RAI an intra picture or parameter sets. None with RAI where its first
    packet cannot tell (its picture lies behind a large SEI, say): its PES's next packets tell,
    read on as the segmenter reads them (`_key_on`). Some muxers flag RAI on every PES, and with
    a caption or HDR SEI over ~150 bytes on every picture a trim taken at a P picture's RAI
    broke the picture until the next IDR."""
    kind = _classify(pkt, es, video_type) if es < PACKET else _UNDECIDED
    if rai and kind == _UNDECIDED:
        return None
    return kind in (_IDR, _OPEN) or (rai and kind in (_INTRA, _PARAM))


def _starting_look(pkt: bytes | bytearray) -> _Look:
    """Reading on the RAI picture a video PES start `pkt` begins (`_trim_key` gave None)."""
    es = _pes_start(pkt)[2]
    return _Look(bytearray(pkt[es:]), pkt[3] & 0x0F, bytes(pkt[:PACKET]), True)


def _key_on(look: _Look, data: bytes | bytearray, off: int, video_type: int | None) -> bool | None:
    """The next packet on the PID of a RAI picture `_trim_key` left undecided (at `off` in
    `data`): whether the picture is a keyframe once known, None while not. As
    `Segmenter._read_ahead` reads on: it is none once its bytes show a picture that is not
    intra; it is one, as its RAI says, where its PES ends first (the next PES start, damage, a
    lost or repeated counter on a packet that is no true duplicate) or `_LOOK_AHEAD` bytes
    tell nothing."""
    b1, b3 = data[off + 1], data[off + 3]
    if b1 & 0x80 or b1 & 0x40 or b3 & 0xC0:  # a transport error, the next PES, scrambled
        return True
    if not b3 & 0x10:
        return None  # adaptation only: the counter stays
    end = off + PACKET
    cc = b3 & 0x0F
    if cc == look.cc:  # a true duplicate is skipped
        return None if data[off:end] == look.last else True
    if cc != (look.cc + 1) & 0x0F:
        return True
    look.cc, look.last = cc, bytes(data[off:end])
    start = off + (5 + data[off + 4] if b3 & 0x20 else 4)
    if start < end:
        look.es += data[start:end]
        kind = _classify(look.es, 0, video_type)
        if kind == _NOT_KEY:
            return False
        if kind not in (_UNDECIDED, _PARAM):
            return True
    return True if len(look.es) >= _LOOK_AHEAD else None


def _read_on(data: bytes | bytearray, at: int, video_type: int | None) -> bool:
    """Whether the RAI picture whose PES starts in the packet at `at` in `data` (`_trim_key`
    gave None) is a keyframe, its PES read on in the packets after it (`_key_on`); one where
    `data` ends or loses packet sync first."""
    look = _starting_look(data[at : at + PACKET])
    pid = ((data[at + 1] & 0x1F) << 8) | data[at + 2]
    off = at + PACKET
    while off + PACKET <= len(data) and data[off] == SYNC:
        if ((data[off + 1] & 0x1F) << 8) | data[off + 2] == pid:
            key = _key_on(look, data, off, video_type)
            if key is not None:
                return key
        off += PACKET
    return True


def _kept_from(
    data: bytes,
    at: int,
    key_pts: int,
    video_pid: int | None,
    offset: int,
    ranges: list[tuple[int, int]],
) -> bytes:
    """What of a held run (`data`) goes on from its keyframe (its first packet at `at`, its
    PTS `key_pts`): the picture from the keyframe's packet on (pictures shown before it stay:
    they may carry parameter sets the next ones need); every other PES (the sound) from its
    PES at or after the keyframe's time, wherever it lies in the bytes; the tables and other
    sections from their next start after the keyframe. Each packet left out is added to
    `ranges` at its input offset (`data` begins at `offset`), adjacent ones as one range."""
    kept: list[bytes] = []
    keep_pes: dict[int, bool] = {}  # PES PIDs: whether the PES being read stays
    started: set[int] = set()  # section PIDs past their first start after the keyframe
    n = len(data)
    pos = 0
    while pos + PACKET <= n and data[pos] == SYNC:
        b1, b3 = data[pos + 1], data[pos + 3]
        pid = ((b1 & 0x1F) << 8) | data[pos + 2]
        keep = pos >= at
        if b3 & 0x10 and not b1 & 0x80 and pid != 0x1FFF:
            if b1 & 0x40:
                pts = _pes_times(data, pos)[0]
                if pts is not None or _starts_pes(data, pos):
                    if pts is None or pid == video_pid:  # the picture: from the keyframe on
                        decision = pos >= at
                    else:
                        decision = pts_delta(key_pts, pts) >= 0
                    keep_pes[pid] = decision
                    keep = decision
                elif pos >= at:
                    started.add(pid)
            elif pid in keep_pes:
                keep = keep_pes[pid]
            elif pid not in started:
                keep = False  # a section's continuation whose start went with the dropped part
        if keep:
            kept.append(data[pos : pos + PACKET])
        elif ranges and ranges[-1][0] + ranges[-1][1] == offset + pos:
            ranges[-1] = (ranges[-1][0], ranges[-1][1] + PACKET)
        else:
            ranges.append((offset + pos, PACKET))
        pos += PACKET
    kept.append(data[pos:])
    return b"".join(kept)


def _starts_pes(data: bytes | bytearray, off: int) -> bool:
    """Whether the payload of the unit-start packet at `off` begins a PES."""
    afc = (data[off + 3] >> 4) & 3
    start = off + 4 + (1 + data[off + 4] if afc & 2 else 0)
    return start + 4 <= off + PACKET and data[start : start + 3] == _START_CODE


@dataclass(frozen=True, slots=True)
class Loop:
    """A replay `LoopTrimmer` dropped, from its first picture (`offset`, an input offset) until
    new content came.

    `back_s` is how far back the copy it replayed lay, `found_at` and `ended_at` the clock when
    it was recognised and when it ended, `dropped_s` the pictures' media left out and `dropped`
    the input ranges left out ((offset, bytes)). `ended_by`: "keyframe" (a new picture to start
    at), "pictures" (new pictures without a keyframe for `_LOOP_MIN_S`), "sound" (new sound for
    `_LOOP_MIN_S` while the pictures repeated), "stall" (the pictures stopped while the sound
    went on: `_LOOP_SOUND_WAIT`), "given up" (dropped `_LOOP_GIVE_UP_S`: it plays again),
    "end" (the input ended).
    """

    offset: int
    back_s: float
    found_at: float
    ended_at: float
    dropped_s: float
    dropped: tuple[tuple[int, int], ...]
    ended_by: str

    @property
    def dropped_bytes(self) -> int:
        return sum(size for _, size in self.dropped)


@dataclass(slots=True)
class _Unit:
    """A PES `LoopTrimmer` reads: where its first packet is (an input offset), its PTS, whether
    it is a keyframe (a picture; None: a RAI picture its first packet left undecided, which its
    bytes tell once read whole, `_trim_key`), its streaming CRC32/Adler32/size digest, and
    up to `_LOOK_AHEAD` ES bytes when `key is None`."""

    at: int
    pts: int | None
    key: bool | None
    crc: int
    adler: int
    size: int
    head: bytearray | None = None

    def digest(self) -> int:
        return hash((self.crc, self.adler, self.size))


_PASSING, _HOLDING, _DROPPING = 0, 1, 2  # LoopTrimmer's states


def _just_before(step: int) -> bool:
    """Whether a PES `step` ticks from a run's first picture is sound that belongs before it
    (muxed after it): up to `_LOOP_EARLY_TICKS` earlier."""
    return -_LOOP_EARLY_TICKS <= step < 0


class LoopTrimmer:
    """Drops what a raw TS source replays while its own source is down, until new content comes.

    One provider, when its upstream dies, keeps the connection open by replaying its last
    seconds over and over under new, continuous timestamps (measured: copies 7-17 s back, the
    same 9.5 s three times in 37 s), and VLC played the loop. Here the pictures (each video
    PES's ES bytes, hashed) of the last `_LOOP_WINDOW_S` and the latest `_LOOP_WINDOW_SOUND`
    other PES (the sound) are remembered. A picture whose copy lies at least `_LOOP_MIN_S`
    back begins a run: from its first packet everything is held while the pictures after it
    repeat the copy's, in order. The run is a loop once it holds `_LOOP_MIN_S` of pictures,
    `_LOOP_PICTURES` of them distinct, with its sound repeated too (`_LOOP_SOUND_SHARE` of the
    PES that began in it, when the program has sound; the sound muxed after the run's first
    picture but timed before it is the content's before). A copy that far back means the run
    replays a sequence that once went on to other pictures: a still picture an encoder
    repeats, or a short pattern, matches the pictures right before it and begins no run.
    Short of a loop, what was held passes on as it came (a run goes once `_LOOP_SOUND_NEW` of
    its sound PES are new), and a run judged no loop is not held again while it goes on.

    A loop is dropped from its first picture: every packet until new content comes, the tables
    too (alone they would let the segmenter time a segment by the wall clock), but the sound
    that still belongs before it (each sound PID's PES, not repeated, timed up to
    `_LOOP_EARLY_TICKS` before the first picture, until one is not). It ends at a new picture
    (none in the window) that is a keyframe, at a new picture once `_LOOP_MIN_S` of new
    pictures came without one (a long GOP or intra refresh: the ones before it go), or at a
    repeated picture once a sound PID brought `_LOOP_MIN_S` of new sound while the pictures
    repeated (a still picture with live sound). From that picture everything passes on but the
    sound timed before it (each PID's, until a PES at or after it, `_CLOCK_PENDING_PACKETS` at
    most), as a new run (a piece of its own) that `ClockJoiner` re-bases onto the last picture
    passed on: the live edge stood still while the loop went (the player says "Waiting for the
    channel…", as for a stalled source) and goes on with no timestamp jump. A loop dropped for
    `_LOOP_GIVE_UP_S` plays again the same way, from a keyframe (a channel that is itself a
    short loop must not freeze for good), and its pictures begin no run any more; another loop
    is judged as before. From the first loop's end on, what passes on goes through
    `ContinuityJoiner`, so the counters run on across loops and reconnects (about a microsecond a
    packet).

    A picture is judged once the next begins: its bytes wait that long (a picture's delay), or
    until `_LOOP_SOUND_WAIT` other PES began (the video stalled: what is held passes on, and a
    loop ends there, as it does when that many begin while no picture is read). `feed` takes and
    returns pieces as `RepeatTrimmer` passes them on (each after the first starts a new run): a run
    being judged passes on as it came at a new run, and a loop goes on across it (its new run starts
    where the loop ends). `reconnect()` (a reconnect comes next) and `finish()` pass on what is held
    as it came, or drop it during a loop, which goes on across a reconnect (the provider's next
    connection may replay on; `ClockJoiner` re-bases the loop's end onto the last picture before the
    reconnect). Per packet the cost is reading its header and keeping its payload for its PES's
    digest; memory is the two windows' digests and at most `_LOOP_HOLD_BYTES` held. Pure logic: the
    clock (for `loops`) and the program's video PID and type (the segmenter's) are the caller's.
    """

    def __init__(
        self,
        *,
        program: Callable[[], tuple[int | None, int | None]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._program = program
        self._clock = clock
        # The bytes not yet passed on or dropped, from input offset `_base` on: from the picture
        # being read (passing or dropping), or from a run's first picture (holding).
        self._held = bytearray()
        self._head = 0
        self._base = 0
        self._scan = 0  # the input offset of the next packet to read
        self._searching = True  # the next packet start must be proven by three sync bytes
        self._picture: _Unit | None = None  # the picture being read
        self._reading: dict[int, _Unit] = {}  # the sound PES being read, by PID
        self._pes_pids: set[int] = set()  # the PIDs that carried a PES other than the picture
        self._since = 0  # their PES begun since the picture being read began
        # The latest picture's DTS (its PTS without one), and the shortest forward step of
        # those seen: a picture. In decode order the DTS rises a frame a picture; the PTS of
        # hierarchical B pictures (P4 B2 B1 B3) never steps on by less than two, which halved
        # the window and `_LOOP_MIN_S`.
        self._last_time: int | None = None
        self._frame: int | None = None
        # The windows: digests by number in a ring, and each digest's latest number.
        self._pictures: list[int | None] = [None] * _LOOP_WINDOW_PICTURES
        self._picture_at: dict[int, int] = {}
        self._count = 0  # pictures read: the next one's number
        self._sounds: list[int | None] = [None] * _LOOP_WINDOW_SOUND
        self._sound_at: dict[int, int] = {}
        self._sound_count = 0
        self._state = _PASSING
        # The run (holding) or the loop (dropping): its first picture's input offset and PTS,
        # how many pictures back its copy lies, its pictures, their digests, its sound PES and
        # how many of them repeated.
        self._run_at = 0
        self._run_pts: int | None = None
        self._run_back = 0
        self._run_pictures = 0
        self._run_digests: set[int] = set()
        self._run_sound = [0, 0]
        self._repeated: set[int] = set()  # where its sound PES that repeat begin (input offsets)
        self._rejected: tuple[int, int] | None = None  # a run judged no loop: (back, next number)
        # The pictures of the latest loop given up (`_LOOP_GIVE_UP_S`): none of them begins a run
        self._given_up: frozenset[int] = frozenset()
        # Dropping:
        self._found_at = 0.0
        self._reached: set[int] = set()  # sound PIDs past the sound that still passes
        self._new = 0  # new pictures in a row
        self._new_since = 0  # pictures since the loop was given up, while a keyframe is waited for
        self._live: dict[int, int] = {}  # the PTS where new sound began, by PID
        self._live_now = False  # the next picture ends the loop (the sound is new)
        self._dropped: list[tuple[int, int]] = []
        self._ending: Loop | None = None  # the loop that ended, recorded once the sound after
        # it was judged (`_gate`)
        # Passing after a loop: the sound before the new content's first PTS goes.
        self._gate: int | None = None
        self._gated: set[int] = set()  # sound PIDs past it
        self._gate_left = 0  # packets it judges at most
        self._keep: dict[int, bool] = {}  # sound PIDs: whether the PES being filtered passes
        # Each PID's last counter passed on before the first loop (from its first packet
        # dropped), and from where that loop ended on, the joiner that runs them on.
        self._counters: dict[int, int] = {}
        self._counted = False  # those were read (from the run's bytes)
        self._joiner: ContinuityJoiner | None = None
        self.loops: deque[Loop] = deque(maxlen=_TRIMS_KEPT)

    def feed(self, pieces: list[bytes]) -> list[bytes]:
        """Take pieces (each after the first starts a new run); return what passes on, the same
        way (a loop's end starts a new run)."""
        out: list[list[bytes]] = [[]]
        for k, piece in enumerate(pieces):
            if k:
                self._new_run(out)
            if piece:
                self._read(piece, out)
        return [b"".join(part) for part in out]

    def reconnect(self) -> list[bytes]:
        """A reconnect comes next: what is held passes on as it came (dropped during a loop,
        which goes on); nothing read so far is joined to the next connection's bytes."""
        out: list[list[bytes]] = [[]]
        self._end_input(out)
        return [b"".join(out[0])]

    def finish(self) -> list[bytes]:
        """The input ended: what is held passes on as it came (dropped during a loop)."""
        out: list[list[bytes]] = [[]]
        self._end_input(out)
        if self._state == _DROPPING:
            self._state = _PASSING
            self._ended("end")
        self._close()
        return [b"".join(out[0])]

    # -- reading ---------------------------------------------------------------------------

    def _read(self, chunk: bytes, out: list[list[bytes]]) -> None:
        held = self._held
        held += chunk
        video, video_type = self._program()
        reading = self._reading
        off = self._head + (self._scan - self._base)
        z_crc32 = zlib.crc32
        z_adler32 = zlib.adler32
        if not self._searching and video is not None:
            avail = len(held) - off
            whole = avail - avail % PACKET
            if (
                whole >= 4 * PACKET
                and held[off : off + whole : PACKET].count(SYNC) == whole // PACKET
            ):
                n_pkts = whole // PACKET
                end_off = off + whole
                m1 = held[off + 1 : end_off : PACKET].translate(_NOT_PID_HI_LUT[video >> 8])
                m2 = held[off + 2 : end_off : PACKET].translate(_NOT_BYTE_LUT[video & 0xFF])
                m3 = held[off + 3 : end_off : PACKET].translate(_RT_B3_LUT)
                mask = (
                    int.from_bytes(m1, "little")
                    | int.from_bytes(m2, "little")
                    | int.from_bytes(m3, "little")
                ).to_bytes(n_pkts, "little")
                base_off = off
                prev_idx = 0
                idx = mask.find(1, 0)
                broke = False
                while idx >= 0:
                    if idx > prev_idx and self._picture is not None:
                        pic = self._picture
                        u_crc, u_adler, u_size = pic.crc, pic.adler, pic.size
                        u_head = pic.head
                        with memoryview(held) as mv:
                            for j in range(
                                base_off + prev_idx * PACKET, base_off + idx * PACKET, PACKET
                            ):
                                with mv[j + 4 : j + PACKET] as sl:
                                    u_crc = z_crc32(sl, u_crc)
                                    u_adler = z_adler32(sl, u_adler)
                                    u_size += 184
                                    if u_head is not None and len(u_head) < _LOOK_AHEAD:
                                        u_head += sl
                        pic.crc, pic.adler, pic.size = u_crc, u_adler, u_size
                    cur = base_off + idx * PACKET
                    b1 = held[cur + 1]
                    if not b1 & 0x80:
                        pid = ((b1 & 0x1F) << 8) | held[cur + 2]
                        if b1 & 0x40:
                            if pid == video:
                                at = self._base + (cur - self._head)
                                self._picture_starts(cur, video_type, out)
                                new_cur = self._head + (at - self._base)
                                if new_cur != cur:
                                    off = new_cur + PACKET
                                    broke = True
                                    break
                            elif _starts_pes(held, cur):
                                self._sound_starts(pid, cur)
                        else:
                            unit = self._picture if pid == video else reading.get(pid)
                            b3 = held[cur + 3]
                            if unit is not None and b3 & 0x10:
                                start = cur + 5 + held[cur + 4] if b3 & 0x20 else cur + 4
                                if start < cur + PACKET:
                                    with memoryview(held) as mv, mv[start : cur + PACKET] as sl:
                                        unit.crc = z_crc32(sl, unit.crc)
                                        unit.adler = z_adler32(sl, unit.adler)
                                        unit.size += cur + PACKET - start
                                        if unit.head is not None and len(unit.head) < _LOOK_AHEAD:
                                            unit.head += sl
                    prev_idx = idx + 1
                    idx = mask.find(1, prev_idx)
                if not broke:
                    if n_pkts > prev_idx and self._picture is not None:
                        pic = self._picture
                        u_crc, u_adler, u_size = pic.crc, pic.adler, pic.size
                        u_head = pic.head
                        with memoryview(held) as mv:
                            for j in range(
                                base_off + prev_idx * PACKET, base_off + n_pkts * PACKET, PACKET
                            ):
                                with mv[j + 4 : j + PACKET] as sl:
                                    u_crc = z_crc32(sl, u_crc)
                                    u_adler = z_adler32(sl, u_adler)
                                    u_size += 184
                                    if u_head is not None and len(u_head) < _LOOK_AHEAD:
                                        u_head += sl
                        pic.crc, pic.adler, pic.size = u_crc, u_adler, u_size
                    off = end_off
        while off + PACKET <= len(held):
            if self._searching or held[off] != SYNC:
                found = _find_sync(held, off)
                if found < 0:
                    off = max(off, len(held) - 2 * PACKET)
                    self._searching = True
                    break
                off, self._searching = found, False
                continue
            b1 = held[off + 1]
            if not b1 & 0x80:  # with the transport error flag the header is untrusted
                pid = ((b1 & 0x1F) << 8) | held[off + 2]
                if b1 & 0x40:
                    if pid == video:
                        at = self._base + (off - self._head)
                        self._picture_starts(off, video_type, out)
                        off = self._head + (
                            at - self._base
                        )  # what was settled moved `_head`/`held`
                    elif _starts_pes(held, off):
                        self._sound_starts(pid, off)
                else:
                    unit = self._picture if pid == video else reading.get(pid)
                    b3 = held[off + 3]
                    if unit is not None and b3 & 0x10:
                        start = off + 5 + held[off + 4] if b3 & 0x20 else off + 4
                        if start < off + PACKET:
                            with memoryview(held) as mv, mv[start : off + PACKET] as sl:
                                unit.crc = z_crc32(sl, unit.crc)
                                unit.adler = z_adler32(sl, unit.adler)
                                unit.size += off + PACKET - start
                                if unit.head is not None and len(unit.head) < _LOOK_AHEAD:
                                    unit.head += sl
            off += PACKET
        self._scan = self._base + (off - self._head)
        if self._picture is not None and self._since > _LOOP_SOUND_WAIT:
            self._stalled(self._picture, out)
        elif self._picture is None and self._state == _DROPPING:
            if self._since > _LOOP_SOUND_WAIT:  # other PES and no picture (another PID's?)
                self._resume(self._scan, None, self._scan, "stall", out)
            else:
                self._settle(self._scan, out, drop=True)  # no picture is read: nothing waits
        if self._state == _PASSING and self._picture is None:
            self._settle(self._scan, out, drop=False)  # no picture is read: nothing waits
        self._compact(out)

    def _stalled(self, picture: _Unit, out: list[list[bytes]]) -> None:
        """No picture followed `picture` while `_LOOP_SOUND_WAIT` other PES began (the video
        stalled): it is not judged, and what is held passes on as it came. A loop ends there
        (what comes is no replay of pictures)."""
        self._picture = None
        if self._state == _DROPPING:
            self._resume(picture.at, picture.pts, self._scan, "stall", out)
            return
        if self._state == _HOLDING:
            self._rejected = (self._run_back, self._count)
            self._release(self._scan, out)

    def _picture_starts(self, off: int, video_type: int | None, out: list[list[bytes]]) -> None:
        """A picture begins at `off` in `held`: the one before it was read whole."""
        at = self._base + (off - self._head)
        held = self._held
        b3 = held[off + 3]
        afc = (b3 >> 4) & 3
        rai = False
        start = off + 4
        end = off + PACKET
        pts: int | None = None
        dts: int | None = None
        es = PACKET
        if afc & 2:
            length = held[off + 4]
            if length <= PACKET - 5:
                rai = length > 0 and bool(held[off + 5] & 0x40)
                start = off + 5 + length
            else:
                start = end
        if afc & 1 and start + 9 <= end and held[start : start + 3] == _START_CODE:
            header_length = held[start + 8]
            es = (start - off) + 9 + header_length
            if (held[start + 6] & 0xC0) == 0x80 and header_length >= 5 and start + 14 <= end:
                flags = held[start + 7] >> 6
                if flags & 2:
                    pts = _timestamp(held, start + 9)
                    if flags == 3 and start + 19 <= end:
                        dts = _timestamp(held, start + 14)
        key: bool | None = False
        if self._state != _PASSING:
            key = _trim_key(bytes(held[off:end]), rai, es, video_type)
        previous = self._picture
        if es < PACKET:
            with memoryview(held) as mv, mv[off + es : end] as sl:
                u_crc = zlib.crc32(sl)
                u_adler = zlib.adler32(sl)
                u_size = PACKET - es
                u_head = bytearray(sl) if key is None else None
        else:
            u_crc, u_adler, u_size, u_head = 0, 1, 0, (bytearray() if key is None else None)
        self._picture = _Unit(at, pts, key, u_crc, u_adler, u_size, u_head)
        self._since = 0
        decoded = pts if dts is None else dts
        if decoded is not None:
            if self._last_time is not None:
                step = pts_delta(self._last_time, decoded)
                if 0 < step < _CLOCK and (self._frame is None or step < self._frame):
                    self._frame = step
            self._last_time = decoded
        if previous is not None:
            self._judge(previous, previous.digest(), at, out)

    def _sound_starts(self, pid: int, off: int) -> None:
        """A PES of another PID begins at `off` in `held`: the one before it was read whole."""
        self._pes_pids.add(pid)
        held = self._held
        end = off + PACKET
        b3 = held[off + 3]
        afc = (b3 >> 4) & 3
        start = off + 4
        pts: int | None = None
        es = PACKET
        if afc & 2:
            length = held[off + 4]
            start = off + 5 + length if length <= PACKET - 5 else end
        if afc & 1 and start + 9 <= end and held[start : start + 3] == _START_CODE:
            header_length = held[start + 8]
            es = (start - off) + 9 + header_length
            if (
                (held[start + 6] & 0xC0) == 0x80
                and held[start + 7] & 0x80
                and header_length >= 5
                and start + 14 <= end
            ):
                pts = _timestamp(held, start + 9)
        previous = self._reading.get(pid)
        if es < PACKET:
            with memoryview(held) as mv, mv[off + es : end] as sl:
                u_crc = zlib.crc32(sl)
                u_adler = zlib.adler32(sl)
                u_size = PACKET - es
        else:
            u_crc, u_adler, u_size = 0, 1, 0
        self._reading[pid] = _Unit(
            self._base + (off - self._head),
            pts,
            False,
            u_crc,
            u_adler,
            u_size,
        )
        self._since += 1
        if previous is None:
            return
        digest = previous.digest()
        seen = self._sound_at.get(digest) is not None
        number = self._sound_count
        slot = number % _LOOP_WINDOW_SOUND
        old = self._sounds[slot]
        if old is not None and self._sound_at.get(old) == number - _LOOP_WINDOW_SOUND:
            del self._sound_at[old]
        self._sounds[slot] = digest
        self._sound_at[digest] = number
        self._sound_count = number + 1
        if seen and self._state == _HOLDING:
            self._repeated.add(previous.at)
        pts, first = previous.pts, self._run_pts
        if previous.at < self._run_at or (
            pts is not None and first is not None and _just_before(pts_delta(first, pts))
        ):
            return  # the sound of what came before the run (or the loop): it tells nothing
        if self._state == _HOLDING:
            self._run_sound[0] += 1
            self._run_sound[1] += seen
        elif self._state == _DROPPING:
            if seen:
                self._live.pop(pid, None)
            elif pts is not None:  # new sound for `_LOOP_MIN_S` while the pictures repeat
                since = self._live.setdefault(pid, pts)
                self._live_now |= pts_delta(since, pts) >= _LOOP_MIN_S * _CLOCK

    # -- judging ---------------------------------------------------------------------------

    def _judge(self, picture: _Unit, digest: int, end: int, out: list[list[bytes]]) -> None:
        """A picture was read whole: its bytes end at input offset `end`, where the next one's
        begin."""
        number = self._count
        latest = self._latest(digest)
        self._remember(digest)
        if self._state == _DROPPING:
            how = None
            if latest is None:  # new content: from a keyframe (its sound is new too)
                self._new += 1
                self._live.clear()
                self._live_now = False
                if self._keyframe(picture):
                    how = "keyframe"
                elif self._new * self._ticks() >= _LOOP_MIN_S * _CLOCK:
                    how = "pictures"
            else:
                self._new = 0
                if self._live_now:  # a still picture repeated, its sound live
                    how = "sound"
                elif self._clock() - self._found_at >= _LOOP_GIVE_UP_S:
                    self._new_since += 1  # (pictures since: a keyframe is waited for)
                    if (
                        self._keyframe(picture)
                        or self._new_since * self._ticks() >= _LOOP_MIN_S * _CLOCK
                    ):
                        how = "given up"
                        self._given_up = frozenset(self._run_digests)
            if how is None:
                self._run_pictures += 1
                if len(self._run_digests) < _LOOP_WINDOW_PICTURES:
                    self._run_digests.add(digest)
                self._settle(end, out, drop=True)
            else:
                self._resume(picture.at, picture.pts, end, how, out)
            return
        if self._state == _HOLDING:
            back = self._run_back
            if self._at(number - back) == digest:
                self._run_pictures += 1
                self._run_digests.add(digest)
                verdict = self._verdict()
                if verdict:
                    self._drop_run(end, out)
                elif verdict is not None or len(self._held) - self._head >= _LOOP_HOLD_BYTES:
                    self._rejected = (back, number + 1)
                    self._release(end, out)
                return
            self._release(picture.at, out)  # the run broke here: this picture is judged afresh
        rejected = self._rejected
        if rejected is not None:
            back, expected = rejected
            if expected == number and self._at(number - back) == digest:
                self._rejected = (back, number + 1)  # the run judged no loop goes on
                latest = None
            else:
                self._rejected = None
        if latest is not None and digest in self._given_up:
            latest = None  # a picture of a loop given up: it plays
        if latest is not None and (number - latest) * self._ticks() >= _LOOP_MIN_S * _CLOCK:
            self._settle(picture.at, out, drop=False)
            self._state = _HOLDING
            self._run_at, self._run_pts, self._run_back = picture.at, picture.pts, number - latest
            self._run_pictures, self._run_digests, self._run_sound = 1, {digest}, [0, 0]
            self._repeated = set()
        else:
            self._settle(end, out, drop=False)

    def _keyframe(self, picture: _Unit) -> bool:
        """Whether a picture read whole is a keyframe: a RAI picture its first packet left
        undecided is one unless its bytes show a picture that is not intra (`_trim_key`)."""
        if picture.key is None:
            head = bytes(picture.head[:_LOOK_AHEAD]) if picture.head is not None else b""
            kind = _classify(head, 0, self._program()[1])
            picture.key = kind != _NOT_KEY
        return picture.key

    def _verdict(self) -> bool | None:
        """Whether the run held is a loop: None while that is not known yet."""
        came, repeated = self._run_sound
        if came - repeated >= _LOOP_SOUND_NEW:
            return False  # its sound is new
        if self._run_pictures * self._ticks() < _LOOP_MIN_S * _CLOCK:
            return None
        if len(self._run_digests) < _LOOP_PICTURES:
            return False
        return repeated >= _LOOP_SOUND_SHARE * came

    def _release(self, end: int, out: list[list[bytes]]) -> None:
        """The run held is no loop: it passes on as it came, up to `end`."""
        logger.debug("a replay of %d pictures was let go", self._run_pictures)
        self._state = _PASSING
        self._settle(end, out, drop=False)

    def _drop_run(self, end: int, out: list[list[bytes]]) -> None:
        """The run held is a loop: it goes from its first picture on."""
        self._state = _DROPPING
        self._found_at = self._clock()
        self._close()  # the loop before it, should its sound still have been judged
        self._gate = None
        self._reached, self._keep, self._live = set(), {}, {}
        self._new, self._new_since, self._live_now = 0, 0, False
        self._counters, self._counted = {}, False
        self._dropped = []
        back = self._run_back * self._ticks() / _CLOCK
        logger.info("The source replays what it sent %.1f s before: dropped until it is new.", back)
        self._settle(end, out, drop=True)

    def _resume(self, at: int, pts: int | None, end: int, how: str, out: list[list[bytes]]) -> None:
        """The loop ends: new content passes on from input offset `at` (a picture with `pts`)
        as a new run."""
        self._settle(at, out, drop=True)
        self._state = _PASSING
        self._ended(how)
        out.append([])  # the new content's clock is re-based onto what passed on (ClockJoiner)
        if self._joiner is None:
            self._joiner = ContinuityJoiner(self._counters)
        else:
            out[-2].append(self._joiner.end())
        self._joiner.segment()  # the new content's counters run on from what passed on
        self._rejected = None
        self._keep = {}
        self._gate, self._gated, self._gate_left = pts, set(), _CLOCK_PENDING_PACKETS
        if self._gate is None:
            self._close()  # no sound to judge after it
        self._settle(end, out, drop=False)

    def _ended(self, how: str) -> None:
        """The loop ends (`how`): its record waits for the sound after it (`_close`)."""
        ticks = self._ticks()
        dropped_s = self._run_pictures * ticks / _CLOCK
        back_s = self._run_back * ticks / _CLOCK
        found_at = self._found_at
        self._ending = Loop(self._run_at, back_s, found_at, self._clock(), dropped_s, (), how)
        logger.info("A replayed stretch ended (%s): %.1f s dropped.", how, dropped_s)

    def _close(self) -> None:
        """Record the loop that ended, with what was dropped after it too."""
        if self._ending is not None:
            self.loops.append(replace(self._ending, dropped=tuple(self._dropped)))
            self._ending = None

    def _new_run(self, out: list[list[bytes]]) -> None:
        """A new run starts with the next piece: a run held passes on as it came first; a loop
        goes on (the new run starts where it ends)."""
        dropping = self._state == _DROPPING
        self._end_input(out)
        if not dropping:
            out.append([])

    def _end_input(self, out: list[list[bytes]]) -> None:
        """No byte read so far joins the next: what is held passes on as it came, or goes
        during a loop (its sound that still passed ends here). The counters run on across."""
        self._compact(out)
        end = self._base + len(self._held)
        if self._state == _DROPPING:
            self._run_pictures += self._picture is not None  # the picture cut short goes too
            self._settle(end, out, drop=True)
            self._reached.update(self._pes_pids)
        else:
            if self._state == _HOLDING:
                self._release(end, out)
            self._settle(end, out, drop=False)
        self._compact(out)
        if self._joiner is not None:
            out[-1].append(self._joiner.end())
            self._joiner.segment()
        self._picture = None
        self._since = 0
        self._reading.clear()
        self._scan = self._base
        self._searching = True
        self._last_time = None
        self._rejected = None
        if self._gate is not None:
            self._gate = None
            self._close()

    # -- the windows -----------------------------------------------------------------------

    def _ticks(self) -> int:
        """A picture's duration (the shortest forward DTS step seen; 25 fps before one)."""
        return self._frame or _CLOCK // 25

    def _window(self) -> int:
        """The pictures of the last `_LOOP_WINDOW_S` (at most the ring)."""
        return min(_LOOP_WINDOW_PICTURES, int(_LOOP_WINDOW_S * _CLOCK / self._ticks()))

    def _latest(self, digest: int) -> int | None:
        """The number of the latest picture in the window with this digest."""
        number = self._picture_at.get(digest)
        if number is None or self._count - number >= self._window():
            return None
        return number

    def _at(self, number: int) -> int | None:
        """The digest of picture `number`, while it is in the window."""
        if number < 0 or self._count - number > self._window():
            return None
        return self._pictures[number % _LOOP_WINDOW_PICTURES]

    def _remember(self, digest: int) -> None:
        number = self._count
        slot = number % _LOOP_WINDOW_PICTURES
        old = self._pictures[slot]
        if old is not None and self._picture_at.get(old) == number - _LOOP_WINDOW_PICTURES:
            del self._picture_at[old]
        self._pictures[slot] = digest
        self._picture_at[digest] = number
        self._count = number + 1

    # -- passing on and dropping -----------------------------------------------------------

    def _compact(self, out: list[list[bytes]]) -> None:
        """Flush buffered passing bytes and compact `_held` in one memmove."""
        if self._head:
            self._emit(bytes(self._held[: self._head]), out)
            del self._held[: self._head]
            self._head = 0

    def _settle(self, upto: int, out: list[list[bytes]], *, drop: bool) -> None:
        """Pass on or drop the held bytes before input offset `upto` (through `_filter` when
        dropping, or passing while the sound after a loop is judged)."""
        n = upto - self._base
        if n <= 0:
            return
        if drop or self._gate is not None:
            self._compact(out)
            self._filter(n, out, drop)
            del self._held[:n]
        else:
            self._head += n
        self._base = upto

    def _emit(self, data: bytes, out: list[list[bytes]]) -> None:
        """Pass `data` on (through the joiner once a loop ended)."""
        if data:
            out[-1].append(data if self._joiner is None else self._joiner.feed(data))

    def _filter(self, n: int, out: list[list[bytes]], drop: bool) -> None:
        """The first `n` held bytes packet by packet: dropping, every packet goes but the sound
        before the loop's first picture; passing, every packet passes but the sound before the
        new content's first picture (`_gate`)."""
        held, base = self._held, self._base
        video = self._program()[0]
        sound = self._pes_pids - {video}
        if drop and sound <= self._reached and self._counted:
            self._drop(base, n)  # nothing of it passes
            return
        self._counted |= drop
        kept: list[bytes] = []
        counters = self._counters
        at = 0
        while at < n:
            if at + PACKET > n or held[at] != SYNC:  # out of packet sync, or a partial packet
                found = held.find(_SYNC_BYTE, at + 1, n)
                stop = n if found < 0 else found
                if drop:
                    self._drop(base + at, stop - at)
                else:
                    kept.append(bytes(held[at:stop]))
                at = stop
                continue
            keep = self._passes(at, video, drop)
            if keep:
                kept.append(bytes(held[at : at + PACKET]))
            else:
                self._drop(base + at, PACKET)
            b1, b3 = held[at + 1], held[at + 3]
            if drop and b3 & 0x10 and not b1 & 0x80:  # the counters passed on before the loop
                pid = ((b1 & 0x1F) << 8) | held[at + 2]
                if keep or pid not in counters:
                    counters[pid] = b3 & 0x0F if keep else (b3 - 1) & 0x0F
            at += PACKET
        self._emit(b"".join(kept), out)
        if not drop and self._gate is not None:
            self._gate_left -= n // PACKET
            if self._gate_left <= 0 or sound <= self._gated:
                self._gate = None
                self._close()

    def _passes(self, at: int, video: int | None, drop: bool) -> bool:
        """Whether the held packet at `at` passes (see `_filter`)."""
        held = self._held
        b1 = held[at + 1]
        pid = ((b1 & 0x1F) << 8) | held[at + 2]
        if pid == video or pid not in self._pes_pids or b1 & 0x80:
            return not drop  # the picture, the tables, PCRs and null packets: as the bytes go
        if b1 & 0x40 and _starts_pes(held, at):
            pts = _pes_times(held, at)[0]
            if drop:
                first = self._run_pts
                keep = (
                    pid not in self._reached
                    and pts is not None
                    and first is not None
                    and _just_before(pts_delta(first, pts))
                    and self._base + at not in self._repeated  # (the loop's own goes)
                )
                if not keep:
                    self._reached.add(pid)
            else:
                gate = self._gate
                keep = (
                    pid in self._gated or pts is None or gate is None or pts_delta(gate, pts) >= 0
                )
                if keep:
                    self._gated.add(pid)
            self._keep[pid] = keep
            return keep
        # The rest of a PES: as its start went (one begun before the bytes judged here: before
        # a loop it passes, before new content it goes).
        return self._keep.get(pid, drop and pid not in self._reached)

    def _drop(self, at: int, size: int) -> None:
        if size <= 0:
            return
        dropped = self._dropped
        if dropped and dropped[-1][0] + dropped[-1][1] == at:
            dropped[-1] = (dropped[-1][0], dropped[-1][1] + size)
        else:
            dropped.append((at, size))


@dataclass(slots=True)
class _Watch:
    """What `ClockJoiner` keeps to tell a forward jump (copied while a leap is held)."""

    # Each (PID, kind)'s last timestamp passed on, and the pictures' reference then.
    stamps: dict[tuple[int, int], tuple[int, int | None]] = field(default_factory=dict)
    progress: int = 0  # ticks the pictures advanced since the window began
    # (arrival, lead) of the latest pictures, their leads falling: the first is the highest.
    leads: deque[tuple[float, float]] = field(default_factory=deque)
    cadence: int | None = None  # the pictures' latest forward step
    # How far the other timestamps went past the last picture since it came (sound beyond
    # its PTS, a PCR beyond its DTS): a gap in the pictures that they fill is no jump.
    covered: int = 0

    def copy(self) -> _Watch:
        return _Watch(
            dict(self.stamps), self.progress, deque(self.leads), self.cadence, self.covered
        )


class ClockJoiner:
    """Re-bases each run after a restart inside one connection, so its clock runs on (raw TS),
    and a clock that leaps ahead where arrival does not explain it (raw TS and HLS).

    A restarted muxer starts PTS, DTS and PCR over (its PCR 0.7 s below zero, wrapping 0.7 s
    in). VLC 3 takes a long step back well, but one onto timestamps it has just played (a few
    seconds back, as after a trim) makes it drop the new pictures as late, and the picture
    stands still that long (measured: a 2 s step stood 1.6 s, an 8 s one 5-8 s). At each
    junction `RepeatTrimmer` reports (a new run starts with the bytes fed with `junction`),
    every PTS and DTS (the PES headers of every PID) and every PCR base from then on is moved
    by one offset, modulo 2**33, chosen so that the new run's first picture follows the old
    run's last (its furthest PTS, and its last DTS) by a frame: the new run keeps its own audio
    to video alignment, and the offsets add up over restarts. The junction's bytes wait for its
    first picture (`_CLOCK_PENDING_PACKETS` at most), so the tables, PCRs and sound before it
    move with it; with no picture before the junction (a program without pictures) there is
    nothing to re-base onto, and they pass on at once, as they came (waiting, a radio
    channel's sound stood still until 4096 packets came). An offset that moves the clock by
    two frames or less leaves the junction be
    (the clock runs on already). Otherwise it leaves no trace: each PID's first
    discontinuity_indicator after it is cleared, and the counters run on
    (`ContinuityJoiner`). The ring then holds rewritten bytes after a restart (or a jump,
    below): the original-bytes rule gives way there.

    A clock can also leap ahead within a run: a public news channel's encoder lost 13 s of its
    source, and every PID's timestamps stepped 13 s on between two pictures inside one HLS
    segment, no discontinuity tag near. VLC 3 resets its clock only past a 60 s gap, so it
    waited for the timestamps: a 15 s still. With an arrival clock (`clock`, raw TS) or once
    HLS segments `arrive`, such a jump is looked for (the `_JUMP_*` constants say how), once
    the pictures went on 10 s: a picture whose DTS steps on by more than `JUMP_S` (and twice
    its cadence) while nothing else went on through the gap is re-based like a junction, onto
    the last picture by a frame, by its DTS (a picture's PTS may sit seconds ahead of it).
    Since 2.8.8 also where arrival explains the step (raw TS: by the wall clock, a source
    silent as long whose timestamps went on in real time; HLS: by the EXTINF of the segments
    begun): VLC plays from a cushion behind the live edge, so it met such a step with media
    ahead and sat it out as a still (6 s on one channel); how much arrival did not explain is
    logged. Where a timestamp leaps
    before that picture (a PCR, sound, the PTS of pictures decoded before the jump and shown
    after it), what follows is held until a picture jumps (or the pictures moved on
    `_JUMP_WAIT_TICKS` without one: then it passes on as it came). For a while after the jump
    (`_JUMP_SETTLE_TICKS`) each timestamp takes the old offset or the new, whichever keeps its
    own PID running on; then the new one alone. A jump splits no piece (the segmenter sees one
    clock running on, and the timeline leaves nothing out); the flags after it are cleared and
    the counters run on as after a junction. Each is logged once and kept in `jumps`.

    `feed` returns what passes on in pieces: a junction re-based lies between two (the
    segmenter cuts the new run a segment of its own and learns afresh whether it flags its
    keyframes). Until the first junction or jump nothing is rewritten: each packet's header is
    read (its counter, a video PES's timestamps; while jumps are looked for, every PES header
    and PCR). `discontinuity()` (a reconnect, an HLS discontinuity) ends the re-basing of
    restarts: what follows passes on as it comes, as before, but for a junction that comes
    before the new connection passed a picture (where a loop `LoopTrimmer` dropped across the
    reconnect ends): that is re-based onto the last picture before the reconnect. What jumps
    added stays when the first picture after it is at most `JUMP_S` past the last before it
    as they came (one clock: the bytes in between wait for that picture), so a source that
    goes on with its clock does not leap ahead again there. A first picture behind the last
    one passed on (a new connection's muxer started over, a break's own timestamps) is
    re-based onto it as a junction is, in the piece the discontinuity began: libVLC 3 reads
    the time of a stream whose clock went back below where it opened as 0 until the clock is
    there again (measured: hours, while the picture played on), and drops pictures whose time
    it has just played as late. So is one more than `JUMP_S` ahead (2.13.5: a channel whose
    ad breaks switch the source, each switch onto a clock of its own, one 43,268 s ahead,
    which VLC 3 took past its 60 s clock gap limit as a new reference: it dropped what it held
    as late, and its clock stood still 13 s; which way that far lies is the 33-bit wrap's
    arithmetic, not the source's; a step under 60 s ahead VLC sits out as a still). One whose
    clock goes on, as inside a run (it runs on; a step of at most `JUMP_S`, a gap in real
    time; the pictures' own spacing, a slideshow's; sound that went on through the gap:
    `_goes_on`), is not: judged as it passed on before the discontinuity, it keeps the offset
    in force then (`_keep`), else, judged as it comes, it passes on as it comes, the counters
    running on where re-basing had rewritten them. Pure logic: the program's video PID is the
    caller's, and the clock is injected.
    """

    def __init__(
        self,
        *,
        program: Callable[[], tuple[int | None, int | None]],
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._program = program
        self._clock = clock
        self._video_pid: int | None = None
        self._buf = b""
        self._searching = True  # the next packet start must be proven by three sync bytes
        self._offset = 0  # added to every PTS, DTS and PCR base once active (modulo 2**33)
        self._active = False
        self._last_pts: int | None = None  # the latest video PTS as it came
        self._top: int | None = None  # the furthest video PTS passed on (re-based)
        # The latest video DTS passed on (re-based; its PTS without one): the pictures' clock.
        self._last_dts: int | None = None
        # (`_top`, `_last_dts`, `_last_pts`) before a reconnect, until a picture passed after it
        self._before: tuple[int, int | None, int | None] | None = None
        self._frame = _CLOCK // 25  # the shortest forward PTS step seen: a frame
        # The pictures' latest forward step passed on, and the shorter of their latest two (a
        # step their own, not a one-off jump), kept across discontinuities: a slideshow's
        # stills seconds apart go on so (`_goes_on`).
        self._step: int | None = None
        self._spacing: int | None = None
        self._counters: dict[int, int] = {}  # each PID's last counter passed on, until active
        self._joiner: ContinuityJoiner | None = None  # once active: the counters run on
        self._pending: list[bytes] | None = None  # a junction's packets until its first picture
        self._unflagged: set[int] = set()  # PIDs whose first flag after the junction went
        self._unflag_left = 0  # packets after a junction in which those are looked for
        # (step it came with, step it goes on with), in seconds, per junction re-based
        self.junctions: deque[tuple[float, float]] = deque(maxlen=_TRIMS_KEPT)
        # Forward jumps: looked for with an arrival clock, or once HLS segments `arrive`.
        self._watching = clock is not None
        self._listed = False  # HLS: arrival is the EXTINF of the segments begun, not the clock
        self._credit = 0.0  # arrival so far, in seconds
        self._window = _JUMP_WINDOW_S  # arrival over which the highest lead is taken
        self._watch = _Watch()
        # While a leap is held (`_pending` then holds what came since): the watch and the
        # pictures' clock before it, and the pictures' clock when it came.
        self._held: tuple[_Watch, tuple[int | None, ...]] | None = None
        self._held_at: int | None = None
        # The picture that jumped: (the new offset, its step, of it what arrival did not
        # explain, the pictures' clock before it).
        self._leap: tuple[int, int, float, int] = (0, 0, 0.0, 0)
        # After a jump: (the offset before it, the pictures' clock before it) while it settles.
        self._settle: tuple[int, int] | None = None
        self._jumped = 0  # what jumps added to `_offset` (modulo 2**33): a reconnect keeps it
        # After a discontinuity, until its first picture: (what jumps added, the pictures'
        # clock before it as it came).
        self._marked: tuple[int, int] | None = None
        self._rejoin = False  # after a discontinuity, until its first picture (`_decide`)
        self._rewritten = False  # ... the counters passed on before it were rewritten (a joiner)
        # ... the watch before it (each PID's last timestamps), the offset and what jumps added
        self._prior: _Watch | None = None
        self._prior_offset = self._prior_jumped = 0
        # (step it came with, of it what arrival did not explain), in seconds, per jump
        self.jumps: deque[tuple[float, float]] = deque(maxlen=_TRIMS_KEPT)

    @property
    def offset_s(self) -> float:
        """What the re-basing adds to every timestamp now, in seconds."""
        return pts_delta(0, self._offset) / _CLOCK

    def arrive(self, seconds: float) -> None:
        """HLS: a segment of `seconds` (its EXTINF) begins with the next bytes. From the first,
        forward jumps are looked for, with the EXTINF as the arrival (see the class
        docstring)."""
        self._watching = self._listed = True
        self._credit += max(0.0, seconds)
        self._window = max(_JUMP_WINDOW_S, 1.5 * seconds)

    def feed(self, data: bytes, junction: bool = False) -> list[bytes]:
        """Take input bytes (`junction`: a new run starts with them); return what passes on,
        in pieces (see the class docstring)."""
        video_pid = self._video_pid = self._program()[0]
        if self._clock is not None and not self._listed:
            self._credit = self._clock()
        out: list[bytes | None] = []  # None: a junction
        if junction:
            self._flush_pending(out)  # one that never met its picture passes on as it came
            self._settle = None  # the junction re-bases what follows on its own
            if self._top is not None or self._before is not None:
                self._pending = []
            else:  # no picture before it to re-base onto (a radio channel): it passes on
                self._watch = _Watch()
        data = self._buf + data if self._buf else data
        n = len(data)
        off = run = 0  # the next packet; the first byte not yet passed on or pending
        counters = self._counters
        watching = self._watching
        if (
            self._pending is None
            and not self._searching
            and self._settle is None
            and (self._active or (video_pid is not None and video_pid != 0x1FFF))
        ):
            whole = n - n % PACKET
            if whole >= 4 * PACKET and data[0:whole:PACKET].count(SYNC) == whole // PACKET:
                n_pkts = whole // PACKET
                active = self._active
                if active:
                    if watching:
                        m1 = data[1:whole:PACKET].translate(_PUSI_LUT)
                        m3 = data[3:whole:PACKET].translate(_AFC_LUT)
                        mask = (
                            int.from_bytes(m1, "little") | int.from_bytes(m3, "little")
                        ).to_bytes(n_pkts, "little")
                    else:
                        mask = data[1:whole:PACKET].translate(_PUSI_LUT)
                else:
                    assert video_pid is not None
                    m1 = data[1:whole:PACKET].translate(_NOT_PID_HI_LUT[video_pid >> 8])
                    m2 = data[2:whole:PACKET].translate(_NOT_BYTE_LUT[video_pid & 0xFF])
                    m3 = data[3:whole:PACKET].translate(_RT_B3_LUT)
                    mask = (
                        int.from_bytes(m1, "little")
                        | int.from_bytes(m2, "little")
                        | int.from_bytes(m3, "little")
                    ).to_bytes(n_pkts, "little")
                prev_idx = 0
                idx = mask.find(1, 0)
                broke = False
                while idx >= 0:
                    if not active and idx > prev_idx:
                        assert video_pid is not None
                        counters[video_pid] = data[(idx - 1) * PACKET + 3] & 0x0F
                    off = idx * PACKET
                    end = off + PACKET
                    b1 = data[off + 1]
                    pid = ((b1 & 0x1F) << 8) | data[off + 2]
                    video = bool(pid == video_pid and b1 & 0x40)
                    timed = watching and (
                        b1 & 0x40
                        or (data[off + 3] & 0x20 and data[off + 4] >= 7 and data[off + 5] & 0x10)
                    )
                    if timed:
                        verdict, packet = self._watched(
                            data, off, pid, pid == video_pid, held=False
                        )
                        if verdict != _PASS:
                            if run < off:
                                self._place(data[run:off], out)
                            if verdict == _LEAP:
                                self._pending = [data[off:end]]
                            elif verdict == _BEGIN:
                                self._begin()
                                places = _stamps(data, off)
                                ref = _reference(places) if pid == video_pid else None
                                self._put(self._settled(data[off:end], pid, places, ref), out)
                            else:
                                self._put(packet, out)
                            off = run = end
                            broke = True
                            break
                    if not active:
                        b3 = data[off + 3]
                        if b3 & 0x10 and not b1 & 0x80 and pid != 0x1FFF:
                            counters[pid] = b3 & 0x0F
                    if video and not timed:
                        self._follow(data, off)
                    prev_idx = idx + 1
                    idx = mask.find(1, prev_idx)
                if not broke:
                    if not active and n_pkts > prev_idx:
                        assert video_pid is not None
                        counters[video_pid] = data[(n_pkts - 1) * PACKET + 3] & 0x0F
                    off = whole
        while off + PACKET <= n:
            if self._searching or data[off] != SYNC:
                found = _find_sync(data, off)
                if found < 0:
                    if run < off:
                        self._place(data[run:off], out)
                    stop = max(off, n - 2 * PACKET)
                    if stop > off:
                        out.append(data[off:stop])
                    off = run = stop
                    self._searching = True
                    break
                if run < off:
                    self._place(data[run:off], out)
                if found > off:
                    out.append(data[off:found])
                off = run = found
                self._searching = False
                continue
            end = off + PACKET
            b1 = data[off + 1]
            pid = ((b1 & 0x1F) << 8) | data[off + 2]
            video = bool(pid == video_pid and b1 & 0x40)
            timed = watching and (
                b1 & 0x40 or (data[off + 3] & 0x20 and data[off + 4] >= 7 and data[off + 5] & 0x10)
            )
            if self._pending is None:
                if timed:
                    if self._settle is not None and run < off:
                        self._place(data[run:off], out)
                        run = off
                    verdict, packet = self._watched(data, off, pid, pid == video_pid, held=False)
                    if verdict != _PASS:
                        if run < off:
                            self._place(data[run:off], out)
                        if verdict == _LEAP:  # held from here until a picture jumps
                            self._pending = [data[off:end]]
                        elif verdict == _BEGIN:
                            self._begin()
                            places = _stamps(data, off)
                            ref = _reference(places) if pid == video_pid else None
                            self._put(self._settled(data[off:end], pid, places, ref), out)
                        else:  # _REWRITE: after a jump, each timestamp on its own
                            self._put(packet, out)
                        off = run = end
                        continue
                if not self._active:
                    b3 = data[off + 3]
                    if b3 & 0x10 and not b1 & 0x80 and pid != 0x1FFF:
                        counters[pid] = b3 & 0x0F
                if video and not timed:
                    self._follow(data, off)
                off = end
                continue
            if run < off:
                self._place(data[run:off], out)
            self._pending.append(data[off:end])
            if self._held is not None:  # a leap waits for a picture that jumps
                verdict = _PASS
                if timed:
                    verdict = self._watched(data, off, pid, pid == video_pid, held=True)[0]
                if verdict == _JUMP:
                    self._confirm(out)
                elif len(self._pending) >= _CLOCK_PENDING_PACKETS or self._waited():
                    self._release(out)
            elif video and not b1 & 0x80 and _pes_times(data, off)[0] is not None:
                if self._marked is not None:
                    self._resume(out)
                else:
                    self._decide(out)
            elif len(self._pending) >= _CLOCK_PENDING_PACKETS:
                self._flush_pending(out)
            off = run = end
        if run < off:
            self._place(data[run:off], out)
        self._buf = data[off:]
        if not out:
            return [b""]
        if len(out) == 1 and out[0] is not None:
            return [out[0]]
        pieces: list[bytes] = []
        piece: list[bytes] = []
        for item in out:
            if item is None:
                pieces.append(b"".join(piece))
                piece = []
            else:
                piece.append(item)
        pieces.append(b"".join(piece))
        return pieces

    def discontinuity(self) -> bytes:
        """A reconnect (or an HLS discontinuity) comes next: what waits passes on as it is, and
        the re-basing of restarts ends. A junction that comes before the next connection passed
        a picture (where a loop `LoopTrimmer` dropped across the reconnect ends) is re-based
        onto the last picture before the reconnect, as if that had been a pause. What jumps
        added goes on if the clock does, and a clock behind the last picture or more than
        `JUMP_S` ahead of it follows it (see the class docstring): what follows waits for its
        first picture."""
        marked = self._marked  # a discontinuity before, whose first picture never came
        out = self._end()
        self._rewritten = self._joiner is not None
        if self._joiner is not None:
            self._counters = self._joiner.counters  # what passed on: the next joiner's start
        if self._top is not None:
            self._before = (self._top, self._last_dts, self._last_pts)
            # What passed on up to it, as it passed (`_decide`: a clock that goes on keeps it).
            self._prior, self._prior_offset = self._watch, self._offset
            self._prior_jumped = self._jumped
        if marked is None and self._jumped and self._last_dts is not None:
            marked = (self._jumped, (self._last_dts - self._offset) % _PTS_MODULO)
        self._active, self._offset, self._joiner = False, 0, None
        self._unflag_left = 0
        self._last_pts = self._top = self._last_dts = None
        self._settle = None
        self._jumped = 0
        self._watch = _Watch()  # the step across it is no jump; the arrival goes on
        if marked is not None:
            self._marked = marked
            self._pending = []  # what follows waits for its first picture (`_resume`)
        elif self._before is not None:
            self._rejoin = True
            self._pending = []  # what follows waits for its first picture (`_decide`)
        self._searching = True
        return out

    def finish(self) -> bytes:
        """The input ended: what waits passes on as it is."""
        return self._end()

    def _end(self) -> bytes:
        out: list[bytes | None] = []
        self._flush_pending(out)
        self._place(self._buf, out)
        self._buf = b""
        if self._joiner is not None:
            out.append(self._joiner.end())
        return b"".join(item for item in out if item is not None)

    def _count(self, data: bytes, off: int) -> None:
        """Until active: note a packet's counter as it passes on (the joiner's start)."""
        b1, b3 = data[off + 1], data[off + 3]
        pid = ((b1 & 0x1F) << 8) | data[off + 2]
        if b3 & 0x10 and pid != 0x1FFF and not b1 & 0x80:
            self._counters[pid] = b3 & 0x0F

    def _decide(self, out: list[bytes | None]) -> None:
        """The junction's first picture came: re-base from the junction on (or leave it be).
        After a discontinuity (`_rejoin`) a clock that goes on (`_goes_on`) as it passed on
        before it keeps the offset in force then (`_keep`); one that goes on as it comes passes
        as it came, its counters run on where they had been rewritten; any other (behind the
        last picture, or more than `JUMP_S` ahead of it) is re-based, in the piece the
        discontinuity began."""
        pending = self._pending
        assert pending is not None
        self._pending = None
        rejoin, self._rejoin = self._rejoin, False
        first = pending[-1]
        pts, dts = _pes_times(first, 0)
        top, last_dts = self._top, self._last_dts
        if top is None and self._before is not None:
            top, last_dts, self._last_pts = self._before  # none passed on since a reconnect
        self._watch = _Watch()  # the step across a junction is no jump
        if pts is None or top is None:
            self._pass_pending(pending, out)
            return
        # The new run's first picture follows the old run's last by a frame, in PTS and DTS.
        last_dts = top if last_dts is None else last_dts
        by_pts = (top + self._frame - pts) % _PTS_MODULO
        by_dts = (last_dts + self._frame - (pts if dts is None else dts)) % _PTS_MODULO
        offset = by_pts if pts_delta(by_dts, by_pts) >= 0 else by_dts
        moved = pts_delta(self._offset, offset)
        kept = self._prior_offset
        on = pts_delta(kept, offset)  # (`moved`, were the offset before it kept)
        if rejoin and kept != self._offset and self._goes_on(pending, on, kept):
            self._keep(pending, out)  # the source's clock goes on as it passed on
            return
        # The clock runs on already (no junction to hide), or a discontinuity's goes on.
        if abs(moved) <= 2 * self._frame or (rejoin and self._goes_on(pending, moved, 0)):
            if rejoin and self._rewritten:  # the timestamps pass as they came, the counters on
                self._joiner = ContinuityJoiner(self._counters)
                self._active = True
            self._pass_pending(pending, out)
            return
        step = pts_delta(self._last_pts, pts) if self._last_pts is not None else 0
        self._offset = offset
        if self._joiner is None:
            self._joiner = ContinuityJoiner(self._counters)
        else:
            out.append(self._joiner.end())
        if not rejoin:
            out.append(None)  # the junction: a new run starts (a discontinuity cut already)
        self._active = True
        self._joiner.segment()  # the counters run on across the junction
        self._unflagged = set()
        self._unflag_left = _CLOCK_PENDING_PACKETS
        if rejoin:
            way = "behind" if moved > 0 else "ahead"
            logger.info(
                "a clock %.2f s %s after a discontinuity re-based", abs(moved) / _CLOCK, way
            )
        else:
            self.junctions.append((step / _CLOCK, (step + moved) / _CLOCK))
            logger.debug("a restart's clock re-based by %.2f s", moved / _CLOCK)
        for pkt in pending:
            self._place(pkt, out)
            self._note_packet(pkt)

    def _resume(self, out: list[bytes | None]) -> None:
        """The first picture after a discontinuity came while jumps had moved the clock: ahead of
        the last picture before it (as both came) by at most `JUMP_S`, the source's clock goes
        on and so does what the jumps added; else it is another clock, which `_decide` takes as
        after any discontinuity (2.8: behind, kept, the jumps' offset stepped the pictures back
        by as much as the clock was behind; 2.13.5: further ahead, they stepped on as far)."""
        pending, marked = self._pending, self._marked
        assert pending is not None and marked is not None
        self._marked = None
        jumped, before = marked
        pts, dts = _pes_times(pending[-1], 0)
        now = pts if dts is None else dts
        ahead = None if now is None else pts_delta(before, now)
        if ahead is None or ahead <= 0 or ahead > _JUMP_TICKS:
            self._rejoin = self._before is not None  # another clock: it follows on
            self._decide(out)
            return
        self._pending = None
        self._offset = self._jumped = jumped
        self._joiner = ContinuityJoiner(self._counters)  # the counters run on across it
        self._active = True
        logger.debug("a jump's re-basing goes on across a discontinuity")
        for pkt in pending:
            if not self._active:
                self._count(pkt, 0)
            self._place(pkt, out)
            self._note_packet(pkt)

    def _pass_pending(self, pending: list[bytes], out: list[bytes | None]) -> None:
        """No junction to hide: the pending packets pass on as any would."""
        for pkt in pending:
            if not self._active:
                self._count(pkt, 0)
            self._place(pkt, out)
            self._note_packet(pkt)

    def _flush_pending(self, out: list[bytes | None]) -> None:
        """No picture came after a junction (or a discontinuity), or a leap was held when the
        input ends or a junction comes: its packets pass on as they are."""
        if self._held is not None:
            self._release(out)
            return
        pending, self._pending = self._pending, None
        self._marked = None
        self._rejoin = False
        for pkt in pending or ():
            if not self._active:
                self._count(pkt, 0)
            self._place(pkt, out)
            self._note_packet(pkt)

    def _follow(self, data: bytes, off: int) -> None:
        """A video PES start (as it came) passes on: its PTS, and re-based the furthest PTS
        and the DTS."""
        pts, dts = _pes_times(data, off)
        if pts is None:
            return
        offset = self._offset
        dts_out = None if dts is None else (dts + offset) % _PTS_MODULO
        self._followed(pts, (pts + offset) % _PTS_MODULO, dts_out)

    def _followed(self, pts: int, shifted: int, dts: int | None) -> None:
        """A picture passed on: its PTS as it came and passed on, and its DTS passed on."""
        if self._last_pts is not None and 0 < pts_delta(self._last_pts, pts) < self._frame:
            self._frame = pts_delta(self._last_pts, pts)
        self._last_pts = pts
        self._before = None
        if self._top is None or pts_delta(self._top, shifted) > 0:
            self._top = shifted
        last_dts = shifted if dts is None else dts
        if self._last_dts is not None and pts_delta(self._last_dts, last_dts) > 0:
            step, self._step = self._step, pts_delta(self._last_dts, last_dts)
            self._spacing = self._step if step is None else min(step, self._step)
        self._last_dts = last_dts

    def _goes_on(self, pending: list[bytes], moved: int, offset: int) -> bool:
        """After a discontinuity, whether the clock goes on with `offset` added (its first
        picture then `moved` from following the last by a frame; everything judged as passed
        on), as inside a run: it runs on (two frames), or it is ahead by a step of at most
        `JUMP_S` (a gap in real time), within twice the pictures' spacing (a slideshow's stills
        seconds apart), or one the other timestamps went on through: past the last picture
        before the discontinuity (sound through a gap in the pictures), or after it, before its
        first picture, each from its own last by at most `JUMP_S`. A source switch's clock,
        every PID's on it, shows none of these. (Without a watch only the first three tell.)"""
        if abs(moved) <= 2 * self._frame:
            return True
        step = self._frame - moved  # the first picture's step past the last
        if moved > 0:  # behind
            return False
        if step <= _JUMP_TICKS or (self._spacing is not None and step <= 2 * self._spacing):
            return True
        prior = self._prior
        if prior is None:
            return False
        if step - prior.covered <= _JUMP_TICKS:
            return True
        for pkt in pending[:-1]:  # (the last is the first picture)
            pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
            for kind, _, value in _stamps(pkt, 0):
                last = prior.stamps.get((pid, kind))
                if last is None:
                    continue
                if -_REORDER_TICKS <= pts_delta(last[0], value + offset) <= _JUMP_TICKS:
                    return True
        return False

    def _keep(self, pending: list[bytes], out: list[bytes | None]) -> None:
        """After a discontinuity, the source's clock goes on as it passed on before it (a
        re-based jump's, a junction's or a switch's offset in force): that offset stays, and
        what jumps added, the counters run on and each PID's first flag goes, as nothing
        changed for the player (2.13.5 review: taken as it came, a gap in the pictures that the
        sound went on through was re-based shut, and the sound stepped back as far)."""
        self._offset, self._jumped = self._prior_offset, self._prior_jumped
        self._joiner = ContinuityJoiner(self._counters)
        self._active = True
        self._unflagged = set()
        self._unflag_left = _CLOCK_PENDING_PACKETS
        logger.debug("a clock goes on across a discontinuity, re-based by %.2f s", self.offset_s)
        for pkt in pending:
            self._place(pkt, out)
            self._note_packet(pkt)

    # -- forward jumps -----------------------------------------------------------------------

    def _watched(
        self, data: bytes, off: int, pid: int, video: bool, held: bool
    ) -> tuple[int, bytes]:
        """A packet that carries a PCR or starts a PES, while jumps are looked for: `_PASS` (it
        passes on with the offset, noted), `_LEAP` (a timestamp leapt: hold from it, noted),
        `_JUMP` (`held`: this picture jumped) or `_REWRITE` with the packet re-based on its own
        (after a jump, or at it)."""
        places = _stamps(data, off)
        if not places:
            return _PASS, b""
        ref = _reference(places) if video else None
        if self._settle is not None and not held:
            return _REWRITE, self._settled(data[off : off + PACKET], pid, places, ref)
        offset = self._offset
        last = self._last_dts
        if ref is not None and last is not None:
            step = pts_delta(last, (ref[1] + offset) % _PTS_MODULO)
            unexplained = self._unexplained(step)
            if unexplained is not None:
                # The new offset: this picture follows the last by a frame, by its DTS.
                new = (last + self._frame - ref[1]) % _PTS_MODULO
                self._leap = (new, step, unexplained, last)
                if held:
                    return _JUMP, b""
                return _BEGIN, b""
        leapt = not held and self._seasoned() and self._leaps(pid, places, ref, offset)
        if leapt:
            self._held = (self._watch.copy(), self._follow_state())
            self._held_at = last
        self._note(pid, places, ref, offset, cover=not held and not leapt)
        return (_LEAP if leapt else _PASS), b""

    def _unexplained(self, step: int) -> float | None:
        """Of a picture's step that makes it a jump, in seconds, what arrival does not explain
        (see `_JUMP_WINDOW_S`); None: no jump."""
        watch = self._watch
        if not self._seasoned():
            return None
        if step <= max(_JUMP_TICKS, 2 * (watch.cadence or 0)) or step > _JUMP_MAX_TICKS:
            return None
        if step - watch.covered <= _JUMP_TICKS:  # the sound (or the PCR) went on through it
            return None
        lead = (watch.progress + step) / _CLOCK - self._credit
        leads = watch.leads
        horizon = self._credit - self._window
        while len(leads) > 1 and leads[0][0] < horizon:
            leads.popleft()
        highest = leads[0][1] if leads else watch.progress / _CLOCK - self._credit
        # 2.8.8: a step arrival explains (a source silent as long, its clock going on) jumps
        # too. VLC plays from a cushion behind the live edge and reaches it with media
        # ahead: it sat such a 6 s step out as a still. What arrival explains is for the log.
        return max(0.0, lead - highest)

    def _seasoned(self) -> bool:
        """Whether the pictures went on long enough for a step to be judged (see
        `_JUMP_HISTORY_TICKS`)."""
        return self._watch.progress >= _JUMP_HISTORY_TICKS

    def _leaps(
        self, pid: int, places: list[tuple[int, int, int]], ref: tuple[int, int] | None, offset: int
    ) -> bool:
        """Whether a timestamp other than a picture's own reference lands more than `JUMP_S`
        (and at most `_JUMP_MAX_TICKS`) past where its last leads (that one plus how far the
        pictures went on since)."""
        stamps = self._watch.stamps
        now = self._last_dts if ref is None else (ref[1] + offset) % _PTS_MODULO
        for kind, _, value in places:
            if ref is not None and kind == ref[0]:
                continue
            prior = stamps.get((pid, kind))
            if prior is None:
                continue
            last, then = prior
            ahead = 0
            if then is not None and now is not None:
                ahead = max(0, pts_delta(then, now))
            leap = pts_delta(last, (value + offset) % _PTS_MODULO) - ahead
            if _JUMP_TICKS < leap <= _JUMP_MAX_TICKS:
                return True
        return False

    def _note(
        self,
        pid: int,
        places: list[tuple[int, int, int]],
        ref: tuple[int, int] | None,
        offset: int,
        cover: bool = True,
    ) -> None:
        """A packet's timestamps pass on with `offset`: the watch learns them (`cover`: how
        far they go past the last picture too; not while a leap is held)."""
        values = {kind: (value + offset) % _PTS_MODULO for kind, _, value in places}
        if ref is not None:
            self._advance(values[ref[0]])
            pts = next(value for kind, _, value in places if kind == _PTS)
            self._followed(pts, values[_PTS], values.get(_DTS))
        self._record(pid, values, cover and ref is None)

    def _record(self, pid: int, values: dict[int, int], cover: bool) -> None:
        """The timestamps passed on (`values` by kind) are each kind's last on `pid`; with
        `cover`, those of a packet that is no picture also say how far past the last picture
        the other timestamps went (a PCR beyond its DTS, a PTS beyond its furthest PTS)."""
        watch = self._watch
        stamps = watch.stamps
        for kind, value in values.items():
            stamps[(pid, kind)] = (value, self._last_dts)
            if not cover:
                continue
            mark = self._last_dts if kind == _PCR else self._top
            if mark is not None:
                watch.covered = max(watch.covered, pts_delta(mark, value))

    def _note_packet(self, pkt: bytes) -> None:
        """A packet passed on with the offset, out of the scan's order (pending): the watch
        learns its timestamps, and a picture is followed."""
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        video = pid == self._video_pid and bool(pkt[1] & 0x40)
        if not self._watching:
            if video:
                self._follow(pkt, 0)
            return
        places = _stamps(pkt, 0)
        if places:
            self._note(pid, places, _reference(places) if video else None, self._offset)

    def _advance(self, now: int) -> None:
        """The pictures' clock moves to `now` (passed on): their progress against arrival."""
        watch = self._watch
        if self._last_dts is not None:
            step = pts_delta(self._last_dts, now)
            if step < -_REORDER_TICKS:  # a restart no junction reported: measured afresh
                watch.progress, watch.cadence = 0, None
                watch.leads.clear()
            else:
                watch.progress += step
                if step > 0:
                    watch.cadence = step
        watch.covered = 0  # a picture: what the others fill is measured from it
        lead = watch.progress / _CLOCK - self._credit
        leads = watch.leads
        while leads and leads[-1][1] <= lead:
            leads.pop()
        leads.append((self._credit, lead))
        horizon = self._credit - self._window
        while len(leads) > 1 and leads[0][0] < horizon:
            leads.popleft()

    def _begin(self) -> None:
        """A picture jumped (`_leap`): from here on the new offset, settling first."""
        offset, step, unexplained, before = self._leap
        moved = pts_delta(self._offset, offset)
        self._settle = (self._offset, before)
        self._offset = offset
        self._jumped = (self._jumped + moved) % _PTS_MODULO
        if self._joiner is None:
            self._joiner = ContinuityJoiner(self._counters)
        self._active = True
        self._unflagged = set()
        self._unflag_left = _CLOCK_PENDING_PACKETS
        self.jumps.append((step / _CLOCK, unexplained))
        logger.info(
            "The channel's clock leapt %.1f s ahead (%.1f s more than arrived); it runs on.",
            step / _CLOCK,
            unexplained,
        )

    def _settled(
        self,
        packet: bytes,
        pid: int,
        places: list[tuple[int, int, int]],
        ref: tuple[int, int] | None,
    ) -> bytes:
        """After a jump: the packet with each timestamp moved by the old offset or the new,
        whichever lands nearer its own last (and where that leads); the picture's reference
        first, which moves the pictures' clock the others are judged by."""
        assert self._settle is not None
        old, start = self._settle
        new = self._offset
        buf = bytearray(packet)
        chosen: dict[int, int] = {}
        first = ref[0] if ref is not None else -1
        prev_last_dts = self._last_dts
        for kind, at, value in sorted(places, key=lambda place: place[0] != first):
            moved = (value + new) % _PTS_MODULO
            value_out = self._nearer((pid, kind), (value + old) % _PTS_MODULO, moved)
            chosen[kind] = value_out
            if kind == _PCR:
                _write_pcr(buf, at, value_out)
            else:
                _write_timestamp(buf, at, value_out)
            if kind == first:
                self._advance(value_out)
                self._last_dts = value_out
        if ref is not None:
            self._last_dts = prev_last_dts
            pts = next(value for kind, _, value in places if kind == _PTS)
            self._followed(pts, chosen[_PTS], chosen.get(_DTS))
        self._record(pid, chosen, ref is None)
        last = self._last_dts
        if last is not None and abs(pts_delta(start, last)) >= _JUMP_SETTLE_TICKS:
            self._settle = None  # settled: the new offset alone from here
        return bytes(buf)

    def _nearer(self, key: tuple[int, int], kept: int, moved: int) -> int:
        """`kept` (the old offset) or `moved` (the new): whichever lands nearer the last of its
        kind on its PID, or where that leads now; `moved` for a first."""
        prior = self._watch.stamps.get(key)
        if prior is None:
            return moved
        last, then = prior
        ahead = 0
        if then is not None and self._last_dts is not None:
            ahead = max(0, pts_delta(then, self._last_dts))
        leads = (last + ahead) % _PTS_MODULO

        def miss(value: int) -> int:
            return min(abs(pts_delta(last, value)), abs(pts_delta(leads, value)))

        return kept if miss(kept) < miss(moved) else moved

    def _confirm(self, out: list[bytes | None]) -> None:
        """A held picture jumped: the held packets pass on settled from the leap on, as if the
        jump had been known there."""
        pending, held = self._pending, self._held
        assert pending is not None and held is not None
        self._pending = self._held = None
        self._held_at = None
        self._watch = held[0]
        self._restore_follow(held[1])
        self._begin()
        video_pid = self._video_pid
        for pkt in pending:
            places = _stamps(pkt, 0)
            if not places:
                self._place(pkt, out)
                continue
            pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
            video = pid == video_pid and bool(pkt[1] & 0x40)
            ref = _reference(places) if video else None
            if self._settle is None:  # (settled within what was held)
                self._place(pkt, out)
                self._note(pid, places, ref, self._offset)
            else:
                self._put(self._settled(pkt, pid, places, ref), out)

    def _release(self, out: list[bytes | None]) -> None:
        """No picture jumped after a leap: what was held passes on as it came (noted)."""
        pending, self._pending = self._pending, None
        self._held = None
        self._held_at = None
        for pkt in pending or ():
            if not self._active:
                self._count(pkt, 0)
        self._place(b"".join(pending or ()), out)

    def _waited(self) -> bool:
        """Whether the pictures moved on `_JUMP_WAIT_TICKS` since a leap without a jump."""
        held_at, last = self._held_at, self._last_dts
        return (
            held_at is not None
            and last is not None
            and (abs(pts_delta(held_at, last)) > _JUMP_WAIT_TICKS)
        )

    def _follow_state(self) -> tuple[int | None, ...]:
        return (self._last_pts, self._top, self._last_dts, self._frame) + (
            self._before if self._before is not None else (None, None, None)
        )

    def _restore_follow(self, state: tuple[int | None, ...]) -> None:
        self._last_pts, self._top, self._last_dts, frame, top, last_dts, last_pts = state
        self._frame = frame if frame is not None else self._frame
        self._before = None if top is None else (top, last_dts, last_pts)

    # -- passing on ------------------------------------------------------------------------

    def _put(self, packet: bytes, out: list[bytes | None]) -> None:
        """A packet rewritten on its own passes on (with the counters, unflagged)."""
        if self._active:
            self._join(packet, out)
        else:
            out.append(packet)

    def _place(self, data: bytes, out: list[bytes | None]) -> None:
        """Pass bytes on: as they are, or once active re-based, unflagged after a junction,
        with the counters running on."""
        if not data:
            return
        if not self._active:
            out.append(data)
            return
        buf = bytearray(data)
        n = len(buf)
        offset = self._offset
        if n % PACKET == 0 and n >= 4 * PACKET and data[0:n:PACKET].count(SYNC) == n // PACKET:
            n_pkts = n // PACKET
            m1 = data[1:n:PACKET].translate(_PUSI_LUT)
            m3 = data[3:n:PACKET].translate(_AFC_LUT)
            mask = (int.from_bytes(m1, "little") | int.from_bytes(m3, "little")).to_bytes(
                n_pkts, "little"
            )
            idx = mask.find(1, 0)
            while idx >= 0:
                _shift_packet(buf, idx * PACKET, offset)
                idx = mask.find(1, idx + 1)
            self._join(bytes(buf), out)
            return
        at, start = 0, 0
        while at < n:
            if at + PACKET <= n and buf[at] == SYNC:
                if buf[at + 1] & 0x40 or buf[at + 3] & 0x20:
                    _shift_packet(buf, at, offset)
                at += PACKET
                continue
            # Out of packet sync (a desync inside the run, or the input's partial tail): the
            # packets before it go through the joiner, these bytes as they are (the segmenter
            # skips them), and the packets after it are re-based too.
            self._join(bytes(buf[start:at]), out)
            resync = at + 1
            while resync < n and not (
                buf[resync] == SYNC
                and resync + PACKET <= n
                and (resync + PACKET == n or buf[resync + PACKET] == SYNC)
            ):
                resync += 1
            out.append(bytes(buf[at:resync]))
            start = at = resync
        self._join(bytes(buf[start:at]), out)

    def _join(self, data: bytes, out: list[bytes | None]) -> None:
        """Whole re-based packets through the joiner (counters on), unflagged after a junction."""
        if not data:
            return
        assert self._joiner is not None
        last = dict(self._joiner.counters) if self._unflag_left > 0 else None
        joined = self._joiner.feed(data)
        out.append(joined if last is None else self._unflag(joined, last))

    def _unflag(self, data: bytes, last: dict[int, int]) -> bytes:
        """After a junction: each PID's first discontinuity_indicator goes when it announces
        nothing any more (its counter runs on, and its clock does); one over a counter that
        still jumps (the next restart's tables, say) stays."""
        buf = bytearray(data)
        at, n = 0, len(buf)
        while at + PACKET <= n and buf[at] == SYNC and self._unflag_left > 0:
            self._unflag_left -= 1
            b3 = buf[at + 3]
            pid = ((buf[at + 1] & 0x1F) << 8) | buf[at + 2]
            if b3 & 0x20 and buf[at + 4] and buf[at + 5] & 0x80 and pid not in self._unflagged:
                self._unflagged.add(pid)
                previous = last.get(pid)
                cc = b3 & 0x0F
                if previous is None or cc == ((previous + 1) & 0x0F if b3 & 0x10 else previous):
                    buf[at + 5] &= 0x7F
            if b3 & 0x10:
                last[pid] = b3 & 0x0F
            at += PACKET
        return bytes(buf)


def _stamps(data: bytes | bytearray, off: int) -> list[tuple[int, int, int]]:
    """The timestamps a re-basing moves in the packet at `off` (as `_shift_packet` does): its
    PCR base, its PES header's PTS and DTS, each as (kind, its place from the packet's start,
    its value); none with the transport error flag."""
    b1, b3 = data[off + 1], data[off + 3]
    if b1 & 0x80:
        return []
    found: list[tuple[int, int, int]] = []
    start = 4
    if b3 & 0x20:
        length = data[off + 4]
        start = 5 + length
        if length >= 7 and data[off + 5] & 0x10:
            found.append((_PCR, 6, _pcr_base(data, off + 6)))
    if not b1 & 0x40 or not b3 & 0x10 or start + 14 > PACKET:
        return found
    at = off + start
    if data[at : at + 3] != _START_CODE or data[at + 3] in _NO_PES_HEADER:
        return found
    if data[at + 6] & 0xC0 != 0x80:
        return found
    flags = data[at + 7] >> 6
    if flags & 2:
        found.append((_PTS, start + 9, _timestamp(data, at + 9)))
        if flags == 3 and start + 19 <= PACKET:
            found.append((_DTS, start + 14, _timestamp(data, at + 14)))
    return found


def _reference(places: list[tuple[int, int, int]]) -> tuple[int, int] | None:
    """A picture's reference on the pictures' clock: (kind, value) of its DTS, else its PTS."""
    pts = None
    for kind, _, value in places:
        if kind == _DTS:
            return kind, value
        if kind == _PTS:
            pts = (kind, value)
    return pts


# PES stream_ids without the optional header (no PTS or DTS): program stream map, padding,
# private stream 2, ECM, EMM, DSM-CC, H.222.1 type E, program stream directory.
_NO_PES_HEADER = frozenset((0xBC, 0xBE, 0xBF, 0xF0, 0xF1, 0xF2, 0xF8, 0xFF))


def _pes_times(pkt: bytes | bytearray, off: int) -> tuple[int | None, int | None]:
    """(PTS, DTS) of the PES starting in the packet at `off`, None where it has none."""
    afc = (pkt[off + 3] >> 4) & 3
    start = off + 4
    if afc & 2:
        start = off + 5 + pkt[off + 4]
    end = off + PACKET
    if not afc & 1 or start + 14 > end or pkt[start : start + 3] != _START_CODE:
        return None, None
    if pkt[start + 3] in _NO_PES_HEADER or pkt[start + 6] & 0xC0 != 0x80:  # no optional header
        return None, None
    flags = pkt[start + 7] >> 6
    pts = dts = None
    if flags & 2:
        pts = _timestamp(pkt, start + 9)
        if flags == 3 and start + 19 <= end:
            dts = _timestamp(pkt, start + 14)
    return pts, dts


def _timestamp(data: bytes | bytearray, at: int) -> int:
    return (
        ((data[at] >> 1) & 7) << 30
        | data[at + 1] << 22
        | (data[at + 2] >> 1) << 15
        | data[at + 3] << 7
        | data[at + 4] >> 1
    )


def _write_timestamp(buf: bytearray, at: int, value: int) -> None:
    """Write a 33-bit PTS or DTS at `at`, keeping its 4-bit prefix and the marker bits."""
    buf[at] = (buf[at] & 0xF0) | ((value >> 29) & 0x0E) | 1
    buf[at + 1] = (value >> 22) & 0xFF
    buf[at + 2] = ((value >> 14) & 0xFE) | 1
    buf[at + 3] = (value >> 7) & 0xFF
    buf[at + 4] = ((value << 1) & 0xFE) | 1


def _write_pcr(buf: bytearray, at: int, base: int) -> None:
    """Write a 33-bit PCR base into the six PCR bytes at `at`, keeping their extension."""
    buf[at] = base >> 25
    buf[at + 1] = (base >> 17) & 0xFF
    buf[at + 2] = (base >> 9) & 0xFF
    buf[at + 3] = (base >> 1) & 0xFF
    buf[at + 4] = ((base & 1) << 7) | (buf[at + 4] & 0x7F)


def _shift_packet(buf: bytearray, at: int, offset: int) -> None:
    """Move the PCR base and the PES header's PTS and DTS of the packet at `at` by `offset`."""
    b1, b3 = buf[at + 1], buf[at + 3]
    if b1 & 0x80:  # the transport error flag: the header is untrusted
        return
    start = at + 4
    if b3 & 0x20:
        length = buf[at + 4]
        start = at + 5 + length
        if length >= 7 and buf[at + 5] & 0x10:
            _write_pcr(buf, at + 6, (_pcr_base(buf, at + 6) + offset) % _PTS_MODULO)
    end = at + PACKET
    if not b1 & 0x40 or not b3 & 0x10 or start + 14 > end:
        return
    if buf[start : start + 3] != _START_CODE or buf[start + 3] in _NO_PES_HEADER:
        return
    if buf[start + 6] & 0xC0 != 0x80:
        return
    flags = buf[start + 7] >> 6
    if flags & 2:
        pts = (_timestamp(buf, start + 9) + offset) % _PTS_MODULO
        _write_timestamp(buf, start + 9, pts)
        if flags == 3 and start + 19 <= end:
            dts = (_timestamp(buf, start + 14) + offset) % _PTS_MODULO
            _write_timestamp(buf, start + 14, dts)


_RELABEL_PES = 3  # PES starts in a row of a codec the PMT misnames before it is renamed
_RELABEL_HOLD_PACKETS = 64  # a PMT section spanning packets is held this long at most
_CODEC_FAMILY = {0x03: "mpeg", 0x04: "mpeg", 0x0F: "aac", 0x11: "latm", 0x81: "ac3", 0x87: "ac3"}
_CODEC_FAMILY.update({0x1B: "h264", _HEVC: "hevc"})
_VIDEO_FAMILIES = ("h264", "hevc")
_ADTS_RATES: tuple[int, ...] = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000)
_ADTS_RATES += (12000, 11025, 8000, 7350)  # Hz by ADTS sampling_frequency_index
_MOVED_PID_FIRST = 0x1F00  # a sound whose format changed moves to the first free PID from here


def _sniffed_type(es: bytes) -> int | None:
    """The stream type the first bytes of an audio PES's payload show: 0x0F for ADTS AAC (a
    12-bit sync, layer 00), 0x03 or 0x04 for MPEG-1 or -2 audio (an 11-bit sync and a layer),
    0x81 for AC-3 (0x0B77); None for anything else."""
    if len(es) < 2:
        return None
    if es[0] == 0x0B:
        return 0x81 if es[1] == 0x77 else None
    if es[0] != 0xFF:
        return None
    if es[1] & 0xF6 == 0xF0:
        return 0x0F
    if es[1] & 0xE0 == 0xE0 and es[1] & 0x06:
        return 0x03 if es[1] & 0x18 == 0x18 else 0x04
    return None


def _sniffed_video(es: bytes) -> int | None:
    """The stream type a video PES's first bytes show: 0x1B for an H.264 access unit delimiter
    (NAL 0x09 and its primary_pic_type byte) or sequence parameter set, else 0x24 for an HEVC
    access unit delimiter, VPS or SPS (layer 0); None for neither. H.264 counts first: its NAL
    header bytes there are odd, which no single-layer HEVC NAL's is, while one provider's H.264
    carries an HEVC access unit delimiter in front of each picture's own."""
    found = None
    at = es.find(b"\x00\x00\x01")
    while 0 <= at and at + 5 <= len(es):
        b0, b1 = es[at + 3], es[at + 4]
        if (b0 == 0x09 and b1 & 0x1F == 0x10) or (b0 & 0x9F == 0x07 and b0 & 0x60):
            return 0x1B
        if b0 in (0x40, 0x42, 0x46) and 1 <= b1 <= 7:
            found = _HEVC
        at = es.find(b"\x00\x00\x01", at + 3)
    return found


class CodecRelabeler:
    """Renames a stream's codec in the PMT when its PES carry another one.

    One provider alternates sources behind a channel and sometimes keeps the old source's PMT:
    it declares MPEG audio (stream_type 0x03) while the PES carry ADTS AAC, and VLC decodes
    them with the MPEG audio decoder: silence (ffprobe too). Another's channel switched from
    HEVC to H.264 and kept declaring HEVC (0x24): no picture decodes, and the last one stays on
    screen. At each PES start of a PID the PMT lists as MPEG audio, AAC, LATM, AC-3, H.264 or
    HEVC, the payload's first bytes tell the codec (`_sniffed_type`, `_sniffed_video`; anything
    else counts for nothing). After `_RELABEL_PES` PES in a row of a codec the PMT does not
    declare, every following PMT names that one (0x0F, 0x03 or 0x04, 0x81; 0x1B or 0x24) with
    its CRC32 recomputed; the same way back once the PES carry what the provider declares
    again. A renaming is forgotten when the provider's PMT declares another type for
    that PID, names another PMT PID, or a reconnect comes (`reconnect()`): its PMT is trusted
    again until its PES disagree anew. From the first renaming on, the version_number is this
    stage's: the last one written plus one whenever the section written differs from the last
    one (so VLC re-creates the stream with the right decoder, and a seek back to a segment
    whose header PMT names the stream otherwise sees another version), else the same. So it is
    too from the first PMT whose content changed while its version did not: an encoder that
    restarts may switch its sound from MPEG audio to AAC and back on one PID, say so in its
    PMT and keep version 0 each time, and VLC 3 ignores a PMT whose version it has seen (it
    decodes the AAC as MPEG audio: silence until the old codec returns). Until then every PMT
    passes as it came. Only the map of the program the PAT lists first counts: another
    program's on the same PID passes as it came. A PMT
    section spanning packets is held with the packets after it until it ends
    (`_RELABEL_HOLD_PACKETS` at most, then it passes as it came), and only a section whose CRC
    holds is changed. While the PES agree with the PMT nothing changes. It reads the bytes on
    their way to the segmenter (raw TS and HLS), whose segment headers then carry the renamed
    PMT; `flush()` before a discontinuity or the end passes on what it holds.

    The same channel's sound went from 44.1 to 48 kHz AAC at that switch, on its PID and type:
    VLC 3 restarted its audio output at the old rate and dropped about 40 ms twice a second (a
    stutter), and a new PMT version alone keeps that decoder. So an ADTS sound whose sampling
    rate or channel configuration changes for `_RELABEL_PES` PES in a row moves to another PID
    (`_MOVED_PID_FIRST` on, the first one its PMT does not list; the next change moves it back)
    from the next PMT of the program on: the PMT names the new PID (the PCR PID too when the
    sound carries the PCR), and every packet of the sound from there on carries it. VLC then
    creates a new stream with a new decoder: about 30 ms of sound go missing once. A move
    stays across a reconnect (VLC's decoder does too) and is forgotten with the PMT PID.
    """

    def __init__(self) -> None:
        self._buf = b""  # a partial packet, or a PMT section that spans packets and the rest
        self._pmt_pid: int | None = None
        self._program: int | None = None  # the program the PAT lists first
        self._declared: dict[int, int] = {}  # PID -> the stream type its PMT declares
        self._renamed: dict[int, int] = {}  # PID -> the stream type written instead
        self._streak: dict[int, tuple[int, int]] = {}  # PID -> (sniffed type, PES in a row)
        self._format: dict[int, tuple[int, int]] = {}  # AAC PID -> (rate index, channels) VLC has
        self._format_streak: dict[int, tuple[tuple[int, int], int]] = {}  # PID -> (format, PES)
        self._move: set[int] = set()  # PIDs whose sound moves at the next PMT
        self._moved: dict[int, int] = {}  # PID -> the PID written instead
        self._managed = False  # a renaming came: the version_number is this stage's
        self._version: int | None = None  # the last version_number written
        self._written = b""  # the last section written, but for its version and CRC
        self._last_pat = b""
        self._last_pmt = b""
        self.renamings: deque[tuple[int, int, int]] = deque(maxlen=_TRIMS_KEPT)  # (PID, from, to)
        self.moves: deque[tuple[int, int]] = deque(maxlen=_TRIMS_KEPT)  # (PID, PID written)

    def feed(self, chunk: bytes) -> bytes:
        """Take bytes; return what passes on (a partial packet waits for the next bytes)."""
        data = self._buf + chunk if self._buf else bytes(chunk)
        out: bytearray | None = None
        n = len(data)
        off = 0
        whole = n - n % PACKET
        if (
            not self._moved
            and whole >= 4 * PACKET
            and data[0:whole:PACKET].count(SYNC) == whole // PACKET
        ):
            pusi = data[1:whole:PACKET].translate(_PUSI_NOERR_LUT)
            idx = pusi.find(1, 0)
            broke = False
            while idx >= 0:
                off = idx * PACKET
                b1 = data[off + 1]
                pid = ((b1 & 0x1F) << 8) | data[off + 2]
                if pid in self._declared:
                    self._sniff(pid, data, off)
                elif pid == 0:
                    self._on_pat(data, off)
                elif pid == self._pmt_pid:
                    done = self._on_pmt(data, off)
                    if done is None and n - off <= _RELABEL_HOLD_PACKETS * PACKET:
                        self._buf = data[off:]
                        return bytes(out[:off]) if out is not None else data[:off]
                    if done:
                        if out is None:
                            out = bytearray(data)
                        for at, value in done:
                            out[at] = value
                    if self._moved:
                        off += PACKET
                        broke = True
                        break
                idx = pusi.find(1, idx + 1)
            if not broke:
                off = whole
        while off + PACKET <= n:
            if data[off] != SYNC:
                found = data.find(_SYNC_BYTE, off + 1)
                off = n if found < 0 else found
                continue
            b1 = data[off + 1]
            if b1 & 0x40 and not b1 & 0x80:
                pid = ((b1 & 0x1F) << 8) | data[off + 2]
                if pid in self._declared:
                    self._sniff(pid, data, off)
                elif pid == 0:
                    self._on_pat(data, off)
                elif pid == self._pmt_pid:
                    done = self._on_pmt(data, off)
                    if done is None and n - off <= _RELABEL_HOLD_PACKETS * PACKET:
                        self._buf = data[off:]  # it ends in a later packet: held from here
                        return bytes(out[:off]) if out is not None else data[:off]
                    if done:  # (None: it never ended within the bound; as it came)
                        if out is None:
                            out = bytearray(data)
                        for at, value in done:
                            out[at] = value
            if self._moved:
                to = self._moved.get(((b1 & 0x1F) << 8) | data[off + 2])
                if to is not None:
                    if out is None:
                        out = bytearray(data)
                    out[off + 1] = (b1 & 0xE0) | (to >> 8)
                    out[off + 2] = to & 0xFF
            off += PACKET
        self._buf = data[off:]
        return bytes(out[:off]) if out is not None else data[:off]

    def flush(self) -> bytes:
        """A discontinuity or the end comes next: what is held passes on as it came."""
        held, self._buf = self._buf, b""
        return held

    def reconnect(self) -> None:
        """A new connection (or an HLS discontinuity) comes next: its PMT is trusted again."""
        self._renamed.clear()
        self._streak.clear()
        self._format_streak.clear()

    def _on_pat(self, data: bytes, off: int) -> None:
        section = _section_at(data, off)
        if section is None or section == self._last_pat:
            return
        if section[0] != 0x00 or _crc32(section):
            return
        self._last_pat = section
        for i in range(8, len(section) - 4 - 3, 4):
            program = (section[i] << 8) | section[i + 1]
            if program:  # program 0 is the network table
                pmt_pid = ((section[i + 2] & 0x1F) << 8) | section[i + 3]
                if pmt_pid != self._pmt_pid:
                    self._pmt_pid = pmt_pid
                    self._last_pmt = b""
                    self._declared.clear()
                    self._renamed.clear()
                    self._streak.clear()
                    self._format.clear()
                    self._format_streak.clear()
                    self._move.clear()
                    self._moved.clear()
                    if not self._managed:  # a map elsewhere: nothing to compare it with yet
                        self._version, self._written = None, b""
                self._program = program
                return

    def _on_pmt(self, data: bytes, off: int) -> list[tuple[int, int]] | None:
        """Read the PMT section starting at `off`: its streams' declared types, and the bytes
        to change ((offset in `data`, value)); None while it ends beyond `data`."""
        raw = _section_at(data, off)
        if raw is not None:
            if (
                raw == self._last_pmt
                and not self._managed
                and not self._renamed
                and not self._move
                and not self._moved
            ):
                return []
            if len(raw) < 16 or raw[0] != 0x02 or _crc32(raw):
                return []
            afc = (data[off + 3] >> 4) & 3
            start = off + (5 + data[off + 4] if afc & 2 else 4)
            begin = start + 1 + data[start]
            places: list[int] | None = None
            section = bytearray(raw)
        else:
            places = _section_places(data, off, self._pmt_pid)
            if places is None:
                return None
            section = bytearray(data[at] for at in places)
            if len(section) < 16 or section[0] != 0x02 or _crc32(bytes(section)):
                return []
            begin = 0
        if self._program is not None and (section[3] << 8) | section[4] != self._program:
            return []  # another program's map on the same PID
        if not section[5] & 1:
            return []  # a map announced for later (current_next 0): VLC applies the current one
        end = len(section) - 4
        i = 12 + (((section[10] & 0x0F) << 8) | section[11])
        declared: dict[int, int] = {}
        entries: list[tuple[int, int]] = []  # (where each stream's entry starts, its PID)
        while i + 5 <= end:
            stream_type = section[i]
            pid = ((section[i + 1] & 0x1F) << 8) | section[i + 2]
            entries.append((i, pid))
            if stream_type in _CODEC_FAMILY:
                declared[pid] = stream_type
                if self._declared.get(pid, stream_type) != stream_type:
                    self._renamed.pop(pid, None)  # the provider's PMT says otherwise now
                    self._streak.pop(pid, None)
                    self._format.pop(pid, None)  # another codec: VLC makes another decoder
                    self._format_streak.pop(pid, None)
                renamed = self._renamed.get(pid)
                if renamed is not None:
                    section[i] = renamed
            i += 5 + (((section[i + 3] & 0x0F) << 8) | section[i + 4])
        for pid in set(self._renamed) - set(declared):
            del self._renamed[pid]  # no longer listed
        for pid in set(self._moved) - set(declared):
            del self._moved[pid]
        self._declared = declared
        pcr = ((section[8] & 0x1F) << 8) | section[9]
        for pid in sorted(self._move & declared.keys()):
            if pid in self._moved:
                del self._moved[pid]  # back where it came
            else:
                taken = {p for _, p in entries} | set(self._moved.values()) | {pcr, self._pmt_pid}
                self._moved[pid] = next(
                    p for p in range(_MOVED_PID_FIRST, 0x1FFF) if p not in taken
                )
            self._managed = True
            self.moves.append((pid, self._moved.get(pid, pid)))
        self._move.clear()
        for at, pid in entries + [(7, pcr)]:  # (the PCR PID sits where an entry's would at 7)
            to = self._moved.get(pid)
            if to is not None:
                section[at + 1] = (section[at + 1] & 0xE0) | (to >> 8)
                section[at + 2] = to & 0xFF
        written = bytes(section[:5]) + bytes([section[5] & 0xC1]) + bytes(section[6:-4])
        version = (section[5] >> 1) & 0x1F
        if not self._managed and self._written and written != self._written:
            if version == self._version:
                self._managed = True  # VLC would ignore this one: the versions are ours now
                logger.info("The program map changed under the same version: it is renumbered.")
        if self._managed:
            if written != self._written and self._version is not None:
                version = (self._version + 1) & 0x1F
            elif self._version is not None:
                version = self._version
        self._version, self._written = version, written
        if not self._managed:
            if raw is not None:
                self._last_pmt = raw
            return []
        self._last_pmt = b""
        section[5] = (section[5] & 0xC1) | (version << 1)
        section[-4:] = _crc32(bytes(section[:-4])).to_bytes(4, "big")
        if places is None:
            return [
                (begin + k, section[k])
                for k in range(len(section))
                if section[k] != data[begin + k]
            ]
        return [(at, section[k]) for k, at in enumerate(places) if section[k] != data[at]]

    def _sniff(self, pid: int, data: bytes, off: int) -> None:
        pkt = data[off : off + PACKET]
        es = pkt[_pes_start(pkt)[2] :]
        declared = self._declared[pid]
        video = _CODEC_FAMILY[declared] in _VIDEO_FAMILIES
        found = (_sniffed_video if video else _sniffed_type)(es)
        if found is None:
            return
        written = self._renamed.get(pid, declared)
        if _CODEC_FAMILY[found] == _CODEC_FAMILY[written]:
            self._streak.pop(pid, None)
            if found == 0x0F:
                self._follow_format(pid, es)
            return
        last, count = self._streak.get(pid, (found, 0))
        count = count + 1 if _CODEC_FAMILY[last] == _CODEC_FAMILY[found] else 1
        if count < _RELABEL_PES:
            self._streak[pid] = (found, count)
            return
        del self._streak[pid]
        if _CODEC_FAMILY[found] == _CODEC_FAMILY[declared]:
            del self._renamed[pid]  # what the provider's PMT declares again
        else:
            self._renamed[pid] = found
        self._format.pop(pid, None)  # another codec: VLC makes another decoder
        self._format_streak.pop(pid, None)
        self._managed = True
        to = self._renamed.get(pid, declared)
        self.renamings.append((pid, written, to))
        logger.info(
            "%s PID %#x carries stream type %#x, not %#x: its PMT is renamed.",
            "Video" if video else "Audio",
            pid,
            to,
            written,
        )

    def _follow_format(self, pid: int, es: bytes) -> None:
        """Note an ADTS frame's format; after `_RELABEL_PES` PES in a row of another one than
        VLC's decoder has, the sound moves to another PID at the next PMT."""
        if len(es) < 4 or (es[2] >> 2) & 0x0F >= len(_ADTS_RATES):
            return
        found = ((es[2] >> 2) & 0x0F, ((es[2] & 0x01) << 2) | (es[3] >> 6))
        if self._format.setdefault(pid, found) == found:
            self._format_streak.pop(pid, None)
            return
        last, count = self._format_streak.get(pid, (found, 0))
        count = count + 1 if last == found else 1
        if count < _RELABEL_PES:
            self._format_streak[pid] = (found, count)
            return
        del self._format_streak[pid]
        self._format[pid] = found
        self._move.add(pid)
        logger.info(
            "Audio PID %#x changed to %d Hz, %d channels: it moves to another PID.",
            pid,
            _ADTS_RATES[found[0]],
            found[1],
        )


# 2.9, `SoundClock`: a sound whose stamps drift from the pictures' is stamped from its length.
_SOUND_WINDOW_S = 60.0  # the provider's stamps are judged against the sound's length over this
_SOUND_SPAN_S = 30.0  # ... once at least this much sound came
_SOUND_DRIFT = 0.005  # stamps this much faster or slower than the sound: it is restamped
_SOUND_GAP_S = 5.0  # a sound stamped this far behind the pictures it came with: restamped ...
_SOUND_AHEAD_S = 30.0  # ... or this far ahead (closer ahead, a mux may hold it so: legal) ...
_SOUND_GAP_SPAN_S = 2.0  # ... once this much of it came (as it is, it plays nowhere)
_SOUND_CALM_DRIFT = 0.001  # the provider's stamps within this of the sound's length and ...
_SOUND_CALM_GAP_S = 1.0  # ... this near the pictures again: they pass as they come
_SOUND_WANDER_S = 1.5  # restamped sound this far from where it was anchored: anchored again
_SOUND_STEP_S = 1.0  # a provider's stamp this far off the sound's length since the last: a step
_SOUND_KEEP = 16  # the latest offsets from the pictures' clock the wander is judged on
_SOUND_SEEN = 4096  # PES starts noted at most (frames that can't be counted keep no window)
_SOUND_STALE_S = 1.0  # no PCR over this much sound: the pictures' clock is not known
_SOUND_BLIND_S = 2.0  # restamped sound waits this long for a clock to anchor on, dropped
# 2.9.5: sound sent this far ahead of the pictures' clock waits in the stream until they come
# (libVLC 3 discards sound that reaches its decoder much more than 3 s early) ...
_SOUND_EARLY_S = 1.5
_SOUND_HOLD_S = 15.0  # ... while at most this much of it waits (more: no pictures to wait for)
_SOUND_KINDS = {0x03: "mpeg", 0x04: "mpeg", 0x0F: "aac"}
_SOUND_HEAD = {"mpeg": 4, "aac": 7}  # the bytes a frame header is read from
_MPEG_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
_MPEG_KBPS = {  # (1: MPEG-1, 2: MPEG-2 and 2.5; layer bits 3: I, 2: II, 1: III)
    (1, 3): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (1, 1): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 3): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2, 1): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_VIDEO_STREAM_TYPES = frozenset((0x01, 0x02, 0x10, 0x1B, 0x24, 0x42, 0xD1, 0xEA))


def _sound_frame(kind: str, head: bytes) -> tuple[int, float] | None:
    """(its size in bytes, its length in 90 kHz ticks) of the audio frame whose header is
    `head`; None when `head` is no such header (or one whose size can't be known)."""
    if head[0] != 0xFF:
        return None
    b1, b2 = head[1], head[2]
    if kind == "aac":
        if b1 & 0xF6 != 0xF0 or (b2 >> 2) & 0x0F >= len(_ADTS_RATES):
            return None
        size = ((head[3] & 0x03) << 11) | (head[4] << 3) | (head[5] >> 5)
        if size < 7:
            return None
        samples = 1024 * ((head[6] & 0x03) + 1)
        return size, samples * _CLOCK / _ADTS_RATES[(b2 >> 2) & 0x0F]
    version, layer = (b1 >> 3) & 3, (b1 >> 1) & 3
    if b1 & 0xE0 != 0xE0 or version == 1 or layer == 0 or (b2 >> 2) & 3 == 3:
        return None
    kbps = _MPEG_KBPS[(1 if version == 3 else 2, layer)][b2 >> 4] if b2 >> 4 < 15 else 0
    if not kbps:
        return None  # free format, or a bad index: its size can't be read
    rate = _MPEG_RATES[version][(b2 >> 2) & 3]
    pad = (b2 >> 1) & 1
    if layer == 3:
        return (12 * kbps * 1000 // rate + pad) * 4, 384 * _CLOCK / rate
    samples = 1152 if layer == 2 or version == 3 else 576
    return samples // 8 * kbps * 1000 // rate + pad, samples * _CLOCK / rate


@dataclass(slots=True)
class _SoundTrack:
    """One sound's frames, as `SoundClock` counts and stamps them."""

    kind: str  # "mpeg" or "aac"
    ticks: float = 0.0  # the length of the frames begun so far (90 kHz)
    head: bytes = b""  # a frame header begun in an earlier packet
    skip: int = 0  # bytes to the next frame header
    synced: bool = False  # a header was found: each next one is where its frame ended
    resyncs: deque = field(default_factory=deque)  # ticks where a header was not
    # (provider's PTS, ticks, the pictures' clock as it came) per PES start
    seen: deque = field(default_factory=lambda: deque(maxlen=_SOUND_SEEN))
    # (provider's PTS, ticks, the pictures' clock) of the latest PES starts that came with
    # one (2.9.5: in a lump of sound the latest come with none)
    clocked: deque = field(default_factory=lambda: deque(maxlen=_SOUND_KEEP))
    last: tuple[int, float] | None = None  # (provider's PTS, ticks) of the PES before
    active: bool = False
    by_clock: bool = False  # restamped for its distance from the pictures (not drift alone)
    anchor: tuple[float, int] | None = None  # (ticks, PTS written there)
    offset: float | None = None  # the written PTS less the pictures' clock when anchored
    offsets: deque = field(default_factory=lambda: deque(maxlen=_SOUND_KEEP))
    pcr_mark: tuple[int, float] = (-1, 0.0)  # (PCRs counted, ticks) when one last came
    blind: float | None = None  # ticks since which restamped sound waits for a clock
    dropping: bool = False  # this PES's packets go as null packets (no clock to stamp on)
    # 2.9.5: [when it's due on the pictures' clock, the ticks where it began, its packets] of
    # each PES waiting for the pictures, oldest first; the last one is the PES being read
    held: deque = field(default_factory=deque)
    due: int | None = None  # when this PES is due on the pictures' clock (None: unknown)
    leaves: int | None = None  # this PES's PTS as it leaves
    unheld: bool = False  # waited too long: passes as it comes until it is in step again

    def restart(self) -> None:
        """Measured and anchored afresh (a discontinuity, or a step in the provider's stamps);
        a frame cut off is looked for anew."""
        self.head, self.skip, self.synced = b"", 0, False
        self.resyncs.clear()
        self.seen.clear()
        self.clocked.clear()
        self.offsets.clear()
        self.last = self.anchor = self.blind = None
        self.pcr_mark = (-1, 0.0)


class SoundClock:
    """Stamps a sound whose stamps drift from the pictures' by its own length (2.9).

    One provider's channel stamped its MPEG audio with a clock 2.2% slow: its sound came in
    real time (31172 frames of 24 ms over 748.0 s of pictures) but its PTS covered 731.5 s,
    and after hours they sat 466 s behind the pictures'. libVLC 3 then plays one of the two:
    the sound went silent in a long play, and at an open VLC took either clock, so the sound
    was dropped as late (no sound) or the pictures waited minutes ahead (a frozen picture).

    For each sound of the program the PAT lists first that the PMT names MPEG audio or ADTS
    AAC, the frames' headers give their length (a frame's samples at its rate), and each PES
    start is noted with the provider's PTS, the length of the frames begun before it and the
    pictures' clock as it came: the latest PCR (at least ten a second) plus how far the
    pictures' stamps (DTS, else PTS) run ahead of it (the median of the latest), so sparse or
    stalled pictures leave it right; a PCR that stood still over `_SOUND_STALE_S` of sound
    says nothing. Over
    `_SOUND_WINDOW_S` of sound with every header where the frame before ended, the sound is
    restamped from its length when its stamps run more than `_SOUND_DRIFT` faster or slower
    than it (judged over `_SOUND_SPAN_S` at least), or at once (`_SOUND_GAP_SPAN_S`) when they
    sit more than `_SOUND_GAP_S` behind the pictures' clock (VLC drops such sound as late) or
    `_SOUND_AHEAD_S` ahead: each PES's PTS (and DTS) becomes the anchor's plus the length since
    it. For drift alone the anchor is the provider's own stamp where the window began (before
    most of the drift); for the distance, the pictures' clock at that PES (the sound in step
    with the pictures it came with). A step in the provider's stamps (a restart) or a
    discontinuity (`discontinuity()`) anchors it again; restamped sound wandering
    `_SOUND_WANDER_S` from where it was anchored against the pictures (frames the provider
    lost) is anchored again at its old distance from them. Sound restamped by the distance
    that has no clock to anchor on (after a discontinuity, before the first PCR) is dropped
    (null packets) for up to `_SOUND_BLIND_S`, never passed with stamps minutes off. Stamps within
    `_SOUND_CALM_DRIFT` of the sound's length and `_SOUND_CALM_GAP_S` of the pictures over a
    window pass as they come again. Healthy sound passes untouched: nothing is written while
    the stamps agree with it. It runs after the codec relabeler (its PIDs and types).

    2.9.5: the same channel, after a stall, sent its sound in lumps: 9.8 s of it in one run of
    packets with no PCR or picture between, then the pictures it plays with. libVLC 3 discards
    sound that reaches its decoder much more than 3 s ahead of its clock, so most of each lump
    went: seconds of silence every ten (the sound watch restarted the track, then reopened).
    So a PES of sound that comes more than `_SOUND_EARLY_S` ahead of the pictures' clock (the
    earlier of its PTS as it leaves and the clock plus the sound that came since the latest
    PCR: both must say it is early, so sound stamped ahead but sent in real time, which a mux
    may do, is left alone) waits, with every later packet of its PID, until a PCR brings the
    clock within `_SOUND_EARLY_S` of it; it then leaves just before that PCR's packet. Sound
    sent in real time while the pictures stalled, PCR and all, so leaves just before the first
    PCR after the stall, which reaches all of it: as it came, but for the tables between. More
    than `_SOUND_HOLD_S` of it waiting says the pictures stopped: it all passes, and the sound
    passes as it comes until it is in step with the pictures again. A sound waiting when its
    PID leaves the map (another codec, the relabeler's move) leaves before that map;
    `flush()` passes what waits. And restamped on the pictures' clock, the same sound in
    another codec or on another PID (the PMT replaces the one sound with one other) is so from
    its first PES, not passed minutes off its pictures while it is judged anew (the channel
    alternates MPEG audio and AAC, both stamped minutes behind); restamped sound to be
    anchored while the clock stands still (in a lump) is anchored at the clock plus the sound
    that came since the latest PCR.
    """

    def __init__(self) -> None:
        self._buf = b""
        self._pmt_pid: int | None = None
        self._program: int | None = None
        self._video_pid: int | None = None
        self._pcr_pid: int | None = None
        self._tracks: dict[int, _SoundTrack] = {}
        self._pcr: int | None = None  # the latest PCR base
        self._pcrs = 0  # PCRs seen, to tell a PCR that stood still
        self._leads: deque[int] = deque(maxlen=_SOUND_KEEP)  # pictures' stamps less the PCR
        self._lead_median: int | None = None
        self._last_pat = b""
        self._last_pmt = b""
        self._orphans = bytearray()  # waiting sound of a PID the map dropped: it leaves next
        self.restamped: deque[tuple[int, float, float]] = deque(maxlen=_TRIMS_KEPT)
        self.held_lumps = 0  # 2.9.5: times sound came early and waited for its pictures

    def feed(self, chunk: bytes) -> bytes:
        """Take bytes; return what passes on (a partial packet waits for the next bytes)."""
        data = self._buf + chunk if self._buf else bytes(chunk)
        out: bytearray | None = None
        # The output so far once a packet waits or leaves out of turn, else None, and where
        # the packets not yet in it start.
        pieces: list[bytes] | None = None
        run = 0
        if self._orphans:  # (a discontinuity came with sound still waiting)
            pieces, self._orphans = [bytes(self._orphans)], bytearray()
        n = len(data)
        off = 0
        whole = n - n % PACKET
        fast_video = self._video_pid
        if (
            fast_video is not None
            and whole >= 4 * PACKET
            and data[0:whole:PACKET].count(SYNC) == whole // PACKET
        ):
            n_pkts = whole // PACKET
            m1 = data[1:whole:PACKET].translate(_NOT_PID_HI_LUT[fast_video >> 8])
            m2 = data[2:whole:PACKET].translate(_NOT_BYTE_LUT[fast_video & 0xFF])
            m3 = data[3:whole:PACKET].translate(_AFC_LUT)
            mask = (
                int.from_bytes(m1, "little")
                | int.from_bytes(m2, "little")
                | int.from_bytes(m3, "little")
            ).to_bytes(n_pkts, "little")
            idx = mask.find(1, 0)
            broke = False
            while idx >= 0:
                off = idx * PACKET
                b1 = data[off + 1]
                pid = ((b1 & 0x1F) << 8) | data[off + 2]
                if (
                    pid == self._pcr_pid
                    and data[off + 3] & 0x20
                    and data[off + 4] >= 7
                    and data[off + 5] & 0x10
                    and not b1 & 0x80
                ):
                    self._pcr = _pcr_base(data, off + 6)
                    self._pcrs += 1
                    due = self._release()
                    if due:
                        pieces = _cut(pieces, out if out is not None else data, run, off)
                        pieces.append(due)
                        run = off
                if b1 & 0x80:
                    pass
                elif pid == 0:
                    if b1 & 0x40:
                        self._on_pat(data, off)
                elif pid == self._pmt_pid:
                    if b1 & 0x40:
                        self._on_pmt(data, off)
                elif pid == self._video_pid:
                    if b1 & 0x40 and self._pcr is not None:
                        reference = _reference(_stamps(data, off))
                        if reference is not None:
                            self._add_lead(pts_delta(self._pcr, reference[1]))
                else:
                    track = self._tracks.get(pid)
                    if track is not None:
                        start = bool(b1 & 0x40)
                        if start and track.held and self._waited_too_long(pid, track):
                            pieces = _cut(pieces, out if out is not None else data, run, off)
                            pieces.append(b"".join(bytes(entry[2]) for entry in track.held))
                            track.held.clear()
                            run = off
                        writes = self._on_sound(pid, track, data, off)
                        if writes or track.dropping:
                            if out is None:
                                out = bytearray(data)
                            for at, value in writes or ():
                                _write_timestamp(out, off + at, value)
                            if track.dropping:
                                out[off + 1] = (out[off + 1] & 0xE0) | 0x1F
                                out[off + 2] = 0xFF
                        if not track.dropping and self._waits(pid, track, start):
                            source = out if out is not None else data
                            pieces = _cut(pieces, source, run, off)
                            track.held[-1][2] += source[off : off + PACKET]
                            run = off + PACKET
                if self._orphans:
                    pieces = _cut(pieces, out if out is not None else data, run, off)
                    pieces.append(bytes(self._orphans))
                    self._orphans = bytearray()
                    run = off
                if self._video_pid != fast_video:
                    off += PACKET
                    broke = True
                    break
                idx = mask.find(1, idx + 1)
            if not broke:
                off = whole
        while off + PACKET <= n:
            if data[off] != SYNC:
                found = data.find(_SYNC_BYTE, off + 1)
                off = n if found < 0 else found
                continue
            b1 = data[off + 1]
            pid = ((b1 & 0x1F) << 8) | data[off + 2]
            if (
                pid == self._pcr_pid
                and data[off + 3] & 0x20
                and data[off + 4] >= 7
                and data[off + 5] & 0x10
                and not b1 & 0x80
            ):
                self._pcr = _pcr_base(data, off + 6)
                self._pcrs += 1
                due = self._release()
                if due:  # sound this PCR's clock reaches leaves just before it
                    pieces = _cut(pieces, out if out is not None else data, run, off)
                    pieces.append(due)
                    run = off
            if b1 & 0x80:
                pass  # a transport error: nothing read from it
            elif pid == 0:
                if b1 & 0x40:
                    self._on_pat(data, off)
            elif pid == self._pmt_pid:
                if b1 & 0x40:
                    self._on_pmt(data, off)
            elif pid == self._video_pid:
                if b1 & 0x40 and self._pcr is not None:
                    reference = _reference(_stamps(data, off))
                    if reference is not None:
                        self._add_lead(pts_delta(self._pcr, reference[1]))
            else:
                track = self._tracks.get(pid)
                if track is not None:
                    start = bool(b1 & 0x40)
                    if start and track.held and self._waited_too_long(pid, track):
                        pieces = _cut(pieces, out if out is not None else data, run, off)
                        pieces.append(b"".join(bytes(entry[2]) for entry in track.held))
                        track.held.clear()
                        run = off
                    writes = self._on_sound(pid, track, data, off)
                    if writes or track.dropping:
                        if out is None:
                            out = bytearray(data)
                        for at, value in writes or ():
                            _write_timestamp(out, off + at, value)
                        if track.dropping:
                            out[off + 1] = (out[off + 1] & 0xE0) | 0x1F  # a null packet
                            out[off + 2] = 0xFF
                    if not track.dropping and self._waits(pid, track, start):
                        source = out if out is not None else data
                        pieces = _cut(pieces, source, run, off)
                        track.held[-1][2] += source[off : off + PACKET]
                        run = off + PACKET
            if self._orphans:  # a map dropped a PID whose sound waited: it leaves before it
                pieces = _cut(pieces, out if out is not None else data, run, off)
                pieces.append(bytes(self._orphans))
                self._orphans = bytearray()
                run = off
            off += PACKET
        self._buf = data[off:]
        if pieces is None:
            return bytes(out[:off]) if out is not None else data[:off]
        pieces.append(bytes((out if out is not None else data)[run:off]))
        return b"".join(pieces)

    def flush(self) -> bytes:
        """A discontinuity or the end comes next: the sound waiting passes, and a partial
        packet held as it came."""
        held, self._buf = self._buf, b""
        return self._take_held() + held

    def discontinuity(self) -> None:
        """The stream starts afresh: each sound is measured and anchored again, on the
        pictures' clock that comes next (a sound restamped stays so; how far the pictures run
        ahead of the PCR is the mux's, kept). Sound still waiting (no `flush()` before) leaves
        first in the next output."""
        self._pcr = None
        self._orphans += self._take_held()
        for track in self._tracks.values():
            track.restart()

    def _take_held(self) -> bytes:
        """Every sound waiting, oldest first per sound."""
        out = bytearray()
        for track in self._tracks.values():
            for entry in track.held:
                out += entry[2]
            track.held.clear()
            track.unheld = False
        return bytes(out)

    def _add_lead(self, value: int) -> None:
        self._leads.append(value)
        leads = sorted(self._leads)
        self._lead_median = leads[len(leads) // 2]

    def _clock(self) -> int | None:
        """The pictures' clock: the latest PCR plus how far the pictures' stamps run ahead of
        it (the median of the latest); None without both."""
        if self._pcr is None or self._lead_median is None:
            return None
        return (self._pcr + self._lead_median) % _PTS_MODULO

    def _estimate(self, track: _SoundTrack) -> int | None:
        """The pictures' clock as this sound's PES comes, the clock standing still or not: the
        clock plus the sound that came since the latest PCR (the sound in step at that PCR)."""
        clock = self._clock()
        if clock is None:
            return None
        count, since = track.pcr_mark
        came = track.ticks - since if count == self._pcrs else 0.0
        return (clock + round(came)) % _PTS_MODULO

    def _waits(self, pid: int, track: _SoundTrack, start: bool) -> bool:
        """Whether this packet of the sound waits for its pictures (class docstring); a PES
        that starts waiting gets its entry in `track.held`."""
        if track.held:
            if start:  # a later PES: it waits behind the earlier ones
                due = track.due if track.due is not None else track.held[-1][0]
                track.held.append([due, track.ticks, bytearray()])
            return True
        if not start or track.due is None:
            return False
        clock = self._clock()
        if clock is None or pts_delta(clock, track.due) <= _SOUND_EARLY_S * _CLOCK:
            track.unheld = False  # in step: it may wait again
            return False
        if track.unheld:
            return False
        track.held.append([track.due, track.ticks, bytearray()])
        self.held_lumps += 1
        (logger.info if self.held_lumps == 1 else logger.debug)(
            "Audio PID %#x came %.1f s ahead of its pictures: it waits for them.",
            pid,
            pts_delta(clock, track.due) / _CLOCK,
        )
        return True

    def _waited_too_long(self, pid: int, track: _SoundTrack) -> bool:
        """More than `_SOUND_HOLD_S` of the sound waits: the pictures stopped. It then passes as
        it comes until it is in step with them again."""
        if track.ticks - track.held[0][1] <= _SOUND_HOLD_S * _CLOCK:
            return False
        track.unheld = True
        logger.info(
            "Audio PID %#x waited %.0f s for pictures that did not come: it passes as it comes.",
            pid,
            (track.ticks - track.held[0][1]) / _CLOCK,
        )
        return True

    def _release(self) -> bytes:
        """The waiting sound the pictures' clock (a PCR just came) is now within
        `_SOUND_EARLY_S` of, oldest first per sound."""
        if not any(track.held for track in self._tracks.values()):
            return b""
        clock = self._clock()
        if clock is None:
            return b""
        out = bytearray()
        for track in self._tracks.values():
            held = track.held
            while held and pts_delta(clock, held[0][0]) <= _SOUND_EARLY_S * _CLOCK:
                out += held.popleft()[2]
        return bytes(out)

    def _on_pat(self, data: bytes, off: int) -> None:
        section = _section_at(data, off)
        if section is None or section == self._last_pat:
            return
        if section[0] != 0x00 or _crc32(section):
            return
        self._last_pat = section
        for i in range(8, len(section) - 4 - 3, 4):
            program = (section[i] << 8) | section[i + 1]
            if program:
                pmt_pid = ((section[i + 2] & 0x1F) << 8) | section[i + 3]
                if pmt_pid != self._pmt_pid:
                    self._pmt_pid, self._video_pid, self._pcr_pid = pmt_pid, None, None
                    self._last_pmt = b""
                    self._orphans += self._take_held()
                    self._tracks.clear()
                    self._leads.clear()
                    self._lead_median = None
                self._program = program
                return

    def _on_pmt(self, data: bytes, off: int) -> None:
        section = _section_at(data, off)  # (one spanning packets is left as it was)
        if section is None or section == self._last_pmt:
            return
        if section[0] != 0x02 or _crc32(section) or not section[5] & 1:
            return
        if self._program is not None and (section[3] << 8) | section[4] != self._program:
            return
        self._last_pmt = section
        end = len(section) - 4
        i = 12 + (((section[10] & 0x0F) << 8) | section[11])
        video: int | None = None
        sounds: dict[int, str] = {}
        while i + 5 <= end:
            stream_type = section[i]
            pid = ((section[i + 1] & 0x1F) << 8) | section[i + 2]
            if stream_type in _VIDEO_STREAM_TYPES and video is None:
                video = pid
            elif stream_type in _SOUND_KINDS:
                sounds[pid] = _SOUND_KINDS[stream_type]
            i += 5 + (((section[i + 3] & 0x0F) << 8) | section[i + 4])
        self._video_pid = video
        self._pcr_pid = ((section[8] & 0x1F) << 8) | section[9]
        tracks = {}
        fresh = []
        for pid, kind in sounds.items():
            track = self._tracks.get(pid)
            if track is None or track.kind != kind:
                track = _SoundTrack(kind)  # another codec: its frames are counted afresh
                fresh.append(pid)
            tracks[pid] = track
        gone = [track for pid, track in self._tracks.items() if tracks.get(pid) is not track]
        for track in gone:
            for entry in track.held:  # it waited: it leaves before this map
                self._orphans += entry[2]
            track.held.clear()
        if len(fresh) == 1 and len(gone) == 1 and gone[0].active and gone[0].by_clock:
            # The one sound in another codec or on another PID: on the pictures' clock still.
            heir = tracks[fresh[0]]
            heir.active = heir.by_clock = True
            logger.info(
                "Audio PID %#x is the sound restamped before, in %s: stamped from its length"
                " from its first frame.",
                fresh[0],
                "AAC" if heir.kind == "aac" else "MPEG audio",
            )
        self._tracks = tracks

    def _on_sound(
        self, pid: int, track: _SoundTrack, data: bytes, off: int
    ) -> list[tuple[int, int]] | None:
        """A packet of a sound: its frames counted; at a PES start, what to write there."""
        b3 = data[off + 3]
        if not b3 & 0x10:
            return None  # no payload
        start = 5 + data[off + 4] if b3 & 0x20 else 4
        if start >= PACKET:
            return None
        writes = None
        if data[off + 1] & 0x40:
            places = _stamps(data, off)
            pts = next((value for kind, _, value in places if kind == _PTS), None)
            track.dropping = False
            track.due = track.leaves = None
            if pts is not None:
                writes = self._stamp(pid, track, pts, places)
                if track.leaves is not None:
                    track.due = self._due(track)
            if not track.synced:
                track.head, track.skip = b"", 0  # frames are looked for from the PES's start
            at = off + start
            if data[at : at + 3] != _START_CODE or start + 9 > PACKET:
                return writes
            start += 9 + data[at + 8]
            if start > PACKET:
                return writes
        self._count(track, data, off + start, off + PACKET)
        return writes

    @staticmethod
    def _count(track: _SoundTrack, data: bytes, i: int, n: int) -> None:
        """Read the frame headers in `data[i:n]`, each where the frame before ended."""
        need = _SOUND_HEAD[track.kind]
        kind = track.kind
        while i < n:
            skip = track.skip
            if skip:
                rem = n - i
                if skip <= rem:
                    track.skip = 0
                    i += skip
                else:
                    track.skip = skip - rem
                    return
                continue
            head = track.head
            if not head and i + need <= n:
                chunk = data[i : i + need]
                i += need
            else:
                take = need - len(head)
                chunk = head + data[i : i + take]
                i += len(chunk) - len(head)
                if len(chunk) < need:
                    track.head = chunk
                    return
            frame = _sound_frame(kind, chunk)
            if frame is None:  # not where the frame before ended: looked for from here
                if track.synced:
                    track.resyncs.append(track.ticks)
                    track.synced = False
                again = chunk.find(b"\xff", 1)
                track.head = chunk[again:] if again > 0 else b""
                continue
            size, ticks = frame
            track.synced = True
            track.ticks += ticks
            track.skip = max(0, size - need)
            track.head = b""

    def _stamp(
        self, pid: int, track: _SoundTrack, pts: int, places: list[tuple[int, int, int]]
    ) -> list[tuple[int, int]] | None:
        """A PES of the sound starts with the provider's `pts`: noted, judged, and what its
        PTS and DTS become (None: as they came; `track.dropping`: the PES goes), and its PTS
        as it leaves (`track.leaves`)."""
        ticks, clock = track.ticks, self._arrival(track)
        track.dropping = False
        track.leaves = pts
        if track.last is not None:
            last_pts, last_ticks = track.last
            if abs(pts_delta(last_pts, pts) - (ticks - last_ticks)) > _SOUND_STEP_S * _CLOCK:
                # A step in the provider's stamps: measured and anchored afresh from here.
                track.seen.clear()
                track.clocked.clear()
                track.offsets.clear()
                track.anchor = None
        track.last = (pts, ticks)
        track.seen.append((pts, ticks, clock))
        if clock is not None:
            track.clocked.append((pts, ticks, clock))
        while ticks - track.seen[0][1] > _SOUND_WINDOW_S * _CLOCK:
            track.seen.popleft()
        while track.clocked and track.clocked[0][1] < track.seen[0][1]:
            track.clocked.popleft()
        while track.resyncs and track.resyncs[0] < track.seen[0][1]:
            track.resyncs.popleft()  # before the window: counted for nothing now
        self._judge(pid, track)
        if not track.active:
            return None
        if track.anchor is None:
            # The clock standing still (a lump of sound): the clock plus the sound since it.
            on = clock if clock is not None else self._estimate(track)
            if not self._anchor(pid, track, ticks, on):
                return None
        assert track.anchor is not None
        anchor_ticks, anchor_pts = track.anchor
        written = (anchor_pts + round(ticks - anchor_ticks)) % _PTS_MODULO
        if clock is not None and track.offset is None:
            # Anchored for drift before the pictures' clock came (a discontinuity's sound
            # ahead of its first PCR): its distance from them is the first one seen, else
            # frames the provider lost were never pulled back (2.9, the review).
            track.offset = float(pts_delta(clock, written))
        if clock is not None and track.offset is not None:
            track.offsets.append(pts_delta(clock, written))
            offsets = sorted(track.offsets)
            if (
                len(offsets) == _SOUND_KEEP
                and abs(offsets[len(offsets) // 2] - track.offset) > _SOUND_WANDER_S * _CLOCK
            ):
                logger.info(
                    "Audio PID %#x restamped wandered from the pictures: anchored again.", pid
                )
                written = (clock + round(track.offset)) % _PTS_MODULO
                track.anchor = (ticks, written)
                track.offsets.clear()
        track.leaves = written
        shift = pts_delta(pts, written)
        return [
            (at, (value + shift) % _PTS_MODULO)
            for kind, at, value in places
            if kind in (_PTS, _DTS)
        ]

    def _anchor(self, pid: int, track: _SoundTrack, ticks: float, clock: int | None) -> bool:
        """Anchor a restamped sound at this PES (class docstring); False when it can't be yet:
        the PES is dropped (`dropping`) while it waits for a clock, or, waited too long, the
        sound passes as it comes again."""
        if not track.by_clock:
            first_pts, first_ticks, _ = track.seen[0]  # where the window began
            track.anchor = (first_ticks, first_pts)
        elif clock is not None:
            track.anchor = (ticks, clock)
        else:
            if track.blind is None:
                track.blind = ticks
            if ticks - track.blind <= _SOUND_BLIND_S * _CLOCK:
                track.dropping = True
                return False
            track.active = track.by_clock = False
            track.blind = None
            logger.info("Audio PID %#x has no clock to be stamped on: as it comes.", pid)
            return False
        track.blind = None
        anchor_ticks, anchor_pts = track.anchor
        written = (anchor_pts + round(ticks - anchor_ticks)) % _PTS_MODULO
        track.offset = None if clock is None else float(pts_delta(clock, written))
        track.offsets.clear()
        return True

    def _arrival(self, track: _SoundTrack) -> int | None:
        """The pictures' clock as this sound's PES came: the latest PCR plus how far the
        pictures' stamps run ahead of it; None without both, or when no PCR came over
        `_SOUND_STALE_S` of the sound."""
        if self._pcr is None or not self._leads:
            return None
        count, since = track.pcr_mark
        if count != self._pcrs:
            track.pcr_mark = (self._pcrs, track.ticks)
        elif track.ticks - since > _SOUND_STALE_S * _CLOCK:
            return None
        return self._clock()

    def _due(self, track: _SoundTrack) -> int | None:
        """When this PES is due on the pictures' clock: the earlier of its PTS as it leaves and
        `_estimate` (both must say it came early); None without a clock."""
        estimate = self._estimate(track)
        if estimate is None or track.leaves is None:
            return None
        return track.leaves if pts_delta(estimate, track.leaves) < 0 else estimate

    @staticmethod
    def _gap(track: _SoundTrack) -> float | None:
        """The provider's stamps less the pictures' clock they came with (median of the latest
        that came with one, in the window; ticks)."""
        gaps = sorted(pts_delta(c, p) for p, _, c in track.clocked)
        return float(gaps[len(gaps) // 2]) if gaps else None

    def _judge(self, pid: int, track: _SoundTrack) -> None:
        """Restamp the sound, or let its own stamps pass again (class docstring)."""
        seen = track.seen
        if len(seen) < 2 or track.resyncs:
            return  # too little, or frames not counted cleanly: as it is
        first, last = seen[0], seen[-1]
        span = last[1] - first[1]
        if span <= 0:
            return
        drift = pts_delta(first[0], last[0]) / span - 1.0
        gap = self._gap(track)
        far = gap is not None and not (-_SOUND_GAP_S * _CLOCK <= gap <= _SOUND_AHEAD_S * _CLOCK)
        if not track.active:
            if (far and span >= _SOUND_GAP_SPAN_S * _CLOCK) or (
                span >= _SOUND_SPAN_S * _CLOCK and abs(drift) > _SOUND_DRIFT
            ):
                track.active, track.by_clock, track.anchor = True, far, None
                seconds = (gap or 0.0) / _CLOCK
                self.restamped.append((pid, drift, seconds))
                logger.info(
                    "Audio PID %#x is stamped %+.1f%% off its own length, %+.1f s from the"
                    " pictures: restamped from its length.",
                    pid,
                    drift * 100,
                    seconds,
                )
            return
        if far and not track.by_clock:
            track.by_clock, track.anchor = True, None  # drifted far meanwhile: on the clock
            return
        calm_gap = gap is None or abs(gap) <= _SOUND_CALM_GAP_S * _CLOCK
        if span >= _SOUND_SPAN_S * _CLOCK and abs(drift) <= _SOUND_CALM_DRIFT and calm_gap:
            track.active = track.by_clock = False
            track.anchor = None
            logger.info("Audio PID %#x is stamped by its length again: as it comes.", pid)


def _cut(pieces: list[bytes] | None, source: bytes | bytearray, run: int, off: int) -> list[bytes]:
    """`SoundClock.feed`'s output so far with the packets from `run` to `off` added."""
    if pieces is None:
        pieces = []
    if off > run:
        pieces.append(bytes(source[run:off]))
    return pieces


def _section_at(data: bytes, off: int) -> bytes | None:
    """The section starting in the PUSI packet at `off` when it ends in that packet."""
    afc = (data[off + 3] >> 4) & 3
    start = off + (5 + data[off + 4] if afc & 2 else 4)
    if not afc & 1 or start >= off + PACKET:
        return None
    begin = start + 1 + data[start]
    if begin + 3 > off + PACKET:
        return None
    end = begin + 3 + (((data[begin + 1] & 0x0F) << 8) | data[begin + 2])
    return data[begin:end] if end <= off + PACKET and end - begin >= 16 else None


def _section_places(data: bytes, off: int, pid: int | None) -> list[int] | None:
    """Where the bytes of the section starting in the PUSI packet at `off` lie in `data`, on
    across that PID's next packets; None when it ends beyond `data`; [] when unreadable."""
    afc = (data[off + 3] >> 4) & 3
    start = off + (5 + data[off + 4] if afc & 2 else 4)
    if not afc & 1 or start >= off + PACKET:
        return []
    begin = start + 1 + data[start]
    if begin >= off + PACKET:
        return []
    places = list(range(begin, off + PACKET))
    at = off + PACKET
    while len(places) < 3 or len(places) < 3 + (((data[places[1]] & 0x0F) << 8) | data[places[2]]):
        while at + PACKET <= len(data) and (
            data[at] != SYNC or ((data[at + 1] & 0x1F) << 8) | data[at + 2] != pid
        ):
            at += PACKET
        if at + PACKET > len(data):
            return None
        if data[at + 1] & 0xC0 or not data[at + 3] & 0x10:  # a new start, or damaged
            return []
        afc = (data[at + 3] >> 4) & 3
        places.extend(range(at + (5 + data[at + 4] if afc & 2 else 4), at + PACKET))
        at += PACKET
    if len(places) < 16:
        return []
    return places[: 3 + (((data[places[1]] & 0x0F) << 8) | data[places[2]])]


def program_has_audio(data: bytes) -> bool | None:
    """Whether the first program's PMT in `data` (packet-aligned, as an HLS segment starts)
    lists an audio stream: one of the audio stream types, or a private PES (0x06) with a DVB
    AC-3, E-AC-3 or AAC descriptor. None until its PAT and PMT came (single-packet sections,
    as segment packagers write them) or once the packet sync is lost.

    2.1: an HLS master may name a separate default audio playlist while the variant muxes that
    audio too; only the variant's own program tables tell.
    """
    pmt_pid: int | None = None
    for at in range(0, len(data) - PACKET + 1, PACKET):
        if data[at] != SYNC:
            return None
        b1 = data[at + 1]
        pid = ((b1 & 0x1F) << 8) | data[at + 2]
        if not b1 & 0x40 or b1 & 0x80 or (pid != 0 and pid != pmt_pid):
            continue  # not a section start, damaged, or another PID
        section = _section_at(data, at)
        if section is None:
            continue
        if pid == 0 and section[0] == 0x00:
            for i in range(8, len(section) - 4 - 3, 4):
                if (section[i] << 8) | section[i + 1]:  # program 0 is the network table
                    pmt_pid = ((section[i + 2] & 0x1F) << 8) | section[i + 3]
                    break
        elif pid == pmt_pid and section[0] == 0x02:
            return _lists_audio(section)
    return None


_DVB_AUDIO = (0x6A, 0x7A, 0x7C)  # AC-3, enhanced AC-3, AAC descriptors


def _lists_audio(section: bytes) -> bool:
    """Whether a PMT section lists an audio stream (see `program_has_audio`)."""
    end = len(section) - 4
    i = 12 + (((section[10] & 0x0F) << 8) | section[11])
    while i + 5 <= end:
        stream_type = section[i]
        info_end = i + 5 + (((section[i + 3] & 0x0F) << 8) | section[i + 4])
        if stream_type in _AUDIO_TYPES:
            return True
        if stream_type == 0x06:
            j = i + 5
            while j + 2 <= min(info_end, end):
                if section[j] in _DVB_AUDIO:
                    return True
                j += 2 + section[j + 1]
        i = info_end
    return False


def _find_sync(data: bytes | bytearray, start: int) -> int:
    """First i >= start with sync bytes at i, i+188 and i+376; -1 if none is decidable yet."""
    stop = len(data) - 2 * PACKET  # candidates must have i + 376 inside data
    if stop <= start:  # (a negative stop would count from the end)
        return -1
    i = data.find(_SYNC_BYTE, start, stop)
    while i >= 0:
        if data[i + PACKET] == SYNC and data[i + 2 * PACKET] == SYNC:
            return i
        i = data.find(_SYNC_BYTE, i + 1, stop)
    return -1


def _has_stride(window: bytes, stride: int) -> bool:
    """Whether `window` holds `_PROBE_RUN` consecutive sync bytes `stride` bytes apart."""
    run = _SYNC_BYTE * _PROBE_RUN
    return any(run in window[phase::stride] for phase in range(stride))


def _pes_start(pkt: bytes | bytearray) -> tuple[bool, int | None, int]:
    """(random access indicator, PTS, offset of the elementary stream bytes) of a PUSI packet.

    The offset is PACKET when the PES header cannot be read from this packet.
    """
    afc = (pkt[3] >> 4) & 3
    rai = False
    start = 4
    if afc & 2:
        length = pkt[4]
        if length > PACKET - 5:
            return False, None, PACKET
        rai = length > 0 and bool(pkt[5] & 0x40)
        start = 5 + length
    if not afc & 1 or start + 9 > PACKET or pkt[start : start + 3] != _START_CODE:
        return rai, None, PACKET
    header_length = pkt[start + 8]
    pts = None
    if (
        (pkt[start + 6] & 0xC0) == 0x80  # an optional PES header is present
        and pkt[start + 7] & 0x80
        and header_length >= 5
        and start + 14 <= PACKET
    ):
        pts = _timestamp(pkt, start + 9)
    return rai, pts, start + 9 + header_length


def _pcr_base(data: bytes | bytearray, at: int) -> int:
    """The 33-bit base of the PCR whose six bytes start at `at` (90 kHz ticks)."""
    return (
        data[at] << 25
        | data[at + 1] << 17
        | data[at + 2] << 9
        | data[at + 3] << 1
        | data[at + 4] >> 7
    )


def clock_pid(header: bytes) -> int | None:
    """2.17.6: the PID that carries the programme's clock (PCR), as the PMT in a segment's
    `Opened.header` (its PAT, then its PMT) names it; None when the tables are not there."""
    pmt_pid: int | None = None
    for at in range(0, len(header) - PACKET + 1, PACKET):
        packet = header[at : at + PACKET]
        if packet[0] != 0x47 or not packet[1] & 0x40:
            continue
        pid = ((packet[1] & 0x1F) << 8) | packet[2]
        start = 4 + (1 + packet[4] if packet[3] & 0x20 else 0)
        if start >= PACKET:
            continue
        section = packet[start + 1 + packet[start] :]
        if len(section) < 12:
            continue
        if pid == 0 and pmt_pid is None and section[0] == 0x00:
            length = ((section[1] & 0x0F) << 8) | section[2]
            for i in range(8, min(3 + length - 4, len(section) - 3), 4):
                if (section[i] << 8) | section[i + 1]:  # a programme, not the network's PID
                    pmt_pid = ((section[i + 2] & 0x1F) << 8) | section[i + 3]
                    break
        elif pid == pmt_pid and section[0] == 0x02:
            found = ((section[8] & 0x1F) << 8) | section[9]
            return None if found == 0x1FFF else found
    return None


def first_clock(payload: bytes, pid: int | None) -> int | None:
    """2.17.6: the first clock reference (PCR base, 90 kHz) in `payload`'s whole packets on
    `pid` (None: on any), or None. A player counts its time from it."""
    for at in range(0, len(payload) - PACKET + 1, PACKET):
        if payload[at] != 0x47 or not payload[at + 3] & 0x20:
            continue  # no adaptation field
        if payload[at + 4] < 7 or not payload[at + 5] & 0x10:
            continue  # ... or no PCR in it
        if pid is None or (((payload[at + 1] & 0x1F) << 8) | payload[at + 2]) == pid:
            return _pcr_base(payload, at + 6)
    return None


def _quality(kind: int, rai: bool) -> StartQuality | None:
    """The start quality a `_classify` result gives (with the PES's random access indicator);
    None while the picture is still unknown."""
    if kind == _IDR:
        return START_KEY
    if kind == _OPEN or (kind == _INTRA and rai):
        return START_OPEN
    if kind == _INTRA or kind == _NOT_KEY:
        return START_NONE
    return None


def _classify(pkt: bytes | bytearray, start: int, video_type: int | None) -> int:
    """What the picture starting in these ES bytes (from `start` to the end) is.

    `_IDR`: an IDR picture (H.264 5, HEVC 19-20) or an MPEG-1/2 I picture in a closed GOP.
    `_OPEN`: another intra picture, whose leading pictures may reference the previous GOP (an
    H.264 non-IDR picture of I or SI slices only, slice_type 7 or 9, which open-GOP encoders
    use; HEVC CRA 21 or BLA 16-18; an MPEG-1/2 I picture otherwise). `_INTRA`: an H.264
    non-IDR picture whose first slice is I or SI (slice_type 2 or 4): its other slices may be
    P. `_PARAM`: a parameter set (H.264 SPS 7, HEVC VPS 32, MPEG-1/2 sequence header) without
    a picture in these bytes. `_NOT_KEY`: the first picture is not intra (H.264 1-4 with P or
    B slices, HEVC 0-9, MPEG-1/2 P or B). `_UNDECIDED`: neither, or the first slice header is
    cut off by the end of the bytes.
    """
    size = len(pkt)
    parameter_set = closed_gop = False
    i = pkt.find(_START_CODE, start)
    while 0 <= i < size - 3:
        code = pkt[i + 3]
        if video_type == _H264:
            nal_type = code & 0x1F
            if nal_type == 5:
                return _IDR
            if nal_type == 1:  # the first slice decides
                slice_type = _h264_slice_type(pkt, i + 4)
                if slice_type is None:
                    return _UNDECIDED
                if slice_type % 5 not in (2, 4):
                    return _NOT_KEY
                return _OPEN if slice_type >= 5 else _INTRA
            if 2 <= nal_type <= 4:  # data partitions: never intra-only
                return _NOT_KEY
            if nal_type == 7:
                parameter_set = True
        elif video_type == _HEVC:
            nal_type = (code >> 1) & 0x3F
            if 19 <= nal_type <= 20:
                return _IDR
            if 16 <= nal_type <= 21:
                return _OPEN
            if nal_type <= 9:
                return _NOT_KEY
            if nal_type == 32:
                parameter_set = True
        elif code == 0x00:  # MPEG-1/2 picture header: the first picture decides
            if i + 6 > size:
                break
            coding_type = (pkt[i + 5] >> 3) & 7  # after the 10-bit temporal_reference
            if coding_type == 1:
                return _IDR if closed_gop else _OPEN
            if coding_type in (2, 3):
                return _NOT_KEY
            return _UNDECIDED
        elif code == 0xB8:  # MPEG-1/2 GOP header: closed_gop follows the 25-bit time code
            closed_gop = i + 8 <= size and bool(pkt[i + 7] & 0x40)
        elif code == 0xB3:  # MPEG-1/2 sequence header
            parameter_set = True
        i = pkt.find(_START_CODE, i + 3)
    return _PARAM if parameter_set else _UNDECIDED


def _h264_slice_type(pkt: bytes | bytearray, at: int) -> int | None:
    """The slice_type of the H.264 slice header at `at` (0 P, 1 B, 2 I, 3 SP, 4 SI; plus 5
    when every slice of the picture has that type); None when undecidable.

    Reads first_mb_in_slice and slice_type, two Exp-Golomb codes, from up to 6 bytes: enough
    for any legal first_mb_in_slice (level 6.2 allows 139264 macroblocks). Such codes never
    hold the 22 zero bits an emulation prevention byte needs. None when the bytes end first,
    or for a value that is no slice type.
    """
    head = pkt[at : at + 6]
    bits = int.from_bytes(head, "big")
    left = 8 * len(head)  # bits not read yet
    value = 0
    for _ in range(2):
        zeros = 0
        while left and not bits >> (left - 1) & 1:
            zeros += 1
            left -= 1
        if left <= zeros:  # truncated
            return None
        left -= 1 + zeros
        value = (1 << zeros) - 1 + (bits >> left & ((1 << zeros) - 1))
    return value if value <= 9 else None


def _crc32(data: bytes | bytearray) -> int:
    """MPEG-2 CRC-32; a section including its CRC field yields 0 when intact."""
    crc = zlib.crc32(data.translate(_BITREV)) ^ 0xFFFFFFFF
    return (
        (_BITREV[crc & 0xFF] << 24)
        | (_BITREV[(crc >> 8) & 0xFF] << 16)
        | (_BITREV[(crc >> 16) & 0xFF] << 8)
        | _BITREV[crc >> 24]
    )
