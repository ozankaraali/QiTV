"""Scheduled recordings (2.8): what is to be recorded, when each is due, what became of it.

A recording is scheduled from the guide: one programme (`add_once`: its channel, title, start
and stop) or a series (`add_series`: every airing of a title on a channel, as the channel's
guide lists them); or at a time, which needs no guide (`add_timer`: a channel from one time of
this computer's clock to another on chosen weekdays; once at a time is a one-time programme
`add_once` is given). Each records from PRE_S before its start to POST_S after its stop
(`window`). The scheduler (`ui.recording_scheduler`) asks `due(now, guide)` every few seconds;
a job it starts is marked (`started`) and its end noted (`finished`: recorded, missed or failed,
with why), the last OUTCOMES of them kept: the Library names a recording by its programme
(`title_of`) and lists what was missed. A programme whose end passed while QiTV was closed is
noted missed once QiTV starts again (`missed_before`).

The schedule is a small file beside the config, {"version": 1, "items": [...], "done": [...],
"outcomes": [...]}, written on a thread of its own (`write`); a file of another version, or a
broken one, reads as empty (an older QiTV ignores the file).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time as clock_time, timedelta, tzinfo
import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable, Iterable, Mapping, Optional
from urllib.parse import quote
import uuid

from services.atomic_write import atomic_write
from services.epg_view import Programme
from services.provider_ids import id_is_place

logger = logging.getLogger(__name__)

FILE_NAME = "recording_schedule.json"
VERSION = 1
PRE_S = 60  # recording starts a minute early
POST_S = 180  # and goes on three minutes late (guides run late)
OUTCOMES = 50  # the last outcomes kept
DONE = 400  # the series airings already taken, kept to never record one twice
ONCE, SERIES, TIMER = "once", "series", "timer"
DAY_MINUTES = 24 * 60  # a timer's longest, and its start's bound (minutes after midnight)
RECORDED, MISSED, FAILED = "recorded", "missed", "failed"
_CHANNEL_KEYS = (
    "id",
    "name",
    "number",
    "cmd",
    "xmltv_id",
    "_provider",
    "user_agent",
    "referrer",
    "logo",  # 2.9.7: the Recordings tab shows it (older builds ignore it)
    "radio_station",  # 2.13: a radio list's station (older builds ignore it) ...
    "radio_codec",  # ... and 2.14: its sound, which tells whether the helper records it
)


@dataclass(frozen=True)
class Job:
    """One recording to make now: `item`'s (its id), of `channel`, from `start` to `stop`
    (unix seconds, the programme's own; `window` adds the margins)."""

    item_id: str
    title: str
    channel: dict
    provider: str
    start: float
    stop: float

    @property
    def key(self) -> str:
        return f"{self.item_id}@{int(self.start)}"


_pending: dict[str, dict] = {}  # the newest data to write, by file
_writing = threading.Condition()
_writer: Optional[threading.Thread] = None


def write_later(path: str, data: dict) -> None:
    """`data` written to `path` off the GUI thread, by one writer: saves land in order and
    only the newest of those waiting is written."""
    global _writer
    with _writing:
        _pending[path] = data
        if _writer is None:
            _writer = threading.Thread(target=_write_pending, name="schedule-save", daemon=True)
            _writer.start()


def _write_pending() -> None:
    global _writer
    ended = False
    try:
        while True:
            with _writing:
                if not _pending:  # ends with the lock held: a save now starts a new writer
                    _writer, ended = None, True
                    _writing.notify_all()
                    return
                path = next(iter(_pending))
                data = _pending.pop(path)
            write_now(path, data)
    finally:  # it died (a write raised): the next save starts a writer, flush_writes returns
        if not ended:
            with _writing:
                _writer = None
                _writing.notify_all()
                if _pending:  # left by a writer that died: the next save writes them too
                    logger.warning("The recording schedule's writer stopped; the next save retries")


def flush_writes(timeout: float = 5.0) -> None:
    """Waits until the saves under way are written (QiTV closing, tests)."""
    with _writing:
        _writing.wait_for(lambda: _writer is None, timeout)


def write_now(path: str, data: dict) -> None:
    """`data` to `path`; a failure is logged (a full disk, text no UTF-8 file can hold)."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with atomic_write(path) as out:
            out.write(json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    except Exception as e:  # never the writer's end: what is queued after it is written still
        logger.warning("The recording schedule could not be saved: %s", type(e).__name__)


# An Xtream channel's address holds its account; the file keeps these in its place (2.8).
_USER, _PASSWORD = "{username}", "{password}"
_USER_Q, _PASSWORD_Q = "{username:q}", "{password:q}"


def _account(account: Optional[Mapping[str, Any]]) -> tuple[str, str]:
    if not account:
        return "", ""
    return str(account.get("username") or ""), str(account.get("password") or "")


def _channel_copy(channel: dict, account: Optional[Mapping[str, Any]] = None) -> dict:
    """What the file keeps of a channel; an address that holds the provider's account
    (`account`: its username and password, an Xtream panel's) keeps it out (`with_account`
    puts the provider's own back when it records)."""
    copy = {key: channel[key] for key in _CHANNEL_KEYS if channel.get(key) not in (None, "")}
    if id_is_place(channel):
        # A playlist's channel: its id is its place in the list. The copy says so as the
        # list's channel does, by its `group` (`same_channel`; older builds ignore it).
        copy["group"] = channel.get("group")
    user, password = _account(account)
    cmd = copy.get("cmd")
    if user and password and isinstance(cmd, str):
        cmd = cmd.replace(f"/{user}/{password}/", f"/{_USER}/{_PASSWORD}/")
        quoted = f"/{quote(user, safe='')}/{quote(password, safe='')}/"
        copy["cmd"] = cmd.replace(quoted, f"/{_USER_Q}/{_PASSWORD_Q}/")
    return copy


def with_account(channel: dict, account: Optional[Mapping[str, Any]]) -> dict:
    """A kept channel with its provider's account (as the provider has it now) back in its
    address (2.8; `_channel_copy`)."""
    cmd = channel.get("cmd")
    if not isinstance(cmd, str) or "{" not in cmd:
        return dict(channel)
    user, password = _account(account)
    cmd = cmd.replace(_USER_Q, quote(user, safe="")).replace(_PASSWORD_Q, quote(password, safe=""))
    return dict(channel, cmd=cmd.replace(_USER, user).replace(_PASSWORD, password))


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _whole(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _valid(item: Any) -> bool:
    """An item as the schedule writes it (a hand-edited file's others are left out, 2.8)."""
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
        return False
    if not isinstance(item.get("channel"), dict) or not isinstance(item.get("title"), str):
        return False
    if item.get("kind") == SERIES:
        return True
    if item.get("kind") == TIMER:
        days = item.get("days")
        return (
            _whole(item.get("begin"), 0, DAY_MINUTES - 1)
            and _whole(item.get("minutes"), 1, DAY_MINUTES)
            and isinstance(days, list)
            and bool(days)
            and all(_whole(day, 0, 6) for day in days)
        )
    return item.get("kind") == ONCE and _number(item.get("start")) and _number(item.get("stop"))


def slot_text(begin: int, minutes: int) -> str:
    """A timer's time, as "21:00–22:30" (`begin`: minutes after midnight)."""
    end = (begin + minutes) % DAY_MINUTES
    return f"{begin // 60:02d}:{begin % 60:02d}–{end // 60:02d}:{end % 60:02d}"


def local_time(day: date, minutes: int, zone: Optional[tzinfo] = None) -> datetime:
    """`minutes` after `day`'s midnight by the clock of `zone` (None: this computer's)."""
    day += timedelta(days=minutes // DAY_MINUTES)  # a time past midnight is the next day's
    hour, minute = divmod(minutes % DAY_MINUTES, 60)
    if zone is not None:
        return datetime.combine(day, clock_time(hour, minute), tzinfo=zone)
    return datetime.combine(day, clock_time(hour, minute)).astimezone()


def _timer_slots(item: dict, now: float, zone: Optional[tzinfo]) -> list[tuple[float, float]]:
    """The (start, stop) of a timer's slots that may be due at `now`, on its days: yesterday's
    (one past midnight), today's and tomorrow's (one at midnight starts a minute before). Both
    ends are clock times: across a clock change a slot is an hour longer or shorter."""
    today = datetime.fromtimestamp(now, zone).date()
    days, begin, end = set(item["days"]), item["begin"], item["begin"] + item["minutes"]
    return [
        (local_time(day, begin, zone).timestamp(), local_time(day, end, zone).timestamp())
        for day in (today - timedelta(days=1), today, today + timedelta(days=1))
        if day.weekday() in days
    ]


def is_listed(kept: dict, channel: dict) -> bool:
    """2.9.7: a channel the schedule keeps (its address without the provider's account) is
    `channel`, a list's: by their addresses when both have one, the account's place in it
    standing for any account (an M3U's ids are its list's places, and its names may repeat
    in other groups), http or https alike; else by id; else by name."""
    return listed_matcher(kept)(channel)


def listed_matcher(kept: dict) -> Callable[[dict], bool]:
    """`is_listed(kept, channel)` for many channels: its address pattern built once (a
    provider's list may hold 50,000 channels and more)."""
    a = str(kept.get("cmd") or "").strip()
    compiled = _address_pattern(a) if a else None
    kept_id = kept.get("id")
    name = str(kept.get("name") or "")

    def listed(channel: dict) -> bool:
        b = str(channel.get("cmd") or "").strip()
        if compiled is not None and b:
            return compiled.fullmatch(_bare(b)) is not None
        if kept_id not in (None, "") and channel.get("id") not in (None, ""):
            return str(kept_id) == str(channel.get("id"))
        return bool(name) and name == str(channel.get("name") or "")

    return listed


def _bare(address: str) -> str:
    """An address without its scheme."""
    return address.split("://", 1)[-1]


def _address_pattern(kept: str) -> re.Pattern[str]:
    """What a kept address matches: an address like it but for the scheme, the place of its
    account (`_channel_copy`) standing for any account."""
    pattern = re.escape(_bare(kept))
    for token in (_USER_Q, _PASSWORD_Q, _USER, _PASSWORD):
        pattern = pattern.replace(re.escape(token), "[^/]+")
    return re.compile(pattern)


def _same_address(a: str, b: str) -> bool:
    """Whether two addresses are one as `is_listed` tells them, either one the kept one."""
    if _bare(a) == _bare(b):
        return True
    return ("{" in a and _address_pattern(a).fullmatch(_bare(b)) is not None) or (
        "{" in b and _address_pattern(b).fullmatch(_bare(a)) is not None
    )


def same_channel(a: dict, b: dict) -> bool:
    """Whether two channels the schedule compares (the copies it keeps, a list's) are one
    channel of one provider: by their ids, else by their names. A playlist's id is its place
    in a list that changes (`provider_ids.id_is_place`: one of the two saying so says it for
    both; a copy an older QiTV kept does not say it, `Schedule._learn`), so its channels are
    one by their addresses as `is_listed` compares them, or by place and name together (the
    list's links all changed: a new account in them)."""
    if a.get("_provider") != b.get("_provider"):
        return False
    both = a.get("id") not in (None, "") and b.get("id") not in (None, "")
    same_id = both and str(a.get("id")) == str(b.get("id"))
    same_name = str(a.get("name") or "") == str(b.get("name") or "")
    if id_is_place(a) or id_is_place(b):
        ours, theirs = str(a.get("cmd") or "").strip(), str(b.get("cmd") or "").strip()
        if ours and theirs:
            return _same_address(ours, theirs) or (same_id and same_name)
    return same_id if both else same_name


def _fold(title: str) -> str:
    return " ".join(str(title or "").casefold().split())


def window(item_or_job: Any) -> tuple[float, float]:
    """When a recording runs: PRE_S before its start to POST_S after its stop."""
    if isinstance(item_or_job, Job):
        return item_or_job.start - PRE_S, item_or_job.stop + POST_S
    return float(item_or_job["start"]) - PRE_S, float(item_or_job["stop"]) + POST_S


class Schedule:
    def __init__(
        self,
        path: str,
        write: Callable[[str, dict], None] = write_later,
        clock: Callable[[], float] = time.time,
        zone: Optional[tzinfo] = None,
    ) -> None:
        self._path = path
        self._write = write
        self._clock = clock  # now, in Unix seconds (a programme that ended is not added)
        self._zone = zone  # the clock timers keep (None: this computer's)
        self._items: list[dict] = []
        self._done: list[str] = []  # job keys started (series airings never twice)
        # 2.9.7: the airings skipped (their keys are in `done` too: an older QiTV skips them)
        self._skipped: list[str] = []
        self._outcomes: list[dict] = []
        self._playlists: set[Any] = set()  # the providers whose lists said so (`_learn`)
        self._load()

    # ---- the file ---------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            with open(self._path, "r", encoding="utf-8") as source:
                data = json.load(source)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            logger.warning("The recording schedule could not be read: %s", type(e).__name__)
            return
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return
        items, done, outcomes = data.get("items"), data.get("done"), data.get("outcomes")
        self._items = [i for i in (items if isinstance(items, list) else []) if _valid(i)]
        self._done = [str(k) for k in (done if isinstance(done, list) else [])][-DONE:]
        skipped = data.get("skipped")
        kept_skips = [str(k) for k in (skipped if isinstance(skipped, list) else [])]
        self._skipped = [k for k in kept_skips if k in self._done]
        kept = outcomes if isinstance(outcomes, list) else []
        self._outcomes = [o for o in kept if isinstance(o, dict)][-OUTCOMES:]

    def _save(self) -> None:
        data = {
            "version": VERSION,
            "items": self._items,
            "done": self._done[-DONE:],
            "outcomes": self._outcomes[-OUTCOMES:],
        }
        if self._skipped:  # 2.9.7: optional, an older QiTV ignores it
            data["skipped"] = [k for k in self._skipped if k in self._done[-DONE:]]
        self._write(self._path, json.loads(json.dumps(data)))  # a copy for the writing thread

    def _learn(self, channel: dict) -> None:
        """`channel` is a list's. When its id is its place in a playlist, so are the ids of
        the channels kept from its provider: the copies an older QiTV kept, which do not say
        so, say it from now on (once a provider), and `same_channel` tells them by their
        addresses, kept with them all along."""
        provider = channel.get("_provider")
        if provider in self._playlists or not id_is_place(channel):
            return
        self._playlists.add(provider)
        told = False
        for item in self._items:
            kept = item["channel"]
            number = kept.get("id")
            if kept.get("_provider") != provider or "group" in kept:
                continue
            if isinstance(number, int) and not isinstance(number, bool):
                kept["group"] = None
                told = True
        if told:
            self._save()

    # ---- what is scheduled -----------------------------------------------------------------

    def items(self) -> list[dict]:
        return [dict(item) for item in self._items]

    def item(self, item_id: str) -> Optional[dict]:
        """The scheduled item `item_id` as it is now (a copy), else None."""
        found = next((i for i in self._items if i.get("id") == item_id), None)
        return dict(found) if found is not None else None

    def outcomes(self) -> list[dict]:
        """What became of recent recordings, newest first."""
        return [dict(o) for o in reversed(self._outcomes)]

    def providers(self) -> set[str]:
        return {str(item.get("provider") or "") for item in self._items} - {""}

    def add_once(
        self, channel: dict, programme: Programme, *, account: Optional[Mapping] = None
    ) -> Optional[dict]:
        """Record `programme` at its time; None when it ended already (2.8: a phone's stale
        timetable). `account`: the provider's (an Xtream panel's), kept out of the file. One
        scheduled at the same start already stays the one, to the later of the two ends
        ("Record at a time" opened on a programme, its end made later)."""
        if programme.stop.timestamp() <= self._clock():
            return None
        existing = self._once_of(channel, programme)
        if existing is not None:
            if programme.stop.timestamp() > float(existing.get("stop") or 0):
                existing["stop"] = programme.stop.timestamp()
                self._save()
            return dict(existing)
        item = {
            "id": uuid.uuid4().hex[:12],
            "kind": ONCE,
            "provider": str(channel.get("_provider") or ""),
            "channel": _channel_copy(channel, account),
            "title": programme.title,
            "start": programme.start.timestamp(),
            "stop": programme.stop.timestamp(),
            "created": time.time(),
        }
        self._items.append(item)
        self._save()
        return dict(item)

    def add_series(self, channel: dict, title: str, *, account: Optional[Mapping] = None) -> dict:
        self._learn(channel)
        for item in self._items:
            if (
                item.get("kind") == SERIES
                and same_channel(item.get("channel") or {}, channel)
                and _fold(item.get("title", "")) == _fold(title)
            ):
                return dict(item)
        item = {
            "id": uuid.uuid4().hex[:12],
            "kind": SERIES,
            "provider": str(channel.get("_provider") or ""),
            "channel": _channel_copy(channel, account),
            "title": title,
            "created": time.time(),
        }
        self._items.append(item)
        self._save()
        return dict(item)

    def add_timer(
        self,
        channel: dict,
        *,
        begin: int,
        minutes: int,
        days: Iterable[int],
        title: str = "",
        account: Optional[Mapping] = None,
    ) -> dict:
        """Record `channel` on the weekdays `days` (Monday 0) from `begin` (minutes after
        midnight, this computer's clock) for `minutes`, until cancelled: no guide needed.
        `title` names it (its time when empty); the same timer again is the one kept."""
        chosen = sorted({int(day) for day in days})
        self._learn(channel)
        for item in self._items:
            if (
                item.get("kind") == TIMER
                and same_channel(item.get("channel") or {}, channel)
                and (item.get("begin"), item.get("minutes"), item.get("days"))
                == (begin, minutes, chosen)
            ):
                return dict(item)
        item = {
            "id": uuid.uuid4().hex[:12],
            "kind": TIMER,
            "provider": str(channel.get("_provider") or ""),
            "channel": _channel_copy(channel, account),
            "title": title.strip(),
            "begin": int(begin),
            "minutes": int(minutes),
            "days": chosen,
            "created": time.time(),
        }
        if not _valid(item):
            raise ValueError("a timer needs a time of day, a length up to a day, and a weekday")
        self._items.append(item)
        self._save()
        return dict(item)

    def rename_providers(self, renames: Any) -> int:
        """A renamed provider's recordings record from its new name
        (`services.provider_rename.Renames`); how many moved (the file is written then)."""
        moved = 0
        for item in self._items:
            provider = item.get("provider")
            channel = item.get("channel")
            if provider not in renames.names and not (
                isinstance(channel, dict) and channel.get("_provider") in renames.names
            ):
                continue
            item["provider"] = renames.of(provider)
            if isinstance(channel, dict) and "_provider" in channel:
                item["channel"] = dict(channel, _provider=renames.of(channel["_provider"]))
            moved += 1
        if moved:
            self._save()
        return moved

    def drop_providers(self, names: Iterable[str]) -> list[dict]:
        """The recordings of removed providers go (they could never record again), each
        noted failed ("provider removed"); what went."""
        gone = set(names)
        dropped = [i for i in self._items if str(i.get("provider") or "") in gone]
        if not dropped:
            return []
        self._items = [i for i in self._items if i not in dropped]
        for item in dropped:
            self._note(
                str(item.get("title") or ""),
                item.get("channel") or {},
                float(item.get("start") or 0),
                FAILED,
                why="provider removed",
            )
        self._save()
        return [dict(item) for item in dropped]

    def cancel(self, item_id: str) -> None:
        before = len(self._items)
        self._items = [i for i in self._items if i.get("id") != item_id]
        if len(self._items) != before:
            self._save()

    def edit(
        self,
        item_id: str,
        *,
        title: str,
        start: Optional[float] = None,
        stop: Optional[float] = None,
        begin: Optional[int] = None,
        minutes: Optional[int] = None,
        days: Optional[Iterable[int]] = None,
    ) -> Optional[dict]:
        """The Recordings page's Edit (2.9.7): a one-time recording or a timer changed in
        place (its id, channel and provider kept): once from `start` to `stop` (unix), or
        with `days` a timer from `begin` (minutes after midnight) for `minutes` on them. The
        item as it is now; None when it is gone, a series, or the change makes no recording
        (once: its time is over)."""
        item = next((i for i in self._items if i.get("id") == item_id), None)
        if item is None or item.get("kind") not in (ONCE, TIMER):
            return None
        kept = {key: item[key] for key in ("id", "provider", "channel", "created") if key in item}
        if days:
            changed = dict(
                kept,
                kind=TIMER,
                title=title.strip(),
                begin=int(begin or 0),
                minutes=int(minutes or 0),
                days=sorted({int(day) for day in days}),
            )
        else:
            if start is None or stop is None or stop <= max(start, self._clock()):
                return None
            changed = dict(kept, kind=ONCE, title=title.strip(), start=start, stop=stop)
        if not _valid(changed):
            return None
        self._items = [changed if i is item else i for i in self._items]
        self._save()
        return dict(changed)

    # ---- what became of them (2.9.7: the Recordings page lists the problems) -------------------

    def dismiss(self, at: float) -> None:
        """The outcome noted at `at` is listed no more (kept, marked seen: an older QiTV
        ignores the mark)."""
        changed = False
        for outcome in self._outcomes:
            if float(outcome.get("at") or 0) == at and not outcome.get("seen"):
                outcome["seen"] = True
                changed = True
        if changed:
            self._save()

    def dismiss_all(self) -> None:
        """Every missed or failed recording is listed no more."""
        changed = False
        for outcome in self._outcomes:
            if outcome.get("state") in (MISSED, FAILED) and not outcome.get("seen"):
                outcome["seen"] = True
                changed = True
        if changed:
            self._save()

    def _once_of(self, channel: dict, programme: Programme) -> Optional[dict]:
        start = programme.start.timestamp()
        self._learn(channel)
        for item in self._items:
            if (
                item.get("kind") == ONCE
                and same_channel(item.get("channel") or {}, channel)
                and abs(float(item.get("start") or 0) - start) < 60
            ):
                return item
        return None

    def scheduled_item(self, channel: dict, programme: Programme) -> Optional[dict]:
        """The schedule's item that records `programme` (once, or its series), else None."""
        once = self._once_of(channel, programme)
        if once is not None:
            return dict(once)
        for item in self._items:
            if (
                item.get("kind") == SERIES
                and same_channel(item.get("channel") or {}, channel)
                and _fold(item.get("title", "")) == _fold(programme.title)
            ):
                return dict(item)
        return None

    def is_scheduled(self, channel: dict, programme: Programme) -> bool:
        """`programme` records (its airing not skipped, 2.9.7)."""
        item = self.scheduled_item(channel, programme)
        return item is not None and not self.is_skipped(item["id"], programme.start.timestamp())

    # ---- 2.9.7: one airing skipped ----------------------------------------------------------

    def skip(self, item_id: str, start: float) -> None:
        """The airing of item `item_id` starting at `start` (unix) is not recorded; the item
        goes on. One already started is left as it is."""
        key = f"{item_id}@{int(start)}"
        if key in self._done:
            return
        self._done.append(key)
        self._done = self._done[-DONE:]
        self._skipped.append(key)
        self._save()

    def unskip(self, item_id: str, start: float) -> None:
        """A skipped airing records again (never one that started)."""
        key = f"{item_id}@{int(start)}"
        if key not in self._skipped:
            return
        self._skipped.remove(key)
        self._done = [k for k in self._done if k != key]
        self._save()

    def is_skipped(self, item_id: str, start: float) -> bool:
        return f"{item_id}@{int(start)}" in self._skipped

    # ---- what is due -----------------------------------------------------------------------

    def due(self, now: float, guide: Callable[[dict, float], list[Programme]]) -> list[Job]:
        """The recordings to start now: in their window and not started. `guide(channel,
        since)` lists a series' channel's programmes from `since` on."""
        jobs: list[Job] = []
        for item in self._items:
            channel = item.get("channel") or {}
            if item.get("kind") == ONCE:
                job = Job(
                    item["id"],
                    str(item.get("title") or ""),
                    channel,
                    str(item.get("provider") or ""),
                    float(item.get("start") or 0),
                    float(item.get("stop") or 0),
                )
                candidates = [job]
            elif item.get("kind") == TIMER:
                title = str(item.get("title") or "") or slot_text(item["begin"], item["minutes"])
                provider = str(item.get("provider") or "")
                candidates = [
                    Job(item["id"], title, channel, provider, start, stop)
                    for start, stop in _timer_slots(item, now, self._zone)
                ]
            else:
                candidates = [
                    Job(
                        item["id"],
                        programme.title,
                        channel,
                        str(item.get("provider") or ""),
                        programme.start.timestamp(),
                        programme.stop.timestamp(),
                    )
                    # In its window now ends after now - POST_S (2.8: asked from there, not
                    # hours back: 48 short programmes never reached now).
                    for programme in guide(channel, now - POST_S)
                    if _fold(programme.title) == _fold(item.get("title", ""))
                ]
            for job in candidates:
                start, stop = window(job)
                if start <= now < stop and job.key not in self._done:
                    jobs.append(job)
        return jobs

    def started(self, job: Job) -> None:
        if job.key not in self._done:
            self._done.append(job.key)
            self._done = self._done[-DONE:]
            self._save()

    def unstarted(self, job: Job) -> None:
        """`job` is due again (its recording was cut short while it airs)."""
        if job.key in self._done:
            self._done = [key for key in self._done if key != job.key]
            self._save()

    def noted(self, job: Job, state: str, *, path: str = "", why: str = "") -> None:
        """An outcome kept without ending the job (a part recorded, the rest to come)."""
        self._note(job.title, job.channel, job.start, state, path=path, why=why)
        self._save()

    def finished(self, job: Job, state: str, *, path: str = "", why: str = "") -> None:
        """A job ended: its outcome kept; a one-time item leaves the schedule."""
        self._items = [
            i for i in self._items if not (i.get("id") == job.item_id and i.get("kind") == ONCE)
        ]
        self._note(job.title, job.channel, job.start, state, path=path, why=why)
        self._save()

    def _note(self, title: str, channel: dict, start: float, state: str, **extra: str) -> None:
        outcome = {
            "title": title,
            "channel": str(channel.get("name") or ""),
            "start": start,
            "state": state,
            "at": time.time(),
        }
        outcome.update({k: v for k, v in extra.items() if v})
        self._outcomes.append(outcome)
        self._outcomes = self._outcomes[-OUTCOMES:]

    def missed_before(
        self, now: float, *, why: str = "closed", busy: Iterable[str] = ()
    ) -> list[dict]:
        """The one-time recordings whose window ended before `now` without being started
        (QiTV was closed; `why` says otherwise, "asleep": QiTV ran): noted missed and taken
        off; what was noted. One with a part recorded (QiTV closed while it recorded, its
        file noted) is taken off, never noted missed; `busy`: job keys the caller still
        handles (left as they are)."""
        missed = []
        kept = []
        busy = set(busy)
        parts = {
            (o.get("title"), o.get("channel"), o.get("start"))
            for o in self._outcomes
            if o.get("path")
        }
        for item in self._items:
            key = f"{item['id']}@{int(float(item.get('start') or 0))}"
            if item.get("kind") == ONCE and window(item)[1] <= now and key not in busy:
                noted = (
                    str(item.get("title") or ""),
                    str((item.get("channel") or {}).get("name") or ""),
                    float(item.get("start") or 0),
                )
                if key not in self._done and noted not in parts:
                    missed.append(item)
                continue
            kept.append(item)
        if len(kept) == len(self._items):
            return []
        self._items = kept
        for item in missed:
            self._note(
                str(item.get("title") or ""),
                item.get("channel") or {},
                float(item.get("start") or 0),
                MISSED,
                why=why,
            )
        self._save()
        return [dict(item) for item in missed]

    def title_of(self, path: str) -> str:
        """The programme a recording's file holds (a scheduled one's), else ""."""
        for outcome in reversed(self._outcomes):
            if outcome.get("path") == path:
                return str(outcome.get("title") or "")
        return ""
