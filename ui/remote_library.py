"""A phone's Library: a section's genres as the TV lists them (its shelves first), then a genre's
titles a page at a time. GUI thread only.

Each phone browses with its own LibraryModel, so the phone leaves the TV's Library where it is,
over the TV's cache: a genre the TV sorted is not sorted again (a large one takes a second, a
worker's: the cache's JobRunner sorts, folds and finds a large section off the GUI thread, and
the page comes again once it has). The find box searches the level shown, the whole of it, and
goes on with the desktop Library's search (services.search through a SearchSession the phones
share): every provider's films or series from their saved lists, read in a worker, the shown
provider's first; after the genres it matches, or after the genre's own titles. Genres travel
as short keys and titles as handles: nothing a phone receives names a stream, a link or a
provider's own ids.

2.9.7: the "recordings" section is the desktop Recordings tab's (services.recordings_library):
its rows Coming up, All and each channel's; a recording plays on the phone as a film does; an
airing of Coming up carries its own actions (Stop, Try now, Skip, Cancel, Remove: never Edit,
a desktop dialog), each pressed through its handle ("desk").

2.16: with two providers or more that have films or series, the providers are a level above
the genres, as in the channel list: All providers, then each. The phone browses what the TV's
Library shows until it chooses (or asks for a section the TV's source lacks: the provider
that has it, or every provider, as the desktop Library does); from then on through a catalog
of its own (`own`), whose choice never moves the TV's Library. A provider whose lists fail
(a server out of reach) says so, and why, with that level a tap away.
"""

from __future__ import annotations

from datetime import datetime
import time
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QTimer

from services import i18n, recording_desk as desk, recordings_library as rl
from services.catalog import PROVIDER_LOADING_MESSAGE
from services.failure_reasons import shown_message
from services.i18n import translate
from services.library import Genre, LibraryCache, LibraryModel, title_of
from services.navigation import item_key
from services.provider_ids import ALL_PROVIDERS, ALL_PROVIDERS_TITLE, provider_of
from services.redact import scrub
from services.search import Hit
from services.text_fold import fold
from ui.library.poster_grid import card_hue
from ui.remote_snapshots import Handles, find_page, stable_key, tint

GENRES_PAGE = 100
LIBRARY_PAGE = 50
TITLE_CHARS = 80
WHY_CHARS = 160  # 2.16: why a list failed, as the desktop says it
SETTLE_MS = 250  # loads arriving together (several providers) answer once
RECORDINGS = "recordings"  # 2.9.7: the phone's Recordings section
# 2.9.7: what an airing's row lets the phone press (Edit… opens a desktop dialog: not offered)
PHONE_ACTIONS = (desk.WATCH, desk.STOP, desk.TRY_NOW, desk.SKIP, desk.CANCEL, desk.REMOVE_RULE)
# 2.9.7: the Recordings home's (as the desktop's Tonight): recording now, next airings, latest
HOME_NOW, HOME_COMING, HOME_RECENT = 4, 5, 4


def _pages(count: int, size: int) -> int:
    return max(1, -(-count // size))


class PhoneLibrary(QObject):
    """`send(message)` reaches this phone. Each ask answers at once; a load that lands later
    sends the view's first page again when what it shows changed."""

    def __init__(
        self,
        catalog: Any,
        config: Any,
        watch: Any,
        send: Callable[[dict], None],
        parent=None,
        cache: Optional[LibraryCache] = None,
        searcher: Any = None,
        recordings: Any = None,
        rec_library: Any = None,
        rec_entries: Callable[[], list] = lambda: [],
        pictures: Optional[Callable[[dict, str], str]] = None,
        own: Optional[Callable[[], Any]] = None,
        mine: bool = False,
    ) -> None:
        """2.9.7: `rec_library` (services.recordings_library) and `rec_entries()` (the
        Recordings page's rows) make the "recordings" section. `pictures(item, kind)`: the
        token of a title's poster for this phone ("" for none: through the relay, say).
        2.16: `own()` makes (or finds) the phone's own catalog its provider choice goes
        through; `mine`: `catalog` is it already (the phone chose before it slept)."""
        super().__init__(parent)
        self._pictures = pictures
        self._rec_library = rec_library
        self._rec_entries = rec_entries
        self._rec_genre = rl.ALL
        self._config, self._watch = config, watch
        self.model = LibraryModel(catalog, config, watch, self, cache=cache, recordings=recordings)
        self._recordings = recordings
        self._catalog = catalog
        self._own = own
        self.mine = mine  # whether `catalog` is the phone's own (else the TV Library's)
        # The desktop Library's search, shared: what a find reaches past the level shown.
        self._searcher = searcher
        if searcher is not None:
            searcher.changed.connect(self._changed)  # what it found arrived
        self._claiming = False  # answering the phone's ask: its find may take the shared search
        self.handles = Handles()
        self._send = send
        self._ids: dict[str, str] = {}  # key → genre id, the genres seen so far
        self._wanted: Optional[str] = None  # a genre asked for before its section listed it
        self._asked = False
        self._failed = False
        self._failure = ""  # 2.16: why (the catalog's English, as the desktop gets it)
        self._view: Optional[tuple] = None  # ("genres", find) or ("titles", find)
        self._anchor = 0  # the page the view opened on: the one sent again
        self._shown: Optional[tuple] = None  # what that page showed, as last sent
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self._push)
        self.model.changed.connect(self._on_model_changed)
        self.model.failed.connect(self._on_failed)
        self._hear(catalog)

    @property
    def catalog(self) -> Any:
        """The catalog the phone's Library browses (2.16: its own, once it chose)."""
        return self._catalog

    # ---- the phone's asks ------------------------------------------------------------------

    def genres(self, section: str, page: int, find: str, n: int = -1, source: str = "") -> None:
        """A page of a section's genres; 2.16: `source` (a key `sources` gave) shows another
        provider's, or every provider's, from now on."""
        if section == RECORDINGS:
            if self._recordings is not None:
                self._recordings.refresh()  # the folders read again: a new recording shows
            self._asked = True
            self._answer_page(("genres", section, find), page, n)
            return
        if source:
            self._choose(_source_named(source, self._library_providers()))
        self._source_for(section)
        self._section(section, page)
        self._wanted = None
        self._answer_page(("genres", section, find), page, n)

    def titles(self, section: str, genre_key: str, page: int, find: str, n: int = -1) -> None:
        """A genre's titles; `genre_key` "" is the section's first shelf (or the genre shown).
        A key the section doesn't list yet (its lists still on their way) opens once it does."""
        if section == RECORDINGS:
            self._asked = True
            self._rec_genre = self._ids.get(genre_key, rl.ALL) if genre_key else rl.ALL
            self._answer_page(("titles", section, self._rec_genre, find), page, n)
            return
        self._source_for(section)
        self._section(section, page)
        self._wanted = genre_key or None
        self._choose_wanted()
        self._answer_page(("titles", section, self.model.genre_id, find), page, n)

    def _choose_wanted(self) -> None:
        if self._wanted is None:
            return
        genre = self._genre_of(self._wanted)
        if genre is None:
            return  # not listed (yet)
        self._wanted = None
        if genre != self.model.genre_id:
            self.model.select_genre(genre)

    def _genre_of(self, key: str) -> Optional[str]:
        listed = self._listed()
        if key not in self._ids:
            for each in listed:
                self._ids[stable_key(each)] = each
        found = self._ids.get(key)
        return found if found in listed else None

    def sources(self, n: int = -1) -> None:
        """2.16: the providers above the genres (two or more with films or series): All
        providers, then each, the one shown marked."""
        names = self._library_providers()
        chosen = self._chosen()
        rows = []
        for name in ([ALL_PROVIDERS] if len(names) >= 2 else []) + names:
            row: dict[str, Any] = {"id": _source_key(name), "title": _source_title(name)}
            if name == chosen:
                row["on"] = True
            rows.append(row)
        message: dict = {"t": "libsources", "rows": rows}
        if n >= 0:
            message["n"] = n
        self._send(message)

    def _library_providers(self) -> list[str]:
        """The providers with films or series (from their entries: known before their setup),
        in Settings order."""
        names = [str(name) for name in self._catalog.provider_names()]
        sections_of = getattr(self._catalog, "sections_of", None)
        if sections_of is None:
            return names
        return [name for name in names if {"movies", "series"} & set(sections_of(name))]

    def _chosen(self) -> str:
        """What the Library shows: a provider, ALL_PROVIDERS (every one), or "" (some of them
        mixed: the TV Library's ticks)."""
        if not self._catalog.all_providers():
            return _shown(self._catalog)
        mixed = getattr(self._catalog, "mixed_names", None)
        if mixed is not None and not set(self._library_providers()) <= set(mixed()):
            return ""
        return ALL_PROVIDERS

    def _shown_title(self) -> str:
        """The Library's source as the desktop's names it: a provider, the providers it mixes,
        or All providers."""
        chosen = self._chosen()
        if chosen:
            return _source_title(chosen)
        mixed = [name for name in self._catalog.mixed_names() if name in self._library_providers()]
        return ", ".join(mixed)[:TITLE_CHARS]

    def _choose(self, name: Optional[str]) -> None:
        """The provider (ALL_PROVIDERS: every one) the phone's Library shows from now on,
        through its own catalog (made at its first choice): the TV's Library stays where it
        is. What showed is asked for again."""
        if name is None:
            return
        if not self.mine and self._own is not None:
            self._browse(self._own())
        if not self.mine:
            return  # (nothing of its own to choose with)
        catalog = self._catalog
        if name == ALL_PROVIDERS and not catalog.all_providers():
            catalog.select_provider(ALL_PROVIDERS)
        elif name != ALL_PROVIDERS and (catalog.all_providers() or name != _shown(catalog)):
            catalog.select_provider(name)
        else:
            return
        self._asked = False  # its section asked of it anew: "Loading…" while it sets up

    def _browse(self, catalog: Any) -> None:
        """From now on through `catalog`, the phone's own: a model of its own over it (on the
        same shared cache); the section shown is asked for again."""
        old = self.model
        old.changed.disconnect(self._on_model_changed)
        old.failed.disconnect(self._on_failed)
        failed = getattr(self._catalog, "providerFailed", None)
        if failed is not None:
            failed.disconnect(self._on_provider_failed)
        self.model = LibraryModel(
            catalog, self._config, self._watch, self, cache=old.cache, recordings=self._recordings
        )
        self.model.changed.connect(self._on_model_changed)
        self.model.failed.connect(self._on_failed)
        old.deleteLater()
        self._catalog, self.mine = catalog, True
        self._asked, self._failed, self._failure, self._wanted = False, False, "", None
        self._hear(catalog)

    def _hear(self, catalog: Any) -> None:
        failed = getattr(catalog, "providerFailed", None)
        if failed is not None:  # (a test's catalog may have none)
            failed.connect(self._on_provider_failed)

    def _source_for(self, section: str) -> None:
        """2.9.3, as the desktop Library: Movies or Series asked of a source without them (a
        playlist) shows the provider that has them, or every provider when several do (one
        provider: as in 2.0, nothing)."""
        if section not in ("movies", "series") or section in self._catalog.sections():
            return
        names = list(self._catalog.provider_names())
        sections_of = getattr(self._catalog, "sections_of", None)
        if len(names) < 2 or sections_of is None:
            return
        having = [name for name in names if section in sections_of(name)]
        if having:
            self._choose(having[0] if len(having) == 1 else ALL_PROVIDERS)

    def _section(self, section: str, page: int) -> None:
        model = self.model
        if not self._asked or model.section != section or (self._failed and page == 0):
            self._asked, self._failed, self._failure = True, False, ""
            model.set_section(section)  # a failed load is asked for again

    def _answer_page(self, view: tuple, page: int, n: int = -1) -> None:
        if view != self._view:
            self._view, self._anchor = view, page
        self._claiming = True
        try:
            message, signature = self._answer(page)
        finally:
            self._claiming = False
        if page == self._anchor:
            self._shown = signature
        if n >= 0:
            message["n"] = n  # the ask it answers; a later push carries none
        self._send(message)

    def finding(self) -> bool:
        """Whether what this Library shows is a find (the shared search stays while one is)."""
        return self._view is not None and bool(str(self._view[-1]).strip())

    # ---- what the phone sees ---------------------------------------------------------------

    def _listed(self) -> set[str]:
        return {g.id for g in self.model.genres() if not g.header}

    def _key(self, genre_id: Optional[str]) -> str:
        if genre_id is None:
            return ""
        key = stable_key(genre_id)
        self._ids[key] = genre_id
        return key

    def _find(self) -> str:
        return str(self._view[-1]) if self._view is not None else ""

    def _answer(self, page: int, unchanged: Optional[tuple] = None) -> tuple[dict, tuple]:
        """The view's page and what it shows (its signature); Recordings' builds no rows (and
        issues no handles) when it shows what `unchanged` did."""
        if self._view is not None and self._view[1] == RECORDINGS:
            if self._view[0] == "genres":
                return self._rec_genres_page(page, unchanged)
            return self._rec_titles_page(page, unchanged)
        if self._view is not None and self._view[0] == "genres":
            return self._genres_page(page)
        return self._titles_page(page)

    def _genres_page(self, page: int) -> tuple[dict, tuple]:
        """The genres; with a find, the genres it matches and the section's titles it finds
        (the desktop search's rules) after them, each a page at a time."""
        model, find = self.model, self._find()
        genres = model.genres(find.strip())
        hits, searching = self._everywhere(find)
        listed, at, pages = find_page(page, len(genres), len(hits), GENRES_PAGE, LIBRARY_PAGE)
        shown = genres[listed]
        found = [hit.item for hit in hits[at]]
        loading = not model.ready and not self._failed
        # 2.16: the providers' level above, with two or more; and which one these genres are
        pick = len(self._library_providers()) >= 2
        source = self._shown_title() if pick else ""
        message: dict = {
            "t": "genres",
            "section": model.section,
            "find": find,
            "page": page,
            "pages": pages,
            "rows": [self._genre(g) for g in shown],
            "titles": [self._found_row(item) for item in found],
            "found": len(hits),
            "loading": loading,
            "searching": searching,  # every provider's, still on its way
            "pick": pick,
            "source": source,
        }
        # The section's lists failed (Continue or My list may still show: 2.16, said under
        # them, and why)
        if self._failed and not any(not g.pinned and not g.header for g in model.genres()):
            message.update(self._failure_note())
        signature = (
            model.section,
            tuple((g.id, g.title, g.count) for g in shown),
            tuple(title_of(i) for i in found),
            pages,
            loading,
            searching,
            self._failed,
            self._failure,
            source,
        )
        return message, signature

    def _failure_note(self) -> dict:
        """What a failed list says: that it failed and (2.16) why, as the desktop says it."""
        note: dict = {"failed": True}
        why = scrub(shown_message(self._failure)) if self._failure else ""
        if why:
            note["why"] = why[:WHY_CHARS]
        return note

    def _found_row(self, item: dict) -> dict:
        """A title the find found in the section: a film or a series whatever genre the model
        is on (on Continue in Series its titles are episodes)."""
        if self.model.section == "series":
            return self._title_row(item, None, "series")
        return self._title_row(item, None, "movie")

    def _title_row(
        self, item: dict, genre_items: Optional[list], kind: Optional[str] = None
    ) -> dict:
        model = self.model
        kind = kind or model.item_kind(item)
        recorded = item.get("description") if kind == "recording" else ""  # when, how big (2.8)
        row: dict[str, Any] = {
            "id": self.handles.issue("title", (item, kind, genre_items)),
            "title": title_of(item)[:TITLE_CHARS],
            "sub": str(item.get("year") or item.get("series_name") or recorded or "")[:TITLE_CHARS],
        }
        row["hue"] = round(card_hue(title_of(item)), 3)  # 2.9.7: the Library's generated card
        picture = self._pictures(item, kind) if self._pictures is not None else ""
        if picture:  # its poster over that card, at home
            row["img"] = picture
        progress = model.progress(item) if kind == model.item_kind(item) else None
        if progress is not None:  # (a series found on Continue has none of its own)
            row["progress"] = round(progress, 3)
        if kind in ("movie", "episode", "recording"):  # it can play on the phone
            row["plays"] = True
        return row

    def _genre(self, genre: Genre) -> dict:
        title = genre.title[:TITLE_CHARS]
        if genre.header:
            return {"title": title, "header": True}
        shown: dict = {"id": self._key(genre.id), "title": title}
        if genre.count is not None:
            shown["count"] = genre.count
        return shown

    def _titles_page(self, page: int) -> tuple[dict, tuple]:
        model, find = self.model, self._find()
        items = model.items()
        # Every word, in any order (as the desktop search), in the shared cache's folded titles
        # beside the sorted list; a large genre's found by a worker (None meanwhile).
        found = model.find_in_genre(find) if items is not None else []
        searching = found is None
        found = found or []
        own = len(found)  # the genre's own; the others the find finds follow them
        if items is not None and find.strip():
            listed = {(provider_of(i), item_key(i)) for i in items}
            hits, more = self._everywhere(find)
            searching = searching or more
            found = found + [
                h.item for h in hits if (provider_of(h.item), item_key(h.item)) not in listed
            ]
        start = page * LIBRARY_PAGE
        shown = found[start : start + LIBRARY_PAGE]
        genre = model.genre_id
        rows = [
            self._title_row(item, items) if at < own else self._found_row(item)
            for at, item in enumerate(shown, start)
        ]
        title = next((g.title for g in model.genres() if g.id == genre), "")
        message: dict = {
            "t": "library",
            "section": model.section,
            "genre": self._key(genre),
            "title": title[:TITLE_CHARS],
            "count": len(found),
            "find": find,
            "page": page,
            "pages": _pages(len(found), LIBRARY_PAGE),
            "items": rows,
            "loading": items is None and not self._failed,
            "searching": searching,
        }
        if items is None and self._failed:
            message.update(self._failure_note())
        signature = (
            model.section,
            genre,
            message["pages"],
            message["loading"],
            searching,
            self._failed,
            self._failure,
            tuple(title_of(i) for i in shown),
        )
        return message, signature

    # ---- 2.9.7: the Recordings section ----------------------------------------------------

    def _rec_split(self, entries: list) -> tuple[list, list, list]:
        """What records now, what waits for a stream, the airings to come (not the rows of
        buttons alone); an airing that records or waits now isn't listed again (it shows once)."""
        now = [e for e in entries if e.title and e.section == desk.NOW and e.key.startswith("rec:")]
        waiting = [
            e for e in entries if e.title and e.section == desk.NOW and e.key.startswith("wait:")
        ]
        taken = {e.key[len("rec:sched:") :] for e in now if e.key.startswith("rec:sched:")}
        taken |= {e.key[len("wait:") :] for e in waiting}
        coming = [
            e
            for e in entries
            if e.title and e.section == desk.COMING and e.key.partition(":")[2] not in taken
        ]
        return now, waiting, coming

    def _rec_coming(self, entries: Optional[list] = None) -> list:
        """Coming up's full list: what records now, what waits, then the airings."""
        now, waiting, coming = self._rec_split(self._rec_entries() if entries is None else entries)
        return now + waiting + coming

    def _rec_genres_page(self, page: int, unchanged: Optional[tuple] = None) -> tuple[dict, tuple]:
        library, find = self._rec_library, self._find()
        entries = self._rec_entries()
        coming = self._rec_coming(entries)
        first: dict = {"id": self._key(rl.COMING), "title": translate(rl.COMING_TEXT)}
        if coming:
            first["count"] = len(coming)
        rows = [first]
        found: list[dict] = []
        if library is not None:
            for genre in library.rail(find):
                if genre.id == rl.ALL or genre.id.startswith(rl.CHANNEL_PREFIX):
                    rows.append(self._genre(genre))
            if find.strip():
                found = library.items(rl.ALL, find)
        shown = found[page * LIBRARY_PAGE : (page + 1) * LIBRARY_PAGE]
        with_home = page == 0 and not find.strip()
        recorded = library.items(rl.ALL) if with_home and library is not None else []
        # what it shows, from the desk's entries and the files (no rows built, no handles
        # issued): a push with nothing new costs the phone none of the handles it holds
        signature: tuple = (
            RECORDINGS,
            tuple((r.get("id"), r["title"], r.get("count")) for r in rows),
            tuple(self._item_mark(i) for i in shown),
            len(found),
        )
        if with_home:  # not its clock: the phone counts the time
            signature += (
                tuple(_entry_mark(e) for e in coming),
                tuple(self._item_mark(i) for i in recorded[:HOME_RECENT]),
                len(recorded),
            )
        if unchanged is not None and signature == unchanged:
            return {}, signature
        message: dict = {
            "t": "genres",
            "section": RECORDINGS,
            "find": find,
            "page": page,
            "pages": _pages(len(found), LIBRARY_PAGE),
            "rows": rows if page == 0 else [],
            "titles": [self._recording_row(item, found) for item in shown],
            "found": len(found),
            "loading": False,
            "searching": False,
        }
        if with_home:
            message["home"] = self._rec_home(entries, recorded)
        return message, signature

    def _item_mark(self, item: dict) -> tuple:
        """What a recording's row or card shows: its title, its badges (length, NEW), how far it
        was watched."""
        library = self._rec_library
        if library is None:
            return (title_of(item),)
        progress = library.progress(item)
        return (
            title_of(item),
            tuple(library.badges(item)[:2]),
            None if progress is None else round(progress, 3),
        )

    def _rec_home(self, entries: list, recorded: list) -> dict:
        """The Recordings home, as the desktop's Tonight: what records now (4 at most, once:
        its airing isn't listed again; the rest stay as rows at Coming up's head), what waits
        for a stream and the next airings, the latest recordings."""
        now, waiting, coming = self._rec_split(entries)
        rows = now[HOME_NOW:] + waiting + coming
        return {
            "now": [self._now_row(e) for e in now[:HOME_NOW]],
            "coming": [self._listed_airing(e) for e in rows[:HOME_COMING]],
            "more": max(0, len(rows) - HOME_COMING),
            "coming_key": self._key(rl.COMING),
            "recent": [self._recording_row(i, recorded) for i in recorded[:HOME_RECENT]],
            "recorded": len(recorded),
        }

    def _now_row(self, entry: Any) -> dict:
        """What records now: its row, its channel, how long it has run and its end."""
        row = self._airing_row(entry)
        row["channel"] = entry.channel[:TITLE_CHARS]
        row["elapsed_s"] = round(time.monotonic() - entry.since) if entry.since else 0
        row["until"] = entry.stop
        return row

    def _listed_airing(self, entry: Any) -> dict:
        """Coming up's full list: each airing as the home's row; what records now also with how
        long it has run and its end (the phone's warm row draws its line)."""
        row = self._coming_row(entry)
        if entry.key.startswith("rec:"):
            row["elapsed_s"] = round(time.monotonic() - entry.since) if entry.since else 0
            row["until"] = entry.stop
        return row

    def _coming_row(self, entry: Any) -> dict:
        """An airing to come: its time and day apart (the phone draws them as the TV's thin
        numerals), its kind."""
        row = self._airing_row(entry)
        moment = datetime.fromtimestamp(entry.start) if entry.start else None
        row.update(
            channel=entry.channel[:TITLE_CHARS],
            time=moment.strftime("%H:%M") if moment else "",
            day=i18n.upper(_short_day(moment)) if moment else "",
            start=entry.start,
            stop=entry.stop,
            kind=i18n.upper(entry.status) if entry.status else "",
        )
        return row

    def _rec_titles_page(self, page: int, unchanged: Optional[tuple] = None) -> tuple[dict, tuple]:
        library, find, genre = self._rec_library, self._find(), self._rec_genre
        if genre == rl.COMING:
            listed: list = self._rec_coming()
            title = translate(rl.COMING_TEXT)
        else:
            listed = library.items(genre, find) if library is not None else []
            title = genre[len(rl.CHANNEL_PREFIX) :] if genre.startswith(rl.CHANNEL_PREFIX) else ""
            title = title or translate(desk.ALL_TEXT)
        shown = listed[page * LIBRARY_PAGE : (page + 1) * LIBRARY_PAGE]
        marks = (  # what it shows, before any row or handle is made (see the genres')
            tuple(_entry_mark(e) for e in shown)
            if genre == rl.COMING
            else tuple(self._item_mark(i) for i in shown)
        )
        signature = (RECORDINGS, genre, len(listed), marks)
        if unchanged is not None and signature == unchanged:
            return {}, signature
        if genre == rl.COMING:  # 2.9.7: as the home's rows; what records now with its end
            rows = [self._listed_airing(entry) for entry in shown]
        else:
            rows = [self._recording_row(item, listed) for item in shown]
        message: dict = {
            "t": "library",
            "section": RECORDINGS,
            "genre": self._key(genre),
            "title": title[:TITLE_CHARS],
            "count": len(listed),
            "find": find,
            "page": page,
            "pages": _pages(len(listed), LIBRARY_PAGE),
            "items": rows,
            "loading": False,
            "searching": False,
        }
        return message, signature

    def _recording_row(self, item: dict, items: Optional[list]) -> dict:
        """A recording: it plays on the phone (or the TV), as a film does."""
        library = self._rec_library
        title, under = library.caption(item) if library is not None else (title_of(item), "")
        row: dict[str, Any] = {
            "id": self.handles.issue("title", (item, "recording", items)),
            "title": title[:TITLE_CHARS],
            "sub": under[:TITLE_CHARS],
            "plays": True,
            "ch": str(item.get("_channel") or "")[:TITLE_CHARS],  # its tile's colour
            "tint": tint(str(item.get("_channel") or "")),  # 2.9.7: as the TV's
            "hue": round(card_hue(str(item.get("_channel") or "")), 3),  # its card's
        }
        if library is not None:  # the desktop tile's badges: its length, NEW
            length, new = library.badges(item)[:2]
            if length:
                row["len"] = length
            if new:
                row["badge"] = {"text": new, "tone": "accent"}
        progress = library.progress(item) if library is not None else None
        if progress is not None:
            row["progress"] = round(progress, 3)
        return row

    def _airing_row(self, entry: Any) -> dict:
        """An airing (or what records now): its time and channel, and the actions it allows
        here, pressed through its handle."""
        acts = [
            {"do": b.name, "label": b.label, "danger": b.style == desk.DANGER}
            for b in entry.buttons
            if b.enabled and b.name in PHONE_ACTIONS
        ]
        allowed = tuple(act["do"] for act in acts)
        when = desk.short_when(entry.start) if entry.start else ""
        row: dict[str, Any] = {
            "id": self.handles.issue("desk", (entry.key, allowed)),
            "title": entry.title[:TITLE_CHARS],
            "sub": " · ".join(part for part in (when, entry.channel) if part)[:TITLE_CHARS],
            "acts": acts,
            "ch": entry.channel[:TITLE_CHARS],  # its tile's colour
            "tint": tint(entry.channel),  # 2.9.7: as the TV's
        }
        if self._rec_library is not None and entry.status:  # the desktop tile's status badge
            _when, text, tone = self._rec_library.badges(rl.desk_tile(entry))
            row["badge"] = {"text": text, "tone": tone}
        return row

    def recordings_changed(self) -> None:
        """The recordings or the recorder's rows changed: a Recordings view shown comes again."""
        if self._view is not None and self._view[1] == RECORDINGS:
            self._settle.start()

    # ---- past the level shown: the desktop Library's search --------------------------------

    def _everywhere(self, find: str) -> tuple[list[Hit], bool]:
        """The desktop search's films or series (the section shown) at every provider for
        `find`, the shown provider's first, and whether they are still on their way: meanwhile
        the shown provider's own (a large section's found by a worker)."""
        if not find.strip():
            return [], False
        searcher = self._searcher
        if searcher is not None and searcher.query != find and self._claiming:
            searcher.set_query(find)  # (another search may hold it: the phone's Search, say)
        following = searcher is not None and searcher.query == find  # every provider's follow
        if not following or searcher.searching or searcher.hits is None:
            local = self.model.find_titles(find)  # the shown provider's, meanwhile
            return local or [], following or local is None
        words = fold(find).split()
        section = self.model.section
        hits = [
            hit
            for hit in searcher.hits or []
            if hit.section == section and all(w in fold(hit.title) for w in words)
        ]
        shown = _shown(self._catalog)
        if shown and shown != ALL_PROVIDERS:
            hits.sort(key=lambda hit: hit.provider != shown)  # stable: each keeps its order
        return hits, bool(searcher.searching)

    # ---- loads landing later ---------------------------------------------------------------

    def _on_model_changed(self) -> None:
        if self._failed:
            titles_view = self._view is not None and self._view[0] == "titles"
            recovered = self.model.items() is not None if titles_view else bool(self.model.ready)
            if recovered:
                self._failed, self._failure = False, ""
        self._changed()

    def _changed(self) -> None:
        if self._asked:
            self._settle.start()

    def _on_failed(self, message: str) -> None:
        if message == PROVIDER_LOADING_MESSAGE:
            return  # the model asks again once the provider is ready (or its setup fails)
        self._failed, self._failure = True, message
        self._settle.start()

    def _on_provider_failed(self, name: str, message: str) -> None:
        """2.16: the provider shown failed to set up (a server out of reach): its lists never
        come; the page says so. With every provider, the others' still come."""
        if self._asked and not self._catalog.all_providers() and name == _shown(self._catalog):
            self._on_failed(message)

    def _push(self) -> None:
        recordings = self._view is not None and self._view[1] == RECORDINGS
        if not recordings and self._view is not None and self._view[0] == "titles" and self._wanted:
            self._choose_wanted()  # the genre asked for is listed now
            self._view = (*self._view[:2], self.model.genre_id, self._view[3])
        message, signature = self._answer(self._anchor, unchanged=self._shown)
        if signature != self._shown:
            self._shown = signature
            self._send(message)


def _entry_mark(entry: Any) -> tuple:
    """2.9.7: what a recorder's row shows the phone (its title, time, status, the actions it
    offers), not its clock."""
    actions = tuple(b.name for b in entry.buttons if b.enabled and b.name in PHONE_ACTIONS)
    return (entry.key, entry.title, entry.start, entry.status, actions)


def _shown(catalog: Any) -> str:
    """The provider `catalog` shows (ALL_PROVIDERS for all of them)."""
    source = getattr(catalog, "source", None)
    return str(source() if callable(source) else catalog.current_provider_name())


def _source_key(name: str) -> str:
    """2.16: a provider's key (or All providers'), as the phone names it: the same in every
    session."""
    return stable_key(f"source:{name}")


def _source_named(key: str, names: list[str]) -> Optional[str]:
    """The provider (or ALL_PROVIDERS) of the phone's `key`; None for none of them."""
    return next((name for name in [ALL_PROVIDERS, *names] if _source_key(name) == key), None)


def _source_title(name: str) -> str:
    return (translate(ALL_PROVIDERS_TITLE) if name == ALL_PROVIDERS else name)[:TITLE_CHARS]


def _short_day(moment: datetime) -> str:
    """2.9.7: a day as the app's language shortens it ("Fri")."""
    from PySide6.QtCore import QLocale

    return str(i18n.app_locale().dayName(moment.isoweekday(), QLocale.FormatType.ShortFormat))
