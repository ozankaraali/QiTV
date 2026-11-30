"""The seek bar's three scales, as a model with no widgets.

The time-shift bar can show a programme (the guide entry playing now), the last three hours,
or everything seekable. This module decides which scales a timeline offers, which one is
shown, and the range the bar draws for it. Times are plain float seconds on the player's
timeline; the model never knows about clock time except through ``round_ticks``.
"""

from dataclasses import dataclass
from enum import Enum
import math
from typing import Optional, Sequence

HOURS_S = 10_800.0
PROGRAMME_MIN_S = 600.0  # shorter entries are fillers (trailers, bumpers)
PROGRAMME_MAX_S = 18_000.0  # longer ones are placeholders ("all day")
OFFER_RATIO = 1.5  # a scale is offered only if the timeline is this much wider than it

_TICK_STEPS = (900.0, 1_800.0, 3_600.0, 10_800.0, 21_600.0)
_MAX_TICKS = 8


class Scale(str, Enum):
    PROGRAMME = "programme"
    HOURS = "hours"
    ALL = "all"


_ORDER = (Scale.PROGRAMME, Scale.HOURS, Scale.ALL)


@dataclass(frozen=True)
class Span:
    """A guide entry in timeline seconds (``end`` may lie past the live edge)."""

    start: float
    end: float
    title: str


@dataclass(frozen=True)
class View:
    """The drawn range; seekable up to ``seek_end`` (``end > seek_end`` is the faint future)."""

    start: float
    end: float
    seek_end: float


@dataclass(frozen=True)
class Frame:
    scale: Scale
    offered: tuple[Scale, ...]
    view: View
    programme: Optional[Span]


def programme_at(spans: Sequence[Span], t: float) -> Optional[Span]:
    """The real programme at ``t``: not a filler, not a placeholder."""
    for s in spans:
        if s.start <= t < s.end and PROGRAMME_MIN_S <= s.end - s.start <= PROGRAMME_MAX_S:
            return s
    return None


def _reached(span: Span, start: float, end: float) -> bool:
    """`span` still overlaps the timeline `[start, end]`."""
    return span.start <= end and span.end > start


def tick_step(span: float) -> float:
    """The smallest round step that gives at most eight ticks over ``span``."""
    for step in _TICK_STEPS:
        if span / step <= _MAX_TICKS:
            return step
    return _TICK_STEPS[-1]


def round_ticks(start: float, end: float, wall_start: float, step: float) -> list[float]:
    """Timeline seconds in (start, end) whose clock time is a multiple of ``step``.

    The clock time of ``t`` is ``wall_start + (t - start)``; the caller passes ``wall_start``
    already shifted by the UTC offset when it wants local-time multiples.
    """
    ticks: list[float] = []
    m = math.floor(wall_start / step) + 1
    while True:
        t = start + (m * step - wall_start)
        if t >= end:
            return ticks
        if t > start:
            ticks.append(t)
        m += 1


class ScaleState:
    """The chosen scale, the 3 h window's anchor and the last programme, across frames."""

    def __init__(self) -> None:
        self._chosen: Optional[Scale] = None
        self._shown: Optional[Scale] = None  # what the last frame() drew
        self._anchor: Optional[float] = None  # start of the placed 3 h window
        self._trailing: Optional[float] = None  # start of the last 3 h drawn following live
        self._programme: Optional[Span] = None
        self._fresh = True  # a scale just chosen: nothing of it drawn yet to keep
        self.revision = 0  # each choice and reset: a frame kept for the arguments is stale

    def reset(self) -> None:
        """A new channel: no choice, no anchor."""
        self.revision += 1
        self._chosen = None
        self._shown = None
        self._anchor = None
        self._trailing = None
        self._programme = None
        self._fresh = True

    def choose(self, scale: Scale) -> None:
        self.revision += 1
        self._chosen = scale
        self._shown = None
        self._fresh = True

    def step(self, offered: tuple[Scale, ...]) -> Scale:
        """Choose the next offered scale after the current one (cyclic)."""
        if self._shown is not None:
            current = self._shown
        elif self._chosen in offered:
            current = self._chosen
        else:
            current = offered[0]
        nxt = (
            offered[(offered.index(current) + 1) % len(offered)]
            if current in offered
            else offered[0]
        )
        self.choose(nxt)
        return nxt

    def offers(
        self,
        start: float,
        end: float,
        position: float,
        spans: Sequence[Span],
        *,
        frozen: bool,
        at: Optional[float] = None,
    ) -> tuple[Scale, ...]:
        """The scales `frame` offers for these arguments, changing nothing."""
        point = position if at is None else at
        return self._offers(start, end, self._programme_for(start, end, point, spans, frozen))

    def frame(
        self,
        start: float,
        end: float,
        position: float,
        spans: Sequence[Span],
        *,
        frozen: bool,
        default: bool = False,
        at: Optional[float] = None,
    ) -> Frame:
        """The range to draw. `frozen`: a drag or a pause, the range stays; `default`: the
        default scale (`offered[0]`) whatever was chosen, the choice kept (a bar too narrow
        for the chip); `at`: where the programme is looked up (default `position`: a seek
        that opened a few seconds short of the point asked looks it up at that point)."""
        kept = self._programme
        if self._fresh or (frozen and kept is not None and not _reached(kept, start, end)):
            # A scale just chosen (a pause has nothing of it to keep), or the timeline slid
            # past what the drag or pause kept: drawn anew.
            frozen = False
        self._fresh = False
        p = self._programme_for(start, end, position if at is None else at, spans, frozen)
        if not frozen:
            self._programme = p

        offers = self._offers(start, end, p)
        scale = self.shown_for(offers, default=default)
        if not default:
            self._shown = scale
        if scale == Scale.PROGRAMME and p is not None:
            view = View(max(p.start, start), p.end, min(p.end, end))
            return Frame(scale, offers, view, p)
        if scale == Scale.HOURS:
            return Frame(scale, offers, self._hours_view(start, end, position, frozen), p)
        return Frame(scale, offers, View(start, end, end), p)

    def shown_for(self, offers: tuple[Scale, ...], *, default: bool = False) -> Scale:
        """The scale `frame` shows for `offers` (`default`: the first), changing nothing."""
        return offers[0] if default else self._current(offers)

    def _programme_for(
        self, start: float, end: float, position: float, spans: Sequence[Span], frozen: bool
    ) -> Optional[Span]:
        """The programme the range is for: a drag or a pause keeps the one it began in, while
        the timeline still reaches it (a buffer evicting its oldest may slide past it)."""
        kept = self._programme
        if frozen and not self._fresh and kept is not None and _reached(kept, start, end):
            return kept
        return programme_at(spans, position)

    @staticmethod
    def _offers(start: float, end: float, p: Optional[Span]) -> tuple[Scale, ...]:
        offered: list[Scale] = []
        if p is not None:
            length = min(p.end, end) - max(p.start, start)
            if end - start >= OFFER_RATIO * length:
                offered.append(Scale.PROGRAMME)
        if end - start >= OFFER_RATIO * HOURS_S:
            offered.append(Scale.HOURS)
        offered.append(Scale.ALL)
        return tuple(offered)

    def _current(self, offers: tuple[Scale, ...]) -> Scale:
        if self._chosen is None:
            return offers[0]
        if self._chosen in offers:
            return self._chosen
        # A scale that is not offered shows as the next wider one; the choice stays.
        for s in _ORDER[_ORDER.index(self._chosen) + 1 :]:
            if s in offers:
                return s
        return Scale.ALL

    def _hours_view(self, start: float, end: float, position: float, frozen: bool) -> View:
        live_from = end - HOURS_S
        if not frozen and position >= live_from:
            self._anchor = None  # following live: the window trails the edge
            self._trailing = max(start, live_from)
            return View(max(start, live_from), end, end)
        a = self._anchor
        if a is None and frozen and self._trailing is not None:
            # Paused or dragging while it trailed live: the window stays where it was drawn
            # (a pause or drag alone never moves the view).
            a = self._anchor = self._trailing
        if a is not None and (a + HOURS_S <= start or a >= end):
            a = self._anchor = None  # the timeline slid past it: placed anew, as if not frozen
            frozen = False
        if a is not None and (frozen or a <= position <= a + HOURS_S):
            pass  # still inside the placed window (or held by a drag/pause)
        elif not frozen:
            a = min(position - HOURS_S / 2, end - HOURS_S)
            a = max(a, start)
            self._anchor = a
        elif a is None:
            return View(max(start, live_from), end, end)
        assert a is not None
        lo, hi = max(a, start), min(a + HOURS_S, end)
        return View(lo, hi, hi)
