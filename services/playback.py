"""One libVLC media player, polled on the GUI thread (no VLC callbacks cross threads).

Ending an input (set_media while one plays, stop, release) joins libVLC's input thread,
and on macOS that join can wait for the main thread: until a stream's first picture is
shown, its decoder waits for the video output, whose Open dispatch_syncs onto the main
queue (caopengllayer). Joined from the GUI thread, that is a deadlock: the first zap of
CI run 38675064690 hung in libvlc_media_player_set_media. So the session ends inputs on a
worker (_PlayerJob), never touches the player's input lock from the GUI thread while one
runs, and opens the newest media once it has finished. Every platform takes this path:
the GUI thread also no longer waits up to ~100 ms for a join on each zap.

Mute and volume live on libVLC's audio output, which a stop closes; the next media opens a
new one once its audio decodes, which can be after the Playing state. Meanwhile libVLC drops
audio_set_mute and audio_set_volume (measured with 3.0.20), so the session keeps what it was
asked for and applies it again once each media's output is open: it looks every
_AUDIO_POLL_MS for _AUDIO_WATCH_MS, then at each regular poll while playing. Without an output
`volume()` reports what was asked for, else the last level an open output reported.

The sound's delay against the picture (`set_audio_delay`, 2.2: a channel whose sound drifts)
lives on libVLC's input, which every media starts afresh at zero; libVLC drops it while no
input exists (measured with 3.0.20). So the session keeps it and sets it again right after
each media's play(), where the new input takes it and keeps it through its start: a reopen
(a reconnect, a time-shift seek, the frozen picture's software reopen) keeps the delay, and
so does the next media until it is set again. The subtitles' delay (`set_subtitle_delay`)
works the same way.

A subtitle file (`add_subtitle_file`, 2.2: .srt, .ass, .vtt …) is added to the input that
plays as a libVLC slave and chosen. libVLC names its track "Track N", so the track that comes
with it is told by its id, new since the file was added (the one chosen, else the newest),
and `subtitle_tracks()` names it after the file. A file that cannot be read is refused (it
would show nothing). The files stay with this playback: a reopen adds them again once it
plays, the chosen one chosen again, each once (one added meanwhile is not added twice), and
one that is gone by then is forgotten. `clear_subtitles()` forgets them and the subtitles'
delay (another title).

The audio and subtitle tracks the viewer chooses (`set_audio_track`, `set_subtitle_track`) are
chosen again in each media this player opens after it (a reopen, a time-shift step, a quality
change, a cast's start or end): once it plays, by the same id and name, else the same name, else
the same language (libVLC's "[English]"), else the same id; one not seen within
_TRACK_WAIT_MS leaves VLC's own. `forget_tracks()` (another title) drops them, or keeps only
their language for the next episode of a series.

The picture's shape (`set_aspect`: the stream's own, 16:9, 4:3, or the window's shape,
cropped; 2.3) and deinterlacing (`set_deinterlace`) are the player's, kept for every media it
opens until set again (see `services.picture`). libVLC keeps them on the player, but a video
output it kept from the media before (a zap reuses it) keeps the old ones: so once each media's
video output exists they are set again. For the window's shape the shell reports the surface's
size (`set_video_size`), and a crop follows it a moment after a resize stops. `video_stats()`
reads what the statistics overlay shows. None of them reaches libVLC while a worker ends an
input (`_player_free`): what is asked for meanwhile is set once the next media opens.
`picture_ratio()` tells the shape the picture shows in, which the picture in picture's boxes
take (no bars): the stream's own is read from libVLC's track list only when asked, while a
picture plays, at most once a second once known. While the picture shows in such a box (the
shell reports its size in device pixels, `set_box_size`; None back in the large view) and the
box has its shape (`services.picture.box_aspect`), libVLC's aspect ratio is the box's own, so
the picture fills it to the last pixel; the viewer's own choice applies again once it is out
(or the box has another shape). Set a moment after a resize stops, as Fill's crop; never on a
picture whose shape is not read from this media yet (a zap's is not stretched to the last
one's box), nor on a turned one (how libVLC turns a forced shape is not known).

What plays is told for the audio screen: `has_video_track()` (a picture at all, from libVLC's
track list once it has played; None before) and `tags()` (its tags and art URL as libVLC read
them, services.song_facts), both read from the playing media when asked. A file that is not
playing is never parsed here: services.album_listing does that on a worker, with an instance
of its own.

With hardware decoding (Settings; `hardware`), each tick while a stream plays reads libVLC's
media statistics: once its picture stood still while its sound played (`FrozenPicture`, which
has the lab) where pictures can show (`_can_show`: on a window system, or once VLC made a video
output for one of this player's media), the stream decodes in software from then on
(`software_options()`, media options that override the instance's decoder), `pictureFroze` follows,
and a stream other than a time-shift one opens again where it plays (a film at its position, a live
stream live). A time-shift stream's position is LiveSession's: it reopens it. Each seek, the resume
one included, gives the decoder a first picture's time again. The same URL opened again in this
player (a reconnect, a retry) decodes in software too; `play(software=True)` asks for it (a channel
that froze before).

A provider's film can play through a film relay (2.9, `services.film_relay`: AI captions read it
too, over the same provider connection): `play(relay=)` from its start, `play_through(relay)` on
from where it plays (opened again there; a paused one opens paused, libVLC's :start-paused, and is
put where it was while paused, until the viewer plays it). `url` stays the provider's address;
libVLC opens the relay's. The relay is the title's: another play, a stop, its end, a failure or
the release stops it, and its provider connection counts as this player's input until it is
closed (`holds_input`; `inputEnded` follows), and no media opens before it is.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from enum import Enum
import logging
import os
from pathlib import Path
import platform
import time
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional, Protocol

from PySide6.QtCore import QElapsedTimer, QObject, QTimer, Signal
from PySide6.QtGui import QGuiApplication

from services import casting, picture
from services.i18n import N_, tr, translate
from services.jobs import JobRunner
from services.picture_watch import Counters, FrozenPicture
from services.song_facts import META_KEYS, song_tags, stand_in_names
from services.sound_watch import SoundWatch
from services.stream_address import NO_STREAM_MESSAGE, playable, shape
from services.vlc_profile import PlayKind, media_options

if TYPE_CHECKING:
    from services.film_relay import FilmRelay

logger = logging.getLogger(__name__)

try:
    import vlc
except (ImportError, OSError) as e:  # libVLC missing or broken
    vlc = None
    logger.warning("libVLC unavailable: %s", e)

_STALL_AUDIO_RETRIES = 2
_SUBTITLE_NAME_WAIT_MS = 10_000  # an added file's track not seen by then keeps libVLC's name
_TRACK_WAIT_MS = 10_000  # a chosen track not seen by then in a new media: VLC's own stays


def _readable(path: str) -> bool:
    """A file there that this process may read (a subtitle file before libVLC gets it)."""
    return os.path.isfile(path) and os.access(path, os.R_OK)


_AUDIO_RESTORE_MS = 500
_SHAPE_SETTLE_MS = 150  # a Fill crop follows the window once a resize stops this long
_RATIO_READ_MS = 1000  # a known picture's shape is read from libVLC again this often at most
_RATIO_LOOK_MS = 250  # and one not known yet (no video track: an audio-only channel)
_FIRST_TURNED = 4  # libVLC's orientations from left_top on are turned a quarter
_RESTART_DELAY_MS = 300
_RESUME_GIVE_UP_MS = 3000
_RESUME_END_MARGIN_MS = 1000
_STALL_BUDGET_RESET_MS = 30000  # healthy playback after a stall refills the retry budget
_AUDIO_POLL_MS = 30  # how often to look for the audio output while mute/volume wait for it
_AUDIO_WATCH_MS = 5000  # then only the regular poll looks (media without audio never opens one)
_DEFAULT_VOLUME = 100  # libVLC's, until a level is read from an open audio output
_RELAY_POLL_MS = 50  # how often a stopped film relay is looked at until its connection closed
# Sent translated (errorOccurred); the English value names it.
NO_VLC_MESSAGE = N_("Video needs VLC: install it from videolan.org and restart QiTV")
# A file for libVLC's verbose log (the smoke test sets it). For debugging only: libVLC logs
# every stream URL, and provider URLs can carry credentials.
VLC_LOG_ENV = "QITV_VLC_LOG"


class PlaybackState(str, Enum):
    IDLE = "idle"
    OPENING = "opening"
    BUFFERING = "buffering"
    PLAYING = "playing"
    PAUSED = "paused"
    ENDED = "ended"
    ERROR = "error"


# A stream plays here (opening, waiting for media, playing or paused): a reopen opens it again.
_PLAYS_HERE = frozenset(
    {PlaybackState.OPENING, PlaybackState.BUFFERING, PlaybackState.PLAYING, PlaybackState.PAUSED}
)
_OPENED = frozenset({PlaybackState.PLAYING, PlaybackState.PAUSED})
# A picture that showed stays up (shows_picture): playing, paused on it, or waiting for media.
_SHOWS_PICTURE = frozenset({PlaybackState.PLAYING, PlaybackState.PAUSED, PlaybackState.BUFFERING})


@dataclass(frozen=True)
class AudioTrackInfo:
    """What a media says of one of its audio tracks (`audio_track_info`), in the order
    audio_tracks() lists them.

    Its id is the one libVLC's media gives it, which for some streams is not the player's: an
    MPEG-TS stream's are 1, 2 … where audio_tracks() has the PIDs (257, 258; measured with
    3.0.20). Where the ids differ, the tracks pair in order."""

    id: int
    language_code: str  # as the stream names it ("tur", "en", "pt-BR"); "": not given
    codec: str  # libVLC's four-character code ("mp4a", "a52 "); "": unknown
    channels: int  # 0: not known (libVLC knows it once the track decodes)


def _language(name: str) -> str:
    """The language libVLC puts in a track's name ("Track 2 - [English]": "english"), or ""."""
    _head, bracket, rest = name.rpartition("[")
    if not bracket or not rest.endswith("]"):
        return ""
    return rest[:-1].strip().casefold()


def _matching_track(
    tracks: list[tuple[int, str]], track: int, name: str, by_language: bool
) -> Optional[int]:
    """The track among `tracks` that is the one chosen (`track`, named `name`) in another
    media: the same id and name, else the same name, else the same language, else the same
    id; `by_language` (another episode): only a same-named or same-language one. -1 (none)
    is -1. None: none of them."""
    if track < 0:
        return -1
    language = _language(name)
    if not by_language and (track, name) in tracks:
        return track
    if name and (language or not by_language):
        same = next((i for i, n in tracks if i >= 0 and n == name), None)
        if same is not None:
            return same
    if language:
        same = next((i for i, n in tracks if i >= 0 and _language(n) == language), None)
        if same is not None:
            return same
    if not by_language and any(i == track for i, _n in tracks):
        return track
    return None


def deinterlace_args(hardware: bool) -> list[str]:
    """Auto's deinterlace method, where VLC deinterlaces in software: yadif (services.picture).
    Elsewhere the graphics chip's own deinterlacer keeps VLC's default: Windows and Linux with
    `hardware` decoding."""
    if hardware and platform.system() != "Darwin":
        return []
    return ["--deinterlace-mode=yadif"]


def decoder_args(hardware: bool) -> list[str]:
    """VLC's video decoder: VLC's own choice with `hardware` (Settings; the default again
    since 2.1, when VLC takes software where the graphics chip can't), else software.

    2.0.5 made software the default: the Mac's hardware decoder (VideoToolbox) had shown
    about half the pictures of an interlaced TV channel and frozen it at times. Since 2.1 a
    stream whose picture freezes while its sound plays goes back to software by itself
    (`services.picture_watch`, `software_options()`), and a lab in a real window showed full
    frame rates with less CPU. `--no-videotoolbox` exists only where VLC has that module (an
    unknown option fails).
    """
    if hardware:
        return []
    args = ["--avcodec-hw=none"]
    if platform.system() == "Darwin":
        args.append("--no-videotoolbox")
    return args


# Qt platforms without a window system: VLC can make no video output there.
_HEADLESS_PLATFORMS = ("offscreen", "minimal")
# Set to "1" for the smoke test (main.SMOKE_ENV; CI's packaged smoke and scripts/smoke_tv.py).
SMOKE_ENV = "QITV_SMOKE"
# "1": nothing is heard (libVLC's dummy audio output), for a QiTV a script starts on real streams
# or fixtures (scripts/smoke_open_file.py, scripts/record_start.py; AGENTS.md's mute rule).
MUTE_ENV = "QITV_SMOKE_MUTE"


def display_exists() -> bool:
    """The app runs on a window system VLC can draw into: a GUI application on any Qt
    platform but a headless one (the offscreen smoke, CI's unit tests) or Wayland (where
    libVLC cannot embed into Qt)."""
    if not isinstance(QGuiApplication.instance(), QGuiApplication):
        return False
    name = QGuiApplication.platformName()
    return name not in _HEADLESS_PLATFORMS and not name.startswith("wayland")


# The video outputs libVLC may open by itself, in its own order of preference, and none of
# its own choice after them: no picture then, and "dummy" takes the frames.
_OWN_OUTPUTS = ("vdpau", "gl", "gles2", "xcb_xv", "wl_shm", "xcb_x11", "dummy")


def own_output_args() -> list[str]:
    """Linux, Qt on Wayland: the outputs libVLC may open, having no window from QiTV.

    QiTV runs on Wayland only where there is no X display (main.py), or Qt could not use
    it. Left to choose, VLC 3 tries its Wayland windows (of protocols today's compositors no
    longer offer), its X outputs (none without a display), then the framebuffer and the
    terminal: libcaca's start-up ends the process with "Error opening terminal: unknown."
    at the first picture, and nothing in QiTV's log (2.17.2 and before, seen with KWin 6.7).
    Named, an X display that Qt could not use still gets VLC's own window."""
    if platform.system() != "Linux" or not isinstance(QGuiApplication.instance(), QGuiApplication):
        return []
    if not QGuiApplication.platformName().startswith("wayland"):
        return []
    return ["--vout=" + ",".join(_OWN_OUTPUTS)]


def software_options() -> list[str]:
    """Media options that decode one media in software on an instance that decodes in
    hardware: `decoder_args(False)` as media options, which override the instance's."""
    return [":" + arg[2:] for arg in decoder_args(hardware=False)]


# 2.9: the subtitles libVLC draws (a stream's own tracks, a file, OpenSubtitles') look as
# QiTV's AI captions do (ui.overlays.captions), as far as VLC 3's text renderer goes: their
# text colour on their dark box, no outline and no shadow, in their font (a Mac's: libVLC's
# own Helvetica Neue, ui.overlays.captions.CAPTION_FAMILY), as large (the picture's height /
# 18: the captions' 3.2 units of a 16:9 picture as wide). The box's rounded
# corners and the text's medium weight are beyond it, and a styled subtitle (ASS/SSA) keeps
# its own look. The colours are ui.theme's (a test holds them alike).
SUBTITLE_TEXT = 0xEEF2F6  # PALETTE.text
SUBTITLE_BOX = 0x080B0F  # PALETTE.panel
SUBTITLE_BOX_OPACITY = 199  # out of 255: the captions' box's 0.78 (measured alike)
SUBTITLE_REL_SIZE = 18


def subtitle_args(font: str = "") -> list[str]:
    """libVLC's text renderer styled as QiTV's captions; `font`: the family it draws in
    ("": libVLC's own)."""
    args = [
        f"--freetype-color={SUBTITLE_TEXT}",
        f"--freetype-background-color={SUBTITLE_BOX}",
        f"--freetype-background-opacity={SUBTITLE_BOX_OPACITY}",
        "--freetype-outline-thickness=0",
        "--freetype-shadow-opacity=0",
        f"--freetype-rel-fontsize={SUBTITLE_REL_SIZE}",
    ]
    return args + ([f"--freetype-font={font}"] if font else [])


def default_args(hardware_decoding: bool = False, subtitle_font: str = "") -> list[str]:
    """The app's libVLC arguments: quiet, or a verbose log file when VLC_LOG_ENV names one;
    no audio output when MUTE_ENV is "1". `subtitle_font`: the family the subtitles libVLC
    draws are in (subtitle_args)."""
    # VLC 3's volume-save keeps the last level set on any audio output in the process's
    # config, and every output opened later starts there: the PiP player's 30 became the
    # large picture's. Each player is given its own level instead (SessionManager).
    args = [
        "--no-video-title-show",
        "--no-volume-save",
        *deinterlace_args(hardware_decoding),
        *decoder_args(hardware_decoding),
        *subtitle_args(subtitle_font),
        *own_output_args(),
    ]
    if os.environ.get(MUTE_ENV) == "1":  # a muted run: no output at all (only a 1 mutes)
        args.append("--aout=dummy")
    elif platform.system() == "Windows":
        # VLC 3's default Windows output, mmdevice, sets volume and mute on the process's
        # audio session (ISimpleAudioVolume), which every player's stream joins: the main
        # and PiP players would mute and level each other. DirectSound sets them on each
        # player's own buffer. (Callers passing their own arguments keep their output.)
        args.append("--aout=directsound")
    log = os.environ.get(VLC_LOG_ENV)
    if not log:
        return [*args, "--quiet"]
    logger.warning("libVLC logs verbosely to %s (%s); it records stream URLs", log, VLC_LOG_ENV)
    return [*args, "--verbose=2", "--file-logging", f"--logfile={log}"]


def create_instance(extra_args: Optional[list[str]] = None):
    if vlc is None:
        return None
    try:
        return vlc.Instance(extra_args or default_args())
    except Exception as e:
        logger.warning("Could not create a libVLC instance: %s", e)
        return None


def _map_state(state) -> PlaybackState:
    mapping = {
        vlc.State.Opening: PlaybackState.OPENING,
        vlc.State.Buffering: PlaybackState.BUFFERING,
        vlc.State.Playing: PlaybackState.PLAYING,
        vlc.State.Paused: PlaybackState.PAUSED,
        vlc.State.Ended: PlaybackState.ENDED,
        vlc.State.Error: PlaybackState.ERROR,
    }
    return mapping.get(state, PlaybackState.IDLE)


class _Job(Enum):
    DETACH = "detach"  # set_media(None): end the input; libVLC keeps the video output for reuse
    STOP = "stop"  # stop() and set_media(None): end the input, close the outputs


class _PlayerJob(QObject):
    """Ends the player's input on a worker thread (see the module docstring)."""

    finished = Signal(object)
    error = Signal(str)

    def __init__(self, player: Any, job: _Job) -> None:
        super().__init__()
        self._player = player
        self._job = job

    def run(self) -> None:
        if self._job is _Job.STOP:
            self._player.stop()
        self._player.set_media(None)
        self.finished.emit(None)


class PlaybackSession(QObject):
    stateChanged = Signal(str)
    positionChanged = Signal(int, int)
    errorOccurred = Signal(str)
    ended = Signal()
    seekableChanged = Signal(bool)
    # libVLC let go of its input after a stop: the stream's connection is closed. Only
    # while holds_input() is True after a stop() does one follow.
    inputEnded = Signal()
    # Hardware decoding froze the picture while the sound played: the stream decodes in
    # software now (reopened, unless it is a time-shift stream; see the module docstring).
    pictureFroze = Signal()
    soundLost = Signal()  # 2.8.8: a time-shift stream's sound did not come back (cycled track)
    # The media's picture shows: VLC's video output for it appeared (once per open; not for a
    # song with no picture, nor while it casts). A file opened in QiTV shows QiTV's mark until
    # then (ui/overlays/opening.py).
    pictureShown = Signal()

    def __init__(
        self,
        instance,
        parent: Optional[QObject] = None,
        *,
        poll_ms: int = 250,
        open_timeout_ms: int = 20000,
        stall_ms: int = 6000,
        runner: Optional[Any] = None,
        hardware: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ):
        """`hardware`: `instance` decodes in hardware (Settings): a frozen picture falls back
        to software (module docstring)."""
        super().__init__(parent)
        self._runner = runner if runner is not None else JobRunner(self)
        self._instance = instance
        self._hardware = hardware
        self._clock = clock
        self._software = False  # this media decodes in software
        self._max_height = 0  # 2.8: the size cap its open asked VLC for
        self._froze_url: Optional[str] = None  # the stream whose picture froze here
        self._frozen = FrozenPicture()
        self._sound = SoundWatch()
        self._had_vout = False  # VLC made a video output for one of this player's media
        self._vout_reset_due = False  # X11: next start uses STOP so libVLC builds a fresh vout
        self._player = instance.media_player_new()
        self._player.video_set_mouse_input(False)
        self._player.video_set_key_input(False)
        # When libVLC last stepped this media's clock (time.monotonic) and to what (ms): its
        # get_time() steps every quarter second or so, and a reader at that rhythm reads it as
        # stale all the time (2026-11-25: the time-shift stream's timed start measures VLC's
        # time to its picture from it). Set on libVLC's thread, read on the GUI thread.
        self._clock_step: Optional[tuple[float, int]] = None
        self._watch_clock()
        self._state = PlaybackState.IDLE
        self._url: Optional[str] = None
        self._kind: Optional[PlayKind] = None
        self._options: list[str] = []
        self._start_ms: Optional[int] = None
        self._seekable = False
        self._ever_played = False
        self._held = False  # paused for the time-shift pipeline, not by the viewer (hold)
        self._open_timeout_ms = open_timeout_ms
        self._stall_ms = stall_ms
        self._opened = QElapsedTimer()
        self._stall_clock = QElapsedTimer()
        self._last_time = -1
        self._stalls = 0
        self._restarted = False
        self._since_stall = QElapsedTimer()  # started at each counted stall
        self._poll = QTimer(self, interval=poll_ms)
        self._poll.timeout.connect(self._tick)
        self._released = False
        self._playing_clock = QElapsedTimer()
        self._pending_track: Optional[int] = None
        self._restore_timer = QTimer(self, singleShot=True, interval=_AUDIO_RESTORE_MS)
        self._restore_timer.timeout.connect(self._restore_audio)
        self._restart_timer = QTimer(self, singleShot=True, interval=_RESTART_DELAY_MS)
        self._restart_timer.timeout.connect(self._restart_stream)
        # Ending inputs off the GUI thread (module docstring):
        self._job: Optional[_Job] = None  # running: the GUI thread leaves the player alone
        self._job_token = 0  # the running job's; a completion with another one is stale
        self._has_input = False  # libVLC holds an input that set_media/stop would join
        self._engaged = False  # an input or a kept video output may remain: a stop is due
        self._start_wanted = False  # open self._url once the job has finished
        self._stop_owed = False  # stop() came during a DETACH: stop once it has finished
        self._rate: Optional[float] = None  # asked for during a job: set before the next play
        # Asked for by the user (None: never): applied again once each media's audio opens.
        self._mute_wanted: Optional[bool] = None
        self._volume_wanted: Optional[int] = None
        self._audio_due = False  # the wanted mute/volume still to be applied to this media
        self._volume_seen = _DEFAULT_VOLUME  # the last level read from an open audio output
        self._audio_timer = QTimer(self, singleShot=True, interval=_AUDIO_POLL_MS)
        self._audio_timer.timeout.connect(self._look_for_audio)
        self._audio_watch = QElapsedTimer()  # since the wanted audio began waiting
        self._audio_delay_ms = 0  # the sound's delay against the picture: set on each media
        self._subtitle_delay_ms = 0  # the subtitles' (later when positive), alike
        # The subtitle files of this playback (their paths), added again on a reopen.
        self._subtitle_files: list[str] = []
        self._subtitle_on: Optional[str] = None  # the file whose track is chosen
        self._files_due = False  # this media plays the files once it plays
        self._media_files: set[str] = set()  # the files added to this media
        self._spu_files: dict[int, tuple[str, str]] = {}  # a file's track id: (path, name)
        self._spu_known: set[int] = set()  # the tracks before the files on their way
        # Files added whose tracks were not seen yet: (path, name, added chosen).
        self._spu_waiting: list[tuple[str, str, bool]] = []
        self._spu_wait = QElapsedTimer()
        # The picture (2.3): its shape for every media, the window's size (Fill crops to its
        # shape), and deinterlacing ("auto": never set on this player, libVLC's own).
        self._aspect = picture.AUTO
        self._video_size = (0, 0)
        self._deinterlace = picture.AUTO
        self._deinterlace_set = False  # libVLC was given off: Auto cannot come back
        self._picture_due = False  # set again once this media's video output exists
        self._shown_due = False  # this open's picture is still to show (pictureShown)
        self._shown = False  # it showed (shows_picture)
        self._picture_set = False  # libVLC was given a shape or deinterlacing on this player
        self._shape_timer = QTimer(self, singleShot=True, interval=_SHAPE_SETTLE_MS)
        self._shape_timer.timeout.connect(self._apply_shape)
        # The stream's own shape (`picture_ratio`): the last one read, kept through the next
        # media's open until its picture is known; read again once _RATIO_READ_MS have passed.
        self._stream_ratio: Optional[float] = None
        self._stream_turned = False  # libVLC turns it upright (a phone's video)
        self._ratio_known = False  # read from this media
        self._ratio_read = QElapsedTimer()
        # The picture in picture's box it shows in (device pixels; None: the large view), and
        # the aspect ratio libVLC was given last to fill it (None: the viewer's own).
        self._box_size: Optional[tuple[int, int]] = None
        self._box_fit: Optional[str] = None
        # Casting (2.8): a libVLC renderer (a Chromecast) given before each play while casting;
        # libVLC takes it only before a play, so a change applies at the next open (`reopen`).
        self._renderer: Any = None
        self._renderer_due = False  # given at the next open (set, or taken back once)
        # The tracks the viewer chose ("audio", "spu": id, libVLC's name, by language only),
        # chosen again in each media opened after (module docstring); those still due here.
        self._tracks_wanted: dict[str, tuple[int, str, bool]] = {}
        self._tracks_due: set[str] = set()
        # 2.9: the film relay libVLC opens self._url through (None: the address itself), the
        # ones stopped whose provider connection is not closed yet, and whether the film opens
        # again paused (play_through of a paused film: libVLC's :start-paused, so no sound
        # plays, and its position is set while paused).
        self._relay: Optional[FilmRelay] = None
        self._closing_relays: list[FilmRelay] = []
        self._relay_watch = QTimer(self, interval=_RELAY_POLL_MS)
        self._relay_watch.timeout.connect(self._watch_relays)
        self._paused_open = False

    def _player_free(self) -> bool:
        """The GUI thread may call into libVLC: not released, and no job holds its input lock.

        libvlc_media_player_set_media and _stop hold the player's input lock while they join;
        get_time, is_seekable, set_rate and most other calls take that lock too, so one
        made meanwhile would wait for a join that may itself be waiting for this thread.
        """
        return not self._released and self._job is None

    # --- properties -------------------------------------------------------------------
    @property
    def url(self) -> Optional[str]:
        return self._url

    @property
    def kind(self) -> Optional[PlayKind]:
        return self._kind

    @property
    def hardware(self) -> bool:
        """The instance decodes in hardware: frozen pictures are watched for."""
        return self._hardware

    def state(self) -> PlaybackState:
        return self._state

    def shows_picture(self) -> bool:
        """What plays shows its picture (pictureShown came for this open): it plays, is paused
        or buffers on it. Not while it opens, once it ended, failed or stopped, nor when it has
        no picture (a song)."""
        return self._shown and self._state in _SHOWS_PICTURE

    def time_ms(self) -> int:
        if not self._player_free():
            return 0
        return max(0, int(self._player.get_time() or 0))

    def clock_step(self) -> Optional[tuple[float, int]]:
        """When libVLC last stepped the clock of the media it plays (time.monotonic) and the
        time it stepped to, in ms; None before its first step since this media opened."""
        return self._clock_step

    def _watch_clock(self) -> None:
        if vlc is None:
            return
        try:
            events = self._player.event_manager()
            events.event_attach(vlc.EventType.MediaPlayerTimeChanged, self._on_clock_step)
        except Exception as e:  # a player without events: `clock_step` stays None
            logger.debug("libVLC's clock steps are not watched: %s", type(e).__name__)

    def _on_clock_step(self, event: Any, *_args: Any) -> None:
        """libVLC's thread: the clock stepped (one assignment; nothing else here)."""
        try:
            self._clock_step = (time.monotonic(), int(event.u.new_time))
        except Exception:  # never into libVLC's thread
            pass

    def length_ms(self) -> int:
        if not self._player_free():
            return 0
        return max(0, int(self._player.get_length() or 0))

    def is_seekable(self) -> bool:
        if not self._player_free():
            return False
        return bool(self._player.is_seekable())

    def holds_input(self) -> bool:
        """libVLC holds an input, a worker still ends one, or a stopped film relay still closes
        its provider connection: a connection may be open."""
        return self._has_input or self._job is not None or bool(self._closing_relays)

    def relay(self) -> Optional[FilmRelay]:
        """2.9: the film relay libVLC opens this film through (None: its address itself)."""
        return self._relay

    def placed(self) -> bool:
        """2.9: what plays has opened and is where it is meant to be (a resume position
        applied): its time is the media's, not an opening's."""
        return (
            self._job is None
            and self._ever_played
            and self._start_ms is None
            and self._state
            in (PlaybackState.PLAYING, PlaybackState.PAUSED, PlaybackState.BUFFERING)
        )

    def decodes_in_software(self) -> bool:
        """The media playing (or the last one opened) decodes in software: its open asked for
        it, or its picture froze (a reopen of the stream passes it on)."""
        return self._software

    def max_height(self) -> int:
        """The size cap the media playing (or the last one opened) asked VLC for (2.8; 0:
        none): a reopen of the stream passes it on."""
        return self._max_height

    # --- output -----------------------------------------------------------------------
    def set_window(self, win_id: int) -> None:
        # Sets a variable on the player, without its input lock: allowed during a job.
        if self._released:
            return
        system = platform.system()
        if system == "Darwin":
            self._player.set_nsobject(int(win_id))
        elif system == "Windows":
            self._player.set_hwnd(int(win_id))
        else:
            self._player.set_xwindow(int(win_id))

    # --- control ----------------------------------------------------------------------
    def play(
        self,
        url: str,
        *,
        kind: PlayKind,
        latency: str = "normal",
        user_agent: Optional[str] = None,
        start_ms: Optional[int] = None,
        referrer: Optional[str] = None,
        software: bool = False,
        max_height: int = 0,
        local: bool = False,
        relay: Optional[FilmRelay] = None,
    ) -> None:
        """`software`: decode this stream in software (with hardware decoding; a channel
        whose picture froze before). `max_height` (2.8): VLC's own HLS plays no variant
        taller (`max_height()` tells a reopen). `local`: `url` is QiTV's own file's URI (a
        recording, a file opened from the disk); any other address must be a stream's
        (`stream_address.playable`), or the play fails with NO_STREAM_MESSAGE. `relay` (2.9):
        a started film relay of `url` that libVLC opens it through (module docstring)."""
        if self._released:
            if relay is not None:
                relay.stop()
            return
        if relay is not self._relay:
            self._retire_relay()  # another title's, or this title again without one
        self._relay = relay
        self._paused_open = False
        if not playable(url, local=local):
            logger.warning("Not playing an address in a scheme no stream uses (%s)", shape(url))
            self._url = None  # nothing to open again
            self._retire_relay()
            self._fail(translate(NO_STREAM_MESSAGE))
            return
        self._cancel_pending()
        self._held = False
        self._url, self._kind = url, kind
        self._max_height = max(0, int(max_height))
        self._options = media_options(
            kind,
            latency=latency,
            user_agent=user_agent,
            referrer=referrer,
            max_height=self._max_height,
        )
        self._start_ms = start_ms if start_ms and start_ms > 0 else None
        self._stalls, self._restarted = 0, False
        self._software = software or url == self._froze_url
        self._start_media()

    def request_vout_reset(self) -> None:
        """Tear down libVLC's kept video output (STOP instead of DETACH) on the next open.

        Needed on X11/XWayland when `setWindowFlags` destroys and recreates the native X11
        window: a reused vout stays bound to the destroyed XID.
        """
        self._vout_reset_due = True

    def reopen(
        self,
        start_ms: Optional[int] = None,
        *,
        reset_vout: bool = False,
        keep_paused: bool = False,
    ) -> None:
        """Open what plays again, with its options, from `start_ms` (a cast begins or ends, or
        X11 recreated the native window). Nothing opens unless a stream plays here: one stopped
        (handed to a phone or an outside player, its budget slot given back) or ended stays so;
        the next play opens anew."""
        if self._released or self._url is None or self._state not in _PLAYS_HERE:
            return
        if keep_paused:
            self._paused_open = self._state is PlaybackState.PAUSED
        if reset_vout:
            self._vout_reset_due = True
        self._cancel_pending()
        self._start_ms = start_ms if start_ms and start_ms > 0 else None
        self._stalls, self._restarted = 0, False
        self._start_media()

    def play_through(self, relay: FilmRelay) -> bool:
        """2.9: play the film on through `relay`, a started film relay of its address (AI
        captions turned on for a provider's film): libVLC opens it again there, where it plays;
        a paused film opens paused (no sound plays) and stays so until the viewer plays it.
        False: no such film plays here (the caller stops `relay`)."""
        if self._released or self._url is None or relay.source != self._url:
            return False
        if self._state not in _PLAYS_HERE or relay is self._relay:
            return False
        paused = self._state is PlaybackState.PAUSED
        start = self._start_ms if self._start_ms is not None else self.time_ms()  # a resume due
        self._retire_relay()
        self._relay = relay
        self._paused_open = paused  # before the reopen: its open may come at once
        self.reopen(start)
        return True

    def cast_to(self, renderer: Any) -> None:
        """Send what plays from the next open on to `renderer` (a libVLC renderer item), or
        back to this player's own picture (None)."""
        if renderer is self._renderer:
            return
        if renderer is not None:
            casting.hold(renderer)  # its own reference (2.8 review: one found again is released)
        old, self._renderer = self._renderer, renderer
        self._renderer_due = True
        if old is not None:
            casting.release(old)

    def casting(self) -> bool:
        return self._renderer is not None

    def _start_media(self) -> None:
        """Open self._url now, or once a worker has ended the old input."""
        self._poll.stop()
        self._set_seekable(False)
        self._ever_played = False
        self._shown_due = self._shown = False  # black until this open's picture shows
        self._frozen.restart()
        self._sound.restart()
        self._last_time = -1
        self._audio_due = self._mute_wanted is not None or self._volume_wanted is not None
        self._set_state(PlaybackState.OPENING)
        reset_vout, self._vout_reset_due = self._vout_reset_due, False
        self._stop_owed = False
        if self._job is not None:
            self._start_wanted = True  # a burst of zaps opens only the newest
            if reset_vout and self._job is _Job.DETACH:
                self._stop_owed = True
        elif self._has_input or (reset_vout and self._engaged):
            self._start_wanted = True
            self._run_job(_Job.STOP if reset_vout else _Job.DETACH)
        elif self._closing_relays:
            self._start_wanted = True  # once the old film relay's connection is closed
        else:
            self._open()

    def _open(self) -> None:
        """set_media and play on the GUI thread: only while libVLC holds no input to join."""
        self._clock_step = None  # this media's own steps from here
        relay = self._relay
        media = self._instance.media_new(relay.leader_url if relay is not None else self._url)
        options = list(self._options)
        if self._software and self._hardware:
            options += software_options()
        if self._paused_open:
            options.append(":start-paused")  # 2.9: paused on its first picture (play_through)
        for option in options:
            media.add_option(option)
        self._player.set_media(media)
        media.release()
        if self._rate is not None:
            self._player.set_rate(self._rate)
            self._rate = None
        self._engaged = True
        self._opened.start()
        self._stall_clock.start()
        if self._renderer_due or self._renderer is not None:
            self._player.set_renderer(self._renderer)  # before the play, as libVLC wants it
            self._renderer_due = False
        if self._player.play() == -1:
            self._fail(tr("VLC could not start playback"))  # i18n: error toast
            return
        self._has_input = True
        if self._audio_delay_ms:  # the new input exists now and starts at zero
            self._player.audio_set_delay(self._audio_delay_ms * 1000)
        if self._subtitle_delay_ms:
            self._player.video_set_spu_delay(self._subtitle_delay_ms * 1000)
        self._shown_due = True  # pictureShown once its video output appears
        self._ratio_known = False  # (the last media's shape stays until this one's is read)
        self._stream_turned = False  # (the last one's turn was its own)
        if self._picture_wanted():
            self._apply_picture()  # the player's, for a new video output
            self._picture_due = True  # and again for a kept one, once it is this media's
        self._ratio_read.invalidate()  # read as soon as its picture plays
        self._spu_files, self._spu_known, self._spu_waiting = {}, set(), []
        self._media_files = set()
        self._files_due = bool(self._subtitle_files)  # added once it plays
        self._tracks_due = set(self._tracks_wanted)  # chosen again once it plays
        self._poll.start()
        self._watch_audio()

    def _end_input(self) -> None:
        """Stop libVLC's input and outputs on a worker; nothing to do if none is open."""
        self._start_wanted = False
        if self._job is not None:
            self._stop_owed = self._job is _Job.DETACH
        elif self._engaged:
            self._run_job(_Job.STOP)

    def _run_job(self, job: _Job) -> None:
        self._job = job
        self._job_token += 1
        self._runner.run_worker(
            _PlayerJob(self._player, job),
            self._job_done,
            self._job_failed,
            context=self._job_token,
        )

    def _job_failed(self, token: int, message: str) -> None:
        logger.warning("Ending the stream in libVLC failed: %s", message)
        self._job_done(token)

    def _job_done(self, token: int, _payload: object = None) -> None:
        """On the GUI thread, after the worker has let go of the player."""
        if self._job is None or token != self._job_token:
            return
        job, self._job = self._job, None
        self._has_input = False
        if job is _Job.STOP:
            self._engaged = False
        if self._released:
            if self._engaged:  # a DETACH: close the kept outputs on a worker too, then release
                self._run_job(_Job.STOP)
            else:
                self._release_player()
        elif self._start_wanted:
            if self._stop_owed and job is _Job.DETACH:
                self._stop_owed = False
                self._run_job(_Job.STOP)
            elif not self._closing_relays:  # else once they are closed (_watch_relays)
                self._start_wanted = False
                self._open()
        elif self._stop_owed:
            self._stop_owed = False
            self._run_job(_Job.STOP)
        if not self._released and not self.holds_input():
            self.inputEnded.emit()

    def _retire_relay(self) -> None:
        """2.9: stop the film relay this playback opened through; until its provider connection
        is closed it holds the input (`holds_input`) and no media opens."""
        relay, self._relay = self._relay, None
        if relay is None:
            return
        relay.stop()  # never blocks: its threads close the connection
        if not relay.closed():
            self._closing_relays.append(relay)
            self._relay_watch.start()

    def _watch_relays(self) -> None:
        self._closing_relays = [r for r in self._closing_relays if not r.closed()]
        if self._closing_relays:
            return
        self._relay_watch.stop()
        if self._released:
            return
        if self._start_wanted and self._job is None and not self._has_input:
            self._start_wanted = False
            self._open()
        if not self.holds_input():
            self.inputEnded.emit()

    def _cancel_pending(self) -> None:
        """Cancel delayed work (audio restore, restart) belonging to the old media."""
        self._restore_timer.stop()
        self._restart_timer.stop()
        self._audio_timer.stop()
        self._pending_track = None

    def _set_seekable(self, seekable: bool) -> None:
        if seekable != self._seekable:
            self._seekable = seekable
            self.seekableChanged.emit(seekable)

    def stop(self) -> None:
        if self._released:
            return
        self._held = False
        self._poll.stop()
        self._cancel_pending()
        self._start_ms = None
        self._paused_open = False
        self._retire_relay()
        self._end_input()
        self._set_seekable(False)
        self._set_state(PlaybackState.IDLE)

    def toggle_pause(self) -> None:
        self._held = False  # the viewer's pause from here
        self._paused_open = False  # 2.9: and theirs over a film opening again paused
        if self._player_free():
            self._player.pause()

    def set_paused(self, paused: bool) -> None:
        self._held = False
        self._paused_open = False
        if self._player_free():
            self._player.set_pause(1 if paused else 0)

    def hold(self, held: bool) -> None:
        """Pause VLC for the time-shift pipeline while its source owes media (2.8.8), or play
        it again. Reported as BUFFERING, never PAUSED: the viewer did not pause, and VLC
        waiting for media is what buffering says. VLC run dry instead (libVLC 3 says Playing,
        its clock standing still) drops pictures and sound when the media comes."""
        if held == self._held:
            return
        self._held = held
        if self._player_free():
            self._player.set_pause(1 if held else 0)
        if held and self._state is PlaybackState.PLAYING:
            self._set_state(PlaybackState.BUFFERING)
        elif not held:
            self._frozen.restart()  # its pictures come again from here
            self._sound.restart()

    def seek(self, ms: int) -> None:
        if self.is_seekable():
            self._player.set_time(max(0, int(ms)))
            self._frozen.restart()  # the decoder starts again where the seek lands
            self._sound.restart()

    def seek_relative(self, ms: int) -> None:
        self.seek(self.time_ms() + ms)

    def set_rate(self, rate: float) -> None:
        if self._released:
            return
        if self._job is not None:
            self._rate = float(rate)  # for the media that opens next
            return
        self._player.set_rate(float(rate))

    # Volume and mute take only the audio output's locks, never the input lock: libVLC lets
    # interfaces call them from any thread, so they stay live while a job runs. Without an
    # audio output libVLC drops them: what was asked for is applied again (module docstring).
    def volume(self) -> int:
        if self._released:
            return 0
        if self._volume_wanted is not None:
            return self._volume_wanted
        value = int(self._player.audio_get_volume())
        if value >= 0:
            self._volume_seen = value
        return self._volume_seen  # without an audio output, the last level one reported

    def set_volume(self, value: int) -> None:
        if self._released:
            return
        self._volume_wanted = max(0, min(100, int(value)))
        self._audio_due = True
        self._player.audio_set_volume(self._volume_wanted)
        self._watch_audio()

    def toggle_mute(self) -> bool:
        if self._released:
            return False
        muted = self._mute_wanted
        if muted is None:
            muted = int(self._player.audio_get_mute()) > 0  # -1: no audio output, not muted
        self.set_muted(not muted)
        return not muted

    def set_muted(self, muted: bool) -> None:
        if self._released:
            return
        self._mute_wanted = bool(muted)
        self._audio_due = True
        self._player.audio_set_mute(self._mute_wanted)
        self._watch_audio()

    def _watch_audio(self) -> None:
        """Look for the audio output often while the wanted mute/volume wait for it."""
        if self._audio_due and self._has_input and not self._released:
            self._audio_watch.start()
            self._audio_timer.start()

    def _look_for_audio(self) -> None:
        if self._released or not self._audio_due or not self._has_input:
            return  # applied, or no media: the next one's open looks again
        if self._player_free():
            self._apply_audio()
        if self._audio_due and self._audio_watch.elapsed() < _AUDIO_WATCH_MS:
            self._audio_timer.start()

    def _apply_audio(self) -> None:
        """Apply the wanted mute and volume once this media's audio output is open."""
        if not self._audio_due or int(self._player.audio_get_mute()) < 0:
            return
        self._audio_due = False
        if self._volume_wanted is not None:
            self._player.audio_set_volume(self._volume_wanted)
        if self._mute_wanted is not None:
            self._player.audio_set_mute(self._mute_wanted)

    def audio_tracks(self) -> list[tuple[int, str]]:
        if not self._player_free():
            return []
        descriptions = self._player.audio_get_track_description() or []
        return [(int(i), self._decode(n)) for i, n in descriptions]

    def audio_track_info(self) -> list[AudioTrackInfo]:
        """What the media playing says of its audio tracks: each one's language, codec and
        channels, as libVLC has read them so far ([] when nothing plays)."""
        if vlc is None or not self._player_free() or not self._has_input:
            return []
        media = self._player.get_media()
        if media is None:
            return []
        try:
            return _audio_info(media)
        finally:
            media.release()

    def set_audio_track(self, track_id: int) -> None:
        """Play audio track `track_id`, and the same one in each media opened after it."""
        if self._player_free():
            self._player.audio_set_track(int(track_id))
            self._want_track("audio", int(track_id), self.audio_tracks())

    def audio_track(self) -> int:
        """The audio track playing (-1: none, or no media)."""
        if not self._player_free() or not self._has_input:
            return -1
        return int(self._player.audio_get_track())

    def audio_delay(self) -> int:
        """How many milliseconds the sound plays after the picture (before it: negative)."""
        return self._audio_delay_ms

    def set_audio_delay(self, ms: int) -> None:
        """Play the sound `ms` milliseconds after the picture (before it when negative): the
        media playing now and every one this player opens after it, until set again."""
        if self._released:
            return
        self._audio_delay_ms = int(ms)
        if self._has_input and self._player_free():
            self._player.audio_set_delay(self._audio_delay_ms * 1000)

    def subtitle_tracks(self) -> list[tuple[int, str]]:
        """(id, name) of each subtitle track, -1 for none; a file's is named after the file."""
        if not self._player_free():
            return []
        descriptions = [(int(i), n) for i, n in self._player.video_get_spu_description() or []]
        if self._spu_waiting:
            self._name_files([i for i, _ in descriptions])
        return [
            (i, self._spu_files[i][1] if i in self._spu_files else self._decode(n))
            for i, n in descriptions
        ]

    def set_subtitle_track(self, track_id: int) -> None:
        """Show subtitle track `track_id` (-1: none), and the same in each media opened after
        it (a file's track: its file, chosen again as it is added)."""
        if self._player_free():
            self._player.video_set_spu(int(track_id))
            chosen = self._spu_files.get(int(track_id))
            self._subtitle_on = chosen[0] if chosen is not None else None
            if chosen is not None:
                self._tracks_wanted.pop("spu", None)
                self._tracks_due.discard("spu")
            else:
                self._want_track("spu", int(track_id), self._own_subtitles())

    def subtitle_track(self) -> int:
        """The subtitle track shown (-1: none, or no media)."""
        if not self._player_free() or not self._has_input:
            return -1
        return int(self._player.video_get_spu())

    def subtitle_file(self) -> Optional[str]:
        """The subtitle file whose track is chosen (None: none), from the moment it is added:
        libVLC lists its track a little later."""
        return self._subtitle_on

    def subtitle_delay(self) -> int:
        """How many milliseconds the subtitles show after the picture (before it: negative)."""
        return self._subtitle_delay_ms

    def set_subtitle_delay(self, ms: int) -> None:
        """Show the subtitles `ms` milliseconds after the picture (before it when negative):
        this media's, and every one this player opens after it, until set again."""
        if self._released:
            return
        self._subtitle_delay_ms = int(ms)
        if self._has_input and self._player_free():
            self._player.video_set_spu_delay(self._subtitle_delay_ms * 1000)

    def add_subtitle_file(self, path: str) -> bool:
        """Show the subtitle file at `path` with what plays, chosen; False when nothing plays,
        it cannot be read or libVLC refused it. Its track takes the file's name once libVLC has
        read it; a file this media has already is chosen again."""
        if vlc is None or not self._has_input or not self._player_free():
            return False
        file = str(Path(path).absolute())
        if file in self._media_files:
            tracks = [i for i, (added, _name) in self._spu_files.items() if added == file]
            if tracks:
                self._player.video_set_spu(tracks[-1])
            self._subtitle_on = file
            return True
        if not _readable(file):
            logger.info("Can't read the subtitle file %s", Path(file).name)
            return False
        if not self._add_file(file, select=True):
            return False
        self._subtitle_files = [f for f in self._subtitle_files if f != file] + [file]
        self._subtitle_on = file
        self._tracks_wanted.pop("spu", None)  # the file is the subtitles chosen
        self._tracks_due.discard("spu")
        return True

    def clear_subtitles(self) -> None:
        """Another title: no subtitle file, and the subtitles in sync, from its first media."""
        self._subtitle_files, self._subtitle_on, self._files_due = [], None, False
        self._spu_files, self._spu_waiting = {}, []
        if self._subtitle_delay_ms and self._has_input and self._player_free():
            self._player.video_set_spu_delay(0)
        self._subtitle_delay_ms = 0

    def forget_tracks(self, *, keep_language: bool = False) -> None:
        """Another title: the tracks chosen are not chosen again; `keep_language` (the next
        episode of a series): a track of the same language is, where the media has one (and
        subtitles turned off stay off)."""
        if not keep_language:
            self._tracks_wanted, self._tracks_due = {}, set()
            return
        self._tracks_wanted = {
            kind: (track, name, True)
            for kind, (track, name, _by_language) in self._tracks_wanted.items()
            if _language(name) or track < 0
        }
        self._tracks_due &= set(self._tracks_wanted)

    def chosen_tracks(self) -> dict[str, tuple[int, str]]:
        """The media's own tracks chosen ("audio", "spu"; -1: subtitles off), as chosen again
        in each media this player opens: (id, libVLC's name). A subtitle file is none of them."""
        return {kind: (track, name) for kind, (track, name, _l) in self._tracks_wanted.items()}

    def want_tracks(
        self, chosen: Mapping[str, tuple[int, str]], *, by_language: bool = False
    ) -> None:
        """Choose these tracks once the next media plays, as if chosen in the one before (a
        title's kept choice, services.track_memory; `by_language`: another episode's)."""
        for kind, (track, name) in chosen.items():
            if kind in ("audio", "spu"):
                self._tracks_wanted[kind] = (int(track), str(name), by_language)

    def _want_track(self, kind: str, track: int, tracks: list[tuple[int, str]]) -> None:
        name = next((n for i, n in tracks if i == track), "")
        self._tracks_wanted[kind] = (track, name, False)
        self._tracks_due.discard(kind)  # chosen in this media now

    def _own_subtitles(self) -> list[tuple[int, str]]:
        """The media's own subtitle tracks (not the files'), with libVLC's names."""
        descriptions = self._player.video_get_spu_description() or []
        return [(int(i), self._decode(n)) for i, n in descriptions if int(i) not in self._spu_files]

    def _choose_tracks(self) -> None:
        """This media plays: the tracks the viewer chose before are chosen in it once they
        show (the subtitles only while no file is chosen); not seen in time: VLC's stay."""
        for kind in sorted(self._tracks_due):
            track, name, by_language = self._tracks_wanted[kind]
            found: Optional[int]
            if kind == "audio":
                if self._pending_track is not None:
                    continue  # the sound's track is being cycled: after it
                found = _matching_track(self.audio_tracks(), track, name, by_language)
                if found is not None and found != int(self._player.audio_get_track()):
                    self._player.audio_set_track(found)
            elif self._subtitle_on is not None:
                found = -2  # a file's track is chosen: never another over it
            else:
                found = _matching_track(self._own_subtitles(), track, name, by_language)
                if found is not None and found != int(self._player.video_get_spu()):
                    self._player.video_set_spu(found)
                if found == -1:
                    found = None  # off: a default track that shows late is turned off too
            if found is not None or self._playing_clock.elapsed() > _TRACK_WAIT_MS:
                self._tracks_due.discard(kind)

    def _add_file(self, path: str, *, select: bool) -> bool:
        name = Path(path).name
        if not self._spu_waiting:  # the tracks there now are not the file's
            ids = self._player.video_get_spu_description() or []
            self._spu_known = {int(i) for i, _ in ids}
            self._spu_wait.start()
        if self._player.add_slave(vlc.MediaSlaveType.subtitle, Path(path).as_uri(), select) != 0:
            logger.info("libVLC did not take the subtitle file %s", name)
            return False
        self._media_files.add(path)
        self._spu_waiting.append((path, name, select))
        return True

    def _name_files(self, ids: list[int]) -> None:
        """Tell the files' tracks among the tracks that came since they were added; a media's
        own track may show late too (a live stream's), and libVLC names both alike ("Track 2
        - [English]" for a file named *.en.srt). The file added chosen last takes the track
        libVLC chose as it came, never another; the others pair in order, once exactly as
        many new tracks came as they are."""
        new = sorted(i for i in ids if i >= 0 and i not in self._spu_known)
        waiting = self._spu_waiting
        picked = next((file for file in reversed(waiting) if file[2]), None)
        pairs: list[tuple[tuple[str, str, bool], int]] = []
        if picked is not None and new:
            chosen = int(self._player.video_get_spu())
            if chosen in new:
                pairs.append((picked, chosen))
                new.remove(chosen)
        others = [file for file in waiting if file is not picked]
        if others and len(new) == len(others):
            pairs += list(zip(others, new))
        for file, track in pairs:
            self._spu_files[track] = (file[0], file[1])
            self._spu_known.add(track)
        paired = [file for file, _track in pairs]
        self._spu_waiting = [file for file in waiting if file not in paired]
        if self._spu_waiting and self._spu_wait.elapsed() > _SUBTITLE_NAME_WAIT_MS:
            self._spu_waiting = []  # never came: libVLC's own names stay

    def _replay_files(self) -> None:
        """A reopened media plays: its files again, the chosen one chosen, each once (one may
        have been added since it opened); a file gone meanwhile is forgotten."""
        self._files_due = False
        kept = []
        for path in self._subtitle_files:
            if not _readable(path):
                logger.info("The subtitle file %s is gone", Path(path).name)
                continue
            kept.append(path)
            if path not in self._media_files:
                self._add_file(path, select=path == self._subtitle_on)
        self._subtitle_files = kept
        if self._subtitle_on not in kept:
            self._subtitle_on = None

    @staticmethod
    def _decode(name) -> str:
        return name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)

    # --- the picture (2.3) -------------------------------------------------------------
    def aspect(self) -> str:
        """The picture's shape: services.picture's AUTO, WIDE, STANDARD or FILL."""
        return self._aspect

    def set_aspect(self, aspect: str) -> None:
        """Show this media and every one after it in `aspect`'s shape, until set again."""
        if self._released or aspect not in picture.ASPECTS or aspect == self._aspect:
            return
        self._aspect = aspect
        self._shape_timer.stop()
        self._set_picture()

    def picture_ratio(self) -> Optional[float]:
        """The shape (width / height) the picture shows in: 16:9 or 4:3 when stretched to one,
        the stream's own with Auto (the last media's until this one's picture is known, None
        before any), None with Fill (cropped to its surface's shape, it fits any). Read from
        libVLC's track list while a picture plays, at most every _RATIO_READ_MS once known
        (_RATIO_LOOK_MS before)."""
        if self._aspect == picture.AUTO:
            self._read_stream_ratio()
        return picture.shown_ratio(self._aspect, self._stream_ratio)

    def _read_stream_ratio(self) -> None:
        if vlc is None or not self._player_free() or not self._has_input:
            return
        if not self._ever_played or self._state not in (
            PlaybackState.PLAYING,
            PlaybackState.PAUSED,
        ):
            return  # no picture yet (or none now): what was read stays
        clock = self._ratio_read
        every = _RATIO_READ_MS if self._ratio_known else _RATIO_LOOK_MS
        if clock.isValid() and clock.elapsed() < every:
            return
        clock.start()
        media = self._player.get_media()
        if media is None:
            return
        try:
            ratio, turned = _stream_shape(media)
        finally:
            media.release()
        if ratio is not None:
            self._stream_ratio, self._ratio_known = ratio, True
            self._stream_turned = turned
            if self._box_aspect() != self._box_fit:
                self._set_picture()  # its box is filled now (or no more: another shape)

    def set_video_size(self, width: int, height: int) -> None:
        """The surface this player draws into is `width` × `height`: Fill's crop follows it."""
        if self._released or (width, height) == self._video_size:
            return
        self._video_size = (int(width), int(height))
        if self._aspect == picture.FILL:
            self._shape_timer.start()  # once the resize stops

    def set_box_size(self, size: Optional[tuple[int, int]]) -> None:
        """The picture shows in a picture in picture's box `size` (width, height in device
        pixels; None: in none, the large view): while the box has the picture's shape, libVLC
        is given the box's own, a moment after a resize stops (the module docstring)."""
        if self._released or size == self._box_size:
            return
        self._box_size = None if size is None else (int(size[0]), int(size[1]))
        self._shape_timer.start()

    def deinterlace(self) -> str:
        return self._deinterlace

    def set_deinterlace(self, choice: str) -> bool:
        """Deinterlace this media and every one after it: services.picture's AUTO or OFF.
        False when Auto cannot come back to this player (libVLC was given off: it stays
        until QiTV starts again)."""
        if self._released or choice not in picture.DEINTERLACING:
            return False
        self._deinterlace = choice
        if choice == picture.AUTO:
            return not self._deinterlace_set  # libVLC keeps what it was given last
        self._deinterlace_set = True
        self._set_picture()
        return True

    def _set_picture(self) -> None:
        """Set the shape and deinterlacing now, or, while a worker ends an input, as the next
        media opens."""
        if self._player_free():
            self._apply_picture()
            # A video output this media takes over yet (a kept one) is set once it has it.
            self._picture_due = self._picture_due or self._has_input

    def _picture_wanted(self) -> bool:
        """Something to give libVLC: a shape or deinterlacing asked for, or one given before
        (a video output it keeps would keep it)."""
        return self._picture_set or self._aspect != picture.AUTO or self._deinterlace_set

    def _apply_shape(self) -> None:
        if self._aspect != picture.FILL and self._box_aspect() == self._box_fit:
            return  # (nothing for libVLC: no crop follows the surface, its box is as it was)
        if self._player_free():
            self._apply_picture()
        else:
            self._shape_timer.start()  # a worker ends an input: once it has let go

    def _box_aspect(self) -> Optional[str]:
        """libVLC's aspect ratio that has the picture fill its box (None: the viewer's own): in
        a box shaped for it, its shape read from this media (with Auto), not turned."""
        if self._box_size is None or self._stream_turned:
            return None
        if self._aspect == picture.AUTO and not self._ratio_known:
            return None
        shown = picture.shown_ratio(self._aspect, self._stream_ratio)
        return picture.box_aspect(shown, *self._box_size)

    def _apply_picture(self) -> None:
        """libVLC's aspect ratio, crop and deinterlacing, as asked for (only while no worker
        holds the player's input: libVLC takes its input lock to reach the video outputs)."""
        self._picture_set = True
        aspect, crop = picture.shape_args(self._aspect, *self._video_size)
        self._box_fit = self._box_aspect()
        if self._box_fit is not None:
            aspect, crop = self._box_fit, None  # its box's own shape: filled to the last pixel
        self._player.video_set_aspect_ratio(aspect)
        self._player.video_set_crop_geometry(crop)
        if self._deinterlace_set:
            self._player.video_set_deinterlace(None)

    def video_stats(self) -> dict[str, Any]:
        """What the statistics overlay shows of the media playing ({} when none): its video and
        audio codec (libVLC's four-character codes), size and frame rate, sample rate, the
        pictures decoded, shown and lost (dropped for coming too late), the bitrates read and
        demuxed (kb/s), and whether it decodes in hardware ("hardware": VLC may, "software",
        or "froze": back to software after a frozen picture)."""
        if vlc is None or not self._player_free() or not self._has_input:
            return {}
        media = self._player.get_media()
        if media is None:
            return {}
        try:
            stats: dict[str, Any] = {}
            counters = vlc.MediaStats()
            if media.get_stats(counters):
                stats.update(
                    decoded=int(counters.decoded_video),
                    shown=int(counters.displayed_pictures),
                    lost=int(counters.lost_pictures),
                    input_kbps=float(counters.input_bitrate) * picture.KBPS_PER_UNIT,
                    demux_kbps=float(counters.demux_bitrate) * picture.KBPS_PER_UNIT,
                )
            stats.update(_track_stats(media))
        finally:
            media.release()
        if not self._hardware:
            stats["decoding"] = "software"
        else:
            stats["decoding"] = "froze" if self._software else "hardware"
        return stats

    def has_video_track(self) -> Optional[bool]:
        """The media playing has a video track (True) or only sound (False: a song, a radio
        channel); None until known (nothing plays, it has not played yet, libVLC lists no
        track yet) and while a worker ends an input. Read from libVLC's track list each time
        (a cheap read on the GUI thread, as `video_stats`): a channel's picture may come or go."""
        if vlc is None or not self._player_free() or not self._has_input or not self._ever_played:
            return None
        media = self._player.get_media()
        if media is None:
            return None
        try:
            found = _track_stats(media)
        finally:
            media.release()
        if "video_codec" in found:
            return True
        if "audio_codec" in found:
            return False
        return None

    def tags(self) -> dict[str, Any]:
        """The tags of the media playing as libVLC read them (song_facts.song_tags: every key,
        "" or None where it says nothing; all of them so while nothing plays). A cheap read on
        the GUI thread: a file's tags and its embedded picture's art URL (a file:// one in
        libVLC's art cache) are there once it plays, a stream's song (`now_playing`) as it
        changes."""
        if vlc is None or not self._player_free() or not self._has_input:
            return song_tags({})
        media = self._player.get_media()
        if media is None:
            return song_tags({})
        try:
            meta = {name: media.get_meta(getattr(vlc.Meta, name)) for name in META_KEYS}
            duration = int(media.get_duration() or 0)
            mrl = media.get_mrl() or ""
        finally:
            media.release()
        return song_tags(meta, stand_ins=stand_in_names(mrl, self._url), duration_ms=duration)

    def release(self) -> None:
        """Release the player; with an input still open, after a worker has stopped it.

        The TV window stops first and waits for background threads, so its release finds
        the player stopped and frees it here and now.
        """
        if self._released:
            return
        self._released = True
        if self._renderer is not None:
            casting.release(self._renderer)
            self._renderer = None
        self._poll.stop()
        self._shape_timer.stop()
        self._cancel_pending()
        self._retire_relay()
        self._relay_watch.stop()
        self._start_wanted = self._stop_owed = False
        if self._job is not None:
            return  # _job_done stops (after a DETACH) and releases it
        if self._engaged:
            self._run_job(_Job.STOP)  # _job_done releases it
            return
        self._release_player()

    def _release_player(self) -> None:
        try:
            self._player.release()
        except Exception as e:
            logger.debug("Releasing the media player failed: %s", e)

    # --- polling ----------------------------------------------------------------------
    def _set_state(self, state: PlaybackState) -> None:
        if state is not self._state:
            self._state = state
            self.stateChanged.emit(state.value)

    def _fail(self, message: str) -> None:
        # Stop libVLC too: after an open timeout it keeps connecting, and would otherwise
        # play behind the error and hold one of the provider's connections.
        self._poll.stop()
        self._cancel_pending()
        self._retire_relay()
        self._end_input()
        self._set_seekable(False)
        self._set_state(PlaybackState.ERROR)
        self.errorOccurred.emit(message)

    def _tick(self) -> None:
        if not self._player_free():
            return
        state = _map_state(self._player.get_state())
        if state is PlaybackState.ERROR:
            self._fail(tr("The stream could not be played"))  # i18n: error toast
            return
        if state is PlaybackState.ENDED:
            if not self._ever_played:
                self._fail(tr("The stream could not be opened"))  # i18n: error toast
                return
            self._poll.stop()
            self._retire_relay()  # 2.9: the title ended: its film relay's cache and threads go
            self._set_state(PlaybackState.ENDED)
            self.ended.emit()
            return
        if state is PlaybackState.IDLE and self._state is PlaybackState.OPENING:
            state = PlaybackState.OPENING  # libVLC reports NothingSpecial briefly after play()
        if self._held and state in (PlaybackState.PLAYING, PlaybackState.PAUSED):
            # Held (2.8.8): libVLC says Playing until a pause asked while it starves applies.
            state = PlaybackState.BUFFERING
        if state in (PlaybackState.PLAYING, PlaybackState.PAUSED):
            if not self._ever_played:
                self._playing_clock.start()
            self._ever_played = True
        self._set_state(state)
        if not self._player_free():
            # A slot stopped or replaced the media as its state changed: a job joins the input
            # now, and what follows (has_vout among it) takes the input's lock.
            return
        if state is PlaybackState.PLAYING:
            self._apply_audio()
            if self._files_due:
                self._replay_files()
            if self._tracks_due:
                self._choose_tracks()
        if (self._picture_due or self._shown_due) and int(self._player.has_vout() or 0) > 0:
            if self._picture_due:
                self._picture_due = False
                self._apply_picture()
            if self._shown_due:  # only once per open (a shape set later re-arms _picture_due)
                self._shown_due, self._shown = False, True
                self.pictureShown.emit()
        if self._spu_waiting:
            self.subtitle_tracks()  # names the files' tracks once they show
        if state in (PlaybackState.OPENING, PlaybackState.BUFFERING) and not self._ever_played:
            if self._opened.elapsed() > self._open_timeout_ms:
                self._fail(tr("Timed out opening the stream"))  # i18n: error toast
            return
        seekable = self.is_seekable()
        self._set_seekable(seekable)
        # A film opened paused (2.9, play_through) goes to its position while paused.
        paused_open = self._paused_open and state is PlaybackState.PAUSED
        if self._start_ms is not None and (state is PlaybackState.PLAYING or paused_open):
            if seekable:
                target = self._start_ms
                length = self.length_ms()
                if length > 0:
                    target = max(0, min(target, length - _RESUME_END_MARGIN_MS))
                self._player.set_time(target)
                self._frozen.restart()
                self._sound.restart()
                self._start_ms = None
            elif self._playing_clock.elapsed() > _RESUME_GIVE_UP_MS:
                logger.debug("Dropping the resume position: the media is not seekable")
                self._start_ms = None
        if self._paused_open and self._start_ms is None and state in _OPENED:
            self._paused_open = False  # it opened (and is where it was): later opens as ever
        if state in (PlaybackState.PLAYING, PlaybackState.PAUSED):
            self.positionChanged.emit(self.time_ms(), self.length_ms())
        if self._watch_picture(state):
            return  # it decodes in software now
        if self._watch_sound(state):
            return  # it opens again
        self._watch_stall(state)

    def _watch_sound(self, state: PlaybackState) -> bool:
        """A time-shift stream whose sound stopped while its pictures play (2.8.8,
        `services.sound_watch`): its audio track is cycled, then, if that brought no sound,
        LiveSession opens it again where it plays (`soundLost`). True when it said so. (A
        direct live stream has the stall watch, which cycles the track too.)"""
        if self._kind is not PlayKind.LIVE_PIPELINE:
            return False
        counters = self._counters()
        if counters is None:
            return False
        has_audio = self._pending_track is None and int(self._player.audio_get_track()) >= 0
        verdict = self._sound.update(
            self._clock(), state is PlaybackState.PLAYING, counters, has_audio
        )
        if verdict == "cycle":
            logger.info("The sound stopped while the picture played; restarting the sound track")
            self._pending_track = self._player.audio_get_track()
            self._player.audio_set_track(-1)
            self._restore_timer.start()
            return False
        if verdict != "reopen":
            return False
        logger.info("The sound did not come back; opening the stream again where it plays")
        self.soundLost.emit()
        return True

    def _watch_picture(self, state: PlaybackState) -> bool:
        """With hardware decoding, a picture that stands still while the sound plays sends
        the stream to software (module docstring); True when it did."""
        if not self._hardware or self._software:
            return False
        counters = self._counters()
        playing = state is PlaybackState.PLAYING and self._can_show()
        if counters is None or not self._frozen.update(self._clock(), playing, counters):
            return False
        self._software = True
        self._froze_url = self._url
        logger.info(
            "The picture stood still while the sound played (hardware decoding): "
            "this %s decodes in software from now",
            "time-shift stream" if self._kind is PlayKind.LIVE_PIPELINE else "stream",
        )
        if self._kind is not PlayKind.LIVE_PIPELINE:  # LiveSession reopens its own
            start = self.time_ms() if self._seekable and self.length_ms() > 0 else 0
            self._cancel_pending()  # what waited for the old media (an audio track restore)
            self._start_ms = start or None  # a film where it plays
            self._start_media()
        self.pictureFroze.emit()
        return True

    def _can_show(self) -> bool:
        """Pictures could show: the app runs on a window system (`display_exists`), VLC has a
        video output for this media, or it made one for an earlier media of this player.
        A decoder that sends no picture gets no output (VideoToolbox at a tune into intra
        refresh, also in a real window): with a window system that is the decoder's doing,
        so it is judged from the first tune. Offscreen (the smoke, CI) VLC can make no output
        at all ("video output creation failed"), whatever the decoder does: only once one
        existed does a stream there count as frozen."""
        if int(self._player.has_vout() or 0) > 0:
            self._had_vout = True
        if self._had_vout:
            return True
        # The smoke test judges a stream without an output only once one existed: CI's
        # macOS smoke runs the packaged app on the real cocoa platform, but libVLC never
        # opens a video display in that VM, so a window system there still shows nothing
        # (CI run 39173463876 sent a time-shift stream to software, and its reopen broke
        # the Go live check). A viewer's app judges a first tune without a picture.
        return display_exists() and os.environ.get(SMOKE_ENV) != "1"

    def _counters(self) -> Optional[Counters]:
        """This media's statistics from libVLC (the player's media and its input item: never
        the input lock a job may hold, and only called while none runs)."""
        media = self._player.get_media()
        if media is None:
            return None
        try:
            stats = vlc.MediaStats()
            if not media.get_stats(stats):
                return None
            return Counters(
                int(stats.displayed_pictures),
                int(stats.lost_pictures),
                int(stats.decoded_video),
                int(stats.played_abuffers),  # decoded audio may be dropped (a seek's preroll)
                int(stats.decoded_audio),
            )
        finally:
            media.release()

    def _watch_stall(self, state: PlaybackState) -> None:
        if self._kind not in (PlayKind.LIVE, PlayKind.UNKNOWN):
            return
        current = self.time_ms()
        if current <= 0 and self._last_time <= 0:
            # v1.13.8 guard: a stream that has not reported a clock yet is not stalled.
            self._last_time = current
            self._stall_clock.restart()
            return
        if (
            state not in (PlaybackState.PLAYING, PlaybackState.BUFFERING)
            or current != self._last_time
        ):
            if (
                self._stalls
                and state is PlaybackState.PLAYING
                and current != self._last_time
                and self._since_stall.elapsed() >= _STALL_BUDGET_RESET_MS
            ):
                logger.info("Playback recovered; the stall budget is reset")
                self._stalls, self._restarted = 0, False
            self._last_time = current
            self._stall_clock.restart()
            return
        if self._stall_clock.elapsed() < self._stall_ms:
            return
        self._stall_clock.restart()
        self._since_stall.start()
        self._stalls += 1
        if self._stalls <= _STALL_AUDIO_RETRIES:
            logger.warning("Playback stalled (attempt %d); cycling the audio track", self._stalls)
            self._pending_track = self._player.audio_get_track()
            self._player.audio_set_track(-1)
            self._restore_timer.start()
        elif not self._restarted:
            logger.warning("Playback stalled again; restarting the stream")
            self._restarted = True
            self._poll.stop()
            self._end_input()
            self._restart_timer.start()  # _start_media waits for the stop if it is still running

    def _restore_audio(self) -> None:
        if not self._player_free() or self._pending_track is None:
            return
        track, self._pending_track = self._pending_track, None
        self._player.audio_set_track(track)

    def _restart_stream(self) -> None:
        if self._released or self._url is None:
            return
        self._start_media()


class Session(Protocol):
    """What the TV shell uses of a playback session: PlaybackSession or NullSession."""

    stateChanged: Any
    positionChanged: Any
    errorOccurred: Any
    ended: Any
    seekableChanged: Any
    inputEnded: Any
    pictureFroze: Any
    soundLost: Any
    pictureShown: Any

    @property
    def url(self) -> Optional[str]: ...

    @property
    def kind(self) -> Optional[PlayKind]: ...

    @property
    def hardware(self) -> bool: ...

    def state(self) -> PlaybackState: ...

    def shows_picture(self) -> bool: ...

    def time_ms(self) -> int: ...

    def clock_step(self) -> Optional[tuple[float, int]]: ...

    def length_ms(self) -> int: ...

    def is_seekable(self) -> bool: ...

    def holds_input(self) -> bool: ...

    def relay(self) -> Any: ...

    def placed(self) -> bool: ...

    def play_through(self, relay: Any) -> bool: ...

    def request_vout_reset(self) -> None: ...

    def reopen(
        self,
        start_ms: Optional[int] = None,
        *,
        reset_vout: bool = False,
        keep_paused: bool = False,
    ) -> None: ...

    def cast_to(self, renderer: Any) -> None: ...

    def casting(self) -> bool: ...

    def decodes_in_software(self) -> bool: ...

    def max_height(self) -> int: ...

    def set_window(self, win_id: int) -> None: ...

    def play(
        self,
        url: str,
        *,
        kind: PlayKind,
        latency: str = "normal",
        user_agent: Optional[str] = None,
        start_ms: Optional[int] = None,
        referrer: Optional[str] = None,
        software: bool = False,
        max_height: int = 0,
        local: bool = False,
        relay: Any = None,
    ) -> None: ...

    def stop(self) -> None: ...

    def toggle_pause(self) -> None: ...

    def set_paused(self, paused: bool) -> None: ...

    def hold(self, held: bool) -> None: ...

    def seek(self, ms: int) -> None: ...

    def seek_relative(self, ms: int) -> None: ...

    def set_rate(self, rate: float) -> None: ...

    def volume(self) -> int: ...

    def set_volume(self, value: int) -> None: ...

    def toggle_mute(self) -> bool: ...

    def set_muted(self, muted: bool) -> None: ...

    def audio_tracks(self) -> list[tuple[int, str]]: ...

    def audio_track_info(self) -> list[AudioTrackInfo]: ...

    def set_audio_track(self, track_id: int) -> None: ...

    def audio_track(self) -> int: ...

    def audio_delay(self) -> int: ...

    def set_audio_delay(self, ms: int) -> None: ...

    def subtitle_tracks(self) -> list[tuple[int, str]]: ...

    def set_subtitle_track(self, track_id: int) -> None: ...

    def subtitle_track(self) -> int: ...

    def subtitle_file(self) -> Optional[str]: ...

    def subtitle_delay(self) -> int: ...

    def set_subtitle_delay(self, ms: int) -> None: ...

    def add_subtitle_file(self, path: str) -> bool: ...

    def clear_subtitles(self) -> None: ...

    def forget_tracks(self, *, keep_language: bool = False) -> None: ...

    def chosen_tracks(self) -> dict[str, tuple[int, str]]: ...

    def want_tracks(
        self, chosen: Mapping[str, tuple[int, str]], *, by_language: bool = False
    ) -> None: ...

    def aspect(self) -> str: ...

    def set_aspect(self, aspect: str) -> None: ...

    def set_video_size(self, width: int, height: int) -> None: ...

    def set_box_size(self, size: Optional[tuple[int, int]]) -> None: ...

    def picture_ratio(self) -> Optional[float]: ...

    def deinterlace(self) -> str: ...

    def set_deinterlace(self, choice: str) -> bool: ...

    def video_stats(self) -> dict[str, Any]: ...

    def has_video_track(self) -> Optional[bool]: ...

    def tags(self) -> dict[str, Any]: ...

    def release(self) -> None: ...


class NullSession(QObject):
    """A Session without libVLC: nothing plays, and every play explains why."""

    stateChanged = Signal(str)
    positionChanged = Signal(int, int)
    errorOccurred = Signal(str)
    ended = Signal()
    seekableChanged = Signal(bool)
    inputEnded = Signal()
    pictureFroze = Signal()
    soundLost = Signal()
    pictureShown = Signal()

    @property
    def url(self) -> Optional[str]:
        return None

    @property
    def kind(self) -> Optional[PlayKind]:
        return None

    @property
    def hardware(self) -> bool:
        return False

    def state(self) -> PlaybackState:
        return PlaybackState.IDLE

    def shows_picture(self) -> bool:
        return False

    def time_ms(self) -> int:
        return 0

    def clock_step(self) -> Optional[tuple[float, int]]:
        return None

    def length_ms(self) -> int:
        return 0

    def is_seekable(self) -> bool:
        return False

    def holds_input(self) -> bool:
        return False

    def decodes_in_software(self) -> bool:
        return False

    def max_height(self) -> int:
        return 0

    def set_window(self, win_id: int) -> None:
        pass

    def play(
        self,
        url: str,
        *,
        kind: PlayKind,
        latency: str = "normal",
        user_agent: Optional[str] = None,
        start_ms: Optional[int] = None,
        referrer: Optional[str] = None,
        software: bool = False,
        max_height: int = 0,
        local: bool = False,
        relay: Any = None,
    ) -> None:
        if relay is not None:
            relay.stop()
        self.errorOccurred.emit(translate(NO_VLC_MESSAGE))

    def relay(self) -> Any:
        return None

    def placed(self) -> bool:
        return False

    def play_through(self, relay: Any) -> bool:
        return False

    def request_vout_reset(self) -> None:
        pass

    def reopen(
        self,
        start_ms: Optional[int] = None,
        *,
        reset_vout: bool = False,
        keep_paused: bool = False,
    ) -> None:
        pass

    def cast_to(self, renderer: Any) -> None:
        pass

    def casting(self) -> bool:
        return False

    def stop(self) -> None:
        pass

    def toggle_pause(self) -> None:
        pass

    def set_paused(self, paused: bool) -> None:
        pass

    def hold(self, held: bool) -> None:
        pass

    def seek(self, ms: int) -> None:
        pass

    def seek_relative(self, ms: int) -> None:
        pass

    def set_rate(self, rate: float) -> None:
        pass

    def volume(self) -> int:
        return 0

    def set_volume(self, value: int) -> None:
        pass

    def toggle_mute(self) -> bool:
        return False

    def set_muted(self, muted: bool) -> None:
        pass

    def audio_tracks(self) -> list[tuple[int, str]]:
        return []

    def audio_track_info(self) -> list[AudioTrackInfo]:
        return []

    def set_audio_track(self, track_id: int) -> None:
        pass

    def audio_track(self) -> int:
        return -1

    def audio_delay(self) -> int:
        return 0

    def set_audio_delay(self, ms: int) -> None:
        pass

    def subtitle_tracks(self) -> list[tuple[int, str]]:
        return []

    def set_subtitle_track(self, track_id: int) -> None:
        pass

    def subtitle_track(self) -> int:
        return -1

    def subtitle_file(self) -> Optional[str]:
        return None

    def subtitle_delay(self) -> int:
        return 0

    def set_subtitle_delay(self, ms: int) -> None:
        pass

    def add_subtitle_file(self, path: str) -> bool:
        return False

    def clear_subtitles(self) -> None:
        pass

    def forget_tracks(self, *, keep_language: bool = False) -> None:
        pass

    def chosen_tracks(self) -> dict[str, tuple[int, str]]:
        return {}

    def want_tracks(
        self, chosen: Mapping[str, tuple[int, str]], *, by_language: bool = False
    ) -> None:
        pass

    def aspect(self) -> str:
        return picture.AUTO

    def set_aspect(self, aspect: str) -> None:
        pass

    def set_video_size(self, width: int, height: int) -> None:
        pass

    def set_box_size(self, size: Optional[tuple[int, int]]) -> None:
        pass

    def picture_ratio(self) -> Optional[float]:
        return None

    def deinterlace(self) -> str:
        return picture.AUTO

    def set_deinterlace(self, choice: str) -> bool:
        return True

    def video_stats(self) -> dict[str, Any]:
        return {}

    def has_video_track(self) -> Optional[bool]:
        return None

    def tags(self) -> dict[str, Any]:
        return song_tags({})

    def release(self) -> None:
        pass


def _track_stats(media: Any) -> dict[str, Any]:
    """The first video and audio track's codec, size, frame rate and sample rate, from libVLC's
    track list (read through python-vlc's MediaTrack up to its union, which python-vlc lays
    out as three pointers: the video or audio struct is the first, whatever the type)."""
    tracks = ctypes.POINTER(vlc.MediaTrack)()
    count = int(vlc.libvlc_media_tracks_get(media, ctypes.byref(tracks)) or 0)
    if count <= 0:
        return {}
    found: dict[str, Any] = {}
    try:
        array = ctypes.cast(tracks, ctypes.POINTER(ctypes.POINTER(vlc.MediaTrack) * count))
        for pointer in array.contents:
            track = pointer.contents
            fourcc = int(track.codec).to_bytes(4, "little").decode("latin-1")
            details = ctypes.cast(track.audio, ctypes.c_void_p)
            if track.type == vlc.TrackType.video and "video_codec" not in found:
                found["video_codec"] = fourcc
                if details.value:
                    video = ctypes.cast(details, ctypes.POINTER(vlc.VideoTrack)).contents
                    found["width"], found["height"] = int(video.width), int(video.height)
                    found["sar"] = (int(video.sar_num), int(video.sar_den))
                    # left_top and after: the picture's rows are its columns (turned)
                    found["rotated"] = int(video.orientation.value) >= _FIRST_TURNED
                    if video.frame_rate_den:
                        found["fps"] = video.frame_rate_num / video.frame_rate_den
            elif track.type == vlc.TrackType.audio and "audio_codec" not in found:
                found["audio_codec"] = fourcc
                if details.value:
                    audio = ctypes.cast(details, ctypes.POINTER(vlc.AudioTrack)).contents
                    found["audio_rate"] = int(audio.rate)
    finally:
        vlc.libvlc_media_tracks_release(
            ctypes.cast(tracks, ctypes.POINTER(ctypes.POINTER(vlc.MediaTrack))), count
        )
    return found


def _stream_shape(media: Any) -> tuple[Optional[float], bool]:
    """The shape the media's first video track shows in (None: its size is not known yet), and
    whether libVLC turns it upright."""
    found = _track_stats(media)
    rotated = bool(found.get("rotated"))
    ratio = picture.display_ratio(
        int(found.get("width") or 0),
        int(found.get("height") or 0),
        found.get("sar", (1, 1)),
        rotated,
    )
    return ratio, rotated


class _Track(ctypes.Structure):
    """libVLC 3's libvlc_media_track_t as C lays it out: python-vlc's MediaTrack makes its union
    three pointers, which moves the bitrate, the language and the description after it."""

    _fields_ = (
        ("codec", ctypes.c_uint32),
        ("original_fourcc", ctypes.c_uint32),
        ("id", ctypes.c_int),
        ("type", ctypes.c_int),
        ("profile", ctypes.c_int),
        ("level", ctypes.c_int),
        ("details", ctypes.c_void_p),  # the union: the audio, video or subtitle struct
        ("bitrate", ctypes.c_uint),
        ("language", ctypes.c_char_p),
        ("description", ctypes.c_char_p),
    )


def _audio_info(media: Any) -> list[AudioTrackInfo]:
    """Each audio track's id, language, codec and channels, from libVLC's track list."""
    tracks = ctypes.POINTER(vlc.MediaTrack)()
    count = int(vlc.libvlc_media_tracks_get(media, ctypes.byref(tracks)) or 0)
    if count <= 0:
        return []
    found: list[AudioTrackInfo] = []
    try:
        array = ctypes.cast(tracks, ctypes.POINTER(ctypes.POINTER(_Track) * count))
        for pointer in array.contents:
            track = pointer.contents
            if track.type != vlc.TrackType.audio.value:
                continue
            codec = int(track.codec).to_bytes(4, "little").decode("latin-1") if track.codec else ""
            channels = 0
            if track.details:
                audio = ctypes.cast(track.details, ctypes.POINTER(vlc.AudioTrack)).contents
                channels = int(audio.channels)
            language = (track.language or b"").decode("utf-8", "replace").strip()
            found.append(AudioTrackInfo(int(track.id), language, codec, channels))
    finally:
        vlc.libvlc_media_tracks_release(
            ctypes.cast(tracks, ctypes.POINTER(ctypes.POINTER(vlc.MediaTrack))), count
        )
    return found
