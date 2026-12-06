"""Parental controls (2.8): a PIN, and the channel groups, channels and Library genres it hides.

With a PIN set, groups (a live group, a Library genre) and single channels can be hidden. While
QiTV is locked (always, unless unlocked with the PIN for UNLOCK_S) they are left out of every
list that reads the providers through a browsed catalog (the channel list, the guide, zapping,
the Library, the phone's lists) and of the searches. What they protect never enters the history,
the Recent list or Continue, locked or not.

The config keeps {"version": 1, "salt", "pin" (PBKDF2-SHA256 of the PIN), "hidden": [{"key",
"kind", "section", "provider", "title"}]}; older builds ignore the key. The PIN itself is never
stored or logged.

A playlist's channel has no id of its provider's: its id, and so its key, is its place in the
list, another channel's once the provider adds a line above it. Its rule keeps its address too
("cmd", optional) and hides by that, or by the place and the name together (a list whose links
all changed: a new account in them). An older build reads the key alone and hides by the place
as it always did; the rules it wrote have no address and hide by the place here too, until their
provider's list is read and gives them one (`Parental.visible`).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
from typing import Any, Callable, Iterable, Mapping, Optional

from services.navigation import item_key
from services.provider_ids import id_is_place, provider_of

logger = logging.getLogger(__name__)

VERSION = 1
UNLOCK_S = 3600
ROUNDS = 120_000
SEP = "\x1f"
# "Adult" in an everyday phrase is not: a cartoon block's "… swim", "… education", "young …".
_ADULT = re.compile(
    r"(?<![a-z0-9])(xxx|(?<!young )adults?(?!\s+(?:swim|education|learning))|porn\w*|erotic\w*"
    r"|18\s*\+|\+\s*18)(?![a-z0-9])",
    re.I,
)


def looks_adult(title: str) -> bool:
    """Whether a group's name says it is for adults (XXX, Adult, 18+, +18, …)."""
    return bool(_ADULT.search(str(title or "")))


def group_key(section: str, provider: str, group_id: str) -> str:
    return SEP.join(("group", section, provider, str(group_id)))


def channel_key(section: str, item: dict) -> str:
    return SEP.join(("item", section, provider_of(item) or "", item_key(item)))


def _address(item: dict) -> str:
    """The address a playlist's channel is known by ("" for anything else, and for one without
    an address): its id, and so its `channel_key`, is only its place in the list
    (`provider_ids.id_is_place`)."""
    return str(item.get("cmd") or "").strip() if id_is_place(item) else ""


def _line_key(section: str, provider: str, address: str) -> str:
    return SEP.join(("line", section, provider, address))


def _rule_line(rule: Any) -> Optional[str]:
    """The `_line_key` of a rule that hides a playlist's channel (it keeps the channel's
    address, "cmd"); None for any other rule."""
    if not isinstance(rule, dict) or rule.get("kind") != "item":
        return None
    key, address = rule.get("key"), rule.get("cmd")
    if not isinstance(key, str) or not isinstance(address, str) or not address:
        return None
    parts = key.split(SEP, 3)
    return _line_key(parts[1], parts[2], address) if len(parts) == 4 else None


def _placeless(key: str, address: str) -> str:
    """`key`, a hidden playlist channel's, without its place (another channel of the list has
    that place now and is hidden under it): one of its own for its address, and no channel's
    `channel_key`, so an older build, which hides by the key alone, hides nothing by it."""
    digest = hashlib.sha256(address.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return SEP.join((*key.split(SEP, 3)[:3], f"line:{digest}"))


def _hash(pin: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, ROUNDS).hex()


class Parental:
    """`config` keeps the PIN and the hidden list (`parental`); `clock` measures the unlock,
    which is over by the time of day (`wall`) too: `clock` stands still while the computer
    sleeps, and a time of day set back extends nothing (`clock` still ends it)."""

    def __init__(
        self,
        config: Any,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._clock = clock
        self._wall = wall
        self._unlocked_until = 0.0  # by `clock`
        self._unlocked_until_wall = 0.0  # by `wall`: the same moment as a time of day
        self.version = 0  # changes whenever what is hidden now changes (lists rebuild)
        self._groups: set[str] = set()
        self._items: set[str] = set()  # what is hidden alone, by its `channel_key` ...
        self._lines: set[str] = set()  # ... a playlist's channels by their `_line_key` ...
        self._places: dict[str, set[str]] = {}  # ... and their names, by their `channel_key`
        self._adult = False
        self._adult_seen: dict[tuple[str, str, str], bool] = {}
        # (section, provider, group id) -> the group's name, where the providers' lists are
        # known (the window sets it): the adult rule reads names when it filters.
        self.group_title: Optional[Callable[[str, str, str], str]] = None
        self._load()

    # ---- the stored part --------------------------------------------------------------------

    def _data(self) -> dict:
        data = getattr(self._config, "parental", None)
        if isinstance(data, dict) and data.get("version") == VERSION:
            return data
        return {"version": VERSION, "hidden": []}

    def _load(self) -> None:
        hidden = self._data().get("hidden")
        # A hand-edited file of another shape is left out where it is wrong (2.8).
        rules = [
            h
            for h in (hidden if isinstance(hidden, list) else [])
            if isinstance(h, dict) and isinstance(h.get("key"), str)
        ]
        self._groups = {h["key"] for h in rules if h.get("kind") == "group"}
        self._items, self._lines, self._places = set(), set(), {}
        for h in rules:
            if h.get("kind") != "item":
                continue
            line = _rule_line(h)
            if line is None:
                self._items.add(h["key"])
            else:
                self._lines.add(line)
                self._places.setdefault(h["key"], set()).add(str(h.get("title") or ""))
        self._adult = self._data().get("adult") is True
        self._adult_seen.clear()

    def _save(self, data: dict) -> None:
        self._config.parental = data
        try:
            self._config.save_config()
        except Exception as e:  # the setting stays for this run
            logger.warning("Parental controls could not be saved: %s", type(e).__name__)
        self._load()
        self.version += 1

    # ---- the PIN ----------------------------------------------------------------------------

    def has_pin(self) -> bool:
        return bool(self._data().get("pin"))

    def set_pin(self, pin: str) -> None:
        salt = os.urandom(16)
        data = dict(self._data())
        data.update(salt=salt.hex(), pin=_hash(pin, salt))
        self._unlocked_until = self._unlocked_until_wall = 0.0
        self._save(data)

    def check(self, pin: str) -> bool:
        data = self._data()
        stored, salt = str(data.get("pin") or ""), str(data.get("salt") or "")
        if not stored or not salt:
            return False
        try:
            return hmac.compare_digest(_hash(pin, bytes.fromhex(salt)), stored)
        except ValueError:
            return False

    def clear_pin(self, pin: str) -> bool:
        """The PIN goes (and with it the hiding) when `pin` is right."""
        if not self.check(pin):
            return False
        self._save({"version": VERSION, "hidden": []})
        return True

    # ---- locked or not ----------------------------------------------------------------------

    def locked(self) -> bool:
        return self.has_pin() and self._left() <= 0.0

    def unlock(self, pin: str, seconds: float = UNLOCK_S) -> bool:
        if not self.check(pin):
            return False
        self._unlocked_until = self._clock() + seconds
        self._unlocked_until_wall = self._wall() + seconds
        self.version += 1
        return True

    def lock(self) -> None:
        if self._unlocked_until or self._unlocked_until_wall:
            self._unlocked_until = self._unlocked_until_wall = 0.0
            self.version += 1

    def unlocked_for(self) -> float:
        """Seconds until the unlock runs out (0: locked, or no PIN)."""
        if not self.has_pin():
            return 0.0
        return max(0.0, self._left())

    def _left(self) -> float:
        """What is left of the unlock by the nearer of its two ends: the measured one, and the
        time of day it was due at (a sleep is not measured: the lid closed for hours)."""
        return min(self._unlocked_until - self._clock(), self._unlocked_until_wall - self._wall())

    def active(self) -> bool:
        """Whether lists leave anything out now (a PIN, something hidden, locked)."""
        return self._hides_anything() and self.locked()

    def _hides_anything(self) -> bool:
        hidden = self._groups or self._items or self._lines or self._adult
        return bool(hidden) and self.has_pin()

    def state_version(self) -> int:
        """`version`, plus the lock running out by itself (lists rebuild then too)."""
        return self.version * 2 + (1 if self.active() else 0)

    # ---- what is hidden ---------------------------------------------------------------------

    def hidden(self) -> list[dict]:
        return [dict(h) for h in self._data().get("hidden") or [] if isinstance(h, dict)]

    def _add(self, entry: dict) -> bool:
        if not self.has_pin():
            return False
        data = dict(self._data())
        line = _rule_line(entry)
        hidden = []
        for h in data.get("hidden") or []:
            theirs = _rule_line(h)
            if line is None or theirs is None:
                if h.get("key") == entry["key"]:
                    continue  # the rule it replaces
            elif theirs == line:
                continue  # the same playlist channel, hidden when it had another place
            elif h["key"] == entry["key"]:
                # Another channel, hidden when it had this place: both stay hidden, each
                # under a key of its own (Settings lists and shows them again by their keys).
                h = {**h, "key": _placeless(h["key"], h["cmd"])}
            hidden.append(h)
        data["hidden"] = hidden + [entry]
        self._save(data)
        return True

    def hide_group(self, section: str, provider: str, group_id: str, title: str = "") -> bool:
        key = group_key(section, provider, group_id)
        entry = {"key": key, "kind": "group", "section": section, "provider": provider}
        return self._add({**entry, "title": title or str(group_id)})

    def hide_item(self, section: str, item: dict) -> bool:
        entry = {"key": channel_key(section, item), "kind": "item", "section": section}
        entry["provider"] = provider_of(item) or ""
        entry["title"] = str(item.get("name") or "")
        address = _address(item)
        if address:
            # A playlist's channel: hidden by its address. Its key is its place in the list:
            # what an older build hides by, and all it reads.
            entry["cmd"] = address
        return self._add(entry)

    def show_again(self, key: str) -> bool:
        """`key` shows again; only while unlocked (with the PIN), so it can't be undone
        without it."""
        if self.locked():
            return False
        data = dict(self._data())
        data["hidden"] = [h for h in data.get("hidden") or [] if h.get("key") != key]
        self._save(data)
        return True

    def rename_providers(self, renames: Any) -> bool:
        """What is hidden at a renamed provider stays hidden under its new name
        (`services.provider_rename.Renames`): each rule's key and provider move, in the
        format they always had. The config is saved by the caller; True when it changed."""
        data = self._data()
        hidden = data.get("hidden")
        if not isinstance(hidden, list):
            return False
        moved, changed = [], False
        for rule in hidden:
            renamed = _renamed_rule(rule, renames)
            changed |= renamed is not rule
            moved.append(renamed)
        if not changed:
            return False
        self._config.parental = {**data, "hidden": moved}
        self._load()
        self.version += 1
        return True

    def adult_rule(self) -> bool:
        return self._adult

    def set_adult_rule(self, on: bool) -> bool:
        """Groups whose names look adult hidden, the ones a provider adds later too. Turning
        it on needs a PIN; turning it off, the PIN too (unlocked)."""
        if not self.has_pin() or (not on and self.locked()):
            return False
        data = dict(self._data())
        data["adult"] = bool(on)
        self._save(data)
        return True

    def _adult_group(self, section: str, provider: str, group_id: str, title: str = "") -> bool:
        if not self._adult:
            return False
        if title:
            return looks_adult(title)
        key = (section, provider, group_id)
        seen = self._adult_seen.get(key)
        if seen is None:
            resolve = self.group_title
            name = resolve(section, provider, group_id) if resolve is not None else ""
            if not name:
                return False  # not listed yet: decided once its list is known
            seen = self._adult_seen[key] = looks_adult(name)
        return seen

    def in_adult_group(self, section: str, item: dict) -> bool:
        """Whether `item` is listed in a group whose name looks adult, whatever the PIN, the
        lock and the adult rule say (2.8: such titles are never sent to TMDB). A group whose
        name isn't known yet is asked again later."""
        resolve = self.group_title
        if resolve is None:
            return False
        provider = provider_of(item) or ""
        for field in ("tv_genre_id", "category_id"):
            group = item.get(field)
            if group in (None, ""):
                continue
            key = (section, provider, str(group))
            seen = self._adult_seen.get(key)  # the adult rule's own memo of names
            if seen is None:
                name = resolve(section, provider, str(group))
                if not name:
                    continue
                seen = self._adult_seen[key] = looks_adult(name)
            if seen:
                return True
        return False

    def hides_group(self, section: str, provider: str, group_id: str, title: str = "") -> bool:
        if not self.active():
            return False
        if group_key(section, provider, group_id) in self._groups:
            return True
        return self._adult_group(section, provider, str(group_id), title)

    def protects(self, section: str, item: dict) -> bool:
        """Whether `item` is hidden (in a hidden group, or alone), locked or not."""
        if not self._hides_anything():
            return False
        return self._protector(section)(item)

    def _protector(
        self, section: str, found: Optional[dict[str, str]] = None
    ) -> Callable[[dict], bool]:
        """`protects` for many items of `section` (2.8.2: All providers froze 22 s over a
        million channels): the rules are read once, each group's answer once, and a channel's
        own key only when channels are hidden one by one. `found` takes, for `visible`, the
        rules without an address that hid a playlist's channel: key -> that channel's address."""
        alone = bool(self._items or self._lines)
        items, lines, places = self._items, self._lines, self._places
        groups: dict[tuple[str, str], bool] = {}

        def group_hidden(provider: str, group: str) -> bool:
            answer = groups.get((provider, group))
            if answer is None:
                answer = group_key(section, provider, group) in self._groups or self._adult_group(
                    section, provider, group
                )
                groups[(provider, group)] = answer
            return answer

        def hidden(item: dict) -> bool:
            provider = provider_of(item) or ""
            if alone:
                key = SEP.join(("item", section, provider, item_key(item)))  # its channel_key
                if key in items:
                    if found is not None and key not in found and (address := _address(item)):
                        found[key] = address
                    return True
                # A playlist's channel: by its address, or by its place and its name.
                if (
                    lines
                    and (address := _address(item))
                    and (
                        _line_key(section, provider, address) in lines
                        or str(item.get("name") or "") in places.get(key, ())
                    )
                ):
                    return True
            for field in ("tv_genre_id", "category_id"):
                group = item.get(field)
                if group not in (None, "") and group_hidden(provider, str(group)):
                    return True
            return False

        return hidden

    def protects_play(self, section: str, item: dict, context: Optional[dict]) -> bool:
        """`protects`, and for an episode its series too (an episode has no genre of its own)."""
        if self.protects(section, item):
            return True
        series = (context or {}).get("series") if section == "series" else None
        return isinstance(series, dict) and self.protects("series", series)

    def hides_item(self, section: str, item: dict) -> bool:
        return self.active() and self.protects(section, item)

    def hides_recording(self, channel: str) -> bool:
        """Whether a recording of the channel named `channel` is hidden now: a recording knows
        its channel by name only, so a hidden channel's name hides its recordings."""
        if not self.active() or not channel:
            return False
        name = channel.casefold()
        return any(
            h.get("kind") == "item" and str(h.get("title") or "").casefold() == name
            for h in self._data().get("hidden") or []
            if isinstance(h, dict)
        )

    def visible(self, section: str, items: Iterable[dict], *, listed: bool = False) -> list[dict]:
        """`items` without what is hidden now (the list as it is when nothing is). `listed`:
        they are a provider's list as it is now, not copies kept elsewhere (the history's,
        whose places may be other channels' by now): a rule without an address that hides a
        playlist's channel in it keeps that channel's address from now on (`_carry_over`)."""
        items = list(items)
        if not self.active():
            return items
        found: Optional[dict[str, str]] = {} if listed and self._items else None
        hidden = self._protector(section, found)
        shown = [item for item in items if not hidden(item)]
        if found:
            self._carry_over(found)
        return shown

    def _carry_over(self, found: Mapping[str, str]) -> None:
        """A rule an older build wrote for a playlist's channel knows it by its place alone.
        `found`: such rules' keys -> the address of the channel each hides in its provider's
        list as it is now. They keep it: that channel stays the hidden one when the list
        changes. (A rule whose list changed before this hides the channel that has its place
        now, as it did in the older build; the one it was made for is not known.)"""

        def carried(rule: Any) -> Any:
            key = rule.get("key") if isinstance(rule, dict) else None
            if not isinstance(key, str) or key not in found or rule.get("kind") != "item":
                return rule
            return rule if _rule_line(rule) is not None else {**rule, "cmd": found[key]}

        data = dict(self._data())
        data["hidden"] = [carried(rule) for rule in data.get("hidden") or []]
        self._save(data)


def _renamed_rule(rule: Any, renames: Any) -> Any:
    """A hidden rule with its provider renamed (the same object when it is not one of them):
    the provider is the key's third field (`group_key`, `channel_key`) and its "provider"."""
    if not isinstance(rule, dict) or not isinstance(rule.get("key"), str):
        return rule
    parts = rule["key"].split(SEP, 3)
    renamed = dict(rule)
    if len(parts) == 4 and parts[2] in renames.names:
        parts[2] = renames.names[parts[2]]
        renamed["key"] = SEP.join(parts)
    if rule.get("provider") in renames.names:
        renamed["provider"] = renames.names[rule["provider"]]
    return renamed if renamed != rule else rule


_installed: list[Parental] = []


def install(guard: "Parental | None") -> None:
    """The window's parental controls, for what reads the providers' lists outside a browsed
    catalog (the searches): None takes them away (tests, a closing window)."""
    _installed[:] = [guard] if guard is not None else []


def installed() -> "Parental | None":
    return _installed[0] if _installed else None


def visible_hits(hits: Iterable[Any], section: str = "") -> list[Any]:
    """Search hits (`.item`, and `.section` unless `section` names theirs: the channel
    finder's are all "live") without what parental controls hide now."""
    hits = list(hits)
    guard = installed()
    if guard is None or not guard.active():
        return hits
    return [hit for hit in hits if not guard.hides_item(section or hit.section, hit.item)]


def adult_groups(groups: Iterable[Any]) -> list[Any]:
    """The groups whose names look adult (offered for hiding when the PIN is first set)."""
    return [g for g in groups if not getattr(g, "header", False) and looks_adult(g.title)]
