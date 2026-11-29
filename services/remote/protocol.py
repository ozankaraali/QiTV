"""The phone remote's wire vocabulary: constants, encodings, the buttons and the messages.

Pure: no Qt, no network. The buttons' meaning for the TV (a key or an action) is in
ui/remote_buttons.py; here each button id only says whether a hold repeats, which button undoes
an overshoot, and how it is routed. Phone messages are checked against a fixed allowlist before
anything else sees them.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import date
import json
import re
from typing import Literal, Optional
import unicodedata

from services.captions.languages import QWEN_LANGUAGES
from services.captions.mt_languages import MT_LANGUAGES

RELAY_URL = "https://remote.qitv.app"
DEFAULT_PORT = 5384
PORTS = range(DEFAULT_PORT, DEFAULT_PORT + 10)
PROTO = 1
STORE_VERSION = 1  # the config's `remote` object (services/remote/pairing.py)
CODE_ROTATE_S = 60.0  # the pairing code on the TV is replaced this often

DELAY_MS = 400  # a held button's first repeat
INTERVAL_MS = 40  # then 25 a second
KEEPALIVE_MS = 200  # the phone's "still held" while a button is down
SILENCE_MS = 600  # no word from a holding phone for this long ends the hold

MAX_FRAME = 65535
MAX_MESSAGE = MAX_FRAME - 16  # a message and its 16-byte seal fit one frame (the relay's)
MAX_OPENING = 256
MAX_SESSIONS = 8
MAX_PENDING = 16
HANDSHAKE_S = 5.0
MAX_RATE = 60  # phone messages in any one second
MAX_QUERY = 100
MAX_HANDLE = 32
MAX_STEPS = 100_000
MAX_TYPED = 4096  # 2.15: a text box's text, as the phone types it in (a long link fits)
MAX_LABEL = 120  # 2.15: a text box's label, as QiTV names it on the phone's typing sheet
# 2.15: what this QiTV answers that an older one does not, as its hello says ("can"): the
# phone's Open link ("link") and its typing into QiTV's text boxes ("type"); 2.16: its Quit
# QiTV ("quit") and the providers above its Library's genres ("libsources"). A page shows a
# control only for what the hello names.
CAN = ("link", "type", "quit", "libsources")

_B64 = re.compile(r"[A-Za-z0-9_-]*")


def b64e(data: bytes) -> str:
    """base64url without padding, as every id, key and code travels."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64d(text: str) -> bytes:
    """The inverse of b64e; raises ValueError for anything that isn't base64url."""
    if not isinstance(text, str) or not _B64.fullmatch(text) or len(text) % 4 == 1:
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def steps_for(held_ms: int) -> int:
    """How many presses a hold of `held_ms` makes: one at once, then from 400 ms every 40 ms.

    The page counts the same way, so a release can say how many steps the phone saw."""
    if held_ms < DELAY_MS:
        return 1
    return 2 + (held_ms - DELAY_MS) // INTERVAL_MS


# ---- buttons ---------------------------------------------------------------------------------

Route = Literal["keys", "stay", "player", "screen"]


@dataclass(frozen=True)
class ButtonMeta:
    route: Route
    repeat: bool = False
    reverse: Optional[str] = None  # the button that undoes one overshooting step


def _meta() -> dict[str, ButtonMeta]:
    table: dict[str, ButtonMeta] = {
        "up": ButtonMeta("keys", True, "down"),
        "down": ButtonMeta("keys", True, "up"),
        "left": ButtonMeta("keys", True, "right"),
        "right": ButtonMeta("keys", True, "left"),
        "ok": ButtonMeta("keys"),
        "back": ButtonMeta("keys"),
        "previous": ButtonMeta("keys"),
        "search": ButtonMeta("stay"),
        "fullscreen": ButtonMeta("stay"),
        "volup": ButtonMeta("stay", True),
        "voldown": ButtonMeta("stay", True),
        "mute": ButtonMeta("stay"),
        "chup": ButtonMeta("player", True),
        "chdown": ButtonMeta("player", True),
        "rew": ButtonMeta("player", True),
        "fwd": ButtonMeta("player", True),
        "tv": ButtonMeta("screen"),
        "movies": ButtonMeta("screen"),
        "series": ButtonMeta("screen"),
    }
    for name in (
        "pp",
        "stop",
        "live",
        "info",
        "guide",
        "record",
        "pip",
        "swap",
        "multiview",
        "picture",
    ):
        table[name] = ButtonMeta("player")
    table["back_to"] = ButtonMeta("player")  # 2.6: Resume, where a channel come back to was left
    for digit in range(10):
        table[f"d{digit}"] = ButtonMeta("keys")
    return table


BUTTON_META = _meta()


# ---- the opening frame -----------------------------------------------------------------------


@dataclass(frozen=True)
class Opening:
    mode: Literal["pair", "kk", "ticket"]
    key_id: str = ""
    ticket_id: str = ""


def parse_opening(text: str) -> Optional[Opening]:
    """The connection's first frame, `{"v":1,"mode":…}`; None when it isn't one."""
    if not isinstance(text, str) or len(text) > MAX_OPENING:
        return None
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("v") != PROTO:
        return None
    mode = obj.get("mode")
    if mode == "pair":
        return Opening("pair")
    if mode == "kk" and _short_id(obj.get("key")):
        return Opening("kk", key_id=obj["key"])
    if mode == "ticket" and _short_id(obj.get("ticket")):
        return Opening("ticket", ticket_id=obj["ticket"])
    return None


def _short_id(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_HANDLE


# ---- phone messages --------------------------------------------------------------------------

LIBRARY_SECTIONS = ("movies", "series", "recordings")  # 2.9.7: the phone's Recordings
# 2.9.7: what a phone may press on an airing of its Recordings (never Edit: a desktop dialog)
DESK_ACTIONS = ("stop", "try_now", "skip", "cancel", "remove_rule", "watch")


def _int(value: object) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_phone_message(obj: object) -> Optional[dict]:
    """A phone's message, normalised, or None when it isn't on the allowlist."""
    if not isinstance(obj, dict):
        return None
    t = obj.get("t")
    # 2.8: the Library's Refresh; closesearch: the search shown on the TV closes (the phone's
    # Done; an older QiTV ignores it); 2.15: link: the TV's Open Link card opens; 2.16: quit:
    # QiTV quits, as its own Quit (the page asked first)
    if t in ("held", "where", "forget", "totv", "refresh", "closesearch", "link", "quit"):
        return {"t": t}
    if t == "type":  # 2.15: the phone's text for the TV's text box QiTV numbered (its "field")
        return _typed(obj)
    if t == "pos":  # how far the phone got in a film or an episode it plays
        ms, length = _int(obj.get("ms")), _int(obj.get("len"))
        if ms is not None and length is not None and 0 <= ms <= MAX_POS and 0 < length <= MAX_POS:
            play = _int(obj.get("p"))  # the number of the play it reports on (its "play")
            if play is not None and 0 <= play <= MAX_ASK:
                return {"t": "pos", "ms": ms, "len": length, "p": play}
            return {"t": "pos", "ms": ms, "len": length}
        return None
    if t == "answer":  # 2.6: the phone's answer to QiTV's question (its number, yes or no)
        n, yes = _int(obj.get("id")), obj.get("yes")
        if n is not None and 0 <= n <= MAX_ASK and isinstance(yes, bool):
            return {"t": "answer", "id": n, "yes": yes}
        return None
    if t == "rec":  # 2.6: the REC line: go back to a recording player's channel, or stop it
        if _short_id(obj.get("id")) and obj.get("do") in ("back", "stop"):
            return {"t": "rec", "id": obj["id"], "do": obj["do"]}
        return None
    if t == "cast":  # 2.8: cast to the device of that name ("": back to QiTV's own picture)
        to = obj.get("to")
        if isinstance(to, str) and len(to) <= MAX_DEVICE:
            return {"t": "cast", "to": to}
        return None
    if t == "track":  # 2.9: a sound or subtitle track of the list QiTV sent (its "of")
        return _track(obj)
    if t == "captions":  # 2.9: AI captions on or off, the language they hear (2.10: or into)
        return _captions(obj)
    if t == "sched":  # 2.8: a timetable row's programme recorded at its time, or cancelled
        if _short_id(obj.get("id")) and obj.get("do") in ("once", "series", "cancel"):
            return {"t": "sched", "id": obj["id"], "do": obj["do"]}
        return None
    if t == "timer":  # 2.8: a timetable's channel recorded at a time (no guide needed)
        return _timer(obj)
    if t == "desk":  # 2.9.7: an airing's (or a recording's now) action, by its row's handle
        if _short_id(obj.get("id")) and obj.get("do") in DESK_ACTIONS:
            return {"t": "desk", "id": obj["id"], "do": obj["do"]}
        return None
    if t == "watch":  # what the TV plays, or a channel of the phone's list by its handle
        message: dict = {"t": "watch"}
        if "id" in obj:
            if not _short_id(obj.get("id")):
                return None
            message["id"] = obj["id"]
        if obj.get("wait") is True:  # 2.15: the page shows a wait for a channel not live yet
            message["wait"] = True
        return message
    button = obj.get("b")
    known = isinstance(button, str) and button in BUTTON_META  # a list or dict isn't hashable
    if t == "down" and known:
        return {"t": "down", "b": obj["b"]}
    if t == "up" and known:
        n = _int(obj.get("n"))
        if n is not None and 1 <= n <= MAX_STEPS:
            return {"t": "up", "b": obj["b"], "n": n}
        return None
    if t == "query" and isinstance(obj.get("s"), str):  # "tv": the TV's search shows it too
        return {"t": "query", "s": obj["s"][:MAX_QUERY], "tv": obj.get("tv") is True}
    if t == "open" and _short_id(obj.get("id")):
        return {"t": "open", "id": obj["id"]}
    if t == "get":
        what = obj.get("what")
        if what in ("library", "genres"):
            return _library_ask(obj)
        if what == "libsources":  # 2.16: the providers above the Library's genres
            return _numbered(obj, {"t": "get", "what": "libsources"})
        if what in ("guide", "groups", "channels", "chgroups", "sources", "chsources"):
            return _guide_ask(obj)
        if what == "timetable" and _short_id(obj.get("id")):
            return {"t": "get", "what": "timetable", "id": obj["id"]}
        if what == "cast":  # 2.8: the devices QiTV can cast to
            return {"t": "get", "what": "cast"}
        if what == "tracks":  # 2.9: the large picture's sound and subtitles, AI captions too
            return {"t": "get", "what": "tracks"}
        if what == "tracks_closed":  # 2.9: that sheet closed: its changes are no longer sent
            return {"t": "get", "what": "tracks_closed"}
    return None


MAX_ASK = 2**31 - 1  # an ask's number (see _numbered); also what a "tracks" list is "of"
MAX_DEVICE = 200  # 2.8: a cast device's name, as the TV lists it
MAX_TRACK = 2**31 - 1  # 2.9: a track's id, as libVLC numbers it (an MPEG-TS stream's: a PID)
# 2.9: the languages AI captions hear, as the phone picks one: "auto", or Qwen's name
CAPTION_LANGUAGES = frozenset(("auto", *QWEN_LANGUAGES))
CAPTION_MODELS = frozenset(("auto", "small", "large"))  # 2.9: the speech model, as Settings
# 2.10: the languages AI captions are translated into, as the phone picks one: "" (none), or
# MiLMMT's name
CAPTION_TRANSLATIONS = frozenset(("", *MT_LANGUAGES))
MAX_POS = 2 * 24 * 3600 * 1000  # a title's place or length, in ms: two days at most
MAX_TIMER_TITLE = 80  # 2.8: a timer's name, as the phone typed it (cut there)
DAY_MINUTES = 24 * 60
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _of(obj: dict) -> Optional[int]:
    """2.9: the number of the "tracks" list a pick was made in (what played large then)."""
    of = _int(obj.get("of"))
    return of if of is not None and 0 <= of <= MAX_ASK else None


def _typed(obj: dict) -> Optional[dict]:
    """2.15: what the phone typed into the TV's text box `id` (the number QiTV's "field" gave
    it), cut at MAX_TYPED and without control characters (a pasted line's break); with "go",
    the phone's Go/Return: Enter on the TV once it is in."""
    number, text, go = _int(obj.get("id")), obj.get("s"), obj.get("go", False)
    if number is None or not 0 <= number <= MAX_ASK or not isinstance(text, str):
        return None
    if not isinstance(go, bool):
        return None
    text = "".join(c for c in text[:MAX_TYPED] if unicodedata.category(c) != "Cc")
    return {"t": "type", "id": number, "s": text, "go": go}


def _track(obj: dict) -> Optional[dict]:
    """2.9: a track of the Sound sheet ("sound") or of the Subtitles sheet ("sub"; -1: Off), by
    the id QiTV listed it with. No sound track is -1: that one is no sound at all."""
    kind, track, of = obj.get("kind"), _int(obj.get("id")), _of(obj)
    if kind not in ("sound", "sub") or track is None or of is None:
        return None
    if not (-1 if kind == "sub" else 0) <= track <= MAX_TRACK:
        return None
    return {"t": "track", "kind": kind, "id": track, "of": of}


def _captions(obj: dict) -> Optional[dict]:
    """2.9: AI captions on or off ("on"), the language they hear ("lang"), or the speech model
    that writes them ("model"); 2.10: or the language they are translated into ("translate";
    "": none): one of them."""
    of = _of(obj)
    if of is None or sum(key in obj for key in ("on", "lang", "model", "translate")) != 1:
        return None
    if "on" in obj:
        return {"t": "captions", "on": obj["on"], "of": of} if isinstance(obj["on"], bool) else None
    if "model" in obj:
        model = obj["model"]
        if isinstance(model, str) and model in CAPTION_MODELS:
            return {"t": "captions", "model": model, "of": of}
        return None
    if "translate" in obj:
        target = obj["translate"]
        if isinstance(target, str) and target in CAPTION_TRANSLATIONS:
            return {"t": "captions", "translate": target, "of": of}
        return None
    lang = obj["lang"]
    if isinstance(lang, str) and lang in CAPTION_LANGUAGES:
        return {"t": "captions", "lang": lang, "of": of}
    return None


def _timer(obj: dict) -> Optional[dict]:
    """2.8: "Record at a time" (`ui.record_timer_dialog`): a timetable's channel (`id`) from
    `begin` (minutes after midnight) for `minutes`, on the weekdays `days` (Monday 0), or once
    on `day` ("YYYY-MM-DD") when `days` is empty."""
    title, begin, minutes = obj.get("title", ""), _int(obj.get("begin")), _int(obj.get("minutes"))
    days, day = obj.get("days"), obj.get("day", "")
    if not _short_id(obj.get("id")) or not isinstance(title, str) or not isinstance(days, list):
        return None
    if begin is None or minutes is None or not 0 <= begin < DAY_MINUTES:
        return None
    if not 0 < minutes <= DAY_MINUTES or not all(_int(d) is not None and 0 <= d <= 6 for d in days):
        return None
    if not days:
        if not isinstance(day, str) or not _DAY.match(day):
            return None
        try:
            on = date.fromisoformat(day)
        except ValueError:
            return None
        if not 2000 <= on.year <= 2999:  # a clock says no time past these (review 7)
            return None
    else:
        day = ""
    return {
        "t": "timer",
        "id": obj["id"],
        "title": title[:MAX_TIMER_TITLE],
        "begin": begin,
        "minutes": minutes,
        "days": sorted(set(days)),
        "day": day,
    }


def _page_and_find(obj: dict) -> Optional[tuple[int, str]]:
    page, find = _int(obj.get("page", 0)), obj.get("find", "")
    if page is None or page < 0 or not isinstance(find, str):
        return None
    return page, find[:MAX_QUERY]


def _numbered(obj: dict, ask: dict) -> Optional[dict]:
    """`ask` with the phone's number for it ("n"), which its answer carries back: the phone
    keeps only the answer to its latest ask. None when the number is malformed."""
    if "n" not in obj:
        return ask
    n = _int(obj["n"])
    return {**ask, "n": n} if n is not None and 0 <= n <= MAX_ASK else None


def _guide_ask(obj: dict) -> Optional[dict]:
    """A page of the Guide's groups, or of a group's channels (its key; "": where the TV's
    channel list is), with what the phone's find box holds; or the providers above the groups.
    The Remote tab's channel list asks the same as "chgroups", "channels" and "chsources"."""
    what = obj["what"]
    if what in ("sources", "chsources"):  # the providers, above the groups (two or more)
        return _numbered(obj, {"t": "get", "what": what})
    asked = _page_and_find(obj)
    if asked is None:
        return None
    page, find = asked
    if what in ("groups", "chgroups"):
        ask = {"t": "get", "what": what, "page": page, "find": find}
        if "source" in obj:  # the provider (or all of them) the phone's lists show from now
            if not _short_id(obj["source"]):
                return None
            ask["source"] = obj["source"]
        return _numbered(obj, ask)
    group = obj.get("list", "")
    if not (group == "" or _short_id(group)):
        return None
    ask = {"t": "get", "what": what, "list": group, "page": page, "find": find}
    return _numbered(obj, ask)


def _library_ask(obj: dict) -> Optional[dict]:
    """A page of a Library section's genres, or of a genre's titles (its key; "": the first
    shelf), with what the phone's find box holds; 2.16: the genres of the provider (or all
    of them) the phone's Library shows from now on ("source")."""
    asked, section = _page_and_find(obj), obj.get("section", "movies")
    if asked is None or not isinstance(section, str) or section not in LIBRARY_SECTIONS:
        return None
    page, find = asked
    if obj["what"] == "genres":
        ask = {"t": "get", "what": "genres", "section": section, "page": page, "find": find}
        if "source" in obj:
            if not _short_id(obj["source"]):
                return None
            ask["source"] = obj["source"]
        return _numbered(obj, ask)
    genre = obj.get("genre", "")
    if not (genre == "" or _short_id(genre)):
        return None
    message = {"t": "get", "what": "library", "section": section, "genre": genre}
    return _numbered(obj, {**message, "page": page, "find": find})


# ---- events (the hub thread → the GUI thread) ------------------------------------------------


@dataclass(frozen=True)
class Paired:
    sid: str
    device_id: str
    name: str


@dataclass(frozen=True)
class Opened:
    sid: str
    device_id: str
    door: str


@dataclass(frozen=True)
class Closed:
    sid: str
    device_id: Optional[str]


@dataclass(frozen=True)
class Press:
    sid: str
    button: str
    down: bool
    steps: int


@dataclass(frozen=True)
class Held:
    sid: str


@dataclass(frozen=True)
class Query:
    sid: str
    text: str
    tv: bool = False  # Show on TV: the TV's own search shows it; else the phone's alone


@dataclass(frozen=True)
class WatchHere:
    """The phone asks to play in its own player what the TV plays, or the channel `handle`
    (one of its list's) when given. 2.15: `waits`, its page shows a wait for a site's channel
    that isn't live (and stops what it played): QiTV waits for it (an older page's: no)."""

    sid: str
    handle: str = ""
    waits: bool = False


@dataclass(frozen=True)
class Position:
    """How far the phone got in the film or episode it plays, of how long (ms); `play` is the
    number of the "play" message it reports on (-1: none said)."""

    sid: str
    position_ms: int
    length_ms: int
    play: int = -1


@dataclass(frozen=True)
class ToTv:
    """The phone hands what it plays back to the TV."""

    sid: str


@dataclass(frozen=True)
class Answered:
    """The phone's answer to QiTV's question `n` (2.6: stop a recording for its Watch?)."""

    sid: str
    n: int
    yes: bool


@dataclass(frozen=True)
class RecAct:
    """The phone's REC line (2.6): go back to (`act` "back") or stop ("stop") what the player
    `slot` records in the background."""

    sid: str
    slot: str
    act: str


@dataclass(frozen=True)
class RefreshLists:
    """2.8: the Library's Refresh: the films and series of the providers it shows load again."""

    sid: str


@dataclass(frozen=True)
class CloseSearch:
    """The phone's search is done: the search it showed on the TV (Show on TV) closes."""

    sid: str


@dataclass(frozen=True)
class OpenLinkCard:
    """2.15: the phone's Open link: the TV's Open Link card opens, as File → Open Link…"""

    sid: str


@dataclass(frozen=True)
class QuitQiTV:
    """2.16: the phone's Quit QiTV (its page asked first): QiTV quits as its own Quit does."""

    sid: str


@dataclass(frozen=True)
class Typed:
    """2.15: the phone's text for the TV's text box `box` (the number QiTV's "field" gave it),
    in place of the box's own; `enter`: Enter follows (the phone's Go). The text is never in a
    repr nor logged: it may be a password."""

    sid: str
    box: int
    text: str = field(repr=False)
    enter: bool = False


@dataclass(frozen=True)
class CastTo:
    """2.8: cast what plays to the device `to` ("": back to QiTV's own picture)."""

    sid: str
    to: str


@dataclass(frozen=True)
class TrackPick:
    """2.9: the large picture's sound track (`kind` "sound") or subtitle track ("sub"; -1:
    Off) `track`, from the "tracks" list QiTV numbered `of` (what played large then)."""

    sid: str
    kind: str
    track: int
    of: int


@dataclass(frozen=True)
class CaptionsSwitch:
    """2.9: AI captions on or off, as the phone's Subtitles sheet asks (from the list `of`)."""

    sid: str
    on: bool
    of: int


@dataclass(frozen=True)
class CaptionsLanguage:
    """2.9: the language AI captions hear in what plays ("auto", or Qwen's name)."""

    sid: str
    language: str
    of: int


@dataclass(frozen=True)
class CaptionsModel:
    """2.9: the speech model that writes AI captions ("auto", "small" or "large")."""

    sid: str
    model: str
    of: int


@dataclass(frozen=True)
class CaptionsTranslate:
    """2.10: the language AI captions are translated into (MiLMMT's name; "": none)."""

    sid: str
    target: str
    of: int


@dataclass(frozen=True)
class Schedule:
    """2.8: the timetable row `handle`'s programme recorded at its time ("once"), every airing
    of it ("series"), or no longer ("cancel")."""

    sid: str
    handle: str
    do: str


@dataclass(frozen=True)
class DeskAct:
    """2.9.7: the phone's Recordings: the row `handle`'s action `do` (one of DESK_ACTIONS,
    and one the row offered)."""

    sid: str
    handle: str
    do: str


@dataclass(frozen=True)
class Timer:
    """2.8: the timetable `handle`'s channel recorded from `begin` (minutes after midnight) for
    `minutes`, on the weekdays `days` (Monday 0), or once on `day` (ISO) when there are none."""

    sid: str
    handle: str
    title: str
    begin: int
    minutes: int
    days: tuple[int, ...]
    day: str


@dataclass(frozen=True)
class OpenItem:
    sid: str
    handle: str


@dataclass(frozen=True)
class Get:
    sid: str
    what: str
    list: str
    page: int
    section: str = ""  # the Library's: movies or series
    genre: str = ""  # the Library's: a genre's key, or "" for QiTV's first shelf
    find: str = ""  # the Guide's find box
    handle: str = ""  # the timetable's channel
    n: int = -1  # the phone's number for the ask, which the answer carries back (-1: none)
    source: str = ""  # the groups': the provider the phone's lists show from now on (its key)


@dataclass(frozen=True)
class Forgot:
    sid: str
    device_id: str


@dataclass(frozen=True)
class StoreSaved:
    data: dict


@dataclass(frozen=True)
class PictureWanted:
    """A phone at home asked for a picture too large (or in a format) not to send as it is:
    QiTV's GUI scales the TV's own copy and hands it back (RemoteHub.put_picture)."""

    source: str  # the picture's address, as the TV's image cache knows it (never a phone's)
    kind: str  # "poster" or "logo" (services/remote/pictures.py)


@dataclass(frozen=True)
class Code:
    url: str  # the pairing QR's address; "" when the pairing screen is closed


@dataclass(frozen=True)
class Status:
    home_url: str
    # "off", "connecting", "online", "away" (the last try didn't get in), "resting", "replaced"
    # or "error"
    relay: str
