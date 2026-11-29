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
        self._programme: Optional[Span] = None

    def reset(self) -> None:
        """A new channel: no choice, no anchor."""
        self._chosen = None
        self._shown = None
        self._anchor = None
        self._programme = None

    def choose(self, scale: Scale) -> None:
        self._chosen = scale
        self._shown = None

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

    def frame(
        self,
        start: float,
        end: float,
        position: float,
        spans: Sequence[Span],
        *,
        frozen: bool,
    ) -> Frame:
        p = programme_at(spans, position)
        if frozen and self._programme is not None:
            p = self._programme  # a drag or a pause keeps the programme it began in
        elif not frozen:
            self._programme = p

        offered: list[Scale] = []
        if p is not None:
            length = min(p.end, end) - max(p.start, start)
            if end - start >= OFFER_RATIO * length:
                offered.append(Scale.PROGRAMME)
        if end - start >= OFFER_RATIO * HOURS_S:
            offered.append(Scale.HOURS)
        offered.append(Scale.ALL)
        offers = tuple(offered)

        scale = self._current(offers)
        self._shown = scale
        if scale == Scale.PROGRAMME and p is not None:
            view = View(max(p.start, start), p.end, min(p.end, end))
            return Frame(scale, offers, view, p)
        if scale == Scale.HOURS:
            return Frame(scale, offers, self._hours_view(start, end, position, frozen), p)
        return Frame(scale, offers, View(start, end, end), p)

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
        if position >= live_from:
            self._anchor = None  # following live: the window trails the edge
            return View(max(start, live_from), end, end)
        a = self._anchor
        if a is not None and a <= position <= a + HOURS_S:
            pass  # still inside the placed window
        elif not frozen:
            a = min(position - HOURS_S / 2, end - HOURS_S)
            a = max(a, start)
            self._anchor = a
        elif a is None:
            return View(max(start, live_from), end, end)
        assert a is not None
        lo, hi = max(a, start), min(a + HOURS_S, end)
        return View(lo, hi, hi)
