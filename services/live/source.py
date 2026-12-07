"""Network input for the live pipeline: raw MPEG-TS over HTTP(S), HLS of TS or fragmented
MP4 segments, and (2.14) a radio station's raw sound.

A source yields the stream's bytes untouched plus ``Discontinuity`` markers; only fragmented
MP4 (CMAF) segments are remuxed, to TS (`services.live.fmp4`), and a station's sound
(`SoundSource`, `services.live.raw_audio`: MPEG audio or ADTS AAC, an HLS station's packed
segments too), which also yields its songs (`Title`). HLS segments are fetched in
media-sequence order, AES-128 is decrypted as a stream, and media playlists are reloaded live.
Variant choice, redirect handling and error texts are ported from main's
``services/timeshift_source.py``; that version handed media to FFmpeg, which this pipeline
never uses.

Every request goes through one ``requests.Session`` per source, so cookies persist,
cross-origin redirects drop ``Authorization`` and the SSL setting applies on every hop and
nested resource. Connecting and each response's headers and first body byte may take 60 s;
after that, 10 s without a byte breaks the connection. ``close()`` may be called from any
thread, never blocks, and interrupts a TLS handshake, header read, body read or backoff
wait at once. A DNS lookup (``getaddrinfo``) is not bounded at all, and a TCP connect is
bounded only by the 60 s connect timeout per address. Credentials never reach error texts
or log lines: all ``SourceError`` messages are fixed strings. How ``close()`` wakes a
blocked call on each platform: `services.live.interruptible_http`. What a source reads can
be saved for replay: `services.live.capture`.

A live channel's stream is never given up on while it is watched (`services.revive`): once
its quick reconnects are spent (`_RECONNECT_DELAYS`), a raw TS channel's connection and an
HLS channel's playlist are asked for again after the longer waits of `_ENDLESS_DELAYS`, the
last one each time from then on; the buffer plays on meanwhile, and the listener a source is
given (`listen_retries`) hears when the next try is due (the helper's state says so, and the
picture shows it). `retry_now()` cuts such a wait short.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import http.client
import itertools
import logging
import math
import os
import re
import socket
import threading
import time
from typing import Any, BinaryIO, NamedTuple, Protocol, TypeVar
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import url2pathname

from Cryptodome.Cipher import AES
from Cryptodome.Util.Padding import unpad
import m3u8
import requests
from urllib3.exceptions import NameResolutionError, ReadTimeoutError

from services.live import interruptible_http, raw_audio
from services.live.capture import _Capture
from services.live.fmp4 import Fmp4Error, Fmp4Remuxer
from services.live.hls_audio import _LEAD_TICKS, AudioWeaver, video_start
from services.live.interruptible_http import _Closed, _Interrupter, _InterruptibleAdapter
from services.live.raw_audio import AudioFramer, AudioMuxer, IcyReader, RepeatCut, Song, metaint
from services.live.refusals import REFUSALS, STREAM_LIMIT, STREAM_REFUSED  # noqa: F401 (and here)
from services.live.ts import ContinuityJoiner, program_has_audio, pts_delta
from services.revive import REVIVE_S
from services.vlc_profile import DEFAULT_USER_AGENT

log = logging.getLogger(__name__)

_TIMEOUT = 60.0  # connect, and a response's headers and first body byte
# Once a body has sent bytes, this long without one is a broken connection: a provider that
# stops sending but keeps the connection open is skipped (an HLS segment or playlist) ...
_STALL_TIMEOUT = 10.0
# ... or reconnected (raw TS), later: one provider's raw TS pauses for up to ~14 s (measured:
# 3.7-14 s every 30-60 s) and then goes on in the same connection with its timestamps
# continuous. A reconnect within the pause started 2-4 s back (the ring held them twice) or
# at live (the delayed seconds were never seen).
_TS_STALL_TIMEOUT = 20.0
_MANIFEST_LIMIT = 2 * 1024 * 1024
_READ_SIZE = 64 * 1024
_SNIFF_SIZE = 10
_PACKED_LIMIT = 8 * 1024 * 1024  # 2.14: a packed sound segment (10 s at 320 kbit/s: 400 KB)
_SOUND_SNIFF_LIMIT = 256 * 1024  # 2.14: a station's first bytes read to tell its sound (`sniff`)
_SOUND_SNIFF_S = 10.0  # ... for at most this long (a slow station's noise)
_PACKED_SLOW_S = 15.0  # 2.14: a packed sound segment read longer (and 3 EXTINF) is no segment
_PLAYLIST_TYPES = (
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
)
# A variant whose master names a separate default audio playlist: how much of its first
# segment may pass before its program tables must have shown audio of its own.
_AUDIO_LOOK = 64 * 1024
# A separate audio playlist is reloaded for a segment it does not list yet at most once in
# this part of its target duration (at least a second apart).
_AUDIO_RELOAD_PART = 0.5
# An audio segment found by its place in the playlist that starts this long after the video
# segment it is for (90 kHz): the one before it is taken too ...
_AUDIO_SLACK = 45000
_AUDIO_STEPS = 3  # ... and so on, this many segments back at most
_PACKET = 188
_BLOCK = 16
_RECONNECT_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0, 8.0)
# Then a live channel's stream is asked for again after these, the last one each time from
# then on, as long as it is watched (`services.revive`: a TV's channel comes back by itself).
_ENDLESS_DELAYS = tuple(wait for wait in REVIVE_S if wait >= 10.0)
# 2.8.5: a reconnect the provider refuses (`_refused`) is asked again this often, for this
# long: one that allows a single stream counts the connection that broke for minutes (one
# provider: 5-7 minutes), and the buffer plays on meanwhile.
_REFUSED_RETRY_S = 15.0
_REFUSED_PATIENCE_S = 420.0
_REFUSED_STATUS = (403, 407, 429, 458, 509, 511)
# A first answer that failed in passing is asked for again after the first this many reconnect
# delays (3.5 s in all, inside the GUI's 6 s ready timeout).
_OPEN_RETRIES = 3
# Spent reconnect tries come back only once a new connection has carried this much.
_HEALTHY_SECONDS = 2.0
_HEALTHY_BYTES = 256 * 1024
# 2.8.12: a connection that lasted this long passed the recording check (`NotLiveGuard` holds a
# connection's bytes at most 4 s): only then do answers that were recordings stop counting.
_PROVED_LIVE_S = 6.0
_STOP_POLL = 0.1
_PLAYLIST_HOPS = 4
_KEY_CACHE = 16
_KEY_LIMIT = 1024
# A live playlist's newest segments checked before fetching, this long in all (`_check_media`).
_CHECKED_SECONDS = 300.0
_INIT_LIMIT = 4 * 1024 * 1024  # an fMP4 init segment (EXT-X-MAP): some kilobytes in practice
# A media time an edit list on one rendition only keeps (`_balance_edits`): B-frame offsets and
# AAC priming are a fraction of this.
_EDIT_KEEP_S = 1.0
# A live playlist without a new segment for this long is frozen.
_FROZEN_TIMEOUT = 60.0
# 2.15: a site's recording of the running broadcast (a recording part) grows in steps (Kick:
# 30-60 s): its listing stands still this long before it counts as frozen
_RECORDING_FROZEN_S = 240.0
# ... and once all it lists is fetched short of its stop (the picture heads for where it does
# not reach yet), its listing is read again this often, one ask at a time
_HOLE_RELOAD_S = 10.0
# ... and its stop takes a piece that begins this little before it as at it (a date's rounding)
_STOP_SLACK_S = 0.05
# An older playlist copy that overlaps recent segments is waited out this many targets.
_STALE_TARGETS = 3
_RECENT_SEGMENTS = 10
_wall_time = time.time  # 2.7: a server part's time of day; tests replace it
_LAG_LOG_S = 10.0  # the lag line is logged at most this often
# A live site lists its newest pieces while they are made, after the finished ones (Kick:
# `#EXT-X-PREFETCH:<uri>`; Twitch: its own name for it). Such a body sends what is made at
# once and the rest at real time; a later copy lists the piece finished at the same address.
_PREFETCH_TAGS = ("#EXT-X-PREFETCH:", "#EXT-X-TWITCH-PREFETCH:")
# A session asking a live delay up to this (Low, Normal, Auto) starts at a playlist's first
# prefetch piece; a longer one (Stable's 12 s: the cushion for jittery providers) its target
# back from them (2026-11-25; ruling R4 kept the depth it would have without them, 18 s on Kick).
_PREFETCH_DELAY_MAX_S = 6.0
# A playlist that lists prefetch pieces is read again this long after its last reload began
# (not half a target duration: 3 s on Kick), should one bring no new piece: its pieces come as
# they are made, a start holds ~3 s of them, and a batch outlasts this anyway.
_PREFETCH_RELOAD_S = 1.0
# A copy that lists none (its next piece is about to start), or an ad break's copies (Twitch
# lists none during one), leave the source prefetching this many pieces after the last copy
# that listed some, or the last copy of the break: one such copy turned the burst to the
# target duration at once (the session's stall bound, start and kept burst follow it) and the
# reloads to half of it (3 s on Kick) while the next piece was being made.
_PREFETCH_HOLD_PIECES = 2.0
# A live site's ad break (Twitch stitches its ads into the live playlist, and marks them): a
# piece whose date falls in a DATERANGE of the ad class or whose ID says so, or, in a playlist
# that carries Twitch's own tags (`_SITE_TAG`), whose EXTINF title names the ad server, is
# skipped (`_is_ad`): an IPTV provider's piece, or another site's, may be titled anything. A
# range known stays known after the piece it was listed with left the playlist (its later
# pieces are still dated in it), the newest `_AD_RANGES_KEPT` of them, each `_AD_MAX_S` long
# at most. Breaks run 30-180 s: a playlist that lists only ad pieces for longer than
# `_AD_MAX_S` (a channel gone off, or a stuck edge, mid-break) counts as frozen again.
_AD_MAX_S = 300.0  # (mirrored in services.live.live_session: a test keeps them equal)
_DATERANGE = "#EXT-X-DATERANGE:"
_SITE_TAG = "#EXT-X-TWITCH-"
_AD_CLASS = "twitch-stitched-ad"
_AD_ID = "stitched-ad-"
_AD_TITLE = "Amazon"
_AD_RANGES_KEPT = 16
# A Twitch piece still being made after a cut from the channel's pieces: an ad break's,
# whatever date it is reckoned (`HlsSource._read_twitch`); kept in its parser values.
_CUT_AD = "cut_ad"
_ATTRIBUTE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_HOLD_POLL_S = 0.25  # 2.7: how often a held source asks again
# 2.7.1 ("Prefer HTTPS"): an http:// address is asked over HTTPS first, connecting within this;
# the hosts whose HTTPS did not open are asked over HTTP at once for the rest of the run.
_HTTPS_CONNECT_S = 5.0
_HTTPS_FAILED: set[str] = set()
# 2.7: a server part held this long (a pause, not its pacing: about a segment at a time)
# reads its playlist again before going on (a 24 h playlist costs ~0.6 s of CPU to read).
_HELD_RELOAD_S = 30.0
# 2.6.1: copies of another origin group (its own numbering and names) are set aside, the
# playlist reloaded each _OTHER_RELOAD_S, until they persist as long as a stale copy is waited
# out (measured: such a group answered every request for up to 14 s), at least this.
_OTHER_COPY_S = 4.0
_OTHER_RELOAD_S = 1.0
# A live playlist is read again this part of its target duration after its last reload began,
# this long at least.
_RELOAD_PART = 0.5
_RELOAD_FLOOR_S = 1.0
_SEGMENT_FAILURES = 3
_SKIPPABLE_STATUS = (404, 410)
# Answers that mean the provider's stream limit is reached (spec 6.9), never retried; any other
# 4xx counts when its body says so (the first _LIMIT_BODY_BYTES of it are read). A plain 403
# may be one too, or a channel this account may not watch: STREAM_REFUSED says it softer; so
# does a 407 (2.9.7: a panel's answer to one stream too many, its closed one still counted).
_LIMIT_STATUS = (429, 458, 509)
_PLAIN_REFUSALS = (403, 407)
_LIMIT_BODY_BYTES = 4096
_LIMIT_WORDS = re.compile(
    rb"connections?[\s_-]*limit|limit[\s_-]*of[\s_-]*connections|max(?:imum)?[\s_-]*connections"
    rb"|too[\s_-]*many[\s_-]*connections",
    re.IGNORECASE,
)
_DEFAULT_PORTS = {"http": 80, "https": 443}
_IDENTITY = {"Accept-Encoding": "identity"}


_OPEN_FAILED = "The channel could not be opened for time-shift."
_HTTP_FAILED = "The channel could not be reached over HTTP."
_TLS_FAILED = "The channel's TLS certificate could not be verified."
_TIMED_OUT = "The channel did not respond before the connection timed out."
_RECEIVE_FAILED = "The channel connection failed while receiving media."
_STOPPED = "The channel connection was stopped."
# 2.8.1: how a connection failed, said in the log when a channel's input fails for good.
_REFUSED = "The channel's server refused the connection."
_UNANSWERED = "The channel's server closed the connection without answering."
_BROKEN_OFF = "The channel's server broke the connection off."
_NO_NAME = "The channel's server name was not found."
_TOO_LARGE = "The channel's HLS playlist is too large."
_NO_VIDEO = "The HLS channel has no compatible video quality."
_INVALID_PLAYLIST = "The channel supplied an invalid HLS playlist."
_NON_HTTP = "The HLS channel references a non-HTTP resource."
_BYTE_RANGES = "The HLS channel uses byte-range segments."
_SEPARATE_AUDIO = "The HLS channel carries its audio in a separate playlist."
_ENCRYPTION = "The HLS channel uses an unsupported encryption method."
_UNDECRYPTABLE = "The HLS channel could not be decrypted."
_NOT_TS = "The HLS channel's segments are not MPEG-TS."
_FROZEN = "The channel's HLS playlist stopped advancing."
_NOT_SOUND = "The station's stream is in a format the time-shift buffer cannot read."

_DEFAULT_MESSAGES = {
    "unsupported": _OPEN_FAILED,
    "network": _HTTP_FAILED,
    "tls": _TLS_FAILED,
    "timeout": _TIMED_OUT,
    "http": _HTTP_FAILED,
}

_T = TypeVar("_T")


class SourceError(Exception):
    """A source failure whose kind and message are safe to show: never a URL or credential.

    ``kind`` is ``"unsupported"`` (play directly instead), ``"network"``, ``"tls"``,
    ``"timeout"`` or ``"http"``; ``status`` is the HTTP status of an ``"http"`` failure.
    """

    def __init__(self, kind: str, message: str = "", status: int | None = None) -> None:
        if kind not in _DEFAULT_MESSAGES:
            raise ValueError(f"unknown source error kind {kind!r}")
        super().__init__(kind, message or _DEFAULT_MESSAGES[kind], status)
        self.kind = kind
        self.status = status

    def __str__(self) -> str:
        return str(self.args[1])


@dataclass(frozen=True)
class Discontinuity:
    """A break in the byte stream: an HLS discontinuity, a sequence gap or a reconnect."""


@dataclass(frozen=True)
class Reconnecting:
    """Raw TS only: the connection broke (it ended, or sent nothing for `_TS_STALL_TIMEOUT`)
    and a new one is being opened; a `Discontinuity` follows once it delivers. Until then the
    source waits on the provider, as during a pause it waits out."""


class CaughtUp:
    """HLS only: the source delivered every segment its playlist listed, so what follows comes
    as the provider publishes it. Yielded after each such batch; the helper then reports its
    live edge at once (its state messages are throttled, and the end of a batch would wait for
    the next one) and that the backlog fetched at the start has landed."""


@dataclass(frozen=True)
class AdBreak:
    """HLS only: a live site's ad break, its pieces skipped (never fetched, `_is_ad`): `on`
    as the first of them is skipped, off as the channel's first piece after it comes (or the
    playlist ends in it). The helper's state says so meanwhile (`ad_break`): no media comes,
    and the session counts no starvation."""

    on: bool


@dataclass(frozen=True)
class Title:
    """A radio station's only (2.14, `SoundSource`, `IcyTsSource`): the song it names from here
    on, as its inline metadata names it ("": none); the bytes before it are of the song
    before. `legacy`: text that is no UTF-8, as its bytes (`raw_audio.Song`)."""

    text: str
    legacy: bool = False


Chunk = bytes | Discontinuity | CaughtUp | Reconnecting | Title | AdBreak


class Source(Protocol):
    user_agent: str
    hls: bool  # an HLS source (stay-live keeps such a stream at 1x; 2.0.2)

    @property
    def burst_s(self) -> float:
        """How many seconds of media typically arrive at once: an HLS segment, or 0."""
        ...

    def chunks(self) -> Iterator[Chunk]: ...

    def close(self) -> None: ...

    def wait_closed(self, timeout: float) -> bool:
        """After ``close()``: wait up to ``timeout`` until the upstream connection is closed
        (on Windows a TLS reader closes it within one 0.25 s slice); True once it is."""
        ...


class _ReadError(Exception):
    """A response body broke off; ``kind`` is ``"timeout"`` or ``"network"``."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class _NotPlaylist(Exception):
    """A playlist URL answered with something else: unsupported at open, retried on reload."""


class _Exhausted(Exception):
    """A request kept failing through the whole reconnect schedule."""


class _BadSegment(Exception):
    """One segment's content is unusable (not TS, undecryptable, a bad key or IV)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _scheme(url: str) -> str:
    # A Windows drive letter ("C:\\...") is a path, not the URL scheme "c".
    return "" if os.path.splitdrive(url)[0] else urlsplit(url).scheme.lower()


def _origin(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port (defaults filled in); raises ValueError for a malformed URL."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or _DEFAULT_PORTS.get(scheme)


def _identity(url: str) -> str:
    """A segment's name without rotating tokens: the last path component, no query."""
    return urlsplit(url).path.rsplit("/", 1)[-1]


def _status(error: requests.exceptions.HTTPError) -> int | None:
    return error.response.status_code if error.response is not None else None


def _refusal(response: Any) -> str | None:
    """The refusal an error answer means (one of REFUSALS), if it is one.

    A 4xx body is read (bounded) only to look for limit words: it never reaches a log.
    """
    status = int(getattr(response, "status_code", 0) or 0)
    if status in _LIMIT_STATUS:
        return STREAM_LIMIT
    if not 400 <= status < 500:
        return None
    if _names_limit(response):
        return STREAM_LIMIT
    return STREAM_REFUSED if status in _PLAIN_REFUSALS else None


def _names_limit(response: Any) -> bool:
    """Whether an error answer's body (its first `_LIMIT_BODY_BYTES`) names the connection
    limit. The body never reaches a log."""
    try:
        body = response.raw.read1(_LIMIT_BODY_BYTES, decode_content=True) or b""
    except Exception:
        body = b""
    return bool(_LIMIT_WORDS.search(body))


class _LimitAnswer(requests.exceptions.HTTPError):
    """A 5xx answer whose body names the connection limit (2.1): it is no limit refusal
    (the channel plays directly, as before), but the open never asks it again."""


def _network_detail(error: BaseException) -> str:
    """How a connection failed (2.8.1), as one of the fixed texts, found among the errors the
    failure wraps; "" when none says (the kind's general text stands)."""
    todo: list[Any] = [error]
    seen: set[int] = set()
    while todo:
        each = todo.pop(0)
        if not isinstance(each, BaseException) or id(each) in seen:
            continue
        seen.add(id(each))
        if isinstance(each, (NameResolutionError, socket.gaierror)):
            return _NO_NAME
        if isinstance(each, ConnectionRefusedError):
            return _REFUSED
        if isinstance(each, http.client.RemoteDisconnected):  # a ConnectionResetError too
            return _UNANSWERED
        if isinstance(each, ConnectionResetError):
            return _BROKEN_OFF
        todo.extend(each.args)
        todo.extend((getattr(each, "reason", None), each.__cause__, each.__context__))
    return ""


def _dns_failed(error: Exception) -> bool:
    """Whether a connection failed because the host does not resolve: nothing warms up."""
    reason = getattr(error.args[0], "reason", None) if error.args else None
    return isinstance(reason, NameResolutionError)


def _sized(response: Any) -> bool:
    """Whether the body declared its length: only then is its end the end of the input."""
    headers = response.headers  # case-insensitive names
    framing = str(headers.get("Transfer-Encoding", "")).lower()
    return "Content-Length" in headers and "chunked" not in framing  # chunked overrides it


def _close_redirect_body(response, **_kwargs):
    # Requests consumes redirect bodies even with stream=True (and while preparing
    # Response.next with redirects disabled). Close before its redirect resolver
    # runs; headers remain available for cookies, authentication, and Location.
    if response.is_redirect:
        response.close()


def _quietly(action: Callable[[], object], what: str) -> None:
    try:
        action()
    except Exception as error:
        log.debug("Closing the %s failed (%s).", what, type(error).__name__)


def _refused(error: Exception) -> bool:
    """An answer that may mean the provider still counts a connection (`_REFUSED_STATUS`);
    2.9.7: also one already said as a refusal (`_refusal`: a 407 is one now)."""
    if isinstance(error, SourceError):
        return error.kind == "http" and (error.status or 0) in _REFUSED_STATUS
    if not isinstance(error, requests.exceptions.HTTPError):
        return False
    return (_status(error) or 0) in _REFUSED_STATUS


def _retryable(error: Exception) -> bool:
    if isinstance(error, (_ReadError, _NotPlaylist)):
        return True
    if isinstance(error, requests.exceptions.SSLError):
        return False
    if isinstance(error, requests.exceptions.HTTPError):
        status = _status(error) or 0
        return status >= 500 or status == 408  # never 429: retrying deepens a rate limit
    return isinstance(error, (requests.exceptions.ConnectionError, requests.exceptions.Timeout))


def _translate(error: BaseException) -> SourceError:
    """A fresh, context-free error: nothing from a URL-bearing exception survives."""
    if isinstance(error, SourceError):
        return SourceError(error.kind, str(error), error.status)
    if isinstance(error, requests.exceptions.SSLError):
        return SourceError("tls")
    if isinstance(error, requests.exceptions.Timeout):
        return SourceError("timeout")
    if isinstance(error, _ReadError) and error.kind == "timeout":
        return SourceError("timeout")
    if isinstance(error, _ReadError):
        return SourceError("network", _RECEIVE_FAILED)
    if isinstance(error, _Exhausted):
        return SourceError("network", _RECEIVE_FAILED)
    if isinstance(error, _NotPlaylist):
        return SourceError("unsupported", _INVALID_PLAYLIST)
    if isinstance(error, _BadSegment):
        return SourceError("unsupported", error.message)
    if isinstance(error, requests.exceptions.HTTPError):
        return SourceError("http", status=_status(error))
    if isinstance(error, requests.exceptions.RequestException):
        return SourceError("network", _network_detail(error))
    log.warning("A live source failed unexpectedly (%s).", type(error).__name__)
    return SourceError("unsupported")


class _Backoff:
    """The reconnect schedule; the caller refills it once data flows again. An `endless` one
    (a live channel's) goes on with `_ENDLESS_DELAYS` once the quick delays are spent."""

    def __init__(self, *, endless: bool = False) -> None:
        self.used = 0
        self.endless = endless

    def next_delay(self) -> float | None:
        quick = len(_RECONNECT_DELAYS)
        if self.used >= quick and not self.endless:
            return None
        self.used += 1
        if self.used <= quick:
            return _RECONNECT_DELAYS[self.used - 1]
        return _ENDLESS_DELAYS[min(self.used - quick, len(_ENDLESS_DELAYS)) - 1]

    def long(self) -> bool:
        """The delay `next_delay` gave last is one of the long ones (`_ENDLESS_DELAYS`)."""
        return self.used > len(_RECONNECT_DELAYS)

    def reset(self) -> None:
        self.used = 0


class _Http:
    """One Session per source, interruptible from any thread by ``close()`` or ``stop``."""

    def __init__(
        self,
        headers: Mapping[str, str],
        verify_ssl: bool,
        stop: threading.Event,
        *,
        station: bool = False,
    ) -> None:
        self._interrupter = _Interrupter()
        # 2.14: a radio list's station's (`open_source(radio=True)`): its sound is read
        self.station = station
        self._lock = threading.Lock()
        self._closed_event = threading.Event()
        self._response: Any = None
        self._flowing: Any = None  # the latest response whose body sent bytes
        self._released = threading.Event()  # close() has closed the response and session
        self._owner: int | None = None
        self._verify_ssl = verify_ssl
        self._stop = stop
        self._stall_timeout = _STALL_TIMEOUT
        self.connect_timeout = _TIMEOUT  # 2.7.1: an HTTPS-first attempt's is shorter
        self.closed = False
        # A live channel's long waits (`_ENDLESS_DELAYS`): told the time of day of the next try
        # before each, None once a try answered; `wake()` cuts the wait short.
        self.on_retry: Callable[[float | None], None] | None = None
        self._woken = threading.Event()
        self._told_retry = False
        provided = {name.lower(): value for name, value in headers.items() if value}
        self.user_agent = provided.get("user-agent") or DEFAULT_USER_AGENT
        referer = provided.get("referer")
        self.session = requests.Session()
        adapter = _InterruptibleAdapter(self._interrupter)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        self.session.hooks["response"].append(_close_redirect_body)
        self.session.headers["User-Agent"] = self.user_agent
        if referer:  # an M3U channel's http-referrer (2.1): every request, as VLC sends it
            self.session.headers["Referer"] = referer
        if station:  # 2.14: the song it plays, inline (`SoundSource`), as VLC asks it
            self.session.headers["Icy-MetaData"] = "1"
        threading.Thread(target=self._watch, name="qitv-live-source-stop", daemon=True).start()

    def reconnect(self) -> None:
        """The next request opens a new connection (2.6.1: a load balancer that pins a
        connection to one origin group answers that group's playlist copies on it for good)."""
        for adapter in self.session.adapters.values():
            adapter.close()

    def _watch(self) -> None:
        while not self._stop.wait(_STOP_POLL):
            if self.closed:
                return
        self.close()

    def get(
        self, url: str, headers: Mapping[str, str] | None = None, *, read_5xx: bool = False
    ) -> Any:
        """Send one GET; the response stays registered so ``close()`` can interrupt it.

        With ``read_5xx`` (the open), a 5xx answer's body is read for limit words too: one
        naming the limit raises `_LimitAnswer`, which is never asked again."""
        if urlsplit(url).scheme.lower() not in ("http", "https"):
            raise SourceError("unsupported", _NON_HTTP)
        if self.closed:
            raise _Closed()
        self._owner = threading.get_ident()
        try:
            response = self.session.get(
                url,
                stream=True,
                timeout=(self.connect_timeout, _TIMEOUT),
                verify=self._verify_ssl,
                headers=dict(headers or {}),
            )
        except Exception:
            if self.closed:
                raise _Closed() from None
            raise
        with self._lock:
            closed = self.closed
            if not closed:
                self._response = response
        if closed:
            _quietly(response.close, "response")
            raise _Closed()
        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError as error:
            refusal = _refusal(response)
            status = _status(error) or 0
            limited = not refusal and read_5xx and status >= 500 and _names_limit(response)
            self.release(response)
            if refusal:
                raise SourceError("http", refusal, _status(error)) from None
            if limited:
                raise _LimitAnswer(response=response) from None
            raise
        except BaseException:
            self.release(response)
            raise
        return response

    def stall_after(self, seconds: float) -> None:
        """Break a body that sent bytes after `seconds` without one, the flowing one's too.
        Call it on the reading thread (it may touch that response's socket)."""
        self._stall_timeout = seconds
        if self._flowing is not None:
            _shorten_read_timeout(self._flowing, seconds)

    def release(self, response: Any) -> None:
        with self._lock:
            if self._response is not response:
                return  # close() took it over
            self._response = None
        _quietly(response.close, "response")

    def read(self, response: Any) -> bytes:
        self._owner = threading.get_ident()
        try:
            data = response.raw.read1(_READ_SIZE, decode_content=True)
        except Exception as error:
            if self.closed:
                raise _Closed() from None
            timeout = isinstance(error, (ReadTimeoutError, TimeoutError))
            raise _ReadError("timeout" if timeout else "network") from None
        if self.closed:
            raise _Closed()
        if data and response is not self._flowing:
            self._flowing = response
            _shorten_read_timeout(response, self._stall_timeout)
        return data or b""

    def read_prefix(self, response: Any) -> bytes:
        prefix = b""
        while len(prefix) < _SNIFF_SIZE:
            block = self.read(response)
            if not block:
                break
            prefix += block
        return prefix

    def read_all(self, response: Any, prefix: bytes, limit: int) -> bytes:
        """The whole body, or just over ``limit`` bytes of it when it is longer."""
        data = bytearray(prefix)
        while len(data) <= limit:
            block = self.read(response)
            if not block:
                break
            data += block
        return bytes(data)

    def wait(self, seconds: float) -> bool:
        """Sleep, waking early (True) when the source closes."""
        return self._closed_event.wait(max(0.0, seconds))

    def wake(self) -> None:
        """Try again now: a long wait between a live channel's tries ends (`retry_now`); one
        asked during a try ends the next wait at once."""
        self._woken.set()

    def _wait_long(self, seconds: float) -> bool:
        """A long wait before a live channel's next try, told to `on_retry` first; `wake()`
        ends it early. True when the source closed."""
        self._tell_retry(time.time() + seconds)
        log.info("The channel's stream is down; asking for it again in %.0f s.", seconds)
        self._woken.wait(max(0.0, seconds))
        self._woken.clear()
        return self.closed

    def _tell_retry(self, at: float | None) -> None:
        listener = self.on_retry
        if at is None and not self._told_retry:
            return
        self._told_retry = at is not None
        if listener is not None:
            try:
                listener(at)
            except Exception as error:  # the source goes on whatever the listener does
                log.warning("A live source's retry listener failed (%s).", type(error).__name__)

    def retry(
        self, attempt: Callable[[], _T], backoff: _Backoff | None = None, *, patient: bool = False
    ) -> _T:
        """Repeat ``attempt`` after each remaining reconnect delay; then give up (an `endless`
        backoff never does: each of its long waits is told to `on_retry`). `patient`
        (2.8.5: a stream that broke): a refusal (`_refused`) is asked again every
        `_REFUSED_RETRY_S` for up to `_REFUSED_PATIENCE_S`, outside the delays: a provider
        that allows one stream may still count the connection that broke."""
        if backoff is None:
            backoff = _Backoff()
        refused_since: float | None = None
        delay = backoff.next_delay()
        long = backoff.long()
        while delay is not None:
            if self._wait_long(delay) if long else self.wait(delay):
                raise _Closed()
            try:
                answer = attempt()
            except Exception as error:
                if self.closed:
                    raise _Closed() from None
                if patient and _refused(error):
                    now = time.monotonic()
                    long = False  # asked again at its own pace, and said so
                    self._tell_retry(None)
                    if refused_since is None:
                        refused_since = now
                        log.info(
                            "The channel refused the reconnect (HTTP %s): it may still count the"
                            " connection that broke; asking again every %.0f s for %.0f minutes.",
                            error.status if isinstance(error, SourceError) else _status(error),  # type: ignore[arg-type]
                            _REFUSED_RETRY_S,
                            _REFUSED_PATIENCE_S / 60,
                        )
                    if now - refused_since < _REFUSED_PATIENCE_S:
                        delay = _REFUSED_RETRY_S
                        continue
                    raise
                if not _retryable(error):
                    self._tell_retry(None)
                    raise
                if backoff.long():
                    log.info("Live source try %d failed (%s).", backoff.used, type(error).__name__)
                else:
                    log.info(
                        "Live source retry %d of %d failed (%s).",
                        backoff.used,
                        len(_RECONNECT_DELAYS),
                        type(error).__name__,
                    )
            else:
                self._tell_retry(None)
                return answer
            delay = backoff.next_delay()
            long = backoff.long()
        raise _Exhausted()

    def fetch(self, attempt: Callable[[], _T]) -> _T:
        """``attempt`` now, retried with the reconnect delays after a transient failure."""
        try:
            return attempt()
        except Exception as error:
            if self.closed:
                raise _Closed() from None
            if not _retryable(error):
                raise
            log.info("A live source request failed (%s); retrying.", type(error).__name__)
        return self.retry(attempt)

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            response, self._response = self._response, None
            owner = self._owner
        self._closed_event.set()
        self._woken.set()  # a long wait between a live channel's tries ends too
        self._interrupter.interrupt()
        if response is not None and not interruptible_http._INTERRUPT_OWNERS:
            # A close-delimited body's socket has no live duplicate (http.client closed its
            # connection after the headers). Never used with owners: TLS sockets are not
            # touched from here, and plain owners were already interrupted above.
            _quietly(response.raw.shutdown, "response socket")
        if owner in (None, threading.get_ident()):
            self._release_all(response)
        else:
            # The reader may hold the response's buffer lock until its read wakes up.
            threading.Thread(
                target=self._release_all,
                args=(response,),
                name="qitv-live-source-close",
                daemon=True,
            ).start()

    def wait_closed(self, timeout: float) -> bool:
        return self._released.wait(timeout)

    def _release_all(self, response: Any) -> None:
        try:
            if response is not None:
                _quietly(response.close, "response")
            _quietly(self.session.close, "session")
        finally:
            self._released.set()


def _shorten_read_timeout(response: Any, seconds: float) -> None:
    """Media flowed: from now on a silence of `seconds` breaks the connection.

    Called on the reading thread, the only one that may touch a TLS socket. On Windows a
    sliced TLS socket keeps the value as its deadline over the slices. A response from a
    pool this module did not build (a SOCKS proxy) keeps the full read timeout.
    """
    sock = getattr(response.raw, "qitv_socket", None)
    if sock is None:
        return
    try:
        sock.settimeout(min(seconds, _TIMEOUT))
    except OSError as error:  # closed under the reader: its next read fails anyway
        log.debug("A read timeout could not be shortened (%s).", type(error).__name__)


def _guarded(
    http: _Http, inner: Iterator[Chunk], capture: _Capture | None = None
) -> Iterator[Chunk]:
    """End quietly when closed; turn every other failure into a context-free SourceError.
    The capture, if any, is closed with the source, in the reading thread."""
    failure: SourceError | None = None
    try:
        yield from inner
    except _Closed:
        return
    except Exception as error:
        if http.closed:
            return
        failure = _translate(error)
    finally:
        try:
            http.close()
        finally:
            if capture is not None:
                capture.close()
    if failure is not None:
        raise failure


class TsSource:
    """Raw MPEG-TS from one HTTP(S) response; reconnects after the connection breaks.

    Only a body with a Content-Length ends the input when complete; every other end
    reconnects: after the quick delays, after the long ones for as long as it is read (an
    endless backoff: a live channel comes back once its stream does). A provider archive's
    (2.7, `archive`) never reconnects: a new request would play its address from the start
    again, so any end ends the input; and it reads no further while `hold` says so (its pacing).
    A link of no provider's (plan 4, `once`) has no connection counted anywhere to wait out: a
    refused reconnect, or one answered with a recording, ends the input at once.
    """

    hls = False
    _once = False  # plan 4: a link of no provider's (`open_source(once=True)`)

    def __init__(
        self,
        http: _Http,
        url: str,
        response: Any,
        prefix: bytes,
        *,
        capture: _Capture | None = None,
        archive: bool = False,
        hold: Callable[[], bool] | None = None,
        once: bool = False,
    ) -> None:
        self.user_agent = http.user_agent
        self._once = once
        http.stall_after(_TS_STALL_TIMEOUT)
        self._http = http
        self._url = url
        self._response = response
        self._prefix = prefix
        self._prefix_at = time.monotonic()  # the open has just read it
        self._capture = capture
        self._archive = archive
        self._hold = hold
        self._not_live = False  # the connection answered with a recording (`not_live`)

    @property
    def burst_s(self) -> float:
        return 0.0

    def not_live(self) -> None:
        """The connection read now is no live channel (2.8.10, `NotLiveGuard`: a reconnect,
        2.8.11 the tune too, answered with a file): it is closed, and the channel asked again
        every `_REFUSED_RETRY_S` for up to `_REFUSED_PATIENCE_S`, as a refused reconnect is;
        then the source fails with `STREAM_LIMIT`."""
        self._not_live = True

    @property
    def secure(self) -> bool:
        """Its address is HTTPS (2.7.1: the helper's state says so)."""
        return str(getattr(self, "_url", "")).lower().startswith("https://")

    def chunks(self) -> Iterator[Chunk]:
        return _guarded(self._http, self._run(), self._capture)

    def listen_retries(self, listener: Callable[[float | None], None] | None) -> None:
        """`listener(at)` hears the time of day of the next try before each long wait for the
        channel (`_ENDLESS_DELAYS`), and None once a try answered; it runs in the reading
        thread."""
        self._http.on_retry = listener

    def retry_now(self) -> None:
        """A long wait for the channel ends now (any thread)."""
        self._http.wake()

    def close(self) -> None:
        self._http.close()
        if self._capture is not None:
            self._capture.flush()

    def wait_closed(self, timeout: float) -> bool:
        if self._capture is not None:
            self._capture.flush()
        return self._http.wait_closed(timeout)

    def _run(self) -> Iterator[bytes | Discontinuity | Reconnecting]:
        http, response, prefix, capture = self._http, self._response, self._prefix, self._capture
        self._response, self._prefix = None, b""
        if response is None:
            return
        backoff = _Backoff(endless=not self._archive)  # a live channel is never given up on
        connected, received, reconnected = time.monotonic(), 0, False
        not_live_since: float | None = None  # answered with recordings since (2.8.10)
        # 2.8.12: only a stream whose first answer declared its length is finite: a live
        # channel's reconnect answered with one (empty, an error page, a short clip) is not
        # its end.
        finite = _sized(response)
        if prefix:
            if capture is not None:
                capture.write(prefix, self._prefix_at)
            yield prefix
        while True:
            try:
                while block := self._read(response):
                    if capture is not None:
                        capture.write(block)
                    if reconnected:
                        reconnected = False
                        yield Discontinuity()
                    received += len(block)
                    lasted = time.monotonic() - connected
                    if (
                        received >= _HEALTHY_BYTES
                        and lasted >= _HEALTHY_SECONDS
                        and not self._not_live
                    ):
                        backoff.reset()
                        if lasted >= _PROVED_LIVE_S:
                            not_live_since = None  # 2.8.12: not a recording's own bytes
                    yield block
                    if self._not_live:
                        break
                else:
                    if self._not_live:
                        pass  # a recording that came whole (in the open's first read, say)
                    elif (finite and _sized(response)) or self._archive:
                        return  # a finite body reached its declared end (an archive: any end)
                    # Any other end of a live body is a disconnect, also a clean one: a FIN,
                    # or a chunked body's last chunk (nginx when the channel's upstream
                    # restarts).
                    log.info("The channel closed its stream; reconnecting.")
            except _ReadError as error:
                if self._archive:
                    log.info("The archive's connection broke off (%s).", error.kind)
                    return
                log.info("The channel connection broke off (%s); reconnecting.", error.kind)
            finally:
                http.release(response)
            yield Reconnecting()  # before the backoff: the helper says so at once
            if self._not_live and self._once:
                raise SourceError("http", STREAM_LIMIT)  # plan 4: a link is not asked again
            if self._not_live:
                self._not_live = False
                finite = False  # a recording answered: its declared length was never the channel's
                now = time.monotonic()
                if not_live_since is None:
                    not_live_since = now
                    log.info(
                        "The channel answered with a recording, not the channel; asking again"
                        " every %.0f s for %.0f minutes.",
                        _REFUSED_RETRY_S,
                        _REFUSED_PATIENCE_S / 60,
                    )
                if now - not_live_since >= _REFUSED_PATIENCE_S:
                    raise SourceError("http", STREAM_LIMIT)
                if http.wait(_REFUSED_RETRY_S):
                    return
                # 2.8.12: the provider answered: the reconnect schedule is for connections
                # that fail (six recordings used it up, and the source gave up in 2 minutes).
                backoff.reset()
            # A provider may still count the connection that broke: asked again patiently; a
            # link of no provider's is not (plan 4: its refusal is final).
            patient = not self._once
            response = http.retry(lambda: http.get(self._url), backoff, patient=patient)
            if capture is not None:
                capture.mark("reconnect")
            self._connected(response)
            connected, received, reconnected = time.monotonic(), 0, True

    def _connected(self, response: Any) -> None:
        """A reconnect's answer came, before any of its bytes (`SoundSource` reads its
        headers)."""

    def _read(self, response: Any) -> bytes:
        """The next block, once `hold` lets it be read (2.7: an archive's pacing)."""
        while self._hold is not None and self._hold():
            if self._http.wait(_HOLD_POLL_S):
                raise _Closed()
        return self._http.read(response)


class LocalTsSource(TsSource):
    """A TsSource over a local file (tests only): no HTTP and no reconnects."""

    def __init__(self, file: BinaryIO) -> None:  # deliberately not TsSource.__init__
        self.user_agent = DEFAULT_USER_AGENT
        self._lock = threading.Lock()
        self._file: BinaryIO | None = file

    def chunks(self) -> Iterator[bytes | Discontinuity]:
        try:
            while True:
                with self._lock:
                    if self._file is None:
                        return
                    block = self._file.read(_READ_SIZE)
                if not block:
                    return
                yield block
        finally:
            self.close()

    def close(self) -> None:
        with self._lock:
            file, self._file = self._file, None
        if file is not None:
            file.close()

    def wait_closed(self, timeout: float) -> bool:
        return True  # no connection: close() is immediate


class _IcyStream(TsSource):
    """A radio station's answers, read as `TsSource` reads raw TS (its reconnects and their
    patience), each one's inline metadata (`icy-metaint`, asked with `Icy-MetaData: 1`) taken
    out, and the song it names coming as a `Title` before what follows it (2.14). What is left
    goes to `_bytes`; a capture (``QITV_CAPTURE_DIR``) keeps what is yielded."""

    def __init__(
        self,
        http: _Http,
        url: str,
        response: Any,
        reader: IcyReader,
        pieces: list[bytes | Song],
        *,
        capture: _Capture | None = None,
    ) -> None:
        super().__init__(http, url, response, b"")
        self._reader = reader
        self._next_reader = reader
        self._pieces = pieces  # what the open read of the first answer, metadata taken out
        self._title: Song | None = None
        self._ts_capture = capture

    def chunks(self) -> Iterator[Chunk]:
        return _guarded(self._http, self._stream(), self._ts_capture)

    def close(self) -> None:
        super().close()
        if self._ts_capture is not None:
            self._ts_capture.flush()

    def wait_closed(self, timeout: float) -> bool:
        if self._ts_capture is not None:
            self._ts_capture.flush()
        return super().wait_closed(timeout)

    def _connected(self, response: Any) -> None:
        self._next_reader = IcyReader(metaint(response.headers))

    def _stream(self) -> Iterator[Chunk]:
        pieces, self._pieces = self._pieces, []
        yield from self._take(pieces)
        for item in self._run():
            if isinstance(item, bytes):
                yield from self._take(self._reader.feed(item))
            elif isinstance(item, Discontinuity):
                self._reader = self._next_reader  # a new connection: its own metadata blocks
                yield from self._reconnected(item)
            else:
                yield item
        yield from self._ended()

    def _take(self, pieces: list[bytes | Song]) -> Iterator[Chunk]:
        for piece in pieces:
            if isinstance(piece, Song):
                if piece != self._title:
                    self._title = piece
                    yield Title(piece.text, piece.legacy)
            elif piece:
                yield from self._bytes(piece)

    def _yield(self, data: bytes) -> Iterator[Chunk]:
        if self._ts_capture is not None:
            self._ts_capture.write(data)
        yield data

    def _bytes(self, data: bytes) -> Iterator[Chunk]:
        yield from self._yield(data)

    def _reconnected(self, marker: Discontinuity) -> Iterator[Chunk]:
        yield marker

    def _ended(self) -> Iterator[Chunk]:
        return iter(())


class IcyTsSource(_IcyStream):
    """A radio station that sends MPEG-TS (2.14): its TS as it came, its inline metadata (if
    its answers interleave any) taken out and its songs named (`_IcyStream`); the worker reads
    it as any raw TS."""


class SoundSource(_IcyStream):
    """A radio station's raw sound over HTTP(S) (2.14: MPEG audio or ADTS AAC, as Icecast and
    SHOUTcast servers send it) as one program's MPEG-TS, remuxed as it comes
    (`services.live.raw_audio`), its metadata taken out and its songs named (`_IcyStream`).

    The frames are found in each connection anew, the burst a reconnect's answer starts with is
    left out where it repeats the frames already sent, and the TS runs on across reconnects
    (its clock and counters): a reconnect yields `Reconnecting`, never a `Discontinuity`. A
    stream that stops being sound QiTV reads (no whole frame in `raw_audio._LOST_LIMIT`)
    fails as "unsupported". A capture keeps the TS, which the replay tool reads. A resumed
    run's sound starts at `first_pts` (where the old run's ended), never back onto timestamps
    the player had: libVLC 3 drops such sound as late, and the clock joiner re-bases no run
    without pictures.
    """

    sound = True  # the worker's raw TS stages (its guard and trimmers) are not for it

    def __init__(
        self,
        http: _Http,
        url: str,
        response: Any,
        reader: IcyReader,
        pieces: list[bytes | Song],
        *,
        capture: _Capture | None = None,
        first_pts: int | None = None,
    ) -> None:
        super().__init__(http, url, response, reader, pieces, capture=capture)
        self._framer = AudioFramer()
        self._cut = RepeatCut()
        self._muxer = AudioMuxer(first_pts)

    @property
    def next_pts(self) -> int:
        """Where the sound written so far ends (a resumed run's goes on from here)."""
        return self._muxer.next_pts

    def _bytes(self, data: bytes) -> Iterator[Chunk]:
        frames = self._cut.feed(self._framer.feed(data))
        if frames:
            yield from self._yield(self._muxer.mux(frames))
        elif self._framer.unreadable:
            log.info("The station's stream stopped being sound QiTV reads.")
            raise SourceError("unsupported", _NOT_SOUND)

    def _reconnected(self, marker: Discontinuity) -> Iterator[Chunk]:
        # Its frames found anew, and its burst's repeat of what was sent left out (what the
        # last connection's run still held goes first); the sound runs on: no marker.
        self._framer.reset()
        held = self._cut.reconnect()
        if held:
            yield from self._yield(self._muxer.mux(held))

    def _ended(self) -> Iterator[Chunk]:
        held = self._cut.flush()
        if held:
            yield from self._yield(self._muxer.mux(held))


def _station_kind(data: bytes) -> str:
    """What a station's first bytes are (2.14): "ts" (sync bytes 188 apart, three of them),
    else `raw_audio.sniff`'s answer."""
    if data[:1] == b"\x47":
        if len(data) <= 2 * _PACKET:
            return raw_audio.MORE
        if data[_PACKET] == 0x47 and data[2 * _PACKET] == 0x47:
            return "ts"
    return raw_audio.sniff(data)


def _open_station(
    http: _Http,
    url: str,
    response: Any,
    prefix: bytes,
    capture: _Capture | None,
    first_pts: int | None = None,
) -> Source:
    """A station's first answer that is no playlist (2.14): its TS (`IcyTsSource`), or its
    sound (`SoundSource`) once its first bytes, the metadata taken out, show frames QiTV reads
    (`raw_audio.sniff`, reading on up to `_SOUND_SNIFF_LIMIT` and `_SOUND_SNIFF_S`); else
    "unsupported" at once (Ogg, FLAC, a page...: the station plays directly, with this one
    connection spent)."""
    reader = IcyReader(metaint(response.headers))
    pieces = reader.feed(prefix)
    data = b"".join(piece for piece in pieces if isinstance(piece, bytes))
    read, deadline = len(prefix), time.monotonic() + _SOUND_SNIFF_S
    try:
        verdict = _station_kind(data)
        while verdict == raw_audio.MORE and read < _SOUND_SNIFF_LIMIT:
            if time.monotonic() > deadline:
                break
            block = http.read(response)
            if not block:
                break
            read += len(block)
            more = reader.feed(block)
            pieces.extend(more)
            data += b"".join(piece for piece in more if isinstance(piece, bytes))
            verdict = _station_kind(data)
    except BaseException:
        http.release(response)
        raise
    if verdict == "ts":
        return IcyTsSource(http, url, response, reader, pieces, capture=capture)
    if verdict != raw_audio.SOUND:
        http.release(response)
        log.info("The station's stream is in a format the time-shift buffer cannot read.")
        raise SourceError("unsupported", _NOT_SOUND)
    return SoundSource(http, url, response, reader, pieces, capture=capture, first_pts=first_pts)


def _video_compatible(variant):
    codecs = variant.stream_info.codecs
    if not codecs:
        # Many IPTV masters omit CODECS. The recorder checks the actual streams.
        return True
    video = ("avc1", "avc3", "hvc1", "hev1", "h264", "hevc", "mp2v", "mpeg2")
    for codec in codecs.lower().split(","):
        codec = codec.strip()
        if codec.split(".", 1)[0] in video or codec.startswith(
            ("mp4v.60", "mp4v.61", "mp4v.62", "mp4v.63", "mp4v.64", "mp4v.65")
        ):
            return True
    return False


def _whole_segments(playlist: Any) -> Any:
    """A media playlist without the segment a low-latency (LL-HLS) playlist lists only as its
    parts, still being made: it has no URI of its own, and a later reload lists it whole."""
    playlist.segments[:] = [segment for segment in playlist.segments if segment.uri]
    return playlist


def _site_tags(line: str, lineno: int, data: dict[str, Any], state: dict[str, Any]) -> bool:
    """An m3u8 `custom_tags_parser` for what a live site adds. A prefetch piece's line
    (`_PREFETCH_TAGS`) puts its URI in ``data["prefetch"]``, with whether a discontinuity was
    written before it (the parser would keep that for a finished piece that never comes), and
    is read (True). An ad break's DATERANGE (`_ad_range`) goes into ``data["ad_ranges"]``
    wherever it stands (the parser gives a range to the finished piece after it: one before the
    prefetch lines has none), and is the parser's as ever (False), as is any other line. A
    Twitch tag (`_SITE_TAG`, its prefetch line's too) says the playlist is its (``data["site"]``):
    another site's prefetch line, or a low-latency server's, does not."""
    del lineno
    if line.startswith(_SITE_TAG):
        data["site"] = True
    if line.startswith(_DATERANGE):
        marked = _ad_range(line)
        if marked is not None:
            data.setdefault("ad_ranges", []).append(marked)
        return False
    for tag in _PREFETCH_TAGS:
        if line.startswith(tag):
            uri = line[len(tag) :].strip()
            if uri:
                cut = state.pop("discontinuity", False) is True
                data.setdefault("prefetch", []).append((uri, cut))
            return True
    return False


def _utc(when: datetime) -> datetime:
    """A playlist's date; one without a zone is UTC's."""
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def _date(text: str | None) -> datetime | None:
    """An ISO 8601 date as a playlist writes it (`_utc`); None without one that reads."""
    if not text:
        return None
    try:
        return _utc(datetime.fromisoformat(text))
    except ValueError:
        return None


def _ad_range(line: str) -> tuple[str, datetime, datetime | None] | None:
    """An ad break's DATERANGE line (of the class `_AD_CLASS`, or whose ID starts `_AD_ID`):
    its ID, start and end (END-DATE, else the start plus DURATION or PLANNED-DURATION, at most
    `_AD_MAX_S` after the start; None: open, a range only while listed); None for another
    range, or one without a start."""
    values = {name: value.strip('"') for name, value in _ATTRIBUTE.findall(line[len(_DATERANGE) :])}
    ident = values.get("ID", "")
    if values.get("CLASS") != _AD_CLASS and not ident.startswith(_AD_ID):
        return None
    start = _date(values.get("START-DATE"))
    if start is None:
        return None
    try:
        longest = start + timedelta(seconds=_AD_MAX_S)
    except OverflowError:
        return None  # (a start at the end of time)
    end = _date(values.get("END-DATE"))
    for name in ("DURATION", "PLANNED-DURATION"):
        if end is not None:
            break
        try:
            seconds = float(values.get(name, ""))
        except ValueError:
            continue
        if math.isfinite(seconds) and seconds >= 0:
            end = start + timedelta(seconds=min(seconds, _AD_MAX_S))
    return ident, start, None if end is None else min(end, longest)


def _ad_ranges(playlist: Any) -> dict[str, tuple[datetime, datetime | None]]:
    """The ad breaks a parsed playlist marks (`_site_tags`), by ID: (start, end)."""
    data = getattr(playlist, "data", None)
    listed = data.get("ad_ranges") if isinstance(data, dict) else None
    return {ident or start.isoformat(): (start, end) for ident, start, end in listed or ()}


def _from_site(playlist: Any) -> bool:
    """A parsed playlist carries a live site's own tags (`_site_tags`)."""
    data = getattr(playlist, "data", None)
    return isinstance(data, dict) and data.get("site") is True


def _is_ad(
    segment: Any, ad_ranges: Iterable[tuple[datetime, datetime | None]], titled: bool = True
) -> bool:
    """A piece of a live site's ad break: its date (a prefetch piece's: the one it will have,
    `_with_prefetch`) falls in one of `ad_ranges`, each (start, end), the end not in it (None:
    open); or, `titled` (the playlist is a live site's: `_from_site`), its title names the ad
    server (`_AD_TITLE`)."""
    if titled and _AD_TITLE in str(segment.title or ""):
        return True
    dated = segment.current_program_date_time or segment.program_date_time
    if dated is None:
        return False
    dated = _utc(dated)
    return any(start <= dated and (end is None or dated < end) for start, end in ad_ranges)


def _date_of(segment: Any) -> float | None:
    """A piece's date as Unix seconds: its PROGRAM-DATE-TIME, else the last one before it plus
    the lengths since (a prefetch piece's, the one reckoned for it: `_with_prefetch`); None
    when the playlist dates none before it."""
    dated = segment.current_program_date_time or segment.program_date_time
    return None if dated is None else _utc(dated).timestamp()


def _is_prefetch(segment: Any) -> bool:
    """A piece still being made, listed after a live playlist's finished ones (`_with_prefetch`)."""
    values = getattr(segment, "custom_parser_values", None)
    return isinstance(values, dict) and values.get("prefetch") is True


def _finished(segments: Sequence[Any]) -> int:
    """How many of a playlist's segments are finished: those before its prefetch pieces."""
    count = len(segments)
    while count and _is_prefetch(segments[count - 1]):
        count -= 1
    return count


def _with_prefetch(playlist: Any) -> Any:
    """A live media playlist with its prefetch pieces (`_site_tags`) after the finished ones,
    each listed as the piece it will be (titled "prefetch"): the last finished piece's length
    (none listed: the target duration), key and map (fMP4: Twitch's remuxed as it comes), its date
    plus the lengths up to it (none without one), and a discontinuity written before its
    line. A finished playlist (ENDLIST) or a master has none; nor one whose pieces' length is
    not known."""
    data = getattr(playlist, "data", None)
    uris = data.get("prefetch") if isinstance(data, dict) else None
    if not uris or playlist.is_endlist or playlist.is_variant:
        return playlist
    segments = playlist.segments
    last = segments[-1] if segments else None
    duration = float(last.duration or 0) if last is not None else 0.0
    duration = duration if duration > 0 else float(playlist.target_duration or 0)
    if duration <= 0:
        return playlist
    dated = last.current_program_date_time if last is not None else None
    if dated is not None:
        dated += timedelta(seconds=float(last.duration or 0))
    sequence = (playlist.media_sequence or 0) + len(segments)
    for k, (uri, cut) in enumerate(uris):
        when = dated + timedelta(seconds=k * duration) if dated is not None else None
        piece = m3u8.Segment(
            uri=uri,
            base_uri=playlist.base_uri,
            duration=duration,
            title="prefetch",
            program_date_time=when,
            current_program_date_time=when,
            discontinuity=cut,
            media_sequence=sequence + k,
            custom_parser_values={"prefetch": True},
        )
        if last is not None:
            piece.key, piece.init_section = last.key, last.init_section
        segments.append(piece)
    return playlist


def _height(variant: Any) -> int:
    """A variant's picture height as its master names it (RESOLUTION); 0 when it names none."""
    resolution = variant.stream_info.resolution
    return int(resolution[1]) if resolution else 0


def _within(candidates: list[Any], max_height: int) -> list[Any]:
    """The variants a cap of `max_height` lines leaves (2.8, the live ⚙): those whose size is
    known and fits, else the smallest; all of them without a cap or when none names a size."""
    sized = [item for item in candidates if _height(item) > 0]
    if max_height <= 0 or not sized:
        return candidates
    fitting = [item for item in sized if _height(item) <= max_height]
    if fitting:
        return fitting
    smallest = min(_height(item) for item in sized)
    return [item for item in sized if _height(item) == smallest]


def _codec_rank(variant: Any) -> int:
    """How good a variant's video codec is, by its CODECS: AV1 3, HEVC 2, H.264 1, else 0."""
    best = 0
    for codec in str(variant.stream_info.codecs or "").lower().split(","):
        name = codec.strip().split(".", 1)[0]
        if name == "av01":
            best = max(best, 3)
        elif name in ("hvc1", "hev1", "hevc"):
            best = max(best, 2)
        elif name in ("avc1", "avc3", "h264"):
            best = max(best, 1)
    return best


def _variant_rank(variant: Any) -> tuple[int, int, int, int]:
    """What orders a master's variants that all name their height, best last: picture height,
    frame rate (to the whole frame: 29.97 is 30's, never above another codec of it), codec,
    then bandwidth (what a master does not name counts as 0)."""
    info = variant.stream_info
    return (
        _height(variant),
        round(float(info.frame_rate or 0)),
        _codec_rank(variant),
        info.bandwidth or 0,
    )


def _best_variant(candidates: list[Any]) -> Any:
    """The variant to play of `candidates`: by `_variant_rank` when each names its height;
    else by bandwidth alone, as before 2.15 (an IPTV master may list its source without a
    RESOLUTION beside sized smaller ones: the source plays, not the tallest it names)."""
    if all(_height(item) > 0 for item in candidates):
        return max(candidates, key=_variant_rank)
    return max(candidates, key=lambda item: item.stream_info.bandwidth or 0)


def _sound_only(variant: Any) -> bool:
    """A variant whose CODECS name sound alone, of a kind the remuxers read (2.14)."""
    codecs = str(variant.stream_info.codecs or "")
    kinds = [codec.strip().split(".", 1)[0].lower() for codec in codecs.split(",")]
    return bool(codecs) and all(kind in ("mp4a", "mp3", "ac-3", "ec-3") for kind in kinds)


def _select_manifest(
    content, url, max_height: int = 0, sound: bool = False
) -> tuple[Any, tuple[int, ...]]:
    """The playlist with only the variant to play left in a master (the best within
    `max_height` lines, `_within`), and the master's picture sizes (its playable variants'
    heights, largest first; none for a media playlist). A radio station's master (`sound`,
    2.14) with no video variant plays its best variant of sound alone (`_sound_only`)."""
    try:
        text = content.decode("utf-8-sig")
        playlist = m3u8.loads(text, uri=url, custom_tags_parser=_site_tags)
        if not playlist.is_variant:
            return _with_prefetch(_whole_segments(playlist)), ()
        candidates = [item for item in playlist.playlists if _video_compatible(item)]
        if not candidates and sound:
            candidates = [item for item in playlist.playlists if _sound_only(item)]
        if not candidates:
            raise SourceError("unsupported", _NO_VIDEO)
        heights = tuple(sorted({_height(item) for item in candidates} - {0}, reverse=True))
        selected = _best_variant(_within(candidates, max_height))
        groups = {
            "AUDIO": selected.stream_info.audio,
            "SUBTITLES": selected.stream_info.subtitles,
            "CLOSED-CAPTIONS": selected.stream_info.closed_captions,
            "VIDEO": selected.stream_info.video,
        }
        media = [
            item
            for item in playlist.media
            if groups.get(item.type) is not None and groups[item.type] == item.group_id
        ]
        # Alternate camera angles must not create competing video streams either.
        videos = [item for item in media if item.type == "VIDEO"]
        if videos:
            video = next((item for item in videos if item.default == "YES"), videos[0])
            media = [item for item in media if item.type != "VIDEO" or item is video]
        playlist.playlists[:] = [selected]
        playlist.media[:] = media
        selected.media = media
        playlist.iframe_playlists.clear()
        playlist.image_playlists.clear()
        # Steering could reintroduce discarded pathways/qualities.
        playlist.content_steering = None
        return playlist, heights
    except SourceError:
        raise
    except Exception:
        raise SourceError("unsupported", _INVALID_PLAYLIST) from None


def _is_playlist(prefix: bytes) -> bool:
    return prefix.lstrip(b"\xef\xbb\xbf\r\n\t ").startswith(b"#EXTM3U")


def _resolve(base: str, uri: str | None) -> str:
    """``uri`` relative to the playlist's final (redirected) URL; only HTTP(S) is allowed."""
    try:
        target = urljoin(base, uri or "")
        scheme = _origin(target)[0]
    except ValueError:
        scheme = ""
        target = ""
    if not target:
        raise SourceError("unsupported", _INVALID_PLAYLIST)
    if scheme not in ("http", "https"):
        raise SourceError("unsupported", _NON_HTTP)
    return target


def _key_method(key: Any) -> str:
    return str(key.method or "NONE").upper() if key is not None else "NONE"


def _checked(playlist: Any) -> list[Any]:
    """The segments `_check_media` checks: a finished playlist's all, a live one's newest
    `_CHECKED_SECONDS` of them."""
    segments = playlist.segments
    if playlist.is_endlist:
        return list(segments)
    start, total = len(segments), 0.0
    while start > 0 and total < _CHECKED_SECONDS:
        start -= 1
        total += float(segments[start].duration or 0)
    return list(segments[start:])


def _check_media(playlist: Any, base: str) -> None:
    """Reject what this fetcher cannot play, before fetching any of it: byte ranges (of a
    segment or an init section), keys other than AES-128, URIs other than HTTP(S). A live
    playlist's URIs are resolved for its newest segments (`_checked`): a DVR window lists
    hours of them, reloaded every few seconds, and the source fetches near its end (resolving
    each URI again as it fetches it); its key methods are looked at whole (a start further
    back than that window still meets no other key)."""
    segments = playlist.segments
    if (
        any(segment.byterange for segment in segments)
        or any(init.byterange for init in playlist.segment_map or ())
        or any(s.init_section is not None and s.init_section.byterange for s in segments)
    ):
        raise SourceError("unsupported", _BYTE_RANGES)
    if any(_key_method(segment.key) not in ("NONE", "AES-128") for segment in segments):
        raise SourceError("unsupported", _ENCRYPTION)
    resolved: set[str] = set()  # an init's or key's URI, which many segments share
    for segment in _checked(playlist):
        _resolve(base, segment.uri)
        uris = [segment.init_section.uri] if segment.init_section is not None else []
        method = _key_method(segment.key)
        if method == "AES-128":
            if not segment.key.uri:
                raise SourceError("unsupported", _UNDECRYPTABLE)
            uris.append(segment.key.uri)
        elif method != "NONE":
            raise SourceError("unsupported", _ENCRYPTION)
        for uri in uris:
            if uri not in resolved:
                resolved.add(uri)
                _resolve(base, uri)


def _check_audio(playlist: Any, url: str) -> str | None:
    """Only the default AUDIO rendition matters: its playlist's URL when it is a separate one
    (2.2: woven into the variant's TS, `AudioWeaver`), else None. The variant may carry that
    audio too (some multi-track restream servers name each track's playlist and mux the first
    into the video's): its first segment decides (`HlsSource._with_audio`)."""
    audio = [item for item in playlist.media if item.type == "AUDIO"]
    if not audio:
        return None
    default = next((item for item in audio if item.default == "YES"), audio[0])
    dropped = [
        item.name or item.language or "unnamed"
        for item in audio
        if item.uri and item is not default
    ]
    if dropped:
        log.info("Alternate audio renditions are not time-shifted: %s.", ", ".join(dropped))
    return _resolve(url, default.uri) if default.uri else None


def _sniff(http: _Http, response: Any) -> tuple[bytes, bytes | None]:
    """The first bytes, and the whole playlist when the body starts with ``#EXTM3U``."""
    prefix = http.read_prefix(response)
    if not _is_playlist(prefix):
        return prefix, None
    content = http.read_all(response, prefix, _MANIFEST_LIMIT)
    if len(content) > _MANIFEST_LIMIT:
        raise SourceError("unsupported", _TOO_LARGE)
    return prefix, content


def _load_playlist(http: _Http, url: str) -> tuple[bytes, str]:
    response = http.get(url)
    try:
        _prefix, content = _sniff(http, response)
        final = str(response.url)
    finally:
        http.release(response)
    if content is None:
        raise _NotPlaylist()
    return content, final


class _Media(NamedTuple):
    """`_media_playlist`'s answer."""

    playlist: Any  # the checked media playlist
    url: str  # its final URL
    separate: str | None  # the separate default audio playlist a master named, if any
    heights: tuple[int, ...] = ()  # 2.8: the master's picture sizes, largest first
    height: int = 0  # 2.8: the chosen variant's (0: not known)


def _media_playlist(http: _Http, content: bytes, url: str, max_height: int = 0) -> _Media:
    """Follow the best variant (within `max_height` lines, 2.8) down to a checked media
    playlist and its final URL; and the separate default audio playlist a master on the way
    named (`_check_audio`), if any, and the first master's sizes."""
    separate: str | None = None
    heights: tuple[int, ...] = ()
    height = 0
    for _hop in range(_PLAYLIST_HOPS):
        playlist, sizes = _select_manifest(content, url, max_height, http.station)
        if not playlist.is_variant:
            _check_media(playlist, url)
            return _Media(playlist, url, separate, heights, height)
        if not heights:
            heights, height = sizes, _height(playlist.playlists[0])
        separate = _check_audio(playlist, url) or separate
        content, url = _load_playlist(http, _resolve(url, playlist.playlists[0].uri))
    raise SourceError("unsupported", _INVALID_PLAYLIST)


def _iv(key: Any, sequence: int) -> bytes:
    if not key.iv:
        return sequence.to_bytes(_BLOCK, "big")
    try:
        value = int(key.iv, 16)
    except ValueError:
        value = -1
    if not 0 <= value < 1 << 128:
        raise _BadSegment(_UNDECRYPTABLE)
    return value.to_bytes(_BLOCK, "big")


class _Decryptor:
    """AES-128-CBC as a stream: the last block waits for the segment's end, then is unpadded."""

    def __init__(self, key: bytes, iv: bytes) -> None:
        self._cipher = AES.new(key, AES.MODE_CBC, iv=iv)
        self._held = b""

    def update(self, data: bytes) -> bytes:
        held = self._held
        total = len(held) + len(data)
        hold = total % _BLOCK + _BLOCK
        if total <= hold:
            self._held = held + data
            return b""
        plain_len = total - hold
        if not held:
            self._held = data[plain_len:]
            return self._cipher.decrypt(memoryview(data)[:plain_len])
        if plain_len <= len(held):
            out = self._cipher.decrypt(held[:plain_len])
            self._held = held[plain_len:] + data
            return out
        # Decrypt the boundary block covering `held` + prefix of `data`, then the bulk of `data`.
        take = (_BLOCK - (len(held) % _BLOCK)) % _BLOCK
        first = self._cipher.decrypt(held + data[:take])
        rest_end = plain_len - len(held)
        self._held = data[rest_end:]
        if rest_end > take:
            return first + self._cipher.decrypt(memoryview(data)[take:rest_end])
        return first

    def finish(self) -> bytes:
        if len(self._held) != _BLOCK:
            raise _BadSegment(_UNDECRYPTABLE)
        try:
            return unpad(self._cipher.decrypt(self._held), _BLOCK)
        except ValueError:
            pass
        raise _BadSegment(_UNDECRYPTABLE)


def _skippable(error: Exception) -> tuple[SourceError, bool] | None:
    """How a segment's key or request failure is skipped (failure, is-content), if it can be.

    A missing segment or key (404/410), a request that used up its reconnect schedule and
    damaged content are skippable; anything else ends the session.
    """
    if isinstance(error, _BadSegment):
        return SourceError("unsupported", error.message), True
    if isinstance(error, _Exhausted):
        return SourceError("network", _RECEIVE_FAILED), False
    if isinstance(error, requests.exceptions.HTTPError):
        status = _status(error)
        if status in _SKIPPABLE_STATUS:
            return SourceError("http", status=status), False
    return None


def _require_ts(data: bytes) -> None:
    if data[0] != 0x47 or (len(data) > _PACKET and data[_PACKET] != 0x47):
        raise _BadSegment(_NOT_TS)


def _checked_ts(blocks: Iterator[bytes]) -> Iterator[bytes]:
    """Pass blocks on once the segment's first bytes have TS sync at offsets 0 and 188."""
    head = b""
    checked = False
    for block in blocks:
        if not block:
            continue
        if checked:
            yield block
            continue
        head += block
        if len(head) > _PACKET:
            _require_ts(head)
            checked = True
            yield head
    if head and not checked:
        _require_ts(head)
        yield head


def _back_from_end(segments: Sequence[Any], seconds: float) -> int:
    """The index where the segments' EXTINF, summed from the end, reaches `seconds`."""
    total = 0.0
    for index in range(len(segments) - 1, -1, -1):
        total += float(segments[index].duration or 0)
        if total >= seconds:
            return index
    return 0


class HlsSource:
    """HLS of MPEG-TS segments: live reloads, AES-128 and discontinuity markers.

    Live failures are survived where a player would survive them:
    - a missing (404/410), gap-tagged, damaged or persistently failing segment (or key) is
      skipped with a marker; three failures in a row end the session;
    - a stale playlist copy is waited out; a media-sequence restart, or falling behind the
      window, resumes at the live start;
    - a copy of another origin group (2.6.1: two groups behind one address, each numbering and
      naming its own encoding, a connection pinned to one) is set aside and the playlist asked
      for again on a new connection each second, until such copies persist as long as a stale
      copy is waited out (at least 4 s): a restart, or ours went down, followed with a marker
      (`_other_copy`); a Twitch piece being made, listed finished under another name, is not
      one (`_relisted`);
    - reloads that bring no new segment for 60 s (download time excluded) time out;
    - a live playlist's reload that keeps failing (a broken connection, a 5xx) through the
      quick delays is asked for again after the long ones, for as long as it is read
      (`_reload`; a server part's fails as before).

    Fragmented MP4 (CMAF) segments, a playlist with an init section (EXT-X-MAP), are fetched
    whole and remuxed to TS (`Fmp4Remuxer`), the init loaded whenever its URI changes: one
    encrypted (CENC, SAMPLE-AES) or of a codec not remuxed leaves the channel unsupported
    (direct play) at its first segment, as any segment that is not TS did before. A Twitch
    piece still being made (its re-encoded variants; `_site`, ruling R29) is remuxed as it
    comes instead, each moof and its mdat passed on as they arrive (`_remuxing`), unless a
    separate audio rendition is woven in (that waits for the whole piece); one cut off after
    some of it played is skipped with a marker, as a broken body is.

    A master that names a separate default audio playlist is followed to its variant. When the
    variant's first segment lists no audio of its own in its program tables, the separate
    playlist (MPEG-TS, packed ADTS or fMP4 segments, the last remuxed to TS first) is woven in
    (2.2, `_with_audio`): each video segment waits for the audio segment of the same media
    sequence number, and passes on as one TS with it (`AudioWeaver`); a missing audio segment
    leaves its video segment silent. An audio playlist that cannot be read, or whose fMP4
    init cannot be remuxed, leaves the channel unsupported, as before.

    Segments are joined with each PID's continuity counter running on (`ContinuityJoiner`):
    some CDNs package every segment on its own, its counters restarting at 0, and VLC took
    each join for a break on every PID, losing its clock (2.0.2). At a discontinuity marker
    the counters run on too, and the first PCR after it carries the discontinuity indicator:
    the bytes tell VLC the time base changed (the marker itself only reaches the segmenter).
    """

    hls = True

    def __init__(
        self,
        http: _Http,
        playlist: Any,
        url: str,
        live_delay: float,
        target: float | None = None,
        extra: float = 0.0,
        *,
        separate_audio: str | None = None,
        capture: _Capture | None = None,
        window: Mapping[str, Any] | None = None,
        hold: Callable[..., bool] | None = None,
        heights: tuple[int, ...] = (),
        height: int = 0,
        max_height: int = 0,
        after_seq: int | None = None,
        copy: bytes | None = None,
        origin: str | None = None,
        sound_from: int | None = None,
    ) -> None:
        """`sound_from` (2.14, a resumed station's): its packed sound's first PTS (where the
        old run's ended; `_station_ts`). `origin` (2.9): the channel's own address when a
        master led to `url`, its variant:
        asked again once the variant's playlist is gone (`_reload`). `window` (2.7): a server
        part, `{"back_s": seconds, "until_seq": sequence}`: it starts that far back from the
        playlist's end and its input ends before that media
        sequence (the live buffer's first), placed in time by `part_wall`; a provider
        archive's, `{"until_s": seconds}`, starts at its first segment (the helper ends it
        at that much media). 2.15, a site's recording of the running broadcast (a recording
        part): `{"from_s", "stop_s", "stop_date", "grows", "reload_s"}`: it starts at the piece
        holding `from_s` seconds of its listing and its input ends before the first piece
        that begins at or after `stop_date` (its PROGRAM-DATE-TIME, Unix seconds; an undated
        piece: at `stop_s` of its listing), a piece's edge; `grows`: its listing goes on
        though it says it ends (Kick's says ENDLIST while it grows), read again every
        `reload_s` until its stop; `stop_ahead_s`: from its stop on, `hold` is asked with that
        many seconds (its pacing there, `_paced`). `heights` and `height` (2.8): its master's
        picture sizes and the variant's; `max_height`: the cap it was chosen under, which a
        reload's keeps.
        `after_seq` (2.8): a resumed run's start goes on after that media sequence (the run it
        joins, `_start`). `copy`: the bytes `playlist` was parsed from, when its address
        answered with it (a reload's same copy is not parsed again, `_reloaded`)."""
        self.user_agent = http.user_agent
        self.heights, self.height, self._max_height = heights, height, max_height
        self._after = after_seq if window is None else None
        # The last copy of the media playlist parsed: (its URL, its bytes, the parse).
        self._last_copy: tuple[str, bytes, Any] | None = (
            (url, copy, playlist) if copy is not None else None
        )
        self._lag_logged: float | None = None  # when the lag line was last logged (monotonic)
        self._whole_seq: int | None = None  # the last segment that arrived whole's sequence
        back = window.get("back_s") if window is not None else None
        if window is not None and back is None and _archive_window(window):
            back = math.inf  # 2.7: a provider archive's playlist begins at the moment asked
        # 2.15: a site's recording of the running broadcast (`_recording_window`)
        recording = window is not None and _recording_window(window)
        self._recording = recording
        self._from = _seconds(window.get("from_s")) if recording and window else None
        self._stop_s = _seconds(window.get("stop_s")) if recording and window else None
        self._stop_date = _seconds(window.get("stop_date")) if recording and window else None
        # ... and how far past its stop it reads on while its listing goes on (2.15: its join
        # then lies inside the buffer by that much, room for the buffer's start to move on)
        self._late_s = _seconds(window.get("late_s")) if recording and window else None
        self._grows = bool(window.get("grows")) if recording and window else False
        self._reload_s = _seconds(window.get("reload_s")) if recording and window else None
        self._stop_ahead = _seconds(window.get("stop_ahead_s")) if recording and window else None
        self._part_start: float | None = None  # its first piece's place in its listing (s)
        self._part_date: float | None = None  # ... and that piece's date (None: undated)
        self._listed = 0.0  # how much its listing lists, as last read (s)
        if recording:
            back = math.inf
        before = window.get("before_s") if window is not None else None
        until = window.get("until_seq") if window is not None else None
        self._back = float(back) if isinstance(back, (int, float)) else None
        self._before = float(before) if isinstance(before, (int, float)) else None
        self._until = until if type(until) is int else None
        self._stop_dropped = False  # another encoding persisted: its stop is not this one's
        self._part_wall: float | None = None
        self._part_media: float | None = None  # the media before its stop, as first listed
        self._hold = hold  # 2.7: fetch no further segment while it says so (pacing)
        self._http = http
        self._capture = capture
        self._playlist = playlist
        # The master named a separate default audio playlist: the first segment shows whether
        # the variant carries audio of its own, or the separate one is woven in (`_with_audio`).
        self._audio_url = separate_audio
        self._audio_unknown = separate_audio is not None
        self._weaver: AudioWeaver | None = None
        self._audio_list: dict[int, Any] = {}  # the audio playlist's segments by sequence
        self._audio_base = ""
        self._audio_target = 0.0  # its target duration
        self._audio_loaded = -math.inf  # when it was (re)loaded last (time.monotonic)
        self._audio_next: int | None = None  # the audio segment to fetch next (None: find it)
        # The tail of the newest video segment whose sound is not listed yet (`_pass_covered`),
        # and the end of that segment (90 kHz).
        self._held = b""
        self._held_end = 0
        self._audio_ended = False  # it is finished (ENDLIST): no reload lists more
        # Fragmented MP4 remuxed to TS: the variant's, and the separate audio's (no PCR: its
        # PES are woven into the video's TS), each with the URI of the init it read last.
        self._remuxer = Fmp4Remuxer()
        self._sound_muxer: AudioMuxer | None = None  # 2.14: a station's packed sound ...
        self._sound_from = sound_from  # ... and where a resumed run's goes on
        self._init: str | None = None
        self._audio_remuxer = Fmp4Remuxer(pcr=False)
        self._audio_init: str | None = None
        self._url = url
        self._origin = origin if origin != url else None
        self._live_delay = live_delay
        self._target = target  # the session's target (None: start at live_delay only)
        self._extra = extra  # what the session adds to its target (Auto's learned extra)
        self._loaded = time.monotonic()
        self._burst = float(playlist.target_duration or 0)
        self._window = 0.0  # 2.7: how long a live playlist's window lasts (0.0: finished)
        self._edge_sequence: int | None = None  # its newest segment's media sequence
        self._prefetching = False  # its playlist lists prefetch pieces (`_with_prefetch`)
        self._prefetch_until = -math.inf  # ... or did lately (`_PREFETCH_HOLD_PIECES`): till then
        # A live site's ad breaks (`_is_ad`): the ranges known (by ID) and those to judge the
        # copy read last by, and whether its pieces are being skipped now (since when).
        self._ads: dict[str, tuple[datetime, datetime | None]] = {}
        self._ranges: list[tuple[datetime, datetime | None]] = []
        self._site = False  # its playlist carried a live site's own tags once (`_from_site`)
        self._ad_break = False
        self._ad_since = 0.0
        self._note_window(playlist)
        self._keys: dict[str, bytes] = {}
        self._recent: deque[str] = deque(maxlen=_RECENT_SEGMENTS)
        # The pieces being made passed (fetched, or skipped as an ad's) by media sequence: the
        # date reckoned for each and its length (`_relisted`), the newest `_RECENT_SEGMENTS`.
        self._prefetched: dict[int, tuple[datetime | None, float]] = {}
        self._discontinuity_sequence = playlist.discontinuity_sequence
        self._failures = 0
        self._started = False  # bytes were yielded
        self._delivered = False  # a segment arrived whole
        self._pending = False  # a Discontinuity is due before the next bytes
        self._joiner = ContinuityJoiner()  # the segments' counters run on across joins
        self._serial = 0  # segments started so far
        self._sequence: int | None = None  # 2.7: the media sequence of the one started last
        self._dated: float | None = None  # ... and its date (`_date_of`; None: undated)
        self._fetching = 0.0  # the EXTINF of the segment being fetched (0.0: none)
        self._rest = 0.0  # the EXTINF of the listed segments after it
        self._last_whole: tuple[int, float] | None = None  # (serial, EXTINF) of the last whole
        # The playlist is finished (ENDLIST), or a server part's input ends (2.7).
        self._finite = bool(playlist.is_endlist) or self._back is not None

    @property
    def burst_s(self) -> float:
        """The media playlist's target duration, updated on every reload; 0.0 while it lists
        prefetch pieces: they come as they are made, not a target duration at a time."""
        return 0.0 if self._prefetching else self._burst

    @property
    def prefetching(self) -> bool:
        """Its playlist lists prefetch pieces (a live site's newest, read as they are made:
        `_with_prefetch`), as last read or lately (`_PREFETCH_HOLD_PIECES`)."""
        return self._prefetching

    @property
    def secure(self) -> bool:
        """Its media playlist's address is HTTPS (2.7.1: the helper's state says so)."""
        return self._url.lower().startswith("https://")

    @property
    def segment_serial(self) -> int:
        """Counts the segments started: it changes as the next segment's first bytes come."""
        return self._serial

    @property
    def window_s(self) -> float:
        """How long the live playlist's window lasts, its segments' EXTINF summed (2.7: a
        server that keeps hours offers them past the buffer); 0.0 once it is finished."""
        return self._window

    @property
    def until_seq(self) -> int | None:
        """A server part's stop (2.7): its input ends before this media sequence."""
        return self._until

    @until_seq.setter
    def until_seq(self, seq: int | None) -> None:
        if not self._stop_dropped:  # (its numbers are another encoding's then)
            self._until = seq  # the live buffer's start moved (any thread: one attribute)

    @property
    def until_dropped(self) -> bool:
        """A server part's stop went: another encoding persisted (2.7, `_other_copy`)."""
        return self._stop_dropped

    @property
    def part_media_s(self) -> float | None:
        """A server part's media from its first segment to its stop (2.7: the session
        places it flush against the buffer's segment that begins the stop)."""
        return self._part_media

    @property
    def part_wall(self) -> float | None:
        """A server part's first segment's time of day (2.7); None before it, or else."""
        return self._part_wall

    @property
    def part_start_s(self) -> float | None:
        """A recording part's first piece's place in its listing, in seconds (2.15)."""
        return self._part_start

    @property
    def part_date(self) -> float | None:
        """A recording part's first piece's PROGRAM-DATE-TIME (Unix seconds; 2.15)."""
        return self._part_date

    @property
    def listed_s(self) -> float | None:
        """How much a recording part's listing lists now, in seconds (2.15); None else."""
        return self._listed if self._recording else None

    @property
    def edge_sequence(self) -> int | None:
        """The media sequence of the newest segment its playlist lists (2.7)."""
        return self._edge_sequence

    def _note_window(self, playlist: Any) -> None:
        self._note_ads(playlist)
        segments = playlist.segments
        live = not playlist.is_endlist
        finished = _finished(segments)  # (prefetch pieces are still being made)
        now = time.monotonic()
        if finished < len(segments) or (
            self._prefetching and segments and self._ad(segments[-1])
        ):  # (an ad break's copies list none: it lasts through the break)
            piece = float(segments[-1].duration or 0)
            self._prefetch_until = now + _PREFETCH_HOLD_PIECES * piece
        self._prefetching = now < self._prefetch_until
        window = sum(
            float(segment.duration or 0) for segment in itertools.islice(segments, finished)
        )
        self._window = window if live else 0.0
        if segments:
            self._edge_sequence = (playlist.media_sequence or 0) + len(segments) - 1

    def _note_ads(self, playlist: Any) -> None:
        """The ad breaks a copy marks (`_ad_ranges`) join those known; the copy's pieces are
        judged by these (`_ranges`): a range with an end stays known after the piece it was
        listed with left the playlist (the newest `_AD_RANGES_KEPT`), an open one only while
        it is listed. A live site's playlist once, its pieces' titles count too (`_site`)."""
        self._site = self._site or _from_site(playlist)
        listed = _ad_ranges(playlist)
        known = self._ads
        for ident, marked in listed.items():
            if marked[1] is not None:
                known.pop(ident, None)
                known[ident] = marked
        while len(known) > _AD_RANGES_KEPT:
            del known[next(iter(known))]
        self._ranges = list(known.values()) + [m for m in listed.values() if m[1] is None]
        if self._site:
            self._read_twitch(playlist.segments)

    def _read_twitch(self, segments: Sequence[Any]) -> None:
        """What a Twitch copy's tags leave unsaid. Its pieces still being made from a cut on,
        after a finished piece of the channel's, are a break's first pieces (`_CUT_AD`): their
        dates are only reckoned, and the break's range may come in a later copy (a cut after
        a finished ad piece is the channel's return: its pieces are judged as ever). And a
        discontinuity between two of the channel's own pieces is none (Twitch writes some
        wrongly): nothing is marked there. A copy's first piece keeps its own."""
        finished = _finished(segments)
        if 0 < finished < len(segments) and not self._ad(segments[finished - 1]):
            cut = False
            for segment in segments[finished:]:
                cut = cut or bool(segment.discontinuity)
                if cut:
                    segment.custom_parser_values[_CUT_AD] = True
        before: bool | None = None  # whether the piece before is an ad's (None: none)
        for segment in segments:
            ad = self._ad(segment)
            if segment.discontinuity and before is False and not ad:
                segment.discontinuity = False
            before = ad

    def _ad(self, segment: Any) -> bool:
        """A piece of the copy read last is an ad break's (`_is_ad`, or a Twitch piece being
        made after a cut from the channel: `_read_twitch`)."""
        if _is_ad(segment, self._ranges, self._site):
            return True
        values = getattr(segment, "custom_parser_values", None)
        return self._site and isinstance(values, dict) and values.get(_CUT_AD) is True

    @property
    def segment_sequence(self) -> int | None:
        """The media sequence of the segment whose bytes come now (2.7); None before one."""
        return self._sequence

    @property
    def segment_date(self) -> float | None:
        """The date of the segment whose bytes come now, as Unix seconds (`_date_of`): the
        helper places the site's clock on its timeline by it (the statistics' "Behind the
        broadcaster"); None while it is undated, or before one."""
        return self._dated

    @property
    def fmp4(self) -> bool:
        """Its segments are fragmented MP4 (CMAF), remuxed to TS: an init section was read."""
        return self._init is not None

    @property
    def segment_s(self) -> float:
        """The EXTINF seconds of the segment being fetched; 0.0 once every listed one came."""
        return self._fetching

    @property
    def last_whole(self) -> tuple[int, float] | None:
        """(`segment_serial`, EXTINF) of the last segment that arrived whole: the helper
        measures the media/EXTINF ratio of those (2.1: a wrong EXTINF moved the start). A
        segment that failed (404, skipped) is never one."""
        return self._last_whole

    @property
    def finite(self) -> bool:
        """The playlist is finished (ENDLIST): a clip, played from its beginning."""
        return self._finite

    @property
    def rest_s(self) -> float:
        """The EXTINF seconds of the listed segments after the one being fetched: with what
        that one still holds, the media to come before the source has caught up (2.1: the
        helper predicts the live edge then, so a tune need not wait for all of it)."""
        return self._rest

    def chunks(self) -> Iterator[Chunk]:
        return _guarded(self._http, self._run(), self._capture)

    def listen_retries(self, listener: Callable[[float | None], None] | None) -> None:
        """`listener(at)` hears the time of day of the next try before each long wait for the
        channel (`_ENDLESS_DELAYS`), and None once a try answered; it runs in the reading
        thread."""
        self._http.on_retry = listener

    def retry_now(self) -> None:
        """A long wait for the channel ends now (any thread)."""
        self._http.wake()

    def close(self) -> None:
        self._http.close()
        if self._capture is not None:
            self._capture.flush()

    def wait_closed(self, timeout: float) -> bool:
        if self._capture is not None:
            self._capture.flush()
        return self._http.wait_closed(timeout)

    def _mark(self) -> None:
        # A break before the first segment needs no marker.
        self._pending = self._pending or self._started

    @property
    def whole_seq(self) -> int | None:
        """The media sequence of the last segment that arrived whole (2.8: a resume of the
        session goes on after it)."""
        return self._whole_seq

    def _start(self, playlist: Any) -> int:
        """The first segment to fetch: `_depth` seconds from a live playlist's end; a server
        part's `back_s` from it (2.7). A resumed run that joins an earlier one (`after_seq`,
        2.8) starts after that run's last segment when its playlist still lists the one after
        it (or lists up to it) and that is no further back than its depth: what the earlier
        run brought is not brought twice. Only its first start: a later one is any start's.

        The end is the last finished piece's: a live site's prefetch pieces (`_with_prefetch`)
        are still being made. A live start under a live delay up to `_PREFETCH_DELAY_MAX_S`
        is the first of them: what it holds comes at once, the rest as it is made (Kick's
        start three 6 s target durations back played 7.6 s behind the clock). Under a longer
        one (Stable) the piece that begins the session's target before them (2026-11-25,
        replacing ruling R4's depth: 18 s back on Kick where Stable aims at 6 s): the live edge
        is in the first of them, so that start is at least the target behind it, and the
        session picks its start at the target from what it brings, at once. A resumed run
        still joins its earlier one as far back as the depth."""
        finished = playlist.segments[: _finished(playlist.segments)]
        if self._recording:
            return self._recording_start(finished)
        if self._back is not None:
            segments, first = finished, playlist.media_sequence or 0
            until = self._until
            if (
                self._before is not None
                and until is not None
                and first < until <= first + len(segments)
            ):  # counted back from its stop: at least the segment before it
                return _back_from_end(segments[: until - first], self._before)
            return _back_from_end(segments, self._back)
        if playlist.is_endlist:
            return 0
        depth = start = _back_from_end(finished, self._depth(playlist))
        if len(finished) < len(playlist.segments):
            if self._live_delay <= _PREFETCH_DELAY_MAX_S:
                start = len(finished)
            elif self._target is not None:  # Stable: its target back, never past the depth
                start = max(depth, _back_from_end(finished, self._target + max(0.0, self._extra)))
        after, self._after = self._after, None
        if after is not None:
            following = after + 1 - (playlist.media_sequence or 0)
            if depth <= following <= len(playlist.segments):
                return following
        return start

    def _recording_start(self, segments: Sequence[Any]) -> int:
        """A recording part's first piece (2.15): the one holding `from_s` seconds of its
        listing (past what it lists yet: after its last, to come as it grows); its place and
        date are kept for the session, which places the part by them."""
        at = 0.0
        index = 0
        wanted = self._from or 0.0
        for index, segment in enumerate(segments):
            length = float(segment.duration or 0)
            if at + length > wanted:
                break
            at += length
        else:
            index = len(segments)
        self._part_start = at
        self._part_date = _date_of(segments[index]) if index < len(segments) else None
        return index

    def set_stop(self, stop_date: float | None, stop_s: float | None) -> None:
        """2.15: a recording part's stop moves (the live buffer's start moved on: eviction);
        any thread (one attribute each)."""
        self._stop_date, self._stop_s = stop_date, stop_s

    def _beyond(self, segment: Any, at: float, late: bool, end: bool) -> bool:
        """Whether a recording part's piece at place `at` begins (`end`: ends) at or past its
        stop, or (`late`) its stop and `late_s` more: by its date when it has one, else by
        its place in the listing."""
        more = (self._late_s or 0.0) if late else 0.0
        length = float(segment.duration or 0) if end else 0.0
        dated = _date_of(segment)
        if dated is not None and self._stop_date is not None:
            return dated + length >= self._stop_date + more - _STOP_SLACK_S
        return self._stop_s is not None and at + length >= self._stop_s + more - _STOP_SLACK_S

    def _reaches_stop(self, segment: Any, at: float, last: bool = False) -> bool:
        """A recording part's piece at place `at` is its last (2.15): it ends at or past its
        stop and `late_s` more, or it is the last its listing lists and ends at or past its
        stop (the next is never waited for there: Kick's lists in steps)."""
        return self._beyond(segment, at, True, True) or (
            last and self._beyond(segment, at, False, True)
        )

    def _past_stop(self, segment: Any, at: float) -> bool:
        """A recording part's piece that begins at or after its stop and `late_s` more."""
        return self._beyond(segment, at, True, False)

    def _paced(self, segment: Any, at: float) -> bool:
        """`hold` for the piece at place `at` (asked again as it waits: its stop may move).
        2.15: a recording part fetched far ahead for AI captions keeps `stop_ahead_s` from its
        stop on, so its input ends no sooner than it did: its join's room in the buffer
        (`late_s`) stays more than that, as the buffer's start moves on."""
        assert self._hold is not None
        if self._stop_ahead is not None and self._beyond(segment, at, False, False):
            return self._hold(self._stop_ahead)
        return self._hold()

    def _depth(self, playlist: Any) -> float:
        """How far back from a live playlist's end the start goes (2.1).

        Without the session's target, ``live_delay``. With it, the target (the source's
        segment duration, when that is larger, under any latency) and one and a half segments
        more (a start at the target is half a segment further back than it, the target being
        the mean lag over a batch, and one segment more is the room to choose), and at least
        ``live_delay`` and the playlist's HOLD-BACK, or three target durations without one
        (the HLS spec's advice); plus the session's extra. A sparse-PCR channel's 10 s
        segments fetched from 6 s before the end gave one segment, and VLC ran dry before
        the next landed.
        """
        if self._target is None:
            return self._live_delay
        duration = float(playlist.target_duration or 0)
        control = playlist.server_control
        hold_back = float(control.hold_back or 0) if control is not None else 0.0
        advised = hold_back if hold_back > 0 else 3 * duration
        room = max(self._target, duration) + 1.5 * duration
        return max(self._live_delay, advised, room) + max(0.0, self._extra)

    def _restarted(self, playlist: Any, base: str, stalled: float) -> bool:
        """For a playlist whose newest segment is older than the last one fetched: whether
        the stream restarted (True) or a lagging server sent a stale copy (False).

        Segments are compared by name without rotating tokens (path prefix, query). An
        empty copy, or one with a lower discontinuity sequence, is stale; ``stalled`` is the
        time since the last reload that brought new segments finished downloading them.
        """
        if not playlist.segments:
            return False
        names = {_identity(_resolve(base, segment.uri)) for segment in playlist.segments}
        if names.isdisjoint(self._recent):
            return True
        if (playlist.discontinuity_sequence or 0) > (self._discontinuity_sequence or 0):
            return True
        return stalled >= _STALE_TARGETS * float(playlist.target_duration or 1)

    def _other_copy(self, playlist: Any, base: str, next_sequence: int, quiet: float) -> bool:
        """Whether this copy is another origin group's (2.6.1: two groups behind one address,
        each numbering and naming its own encoding, answering in turn): it names the segment
        last fetched otherwise (but a Twitch piece being made relisted finished: `_relisted`);
        or it lists none of them and is numbered ahead further than `quiet` (the time since a
        copy of ours) explains, or behind with none of their names and no newer discontinuity
        sequence (a stale copy overlaps; a restart says so)."""
        if not self._recent:
            return False
        first = playlist.media_sequence or 0
        segments = playlist.segments
        for sequence in range(next_sequence - 1, next_sequence - 1 - len(self._recent), -1):
            index = sequence - first
            if 0 <= index < len(segments) and not segments[index].gap_tag:
                segment = segments[index]
                if _identity(_resolve(base, segment.uri)) in self._recent:
                    return False
                return not self._relisted(segment, sequence, segments)
        if first > next_sequence:  # a fall behind the window comes no faster than its segments
            step = 0.5 * max(1.0, float(playlist.target_duration or 0))
            return first - next_sequence > math.ceil(quiet / step) + 3
        if first + len(segments) >= next_sequence:  # it goes on from where ours stops
            return False
        if (playlist.discontinuity_sequence or 0) > (self._discontinuity_sequence or 0):
            return False
        names = {_identity(_resolve(base, segment.uri)) for segment in segments}
        return names.isdisjoint(self._recent)

    def _passed(self, segment: Any, sequence: int) -> None:
        """A piece being made was passed (fetched, or skipped as an ad's): its media sequence
        is remembered with the date reckoned for it and its length (`_relisted`)."""
        dated = segment.current_program_date_time or segment.program_date_time
        known = self._prefetched
        known.pop(sequence, None)
        known[sequence] = (None if dated is None else _utc(dated), float(segment.duration or 0))
        while len(known) > _RECENT_SEGMENTS:
            del known[next(iter(known))]

    def _relisted(self, segment: Any, sequence: int, segments: Sequence[Any]) -> bool:
        """A Twitch copy's finished piece at the media sequence of a piece being made that was
        passed (`_passed`) is that piece, listed under another name (2026-11-25: in its next
        copy, the same bytes and dated as reckoned): its date is within half a piece of the one
        reckoned for it, or either is unknown and the copy (`segments`) lists pieces being made.
        Only Twitch relists so (`_site`, ruling R23): any other source's other origin group
        is judged by its names alone, as before (2.6.1). On Twitch a group numbering the same
        pieces on the same clock, or an undated one listing pieces being made, reads as ours."""
        if not self._site:
            return False
        known = self._prefetched.get(sequence)
        if known is None or _is_prefetch(segment):
            return False
        reckoned, length = known
        dated = segment.current_program_date_time or segment.program_date_time
        if reckoned is None or dated is None:
            return _finished(segments) < len(segments)
        return abs((_utc(dated) - reckoned).total_seconds()) <= length / 2

    def _run(self) -> Iterator[Chunk]:
        http, playlist, url = self._http, self._playlist, self._url
        loaded = progress = ours = self._loaded
        other: float | None = None  # when copies of another origin group began
        next_sequence: int | None = None
        ads_from: float | None = None  # when the copies began to list only ad pieces
        ads_said = False  # ... and that they did for `_AD_MAX_S`
        while True:
            first = playlist.media_sequence or 0
            newest = first + len(playlist.segments) - 1
            stale = False
            if next_sequence is not None:
                doubtful = self._other_copy(playlist, url, next_sequence, loaded - ours)
            else:  # 2.7: a server part's stop must be in the copy it starts from
                doubtful = self._until is not None and not first <= self._until <= newest + 1
            if doubtful:
                if other is None:
                    other = loaded
                    log.info("An HLS playlist copy numbers another encoding; waiting for ours.")
                bound = max(_OTHER_COPY_S, _STALE_TARGETS * float(playlist.target_duration or 0))
                if loaded - other < bound:
                    if http.wait(_OTHER_RELOAD_S - (time.monotonic() - loaded)):
                        raise _Closed()
                    http.reconnect()  # its server may stay with that group
                    loaded = time.monotonic()
                    content, final = http.fetch(lambda: _load_playlist(http, url))
                    playlist, url = _media_playlist(http, content, final, self._max_height)[:2]
                    continue
                log.info("The other HLS encoding persisted; following it.")
                if self._until is not None:  # a server part's stop is ours: it plays on
                    self._until, self._stop_dropped = None, True
                if next_sequence is not None:
                    self._mark()
                    next_sequence = first + self._start(playlist)  # its numbers are not ours
                    self._prefetched.clear()
            other, ours = None, loaded
            self._note_window(playlist)
            if self._recording:
                self._listed = sum(float(s.duration or 0) for s in playlist.segments)
            if next_sequence is None:
                start = self._start(playlist)
                next_sequence = first + start
                if self._back is not None and not self._recording:  # 2.7: where it sits
                    listed = playlist.segments[start : _finished(playlist.segments)]
                    after = sum(float(s.duration or 0) for s in listed)
                    self._part_wall = _wall_time() - after
                    if self._until is not None and first <= self._until <= newest + 1:
                        stop = playlist.segments[start : self._until - first]
                        self._part_media = sum(float(s.duration or 0) for s in stop)
            elif first > next_sequence:
                # Fell behind the window: rejoin at the live start, not the oldest segment; a
                # server part goes on from the oldest (2.7: it plays the past).
                log.info("The HLS playlist moved past %d segments.", first - next_sequence)
                self._mark()
                next_sequence = first if self._back is not None else first + self._start(playlist)
                self._prefetched.clear()
            elif newest < next_sequence - 1:
                stale = not self._restarted(playlist, url, loaded - progress)
                if not stale:
                    log.info("The HLS media sequence restarted.")
                    self._mark()
                    next_sequence = first + self._start(playlist)
                    self._prefetched.clear()
            if not stale:
                self._discontinuity_sequence = playlist.discontinuity_sequence
            fresh = newest >= next_sequence
            # (A prefetch piece's media is no backlog: it comes as it is made; an ad's never.)
            self._rest = sum(
                float(segment.duration or 0)
                for index, segment in enumerate(playlist.segments)
                if first + index >= next_sequence
                and not segment.gap_tag
                and not _is_prefetch(segment)
                and not self._ad(segment)
            )
            if not playlist.segments or not all(self._ad(s) for s in playlist.segments):
                ads_from, ads_said = None, False
            elif ads_from is None or loaded - ads_from < _AD_MAX_S:
                # An ad break's (a tune's into one): the channel comes after it.
                ads_from = loaded if ads_from is None else ads_from
                progress = loaded
            elif not ads_said:  # from here a copy that stands still is frozen, as any
                ads_said = True
                log.info("The HLS playlist listed only ad pieces for %.0f s.", _AD_MAX_S)
            # Frozen time runs between reloads only, never while segments download.
            frozen = _RECORDING_FROZEN_S if self._recording else _FROZEN_TIMEOUT
            if not fresh and loaded - progress >= frozen:
                raise SourceError("timeout", _FROZEN)
            done = again = False  # 2.7: a server part reached its stop / reloads first
            made = False  # the batch reached its prefetch pieces
            place = 0.0  # 2.15: a recording part's piece's place in its listing
            for index, segment in enumerate(playlist.segments):
                sequence = first + index
                at, place = place, place + float(segment.duration or 0)
                if sequence < next_sequence:
                    continue
                if self._recording and self._past_stop(segment, at):
                    done = True  # 2.15: its stop, a piece's edge (no hold: nothing is fetched)
                    break
                held = time.monotonic()
                while self._hold is not None and self._paced(segment, at):  # (its stop may move)
                    if http.wait(_HOLD_POLL_S):
                        raise _Closed()
                if time.monotonic() - held > max(
                    _HELD_RELOAD_S, float(playlist.target_duration or 0)
                ):
                    again = True  # held long: the window may have moved on, its URLs expired
                    break
                if self._until is not None and sequence >= self._until:
                    done = True
                    break
                if not made and _is_prefetch(segment):
                    made = True
                    yield CaughtUp()  # the backlog landed: from here, pieces as they are made
                next_sequence = sequence + 1
                if _is_prefetch(segment):
                    self._passed(segment, sequence)
                if segment.discontinuity:
                    self._mark()
                if self._ad(segment):
                    # Never fetched; ours all the same (`_other_copy`: the copy is our encoding).
                    self._recent.append(_identity(_resolve(url, segment.uri)))
                    if not self._ad_break:
                        self._ad_break, self._ad_since = True, time.monotonic()
                        log.info("An HLS ad break: its pieces are skipped.")
                        yield AdBreak(True)
                    self._mark()
                    continue
                if self._ad_break:
                    yield from self._ad_break_over()
                if segment.gap_tag:
                    log.info("Skipped an HLS segment tagged as a gap.")
                    self._mark()
                    continue
                self._fetching = float(segment.duration or 0)
                self._rest = max(0.0, self._rest - self._fetching)
                self._serial += 1
                self._sequence, self._dated = sequence, _date_of(segment)
                yield from self._segment(segment, sequence, url)
                last = index == len(playlist.segments) - 1
                if self._recording and self._reaches_stop(segment, at, last):
                    done = True  # 2.15: its last piece, the one reaching the buffer's start
                    break
            self._fetching = 0.0
            if fresh and not again:
                progress = time.monotonic()
                yield CaughtUp()  # what follows comes as the provider publishes it
            ended = playlist.is_endlist and not self._grows  # (2.15: a growing recording's)
            if done or (ended and not again):  # a held one reloads, goes on
                if self._ad_break:
                    yield from self._ad_break_over()
                yield from self._emit(self._release(final=True))
                yield from self._emit(self._flush_held())
                return
            interval = max(_RELOAD_FLOOR_S, _RELOAD_PART * float(playlist.target_duration or 0))
            if self._prefetching:
                interval = _PREFETCH_RELOAD_S
            elif self._recording and self._grows and self._reload_s:
                interval = self._reload_s  # 2.15: Kick's recording grows in steps
                if next_sequence is not None and next_sequence > newest:
                    # all it lists is fetched short of its stop (the picture heads there): sooner
                    interval = min(interval, _HOLE_RELOAD_S)
            if http.wait(interval - (time.monotonic() - loaded)):
                raise _Closed()
            loaded = time.monotonic()
            content, final = self._reload(http, url)
            playlist, url = self._reloaded(http, content, final)
            self._burst = float(playlist.target_duration or 0)
            self._finite = bool(playlist.is_endlist) or self._back is not None
            yield from self._emit(self._release())

    def _ad_break_over(self) -> Iterator[Chunk]:
        self._ad_break = False
        log.info("The HLS ad break ended after %.0f s.", time.monotonic() - self._ad_since)
        yield AdBreak(False)

    def _reload(self, http: _Http, url: str) -> tuple[bytes, str]:
        """The media playlist again. A 404 or 410 there (2.9: a public channel's CDN answered
        one, and the session played the channel directly: no time-shift, no AI captions) is
        asked again with the reconnect delays, then once at the channel's own address, whose
        master names its variant anew (one whose address expired); then it fails as before. The
        buffer plays on meanwhile."""

        def gone(error: Exception) -> bool:
            return isinstance(error, requests.exceptions.HTTPError) and (
                _status(error) in _SKIPPABLE_STATUS
            )

        try:
            return http.fetch(lambda: _load_playlist(http, url))
        except _Exhausted:
            if self._back is not None:
                raise  # a server part (2.7) plays the past: its failure is said, as before
            return self._reload_endlessly(http, url, gone)
        except Exception as error:
            if not gone(error):
                raise
            status = _status(error)  # type: ignore[arg-type]
            log.info("The HLS playlist answered HTTP %s; asking again.", status)
            failure: Exception = error
        backoff = _Backoff()
        delay = backoff.next_delay()
        while delay is not None:
            if http.wait(delay):
                raise _Closed()
            try:
                return http.fetch(lambda: _load_playlist(http, url))
            except Exception as error:
                if not gone(error):
                    raise
                failure = error
            delay = backoff.next_delay()
        if self._origin is None:
            raise failure
        log.info("The HLS variant's playlist is gone; asking the channel's master again.")
        return http.fetch(lambda: _load_playlist(http, self._origin or url))

    def _reload_endlessly(
        self, http: _Http, url: str, gone: Callable[[Exception], bool]
    ) -> tuple[bytes, str]:
        """The media playlist did not answer through the quick delays: asked for again after
        the long ones, as long as the channel is watched (the buffer plays on meanwhile); a
        variant's playlist that answers 404 or 410 then is asked at the channel's own address
        (its master names its variant anew). Any other answer that means it ends the source."""
        log.info("The HLS playlist does not answer; asking again while the channel is watched.")
        backoff = _Backoff(endless=True)
        backoff.used = len(_RECONNECT_DELAYS)  # the quick delays are spent

        def attempt() -> tuple[bytes, str]:
            try:
                return _load_playlist(http, url)
            except Exception as error:
                if self._origin is None or not gone(error):
                    raise
            return _load_playlist(http, self._origin)

        return http.retry(attempt, backoff)

    def _reloaded(self, http: _Http, content: bytes, final: str) -> tuple[Any, str]:
        """A reload's media playlist and its URL. The same copy again (byte for byte, at the
        same address) is the one parsed before: a long DVR window's parse takes tens of ms, and
        about half the reloads bring nothing new (2.8). A copy that led through a master to its
        variant is parsed each time (the variant's may have changed)."""
        last = self._last_copy
        if last is not None and last[0] == final and last[1] == content:
            return last[2], final
        playlist, url = _media_playlist(http, content, final, self._max_height)[:2]
        self._last_copy = (final, content, playlist) if url == final else None
        return playlist, url

    def _segment(self, segment: Any, sequence: int, base: str) -> Iterator[bytes | Discontinuity]:
        uri = _resolve(base, segment.uri)
        self._recent.append(_identity(uri))
        skipped: tuple[SourceError, bool] | None = None
        fragmented = segment.init_section is not None
        try:
            if fragmented:
                self._init = self._load_init(self._remuxer, segment.init_section, base, self._init)
            decryptor = self._decryptor(segment.key, sequence, base)
            response = self._http.fetch(lambda: self._http.get(uri, headers=_IDENTITY))
        except Exception as error:
            skipped = _skippable(error)
            if skipped is None:
                raise
        if skipped is not None:
            self._skip(*skipped)
            return
        failure: SourceError | None = None
        content = False
        sent = False  # TS of its own went out (a piece remuxed as it comes, `_remuxing`)
        arrived = time.monotonic()  # when its last bytes came
        joiner = self._joiner
        joiner.segment()
        if self._capture is not None:
            if self._pending:
                self._capture.mark("discontinuity")
            self._capture.mark("segment", sequence)
        try:
            weaving = self._audio_unknown or self._weaver is not None
            if fragmented and self._site and _is_prefetch(segment) and not weaving:
                # Twitch's piece being made, as it comes (ruling R29: only Twitch's, the DTS
                # shift seeded from its first moof checked against Twitch's pieces alone)
                blocks = self._remuxing(response, decryptor)
            elif fragmented:
                blocks = iter([self._remuxed(response, decryptor)])
            elif self._http.station:  # 2.14: a station's TS, or its packed sound as TS
                read = self._blocks(response, decryptor, self._capture)
                blocks = self._station_ts(read, float(segment.duration or 0))
            else:
                blocks = _checked_ts(self._blocks(response, decryptor, self._capture))
            if weaving:
                duration = float(segment.duration or 0)
                before, woven = self._with_audio(b"".join(blocks), sequence, duration)
                if before and (block := joiner.feed(before)):  # the timeline before the break
                    yield block
                blocks = iter([woven] if woven else [])
            for block in blocks:
                arrived = time.monotonic()
                if self._pending:  # only ever right before bytes that really arrive
                    self._pending = False
                    joiner.discontinuity()
                    yield Discontinuity()
                self._started = True
                if block := joiner.feed(block):
                    sent = True
                    yield block
            if tail := joiner.end():  # a partial packet at the segment's end, as it came
                yield tail
        except _ReadError as error:
            failure = _translate(error)
        except _BadSegment as error:
            # Content that cannot be read; once some of it played (a piece remuxed as it comes,
            # its last box cut off), skipped as a broken body is, not the channel unsupported.
            failure, content = SourceError("unsupported", error.message), not sent
        finally:
            self._http.release(response)
        if failure is None:
            self._failures = 0
            self._delivered = True
            self._last_whole = (self._serial, float(segment.duration or 0))
            self._whole_seq = sequence
            self._log_lag(segment, arrived)
        else:
            self._skip(failure, content)

    def _log_lag(self, segment: Any, arrived: float) -> None:
        """The latency instrument: how far behind the clock a dated piece ends, at most once
        per `_LAG_LOG_S`: a finished piece's PROGRAM-DATE-TIME (one without a zone is UTC's)
        plus its length; a prefetch piece, read as it was made, ended at the clock as its last
        bytes came (`arrived`, monotonic): the time since."""
        dated = segment.program_date_time
        now = time.monotonic()
        logged = self._lag_logged
        if dated is None or (logged is not None and now - logged < _LAG_LOG_S):
            return
        self._lag_logged = now
        if _is_prefetch(segment):
            behind = now - arrived
        else:
            if dated.tzinfo is None:
                dated = dated.replace(tzinfo=timezone.utc)
            behind = _wall_time() - (dated.timestamp() + float(segment.duration or 0))
        log.debug("The newest HLS piece fetched ends %.1f s behind the clock.", behind)

    @property
    def next_pts(self) -> int | None:
        """A station's packed sound (2.14): where what it wrote ends (a resumed run's goes on
        from here); None without any."""
        muxer = self._sound_muxer
        return muxer.next_pts if muxer is not None and muxer.started else None

    def _station_ts(self, blocks: Iterator[bytes], duration: float) -> Iterator[bytes]:
        """A radio station's segment (2.14): TS as it came (`_checked_ts`), or packed sound
        (ADTS AAC or MPEG audio after ID3 tags, the PRIV timestamp dating its first frame)
        whole as one program's TS (`raw_audio.AudioMuxer`), its counters running on from
        segment to segment. Its clock never steps back: undated, or dated behind the sound
        written (a discontinuity's own clock, a resumed run's), it follows on from that sound
        (a sound-only stream has no picture the clock joiner would re-base it onto). A segment
        that goes on past `_PACKED_LIMIT`, or reads longer than `_PACKED_SLOW_S` and three
        times its EXTINF, is no segment (a list's endless stream)."""
        head = b""
        for block in blocks:
            head += block
            if len(head) > _PACKET:
                break
        if head[:1] == b"\x47":
            yield from _checked_ts(itertools.chain([head], blocks))
            return
        whole, began = bytearray(head), time.monotonic()
        slow = max(_PACKED_SLOW_S, 3 * duration)
        for block in blocks:
            whole += block
            if len(whole) > _PACKED_LIMIT or time.monotonic() - began > slow:
                raise _BadSegment(_NOT_TS)  # no segment: a list's endless stream, say
        data = bytes(whole)
        pts, start = raw_audio.packed_start(data)
        frames = AudioFramer().feed(data[start:])
        if not frames:
            raise _BadSegment(_NOT_TS)
        muxer = self._sound_muxer
        if muxer is None:
            muxer = self._sound_muxer = AudioMuxer(self._sound_from)
        if pts is not None and muxer.started and pts_delta(muxer.next_pts, pts) < 0:
            pts = None  # behind the sound written: it follows on from there
        yield muxer.mux(frames, pts=pts)

    def _remuxed(self, response: Any, decryptor: _Decryptor | None) -> bytes:
        """A whole fMP4 segment as TS (`Fmp4Remuxer`); captured as that TS, which the
        replay tool reads."""
        data = b"".join(self._blocks(response, decryptor, None))
        try:
            ts = self._remuxer.remux(data)
        except Fmp4Error as error:
            raise _BadSegment(str(error)) from None
        if self._capture is not None:
            self._capture.write(ts)
        return ts

    def _remuxing(self, response: Any, decryptor: _Decryptor | None) -> Iterator[bytes]:
        """An fMP4 piece being made as TS, each moof and its mdat as they come
        (`Fmp4Remuxer.feed`): Twitch writes its 2 s piece a tenth of a second at a time, which
        a whole piece's remux held back until the piece's end. Captured as that TS."""
        remuxer = self._remuxer
        remuxer.begin()
        try:
            for block in itertools.chain(self._blocks(response, decryptor, None), [None]):
                ts = remuxer.feed(block) if block is not None else remuxer.end()
                if ts:
                    if self._capture is not None:
                        self._capture.write(ts)
                    yield ts
        except Fmp4Error as error:
            raise _BadSegment(str(error)) from None
        finally:
            remuxer.abandon()  # (a piece cut off keeps nothing of it: Task 10 M4)

    def _load_init(self, remuxer: Fmp4Remuxer, init: Any, base: str, loaded: str | None) -> str:
        """Read an fMP4 init section into `remuxer` unless its URI is `loaded` (the one read
        last); returns its URI. Raises `_BadSegment` when it cannot be remuxed."""
        uri = _resolve(base, init.uri)
        if uri == loaded:
            return uri
        data = self._http.fetch(lambda: self._fetch_small(uri, _INIT_LIMIT))
        try:
            remuxer.init(data)
        except Fmp4Error as error:
            raise _BadSegment(str(error)) from None
        if self._audio_url is not None:
            _balance_edits(self._remuxer, self._audio_remuxer)
        return uri

    def _with_audio(self, video: bytes, sequence: int, duration: float) -> tuple[bytes, bytes]:
        """A whole video segment with its sound: the first one's program tables show whether
        the variant carries audio of its own (2.1: some multi-track restream servers name a
        separate default audio playlist and mux it too), which leaves the separate playlist
        out; else that playlist is read (`_load_audio`: unreadable, or fMP4 audio whose init
        cannot be remuxed, the channel is unsupported) and from then on each segment's audio is
        woven in (2.2). Asked of the first whole segment only (a missing one is skipped as any
        other).

        The audio is matched by time, not by media sequence number (one packager numbers and
        cuts its renditions each its own way): the audio segments listed are fetched in order
        and queued (`_take_audio`), and the video segment takes what is due before its end (its
        first picture's time and EXTINF; `AudioWeaver.weave_due`). Where the audio queued does
        not reach that end yet (at the live edge, renditions cut apart publish their segments
        apart), the video goes on as far as the audio covers it and the rest is held
        (`_pass_covered`) until more audio is listed (`_release`, at each playlist reload) or
        the next video segment comes, which takes it whatever audio there is: waiting for
        the audio held 10 s segments back 5-8 s each, and VLC ran dry between them. The first
        audio segment, and the one after a break or one gone from the playlist, is found by its
        place from the playlist's end, as far back as the video segment's (`_audio_find`).

        Returns (what of the timeline before a break was held, to go on before its marker;
        what goes on now)."""
        if self._audio_unknown:
            if program_has_audio(video[:_AUDIO_LOOK]):
                self._audio_unknown = False
                log.info("The HLS variant carries audio of its own; its separate one is left out.")
                return b"", video
            self._load_audio()
            first = next(iter(self._audio_list.values()), None)
            if first is not None and first.init_section is not None:
                try:
                    self._audio_init = self._load_init(
                        self._audio_remuxer, first.init_section, self._audio_base, None
                    )
                except _BadSegment:
                    raise _BadSegment(_SEPARATE_AUDIO) from None
            self._audio_unknown = False
            self._weaver = AudioWeaver()
            log.info("The HLS variant has no audio of its own; its separate playlist is woven in.")
        weaver = self._weaver
        assert weaver is not None
        before = b""
        if self._pending and self._held:  # a break: what was held goes on first, as it is
            before = self._flush_held()
        held, self._held = self._held, b""
        if self._pending:
            weaver.reset()  # a break: found by time, its new tables tried (`refused` goes)
        elif weaver.refused:
            return before, held + video  # its PMT cannot take the audio: none is fetched
        start = video_start(video)
        if start is None:  # no picture's time to match: the audio of the same number
            audio = self._audio_segment(sequence)
            return before, held + (weaver.weave(video, audio) if audio else video)
        end = (start + round(duration * 90000)) % (1 << 33)
        if self._pending or self._audio_next is None:  # a break, or the first: found by time
            weaver.reset()
            if self._pending:  # the audio's own break: as it is listed now
                try:
                    self._load_audio()
                except _BadSegment:
                    pass  # the list before it
            self._audio_next = self._audio_find(start, duration)
        self._take_audio(start, end, duration)
        video = held + video
        weaver.drop(((video_start(video) or start) - _LEAD_TICKS) % (1 << 33))  # too late
        return before, self._pass_covered(video, len(held), end)

    def _take_audio(self, start: int, end: int, duration: float) -> None:
        """Queue the audio segments listed in order until they reach `end` (a video segment
        from `start`, `duration` long), a few at most; one that left the playlist is found
        again (`_audio_find`)."""
        weaver = self._weaver
        assert weaver is not None
        fetches = 2 + math.ceil(duration / max(1.0, self._audio_target))
        while self._audio_next is not None and fetches > 0 and not weaver.reaches(end):
            audio = self._audio_segment(self._audio_next)
            fetches -= 1
            if audio is None:
                if self._audio_list and self._audio_next < min(self._audio_list):
                    self._audio_next = self._audio_find(start, duration)  # fell behind it
                    continue
                break  # not listed yet
            self._audio_next += 1
            if audio:
                weaver.add(audio)

    def _pass_covered(self, video: bytes, since: int, end: int) -> bytes:
        """`video` (a segment ending at `end`, after `since` bytes held before) with its sound,
        as far as the audio queued covers it (`AudioWeaver.covered`); the rest is held for
        more audio (`_held`). What was held before (`since`) goes on regardless: no tail waits
        past the next video segment."""
        weaver = self._weaver
        assert weaver is not None
        if weaver.reaches(end):
            return weaver.weave_due(video, end)
        cut, until = weaver.covered(video, since)
        self._held, self._held_end = video[cut:], end
        return weaver.weave_due(video[:cut], end if until is None else until) if cut else b""

    def _release(self, final: bool = False) -> bytes:
        """At a playlist reload, while a tail is held: the audio listed since, and what of the
        tail it covers, woven (`_pass_covered`); `final` (a finished playlist's end): the audio
        playlist reloaded however recently it was."""
        if not self._held or self._weaver is None:
            return b""
        if final:
            self._audio_loaded = -math.inf
        held, self._held = self._held, b""
        if self._weaver.refused:
            return held  # its PMT cannot take the audio: as it came, none fetched for it
        start = video_start(held)
        if start is not None:
            self._take_audio(start, self._held_end, self._burst)
        return self._pass_covered(held, 0, self._held_end)

    def _flush_held(self) -> bytes:
        """What is held, with what audio there is for it (a break, or the playlist's end)."""
        held, self._held = self._held, b""
        if not held or self._weaver is None:
            return held
        return self._weaver.weave_due(held, self._held_end)

    def _emit(self, data: bytes) -> Iterator[bytes | Discontinuity]:
        """Bytes between segments (a released tail), after a marker that is due."""
        if not data:
            return
        if self._pending:
            self._pending = False
            self._joiner.discontinuity()
            yield Discontinuity()
        self._started = True
        if block := self._joiner.feed(data):
            yield block

    def _audio_find(self, start: int, duration: float) -> int | None:
        """The audio segment to follow on from for a video segment that starts at `start`
        (`duration` long), queued; returns the one after it. Found by its place from the audio
        playlist's end, as far back as the video segment's from the video playlist's end, then
        up to `_AUDIO_STEPS` segments earlier while it starts later than the video segment (one
        packager's audio playlist runs 13 s ahead of its video's)."""
        weaver = self._weaver
        assert weaver is not None
        listed = sorted(self._audio_list)
        if not listed:
            return None
        back, chosen = self._rest + duration, listed[0]
        for sequence in reversed(listed):
            back -= float(self._audio_list[sequence].duration or 0)
            if back <= 0.001:
                chosen = sequence
                break
        audio = self._audio_segment(chosen)
        if not audio:
            return chosen + 1 if audio is not None else None
        found = [audio]
        times = weaver.peek(audio)
        earliest = chosen
        while (
            times is not None
            and pts_delta(start, times[0]) > _AUDIO_SLACK
            and earliest - 1 in self._audio_list
            and len(found) <= _AUDIO_STEPS
        ):
            earliest -= 1
            earlier = self._audio_segment(earliest)
            if not earlier:
                break
            found.insert(0, earlier)
            times = weaver.peek(earlier)
        for data in found:
            span = weaver.peek(data)
            if span is None or pts_delta(start, span[1]) >= 0:  # not over before the video
                weaver.add(data)
        return chosen + 1

    def _load_audio(self) -> None:
        """(Re)load the separate audio playlist; raise `_BadSegment` when it cannot be woven."""
        assert self._audio_url is not None
        url = self._audio_url
        try:
            content, final = self._http.fetch(lambda: _load_playlist(self._http, url))
            text = content.decode("utf-8-sig")
            parsed = m3u8.loads(text, uri=final, custom_tags_parser=_site_tags)
            playlist = _with_prefetch(_whole_segments(parsed))
        except _Closed:
            raise
        except Exception:
            raise _BadSegment(_SEPARATE_AUDIO) from None
        try:
            if playlist.is_variant:
                raise SourceError("unsupported")
            _check_media(playlist, final)
        except SourceError:
            raise _BadSegment(_SEPARATE_AUDIO) from None  # byte ranges, other keys: not read
        first = (playlist.media_sequence or 0) + len(playlist.segments)
        newest = _checked(playlist)  # a DVR window's: as far back as a start may be
        first -= len(newest)
        self._audio_list = {first + k: segment for k, segment in enumerate(newest)}
        self._audio_loaded = time.monotonic()
        self._audio_base = final
        self._audio_target = float(playlist.target_duration or 0)
        self._audio_ended = bool(playlist.is_endlist)

    def _audio_segment(self, sequence: int) -> bytes | None:
        """The audio segment of `sequence` (a live playlist that does not list it yet reloaded
        once, unless it was less than half its target duration ago: the video is held
        meanwhile, `_pass_covered`), decrypted and as TS or packed audio; None when the
        playlist does not list it (not yet, or no more), b"" when it fails (the video plays
        without it)."""
        segment = self._audio_list.get(sequence)
        due = self._audio_loaded + max(1.0, _AUDIO_RELOAD_PART * self._audio_target)
        if segment is None and not self._audio_ended and time.monotonic() >= due:
            if not self._audio_list or sequence > min(self._audio_list):  # not gone from it
                try:
                    self._load_audio()
                except _BadSegment:
                    return b""
                segment = self._audio_list.get(sequence)
        if segment is None:
            log.info("The HLS audio playlist does not list segment %d.", sequence)
            return None
        uri = _resolve(self._audio_base, segment.uri)
        try:
            decryptor = self._decryptor(segment.key, sequence, self._audio_base)
            response = self._http.fetch(lambda: self._http.get(uri, headers=_IDENTITY))
        except Exception as error:
            if _skippable(error) is None:
                raise
            return b""
        capture = self._capture.audio() if self._capture is not None else None
        if capture is not None:  # its own pair: the video's stays a playable TS
            capture.mark("segment", sequence)
        try:
            if segment.init_section is None:
                return b"".join(self._blocks(response, decryptor, capture))
            data = b"".join(self._blocks(response, decryptor, None))
            self._audio_init = self._load_init(
                self._audio_remuxer, segment.init_section, self._audio_base, self._audio_init
            )
            audio = self._audio_remuxer.remux(data)
            if capture is not None:  # as the TS it became: the replay weaves TS
                capture.write(audio)
            return audio
        except (_ReadError, _BadSegment, Fmp4Error) as error:
            log.info("An HLS audio segment could not be read (%s); it plays silent.", error)
            return b""
        except Exception as error:
            if _skippable(error) is None:
                raise
            return b""  # its init section is missing: silent, as a missing segment
        finally:
            self._http.release(response)

    def _skip(self, failure: SourceError, content: bool = False) -> None:
        """Skip a segment with a marker, or end the session: on bad content before any
        segment arrived whole (it is unsupported), and on a third failure in a row."""
        self._failures += 1
        self._fetching = 0.0  # it leaves the backlog: what it holds never comes
        if (content and not self._delivered) or self._failures >= _SEGMENT_FAILURES:
            raise failure
        log.info("Skipped an HLS segment (%s %s).", failure.kind, failure.status or "")
        self._mark()

    def _blocks(
        self, response: Any, decryptor: _Decryptor | None, capture: _Capture | None
    ) -> Iterator[bytes]:
        """A segment's bytes as read (decrypted), each saved in `capture` too, if any."""
        while block := self._http.read(response):
            if decryptor:
                block = decryptor.update(block)
            if capture is not None:
                capture.write(block)
            yield block
        if decryptor:
            block = decryptor.finish()
            if capture is not None:
                capture.write(block)
            yield block

    def _decryptor(self, key: Any, sequence: int, base: str) -> _Decryptor | None:
        if _key_method(key) == "NONE":
            return None
        uri = _resolve(base, key.uri)
        secret = self._keys.get(uri)
        if secret is None:
            secret = self._http.fetch(lambda: self._fetch_key(uri))
            if len(self._keys) >= _KEY_CACHE:
                self._keys.pop(next(iter(self._keys)))
            self._keys[uri] = secret
        return _Decryptor(secret, _iv(key, sequence))

    def _fetch_key(self, uri: str) -> bytes:
        secret = self._fetch_small(uri, _KEY_LIMIT)
        if len(secret) != _BLOCK:
            raise _BadSegment(_UNDECRYPTABLE)
        return secret

    def _fetch_small(self, uri: str, limit: int) -> bytes:
        """A small resource (a key, an init section) whole, or just over `limit` bytes of it
        when it is longer (`_Http.read_all`)."""
        response = self._http.get(uri, headers=_IDENTITY)
        try:
            return self._http.read_all(response, b"", limit)
        finally:
            self._http.release(response)


def _balance_edits(video: Fmp4Remuxer, audio: Fmp4Remuxer) -> None:
    """A video and its separate audio rendition (either fMP4, or both): an edit list's media
    time on one side only, longer than a B-frame offset or an AAC priming (`_EDIT_KEEP_S`),
    is left out, the other side having none to match: it would move the sound off the
    picture (empty edits' delays stay)."""
    video_s, audio_s = video.edit_media_s, audio.edit_media_s
    if (video_s > 0) != (audio_s > 0):
        (video if video_s > 0 else audio).drop_edit_media(_EDIT_KEEP_S)


def _open_local(url: str, scheme: str) -> Source:
    path = url2pathname(urlsplit(url).path) if scheme == "file" else url
    try:
        return LocalTsSource(open(path, "rb"))
    except OSError:
        pass  # the error text would name the path
    raise SourceError("unsupported")


def _names_a_playlist(url: str, response: Any) -> bool:
    """Whether an answer says, before its body, that it is an HLS playlist: by its content
    type, or by the path of the URL asked or reached."""
    kind = str(response.headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
    if kind in _PLAYLIST_TYPES:
        return True
    paths = (urlsplit(url).path, urlsplit(str(response.url)).path)
    return any(path.lower().endswith((".m3u8", ".m3u")) for path in paths)


def _answer(
    http: _Http, url: str, on_answer: Callable[[bool], None] | None
) -> tuple[Any, bytes, bytes | None]:
    """The entry URL's response, its first bytes and, for a playlist, all of it. As its
    headers come, ``on_answer(True)`` hears that the channel answered, unless the answer names
    an HLS playlist (`_names_a_playlist`): an on-demand raw-TS restream may hold its body back
    for seconds, while an HLS channel is waited for longer only once segment bytes flow. A body
    that fails, or ends before its first byte (a broken one), or turns out a playlist takes the
    answer back (``on_answer(False)``)."""
    response = http.get(url, read_5xx=True)
    report = on_answer if not _names_a_playlist(url, response) else None
    try:
        if report is not None:
            report(True)
        prefix, content = _sniff(http, response)
        if not prefix:
            raise _ReadError("network")
    except BaseException:
        http.release(response)
        if report is not None:
            report(False)  # taken back: asked again, or the end
        raise
    if report is not None and content is not None:
        report(False)  # a playlist after all: no cold raw-TS restream
    return response, prefix, content


def _first_answer(
    http: _Http, url: str, on_answer: Callable[[bool], None] | None
) -> tuple[Any, bytes, bytes | None]:
    """`_answer`, asked for again after each of the first `_OPEN_RETRIES` reconnect delays
    while it fails in passing (a 5xx or 408, a broken or refused connection, a body that ends
    before its first byte): an on-demand restream may refuse the request that starts it and
    serve the next, which VLC's own retry finds. Then the last failure stands as it is (an
    "http" one keeps its status). At once: an answer that means it (a 4xx, a limit, a 5xx whose
    body names the limit, TLS), a timeout (the full 60 s were waited already) and a host that
    does not resolve. A limit refusal met on asking again leaves the first failure standing
    (the panel counted the first answer; the channel plays directly, as before 2.1)."""
    delays = iter(_RECONNECT_DELAYS[:_OPEN_RETRIES])
    first: Exception | None = None
    while True:
        try:
            return _answer(http, url, on_answer)
        except Exception as error:
            if http.closed:
                raise _Closed() from None
            if first is not None and isinstance(error, SourceError) and str(error) in REFUSALS:
                # A panel that counted the first answer refuses the next for its limit: the
                # first failure stands, so the channel plays directly as before.
                raise first from None
            first = first or error
            timed_out = isinstance(error, requests.exceptions.Timeout) or (
                isinstance(error, _ReadError) and error.kind == "timeout"
            )
            passing = _retryable(error) and not timed_out and not isinstance(error, _LimitAnswer)
            if isinstance(error, requests.exceptions.ConnectionError) and _dns_failed(error):
                passing = False
            delay = next(delays, None) if passing else None
            if delay is None:
                raise
            log.info(
                "The channel's first answer failed (%s%s); asking again.",
                type(error).__name__,
                f": {_network_detail(error)}" if _network_detail(error) else "",
            )
        if http.wait(delay):
            raise _Closed()


def _recording_window(window: Mapping[str, Any]) -> bool:
    """A site's recording of the running broadcast (2.15, a recording part): it starts
    `from_s` into its listing."""
    return isinstance(window.get("from_s"), (int, float))


def _seconds(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None


def _archive_window(window: Mapping[str, Any]) -> bool:
    """A provider archive's server part (2.7): its input ends at `until_s` seconds of its
    media, an HLS one's from its first segment."""
    return isinstance(window.get("until_s"), (int, float))


def _open_http(
    http: _Http,
    url: str,
    live_delay: float,
    target: float | None,
    extra: float,
    on_answer: Callable[[bool], None] | None = None,
    capture: _Capture | None = None,
    window: Mapping[str, Any] | None = None,
    hold: Callable[[], bool] | None = None,
    max_height: int = 0,
    after_seq: int | None = None,
    once: bool = False,
    radio: bool = False,
    sound_from: int | None = None,
) -> Source:
    response, prefix, content = _first_answer(http, url, on_answer)
    if content is None and radio and window is None:
        # 2.14: a station's sound, or its TS
        return _open_station(http, url, response, prefix, capture, sound_from)
    if content is None:
        archive = window is not None and _archive_window(window)
        if window is not None and not archive:  # 2.7: a server part is an HLS playlist's
            http.release(response)
            raise SourceError("unsupported")
        # It now owns the response.
        return TsSource(
            http, url, response, prefix, capture=capture, archive=archive, hold=hold, once=once
        )
    try:
        final = str(response.url)
    finally:
        http.release(response)
    media = _media_playlist(http, content, final, max_height)
    return HlsSource(
        http,
        media.playlist,
        media.url,
        live_delay,
        target,
        extra,
        separate_audio=media.separate,
        capture=capture,
        window=window,
        hold=hold,
        heights=media.heights,
        height=media.height,
        max_height=max_height,
        after_seq=after_seq,
        copy=content if media.url == final else None,
        origin=final,
        sound_from=sound_from,
    )


def open_source(
    url: str,
    *,
    headers: Mapping[str, str],
    verify_ssl: bool,
    stop: threading.Event,
    live_delay: float = 6.0,
    target: float | None = None,
    extra: float = 0.0,
    allow_local: bool = False,
    on_answer: Callable[[bool], None] | None = None,
    window: Mapping[str, Any] | None = None,
    hold: Callable[[], bool] | None = None,
    https_first: bool = False,
    max_height: int = 0,
    after_seq: int | None = None,
    once: bool = False,
    radio: bool = False,
    sound_from: int | None = None,
) -> Source:
    """Open ``url``, sniff it, and return a TS or HLS source (``window``: a server part of
    the HLS playlist, 2.7, `HlsSource`; raw TS then is unsupported, but for a provider
    archive's (`until_s`: a `TsSource` that never reconnects); ``hold``: the source fetches
    no further while it says so).

    One request, unless the first answer fails in passing: a 5xx or 408, a broken or refused
    connection, or a body that ends before its first byte is asked for again after each of the
    first three reconnect delays (`_first_answer`). ``on_answer(True)`` is called as an
    answer's headers come, before its first byte, which an on-demand raw-TS restream may hold
    back for seconds (not for an answer that names an HLS playlist by its content type or
    path); ``on_answer(False)`` takes it back once its body failed or turned out a playlist.

    Provider ``headers``: only ``User-Agent`` (default ``VLC/3.0.20``) and ``Referer`` are
    used, and each goes with every request: playlists and segments, on any origin, and their
    redirect hops (2.1: an M3U channel's http-referrer, which a CDN's hotlink check may read,
    as VLC sends it). Every other provider header (Host, Range, Connection, Content-Length,
    Cookie, Authorization, ...) is dropped.

    A live HLS session starts at the first segment from which the playlist's remaining
    EXTINF durations add up to at least ``live_delay`` seconds (at least one segment); given
    the session's ``target`` (and the ``extra`` it adds, Auto's), that target and one and a
    half segments more, and at least HOLD-BACK or three target durations
    (`HlsSource._depth`). A live site's playlist that lists its newest pieces while they are
    made (prefetch pieces) starts at the first of them, read as it comes (under a
    ``live_delay`` over `_PREFETCH_DELAY_MAX_S`, Stable, the ``target`` back from them). After
    each batch of listed segments it yields `CaughtUp`, and before a batch's first prefetch
    piece too.
    Local paths and ``file://`` URLs are refused unless ``allow_local`` (tests only).

    Blocks while connecting. Setting ``stop`` (polled every 0.1 s) or calling ``close()`` on
    the result from another thread interrupts a TLS handshake, read or wait; a DNS lookup
    is not bounded and a TCP connect ends within the 60 s timeout per address. An
    interrupted open raises ``SourceError("network")``; an interrupted ``chunks()`` ends.

    With ``QITV_CAPTURE_DIR`` set, the source also saves what it reads there (`_Capture`).

    ``https_first`` (2.7.1): HTTPS first, HTTP when it does not open. An ``http://`` address
    is opened over HTTPS first, the same host and port (`_HTTPS_CONNECT_S` to connect); when
    that fails for any reason but a stop or a refusal for the provider's limit (2.8.12: it
    stands, as it would over HTTP), over HTTP; a host that did not answer over HTTPS at all
    (not an HTTP status) is asked over HTTP at once from then on (`_HTTPS_FAILED`, for the
    helper's run). An ``https://`` one (an Xtream panel's that answered over HTTPS) that fails
    so is opened over HTTP, the same host.

    ``max_height`` (2.8, the live ⚙): an HLS master plays its best variant of at most that
    many lines (`_within`); 0 its best. The source's ``heights`` are the master's sizes.
    ``after_seq`` (2.8): a live HLS playlist's run starts after that media sequence, the last
    of the run it joins, when it lists what follows (`HlsSource._start`). ``once`` (plan 4): a
    link of Network streams no provider owns: its raw-TS reconnect, refused or answered with a
    recording, is never asked again (`TsSource`). ``radio`` (2.14): a radio list's station:
    every request asks for the song it plays (`Icy-MetaData: 1`), and an answer that is no TS
    nor playlist is read as its sound (`SoundSource`), or refused at once when it is in a
    format QiTV cannot read (`_open_station`); ``sound_from``, a resumed run's: its sound's
    first PTS (where the old run's ended; an HLS station's packed sound's too).
    """
    try:
        scheme = _scheme(url)
        if scheme in ("http", "https"):
            _origin(url)  # validates the host and port
    except ValueError:
        scheme = "malformed"
    if scheme in ("", "file") and allow_local:
        return _open_local(url, scheme)
    if scheme not in ("http", "https"):
        raise SourceError("unsupported")
    opening: dict[str, Any] = dict(
        headers=headers,
        verify_ssl=verify_ssl,
        stop=stop,
        live_delay=live_delay,
        target=target,
        extra=extra,
        on_answer=on_answer,
        window=window,
        hold=hold,
        max_height=max_height,
        after_seq=after_seq,
        once=once,
        radio=radio,
        sound_from=sound_from,
    )
    host = _host_key(url)
    if https_first and scheme == "http" and host not in _HTTPS_FAILED:
        try:
            secure = "https://" + url[len("http://") :]
            return _open_url(secure, connect_timeout=_HTTPS_CONNECT_S, **opening)
        except SourceError as error:
            if stop.is_set() or str(error) == STREAM_LIMIT:
                raise  # 2.8.12: the channel's server refused for its limit, over HTTPS
            if str(error) != STREAM_REFUSED:
                # No HTTPS there, or another server's answer at its port (a 404): asked over
                # HTTP from now on. A plain 403 may be the channel's own refusal: it stays.
                _HTTPS_FAILED.add(host)
            log.info("The channel did not open over HTTPS (%s); opening it over HTTP.", _how(error))
    elif https_first and scheme == "https":
        try:
            return _open_url(url, **opening)
        except SourceError as error:
            if stop.is_set() or str(error) in REFUSALS:
                # 2.8.12: a refusal for the limit stands; asked over HTTP, it adds one. 2.9.7:
                # so does a plain one (403, 407): the provider's own HTTPS address refused it.
                raise
            log.info("The channel did not open over HTTPS (%s); opening it over HTTP.", _how(error))
            plain = urlsplit(url)
            netloc = plain.netloc[: -len(":443")] if plain.netloc.endswith(":443") else plain.netloc
            try:
                return _open_url(
                    urlunsplit(plain._replace(scheme="http", netloc=netloc)), **opening
                )
            except SourceError as fallback:
                if error.kind == "http" and fallback.status in _SKIPPABLE_STATUS:
                    # 2.9.7: nothing at that address over HTTP (another server at its port):
                    # what the provider's HTTPS server answered is why it did not open.
                    raise error from None
                raise
    return _open_url(url, **opening)


def _how(error: SourceError) -> str:
    """How an open failed, for the log: its kind, and an "http" one's status."""
    return f"{error.kind}, HTTP {error.status}" if error.status is not None else error.kind


def _host_key(url: str) -> str:
    """An address's host and port, as `_HTTPS_FAILED` remembers it."""
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{(parts.hostname or '').lower()}:{port or ''}"


def _open_url(
    url: str,
    *,
    headers: Mapping[str, str],
    verify_ssl: bool,
    stop: threading.Event,
    live_delay: float,
    target: float | None,
    extra: float,
    on_answer: Callable[[bool], None] | None,
    window: Mapping[str, Any] | None,
    hold: Callable[[], bool] | None,
    max_height: int = 0,
    after_seq: int | None = None,
    connect_timeout: float = _TIMEOUT,
    once: bool = False,
    radio: bool = False,
    sound_from: int | None = None,
) -> Source:
    """`open_source`'s open of one address (its connect timeout `connect_timeout`)."""
    http = _Http(headers, verify_ssl, stop, station=radio)
    http.connect_timeout = connect_timeout
    capture = _Capture.from_environment(url)
    try:
        source = _open_http(
            http,
            url,
            live_delay,
            target,
            extra,
            on_answer,
            capture,
            window,
            hold,
            max_height,
            after_seq,
            once,
            radio,
            sound_from,
        )
    except Exception as error:
        failure = SourceError("network", _STOPPED) if http.closed else _translate(error)
    except BaseException:
        http.close()
        raise
    else:
        http.connect_timeout = _TIMEOUT  # its segments and reconnects as any source's
        return source
    http.close()
    raise failure
