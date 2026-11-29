"""Before a recording is stopped for a stream (2.6, Record as a PVR): the question.

A recording holds its own stream at its provider. Whatever else wants one there (a zap, a film,
the picture in picture, an outside player, the phone's Watch) gets it when one is free; when
none is, `needs` asks "No stream is free: {channel} is recording. Stop the recording?" on the
card of the page that shows (the player's, the Library's), or on the phone that asked (Task 15:
`asked`). Stop recording stops as many recordings of that provider as the open needs, oldest
first, waits for their streams to go back, then runs what was asked; Keep recording changes
nothing. A recording only counts when stopping it gives its stream back: the large picture's
only when the open replaces it (the picture in picture never takes the big picture's stream).

`confirm` asks the same of one recording that would stop anyway (a multiview tile's channel
change or ✕: a tile has no background to go to), and `quit` before QiTV closes while any
records ("{channel} is recording. Quit and stop the recording?"; Quit or Keep recording).

A scheduled recording (2.8) records with no player, on a stream of its own held under its REC
sign name: `recordings()` lists it as a `ScheduledRecording`, asked about as any other (Stop
recording ends this airing's file); Quit leaves it to the scheduler's own shutdown, which keeps
the rest to record should QiTV open again while it airs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
import logging
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from services.i18n import N_, tr_n, translate
from services.sessions import Slot, records
from ui.keymap import Action

logger = logging.getLogger(__name__)

# i18n: a question when the provider's streams are all in use and one of them records;
# {channel} is the recording channel's name
STREAM_QUESTION = N_("No stream is free: {channel} is recording. Stop the recording?")
# i18n: a question before a multiview tile that records changes channel or closes; {channel}
# is the recording channel's name
TILE_QUESTION = N_("{channel} is recording in this tile. Stop the recording?")
STOP_RECORDING = N_("Stop recording")  # i18n: the question's button: stop it and go on
KEEP_RECORDING = N_("Keep recording")  # i18n: the question's button: nothing changes
# i18n: a question when QiTV is quit while a channel records; {channel} is its name
QUIT_ONE = N_("{channel} is recording. Quit and stop the recording?")
QUIT = N_("Quit")  # i18n: the quit question's button: QiTV closes, the recordings saved
RELEASE_WAIT_MS = 8000  # a stopped recording's stream not back by then: go on anyway


@dataclass(frozen=True)
class ScheduledRecording:
    """A scheduled recording that records now: no player of its own; its stream is held under
    its REC sign name (`RecordingScheduler.recording_now`), which `name` is."""

    name: str
    channel: Optional[dict]
    since: float  # when it began (time.monotonic, as the REC sign counts)


Recording = Any  # a Slot that records, or a ScheduledRecording


@dataclass
class _Question:
    provider: str
    then: Callable[[], object]
    stop: list[Recording]
    replaced: str  # the purpose whose stream the open takes over (none to wait for)
    ask_on: Optional[str] = None
    waiting: set[str] = field(default_factory=set)  # purposes whose streams must go back
    timer: Any = None  # answered: its wait for them (RELEASE_WAIT_MS)
    mark: int = 0  # answered: how many starts and stops there had been (`started`)


class StreamQuestion(QObject):
    # Task 15: a question for phone `ask_on` (its text, the answers' words)
    asked = Signal(str, str, str, str)
    settled = Signal(str)  # the phone's question is gone (answered, or replaced)

    def __init__(
        self,
        *,
        budget,
        recordings: Callable[[], list[Recording]],
        large: Callable[[], Optional[Slot]],
        card: Callable[[], Any],
        stop: Callable[[Recording, bool], None],
        closed: Callable[[], bool],
        parent: Optional[QObject] = None,
    ) -> None:
        """`recordings()` every player that records and every scheduled recording that does
        (oldest first), `large()` the big picture's, `card()` the
        QuestionCard of the page that shows (None: none to ask on), `stop(slot, replaced)`
        stops a recording and, unless `replaced` (the open takes its stream over), lets its
        stream go; `closed()` whether the shell closes."""
        super().__init__(parent)
        self._budget = budget
        self._recordings = recordings
        self._large = large
        self._card = card
        self._stop = stop
        self._closed = closed
        self._question: Optional[_Question] = None
        # answered, waiting for their streams: each runs once its own are back, or at the end of
        # its own wait (2.13.4, bug scan #13: a second answer took the first one's place)
        self._waited: list[_Question] = []
        self._shown: Any = None  # the card that asks now
        self._cards: list[Any] = []  # the cards whose answers are followed
        self._words = ("", "", "")  # the question shown and its answers' words
        self._going = False  # what was asked runs: it asks nothing again
        # Starts and stops of either picture (`started`): what waits runs only if none came
        # since it was answered (2.13.4, the reviews: dropping it at each newer choice always
        # missed one more of them)
        self._starts = 0
        budget.released.connect(self._on_released)

    def needs(
        self,
        provider: str,
        limit: Optional[int],
        purpose: str,
        then: Callable[[], object],
        *,
        gives_way: bool = False,
        ask_on: Optional[str] = None,
    ) -> bool:
        """True (and nothing runs now) when a recording holds a stream at `provider` and none
        is free for an open that takes over `purpose`'s stream (`gives_way`: every stream in
        the app that does not record goes, as for an outside player): asked. False: the
        caller goes on at once (a stream is free, or stopping recordings would not free one
        and the caller's own refusal says why)."""
        if self._going or self._closed():
            return False
        capped = self._budget.cap(provider, limit)
        if capped is None:
            return False
        holders = self._budget.holders(provider)
        large = self._large()
        recording = [slot for slot in self._recordings() if _purpose(slot) in holders]
        if not recording:
            return False
        recorded = {_purpose(slot) for slot in recording}
        if gives_way:
            others = [p for p in holders if p in recorded]
        else:
            others = [p for p in holders if p != purpose or p in recorded]
        if len(others) < capped:
            return False
        stoppable = [s for s in recording if s is not large or _purpose(s) == purpose]
        needed = len(others) - capped + 1
        if needed > len(stoppable):
            return False
        stop = stoppable[:needed]
        text = translate(STREAM_QUESTION, channel=_name(stop[0]))
        return self._ask(_Question(provider, then, stop, purpose, ask_on), text)

    def confirm(
        self, slot: Slot, then: Callable[[], object], *, ask_on: Optional[str] = None
    ) -> bool:
        """`slot` records and would stop (a multiview tile): True, asked; False when it does
        not record (the caller goes on)."""
        if self._going or self._closed() or not records(slot):
            return False
        question = _Question("", then, [slot], _purpose(slot), ask_on)
        return self._ask(question, translate(TILE_QUESTION, channel=_name(slot)))

    def quit(self, then: Callable[[], object], *, ask_on: Optional[str] = None) -> bool:
        """QiTV is to close while players record: True, asked (2.16: on phone `ask_on` when
        its Quit QiTV asked); Quit stops them all (their files are saved) and runs `then`.
        False: nothing records, or Quit was answered and `then` runs (the caller closes)."""
        recording = self._recordings()
        # (Quit answered, its close runs: one on schedule, which records on until QiTV goes,
        # is not asked about again)
        if self._going or self._closed() or not recording:
            return False
        players = [r for r in recording if not isinstance(r, ScheduledRecording)]
        # the scheduler stops its own as QiTV goes
        question = _Question("", then, players, "", ask_on)
        question.replaced = "*"  # no stream to wait for: QiTV closes
        return self._ask(question, quit_text(recording), yes=translate(QUIT))

    def answer(self, yes: bool) -> None:
        """The answer, from the card or the phone."""
        question, self._question = self._question, None
        card, self._shown = self._shown, None
        if card is not None and card.isVisible():
            card.hide()
        if question is None:
            return
        if question.ask_on is not None:
            self.settled.emit(question.ask_on)
        if not yes or self._closed():
            logger.info("A recording kept its stream: nothing else opened")
            return
        for slot in question.stop:
            replaced = question.replaced == "*" or _purpose(slot) == question.replaced
            if not replaced and question.provider:
                question.waiting.add(_purpose(slot))
            self._stop(slot, replaced)
        for older in [q for q in self._waited if _same_player(q, question)]:
            self._drop(older)  # the viewer chose again for that player: the newer open stands
        question.mark = self._starts  # (after the stops it asked for: they are its own)
        self._waited.append(question)
        question.timer = QTimer(self, singleShot=True)
        question.timer.timeout.connect(partial(self._go_on, question))
        question.timer.start(RELEASE_WAIT_MS)
        self._on_released(question.provider)

    def started(self) -> None:
        """Something starts or stops in a picture, or the pictures change (a channel, a film,
        a file, an outside player, a close, Stop, a swap or the multiview of the viewer's):
        an open waiting for a stopped recording's stream runs only if nothing did since it was
        answered. Not counted while what waited runs (its own open)."""
        if not self._going:
            self._starts += 1

    def follow_page(self) -> None:
        """The page that shows changed: a question on the other page's card moves to this
        page's (Stage C review: else it waited unseen, taking the keys)."""
        card, question = self._shown, self._question
        if card is None or question is None:
            return
        new = self._card()
        if new is None or new is card:
            return
        card.hide()
        self._show_on(new, *self._words)

    def handle(self, action: Action) -> bool:
        """A key while the card asks: True when it is the card's."""
        card = self._shown
        return card is not None and card.handle(action)

    def asking(self) -> bool:
        return self._question is not None

    # ---- internals ----------------------------------------------------------------------

    def _ask(self, question: _Question, text: str, *, yes: str = "") -> bool:
        old = self._question
        if old is not None and old.ask_on is not None and old.ask_on != question.ask_on:
            self.settled.emit(old.ask_on)  # a newer question stands for it (the same phone's
            # replaces its sheet)
        yes, no = yes or translate(STOP_RECORDING), translate(KEEP_RECORDING)
        if question.ask_on is not None:
            self._question = question
            card, self._shown = self._shown, None
            if card is not None:
                card.hide()  # the TV's question: the phone's stands for it
            self.asked.emit(question.ask_on, text, yes, no)
            return True
        card = self._card()
        if card is None:
            return False
        self._question = question
        self._show_on(card, text, yes, no)
        return True

    def _show_on(self, card: Any, text: str, yes: str, no: str) -> None:
        if not any(known is card for known in self._cards):
            self._cards.append(card)
            card.answered.connect(partial(self._on_card, card))
        if self._shown is not None and self._shown is not card:
            self._shown.hide()  # the other page's card: no answer
        self._shown = card
        self._words = (text, yes, no)
        card.ask(text, yes, no)

    def _on_card(self, card: Any, yes: bool) -> None:
        if card is self._shown:
            self._shown = None
            self.answer(yes)

    def _on_released(self, provider: str) -> None:
        for question in [q for q in self._waited if q.provider == provider]:
            if not any(q is question for q in self._waited):
                continue  # (gone on meanwhile: an open that ran let a stream go)
            if not question.waiting & set(self._budget.holders(provider)):
                self._go_on(question)

    def _drop(self, question: _Question) -> bool:
        """`question` no longer waits: True when it did."""
        if not any(q is question for q in self._waited):
            return False
        self._waited = [q for q in self._waited if q is not question]
        timer, question.timer = question.timer, None
        if timer is not None:
            timer.stop()
            timer.deleteLater()
        return True

    def _go_on(self, question: _Question) -> None:
        if not self._drop(question) or self._closed():
            return
        if question.mark != self._starts:
            logger.info("Something newer plays or stopped: what waited for a stream does not open")
            return
        going, self._going = self._going, True
        try:
            question.then()
        finally:
            self._going = going


def quit_text(recording: list[Recording]) -> str:
    """The quit question for the players that record."""
    if len(recording) == 1:
        return translate(QUIT_ONE, channel=_name(recording[0]))
    return tr_n(
        # i18n: a question when QiTV is quit while several channels record ({n} of them)
        "{n} channel is recording. Quit and stop the recordings?",
        "{n} channels are recording. Quit and stop the recordings?",
        len(recording),
    )


def _same_player(older: _Question, newer: _Question) -> bool:
    """Two opens for the same player (a stream's purpose), each asked for a stream: the newer
    is the viewer's choice now."""
    return bool(older.provider and newer.provider) and older.replaced == newer.replaced


def _purpose(slot: Recording) -> str:
    if isinstance(slot, ScheduledRecording):
        return slot.name  # its stream's budget purpose
    return str(getattr(slot.tuner, "purpose", slot.name))


def _name(slot: Recording) -> str:
    channel = slot.channel or {}
    return str(channel.get("name") or "")
