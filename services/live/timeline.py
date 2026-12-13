"""Continuous playback timeline for live segments.

Pure logic: segment first-PTS values (90 kHz, 33-bit, wrap-aware) and injected wall
times become contiguous seconds. A missing, backward, zero or oversized PTS delta
(clock reset, B-frame/equal stamps, encoder restart) falls back to wall time, so the
timeline stays monotone and nothing is aborted. Oversized means beyond the forced cut plus
a margin: a forced cut lands on the first frame at or past 10 s. The wall times are the
segmenter's stall-free clock (`Segmenter.wall`), so a stalled source adds no time.

Each span also says how cleanly playback can start at it (`Span.start_quality`, from the
segmenter's `Closed.start_quality`), so a jump can prefer real keyframes.

A kept buffer (2.6) is made of parts (`services.live.parts`): `begin_part(wall)` before a
run's first segment opens starts one there, with the time of day it began. Eviction moves a
part's start up with its oldest segment (its time with it) and drops a part left empty.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Final, List, Literal, Optional

from services.live.parts import Part

PTS_TICKS_PER_SECOND = 90_000
_PTS_MODULUS = 1 << 33
_MIN_WALL_DURATION = 0.04
_FORCED_CUT = 10.0
_FORCED_MARGIN = 1.0
_LIMIT = _FORCED_CUT + _FORCED_MARGIN  # the longest segment a PTS delta may size

log = logging.getLogger(__name__)

# How cleanly playback starts at a segment, best first:
StartQuality = Literal["key", "open", "none"]
# An IDR picture (H.264 NAL 5, HEVC 19/20, an MPEG-1/2 I picture in a closed GOP): every
# picture from here decodes.
START_KEY: Final = "key"
# An intra picture that later pictures may reach behind: an H.264 non-IDR picture of I or SI
# slices only (slice_type 7/9), or one whose first slice is I or SI (2/4) in a PES flagged
# with RAI; HEVC CRA/BLA; an MPEG-1/2 I picture in an open GOP. Also a start whose picture
# could not be read (beyond the look-ahead, or the reading met damage) but whose PES carried
# RAI or parameter sets (SPS, VPS, a sequence header). The pictures shown before it (its
# leading pictures) may come out broken. For part B: HEVC BLA_W_RADL (17) and BLA_N_LP (18)
# have no such pictures (no RASL) and start as cleanly as an IDR; they stay "open" all the
# same.
START_OPEN: Final = "open"
# No keyframe: a forced cut (10 s without one) or any start whose picture is not intra, a
# cut while the video was quiet, an audio-only stream's cut, or an H.264 picture whose first
# slice is I or SI without RAI (its other slices may be P).
START_NONE: Final = "none"


def _pts_delta(a: int, b: int) -> int:
    """Signed ticks from ``a`` to ``b`` on the 33-bit PTS circle."""
    delta = (b - a) % _PTS_MODULUS
    if delta >= _PTS_MODULUS // 2:
        delta -= _PTS_MODULUS
    return delta


@dataclass(frozen=True)
class Span:
    seq: int
    start: float
    end: float
    discontinuity: bool
    # Spans made without one (an older helper's 4-field additions) count as keyframe starts,
    # as every segment start did before.
    start_quality: StartQuality = START_KEY
    # 2.7: the HLS media sequence this segment begins (None: it begins none, or raw TS).
    media_seq: Optional[int] = None
    # 2.15: its first picture's PTS as the ring holds it (None: not known; a kept buffer's)
    first_pts: Optional[int] = None
    # 2.17.6: the first clock reference (PCR) in its bytes, 90 kHz (None: not known). VLC
    # counts its time from the first one it reads, the timeline from the first picture:
    # `LiveSession.clock_lead`.
    first_pcr: Optional[int] = None


@dataclass
class _Open:
    seq: int
    first_pts: Optional[int]
    wall: float
    discontinuity: bool
    media_seq: Optional[int] = None
    first_pcr: Optional[int] = None


class Timeline:
    def __init__(self) -> None:
        self._spans: List[Span] = []
        self._end = 0.0
        self._open: Optional[_Open] = None
        self._max_edge = 0.0
        self._parts: List[Part] = []
        self._part_wall: Optional[float] = None  # a part begins at the next opened segment

    # -- segment lifecycle -------------------------------------------------
    def begin_part(self, wall: float) -> None:
        """The next segment opened begins a part that started at `wall` (Unix seconds)."""
        self._part_wall = wall

    def on_opened(
        self,
        seq: int,
        first_pts: Optional[int],
        wall: float,
        discontinuity: bool,
        media_seq: Optional[int] = None,
    ) -> None:
        """`media_seq`: the HLS media sequence the segment begins (2.7), on its span."""
        if self._open is not None:
            log.warning("segment %r opened while %r was still open", seq, self._open.seq)
            # Its start quality came with its Closed, which never came: no jump lands there.
            self._close(self._open, None, wall, START_NONE, force_discontinuity=True)
        if self._part_wall is not None:
            self._parts.append(Part(seq, self._end, self._part_wall))
            self._part_wall = None
        self._open = _Open(seq, first_pts, wall, discontinuity, media_seq)

    def note_clock(self, seq: int, pcr: int) -> None:
        """2.17.6: the open segment `seq`'s first clock reference (PCR, 90 kHz), found in its
        bytes as they pass; it goes on its span. Only the first one counts."""
        opened = self._open
        if opened is not None and opened.seq == seq and opened.first_pcr is None:
            opened.first_pcr = pcr

    def on_closed(
        self,
        seq: int,
        next_first_pts: Optional[int],
        wall: float,
        start_quality: StartQuality = START_KEY,
    ) -> Span:
        """Close the open segment ``seq``; raises ValueError if it is not the open one.

        ``start_quality`` is how cleanly the segment starts (``Closed.start_quality``).
        """
        opened = self._open
        if opened is None or opened.seq != seq:
            raise ValueError("segment %r is not open" % seq)
        return self._close(opened, next_first_pts, wall, start_quality)

    def _close(
        self,
        opened: _Open,
        next_first_pts: Optional[int],
        wall: float,
        start_quality: StartQuality,
        force_discontinuity=False,
    ) -> Span:
        duration = self._pts_seconds(opened.first_pts, next_first_pts)
        discontinuity = opened.discontinuity or force_discontinuity
        if duration is None or duration < 0 or duration > _LIMIT:
            discontinuity = True
            duration = None
        if duration is None or duration == 0:
            # Equal stamps are not a reset, but carry no duration: use wall time.
            duration = min(max(wall - opened.wall, _MIN_WALL_DURATION), _LIMIT)
        span = Span(
            opened.seq,
            self._end,
            self._end + duration,
            discontinuity,
            start_quality,
            opened.media_seq,
            opened.first_pts,
            opened.first_pcr,
        )
        self._spans.append(span)
        self._end = span.end
        self._open = None
        return span

    def restore(self, spans: List[Span], parts: List[Part]) -> None:
        """Start from a kept buffer's spans and parts (2.6: a later helper took it back)."""
        self._spans = list(spans)
        self._end = self._spans[-1].end if self._spans else 0.0
        self._max_edge = self._end
        self._open = None
        self._parts = list(parts)
        self._part_wall = None
        if self._spans:
            newest = self._spans[-1].seq
            self._parts = [p for p in self._parts if p.first_seq <= newest]
            self.on_evicted(self._spans[0].seq - 1)  # parts before the oldest span go or move
        else:
            self._parts = []

    def drop_open(self) -> None:
        """Forget the open segment (2.6: the ring could not take it); a part it began goes."""
        opened, self._open = self._open, None
        if opened is not None and self._parts and self._parts[-1].first_seq == opened.seq:
            self._parts.pop()
            self._part_wall = None

    def on_evicted(self, seq: int) -> None:
        self._spans = [span for span in self._spans if span.seq > seq]
        parts: List[Part] = []
        for i, part in enumerate(self._parts):
            if part.first_seq > seq:
                parts.append(part)
                continue
            limit = self._parts[i + 1].first_seq if i + 1 < len(self._parts) else None
            held = [
                s
                for s in self._spans
                if s.seq >= part.first_seq and (limit is None or s.seq < limit)
            ]
            if held:
                first, start = held[0].seq, held[0].start
            elif self._open is not None and limit is None:
                first, start = self._open.seq, self._end  # only its open segment is left
            else:
                continue  # every segment of it is gone
            parts.append(Part(first, start, part.wall + (start - part.start)))
        self._parts = parts

    # -- queries -----------------------------------------------------------
    def spans(self) -> List[Span]:
        return list(self._spans)

    def parts(self) -> List[Part]:
        return list(self._parts)

    @property
    def start(self) -> float:
        return self._spans[0].start if self._spans else self._end

    @property
    def end(self) -> float:
        return self._end

    @property
    def oldest_seq(self) -> Optional[int]:
        return self._spans[0].seq if self._spans else None

    @property
    def newest_seq(self) -> Optional[int]:
        return self._spans[-1].seq if self._spans else None

    def live_edge(self, latest_pts: Optional[int], now_wall: float) -> float:
        """Buffered end plus open-segment progress; never decreases between calls.

        ``latest_pts`` is on the open segment's own axis (``Segmenter.progress_pts``) and
        ``now_wall`` on the segmenter's stall-free clock, so neither a stall nor a PTS jump
        inflates the progress. The edge is held only when a segment closes shorter than
        the wall-clock progress reported while it was open (a segment whose PTS end comes
        out earlier than its arrival time); real progress then passes it again.
        """
        edge = self._end
        opened = self._open
        if opened is not None:
            progress = self._pts_seconds(opened.first_pts, latest_pts)
            if progress is None or progress < 0 or progress > _LIMIT:
                progress = now_wall - opened.wall
            edge += min(max(progress, 0.0), _LIMIT)
        self._max_edge = max(self._max_edge, edge)
        return self._max_edge

    @staticmethod
    def _pts_seconds(a: Optional[int], b: Optional[int]) -> Optional[float]:
        if a is None or b is None:
            return None
        return _pts_delta(a, b) / PTS_TICKS_PER_SECOND
