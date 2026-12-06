"""Layered navigation for the drawer: Source → Section → Group → Item → Season → Episode.

The sources column ends with three action rows, Settings, Add provider and Open file: rows to
choose, not providers or layers to open (the drawer hands them to the shell, as it does the
Library's sections).

Network streams (plan 4: the links opened with Open Link that played, `set_links`) sits after
the providers once there is one, a source of its own layer: it is no provider, so nothing that
counts providers sees it (All providers comes with two providers, as before), and opening it
chooses none. Its rows are its links (LinkRow), played when chosen, never opened.

In "All providers" each provider's groups follow a heading row with its name; a provider with
no groups there yet has a notice row under its heading instead ("Loading…" while it sets up or
its list comes, or why its setup failed). One provider's setup ending there is new content, not
a change of source: the path stays where it is.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
import itertools
import logging
import operator
from typing import Any, Callable, Optional, cast

from PySide6.QtCore import QObject, Signal

from services import favorites
from services.catalog import ALL_GROUP_ID, PROVIDER_LOADING_MESSAGE, shown_label
from services.failure_reasons import shown_message
from services.i18n import N_, tr, translate
from services.provider_ids import (
    ALL_PROVIDERS,
    ALL_PROVIDERS_TITLE,
    NETWORK_PROVIDER,
    NETWORK_TITLE,
    id_is_place,
    mixed_group_id,
    provider_of,
    split_group_id,
    with_provider,
)
from services.zapping import ZapContext

logger = logging.getLogger(__name__)

# Shown with translate() (section_title); the keys are what code compares.
SECTION_TITLES = {"live": N_("Live TV"), "movies": N_("Movies"), "series": N_("Series")}
LIBRARY_SECTIONS = frozenset({"movies", "series"})  # chosen in the drawer, shown by the Library
SETTINGS_ROW = "settings"
ADD_PROVIDER_ROW = "add_provider"
FREE_CHANNELS_ROW = "free_channels"  # iptv-org's free lists: their countries in Settings
FREE_RADIO_ROW = "free_radio"  # 2.13: radio-browser.info's lists, likewise
OPEN_FILE_ROW = "open_file"  # File → Open File… without the menu bar (fullscreen hides it)
OPEN_LINK_ROW = "open_link"  # plan 4: File → Open Link…, likewise
OPEN_FOLDER_ROW = "open_folder"  # Plan 4: File → Open Folder…, likewise
RECORDINGS_ROW = "recordings"  # 2.9.7: the Library's Recordings page (View → Recordings)
FAVORITES_GROUP = "@favorites"
RECENT_GROUP = "@recent"
OTHER_FAVORITES_ROW = "@favorites:others"  # ★ Favorites' label over the other providers' stars
# i18n: a small label in ★ Favorites over the stars at the providers other than the one shown
OTHER_PROVIDERS_TEXT = N_("Other providers")
_RECENT_LIMIT = 20
_MEMO_LIMIT = 64  # memoized child lists kept (least recently used are dropped)
LAZY_ROWS = 2000  # a list of items this long gets its nodes made on demand (see NodeSeq)
LOADING_NOTICE = N_("Loading…")  # under a provider's heading in "All providers" while it loads
_UNREADABLE = ("header", "notice")  # rows that only label: never opened or played
LINKS_LAYER = "links"  # plan 4: Network streams among the sources (keyed NETWORK_PROVIDER)
LINK_LAYER = "link"  # one of its links (a LinkRow), keyed by its id


@dataclass(frozen=True)
class NavNode:
    layer: str
    key: str
    title: str
    payload: Any = None
    count: Optional[int] = None

    def _identity(self) -> tuple:
        # Payload dicts are unhashable: identity is layer + key, and for a channel or title
        # its provider (the same id at two providers is two rows in a mixed list).
        return (
            self.layer,
            self.key,
            provider_of(self.payload) if isinstance(self.payload, dict) else "",
        )

    def __hash__(self):
        return hash(self._identity())

    def __eq__(self, other):
        return isinstance(other, NavNode) and self._identity() == other._identity()


@dataclass(frozen=True)
class LinkRow:
    """A link of Network streams as its row shows it: plain data, compared by value (a row
    that says something new is shown anew)."""

    id: str
    name: str
    kind: str  # LIVE or FILM (services.network_streams)
    failed: str = ""  # why it did not play last time (English: shown with translate())
    stopped_ms: Optional[int] = None  # a film's resume point (None: from its start)


# The drawer paints their icons (a gear, a plus, a file, a folder, a record dot; Open a link has
# none); action_rows() has their titles shown.
ACTION_ROWS = (
    NavNode("action", SETTINGS_ROW, N_("Settings")),
    NavNode("action", ADD_PROVIDER_ROW, N_("Add provider")),  # i18n: a row of the channel list
    NavNode("action", FREE_CHANNELS_ROW, N_("Free channels…")),  # i18n: a row; opens a list
    # i18n: a row of the channel list (2.13); opens a list of free internet radio lists
    NavNode("action", FREE_RADIO_ROW, N_("Free radio…")),
    NavNode("action", OPEN_FILE_ROW, N_("Open file")),  # i18n: a row of the channel list (verb)
    # i18n: a row of the channel list (plan 4): play one stream's link, as File → Open Link…
    NavNode("action", OPEN_LINK_ROW, N_("Open a link")),
    # i18n: a row of the channel list (Plan 4): choose a folder to play, as File → Open Folder…
    NavNode("action", OPEN_FOLDER_ROW, N_("Open a folder")),
    # i18n: a row of the channel list (2.9.7): what is recorded, recording and scheduled
    NavNode("action", RECORDINGS_ROW, N_("Recordings")),
)


def action_rows() -> list[NavNode]:
    """The sources column's action rows, their titles in the active language."""
    return [NavNode(n.layer, n.key, translate(n.title)) for n in ACTION_ROWS]


def section_title(section: str) -> str:
    """A section's name as shown: "Live TV", "Movies", "Series" (else its key, capitalised)."""
    title = SECTION_TITLES.get(section)
    return translate(title) if title is not None else section.title()


def item_key(item: dict) -> str:
    """The drawer key of a channel, title, series or season: its id, else cmd, else name."""
    return str(item.get("id", item.get("cmd", item.get("name", ""))))


_item_key = item_key  # the earlier private name


def episode_key(item: dict) -> str:
    """The drawer key of an episode: id, season and episode number.

    STB episodes copy the series dict, so their id and name belong to the series.
    """
    return ":".join(
        str(v)
        for v in (
            item.get("id", ""),
            item.get("season_id") or item.get("season") or "",
            item.get("series") or item.get("episode_num") or item.get("number") or "",
        )
    )


def item_title(item: dict, *, episode: bool = False) -> str:
    """How the drawer names a channel, title or season (an episode by its own name); the
    names the loaders make up ("Season 2") in the active language."""
    title = (item.get("ename") if episode else None) or item.get("name") or item.get("title")
    if not title:
        return tr("Untitled")  # i18n: a channel or film without a name
    return shown_label(str(title))


def recent_channel(entry: dict) -> Optional[tuple[str, str]]:
    """The channel a watch-history entry puts in ⟲ Recent: (its provider, its drawer key);
    None for a film, an episode or an entry without a provider."""
    provider = entry.get("provider_name")
    if entry.get("item_type") != "channel" or not provider or not isinstance(provider, str):
        return None
    item = entry.get("item_data")
    return provider, item_key(item if isinstance(item, dict) else {})


def _item_node(item: dict, layer: str = "item") -> NavNode:
    episode = layer == "episode"
    key = episode_key(item) if episode else item_key(item)
    return NavNode(layer, key, item_title(item, episode=episode), item)


_TOKENS = itertools.count(1)  # NodeSeq's and MemoList's: a token names one list


class MemoList(list):
    """A memoized child list as `NavigationModel.children` hands it out (a copy of the memo's):
    `token` names the memo entry, so lists with equal tokens hold the same nodes and a refresh
    tells them apart without comparing rows, as a NodeSeq's token does."""

    def __init__(self, values, token: int) -> None:
        super().__init__(values)
        self.token = token


class NodeSeq(Sequence):
    """The item nodes of a long list (one provider's 57,000 channels, or all four's 200,000),
    made when a row is asked for: the drawer shows a screenful at a time, and making every
    node up front cost seconds. It reads like a list of NavNodes and is not changed once made.

    `items` are the dicts behind the rows (the models take them as they are).
    """

    def __init__(self, items: list[dict]):
        self.items = items
        self.token = next(_TOKENS)  # tells one list from another without comparing rows
        self._made: dict[int, NavNode] = {}
        self._rows: dict[NavNode, int] = {}  # the nodes made so far -> their rows
        self._absent: set[NavNode] = set()  # nodes looked for here and not found
        self._digits: Optional[int] = None
        self._numbered: Optional[bool] = None
        self._identity: Optional[ZapContext] = None  # index_of_item's, made once
        # The rows of nodes from older lists found so far (by the node's id: it is kept).
        self._found: dict[int, tuple[NavNode, int]] = {}

    def __len__(self) -> int:
        return len(self.items)

    def __getitem__(self, row):
        if isinstance(row, slice):
            return [self[i] for i in range(*row.indices(len(self.items)))]
        if row < 0:
            row += len(self.items)
        node = self._made.get(row)
        if node is None:
            if not 0 <= row < len(self.items):
                raise IndexError(row)
            node = self._made[row] = _item_node(self.items[row])
            self._rows[node] = row
        return node

    def __iter__(self):
        for row, item in enumerate(self.items):
            yield self._made.get(row) or _item_node(item)

    def row_of(self, node: NavNode) -> Optional[int]:
        """The row holding `node` (any node of the same item), None if it is not listed.

        A node from an older list is the row its id names while that row is the same channel
        (as the ▶ tells them: its address first), else the row at its address: an M3U id is a
        list position, another channel's in a changed list, and two rows (two names of one
        stream) can share an address, so neither alone is the row it was."""
        row = self._rows.get(node)
        payload = node.payload if isinstance(node.payload, dict) else None
        if node.layer != "item" or (row is not None and self._made.get(row) is node):
            return row  # one of this list's own nodes
        found = self._found.get(id(node))
        if found is not None and found[0] is node:
            return found[1]
        if row is None and node in self._absent:
            return None
        if payload is None:
            if row is None:
                row = self._keyed(node.key, "")
            if row is None:
                self._absent.add(node)
                return None
            return self._rows.setdefault(self[row], row)
        if row is not None and not ZapContext.same(self.items[row], payload):
            row = None  # a node of this list with its id: another channel's now
        at = self.index_of_item(payload)
        if row is None:
            if at >= 0 and item_key(self.items[at]) == node.key:
                row = at  # its id and its address agree: the row it was
            else:
                keyed = self._keyed(node.key, provider_of(payload))
                same = keyed is not None and ZapContext.same(self.items[keyed], payload)
                row = keyed if same or at < 0 else at
        if row is None:
            self._absent.add(node)
            return None
        self._found[id(node)] = (node, row)  # (the node is kept: its id names no other)
        return row

    def _keyed(self, key: str, provider: str) -> Optional[int]:
        """The first row with that id (and provider), else None."""
        for at, item in enumerate(self.items):
            if item_key(item) == key and provider_of(item) == provider:
                return at
        return None

    def index_of_item(self, item: dict) -> int:
        """The first row that is `item` as the ▶ tells channels (`ZapContext.same`: the address
        first, M3U ids being list positions), -1 when none is; an index made once per list."""
        if self._identity is None:
            self._identity = ZapContext(channels=self.items)
        return self._identity.index_of(item)

    def find_focus(self, wanted: "str | tuple[str, str]") -> Optional[NavNode]:
        """The first row an id, or a (provider, id) pair, names (without making every node)."""
        provider, key = wanted if isinstance(wanted, tuple) else ("", wanted)
        for row, item in enumerate(self.items):
            if item_key(item) == key and (not provider or provider_of(item) == provider):
                return cast(NavNode, self[row])
        return None

    def numbered(self) -> bool:
        """Whether any channel has a number (else the position stands in for it)."""
        if self._numbered is None:
            self._numbered = any(_number(item) for item in self.items)
        return self._numbered

    def number_digits(self) -> int:
        """The most digits any channel's number has."""
        if self._digits is None:
            numbers = {item.get("number") for item in self.items}
            self._digits = max((len(text) for text in map(_text, numbers) if text), default=0)
        return self._digits

    def same_rows(self, other: "NodeSeq") -> bool:
        """Whether `other` lists the very same item dicts in the same order (a catalog event
        that changed nothing in this list; a refreshed catalog brings new dicts)."""
        mine, theirs = self.items, other.items
        return mine is theirs or (len(mine) == len(theirs) and all(map(operator.is_, mine, theirs)))


def _same_long_list(old: Any, new: Any) -> bool:
    """Whether two lists of nodes are long lists of the very same items (NodeSeq.same_rows)."""
    return isinstance(old, NodeSeq) and isinstance(new, NodeSeq) and old.same_rows(new)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _number(item: dict) -> str:
    return _text(item.get("number"))


def payloads(nodes: Sequence) -> list[dict]:
    """The dicts behind a column's nodes (the channels of a group)."""
    if isinstance(nodes, NodeSeq):
        return list(nodes.items)
    return [n.payload for n in nodes if isinstance(n.payload, dict)]


def _live_items_of(catalog) -> list[dict]:
    """Every live channel a provider's catalog holds now, once (its All, else its groups)."""
    every = catalog.items("live", ALL_GROUP_ID)
    if every is not None:
        return list(every)
    seen, result = set(), []
    for group in catalog.groups("live"):
        for item in catalog.items("live", group.id) or []:
            if item_key(item) not in seen:
                seen.add(item_key(item))
                result.append(item)
    return result


def _item_nodes(items: list[dict]) -> "Sequence[NavNode]":
    """Nodes for a group's items: a long list makes them on demand."""
    if len(items) >= LAZY_ROWS:
        return NodeSeq(items)
    return [_item_node(i) for i in items]


class NavModel(QObject):
    changed = Signal()
    # A message for the shell to toast, e.g. that a saved catalog is shown because its
    # refresh failed.
    notice = Signal(str)
    # A source opened here started a provider setup (the shell shows that it loads).
    providerRequested = Signal(str)

    def __init__(self, catalog, config, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.catalog = catalog
        self.config = config
        self._path: list[NavNode] = []
        self._pending: set[tuple] = set()
        self._errors: dict[tuple, str] = {}
        self._provider_errors: dict[str, str] = {}  # providers whose last setup failed
        self._requested_sections: set[str] = set()  # asked for, neither ready nor failed yet
        self._ready_sections: set[str] = set()
        # All providers: sections a provider refused while it set up (asked again when it is
        # ready), the others' groups staying listed meanwhile.
        self._refused_sections: set[str] = set()
        self._pending_group: Optional[tuple[str, str]] = None
        self._revealed: Optional[dict] = None  # the row the list opened on (see reveal)
        self._links: Callable[[], Sequence[LinkRow]] = lambda: ()  # Network streams' (set_links)
        # Whose stream a link of ⟲ Recent is now (set_link_owner; None: no link).
        self._link_owner: Callable[[dict], Optional[str]] = lambda item: None
        # children() results, keyed by parent and stamped with what they depend on.
        self._memo: OrderedDict[tuple, tuple[tuple, Any, int]] = OrderedDict()  # deps, list, token
        self._events = 0  # bumped by every catalog event handled here, and by retry()
        catalog.sectionReady.connect(self._on_section_ready)
        catalog.groupReady.connect(self._on_group_ready)
        catalog.seasonsReady.connect(self._on_seasons_ready)
        catalog.episodesReady.connect(self._on_episodes_ready)
        catalog.sectionFailed.connect(self._on_section_failed)
        catalog.groupFailed.connect(self._on_group_failed)
        catalog.seasonsFailed.connect(self._on_seasons_failed)
        catalog.episodesFailed.connect(self._on_episodes_failed)
        catalog.providerReady.connect(self._on_provider_ready)
        catalog.providerFailed.connect(self._on_provider_failed)

    @property
    def path(self) -> list[NavNode]:
        return list(self._path)

    # --- structure ---------------------------------------------------------------------
    def _source(self) -> NavNode:
        name = self.catalog.current_provider_name()
        title = translate(ALL_PROVIDERS_TITLE) if name == ALL_PROVIDERS else name
        return NavNode("source", name, title, name)

    def set_links(self, rows: Callable[[], Sequence[LinkRow]]) -> None:
        """`rows()`: Network streams' links as their rows, newest opened first (asked each
        time the list is made: there are few)."""
        self._links = rows

    def set_link_owner(self, whose: Callable[[dict], Optional[str]]) -> None:
        """`whose(item)`: whose stream the link `item` is now (the configured account its
        address names, else Network streams'; None for an item that is no link). ⟲ Recent
        lists each link once, stamped so, whatever it was kept under."""
        self._link_owner = whose
        self._memo.pop(("@recent",), None)

    def links_changed(self) -> None:
        """Network streams' links changed (read, kept, renamed, failed): the list follows.
        Emptied while its links show, the list goes back to the provider's sources."""
        if self._path and self._path[0].layer == LINKS_LAYER and not self._links():
            self._path = [self._source()]
        self.changed.emit()

    def _links_source(self) -> Optional[NavNode]:
        """Network streams' row among the sources, its count the links'; None without any."""
        count = len(self._links())
        if not count:
            return None
        title = translate(NETWORK_TITLE)
        return NavNode(LINKS_LAYER, NETWORK_PROVIDER, title, NETWORK_PROVIDER, count)

    def _link_nodes(self) -> list[NavNode]:
        return [NavNode(LINK_LAYER, r.id, item_title({"name": r.name}), r) for r in self._links()]

    def all_mode(self) -> bool:
        """Whether the channel list shows every provider (the "All providers" source)."""
        return bool(self.catalog.current_provider_name() == ALL_PROVIDERS)

    def section_of(self, node: Optional[NavNode] = None) -> Optional[str]:
        chain = self._path if node is None else self._path + [node]
        for entry in chain:
            if entry.layer == "section":
                return entry.key
        return None

    def children(  # type: ignore[override]  # signature fixed by the drawer interface
        self, parent: Optional[NavNode]
    ) -> Optional[list[NavNode]]:
        if parent is None:
            names = self.catalog.provider_names()
            sources = [NavNode("source", n, n, n) for n in names]
            if len(names) >= 2:  # one provider has nothing to mix
                title = translate(ALL_PROVIDERS_TITLE)
                sources.insert(0, NavNode("source", ALL_PROVIDERS, title, ALL_PROVIDERS))
            links = self._links_source()  # never a provider: it is not in the count above
            return sources + ([links] if links is not None else []) + action_rows()
        if parent.layer == LINKS_LAYER:
            return self._link_nodes()
        if parent.layer == LINK_LAYER:
            return []
        if parent.layer == "source":
            sections = self.catalog.sections()
            if parent.key == self.catalog.current_provider_name() and self._without_live():
                sections = [s for s in sections if s != "live"]  # films and series only
            return [NavNode("section", s, section_title(s), s) for s in sections]
        section = self.section_of(parent)
        state = (self._data_version(), self._events)
        if parent.layer == "section":
            pinned = self._pinned_deps() if parent.key == "live" else ()
            return self._cached(
                ("section", parent.key), state + pinned, lambda: self._section_children(parent)
            )
        if parent.layer == "group":
            if parent.key == FAVORITES_GROUP:
                own, others = self._favorite_parts()
                nodes = [_item_node(i) for i in own]
                if others:  # the shown provider's stars first, then the others' (labelled)
                    label = translate(OTHER_PROVIDERS_TEXT)
                    nodes.append(NavNode("header", OTHER_FAVORITES_ROW, label))
                    nodes += [_item_node(i) for i in others]
                return nodes
            if parent.key == RECENT_GROUP:
                return [_item_node(i) for i in self._recent_items()]
            return self._cached(
                ("group", section, parent.key), state, lambda: self._group_items(parent)
            )
        series = next((n for n in reversed(self._path) if n.layer == "item"), None)
        key = (parent.layer, section, series.key if series else None, parent.key)
        return self._cached(key, state, lambda: self._series_children(parent))

    def _section_children(self, parent: NavNode) -> list[NavNode]:
        if ("section", parent.key) in self._errors:
            return []
        pinned = self._pinned_groups() if parent.key == "live" else []
        groups: list[NavNode] = []
        listed = self.catalog.groups(parent.key)
        for at, g in enumerate(listed):
            if not g.header:
                groups.append(NavNode("group", g.id, shown_label(g.title), g, g.count))
                continue
            heading = NavNode("header", g.id, g.title, g)  # a provider's heading
            if at + 1 == len(listed) or listed[at + 1].header:  # none of its groups yet
                notice = self._provider_notice(g.provider, parent.key)
                if notice:
                    groups += [heading, NavNode("notice", f"{g.id}notice", notice, g)]
                continue  # loaded without any (films only): no heading over nothing
            groups.append(heading)
        return pinned + groups

    def _without_live(self) -> bool:
        """Whether the shown provider has films or series but its live list, loaded, holds no
        channel: its sources skip "Live TV" (one provider's, not "All providers")."""
        sections = self.catalog.sections()
        if "live" not in sections or len(sections) < 2 or self.all_mode():
            return False
        has_content = getattr(self.catalog, "has_content", None)
        if has_content is None or not has_content("live") or self.catalog.is_loading():
            return False
        return not any(not g.header for g in self.catalog.groups("live"))

    def _provider_notice(self, name: str, section: str) -> str:
        """All providers: the row under the heading of a provider without groups: why its
        setup (or its list) failed, "Loading…" while its list is not loaded, else none."""
        error = self._provider_errors.get(name)
        section_error = getattr(self.catalog, "section_error", None)
        if not error and section_error is not None:
            error = section_error(name, section)
        if error:
            return shown_message(error)  # kept English by the catalog
        loaded = getattr(self.catalog, "provider_loaded", None)
        if loaded is None or loaded(name, section):
            return ""
        return translate(LOADING_NOTICE)

    def _series_children(self, parent: NavNode) -> Optional[list[NavNode]]:
        if parent.layer == "item" and self.section_of(parent) == "series":
            seasons = self.catalog.seasons(parent.payload)
            if seasons is None:
                sid = item_key(parent.payload)
                return self._load(
                    ("seasons", sid), lambda: self.catalog.request_seasons(parent.payload)
                )
            return [_item_node(s, "season") for s in seasons]
        if parent.layer == "season":
            series = next((n for n in reversed(self._path) if n.layer == "item"), None)
            if series is None:
                return []
            episodes = self.catalog.episodes(series.payload, parent.payload)
            if episodes is None:
                key = ("episodes", item_key(series.payload), item_key(parent.payload))
                return self._load(
                    key, lambda: self.catalog.request_episodes(series.payload, parent.payload)
                )
            return [_item_node(e, "episode") for e in episodes]
        return []

    def _group_items(self, group: NavNode) -> Optional[list[NavNode]]:
        section = self.section_of(group) or "live"
        items = self.catalog.items(section, group.key)
        if items is None:
            key = self._node_key(group)
            if key and key[0] == "section" and section in self._ready_sections:
                return []  # the section loaded and still has no such group items
            if key and key[0] == "group":
                return self._load(key, lambda: self.catalog.request_group(section, group.key))
            return self._load(("section", section), lambda: self.catalog.request_section(section))
        return cast(list[NavNode], _item_nodes(items))  # (read like the list of its nodes)

    # --- memoization -------------------------------------------------------------------
    def _data_version(self) -> object:
        """The catalog's content version, or this model's event count when it has none."""
        version = getattr(self.catalog, "content_version", None)
        return version() if callable(version) else self._events

    def _favorites_fingerprint(self) -> tuple:
        return favorites.fingerprint(self.config)

    def _history_fingerprint(self) -> tuple:
        history = self.config.watch_history or []
        return (len(history), repr(history[0]) if history else None)

    def _pinned_deps(self) -> tuple:
        return (
            self._favorites_fingerprint(),
            self._history_fingerprint(),
            self.catalog.current_provider_name(),
            self._others_deps(),
        )

    def _cached(
        self, key: tuple, deps: tuple, compute: Callable[[], Optional[list]]
    ) -> Optional[list]:
        """compute() once per key while deps stay equal; None (still loading) is not kept.
        A list comes as a MemoList whose token stays while the memo entry does."""
        entry = self._memo.get(key)
        if entry is not None and entry[0] == deps:
            self._memo.move_to_end(key)
            return cast(
                list,
                entry[1] if isinstance(entry[1], NodeSeq) else MemoList(entry[1], entry[2]),
            )
        value = compute()
        if value is None:
            self._memo.pop(key, None)
            return None
        if entry is not None and _same_long_list(entry[1], value):
            # Nothing in the long list changed (another list's event): the same list again,
            # which the channel list neither lays out nor scrolls anew.
            value = cast(list, entry[1])  # (a NodeSeq, read like the list of its nodes)
        token = value.token if isinstance(value, NodeSeq) else next(_TOKENS)
        self._memo[key] = (deps, value, token)
        self._memo.move_to_end(key)
        while len(self._memo) > _MEMO_LIMIT:
            self._memo.popitem(last=False)
        return value if isinstance(value, NodeSeq) else MemoList(value, token)

    def _load(self, key: tuple, request) -> Optional[list[NavNode]]:
        if key in self._errors:
            return []
        if key not in self._pending:
            self._pending.add(key)
            request()
        return None

    def _node_key(self, node: NavNode) -> Optional[tuple]:
        if node.layer == "section":
            return ("section", node.key)
        if node.layer == "group":
            section = self.section_of(node) or "live"
            if self._group_is_fetched_alone(node.key):
                return ("group", section, node.key)
            return ("section", section)
        if node.layer == "item":
            return ("seasons", node.key)
        if node.layer == "season":
            series = next((n for n in reversed(self._path) if n.layer == "item"), None)
            return ("episodes", series.key, node.key) if series else None
        return None

    def _group_is_fetched_alone(self, group_id: str) -> bool:
        """Whether a group's items are fetched on their own (an STB provider's), not with
        the whole section; in "All providers" the group's id names its provider."""
        if self.catalog.provider_type() != "ALL":
            return bool(self.catalog.provider_type() == "STB")
        name, own_id = split_group_id(group_id)
        if not name or not own_id:
            return False  # the mixed All, or a provider's heading: the sections as a whole
        try:
            return bool(self.catalog.provider_entry(name).get("type") == "STB")
        except KeyError:
            return False

    def load_error(self, node: NavNode) -> Optional[str]:
        """Why `node`'s children failed to load; None while they may still come."""
        key = self._node_key(node)
        message = self._errors.get(key) if key else None
        return None if message == PROVIDER_LOADING_MESSAGE else message

    def is_loading(self, node: NavNode) -> bool:
        """True while `node`'s children are on their way, or while a provider sets up (never
        Network streams': its links are known)."""
        if node.layer in (LINKS_LAYER, LINK_LAYER):
            return False
        # In "All providers" one provider's setup must not hold the others' lists back: a
        # section is loading until some provider has answered for it.
        if not self.all_mode() and self.catalog.is_loading():
            return True
        key = self._node_key(node)
        if key is None:
            return False
        if key[0] == "section" and key[1] in self._requested_sections:
            return True
        return key in self._pending or self._errors.get(key) == PROVIDER_LOADING_MESSAGE

    def provider_error(self, node: NavNode) -> Optional[str]:
        """Why the setup of a source's provider failed, until it is set up again."""
        return self._provider_errors.get(node.key) if node.layer == "source" else None

    def needs_setup(self, node: NavNode) -> bool:
        """Opening this source starts a provider setup again: its last one failed."""
        if node.layer != "source":
            return False
        return node.key in self._provider_errors and not self.catalog.is_loading()

    def retry(self, node: NavNode) -> None:
        key = self._node_key(node)
        if key is None:
            return
        self._errors.pop(key, None)
        self._pending.discard(key)
        if key[0] == "section":
            self._ready_sections.discard(key[1])
            self._pending.add(key)
            self._requested_sections.add(key[1])
            self.catalog.request_section(key[1])
        self._events += 1
        self.changed.emit()

    def all_live_items(self) -> list[dict]:
        """Every live channel once; the same id at two providers is two channels. Walked once
        while the lists stay (2.9.7: the Recordings home and its find ask often): a copy, its
        `token` the same while the walk is."""
        deps = (self._data_version(),)
        return cast(list[dict], self._cached(("@all_live",), deps, self._walk_live))

    def live_version(self) -> tuple:
        """2.9.7: changes when a list of live channels may have: the lists, the favorites, the
        history (Recent) or parental controls' state; the Recordings home rebuilds its guide's
        channels only then."""
        from services import parental  # parental reads navigation's item keys

        guard = parental.installed()
        state = guard.state_version() if guard is not None else 0
        return (
            self._data_version(),
            self._favorites_fingerprint(),
            self._history_fingerprint(),
            tuple(self.catalog.provider_names()),
            state,
        )

    def _walk_live(self) -> list[dict]:
        seen, result = set(), []
        for group in self.catalog.groups("live"):
            if group.header:
                continue
            for item in self.catalog.items("live", group.id) or []:
                key = (provider_of(item), item_key(item))
                if key not in seen:
                    seen.add(key)
                    result.append(item)
        return result

    def favorite_items(self) -> list[dict]:
        """2.9.7: ★ Favorites' channels (the Recordings home's guide lists them)."""
        return self._favorite_items()

    def recent_items(self) -> list[dict]:
        """2.9.7: Recent's channels (the Recordings home's guide lists them)."""
        return self._recent_items()

    def _favorite_items(self) -> list[dict]:
        """★ Favorites' channels in its order: the shown provider's, then the others'."""
        own, others = self._favorite_parts()
        return own + others

    def _favorite_parts(self) -> tuple[list[dict], list[dict]]:
        """The stars at the provider shown (every provider's in "All providers"), and, with
        two providers or more, those at the others: stars follow the user, not the list."""
        # Scanning every live channel is the expensive part: a zap (history) must not redo it.
        deps = (self._data_version(), self._favorites_fingerprint())
        own = cast(list[dict], self._cached(("@favorites",), deps, self._compute_favorites))
        return own, self._other_favorites()

    def _other_catalogs(self) -> dict[str, Any]:
        """The catalogs holding their channels of the providers other than the one shown, by
        name (none in "All providers", with one provider, or without a hub of catalogs)."""
        hub = getattr(self.catalog, "catalogs", None)
        names = self.catalog.provider_names()
        created = getattr(hub, "created", None)  # (a hub that makes no catalogs: none)
        if created is None or len(names) < 2 or self.all_mode():
            return {}
        shown = self.catalog.current_provider_name()
        made = set(created())
        ready = [n for n in names if n != shown and n in made and hub.is_ready(n)]
        return {n: hub.catalog(n) for n in ready if hub.catalog(n).has_content("live")}

    def _others_deps(self) -> tuple:
        """What the other providers' stars depend on but the stars: their lists' versions."""
        return tuple((n, c.content_version()) for n, c in self._other_catalogs().items())

    def _other_favorites(self) -> list[dict]:
        """The starred channels of the providers other than the one shown (Settings order):
        from their lists when loaded, else as last watched there (as ⟲ Recent has them)."""
        names = self.catalog.provider_names()
        if len(names) < 2 or self.all_mode():
            return []
        from services import parental  # parental reads navigation's item keys

        guard = parental.installed()
        state = guard.state_version() if guard is not None else 0
        loaded = self._other_catalogs()
        deps = (
            self.catalog.current_provider_name(),
            tuple((n, c.content_version()) for n, c in loaded.items()),
            self._favorites_fingerprint(),
            self._history_fingerprint() if len(loaded) < len(names) - 1 else (),
            state,
        )
        return cast(
            list[dict],
            self._cached(("@favorites:others",), deps, lambda: self._compute_others(loaded)),
        )

    def _compute_others(self, loaded: dict[str, Any]) -> list[dict]:
        from services import parental

        is_kept = favorites.matcher(self.config)
        if is_kept is None:
            return []
        guard = parental.installed()
        shown = self.catalog.current_provider_name()
        watched: dict[str, list[dict]] = {}
        for entry in self.config.watch_history or []:
            channel = recent_channel(entry)
            if channel is not None and channel[0] != shown and channel[0] not in loaded:
                watched.setdefault(channel[0], []).append(entry.get("item_data") or {})
        result: list[dict] = []
        for name in self.catalog.provider_names():
            if name == shown:
                continue
            catalog = loaded.get(name)
            seen: set[str] = set()
            for item in _live_items_of(catalog) if catalog is not None else watched.get(name, []):
                stamped = item if provider_of(item) == name else with_provider(item, name)
                key = item_key(stamped)
                if key in seen or not is_kept(stamped):
                    continue
                if guard is not None and guard.hides_item("live", stamped):
                    continue  # hidden by parental controls while locked
                seen.add(key)
                result.append(stamped)
        return result

    def _recent_items(self) -> list[dict]:
        from services import parental  # parental reads navigation's item keys

        guard = parental.installed()
        state = guard.state_version() if guard is not None else 0
        deps = (
            self._history_fingerprint(),
            tuple(self.catalog.provider_names()),
            state,
            self._data_version(),  # a provider's streams' hosts known: a link's owner may change
        )
        return cast(list[dict], self._cached(("@recent",), deps, self._compute_recent))

    def _compute_favorites(self) -> list[dict]:
        is_kept = favorites.matcher(self.config)
        if is_kept is None:
            return []
        return [i for i in self.all_live_items() if is_kept(i)]

    def _compute_recent(self) -> list[dict]:
        # What was watched at any provider in the list, newest first (a removed provider's
        # entries can no longer play), and the live links of Network streams (plan 4): each
        # once by its id, stamped with whose stream it is now (final review C1), listed
        # whoever it was kept under. A playlist's channel once by its address: its id is its
        # place in a list that changes, another channel's in an entry kept before or after.
        from services import parental

        guard = parental.installed()
        known = {*self.catalog.provider_names(), NETWORK_PROVIDER}
        seen: set[tuple] = set()
        result: list[dict] = []
        for entry in self.config.watch_history or []:
            key = recent_channel(entry)
            if key is None:
                continue
            provider, item = key[0], entry.get("item_data") or {}
            owner = self._link_owner(with_provider(item, provider))
            once: tuple = key
            hidden_as = provider
            if owner is not None:
                provider, once = owner, (None, key[1])  # a link: one row, whoever's it was
                hidden_as = NETWORK_PROVIDER  # and hidden as Network streams', by its id
            elif provider not in known:
                continue
            elif id_is_place(item) and str(item.get("cmd") or "").strip():
                once = (provider, None, str(item["cmd"]).strip())
            if guard is not None and guard.hides_item("live", with_provider(item, hidden_as)):
                continue  # 2.8: hidden by parental controls while locked
            if once not in seen:
                seen.add(once)
                # Stamped also with one provider (an entry older than 2.1 has no stamp): the
                # drawer finds the channel that plays by its provider and id.
                result.append(with_provider(item, provider))
            if len(result) >= _RECENT_LIMIT:
                break
        return result

    def recent_count(self) -> int:
        """How many channels ⟲ Recent lists."""
        return len(self._recent_items())

    def is_recent_row(self, node: Optional[NavNode]) -> bool:
        """Whether `node` is a channel of ⟲ Recent while the list shows it (the path ends at
        ⟲ Recent): a row that can leave it (services.watch_state.WatchState.forget)."""
        if node is None or node.layer != "item" or not isinstance(node.payload, dict):
            return False
        if not self._path or self._path[-1].key != RECENT_GROUP:
            return False
        wanted = (provider_of(node.payload), item_key(node.payload))
        return any((provider_of(i), item_key(i)) == wanted for i in self._recent_items())

    def _pinned_groups(self) -> list[NavNode]:
        deps = (self._data_version(),) + self._pinned_deps()
        return cast(list[NavNode], self._cached(("@pinned",), deps, self._compute_pinned))

    def _compute_pinned(self) -> list[NavNode]:
        pinned = []
        favorites = self._favorite_items()
        if favorites:
            title = "★ " + tr("Favorites")  # i18n: the group of starred channels
            pinned.append(NavNode("group", FAVORITES_GROUP, title, None, len(favorites)))
        recent = self._recent_items()
        if recent:
            title = "⟲ " + tr("Recent")  # i18n: the group of channels watched lately (noun)
            pinned.append(NavNode("group", RECENT_GROUP, title, None, len(recent)))
        return pinned

    def shows_provider(self, parent: Optional[NavNode]) -> bool:
        """Whether the channels under `parent` name their provider: ★ Favorites and
        ⟲ Recent when there are several providers, and All in "All providers"."""
        if parent is None or parent.layer != "group" or len(self.catalog.provider_names()) < 2:
            return False
        if parent.key in (FAVORITES_GROUP, RECENT_GROUP):
            return True
        return parent.key == ALL_GROUP_ID and self.all_mode()

    # --- movement ----------------------------------------------------------------------
    def is_playable(self, node: NavNode) -> bool:
        if node.layer in ("episode", LINK_LAYER):
            return True
        return node.layer == "item" and self.section_of(node) in ("live", "movies")

    def open(self, node: NavNode) -> None:
        if node.layer in _UNREADABLE or node.layer == LINK_LAYER:
            return  # a provider's heading (or its notice) only labels; a link plays
        if node.layer == LINKS_LAYER:
            self._path = [node]  # Network streams' links: no provider is chosen
        elif node.layer == "source":
            # Another provider is only shown (its setup runs once, if it has not); the
            # current one is set up again when its last setup failed. A ready provider
            # answers at once and reopens its list, so the path is set first.
            self._path = [node]
            if self.needs_setup(node) or node.key != self.catalog.current_provider_name():
                self._provider_errors.pop(node.key, None)
                self.providerRequested.emit(node.title)
                self.catalog.select_provider(node.key)
        else:
            depth = {"section": 1, "group": 2, "item": 3, "season": 4, "episode": 5}[node.layer]
            self._path = self._path[:depth] + [node]
            if node.layer == "section":
                self._request_section(node.key)
        self.changed.emit()

    def focus_source(self, name: str) -> None:
        """Show the sources with `name` at the end of the path (e.g. after its setup failed)."""
        self._path = [NavNode("source", name, name, name)]
        self.changed.emit()

    def up(self) -> bool:
        if len(self._path) <= 1:
            return False
        self._path.pop()
        self.changed.emit()
        return True

    def reset_to(self, section: str = "live", group_id: Optional[str] = None) -> None:
        self._revealed = None
        source = self._source()
        title = section_title(section) if section in SECTION_TITLES else section
        section_node = NavNode("section", section, title, section)
        self._path = [source, section_node]
        self._pending_group = None
        if section == "live" and group_id is None and self._without_live():
            self._path = [source]  # films and series only: its sections, not an empty Live TV
            self.changed.emit()
            return
        self._request_section(section)
        if group_id is not None and not self._resolve_group(section, group_id):
            self._pending_group = (section, group_id)
        self.changed.emit()

    def reveal(self, source: str, section: str, group_key: str, item: dict) -> None:
        """Open the list where `item` was picked: its source, section and group (the channel
        list opening at the big picture's channel). A source other than the page's is only
        shown (navigation: nothing that plays stops); `revealed()` is the row to highlight.

        In "All providers" a provider's own group (picked before the page showed every
        provider) is that provider's group there; a group that does not hold `item` (a
        number typed outside it tunes any channel) gives way to All."""
        names = self.catalog.provider_names()
        if source and source != self.catalog.current_provider_name():
            if source == ALL_PROVIDERS and len(names) < 2:
                pass  # the providers changed since: keep what the list shows
            elif source == ALL_PROVIDERS or source in names:
                self._provider_errors.pop(source, None)
                self.catalog.select_provider(source)
        group_id = group_key or ALL_GROUP_ID
        owner = provider_of(item)
        own_group = group_id not in (ALL_GROUP_ID, FAVORITES_GROUP, RECENT_GROUP)
        if own_group and owner and self.all_mode() and not split_group_id(group_id)[0]:
            group_id = mixed_group_id(owner, group_id)
        self.reset_to(section, group_id)
        if group_id != ALL_GROUP_ID and len(self._path) == 3 and not self._lists(item):
            self.reset_to(section, ALL_GROUP_ID)
        self._revealed = item

    def open_found_group(self, provider: str, group_id: str) -> bool:
        """A live genre the drawer's find found, opened as if walked to: in "All providers" its
        row there (under its provider's heading), else at its provider, which the list then
        shows (set up as choosing it among the sources would, nothing that plays stops).
        False, and nothing changes, when that provider is gone."""
        if provider not in self.catalog.provider_names():
            return False
        if self.all_mode():
            group_id = mixed_group_id(provider, group_id)
        elif provider != self.catalog.current_provider_name():
            self._provider_errors.pop(provider, None)
            self.providerRequested.emit(provider)
            self.catalog.select_provider(provider)
        self.reset_to("live", group_id)
        return True

    def _lists(self, item: dict) -> bool:
        """Whether the group the path ends at lists `item` (True while its rows load): a row
        with its key, of its provider (a row or an item without one may be any's)."""
        nodes = self.children(self._path[-1])
        if nodes is None:
            return True
        # As the ▶ tells channels first (an M3U id is a list position: in a changed list
        # another channel's), then by its key.
        if isinstance(nodes, NodeSeq):
            if nodes.index_of_item(item) >= 0:
                return True
        elif any(isinstance(n.payload, dict) and ZapContext.same(n.payload, item) for n in nodes):
            return True
        provider, key = provider_of(item), item_key(item)

        def same_provider(payload: Any) -> bool:
            theirs = provider_of(payload) if isinstance(payload, dict) else ""
            return not provider or not theirs or theirs == provider

        if isinstance(nodes, NodeSeq):
            return any(item_key(i) == key and same_provider(i) for i in nodes.items)
        return any(n.key == key and same_provider(n.payload) for n in nodes)

    def revealed(self) -> Optional[dict]:
        """The item the list was last opened on by reveal(); None after any other reset."""
        return self._revealed

    def _request_section(self, section: str) -> None:
        """Ask for a section; it is loading until sectionReady or sectionFailed."""
        self._requested_sections.add(section)
        self.catalog.request_section(section)

    def _resolve_group(self, section: str, group_id: str) -> bool:
        if len(self._path) != 2 or self._path[1].key != section:
            return False
        group = next((g for g in self.children(self._path[1]) or [] if g.key == group_id), None)
        if group is None:
            return False
        self._path.append(group)
        return True

    def columns(
        self,
    ) -> tuple[
        tuple[Optional[NavNode], Optional[list[NavNode]]],
        tuple[Optional[NavNode], Optional[list[NavNode]]],
    ]:
        if not self._path:
            return (None, self.children(None)), (None, None)
        left_parent = self._path[-2] if len(self._path) >= 2 else None
        right_parent = self._path[-1]
        return (left_parent, self.children(left_parent)), (
            right_parent,
            self.children(right_parent),
        )

    # --- catalog events ------------------------------------------------------------------
    def _settled(self, key: tuple) -> None:
        self._events += 1
        self._pending.discard(key)
        self._errors.pop(key, None)
        self.changed.emit()

    def _on_section_ready(self, section: str) -> None:
        key = ("section", section)
        # Asked again (the drawer opening) and fresh: when this changes nothing children()
        # reads, its memoized nodes stay (the catalog's content version covers new content).
        unchanged = (
            callable(getattr(self.catalog, "content_version", None))
            and section in self._ready_sections
            and key not in self._pending
            and key not in self._errors
            and not (self._pending_group and self._pending_group[0] == section)
        )
        if not unchanged:
            self._events += 1
        self._ready_sections.add(section)
        self._requested_sections.discard(section)
        self._pending.discard(key)
        self._errors.pop(key, None)
        if self._pending_group and self._pending_group[0] == section:
            if not self._resolve_group(*self._pending_group):
                logger.debug("Group %s not found in section %s", self._pending_group[1], section)
            self._pending_group = None
        at_live = [n.layer for n in self._path] == ["source", "section"] and section == "live"
        if at_live and self._path[1].key == "live" and self._without_live():
            self._path = self._path[:1]  # films and series only: its sections show instead
        self.changed.emit()

    def _on_section_failed(self, section: str, message: str) -> None:
        if message == PROVIDER_LOADING_MESSAGE and self.all_mode():
            # All providers: one provider still sets up (its part is asked again once it is
            # ready); the others' groups stay listed.
            self._refused_sections.add(section)
            if any(not g.header for g in self.catalog.groups(section)):
                return
        elif self.all_mode():
            self._events += 1  # a provider's notice row says why its list failed now
        # While a provider sets up, the catalog still holds the previous provider's groups:
        # that is not a failed refresh. It stays an error until providerReady clears it.
        loading = message == PROVIDER_LOADING_MESSAGE or (
            not self.all_mode() and self.catalog.is_loading()
        )
        if not loading and self.catalog.groups(section):
            # A saved catalog could not be refreshed: keep showing it as a loaded
            # section, and say so instead of hiding it behind an error row.
            logger.info("Refreshing section %s failed; showing the saved catalog", section)
            self._on_section_ready(section)
            if self._shows_saved(section):
                self.notice.emit(
                    tr(  # i18n: {section} is Live TV, Movies or Series; a toast
                        "Couldn't refresh {section}; showing saved channels",
                        section=section_title(section),
                    )
                )
            return
        if self._pending_group and self._pending_group[0] == section:
            self._pending_group = None
        self._fail(("section", section), message)

    def _shows_saved(self, section: str) -> bool:
        """Whether the list whose refresh just failed shows from its saved copy. In "All
        providers" the others' groups keep the section listed: only the failing provider's
        saved list counts (one without any has its heading's notice say why)."""
        owner = getattr(self.catalog, "forwarding_from", None)
        loaded = getattr(self.catalog, "provider_loaded", None)
        if not self.all_mode() or owner is None or loaded is None or not owner():
            return True
        return bool(loaded(owner(), section))

    def _on_group_ready(self, section: str, group_id: str) -> None:
        self._settled(("group", section, group_id))

    def _on_seasons_ready(self, series_id: str) -> None:
        self._settled(("seasons", series_id))

    def _on_episodes_ready(self, series_id: str, season_id: str) -> None:
        self._settled(("episodes", series_id, season_id))

    def _fail(self, key: tuple, message: str) -> None:
        logger.info("Load failed for %s", key)  # the message is for the user, not the log
        self._events += 1
        if key[0] == "section":
            self._ready_sections.discard(key[1])
            self._requested_sections.discard(key[1])
        self._pending.discard(key)
        self._errors[key] = message or tr("Load failed")  # i18n: a list couldn't be loaded
        self.changed.emit()

    def _on_group_failed(self, section: str, group_id: str, message: str) -> None:
        self._fail(("group", section, group_id), message)

    def _on_seasons_failed(self, series_id: str, message: str) -> None:
        self._fail(("seasons", series_id), message)

    def _on_episodes_failed(self, series_id: str, season_id: str, message: str) -> None:
        self._fail(("episodes", series_id, season_id), message)

    def _on_provider_failed(self, name: str, message: str) -> None:
        if self._one_of_all(name):
            self._settle_provider(name, ready=False)
            # i18n: under a provider's name in the channel list: its setup failed
            self._provider_errors[name] = message or tr("Couldn't connect")
            self.changed.emit()
            return
        # Requests made for the setup's provider will never settle: none is loading now,
        # and a request refused because the setup ran is not loading either.
        self._events += 1
        self._pending.clear()
        self._requested_sections.clear()
        self._refused_sections.clear()
        for key in [k for k, m in self._errors.items() if m == PROVIDER_LOADING_MESSAGE]:
            del self._errors[key]
        self._provider_errors[name] = message or tr("Couldn't connect")
        self.changed.emit()

    def _on_provider_ready(self, name: str) -> None:
        if self._one_of_all(name):
            sections = self._settle_provider(name, ready=True)
            self._provider_errors.pop(name, None)
            # Its lists may be new, stale or not loaded yet: the sections this list has asked
            # for are asked of it again (the others answered already; its heading says
            # "Loading…" meanwhile when it has no groups).
            for section in sorted(sections):
                self.catalog.request_section(section, provider=name)
            self.changed.emit()
            return
        self._memo.clear()
        self._events += 1
        self._pending.clear()
        self._requested_sections.clear()
        self._refused_sections.clear()
        self._errors.clear()
        self._provider_errors.pop(name, None)
        self._ready_sections.clear()
        self._pending_group = None
        links = bool(self._path) and self._path[0].layer == LINKS_LAYER  # (they stay shown)
        if not links and (not self._path or self._path[0].key != name):
            self._path = [self._source()]
        self.changed.emit()

    def _one_of_all(self, name: str) -> bool:
        """Whether `name` is one provider of "All providers" (not the page's own source)."""
        return name != ALL_PROVIDERS and self.all_mode()

    def _settle_provider(self, name: str, *, ready: bool) -> set[str]:
        """All providers: provider `name`'s setup ended (`ready`, or failed). Its requests made
        before it never settle and those it refused meanwhile are not loading any more; the
        other providers' state and the path (group, filter, the row revealed) stay. Returns the
        sections this list has asked for, to ask of it again once it is ready (a section that
        failed included: it may have that section now). Sections refused meanwhile are kept
        while another provider still sets up: it is asked for them once it is ready (a list
        without a cache, or without channels, would say "Loading…" for good)."""
        self._events += 1
        sections = self._ready_sections | self._requested_sections | self._refused_sections
        if not self.catalog.is_loading():
            self._refused_sections.clear()
        for key in [k for k in self._pending if self._owned_by(k, name)]:
            self._pending.discard(key)
        for key, message in list(self._errors.items()):
            refused = message == PROVIDER_LOADING_MESSAGE
            if refused or self._owned_by(key, name) or (ready and key[0] == "section"):
                del self._errors[key]
                if key[0] == "section":
                    sections.add(key[1])
        return sections

    @staticmethod
    def _owned_by(key: tuple, name: str) -> bool:
        """Whether a request key is for one of provider `name`'s own groups."""
        return key[0] == "group" and split_group_id(key[2])[0] == name
