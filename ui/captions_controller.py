"""AI captions (2.9): what the subtitle panel's "AI captions" row turns on, and how it shows.

The speech model runs in its own process (services.captions.process) and reads the live
channel from the time-shift helper's buffer, ahead of the picture. While captions are on the
picture is held `LEAD_S` behind the live edge (LiveSession.set_caption_floor: the picture
waits there once, "Starting captions…", then plays at 1x; Go live and a tune land there when
the buffer holds it; turned off, the picture stays where it is, time-shifted, with Go live),
so each caption is written before the picture gets to its words and shows when they start. The
first time, the model is downloaded (services.captions.download) once the viewer says so;
the tier (0.6B or 1.7B) follows the computer's speed (services.captions.tier) or Settings.
Automatic's 1.7B that can't keep up (slow and late for `_SLOW_FOR_S`) steps down to the 0.6B
while QiTV runs, its download's question first (once) when it isn't here: the captions written
so far stay, and the picture stays where it is. The viewer's own choice of a model never changes.
Turned on from a phone remote, the question shows on the TV and on that phone: either answer
goes for both (`answer`, ui/remote_controller.py).

Cues are kept on the time-shift timeline: going back over a stretch shows its captions
again, and a seek reads again from where the picture went. Another audio track (the Sound
panel, a key, a phone) is read from where the picture is, in its own language. A caption
that comes after its words started shows for what is left of it (the picture's own pace
decides); one that comes after they ended never shows (captions in the next scene are worse
than none). A caption too long for two lines shows in parts, sentence by sentence, each as it is
said by its line's parts' times (`_page_at`; 2026-11-08, the owner).

A film or an episode has no helper: the process plays its sound from `FILM_AHEAD_S` past the
picture (services.captions.film), on the film's own clock, from where the window's player reads
it: a file on this computer, or a Jellyfin or Emby server (no stream limit there). A provider's
film is read through a film relay (services.film_relay) instead of a second stream, which many
providers allow none of: the picture's one provider connection serves both. A film started while
captions are on plays through it from the start; turning them on during one opens it again there,
where it is (TVController.relay_film); turning them off keeps it until the title ends.

2.10: the captions show translated into the language the viewer picks from the "Translate to"
list (`set_translate_to`; MiLMMT-46 1B in the captions process, services.captions.translate). Its
model is downloaded once its question is answered (asked while they are on; not now: none).
2.11.2: the language they are translated into is remembered per spoken language
(services.captions.translation_rules); none is translated before its language is known.
While they are translated the picture is held the translation's lead further back (a film's sound
read that much further ahead), on every channel. 2.13.1: the lead adapts (services.captions
.streaming.TranslationLead): 5 s until the captions process timed its translator's warm-up
(`_on_translate_speed`), then by that time; a second more each time a translation that had the
lead came late (`_on_translate_late`: the picture waits that second once, the captions staying
on); lowered only at a natural point (a zap or a tune, a seek, play after a pause, translation or
captions turned on, the picture still waiting for its distance), never mid-playback (stay-live
would steer the picture toward live: the viewer would see it); once grown, never below what it
grew to while QiTV runs, but a step after five minutes with no late line. The next run starts
from the last one's timed line on the same threads (`_seed_lead`, the config's optional
ai_captions_translate_t). The captions process is given a raise only once the picture has its
distance (`_follow_lead`). On a computer too slow for the
1.7B and the translator both, Automatic takes the 0.6B (services.captions.tier
.TRANSLATE_SMALL_BELOW) and Turkish is read with its best path alone while translating (the
load's "slow_to_translate").

Plan 4 (Words on the audio screen): a place that shows lines (a sink with `show_lines`: the
audio screen's Stage) gets the line before, in its own language, the line said (as heard, part
by part as said) and its translation ("" when it isn't), not the caption's text; the others get
the caption as before. While a Stage takes the words (`takes_words`), the captions over its page
give them to it (`_show`, `words_moved`). While the audio screen's visualizer asks
(`want_levels`), a film's run sends its sound's band levels too (`levels`, `levels_from`): the
Stage's bars are read from the sound the captions read, never decoded twice (ui.visualizer).
"""

from __future__ import annotations

import bisect
import logging
import os
import time
from typing import Any, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from services.captions.streaming import TranslationLead
from services.i18n import tr, translate

logger = logging.getLogger(__name__)

LEAD_S = {"small": 8.0, "large": 10.0}  # the picture's distance behind live while on
# 2.17.6 (the owner: "we can shorten the caption buffer time ... so also we'll be near to
# livestream"): while the Turkish model writes, the picture is this much nearer to live. It
# writes as the words come; the general model writes a piece once it has ended. Measured in
# the app on 6 s segments of unbroken speech: the Turkish model had no line late at 10, 8.5 or
# 6.5 s; the general one 1 of 17 at 10 s and 4 of 20 at 8.5 s, so it keeps its distance.
NEARER_S = 1.5
FILM_AHEAD_S = 6.0  # a film's sound is read from this far past the picture (after a seek too)
# "Catching up…" only when what has been heard is about to fall behind the picture: anything
# ahead of it is in time (2.9: a 1.7B film's captions 3-6 s ahead, all in time, said so at
# every dip under the 6 s it starts with).
LATE_LEAD_S = 1.0
# 2.10.1: turned on, the picture says "Starting captions…" while the model loads and until the
# first run has written this far past it (its first words are written), or this long after the
# model was ready; the picture plays on meanwhile (it waits only for their distance)
START_LEAD_S = 1.5
START_WAIT_S = 6.0
HOLD_S = 0.6  # a caption stays this long after its words, unless the next one starts
MIN_SHOW_S = 1.2
# 2.9, the owner: captions came "a tiny bit" before the words, and went before the next line
# came ("hard to read"). A piece starts LEAD_IN_S (services.captions.pieces) before its first
# word: its caption shows from the word. A pause up to BRIDGE_S between two lines keeps the
# first on until the next; after a longer one it stays as long as it takes to read (READ_CPS
# characters a second), and never over the next.
FIRST_WORD_S = 0.3  # services.captions.pieces.LEAD_IN_S
BRIDGE_S = 3.0
READ_CPS = 15.0
# 2.9.5, the owner: "long sentences ... superseded with a short sentence after, not giving time
# to read". A line stayed only until the next one's first word, and the next was often the
# end of the same sentence, cut off on its own ("ötesine geçiyor"). A line that follows the one
# before with no pause (it was cut, or ended at a phrase's pause) and is short joins it when
# both still fit two lines; and a line waits for the one before to be read (READ_CPS), by at
# most LAG_S after its own first word, so the captions stay with the picture.
JOIN_GAP_S = 0.3
# a line spoken in this long at most joins the one before (2.9.6, the real-use review: "I think
# that goes away", 2.9 s, came alone at 2.5 s); it may join one shown in parts when it adds no
# part, and never one already on screen (it would wrap again under the viewer's eyes)
JOIN_LONGEST_S = 3.5
JOIN_CHARS = 84  # without an overlay to ask: what two lines hold
LAG_S = 1.0
PAGE_S = 1.0  # a part of a long caption stays at least this long (2026-11-08: none flashes by)
# 2026-11-09, the owner: buffered channels watched at 1.5x or 2x; the times a caption stays to be
# read are the viewer's, so they stretch by the picture's rate (from FAST_FROM, at most RATE_CAP)
FAST_FROM = 1.2
RATE_CAP = 2.0
_LAG_LOOK = 32  # cues looked back at for a wait that reaches the one asked about
TICK_MS = 250
SEEK_S = 2.0  # the position moved this much more than the clock: a seek, read again there
KEEP_S = 30 * 60.0  # cues kept this far behind the picture
_RESTART_MS = 1000
NO_LINES = ("", "", "")  # a Stage's (previous, current, translation) with none to show
# a Stage's dimmed line above is the cue before only when it ended this close before the line
# said started (ruling P4-10: not one from before a long pause or an instrumental)
PREVIOUS_LINE_S = 10.0
# 2026-11-09, the owner's channel: its clock leapt, every run read again from the same second
# (25 runs in 27 s), and the second it waited for stayed past the next channel's tune (no run
# there for minutes, "Can't keep up" for a run that never read). A run read again past a jump
# starts at least this far past the last one's start and reads on past the next steps; a jump's
# place is the session's alone; a jump whose segment is not there after RESYNC_TRIES restarts
# reads from the picture instead; and a run that has heard nothing NO_SOUND_S after it began
# reads again from the picture
RESYNC_STEP_S = 0.1
RESYNC_TRIES = 5
NO_SOUND_S = 12.0
# 2.15: a server part's run that ended this far ahead of the picture is not read again until the
# picture is this near what it read (`_on_ended`)
_PART_END_S = 2.0
_SLOW_RTF = 0.9  # the model takes this long per second of speech: it can't keep up
# 2.9.6: the first question's yes (it said every language's model may come): they download as
# their languages play, unasked
_LANGUAGE_MODELS_OK = "ai_captions_language_models"
_BACKLOG_S = 2.0  # ... or this much sound read waits for it (2.9.1)
_SLOW_FOR_S = 30.0
# 2.11.2: the language they are translated into, per spoken language (translation_rules)
_TRANSLATIONS = "ai_captions_translations"
_LOCAL_ON = "ai_captions_local_on"  # turned on (or off) during the last video file
# 2.13.1: the picture this close to its distance has it: LiveSession's own wait ends 0.1 s short
# of it, and Go live lands as far as 0.25 s short (its _BELOW_TARGET_S)
_LEAD_REACHED_S = 0.3
# ... a raise the picture is still short of this long (not waiting) waits for the whole of it once
# more; still short as long again, the captions process is given it anyway (within stay-live's
# band of it: a reopen mid-wait, a landing, a picture swapped in)
_LEAD_PENDING_S = 10.0
# 2.13.1: the translator's timed medium line per thread count, from the last run that timed it
_TRANSLATE_T = "ai_captions_translate_t"

from ui.captions_texts import (  # noqa: E402  (the texts, with their translations)
    CANT_KEEP_UP,
    CATCHING_UP,
    COULDNT_START,
    DOWNLOAD,
    DOWNLOAD_QUESTION,
    DOWNLOADING,
    FALLBACK_QUESTION,
    FROM_AUDIO_TRACK,
    FROM_MODEL,
    FROM_VIEWER,
    NOT_AVAILABLE,
    NOT_NOW,
    PREPARING,
    SPECIALIST_QUESTION,
    STARTING,
    STEP_DOWN_QUESTION,
    STEPPED_DOWN,
    TRANSLATE_QUESTION,
    size_text,
)

MODEL_NAMES = ("auto", "small", "large")  # the AI captions row's ‹ › steps, in order
MODEL_SIZES = {"small": "0.6B", "large": "1.7B"}


def _words(text: str) -> int:
    """A caption's words (a lone dash is none)."""
    return sum(1 for word in text.split() if word != "-")


def _word_time(timing: list[tuple[int, float, float]], k: int) -> float:
    """When the caption's word `k` (from 0) is said, by its part's times: (words, start, end)
    each, the words spread evenly over their part."""
    for words, start, end in timing:
        if k < words:
            return start + (end - start) * k / max(1, words)
        k -= words
    return timing[-1][2] if timing else 0.0


def _alive(sink: Any) -> bool:
    """A place the captions show is still there (the floating picture's goes as QiTV closes)."""
    from shiboken6 import isValid

    return not isinstance(sink, QObject) or isValid(sink)


def _shows_lines(sink: Any) -> bool:
    """A place that shows lines (Plan 4: the audio screen's Stage), not the caption's text."""
    return callable(getattr(sink, "show_lines", None))


def _page_of(sink: Any) -> Any:
    """The page (overlay host) a place the captions show is on; None when it says none."""
    parent = getattr(sink, "parentWidget", None)
    return parent() if callable(parent) else None


def model_texts() -> dict[str, str]:
    """The speech models' names, as Settings names them."""
    return {
        # i18n: Settings → AI captions → Speech model, and the Subtitles panel's list: QiTV
        # picks it by this computer's speed
        "auto": tr("Automatic", ctx="a speech model"),
        # i18n: Settings → AI captions → Speech model: the smaller one; keep "0.6B"
        "small": tr("Faster (0.6B)"),
        # i18n: Settings → AI captions → Speech model: the larger one; keep "1.7B"
        "large": tr("More accurate (1.7B)"),
    }


class CaptionsController(QObject):
    """The subtitle panel's AI captions, for the large picture's live channel."""

    changed = Signal()  # the row's state or text changed: the panel shows it again
    _scored = Signal()  # this computer's speed is measured (from the benchmark's thread)
    _hub_checked = Signal(bool)  # 2.16: the Hub answered (from its thread): our models changed
    # Plan 4: a chunk of the film's band levels (its location, start_ms, frame_ms, the chunk),
    # while asked (want_levels); and a film's run began or they went off (levels_from moved)
    levels = Signal(str, int, int, object)
    soundRead = Signal()

    def __init__(self, window: Any, card: Any = None, overlay: Any = None) -> None:
        super().__init__(window)
        from services.captions.process import CaptionsProcess

        self._window = window
        self._card = card  # a QuestionCard of its own: download the model?
        # Where the captions show (ui.overlays.captions): over the picture, and over the floating
        # picture while it floats on another desktop (add_overlay; ui/desktop_pip.py).
        self._overlays: list[Any] = [overlay] if overlay is not None else []
        self._process = CaptionsProcess(self)
        self._process.ready.connect(self._on_ready)
        self._process.failed.connect(self._on_failed)
        self._process.caption.connect(self._on_caption)
        self._process.progress.connect(self._on_progress)
        self._process.resync.connect(self._on_resync)
        self._process.ended.connect(self._on_ended)
        self._process.detected.connect(self._on_detected)
        self._process.levels.connect(self._on_levels)
        self._process.translateSpeed.connect(self._on_translate_speed)
        self._process.translateLate.connect(self._on_translate_late)
        # 2.13.1: the translator's share of the picture's distance (while QiTV runs), what the
        # captions process was last given of it, the picture waiting for a raise of it, and
        # the viewer's pause (play after it is a natural point)
        self._translate_lead = TranslationLead()
        self._lead_sent: Optional[float] = None
        self._lead_waits = False
        self._lead_raised: Optional[float] = None  # when a raise began waiting for the picture
        self._lead_retried = False  # ... and it was waited for whole once more
        self._clock = time.monotonic  # (tests give their own)
        self._paused = False
        self._levels_wanted = False  # the audio screen's bars read a film run's sound
        if card is not None:
            card.answered.connect(self._on_answer)
        self._enabled = False
        self._leaving_download: Any = None  # cancelled, still ending its request
        self._disk: dict[str, bool] = {}  # each model installed (see _here)
        self._start_after_leaving = False
        self._run_channel = ""  # the channel the run reads (a vote's language is its)
        self._resync_at: Optional[float] = None  # read again from past a jump here
        self._resync_tries = 0  # restarts that found no segment past it yet
        self._read_on = False  # the next run reads on past steps of the stream's clock
        self._run_began: Optional[float] = None  # when the run began (its sound awaited)
        self._deaf_runs = 0  # runs in a row read again for hearing nothing (twice at most)
        self._rate = 1.0  # the picture's playback rate, as its position moves
        self._rate_from: Optional[tuple[float, float]] = None  # (position, clock) measured from
        self._supported: Optional[bool] = None
        self._asking = False
        self._question = ("", "", "")  # the download's question and its answers, as asked
        self._asking_step = False  # the question is Automatic's step down's (see _step_down)
        self._step_tried = False  # Automatic stepped down, or asked to, while QiTV runs
        self._stepped_down = False  # Automatic takes the 0.6B while QiTV runs
        self._fetching = ""  # the tier downloaded
        self._translation_for = ""  # 2.11.2: the language heard when the translation model came
        self._warming = False  # the speed benchmark started (once)
        self._unmeasured = False  # it failed: Automatic doesn't wait for it
        self._toggle_waits = False  # turned on before the speed was known: on once it is
        # on by themselves for a video file (local_video_playing): off again before anything but
        # a video file opens (target_changing), until the viewer turns them on or off
        self._auto_on = False
        # the video file they come back on for once this computer's speed is known (_on_scored)
        self._auto_pending: Any = None
        self._scored.connect(self._on_scored)
        self._hub_checked.connect(self._on_hub_checked)
        self._hub_asked = False  # 2.16: the Hub was asked while QiTV runs (services.captions.hub)
        self._download: Any = None
        self._percent = 0
        self._unpacking = False
        self._unpack_percent: Optional[int] = None
        self._loading = False
        self._ready = False
        self._tier = ""
        self._run = 0
        self._session_key = ""  # the stream base the run reads (another session: read again)
        self._run_start = 0.0  # the timeline second the run reads from
        self._run_track: Optional[int] = None  # the audio track the run reads (None: default)
        self._cues: list[tuple[float, float, str]] = []  # (start, end, text) by start
        # each cue's words' times, by its start: (words, start, end) of each part said in it
        self._timing: dict[float, list[tuple[int, float, float]]] = {}
        # a translated cue's line as heard and its words' times, by its start (Plan 4: the
        # audio screen's Stage shows it, its translation under it)
        self._originals: dict[float, tuple[str, list[tuple[int, float, float]]]] = {}
        self._gone = float("-inf")  # the start of the latest cue whose time on screen ended
        self._newest: Optional[float] = None  # the newest second the run has read
        self._written: Optional[float] = None  # the second its captions are written to
        # 2.15: the run's stream of a server part ended ahead of the picture, or (`_read_whole`)
        # at the part's end for good (`_on_ended`)
        self._read_out = self._read_whole = False
        self._rtf = 0.0
        self._slow_since: Optional[float] = None
        self._qwen_writes = True  # Qwen writes the run's language (no specialist does)
        self._offered: set[str] = set()  # 2.9.6: the specialists asked for while QiTV runs
        self._last: Optional[tuple[float, float]] = None  # (position, monotonic) last tick
        self._was_waiting = False  # the live picture waited for the captions' distance
        self._floored: Any = None  # the live session holding the captions' distance
        self._model_lead_held: Optional[float] = None  # ... and the model's part of it (2.17.6)
        # turned on, till the first run writes (`_started`): since when (the model's ready, once
        # it is)
        self._starting: Optional[float] = None
        self._shown = ""
        self._lines = NO_LINES  # what the sinks with show_lines show (_show)
        self._staged: tuple = ()  # the pages whose captions give the words to a Stage (_show)
        self._language: tuple[str, str] = ("", FROM_MODEL)  # (qwen name or "", source)
        self._guessed = False  # the language is a guess from the channel's title prefix
        self._detected: dict[str, str] = {}  # channel: the language the model's pieces agreed on
        self._routed = ""  # the provider's film last sent through a film relay while on
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._restart = QTimer(self)
        self._restart.setSingleShot(True)
        self._restart.setInterval(_RESTART_MS)
        self._restart.timeout.connect(self._start_run)

    # ---- the panel's questions ---------------------------------------------------------
    def available(self) -> bool:
        """A live channel or a film the captions can read plays, and this computer can run the
        model (a runtime is pinned)."""
        target = self._target()
        if target is None:
            return False
        if not getattr(target, "live", False) and self._film() is None:
            if not self._relay_wanted():
                return False
        if self._supported is None:
            from services.captions import models

            try:
                models.download_size("small")
                self._supported = True
            except models.Unsupported:
                self._supported = False
            if self._supported:
                self._warm_tier()
        return bool(self._supported)

    def _warm_tier(self) -> None:
        """The speed benchmark (~0.2 s of CPU, and speed.json) off the GUI thread, before the
        row is pressed; once it is known, the row says what Automatic takes (`_scored`)."""
        if self._warming:
            return
        self._warming = True
        import threading

        from services.captions import tier

        def measure() -> None:
            try:
                tier.machine_score()
            except Exception as error:  # no speed: Automatic goes by memory alone
                logger.warning("AI captions: the speed was not measured: %s", error)
                self._unmeasured = True
            try:
                tier.physical_cores()  # 2.13.1: read here once (the translator's saved time)
            except Exception as error:
                logger.debug("AI captions: no core count: %s", error)
            try:
                self._scored.emit()  # (a signal: the GUI thread hears it)
            except RuntimeError:
                pass  # QiTV closed meanwhile

        threading.Thread(target=measure, name="qitv-captions-tier", daemon=True).start()

    def _on_scored(self) -> None:
        self.changed.emit()  # "Automatic (1.7B)" or "(0.6B)": known now
        if self._toggle_waits:
            self._toggle_waits = False
            self._show("")
            self._toggle()
        elif self._enabled:
            self._offer_specialist()
        pending, self._auto_pending = self._auto_pending, None
        if pending is not None and pending is self._target():
            self._come_back_on()  # the same video file still plays: on, if all still holds

    def enabled(self) -> bool:
        return self._enabled

    def wanted(self) -> bool:
        """They are on, or on their way: asked for (their question up), downloading, or
        waiting for this computer's speed (the audio screen's Words pill reads it)."""
        return bool(
            self._enabled or self._download is not None or self._asking or self._toggle_waits
        )

    def want_levels(self, on: bool) -> None:
        """The audio screen's visualizer reads a film run's band levels (on), or no longer."""
        if on != self._levels_wanted:
            self._levels_wanted = on
            self._process.send("levels", on)

    def levels_from(self, location: str) -> Optional[float]:
        """The film second the run reading `location` reads it from, while it sends its band
        levels (want_levels); None while none does (off, still loading, live, another title)."""
        if not (self._enabled and self._ready and self._levels_wanted and location):
            return None
        if self._is_live() or self._session_key != location or not self._process.running():
            return None
        return self._run_start

    def _on_levels(self, run: int, start_ms: int, frame_ms: int, blob: Any) -> None:
        if run == self._run and self._enabled and self._session_key and not self._is_live():
            self.levels.emit(self._session_key, start_ms, frame_ms, blob)

    def status_text(self) -> str:
        if self._toggle_waits:
            return translate(PREPARING)
        if self._download is not None and not self._fetching_quietly():
            if self._unpacking:
                if self._unpack_percent is not None:
                    return f"{translate(PREPARING)} {self._unpack_percent}%"
                return translate(PREPARING)
            return translate(DOWNLOADING, percent=self._percent)
        if not self._enabled:
            return ""
        if self._loading or not self._ready:
            return translate(PREPARING)
        if self._source() is None:
            return translate(NOT_AVAILABLE)
        if self._waiting() and not self._lead_waits:  # (2.13.1: not a second for the lead)
            return translate(STARTING)
        if self._behind():
            return translate(CANT_KEEP_UP)
        lead = self._lead()
        if lead is not None and lead < LATE_LEAD_S:
            return translate(CATCHING_UP)
        return ""

    def toggle(self) -> None:
        """The viewer turns them on or off (their row, a phone's). During a video file, what
        they asked for is kept for the next one: on while on their way too (asked for,
        downloading, waiting for the speed). Either way they are the viewer's from now on, not
        on by themselves (`local_video_playing`)."""
        if self._plays_video_file():
            self._config_set(_LOCAL_ON, not self.wanted())
        self._auto_on = False
        self._auto_pending = None
        self._toggle()

    def give_way(self, *, off: bool = False) -> None:
        """A subtitle track, Off or a subtitle file chosen (TrackControls): they go off, a
        download on its way too, and none waiting for this computer's speed comes on after it.
        A track or a file is a choice for this file: what the viewer asked for video files
        stays as it was. Off (`off`) chosen during a video file is the viewer's no to every
        subtitle: kept for the next one, as their own toggle's off is, so ones that came on by
        themselves don't come back for the next episode."""
        if off and self._plays_video_file():
            self._config_set(_LOCAL_ON, False)
        self._auto_on = False
        self._auto_pending = None
        self._toggle_waits = False
        asked = self._asking
        if asked:  # a download's question for them goes too (2.13.4, bug scan #15: its
            # Download turned them on over the track just chosen)
            self._asking = self._asking_step = False
            if self._card is not None:
                self._card.withdraw()
        if self._enabled or self._download is not None:
            self._disable()
        elif asked:
            self.changed.emit()  # (a phone's question closes too)

    def _any_speech_here(self) -> bool:
        from services.captions import models

        return any(self._here(key) for key in ("small", "large", *models.SPECIALISTS))

    def _active_key(self) -> str:
        from services.captions.languages import specialist_for

        key = specialist_for(self._language[0])
        return key if key is not None and self._here(key) else "qwen"

    def _speech_tier_for_load(self) -> str:
        if self.model() in ("small", "large") and self._here(self.model()):
            return self.model()
        if self._here("large") or self._here("small"):
            if not self._speed_unknown():
                tier = self._choose_tier()
                if self._here(tier):
                    return tier
            return "large" if self._here("large") else "small"
        return self._tier or "small"

    def _toggle(self) -> None:
        """On or off, as the viewer's toggle, for QiTV's own turning them on again (another
        model, a translation, the speed known): what the viewer asked for stays as it was."""
        if self._enabled or self._download is not None:
            self._disable()
            return
        if self._toggle_waits:
            self._toggle_waits = False  # pressed again before the speed was known: off
            self._show("")
            self.changed.emit()
            return
        from services.captions import models, tier as tier_mod
        from services.captions.languages import QWEN_LANGUAGES, own_name, specialist_for

        # 2.11.2: what plays decides whether they are translated (the rule for its language).
        # 2.18: if a known specialist handles the language, use/fetch it directly without forcing
        # the CPU benchmark or Qwen first (unless Qwen is already installed and can fall back).
        self._resolve_language()
        specialist = specialist_for(self._language[0])
        if specialist is not None:
            if models.installed(specialist):
                self._enable(self._speech_tier_for_load())
                return
            has_qwen_fallback = self._language[0] in QWEN_LANGUAGES and (
                models.installed("small") or models.installed("large")
            )
            if not has_qwen_fallback:
                missing = models.download_size(specialist)
                self._tier = self._speech_tier_for_load()
                self._fetching = specialist
                if (
                    missing == 0
                ):  # all here already, only to be checked and unpacked: nothing to ask
                    self._start_download()
                    return
                if self._card is not None:
                    self._asking = True
                    self._asking_step = False
                    if self._any_speech_here():
                        question = translate(
                            SPECIALIST_QUESTION,
                            language=own_name(self._language[0]),
                            size=size_text(missing),
                        )
                    else:
                        total_tier = (
                            self._choose_tier()
                            if self.model() != "auto" or tier_mod.known_score() is not None
                            else "small"
                        )
                        question = translate(
                            DOWNLOAD_QUESTION,
                            size=size_text(missing),
                            total=size_text(models.full_size(total_tier)),
                        )
                    self._question = (question, translate(DOWNLOAD), translate(NOT_NOW))
                    self._card.ask(*self._question)
                return
        if self._speed_unknown():
            self._toggle_waits = True  # Automatic picks once the benchmark is done
            self._warm_tier()
            self._show(self.status_text())
            self.changed.emit()
            return
        tier = self._choose_tier()
        if models.installed(tier):
            self._enable(tier)
            return
        missing = models.download_size(tier)
        if missing == 0:  # all here already, only to be checked and unpacked: nothing to ask
            self._tier = self._fetching = tier
            self._start_download()
            return
        if self._card is not None:
            self._asking = True
            self._asking_step = False
            self._tier = self._fetching = tier
            if self._any_speech_here() and self._language[0]:
                question = translate(
                    SPECIALIST_QUESTION,
                    language=own_name(self._language[0]),
                    size=size_text(missing),
                )
            else:
                question = translate(
                    DOWNLOAD_QUESTION,
                    size=size_text(missing),
                    total=size_text(models.full_size(tier)),
                )
            self._question = (question, translate(DOWNLOAD), translate(NOT_NOW))
            self._card.ask(*self._question)

    # ---- video files ---------------------------------------------------------------------
    def local_video_playing(self) -> None:
        """A video file plays (TVController, once per file): turned on during the last one,
        they come on by themselves when nothing would be asked or downloaded first (their model
        here) and the film shows none of its own subtitles; else nothing happens."""
        self._auto_pending = None
        self._come_back_on()

    def _come_back_on(self) -> None:
        """On by themselves for the video file playing, as `local_video_playing` says. Automatic
        going by this computer's speed first (translated) while it isn't known yet, with a model
        here: it is measured in the background (no wait shown, nothing asked), and they come on
        once it is, while the same file plays and all this still holds (`_on_scored`). Whether
        a model is here is the one looked at last (`_here`: no disk on the GUI thread)."""
        if not self._config_get(_LOCAL_ON, False):
            return
        if self._enabled or self._download is not None or self._asking or self._toggle_waits:
            return
        if self._own_subtitles_shown():
            return
        self._resolve_language()  # 2.11.2: translated (the rule for its language), or not
        from services.captions.languages import QWEN_LANGUAGES, specialist_for

        specialist = specialist_for(self._language[0])
        if specialist is not None and self._here(specialist):
            logger.info("AI captions: on again for a video file, as for the last one")
            self._enable(self._speech_tier_for_load())
            self._auto_on = True
            return
        if self._language[0] and self._language[0] not in QWEN_LANGUAGES:
            return
        if self._speed_unknown():  # (before the tier: Automatic's would start the benchmark)
            if self._here("large") or self._here("small"):  # what it takes once known is here
                self._auto_pending = self._target()
                self._warm_tier()
            return
        tier = self._choose_tier()
        if not self._here(tier):
            return
        logger.info("AI captions: on again for a video file, as for the last one")
        self._enable(tier)
        self._auto_on = True

    def target_changing(self, local_video: bool) -> None:
        """Something new is about to replace what the large picture shows (TVController, before
        it opens; False too when a phone or an outside player takes it): captions that came on
        by themselves for a video file go off first, unless it is a video file too, so that no
        film relay and no hold behind live follow them. Asked again, nothing more happens. One
        waiting for this computer's speed no longer comes on (the new one is asked anew). What
        they left on their way goes with them: a download's question QiTV asked for them again
        (another model chosen), or their wait for the speed."""
        self._auto_pending = None
        if self._auto_on and not local_video:
            self._auto_on = False
            self._toggle_waits = False
            if self._asking:
                self._asking = self._asking_step = False
                if self._card is not None:
                    self._card.withdraw()
            self._disable()

    def _plays_video_file(self) -> bool:
        """The large picture plays a video file (a song is no video)."""
        return bool(getattr(self._target(), "video_file", False))

    def _own_subtitles_shown(self) -> bool:
        """The large picture shows one of its own subtitle tracks (TVController)."""
        controller = getattr(self._window, "controller", None)
        shown = getattr(controller, "own_subtitles_shown", None)
        return callable(shown) and bool(shown())

    def downloading(self) -> bool:
        """The speech model downloads: they are on their way (the row's tap calls them off)."""
        return self._download is not None and not self._fetching_quietly()

    def _fetching_quietly(self) -> bool:
        """2.12.1: what a model gained since (the Turkish LM; 2.13.2: the translation model's new
        graph) downloads while captions are on: nothing says so, the captions' own state shows
        ("Catching up", ...)."""
        if not self._enabled:
            return False
        from services.captions.models import EXTRAS, UPDATES

        return self._fetching in (*EXTRAS.values(), *UPDATES.values())

    def asking(self) -> bool:
        """The download's question is up: on the TV, and on a phone that turned them on."""
        return self._asking

    def question(self) -> tuple[str, str, str]:
        """The download's question as asked, and its answers' words (yes, no)."""
        return self._question

    def asked_unprompted(self) -> bool:
        """The question is QiTV's own (Automatic's step down, not a viewer's turning them on):
        every phone remote hears it (ui/remote_controller.py)."""
        return self._asking and self._asking_step

    def answer(self, yes: bool) -> None:
        """The question answered elsewhere (2.9: on a phone remote): the TV's card goes, and
        it is as if it had been answered there."""
        if not self._asking:
            return
        if self._card is not None:
            self._card.withdraw()
        self._on_answer(yes)

    def handle(self, action: Any) -> bool:
        """Keys go to the question while it shows."""
        card = self._card
        if card is not None and self._asking and not card.isHidden():
            return bool(card.handle(action))
        return False

    def languages(self) -> list[tuple[str, str]]:
        from services.captions.languages import CAPTION_LANGUAGES, own_name

        return [(name, own_name(name)) for name in CAPTION_LANGUAGES]

    def language(self) -> tuple[str, str]:
        name, source = self._language_now()
        return (name or "auto", translate(source))

    def _language_now(self) -> tuple[str, str]:
        """The language they hear (Qwen's name or "", where it came from). 2.18: off, it is
        what plays now (the Language and Translate to rows show before they are on); on, the
        run's."""
        if not self._enabled:
            self._resolve_language()
        return self._language

    def set_language(self, name: str) -> None:
        """The viewer's pick for this channel, film or video file, and for a song's folder
        (`_pick_key`; "auto": the model's own detection). 2.11.1 (ruling I1): Auto on the
        viewer's own file also forgets what was heard on it, and its run reads it again with
        no language (a run's vote, once it agreed, stays): Auto hears it anew. 2.11.2: they are
        translated as the viewer's rule for that language says (`_retranslate`)."""
        before = self._translation()
        key = self._pick_key()
        picks = dict(self._config_get("ai_captions_picks", {}) or {})
        if name == "auto":
            picks.pop(key, None)
        elif key:
            picks[key] = name
        self._config_set("ai_captions_picks", picks)
        again = name == "auto" and self._own_file(self._target()) is not None
        if again:
            self._detected.pop(self._heard_key(), None)
        self._resolve_language()
        if again and self._enabled and self._ready:
            self._read_again()
        else:
            self._process.send("language", self._language[0])
        self._retranslate(before)  # (the panel says it)
        self._offer_specialist()

    # ---- 2.10: translated into the language the viewer picks; 2.11.2: per spoken language ----
    def _rules(self) -> dict[str, str]:
        """The viewer's translation per spoken language (services.captions.translation_rules)."""
        from services.captions.translation_rules import clean

        return clean(self._config_get(_TRANSLATIONS, {}))

    def translate_to(self) -> str:
        """The language AI captions are translated into: the viewer's rule for the language they
        hear (MiLMMT's name; "": none, no rule, or that language not known yet). Its model may
        not be here yet (asked for, or on its way). 2.11.2: a rule into the language heard
        itself is none (its lines stay as they are: no hold, no step to the 0.6B for them)."""
        from services.captions.mt_languages import MT_LANGUAGES, source_for
        from services.captions.translation_rules import target_for

        heard = self._language_now()[0]
        name = target_for(self._rules(), heard)
        return name if name in MT_LANGUAGES and name != source_for(heard) else ""

    def translation_waits(self) -> bool:
        """No language is known yet (Auto, not heard yet): nothing is translated, and no rule
        can be set until it is (the Translate to row waits for it)."""
        return self._language_now()[0] == ""

    def recent_translations(self) -> list[str]:
        """The languages the viewer's rules translate into, once each, by their own names; not
        the one heard (MiLMMT's names)."""
        from services.captions.translation_rules import used_targets

        return used_targets(self._rules(), self._language_now()[0])

    def translate_languages(self) -> list[tuple[str, str]]:
        """The Translate to list's languages, Off aside, as (MiLMMT's name, its own name): the
        ones the viewer's rules use first (`recent_translations`), then the app language's when
        MiLMMT has it (a shortcut only: it chooses nothing), then the rest by their own names
        (as Settings sorts the captions' languages). 2.11.2: never the language heard (nothing
        is translated into the language it is in)."""
        from services import i18n
        from services.captions.mt_languages import MT_LANGUAGES, app_default, own_name, source_for

        heard = source_for(self._language_now()[0])  # None while not known (or MiLMMT lacks it)
        first = self.recent_translations()  # (never the one heard)
        app = app_default(i18n.language())
        if app and app != heard and app not in first:
            first.append(app)
        rest = sorted(
            (name for name in MT_LANGUAGES if name not in first and name != heard),
            key=lambda name: own_name(name).casefold(),
        )
        return [(name, own_name(name)) for name in first + rest]

    def set_translate_to(self, name: str) -> None:
        """The viewer's rule for the language AI captions hear: translated into `name` ("":
        none, remembered as such), kept as Settings keep theirs; nothing while that language
        isn't known yet (`translation_waits`). A language whose model isn't here asks its
        download's question first, while they are on (else as they start; not now: none); ""
        takes back that question, or calls off that download, once no rule needs the model."""
        from services.captions.models import TRANSLATION_KEY
        from services.captions.mt_languages import MT_LANGUAGES

        if name and name not in MT_LANGUAGES:
            return
        if self.translation_waits():
            return
        before = self._translation()
        self._set_rule(name)
        if not name and self._fetching == TRANSLATION_KEY and not any(self._rules().values()):
            if self._download is not None:
                self._cancel_download()
            elif self._asking:
                self._asking = self._asking_step = False
                if self._card is not None:
                    self._card.withdraw()
        logger.info("AI captions: %s translated into %s", self._language[0], name or "nothing")
        self._retranslate(before)

    def _set_rule(self, target: str, heard: Optional[str] = None) -> None:
        """The language heard (or `heard`) is translated into `target` from now on ("": none,
        remembered)."""
        from services.captions.translation_rules import with_rule

        heard = self._language[0] if heard is None else heard
        self._config_set(_TRANSLATIONS, with_rule(self._rules(), heard, target))

    def _retranslate(self, before: str) -> None:
        """What they are translated into may have changed from `before` (the language heard, or
        its rule): followed (`_follow_translation`), its model's question when it isn't here,
        and the panel says it. Never from `_resolve_language`: a restart resolves again."""
        if self._translation() != before:
            self._follow_translation(before)
        self._offer_translation()
        self.changed.emit()

    def _translation(self) -> str:
        """What AI captions are translated into now: the language chosen, once its model is
        here ("": nothing; then no hold, no step to the 0.6B, nothing for the process)."""
        from services.captions.models import TRANSLATION_KEY

        target = self.translate_to()
        return target if target and self._here(TRANSLATION_KEY) else ""

    @staticmethod
    def _translation_folder() -> str:
        from services.captions import models

        return str(models.captions_root() / models.TRANSLATION_FOLDER)

    def _translate_message(self) -> tuple:
        """The process's ("translate", ...): the language and its model's folder, or None."""
        now = self._translation()
        return ("translate", now, self._translation_folder()) if now else ("translate", None)

    def _follow_translation(self, before: str) -> None:
        """What they are translated into changed from `before` ("": nothing). Turned on or off,
        Automatic's speech model may change: turned on with it here, it takes over while they go
        on (R25, `_switch`); else they come on again with it, as with a model chosen.
        Else the process translates from now on, and the picture keeps its distance for it as it
        plays: raised, it waits there once; lowered, stay-live steers it back. A film's sound is
        read again from further ahead (turned off, it reads on, ahead as it is)."""
        now = self._translation()
        if now == before:
            return
        turned = bool(now) != bool(before)
        switched = False
        if (
            turned
            and (self._enabled or self._download is not None)
            and self._active_key() == "qwen"
        ):
            tier = self._choose_tier()
            if tier != self._tier and now and self._enabled and self._here(tier):
                # R25: Automatic's 0.6B, here, takes over while they go on (the captions written
                # stay, the picture too); the load carries the translation
                self._switch(tier, stepped=False)
                switched = True
            elif tier != self._tier:
                self._disable()
                self._toggle()
                return
        if self._process.running() and not switched:
            self._process.send(*self._translate_message())
        if not turned:
            return  # another language: held as it is
        self._lead_waits = False
        if now:
            self._lead_natural("translation on")  # (2.13.1: the picture waits for it anyway)
        if self._floored is not None:
            self._floored.set_caption_floor(self._picture_lead(), shift=False)
        if now and self._enabled and self._ready and self._session_key and not self._is_live():
            self._start_run()

    def _offer_translation(self) -> None:
        """A language to translate into whose model isn't here: its download's question, while
        they are on and nothing else asks or downloads (else when the next run starts), as a
        language's own speech model's (QiTV's own: every phone hears it). 2.13.2: here, its new
        graph comes unasked when it has the old one (`_fetch_extra`)."""
        from services.captions import models

        if not self.translate_to() or not self._enabled:
            return
        if self._here(models.TRANSLATION_KEY):
            self._fetch_extra(models.TRANSLATION_KEY)
            return
        if self._asking or self._download is not None:
            return
        if self._card is None:
            return
        try:
            missing = models.download_size(models.TRANSLATION_KEY)
        except models.Unsupported:
            logger.warning("AI captions: no translation model suits this computer")
            self._config_set(_TRANSLATIONS, {})  # 2.11.2: none, for any language
            self.changed.emit()  # the row (and the phones) say Off
            return
        self._fetching = models.TRANSLATION_KEY
        self._translation_for = self._language[0]  # (a zap may come before the answer)
        if missing == 0:  # here already, only to be checked
            self._start_download()
            return
        self._asking = self._asking_step = True
        self._question = (
            translate(TRANSLATE_QUESTION, size=size_text(missing)),
            translate(DOWNLOAD),
            translate(NOT_NOW),
        )
        self._card.ask(*self._question)
        self.changed.emit()  # the phones ask too (asked_unprompted)

    # ---- the speech model (2.9: on the AI captions row, a game's ‹ quality ›; Settings' too) --
    def model(self) -> str:
        """The viewer's speech model: "auto" (by this computer's speed), "small" or "large"."""
        name = str(self._config_get("ai_captions_model", "auto") or "auto")
        return name if name in MODEL_NAMES else "auto"

    def model_choices(self) -> list[tuple[str, str]]:
        """The row's ‹ › steps, in order, as (name, text): "Automatic (1.7B)" (the one it takes
        now), "Faster (0.6B)", "More accurate (1.7B)"."""
        texts = model_texts()
        auto = f"{texts['auto']} ({MODEL_SIZES[self._auto_tier()]})"
        return [("auto", auto), ("small", texts["small"]), ("large", texts["large"])]

    def model_text(self) -> str:
        """The model chosen, as the row's ‹ › shows it."""
        return dict(self.model_choices())[self.model()]

    def step_model(self, delta: int) -> None:
        """The row's ‹ or ›: the model before or after the one chosen (round the three)."""
        names = list(MODEL_NAMES)
        self.set_model(names[(names.index(self.model()) + (1 if delta > 0 else -1)) % len(names)])

    def set_model(self, name: str) -> None:
        """The viewer's speech model, kept as Settings keeps it. While they are on (or on their
        way) with another model, they come on again with this one: its download's question
        first, when it isn't here yet."""
        if name not in MODEL_NAMES:
            return
        self._config_set("ai_captions_model", name)
        qwen_active = not self._enabled or self._active_key() == "qwen"
        if (self._enabled and qwen_active or self._fetching in MODEL_NAMES) and (
            self._choose_tier() != self._tier
        ):
            self._disable()
            self._toggle()
        elif (
            self._asking
            and not self._asking_step
            and self._fetching in MODEL_NAMES
            and self._choose_tier() != self._fetching
        ):
            # Asked to download another one (2.9, the review: the phone stepped to Faster
            # while the TV asked for the 1.7B, and Download fetched the 1.7B): asked again.
            self._asking = False
            if self._card is not None:
                self._card.withdraw()
            self._toggle()
        self.changed.emit()

    def _auto_tier(self) -> str:
        """What Automatic takes now: the 0.6B once the 1.7B couldn't keep up (see _step_down),
        else one already here, else by this computer's speed. Never measured here, on the GUI
        thread (2.9, the review: measured beside the benchmark's thread, each ran at half speed
        and the reference machine was given the 0.6B): until it is known, as if fast enough."""
        from services.captions import tier

        if self._stepped_down:
            return "small"
        score = tier.known_score()
        translating = bool(self._translation())
        # 2.10: translated on a computer too slow for the 1.7B and the translator both: the
        # 0.6B once it is here (R25: else the 1.7B here goes on, and the step down asks for the
        # 0.6B if it can't keep up; with neither here, choose_tier gives the 0.6B below)
        if translating and score is not None and tier.slow_to_translate(score):
            if self._here("small"):
                return "small"
        for name in ("large", "small"):
            if self._here(name):
                return name
        if score is None:
            self._warm_tier()
            return str(tier.choose_tier("auto", score=tier.LARGE_MIN_SCORE))
        return str(tier.choose_tier("auto", score=score, translating=translating))

    def _speed_unknown(self) -> bool:
        """Automatic would pick by this computer's speed, not measured yet."""
        from services.captions import tier

        if self.model() != "auto" or self._stepped_down:
            return False
        if (self._here("large") or self._here("small")) and not self._translation():
            return False  # one here: Automatic takes it (translated: by the speed first)
        return tier.known_score() is None and not self._unmeasured

    def _model_lead(self) -> float:
        """The model's distance behind live: its tier's, NEARER_S less while the Turkish model
        writes (2.17.6: the run's language is Turkish and that model is here) and nothing is
        translated (a translated line waits for its sentence: not measured nearer)."""
        lead = LEAD_S.get(self._tier, 8.0)
        if self._language[0] == "Turkish" and self._here("turkish") and not self._translation():
            lead -= NEARER_S
        return lead

    def _picture_lead(self) -> float:
        """The picture's distance behind live: the model's, and the translation's lead more
        while they are translated (2.10: on every channel, one in the language chosen too)."""
        lead = self._model_lead()
        return lead + self._translate_lead.value if self._translation() else lead

    def _follow_writer(self) -> None:
        """2.17.6: the distance follows the model that writes (`_model_lead`): the run's
        language turned out Turkish or no longer is, or the Turkish model came. The picture is
        steered there (no wait, no time shift)."""
        live, lead = self._floored, self._model_lead()
        if live is None or self._model_lead_held is None or lead == self._model_lead_held:
            return
        logger.info("AI captions: the picture's distance behind live is %.1f s now", lead)
        self._model_lead_held = lead
        live.set_caption_floor(self._picture_lead(), shift=False)

    def _film_ahead(self) -> float:
        """How far past the picture a film's sound is read: FILM_AHEAD_S, and the translation's
        lead more while they are translated."""
        return FILM_AHEAD_S + self._translate_lead.value if self._translation() else FILM_AHEAD_S

    # ---- 2.13.1: the translation's lead ----------------------------------------------------
    def _on_translate_speed(self, seconds: float, threads: int = 0) -> None:
        """The captions process timed its translator's medium line (as it loaded) on `threads`:
        the lead by it. Higher, at once; lower, at the next natural point, or now while the
        picture still waits for its distance (it plays at none yet). This run's quickest is
        kept for the next run (`_seed_lead`)."""
        before = self._translate_lead.value
        changed = self._translate_lead.measure(float(seconds))
        fastest = self._translate_lead.fastest
        if threads > 0 and fastest is not None:
            from services.captions.streaming import translate_times

            saved = translate_times(self._config_get(_TRANSLATE_T, {}))
            if saved.get(str(threads)) != round(fastest, 3):
                self._config_set(_TRANSLATE_T, {**saved, str(threads): round(fastest, 3)})
        if changed:
            self._lead_changed(f"a medium line translates in {seconds:.2f} s", whole=True)
            return
        measured = self._translate_lead.measured
        if measured is None or measured >= before:
            logger.info(
                "AI captions: translation lead %.1f s (a medium line translates in %.2f s)",
                before,
                seconds,
            )
        elif self._settling():
            self._lead_natural(f"a medium line translates in {seconds:.2f} s")
        else:
            logger.info(
                "AI captions: translation lead %.1f s; %.1f s from the next tune, seek or play "
                "(a medium line translates in %.2f s)",
                before,
                measured,
                seconds,
            )

    def _on_translate_late(self, run: int, lead: float) -> None:
        """A line of the run that had the lead (`lead`) came late for its translation: a second
        more. One that had less (a raise the captions process isn't given yet) says nothing."""
        if run != self._run or not self._enabled or not self._translation():
            return
        if lead < self._translate_lead.value - 1e-6:
            return
        if self._translate_lead.late():
            self._lead_changed("a translation came late", whole=True)

    def _seed_lead(self) -> None:
        """2.13.1: the lead from the medium line's time an earlier run saved for the threads
        the translator runs on here (until this run times its own)."""
        from services.captions import tier
        from services.captions.streaming import translate_times

        saved = translate_times(self._config_get(_TRANSLATE_T, {}))
        if not saved:
            return
        try:
            threads = tier.translator_threads()
        except Exception as error:
            logger.debug("AI captions: no translator threads: %s", error)
            return
        seconds = saved.get(str(threads))
        if seconds is not None:
            self._translate_lead.seed(seconds)

    def _settling(self) -> bool:
        """The live picture waits for its distance (not for a raise of the lead): it plays at
        none yet, and a lower one ends that wait sooner."""
        return self._waiting() and not self._lead_waits

    def _lead_natural(self, why: str) -> None:
        """A natural point: the measured lead, when it is lower than the one held."""
        if self._translate_lead.natural():
            self._lead_changed(why)

    def _lead_changed(self, why: str, *, whole: bool = False) -> None:
        """The lead changed (`why`, logged): the picture's distance follows (raised `whole`: it
        waits once for all of it), and the captions process, at once when lowered, else once
        the picture has the distance (`_follow_lead`)."""
        lead, sent = self._translate_lead.value, self._lead_sent
        logger.info("AI captions: translation lead %.1f s (%s)", lead, why)
        live = self._floored
        if live is not None and self._translation():
            if whole and sent is not None and lead > sent:
                self._lead_waits = True
                self._lead_raised, self._lead_retried = self._clock(), False
                live.set_caption_floor(self._picture_lead(), shift=False, whole=True)
            else:
                live.set_caption_floor(self._picture_lead(), shift=False)
        self._follow_lead()

    def _follow_lead(self) -> None:
        """The captions process is given the lead: lowered, at once; raised, once the picture
        has that distance (the speech side would lose the time otherwise)."""
        if not (self._enabled and self._ready and self._process.running()):
            return
        if not self._translation():
            return
        want, sent = self._translate_lead.value, self._lead_sent
        if sent is not None and abs(want - sent) < 1e-6:
            self._lead_waits = False  # (a raise taken back at a natural point: its wait goes)
            self._lead_raised, self._lead_retried = None, False
            return
        if sent is not None and want > sent and not self._has_distance(want):
            if not self._lead_overdue(want):
                return
        self._process.send("translate_lead", want)
        self._lead_sent = want
        self._lead_waits = False
        self._lead_raised, self._lead_retried = None, False

    def _lead_overdue(self, lead: float) -> bool:
        """A raise to `lead` the picture is short of (not waiting): after _LEAD_PENDING_S it
        waits for the whole of it once more (LiveSession.reach_caption_floor); short again as
        long after, True: the captions process is given it anyway."""
        if self._waiting():
            return False  # (it waits for it)
        now = self._clock()
        if self._lead_raised is None:
            self._lead_raised = now
        if now - self._lead_raised < _LEAD_PENDING_S:
            return False
        self._lead_raised = now
        reach = getattr(self._floored, "reach_caption_floor", None)
        if not self._lead_retried and callable(reach):
            self._lead_retried = True
            self._lead_waits = True
            logger.info("AI captions: short of the translation lead %.1f s: waited for", lead)
            reach()
            return False
        logger.info("AI captions: translation lead %.1f s given, the picture short of it", lead)
        return True

    def _has_distance(self, lead: float) -> bool:
        """The picture is the model's distance and `lead` behind what the captions read: a live
        one by its mean lag behind live (LiveSession.caption_lag; else the sound read), a
        film's by how far its sound is read past it."""
        lag: Optional[float] = None
        if self._is_live():
            base = self._model_lead()
            caption_lag = getattr(self._live(), "caption_lag", None)
            lag = caption_lag() if callable(caption_lag) else None
        else:
            base = FILM_AHEAD_S
        if lag is None and self._newest is not None:
            lag = float(self._newest) - self._position()
        return lag is not None and lag >= base + lead - _LEAD_REACHED_S

    def _viewer_paused(self) -> bool:
        """The viewer paused the large picture (its player's state; a caption wait is no pause:
        PlaybackSession.hold says buffering)."""
        state = getattr(self._session(), "state", None)
        try:
            value = state() if callable(state) else None
        except Exception:
            return False
        return str(getattr(value, "value", value)) == "paused"

    def _here(self, name: str) -> bool:
        """The model is installed, looked at once until a download or Settings' Delete changes
        it: the panel and the phones ask often."""
        from services.captions import models

        known = self._disk.get(name)
        if known is None:
            try:
                known = models.installed(name)
            except models.Unsupported:
                known = False
            self._disk[name] = known
        return known

    def shutdown(self) -> None:
        """QiTV closes: no model left running, no download going on."""
        self._timer.stop()
        self._restart.stop()
        self._cancel_download()
        self._process.stop()
        self._process.wait(4500)  # its quit, else the supervisor's kill (3 s + 1 s)

    def _cancel_download(self) -> None:
        download, self._download = self._download, None
        self._start_after_leaving = False
        if download is not None and not self._enabled:
            self._show("")  # its progress goes with it (on, the captions show: they stay)
        if download is not None and download is not self._leaving_download:
            download.cancel()
            self._leaving_download = download

    def _show_download(self) -> None:
        """The download's progress where the captions will be ("Downloading 12%", then
        "Preparing…"): answered, the question went, and nothing else said they were coming.
        Automatic's step down downloads while the captions show: only the row says it."""
        if self._download is not None and not self._enabled:
            self._show(self.status_text())

    def release(self, then: Any) -> None:
        """Settings deletes the files: captions off, the download cancelled, and `then()`
        once no process or download holds them (Windows keeps open files)."""
        self._disable()

        def done() -> None:
            leaving = self._leaving_download
            if self._process.busy() or (leaving is not None and leaving.running()):
                QTimer.singleShot(200, done)
                return
            then()
            self._disk.clear()  # the files went
            self._offered.clear()  # specialists, extras and Hub updates may be asked again
            self._hub_asked = False  # hub.json went too: look up the latest commit again
            self._config_set(_LANGUAGE_MODELS_OK, False)  # the first question again, sizes and all
            self._stepped_down = False  # Automatic by this computer's speed again
            self.changed.emit()

        done()

    # ---- on and off --------------------------------------------------------------------
    def _on_answer(self, yes: bool) -> None:
        if not self._asking:
            return
        self._asking = self._asking_step = False
        if not yes:
            from services.captions.models import TRANSLATION_KEY

            if self._fetching == TRANSLATION_KEY:
                # 2.10: not now: not translated (2.11.2: the language it was asked for)
                self._set_rule("", self._translation_for)
            self.changed.emit()  # the question is gone (a phone's closes too)
            self._offer_translation()  # 2.10: one picked while this one was up
            return
        self._start_download()

    def _start_download(self) -> None:
        self._percent = 0
        self._unpacking = False
        self._unpack_percent = None
        leaving = self._leaving_download
        if leaving is not None and leaving.running():
            # A cancelled one still ends its current request: this one starts after it (two
            # would write the same file).
            self._download = leaving
            self._start_after_leaving = True
            self._show_download()
            self.changed.emit()
            return
        self._begin_download()

    def _begin_download(self) -> None:
        from services.captions.download import CaptionsDownload

        self._disk.clear()  # what is here changes from now on
        download = CaptionsDownload(self)
        # Each download's signals are its own: a cancelled one's late answer changes nothing.
        download.progress.connect(
            lambda done, total: self._on_download_progress(download, done, total)
        )
        download.preparing.connect(lambda: self._on_download_preparing(download))
        download.unpack_progress.connect(
            lambda pct: self._on_download_unpack_progress(download, pct)
        )
        download.finished.connect(lambda: self._on_downloaded(download))
        download.failed.connect(lambda reason: self._on_download_failed(download, reason))
        self._download = download
        self._leaving_download = None
        self._start_after_leaving = False
        download.start(self._fetching)
        self._show_download()
        self.changed.emit()

    def _on_download_progress(self, download: Any, done: Any, total: Any) -> None:
        if download is not self._download:
            return
        percent = int(100 * done / total) if total > 0 else 0
        if percent != self._percent:
            self._percent = percent
            self._show_download()
            self.changed.emit()

    def _on_download_preparing(self, download: Any) -> None:
        if download is not self._download:
            return
        self._percent = 100
        self._unpacking = True
        self._unpack_percent = None
        self._show_download()
        self.changed.emit()

    def _on_download_unpack_progress(self, download: Any, percent: int) -> None:
        if download is not self._download:
            return
        if percent != self._unpack_percent:
            self._unpack_percent = percent
            self._show_download()
            self.changed.emit()

    def _on_downloaded(self, download: Any) -> None:
        if self._left(download):
            return
        self._disk.clear()
        self._unpacking = False
        self._unpack_percent = None
        self._download = None
        from services.captions.models import EXTRAS, SPECIALISTS, TRANSLATION_KEY, UPDATES

        if self._fetching == TRANSLATION_KEY:  # 2.10: translated from now on
            self._follow_translation("")
            self._offer_specialist()  # one wanted while this one downloaded (every phone hears)
            self.changed.emit()
            return
        if self._fetching in (*EXTRAS.values(), *UPDATES.values()):
            self._extra_arrived()  # 2.13.2: a new graph; 2.16: newer Turkish files
            return
        if self._fetching in SPECIALISTS:  # 2.9.6: a language's own model is here
            if self._enabled:
                self._reload()
            else:
                self._show("")
                self._enable(self._speech_tier_for_load())
            return
        if self._enabled:
            if (
                self.model() == "auto"
                and self._fetching == "small"
                and self._tier == "large"
                and self._here("large")
            ):
                self._switch(self._fetching)
            elif self._active_key() == "qwen" and self._fetching == self._choose_tier():
                self._tier = self._fetching
                self._reload()
            else:
                self.changed.emit()  # the viewer chose a model meanwhile: theirs stays
            return
        self._show("")
        self._enable(self._fetching)

    def _on_download_failed(self, download: Any, reason: str) -> None:
        if self._left(download):
            return
        self._disk.clear()
        self._download = None
        self._unpacking = False
        self._unpack_percent = None
        if not self._enabled:  # else the captions show on (a step down's download failed)
            self._show("")
        from services.captions.download import CANCELLED
        from services.captions.models import TRANSLATION_KEY

        if self._extra_failed(reason):  # 2.12.1: only the Turkish model's LM didn't come
            return
        if reason != CANCELLED:
            self._toast(reason, "error")  # already the whole sentence ("Download failed: …")
            if self._fetching == TRANSLATION_KEY:
                # 2.10: not translated (a pick asks again); 2.11.2: the language it was for
                self._set_rule("", self._translation_for)
            self._offer_faster()
        self.changed.emit()

    # ---- 2.16: our own models' newest files (services.captions.hub) --------------------------
    def _ask_hub(self) -> None:
        """Captions are on: our models' repositories are looked up on the Hub (once while QiTV
        runs, at most once a day), on a thread of its own."""
        if self._hub_asked:
            return
        self._hub_asked = True
        import threading

        from services.captions import hub

        def ask() -> None:
            changed = False
            try:
                if hub.due():
                    changed = hub.check()
            except Exception as error:  # (the models read what they have)
                logger.warning(
                    "AI captions: the models' newest files were not looked up: %s", error
                )
            try:
                self._hub_checked.emit(changed)  # (a signal: the GUI thread hears it)
            except RuntimeError:
                pass  # QiTV closed meanwhile

        threading.Thread(target=ask, name="qitv-captions-hub", daemon=True).start()

    def _on_hub_checked(self, changed: bool) -> None:
        """A model's files on the Hub changed: what is here is looked at again, and a model in
        use that has older ones gets the new ones unasked (`_fetch_extra`); one not here yet
        downloads them in place of its pins."""
        if not changed:
            return
        self._disk.clear()
        if self._enabled:
            self._offer_specialist()
        self.changed.emit()

    # ---- 2.12.1: what a language's model brings beside it -----------------------------------
    def _fetch_extra(self, key: str) -> None:
        """The model of `key` is here; what came with its download since (models.UPDATES: the
        translation model's new graph, for one with the old; 2.16: the Hub's newer files of the
        Turkish model) comes unasked, once while QiTV runs, when nothing else asks or downloads
        (else at the next start). The model writes meanwhile."""
        from services.captions import models

        for extra in (models.EXTRAS.get(key), models.UPDATES.get(key)):
            if extra is None or extra in self._offered or self._here(extra):
                continue
            if self._asking or self._download is not None:
                return
            self._offered.add(extra)
            self._fetching = extra
            self._start_download()
            return

    def _extra_arrived(self) -> None:
        """An automatic model update arrived: the model reads it at its next load (nothing
        starts again for it). What was wanted meanwhile (a translation's model, a language's own)
        is asked for, or comes, now."""
        from services.captions import models

        if self._fetching == models.TURKISH_UPDATE_KEY:
            logger.info(
                "AI captions: the Turkish model's newest files are here (from its next load)"
            )
        else:
            logger.info(
                "AI captions: the translation model's new graph is here (from its next load)"
            )
        self._offer_translation()
        self._offer_specialist()
        self.changed.emit()

    def _extra_failed(self, reason: str) -> bool:
        """An automatic update didn't come: only the log says so, it isn't fetched again while
        QiTV runs, and the model reads with what it has. False when more than an update failed."""
        from services.captions import models
        from services.captions.download import CANCELLED

        fetching = self._fetching
        if fetching not in models.UPDATES.values():
            return False
        if reason != CANCELLED:
            logger.warning(
                "AI captions: %s did not download (%s); it reads with what it has",
                (
                    "the Turkish model's newest files"
                    if fetching == models.TURKISH_UPDATE_KEY
                    else "the translation model's new graph"
                ),
                reason,
            )
        self.changed.emit()
        return True

    def _offer_faster(self) -> None:
        """Automatic's 1.7B didn't download (2.9.1: it comes from a community export, which can
        go): the 0.6B instead, its question first, as QiTV's own (every phone hears it)."""
        if self._fetching != "large" or self.model() != "auto" or self._enabled:
            return
        from services.captions import models

        try:
            missing = models.download_size("small")
        except models.Unsupported:
            return
        if self._card is None:
            return
        self._asking = self._asking_step = True
        self._tier = self._fetching = "small"
        self._question = (
            translate(FALLBACK_QUESTION, size=size_text(missing)),
            translate(DOWNLOAD),
            translate(NOT_NOW),
        )
        self._card.ask(*self._question)

    def _left(self, download: Any) -> bool:
        """A cancelled download ended: nothing of it shows, and one asked for meanwhile
        starts now. True when `download` is not the current one."""
        if download is self._leaving_download:
            self._leaving_download = None
            self._disk.clear()  # what it left (a ".part", an archive not unpacked)
            if self._start_after_leaving:
                self._begin_download()
            return True
        return download is not self._download

    def _enable(self, tier: str) -> None:
        self._tier = tier
        self._enabled = True
        self._ask_hub()
        self._starting = time.monotonic()  # "Starting captions…" till their first words
        self._forget_cues()
        self._resolve_language()
        self._seed_lead()  # 2.13.1: from the last run's timed line, till this one's own
        self._lead_natural("captions on")  # (the picture waits for its distance)
        self._hold_floor()
        self._route_film()  # a provider's film: through the film relay while the model loads
        if not self._process.running():
            self._load_model()
        elif self._ready:
            self._start_run()
        self._timer.start()
        self.changed.emit()

    def _load_model(self) -> None:
        """The captions process, loading the model of `_tier` (then `_on_ready`)."""
        from services.captions import models
        from services.captions.tier import model_threads

        paths = models.model_paths(self._tier)
        runtime = models.runtime_dir()
        translation = self._translation()
        lead = self._translate_lead.value
        if self._lead_sent is not None:
            lead = min(lead, self._lead_sent)  # (a raise it isn't given yet stays so)
        self._lead_sent = lead
        self._loading, self._ready = True, False
        active = self._active_key()
        has_qwen = bool(self._tier and self._here(self._tier))
        self._process.start(
            {
                "runtime": str(runtime) if runtime is not None else None,
                "model": (
                    {
                        "conv_frontend": str(paths.conv_frontend),
                        "encoder": str(paths.encoder),
                        "decoder": str(paths.decoder),
                        "tokenizer": str(paths.tokenizer),
                    }
                    if has_qwen
                    else None
                ),
                "active": active,
                "lazy_qwen": active != "qwen",
                "vad": str(paths.vad),
                # the specialists that are here (2.9.6: each comes once its language is wanted)
                "turkish": self._folder("turkish", paths.turkish),  # our Turkish Parakeet TDT
                # 2.16: its ONNX files as read (the Hub's newer ones once all came)
                "turkish_encoder": self._folder("turkish", paths.turkish_encoder),
                "turkish_decoder": self._folder("turkish", paths.turkish_decoder),
                "turkish_joiner": self._folder("turkish", paths.turkish_joiner),
                "european": self._folder("european", paths.european),  # 2.9.3: Parakeet
                "cohere": self._folder("cohere", paths.cohere),  # 2.9.3: Cohere Transcribe
                # 2.10: the language they are translated into, and its model once it is here
                "translate_to": translation or None,
                "translation": self._translation_folder() if translation else None,
                "slow_to_translate": self._slow_to_translate(),  # 2.10 (an older child ignores it)
                # 2.13.1: the translation's lead: the one held, or the one it had while a raise
                # waits for the picture's distance
                "translate_lead": lead,
                "threads": model_threads(),
            },
            detailed_log=bool(self._config_get("detailed_log", False)),
        )

    def _slow_to_translate(self) -> bool:
        """This computer is slow to translate (tier.slow_to_translate, by the score already
        known; unknown counts as not slow): the child reads Turkish plainly while translating."""
        from services.captions import tier

        score = tier.known_score()
        return score is not None and tier.slow_to_translate(score)

    # ---- Automatic steps down (2.9: the owner's call) -------------------------------------
    def _behind(self) -> bool:
        """The model has been slow and late for `_SLOW_FOR_S`: it can't keep up."""
        since = self._slow_since
        return since is not None and time.monotonic() - since >= _SLOW_FOR_S

    def _steps_down(self) -> bool:
        """Automatic's 1.7B can't keep up, and nothing has been tried for it yet."""
        return (
            not self._step_tried
            and self._qwen_writes
            and self._behind()
            and self._ready
            and self._tier == "large"
            and self._download is None
            and not self._asking
            and self.model() == "auto"
        )

    def _step_down(self) -> None:
        """The 0.6B instead, from now on while QiTV runs; its download's question first, once,
        when it isn't here ("Not now": the 1.7B goes on, "Can't keep up")."""
        self._step_tried = True
        if self._here("small"):
            self._switch("small")
            return
        from services.captions import models

        try:
            missing = models.download_size("small")
        except models.Unsupported:
            return
        self._fetching = "small"
        if missing == 0:  # all here already, only to be checked and unpacked
            self._start_download()
            return
        if self._card is None:
            return
        self._asking = self._asking_step = True
        self._question = (
            translate(STEP_DOWN_QUESTION, size=size_text(missing)),
            translate(DOWNLOAD),
            translate(NOT_NOW),
        )
        self._card.ask(*self._question)
        self.changed.emit()  # the phones ask too (asked_unprompted)

    def _folder(self, key: str, folder: Any) -> Optional[str]:
        return str(folder) if self._here(key) else None

    def _offer_specialist(self) -> None:
        """2.9.6: the run's language is written best by a model that isn't here: asked for
        once while QiTV runs, on the TV and every phone (Qwen writes the language meanwhile,
        where it knows it). 2.16: one that is here gets its newer Hub files unasked. 2.18: if
        the viewer switches from a specialist-only install to Auto or a Qwen language, offer
        Qwen."""
        from services.captions import models
        from services.captions.languages import own_name, specialist_for

        key = specialist_for(self._language[0])
        if not self._enabled:
            return
        if key is None:
            self._offer_qwen()
            return
        if self._here(key):
            self._fetch_extra(key)
            return
        if key in self._offered:
            return
        if self._asking or self._download is not None or self._card is None:
            return
        try:
            missing = models.download_size(key)
        except models.Unsupported:
            return
        self._offered.add(key)
        self._fetching = key
        if missing == 0:
            # here already (only to be checked and unpacked): finishes while captions run
            self._start_download()
            return
        self._asking = self._asking_step = True  # QiTV's own question: every phone hears it
        self._question = (
            translate(
                SPECIALIST_QUESTION, language=own_name(self._language[0]), size=size_text(missing)
            ),
            translate(DOWNLOAD),
            translate(NOT_NOW),
        )
        self._card.ask(*self._question)

    def _offer_qwen(self) -> None:
        """2.18: on a specialist-only install without Qwen, switching to Auto or a language
        without a specialist asks once to download the Qwen tier."""
        from services.captions import models
        from services.captions.languages import own_name

        if self._here("small") or self._here("large"):
            return
        if self._asking or self._download is not None or self._card is None:
            return
        if self._speed_unknown():
            self._warm_tier()
            return
        tier = self._choose_tier()
        if tier in self._offered:
            return
        try:
            missing = models.download_size(tier)
        except models.Unsupported:
            return
        self._offered.add(tier)
        self._fetching = tier
        if missing == 0:
            self._start_download()
            return
        self._asking = self._asking_step = True
        if self._language[0]:
            question = translate(
                SPECIALIST_QUESTION, language=own_name(self._language[0]), size=size_text(missing)
            )
        else:
            question = translate(
                DOWNLOAD_QUESTION,
                size=size_text(missing),
                total=size_text(models.full_size(tier)),
            )
        self._question = (question, translate(DOWNLOAD), translate(NOT_NOW))
        self._card.ask(*self._question)

    def _reload(self) -> None:
        """The captions process again, with the models that are here now: what it wrote stays,
        and it reads on from the picture once loaded (`_on_ready`)."""
        logger.info("AI captions: %s's model is here; loading it", self._fetching)
        self._process.stop()
        self._slow_since = None
        self._newest = self._written = None
        self._load_model()
        self.changed.emit()

    def _switch(self, tier: str, stepped: bool = True) -> None:
        """Captions on with `tier` instead, at once: the captions written so far stay (the
        timeline is the same), the picture stays where it is, and the new model reads on
        from it once loaded (`_on_ready`). `stepped`: Automatic's step down (kept while QiTV
        runs, and said); else translation turned on (2.10, R25: nothing said, nothing kept)."""
        if stepped:
            logger.info("AI captions: the %s model can't keep up, the %s instead", self._tier, tier)
            self._stepped_down = True
        else:
            logger.info("AI captions: translated: the %s model instead of the %s", tier, self._tier)
        self._process.stop()
        self._tier = tier
        self._slow_since = None
        self._newest = self._written = None
        self._load_model()
        if stepped:
            self._toast(translate(STEPPED_DOWN))
        self.changed.emit()

    def _disable(self) -> None:
        self._cancel_download()
        if self._asking_step:  # Automatic's question goes with them
            self._asking = self._asking_step = False
            if self._card is not None:
                self._card.withdraw()
        self._enabled = False
        self._timer.stop()
        self._restart.stop()
        self._process.stop()  # the model's memory back (a GB or two)
        self._loading = self._ready = False
        self._starting = None
        self._session_key = ""
        self._newest = self._written = None
        self._forget_run()
        self._run_began = None
        self._routed = ""  # a film relay stays until its title ends; on again, asked again
        self._lead_sent, self._lead_waits = None, False  # (the next process is given it whole)
        self._lead_raised, self._lead_retried = None, False
        self._drop_floor()
        self._show("")
        self.changed.emit()
        self.soundRead.emit()  # (no run reads a film now: the visualizer reads it)

    # ---- the process ---------------------------------------------------------------------
    def _on_ready(self) -> None:
        self._loading, self._ready = False, True
        if self._starting is not None:
            self._starting = time.monotonic()  # START_WAIT_S counts from here
        if self._enabled:
            self._start_run()
        self.changed.emit()

    def _on_failed(self, reason: str) -> None:
        was = self._enabled
        logger.warning("AI captions stopped: %s", reason)
        self._loading = self._ready = False
        self._starting = None
        if reason != "gone":
            self._process.stop()  # it did not load: no child left without a model
        if was:
            self._enabled = False
            self._cancel_download()  # a step down's: captions off, nothing comes on by itself
            if self._asking_step:
                self._asking = self._asking_step = False
                if self._card is not None:
                    self._card.withdraw()
            self._routed = ""
            self._timer.stop()
            self._drop_floor()
            self._show("")
            self._toast(translate(COULDNT_START), "error")
        self.changed.emit()

    def _start_run(self) -> None:
        """A run on what plays now, from where its picture is. Another channel or a new session
        than the one the lines written are of (`_session_key`): those go first, with what the
        last run left for the next; it lands at its distance, in its own language, translated
        as its rule says. Whoever starts it (2.17.9, the owner: "i changed channel it was still
        outputting the old subs to new channel", "and mixing subs from other channel"): a
        closed stream's restart (`_on_ended`) found the new channel's session before a tick
        did and read it as the old one's, whose lines showed again on its timeline, the new
        ones joined to them; a model that finished loading after a tune did the same."""
        self._restart.stop()  # this is the start a pending restart was for
        self._read_out = self._read_whole = False  # (a part's run that ended: this one reads)
        if not self._enabled or not self._ready:
            return
        if self._source() in (None, self._session_key):
            self._begin_run()
            return
        self._forget_cues()  # another channel or a new session: its own captions
        self._forget_run()  # ... read from its own picture, its speed judged anew
        self._deaf_runs = 0
        self._last = None  # (its picture's place is no seek from the last one's)
        self._lead_natural("a tune")  # 2.13.1: it lands at its distance
        before = self._translation()
        self._resolve_language()  # its own language too
        self._begin_run()
        self._retranslate(before)  # 2.11.2: its language's translation (the panel says it)

    def _begin_run(self) -> None:
        """The run itself (`_start_run`): the captions process reads from the segment before
        the picture's, or past a jump the last run stopped at."""
        if not self._is_live():
            self._start_film()
            return
        live = self._live()
        after, self._resync_at = self._resync_at, None
        read_on, self._read_on = self._read_on, False
        source = None
        if live is not None:
            source = live.caption_source(after) if after is not None else live.caption_source()
            if source is None and after is not None and self._resync_tries >= RESYNC_TRIES:
                logger.info("AI captions: past the jump is not there: read from the picture")
                after, source = None, live.caption_source()
        if source is None:
            if after is not None:  # the segment after the jump is not there yet
                self._resync_at, self._read_on = after, read_on
                self._resync_tries += 1
                self._restart.start()
                return
            self._session_key = ""
            self.changed.emit()
            return
        self._resync_tries = 0
        url, _seq, start = source
        self._run += 1
        self._run_began = time.monotonic()
        self._run_channel = self._heard_key()
        self._run_start = start
        self._run_track = self._audio_track()
        before = self._translation()
        self._resolve_language()  # the language of the track it reads, as it begins
        self._session_key = url.rsplit("/side/", 1)[0]
        self._newest = self._written = None
        self._process.send(
            "start",
            self._run,
            url,
            start,
            self._run_track,
            self._language[0],
            self._guessed,
            read_on,
        )
        self._process.send("viewer", self._position())
        # 2.11.2: that language's translation; 2.10: its model's question when it isn't here
        # (any more), before a language's own speech model's
        self._retranslate(before)
        self._offer_specialist()

    def _start_film(self) -> None:
        film = self._film()
        if film is None or not self._film_placed():
            self._session_key = ""  # the tick starts it once the film plays where it should
            self.changed.emit()
            return
        location, options = film
        start = self._position() + self._film_ahead()
        self._run += 1
        self._run_channel = self._heard_key()
        self._run_start = start
        self._run_track = self._audio_track()
        before = self._translation()
        self._resolve_language()  # the language of the track it reads, as it begins
        self._session_key = location
        self._newest = self._written = None
        if self._levels_wanted:  # (a process started anew has them off)
            self._process.send("levels", True)
        self._process.send(
            "film", self._run, location, start, self._run_track, self._language[0], options
        )
        self._process.send("viewer", self._position())
        self.soundRead.emit()  # the visualizer reads no further than where this run reads from
        # 2.11.2: that language's translation (turned on: read again from further ahead)
        self._retranslate(before)
        if self._language[0] == "Turkish" and self._own_file(self._target()) is not None:
            # 2.11.1 (ruling M1): a file of the viewer's that starts in Turkish (its track's,
            # or heard on it before) asks for our Turkish model as a channel's run does; one
            # asked while another question showed comes now. A provider's film as before.
            self._offer_specialist()

    def _on_caption(
        self,
        run: int,
        start: float,
        end: float,
        text: str,
        parts: Any = (),
        original: str = "",
    ) -> None:
        """A line written. A line of more than one part (`parts`: (text, start, end) each, its
        sentences and the stretches between long pauses) shows its parts as each is said, by
        their times (`_page_at`). A translated one (`original`: the line as heard; its parts
        are the original's) shows its translation as a line of one part did before, and keeps
        the original, timed by its parts, for a Stage (`_lines_of`)."""
        if run != self._run or not self._enabled:
            return
        said = [tuple(part) for part in parts] or [(original or text, start, end)]
        heard = " ".join(str(part[0]) for part in said)
        heard_timing = [(_words(str(part[0])), float(part[1]), float(part[2])) for part in said]
        if original:
            timing = [(_words(text), start, end)]
        else:
            text, timing = heard, heard_timing
        i = bisect.bisect_left(self._cues, (start, end, text))
        if i < len(self._cues) and self._cues[i][0] == start:
            self._cues[i] = (start, end, text)  # read again over a stretch: the newer words
        elif i > 0 and self._cues[i - 1][0] < start and self._cues[i - 1][1] == end:
            return  # read again: it is the end of the line before, joined to it
        else:
            self._cues.insert(i, (start, end, text))
        self._timing[start] = timing
        if original:
            self._originals[start] = (heard, heard_timing)
        else:
            self._originals.pop(start, None)
        if (
            i > 0
            and self._shows(i - 1) > self._position()
            and self._joins(self._cues[i - 1], self._cues[i])
        ):
            before = self._cues[i - 1]
            self._cues[i - 1] = (before[0], end, f"{before[2]} {text}")
            del self._cues[i]
            known = self._timing.pop(before[0], [(_words(before[2]), before[0], before[1])])
            self._timing[before[0]] = known + self._timing.pop(start, timing)
            first = self._originals.pop(before[0], None)
            second = self._originals.pop(start, None)
            if first is not None or second is not None:
                first = first or (before[2], known)
                second = second or (text, timing)
                self._originals[before[0]] = (f"{first[0]} {second[0]}", first[1] + second[1])

    def _joins(self, before: tuple[float, float, str], line: tuple[float, float, str]) -> bool:
        """Whether `line` is the end of `before`, on its own (2.9.5, JOIN_GAP_S)."""
        start, end, text = line
        if not 0.0 <= start - before[1] <= JOIN_GAP_S or end - start > JOIN_LONGEST_S:
            return False
        together = f"{before[2]} {text}"
        overlay = next((o for o in self._overlays if hasattr(o, "pages")), None)
        if overlay is None:
            return len(together) <= JOIN_CHARS
        return len(overlay.pages(together)) <= max(1, len(overlay.pages(before[2])))

    def _on_progress(
        self,
        run: int,
        newest: float,
        rtf: float,
        written: Optional[float] = None,
        qwen_writes: bool = True,
    ) -> None:
        if run != self._run:
            return
        self._newest, self._rtf = newest, rtf
        if float(newest) > self._run_start + 0.5:
            self._deaf_runs = 0  # it hears
        self._qwen_writes = qwen_writes  # 2.9.6: only then does a step down help
        self._written = newest if written is None else written
        self._started()
        # Late, and for the model: a short line ("Yes.") costs the model a fixed while, so a
        # dialogue's speed reads slow while the silences between its lines keep the captions
        # ahead of the picture (2.9: 1.06 while a film's were 3-60 s ahead, all in time). A
        # model with sound waiting for it can't keep up whatever its speed reads (2.9.1, the
        # owner: the 1.7B at about 0.85 on live wrote each line after its words, none showed,
        # and nothing stepped down; a pause let it get ahead). Only being in time again ends
        # it: a dip of the speed doesn't.
        lead = self._lead()
        backlog = float(newest) - float(self._written)
        slow = rtf >= _SLOW_RTF or backlog > _BACKLOG_S
        if lead is not None and lead < LATE_LEAD_S and slow:
            if self._slow_since is None:
                self._slow_since = time.monotonic()
        elif lead is None or lead >= LATE_LEAD_S:
            self._slow_since = None

    def _on_detected(self, run: int, language: str) -> None:
        """No language was given and the pieces agreed on one: kept for the channel (the file:
        `_heard_key`) while QiTV runs (the next run there starts with it), and the panel says
        it. 2.11.2: translated as the viewer's rule for it says (a programme's language
        changing: the new one's). One that comes after a zap is kept for its channel only: the
        language heard now, and its translation, are the new channel's."""
        if run != self._run:
            return
        key = self._run_channel  # the run's channel, not the one a zap just tuned
        if key:
            self._detected[key] = language
        if self._language[1] == FROM_MODEL and key == self._heard_key():
            before = self._translation()
            self._language = (language, FROM_MODEL)
            self._retranslate(before)  # (the panel says it)
        self._offer_specialist()

    def _on_resync(self, run: int, newest: float) -> None:
        """The stream's stamps jumped (a provider's restart): read again from the segment
        after the jump, not from the picture's (before it: the same jump again)."""
        if run == self._run and self._enabled:
            self._resync_at = max(float(newest), self._run_start + RESYNC_STEP_S)
            self._read_on = True  # once read again, it reads on past the next steps
            self._restart.start()

    def _forget_run(self) -> None:
        """What a run left for the next (where past a jump to read, how slow it was) let go: a
        new session's, or a run that heard nothing."""
        self._resync_at, self._resync_tries, self._read_on = None, 0, False
        self._slow_since = None

    def _deaf(self) -> bool:
        """The live run has placed no sound NO_SOUND_S after it began (the picture playing)."""
        began = self._run_began
        if began is None or self._deaf_runs >= 2 or not self._is_live() or self._waiting():
            return False
        if self._newest is not None and float(self._newest) > self._run_start + 0.5:
            return False
        return time.monotonic() - began >= NO_SOUND_S

    def _on_ended(self, run: int, reason: str) -> None:
        if run != self._run or not self._enabled:
            return
        if self._in_part():
            # 2.15: a server part's stream ends at what its helper fetched, ahead of the picture:
            # the run's words still come (it is not started again and again over the same
            # stretch: each new run stops the last before it writes). Ended cleanly once the
            # part's input is over, it read the part to its end (a short tail at once, before
            # any progress): the next part or the buffer, another session, starts the next run
            # (`_tick`). Ended short of that ahead of the picture (a read timed out at what the
            # helper had), it reads on from the picture once the picture gets there.
            whole = reason == "ended" and self._part_ended()
            ahead = self._newest is not None and self._newest > self._position() + _PART_END_S
            if whole or ahead:
                self._read_out, self._read_whole = True, whole
                return
        self._restart.start()  # the reader fell behind or lost the stream: again, once

    def _in_part(self) -> bool:
        """The live picture plays a server part (LiveSession.in_server_part)."""
        live = self._live() if self._is_live() else None
        inside = getattr(live, "in_server_part", None)
        return bool(inside()) if callable(inside) else False

    def _part_ended(self) -> bool:
        """2.15: the server part the picture plays has all its input (LiveSession.caption_end)."""
        live = self._live() if self._is_live() else None
        end = getattr(live, "caption_end", None)
        return callable(end) and end() is not None

    def _read_on_in_part(self) -> bool:
        """2.15: the picture reached what a run read of a server part before its stream ended
        short of the part's end (`_on_ended`): read on from the picture."""
        if not self._read_out or self._read_whole or self._newest is None:
            return False
        return self._position() >= float(self._newest) - _PART_END_S

    # ---- every tick: the picture's place --------------------------------------------------
    def _tick(self) -> None:
        if not self._enabled:
            return
        self._started()  # (no progress from a run that did not start: START_WAIT_S anyway)
        paused = self._viewer_paused()
        if paused != self._paused:
            self._paused = paused
            if not paused:
                self._lead_natural("play after a pause")  # 2.13.1: a natural point
        self._follow_lead()  # 2.13.1: a raise, once the picture has its distance
        self._follow_writer()  # 2.17.6: nearer to live while the Turkish model writes
        if self._steps_down():
            self._step_down()
        if self._is_live() and self._live() is not self._floored:
            self._hold_floor()  # a swap or the multiview's focus: the large picture's own
        key = self._source()
        if key is None:
            self._route_film()  # a provider's film started without one (once per title)
            self._show("")
            return
        if not self._is_live() and not self._film_placed():
            self._show("")
            return  # a film opens (again) or goes to where it resumes: read from there after
        if self._ready and key != self._session_key:
            self._start_run()  # another channel or a new session: its own captions
            return
        if self._ready and self._track_changed():
            self._hear_track()
            return
        if self._ready and self._deaf():
            logger.info(
                "AI captions: run %d heard nothing in %.0f s: read again from the picture",
                self._run,
                NO_SOUND_S,
            )
            self._forget_run()
            self._deaf_runs += 1
            self._start_run()
            return
        if self._ready and self._read_on_in_part():
            self._start_run()  # 2.15: the picture reached where a part's read stopped short
            return
        waiting = self._waiting()
        if waiting != self._was_waiting:
            self._was_waiting = waiting
            self.changed.emit()  # the row reads "Starting captions…", then as before
        if waiting:
            self._last = None  # the picture stands still on purpose: no seek, no caption
            if self._lead_waits:  # 2.13.1: a second for the translator: the captions stay
                self._show(*self._showing(self._position()))
            else:
                self._show(translate(STARTING))
            return
        position = self._position()
        now = time.monotonic()
        if self._last is not None:
            moved = position - self._last[0]
            elapsed = now - self._last[1]
            if moved < -SEEK_S:
                # back: the lines from there show again, whether read already or anew (2.13.4,
                # bug scan #14: those before the last that went stayed gone)
                self._gone = float("-inf")
            # A jump either way (a pause or 1.03x is none): read again where the picture went,
            # unless the run there has read it already.
            if (moved > elapsed + SEEK_S or moved < -SEEK_S) and self._ready:
                self._last = (position, now)
                self._rate_from = None
                self._lead_natural("a seek")  # 2.13.1: a natural point
                if not self._covered(position):
                    self._start_run()
                return
        self._last = (position, now)
        self._measure_rate(position, now)
        self._process.send("viewer", position)
        self._show(*self._showing(position))
        self._forget(position)

    def _showing(self, position: float) -> tuple[str, Optional[tuple[str, str, str]]]:
        """What shows at `position`: 2.10.1, "Starting captions…" until their first words are
        written (the picture playing), else the caption there and a Stage's lines."""
        if self._starting is not None:
            return translate(STARTING), None
        return self._caption_at(position)

    def _track_changed(self) -> bool:
        """Another audio track plays than the run reads (2.9: the owner switched a film's
        sound to another language, and the captions stayed in the first one's)."""
        track = self._audio_track()
        if track is None:
            return False  # the player is busy (an opening, a seek): looked at again next tick
        # A run begun while the player named none reads the media's default, which may not be
        # the one it plays (2.9, the review: a reopen chooses the viewer's track again): read
        # again with the one it names.
        return track != self._run_track

    def _hear_track(self) -> None:
        """The audio track the viewer chose: read from where the picture is, in its own
        language (the one the model heard was the other track's); what was written from the
        other track goes."""
        logger.info("AI captions: audio track %s, read again", self._audio_track())
        self._detected.pop(self._heard_key(), None)
        self._read_again()  # in the language of the track it reads
        self.changed.emit()  # the panel's language row says the track's

    def _read_again(self) -> None:
        """A new run from where the picture is, in the language resolved now; what was
        written goes."""
        self._forget_cues()
        self._last = None
        self._show("")
        self._start_run()

    def _waiting(self) -> bool:
        """The live picture waits for the captions' distance behind live (LiveSession)."""
        if not self._is_live():
            return False
        live = self._live()
        waiting = getattr(live, "caption_waiting", None)
        return bool(waiting()) if callable(waiting) else False

    def _cue_at(self, position: float) -> str:
        return self._caption_at(position)[0]

    def _caption_at(self, position: float) -> tuple[str, tuple[str, str, str]]:
        """What shows at `position`: the caption's text (its page said by then; "" for none),
        and a Stage's lines (`_lines_of`)."""
        i = bisect.bisect_right(self._cues, (position - FIRST_WORD_S, float("inf"), "")) - 1
        while i >= 0 and self._shows(i) > position:
            i -= 1  # it waits for the one before to be read
        if i < 0:
            return "", NO_LINES
        start, end, text = self._cues[i]
        if start <= self._gone:
            return "", NO_LINES  # it went: a later line that came late can't bring it back
        shows = self._shows(i)
        following = self._shows(i + 1) if i + 1 < len(self._cues) else None
        if following is not None and following - end <= BRIDGE_S:
            until = following  # a short pause: on until the next line
        else:
            until = max(end + HOLD_S * self._scale(), shows + self._reading(text))
            if following is not None:
                until = min(until, following)
        if position >= until:
            self._gone = max(self._gone, start)  # 2.9.6, the real-use review: it came back
            return "", NO_LINES
        if position < shows:
            return "", NO_LINES
        page = self._page_at(i, position, shows)
        return page, self._lines_of(i, position, shows, page)

    def _lines_of(self, i: int, position: float, shows: float, page: str) -> tuple[str, str, str]:
        """A Stage's lines while cue `i` shows `page` (Plan 4): the cue before, as heard, when it
        ended at most PREVIOUS_LINE_S before this one started ("" otherwise, and for none); the
        line said, as heard, its part said by then (by its parts' times, as the captions page
        theirs); and the translation shown ("" when it isn't one)."""
        if not page:
            return NO_LINES
        start, end, _text = self._cues[i]
        recent = i > 0 and self._cues[i - 1][1] >= start - PREVIOUS_LINE_S
        previous = self._heard(i - 1) if recent else ""
        original = self._originals.get(start)
        if original is None:
            return previous, page, ""
        heard, timing = original
        return previous, self._paged(heard, timing, start, end, position, shows), page

    def _heard(self, i: int) -> str:
        """Cue `i` as heard: its original when it was translated."""
        start, _end, text = self._cues[i]
        original = self._originals.get(start)
        return original[0] if original is not None else text

    def _forget_cues(self) -> None:
        self._cues.clear()
        self._timing.clear()
        self._originals.clear()
        self._gone = float("-inf")

    def _shows(self, i: int) -> float:
        """When cue `i` shows: at its first word, or once the one before has been read, by at
        most LAG_S later (2.9.5)."""
        cues = self._cues
        lag = LAG_S * self._scale()  # (as long for the viewer at any rate)
        j = i
        while j > 0 and i - j < _LAG_LOOK:
            before_start, _, before_text = cues[j - 1]
            if before_start + lag + self._reading(before_text) <= cues[j][0]:
                break  # the one before is read before this one's word: it starts on time
            j -= 1
        shows = cues[j][0] + FIRST_WORD_S
        for k in range(j + 1, i + 1):
            earliest = cues[k][0] + FIRST_WORD_S
            shows = max(earliest, min(shows + self._reading(cues[k - 1][2]), earliest + lag))
        return shows

    def _measure_rate(self, position: float, now: float) -> None:
        """The picture's playback rate over the last second or so (a seek or a wait: anew)."""
        if self._rate_from is None:
            self._rate_from = (position, now)
            return
        start, then = self._rate_from
        if now - then < 1.0:
            return
        rate = (position - start) / (now - then)
        if 0.0 <= rate <= 4.0:
            self._rate = 0.5 * self._rate + 0.5 * rate
        self._rate_from = (position, now)

    def _scale(self) -> float:
        """How much longer, in the picture's seconds, a caption stays to be read: the playback
        rate from FAST_FROM on, at most RATE_CAP (1x, or stay-live's gentle steering: as it is)."""
        return 1.0 if self._rate < FAST_FROM else min(self._rate, RATE_CAP)

    def _reading(self, text: str) -> float:
        return max(MIN_SHOW_S, len(text) / READ_CPS) * self._scale()

    def _page_at(self, i: int, position: float, shows: float) -> str:
        """Cue `i`, shown since `shows`, at `position`: the whole of it, or the part of it said
        by then when it doesn't fit two lines (2.9.1, the owner: a long one ended in "…"). Its
        parts end at sentences' ends first (the overlay's `pages`), and each shows when its first
        words are said, as the line's parts' times tell (2026-11-08, the owner: "after the dot
        we can split and show the other part later"), on screen for the one before's reading
        time (by at most LAG_S past its words) and PAGE_S at least; with no times, each for its
        share of the words by its letters. The last one is held."""
        start, end, text = self._cues[i]
        return self._paged(text, self._timing.get(start, []), start, end, position, shows)

    def _paged(
        self,
        text: str,
        timing: list[tuple[int, float, float]],
        start: float,
        end: float,
        position: float,
        shows: float,
    ) -> str:
        """`text` of a cue of [start, end), its words' times `timing`, as `_page_at` shows it
        (a translated cue's original too: `_lines_of`)."""
        overlay = next((o for o in self._overlays if hasattr(o, "pages")), None)
        pages = overlay.pages(text) if overlay is not None else [text]
        if len(pages) <= 1:
            return text
        if sum(n for n, _a, _b in timing) != sum(_words(page) for page in pages):
            return self._share_at(pages, position - shows, end - start - FIRST_WORD_S)
        on, said = shows, 0
        for k, page in enumerate(pages):
            if k:
                spoken = _word_time(timing, said)
                read = min(on + self._reading(pages[k - 1]), spoken + LAG_S * self._scale())
                on = max(spoken, on + PAGE_S * self._scale(), read)
            if position < on:
                return pages[k - 1] if k else page
            said += _words(page)
        return pages[-1]

    @staticmethod
    def _share_at(pages: list[str], elapsed: float, words_s: float) -> str:
        """Of a caption's `pages`, the one said `elapsed` into its words (lasting `words_s`),
        each for its share of the words by its letters."""
        total = sum(len(page) for page in pages)
        said, span = 0, max(words_s, MIN_SHOW_S)
        for page in pages[:-1]:
            said += len(page)
            if elapsed < span * said / total:
                return page
        return pages[-1]

    def _covered(self, position: float) -> bool:
        """The run reads on from before `position` and has not passed it by long: no need to
        read again."""
        newest = self._newest if self._newest is not None else self._run_start
        return self._run_start <= position <= newest + 1.0

    def _forget(self, position: float) -> None:
        while self._cues and self._cues[0][1] < position - KEEP_S:
            start = self._cues.pop(0)[0]
            self._timing.pop(start, None)
            self._originals.pop(start, None)

    def _lead(self) -> Optional[float]:
        """How far ahead of the picture the captions are written (2.9, the review: not how far
        the sound is read, which a model too slow for it never shortened)."""
        if self._written is None:
            return None
        return float(self._written) - float(self._position())

    def add_overlay(self, overlay: Any) -> None:
        """Another place the captions show, as over the picture (2.9: the floating picture's,
        which had none: the captions showed on the fullscreen desktop left). Plan 4: one that
        shows lines (`show_lines`: the audio screen's Stage) gets those instead."""
        self._overlays.append(overlay)
        if _shows_lines(overlay):
            if self._lines != NO_LINES:
                overlay.show_lines(*self._lines)
            self.words_moved()  # its Stage may take the words already
        elif self._shown:
            overlay.show_text(self._shown)

    def words_moved(self) -> None:
        """A Stage took the words or gave them back (AudioScreen.stageShown: its Stage shown or
        gone): the captions show where they go now, at once (each tick looks again too)."""
        self._show(self._shown, self._lines)

    def _staging(self) -> tuple:
        """The pages (overlay hosts) where a sink shows the words itself now (`takes_words`: the
        audio screen while its Stage shows): the captions over the picture there give way."""
        pages = []
        for sink in self._overlays:
            takes = getattr(sink, "takes_words", None)
            if callable(takes) and _alive(sink) and takes():
                page = _page_of(sink)
                if page is not None:
                    pages.append(page)
        return tuple(pages)

    def _show(self, text: str, lines: Optional[tuple[str, str, str]] = None) -> None:
        """`text` over the picture, and `lines` (previous, current, translation) where lines
        show: `text` as the line said by default (what the captions say of themselves:
        "Starting captions…", a download's progress). The captions on a page whose Stage takes
        the words are cleared, and show what is said again once it gives them back."""
        if lines is None:
            lines = ("", text, "") if text else NO_LINES
        staged = self._staging()
        if text == self._shown and lines == self._lines and staged == self._staged:
            return
        shown, was_staged, new_lines = self._shown, self._staged, lines != self._lines
        self._shown, self._lines, self._staged = text, lines, staged
        for overlay in self._overlays:
            if not _alive(overlay):
                continue  # the floating picture's, gone as QiTV closes
            if not _shows_lines(overlay):
                self._show_text(overlay, (shown, text), (was_staged, staged))
            elif new_lines:
                overlay.show_lines(*lines)

    @staticmethod
    def _show_text(overlay: Any, texts: tuple[str, str], staged: tuple[tuple, tuple]) -> None:
        """The caption over the picture on `overlay` as it changes (`texts`: before, now);
        while a Stage on its page takes the words (`staged`: the pages whose Stage took them,
        before and now), cleared, and the caption again once it gives them back."""
        shown, text = texts
        page = _page_of(overlay)
        was_given, given = page in staged[0], page in staged[1]
        if given:
            if not was_given and shown:
                overlay.clear()  # the Stage has them
        elif was_given:
            if text:
                overlay.show_text(text)  # given back
        elif text != shown:
            if text:
                overlay.show_text(text)
            else:
                overlay.clear()

    # ---- live or a film ----------------------------------------------------------------------
    def _is_live(self) -> bool:
        target = self._target()
        return target is None or bool(getattr(target, "live", False))

    def _position(self) -> float:
        """Where the picture is: the time-shift timeline's second (live), the film's (a film).
        2.17.6: a live one's as VLC shows it (`LiveSession.shown_position`: its own time runs
        ahead of its picture by the stream's clock lead, and every line came that early)."""
        if self._is_live():
            live = self._live()
            if live is None:
                return 0.0
            shown = getattr(live, "shown_position", None)
            return float(shown() if callable(shown) else live.position())
        session = self._session()
        try:
            return max(0.0, int(session.time_ms()) / 1000.0) if session is not None else 0.0
        except Exception:
            return 0.0

    def _source(self) -> Optional[str]:
        """What the captions read, as a key (another one: read again, its own captions);
        None where they can't read what plays."""
        if self._is_live():
            live = self._live()
            source = live.caption_source() if live is not None else None
            return source[0].rsplit("/side/", 1)[0] if source is not None else None
        film = self._film()
        return film[0] if film is not None else None

    def _film(self) -> Optional[tuple[str, tuple[str, ...]]]:
        """The film playing, as the captions process can open it, and its VLC options: a file
        on this computer, a film from Jellyfin or Emby, or a provider's film through the film
        relay it plays through (the picture's one stream, shared: reading the provider again
        would be a second stream, which many allow none of). None: nothing to read (a
        provider's film not through a relay yet, `_relay_wanted`; or one the relay can't carry)."""
        target = self._target()
        session = self._session()
        if target is None or getattr(target, "live", False) or session is None:
            return None
        location = str(getattr(session, "url", "") or "")
        if not location:
            return None
        if getattr(target, "local", False) or location.startswith("file:"):
            return location, ()
        from services.provider_ids import provider_of
        from services.provider_types import is_media_server

        name = provider_of(getattr(target, "item", None) or {})
        catalogs = getattr(self._window, "catalogs", None)
        try:
            entry = catalogs.provider(name) if catalogs is not None and name else None
        except KeyError:
            entry = None
        if entry is not None and is_media_server(entry.get("type")):
            return location, ()
        relay = self._relay()
        if relay is not None and relay.source == location and relay.followable():
            return relay.follower_url, ()
        return None

    def _film_placed(self) -> bool:
        """The film plays (or is paused) where it is meant to: opened, and gone to where it
        resumes (until then its time is an opening's, not where the captions should read)."""
        session = self._session()
        placed = getattr(session, "placed", None)
        return not callable(placed) or bool(placed())

    def _relay(self) -> Any:
        """The film relay the window's player opens its film through (None: none)."""
        session = self._session()
        relay = getattr(session, "relay", None)
        return relay() if callable(relay) else None

    def _relay_wanted(self) -> bool:
        """A provider's film plays that AI captions can read only through a film relay, and it
        does not play through one yet."""
        controller = getattr(self._window, "controller", None)
        wanted = getattr(controller, "film_relay_wanted", None)
        return callable(wanted) and bool(wanted()) and self._relay() is None

    def _route_film(self) -> None:
        """Captions are on and a provider's film plays without a relay: it plays on through one
        (opened again where it is), asked once per title while captions stay on."""
        if not self._enabled or not self._relay_wanted():
            return
        session = self._session()
        url = str(getattr(session, "url", "") or "")
        if not url or url == self._routed:
            return
        self._routed = url
        controller = getattr(self._window, "controller", None)
        try:
            controller.relay_film()
        except Exception as error:
            logger.warning("AI captions: the film relay did not start: %s", type(error).__name__)

    # ---- what it reads from the window ------------------------------------------------------
    def _live(self) -> Any:
        """The large picture's live session (after a swap or in the multiview, not the main
        slot's)."""
        controller = getattr(self._window, "controller", None)
        live = getattr(controller, "live", None) if controller is not None else None
        return live if live is not None else getattr(self._window, "live_session", None)

    def _hold_floor(self) -> None:
        """The large picture's live session holds the captions' distance behind live; one that
        held it before and is no longer large lets it go, steered back (no time shift for a
        picture the viewer did not turn captions off on)."""
        live = self._live() if self._is_live() else None
        if live is self._floored:
            return
        self._drop_floor(shift=False)
        if live is not None:
            live.set_caption_floor(self._picture_lead())
            self._floored = live
            self._model_lead_held = self._model_lead()

    def _drop_floor(self, shift: bool = True) -> None:
        live, self._floored = self._floored, None
        self._model_lead_held = None
        if live is not None:
            live.set_caption_floor(0.0, shift=shift)

    def _started(self) -> None:
        """Turned on, the first run after the model loaded has written START_LEAD_S past the
        picture (or START_WAIT_S went by since it was ready): "Starting captions…" goes, and the
        captions show (2.10.1: the picture played on meanwhile; 2.10.0 held it)."""
        if self._starting is None or not self._ready:
            return
        lead = self._lead()
        if (lead is not None and lead >= START_LEAD_S) or (
            time.monotonic() - self._starting >= START_WAIT_S
        ):
            self._starting = None

    def _target(self) -> Any:
        controller = getattr(self._window, "controller", None)
        return controller.now_playing() if controller is not None else None

    def _session(self) -> Any:
        """The large picture's player (the controller's: a picture-in-picture swap moves it),
        whose film the captions read."""
        controller = getattr(self._window, "controller", None)
        session = getattr(controller, "session", None)
        return session if session is not None else getattr(self._window, "session", None)

    def _pick_key(self) -> str:
        """What the viewer's pick (`ai_captions_picks`) is kept under: a channel, a film or a
        recording by its source and title (2.9's "<source>|<title>"); 2.11.1: the viewer's own
        video file by its path (ruling I2: two S01E01.mkv in two shows are two files), a song by
        its folder ("|album|<folder>": one pick for the folder's songs)."""
        target = self._target()
        if target is None:
            return ""
        path = self._own_file(target)
        if path:
            from services.folder_shelf import shelf_key
            from services.open_paths import is_music

            if is_music(path):
                return f"|album|{shelf_key(os.path.dirname(path))}"
            return f"|file|{shelf_key(path)}"
        return self._title_key(target)

    def _heard_key(self) -> str:
        """What the language a run heard (`_detected`) is kept under, while QiTV runs: a
        channel, a film or a recording as its pick is; 2.11.1 (ruling I1): the viewer's own
        file, a song too, by its path (a folder may mix languages). "|album|" and "|file|" keys
        are no channel's: no file's name holds both | and /, and a channel's source is never
        empty."""
        target = self._target()
        if target is None:
            return ""
        path = self._own_file(target)
        if path:
            from services.folder_shelf import shelf_key

            return f"|file|{shelf_key(path)}"
        return self._title_key(target)

    @staticmethod
    def _title_key(target: Any) -> str:
        return f"{getattr(target, 'source', '')}|{getattr(target, 'title', '')}"

    @staticmethod
    def _own_file(target: Any) -> Optional[str]:
        """The path of the viewer's own file `target` plays (a song, a video file), else None:
        a channel, a provider's or a media server's film, and a recording, which is a
        channel's broadcast (2.11.1, ruling I3: it keeps the channel's rule). "" for one whose
        address names no path."""
        if not getattr(target, "local", False):
            return None
        item = getattr(target, "item", None)
        if not isinstance(item, dict) or item.get("_recording"):
            return None
        from services.song_facts import local_path

        return local_path(str(item.get("cmd") or "")) or ""

    def _audio_track(self) -> Optional[int]:
        session = self._session()
        try:
            track = int(session.audio_track()) if session is not None else -1
        except Exception:
            track = -1
        return track if track >= 0 else None

    def _resolve_language(self) -> None:
        """The viewer's pick for the channel, else the audio track's, else the model's own
        detection: what it detected on the channel before, else a guess from a prefix on the
        channel's title or group ("TR: …", 2026-11-07), which the captions process may still
        correct (`_guessed`).

        2.11.2, the owner: what captions hear comes from the content only. There is no Settings
        default (a 2.11.1 config's `ai_captions_language` is not read). The viewer's own file,
        a song or a video file, has the viewer's pick (a song's: its folder's), else its audio
        track's, else what was heard on that file before (while QiTV runs), else the model's
        own detection, with no guess from its name."""
        from services.captions.languages import language_from_title

        self._guessed = False
        pick = (self._config_get("ai_captions_picks", {}) or {}).get(self._pick_key())
        if pick:
            self._language = (pick, FROM_VIEWER)
            return
        heard = self._track_language()
        if heard:
            self._language = (heard, FROM_AUDIO_TRACK)
            return
        target = self._target()
        own_file = self._own_file(target) is not None
        detected = self._detected.get(self._heard_key(), "")
        if not detected and not own_file:
            item = getattr(target, "item", None)
            group = item.get("group") or item.get("category_name") if isinstance(item, dict) else ""
            detected = language_from_title(getattr(target, "title", ""), group)
            self._guessed = bool(detected)
        self._language = (detected, FROM_MODEL)

    def _track_language(self) -> str:
        """The language the playing audio track names, as Qwen's name ("" when none). The
        media's track ids are not the player's for a TS stream (1, 2 against the PIDs): the
        two lists pair in order (PlaybackSession.audio_track_info)."""
        from services.captions.languages import qwen_name

        session = self._session()
        if session is None or not hasattr(session, "audio_track_info"):
            return ""
        try:
            tracks = [t for t in session.audio_tracks() if t[0] != -1]
            info = session.audio_track_info()
            playing = self._audio_track()
            if playing is None:
                return ""  # the player busy: no track known, not the first one's language
            index = next((i for i, t in enumerate(tracks) if t[0] == playing), 0)
            track = next((t for t in info if t.id == playing), None)
            if track is None and index < len(info):
                track = info[index]
            code = track.language_code if track is not None else ""
            return str(qwen_name(code) or "") if code else ""
        except Exception as error:
            logger.debug("AI captions: no track language: %s", error)
        return ""

    def _choose_tier(self) -> str:
        override = self.model()
        return override if override in ("small", "large") else self._auto_tier()

    def _config_get(self, name: str, default: Any) -> Any:
        config = getattr(self._window, "config_manager", None)
        return getattr(config, name, default) if config is not None else default

    def _config_set(self, name: str, value: Any) -> None:
        config = getattr(self._window, "config_manager", None)
        if config is not None:
            try:
                setattr(config, name, value)
            except Exception as error:
                logger.debug("AI captions: couldn't keep %s: %s", name, error)

    def _toast(self, text: str, kind: str = "info") -> None:
        controller = getattr(self._window, "controller", None)
        toast = getattr(getattr(controller, "overlays", None), "toast", None)
        if toast is not None:
            toast.show_message(text, kind, 4000)
