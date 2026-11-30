"""A phone's Library (ui/remote_library.py): a section's genres, then a genre's titles, a page at
a time, each found by the find box; from its own LibraryModel over the TV's cache, so browsing on
the phone leaves the TV's Library where it is and sorts nothing the TV sorted."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication, QObject, Signal
from test_library_model import FakeCatalog, OnThreads, history, make_config, movie, resume
from timer_fixtures import pause, wait_until

from services import library
from services.catalog import PROVIDER_LOADING_MESSAGE
from services.jobs import JobRunner
from services.library import LibraryCache, LibraryModel
from services.provider_ids import ALL_PROVIDERS
from services.remote.protocol import MAX_MESSAGE
from services.search import Hit
from services.watch_state import WatchState
from ui.remote_library import GENRES_PAGE, LIBRARY_PAGE, SETTLE_MS, PhoneLibrary

SETTLE_WAIT_MS = SETTLE_MS + 150  # a push, had there been one

FRAME = 65535


def catalog_with(count=120):
    titles = [movie(i, year="1998", cmd=f"http://example.invalid/{i}") for i in range(count)]
    return FakeCatalog(
        {"movies": [("1", "Drama", count), ("2", "Comedy", 1)], "series": [("9", "Crime", 1)]},
        {("movies", "1"): titles, ("movies", "2"): [movie(500, "Comedy one")]},
    )


class FakeSearcher(QObject):
    """The desktop Library's SearchSession as the phone's Library uses it."""

    changed = Signal()

    def __init__(self):
        super().__init__()
        self.query, self.hits, self.searching, self.asked = "", None, False, []

    def set_query(self, text):
        self.query, self.searching = text, True
        self.asked.append(text)

    def land(self, hits):
        self.hits, self.searching = hits, False
        self.changed.emit()


class PhoneLibraryTests(unittest.TestCase):
    def setUp(self):
        self.catalog = catalog_with()
        self.config = make_config()
        self.sent = []
        self.cache = LibraryCache()
        self.library = self.make()

    def make(self, pictures=None):
        library = PhoneLibrary(
            self.catalog,
            self.config,
            WatchState(self.config),
            self.sent.append,
            cache=self.cache,
            pictures=pictures,
        )
        self.addCleanup(library.deleteLater)
        return library

    def ready(self, section="movies"):
        self.catalog.sectionReady.emit(section)

    def last(self, kind=None):
        found = [m for m in self.sent if kind is None or m["t"] == kind]
        return found[-1] if found else None

    def genre_keys(self):
        return {g["title"]: g["id"] for g in self.last("genres")["rows"] if "id" in g}

    def opened(self):
        self.library.genres("movies", 0, "")
        self.ready()
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        return self.genre_keys()

    def test_genres_load_then_arrive(self):
        self.library.genres("movies", 0, "")
        self.assertIn(("section", "movies"), self.catalog.requests)
        self.assertTrue(self.last("genres")["loading"])
        self.ready()
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        rows = self.last("genres")["rows"]
        self.assertEqual([g["title"] for g in rows], ["Drama", "Comedy"])
        self.assertEqual(rows[0]["count"], 120)
        self.assertNotIn(rows[0]["id"], ("1", "2"))  # the phone sees keys, not genre ids

    def test_keys_hold_across_reconnects(self):
        comedy = self.opened()["Comedy"]  # not the first genre, which an unknown key gets
        again = self.make()  # the phone reconnected: a new session, a new Library
        again.titles("movies", comedy, 0, "")  # a key from before, without listing genres first
        self.ready()
        self.assertTrue(wait_until(lambda: self.last("library")["items"]))
        message = self.last("library")
        self.assertEqual((message["genre"], message["title"]), (comedy, "Comedy"))

    def test_an_answer_carries_its_asks_number_and_a_push_none(self):
        self.library.genres("movies", 0, "", 7)
        self.assertEqual(self.last("genres")["n"], 7)
        self.ready()  # the lists arrive: QiTV sends the page again, of itself
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        self.assertNotIn("n", self.last("genres"))

    def test_find_searches_the_genres(self):
        self.opened()
        self.library.genres("movies", 0, "com")
        self.assertEqual([g["title"] for g in self.last("genres")["rows"]], ["Comedy"])

    def test_finding_genres_finds_titles_too_as_the_desktop_search_does(self):
        self.opened()
        self.library.genres("movies", 0, "comedy")
        message = self.last("genres")
        self.assertEqual([g["title"] for g in message["rows"]], ["Comedy"])
        self.assertEqual([t["title"] for t in message["titles"]], ["Comedy one"])
        self.library.genres("movies", 0, "one comedy")  # every word, in any order
        self.assertEqual([t["title"] for t in self.last("genres")["titles"]], ["Comedy one"])
        kind, (item, item_kind, _genre) = self.library.handles.get(
            self.last("genres")["titles"][0]["id"]
        )
        self.assertEqual((kind, item["name"], item_kind), ("title", "Comedy one", "movie"))

    def test_a_found_series_is_a_series_while_an_episode_is_in_progress(self):
        series = {"id": "s1", "name": "Harbour Watch"}
        self.catalog.item_map[("series", "9")] = [series]
        episode = {"id": "e1", "name": "Harbour Watch 1x01", "series_name": "Harbour Watch"}
        history(self.config, episode, "episode")
        resume(self.config, episode, "episode")
        self.library.genres("series", 0, "")
        self.ready("series")
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        self.assertEqual(self.library.model.genre_id, library.CONTINUE)  # the shelf it sits on
        self.library.genres("series", 0, "watch")
        found = self.last("genres")["titles"]
        self.assertEqual([t["title"] for t in found], ["Harbour Watch"])
        kind, (item, item_kind, _genre) = self.library.handles.get(found[0]["id"])
        self.assertEqual((item["id"], item_kind), ("s1", "series"))

    def test_found_titles_come_a_page_at_a_time_the_first_word_first(self):
        self.catalog.item_map[("movies", "2")].append(movie(501, "Old movie"))
        self.opened()
        self.library.genres("movies", 0, "movie")
        message = self.last("genres")
        self.assertEqual(message["found"], 121)
        self.assertEqual((len(message["titles"]), message["pages"]), (LIBRARY_PAGE, 3))
        self.assertEqual(message["titles"][0]["title"], "Movie 0")  # starts with the word
        self.library.genres("movies", 2, "movie")
        last = self.last("genres")
        self.assertEqual(last["rows"], [])  # the genres came with the first page
        self.assertEqual(last["titles"][-1]["title"], "Old movie")  # only has the word

    def test_one_letter_finds_genres_only(self):
        self.opened()
        self.library.genres("movies", 0, "c")
        message = self.last("genres")
        self.assertEqual([g["title"] for g in message["rows"]], ["Comedy"])
        self.assertEqual(message["titles"], [])

    def test_a_genres_titles_a_page_at_a_time(self):
        drama = self.opened()["Drama"]
        self.library.titles("movies", drama, 0, "")
        message = self.last("library")
        self.assertEqual((message["genre"], message["title"]), (drama, "Drama"))
        self.assertEqual((message["count"], message["pages"]), (120, 3))
        self.assertEqual(len(message["items"]), LIBRARY_PAGE)
        first = message["items"][0]
        self.assertEqual((first["title"], first["sub"]), ("Movie 0", "1998"))
        self.library.titles("movies", drama, 2, "")
        self.assertEqual(len(self.last("library")["items"]), 20)
        self.assertNotIn("http", json.dumps(self.sent))

    def test_find_searches_the_whole_genre(self):
        drama = self.opened()["Drama"]
        self.library.titles("movies", drama, 0, "movie 11")
        titles = [i["title"] for i in self.last("library")["items"]]
        self.assertEqual(titles, ["Movie 11"] + [f"Movie {i}" for i in range(110, 120)])

    def test_typing_folds_the_genres_titles_once(self):
        drama = self.opened()["Drama"]
        self.library.titles("movies", drama, 0, "")
        with mock.patch.object(library, "fold", wraps=library.fold) as spy:
            self.library.titles("movies", drama, 0, "movie 1")
            folded = spy.call_count
            self.library.titles("movies", drama, 0, "movie 11")
        self.assertGreaterEqual(folded, 120)
        self.assertLessEqual(spy.call_count - folded, 3)  # the find and lookups, not 120 titles

    def test_browsing_leaves_the_tvs_library_alone(self):
        tv = LibraryModel(self.catalog, self.config, WatchState(self.config), cache=self.cache)
        self.addCleanup(tv.deleteLater)
        tv.set_section("movies")
        self.ready()
        tv.select_genre("2")
        keys = self.opened()
        self.library.titles("movies", keys["Drama"], 0, "")
        self.library.genres("series", 0, "")
        self.ready("series")
        self.assertEqual((tv.section, tv.genre_id), ("movies", "2"))

    def test_the_tvs_sorted_genre_is_not_sorted_again(self):
        tv = LibraryModel(self.catalog, self.config, WatchState(self.config), cache=self.cache)
        self.addCleanup(tv.deleteLater)
        tv.set_section("movies")
        self.ready()
        tv.select_genre("1")
        tv.set_sort(library.Sort.AZ)
        tv.items()
        drama = self.opened()["Drama"]
        self.library.model.set_sort(library.Sort.AZ)
        with mock.patch.object(library, "_az_key", wraps=library._az_key) as spy:
            self.library.titles("movies", drama, 0, "")
        self.assertEqual(spy.call_count, 0)

    def test_continue_comes_first_with_its_progress(self):
        watched = movie(3)
        history(self.config, watched, "movie")
        resume(self.config, watched, "movie", pos=600_000, dur=6_000_000)
        keys = self.opened()
        self.assertEqual(next(iter(keys)), "Continue")
        self.library.titles("movies", "", 0, "")  # "": the first shelf
        message = self.last("library")
        self.assertEqual(message["title"], "Continue")
        [item] = message["items"]
        self.assertAlmostEqual(item["progress"], 0.1)

    def test_provider_headings_are_not_genres(self):
        self.catalog.group_list["movies"].insert(0, ("h", "Provider A", None))
        self.catalog.headers = {"h"}
        self.opened()
        self.assertEqual(self.last("genres")["rows"][0], {"title": "Provider A", "header": True})

    def test_nothing_changed_nothing_pushed(self):
        self.opened()
        count = len(self.sent)
        self.library.model.changed.emit()
        for _ in range(5):
            QCoreApplication.processEvents()
        self.assertFalse(wait_until(lambda: len(self.sent) > count, timeout_ms=600))

    def test_a_failed_load_says_so_and_asking_again_retries(self):
        self.catalog.group_list["movies"] = []  # nothing came
        self.library.genres("movies", 0, "")
        self.catalog.sectionFailed.emit("movies", "offline")
        self.assertTrue(wait_until(lambda: self.last("genres").get("failed")))
        before = self.catalog.requests.count(("section", "movies"))
        self.library.genres("movies", 0, "")
        self.assertEqual(self.catalog.requests.count(("section", "movies")), before + 1)

    def test_a_tap_finds_the_title_and_its_genre(self):
        drama = self.opened()["Drama"]
        self.library.titles("movies", drama, 0, "")
        first = self.last("library")["items"][0]
        kind, (item, item_kind, genre_items) = self.library.handles.get(first["id"])
        self.assertEqual((kind, item["name"], item_kind), ("title", "Movie 0", "movie"))
        self.assertEqual(len(genre_items), 120)

    def test_rows_say_which_titles_play_a_series_not(self):
        """Watching on the phone, a film or an episode plays there; a series opens its seasons
        on the TV: its row says it doesn't play."""
        drama = self.opened()["Drama"]
        self.library.titles("movies", drama, 0, "")
        self.assertTrue(self.last("library")["items"][0]["plays"])
        series = {"id": "s1", "name": "Harbour Watch"}
        self.catalog.item_map[("series", "9")] = [series]
        self.library.genres("series", 0, "")
        self.ready("series")
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        self.library.genres("series", 0, "harbour")
        [found] = self.last("genres")["titles"]
        self.assertNotIn("plays", found)

    def test_a_films_card_carries_its_hue(self):  # 2.9.7: the Library's generated card
        from ui.library.poster_grid import card_hue

        film = {"id": "m1", "name": "Salt Roads"}
        self.assertEqual(
            self.library._title_row(film, None, "movie")["hue"], round(card_hue("Salt Roads"), 3)
        )

    def test_a_recording_plays_on_the_phone_one_to_come_not(self):
        """2.8: a recording plays where the phone watches (from QiTV's home door); a scheduled
        one is still to come."""
        recording = {"id": "recording:a.ts", "name": "News", "_recording": True}
        scheduled = {"id": "scheduled:1", "name": "News", "_scheduled": True}
        self.assertTrue(self.library._title_row(recording, None)["plays"])
        self.assertNotIn("plays", self.library._title_row(scheduled, None))

    def with_searcher(self):
        searcher = FakeSearcher()
        made = PhoneLibrary(
            self.catalog,
            self.config,
            WatchState(self.config),
            self.sent.append,
            cache=self.cache,
            searcher=searcher,
        )
        self.addCleanup(made.deleteLater)
        return made, searcher

    def test_a_find_goes_on_with_every_providers_films_the_shown_ones_first(self):
        """The desktop Library's search: every provider's films (not their series), the
        provider shown first; the shown provider's own meanwhile, found at once."""
        made, searcher = self.with_searcher()
        made.genres("movies", 0, "")
        self.ready()
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        made.genres("movies", 0, "comedy")
        meanwhile = self.last("genres")
        self.assertEqual(searcher.asked, ["comedy"])
        self.assertTrue(meanwhile["searching"])
        self.assertEqual([t["title"] for t in meanwhile["titles"]], ["Comedy one"])
        theirs = movie(9, "Comedy nights", _provider="Q")
        mine = movie(500, "Comedy one", _provider="P")
        show = {"id": "s9", "name": "Comedy hour", "_provider": "Q"}
        searcher.land(
            [
                Hit("Q", "movies", "Comedy nights", theirs),
                Hit("Q", "series", "Comedy hour", show),
                Hit("P", "movies", "Comedy one", mine),
            ]
        )

        def titles():
            message = self.last("genres")
            return None if message["searching"] else [t["title"] for t in message["titles"]]

        self.assertTrue(wait_until(lambda: titles() == ["Comedy one", "Comedy nights"]))

    def test_a_find_in_a_genre_goes_on_past_it(self):
        made, searcher = self.with_searcher()
        made.genres("movies", 0, "")
        self.ready()
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        keys = {g["title"]: g["id"] for g in self.last("genres")["rows"] if "id" in g}
        made.titles("movies", keys["Comedy"], 0, "comedy")
        theirs = movie(9, "Comedy nights", _provider="Q")
        own = self.catalog.item_map[("movies", "2")][0]
        searcher.land(
            [Hit("P", "movies", "Comedy one", own), Hit("Q", "movies", "Comedy nights", theirs)]
        )

        def found():
            message = self.last("library")
            return None if message["searching"] else [t["title"] for t in message["items"]]

        self.assertTrue(wait_until(lambda: found() == ["Comedy one", "Comedy nights"]))
        self.assertEqual(self.last("library")["count"], 2)
        kind, (item, item_kind, _genre) = made.handles.get(self.last("library")["items"][1]["id"])
        self.assertEqual((item["name"], item_kind), ("Comedy nights", "movie"))

    def test_a_push_never_takes_the_search_back(self):
        """The quiet search took the shared search: the Library's find, pushing what landed,
        leaves it be and shows its own provider's meanwhile."""
        made, searcher = self.with_searcher()
        made.genres("movies", 0, "")
        self.ready()
        self.assertTrue(wait_until(lambda: not self.last("genres")["loading"]))
        made.genres("movies", 0, "comedy")
        searcher.set_query("dune")  # the phone's Search, meanwhile
        searcher.land([])
        QCoreApplication.processEvents()
        self.assertTrue(wait_until(lambda: searcher.asked == ["comedy", "dune"]))
        pause(400)
        self.assertEqual(searcher.asked, ["comedy", "dune"])
        self.assertEqual([t["title"] for t in self.last("genres")["titles"]], ["Comedy one"])

    def test_a_title_carries_its_pictures_token_when_the_phone_is_given_one(self):
        asked = []

        def pictures(item, kind):
            asked.append(kind)
            return "T" * 22

        self.library = self.make(pictures)
        drama = self.opened()["Drama"]
        self.library.titles("movies", drama, 0, "")
        rows = self.last("library")["items"]
        self.assertTrue(rows and all(row["img"] == "T" * 22 for row in rows))
        self.assertEqual(set(asked), {"movie"})
        self.library = self.make(lambda item, kind: "")  # none for it (through the relay)
        self.library.titles("movies", drama, 0, "")
        self.assertTrue(self.last("library")["items"])
        self.assertFalse(any("img" in row for row in self.last("library")["items"]))

    def test_the_largest_pages_fit_a_frame_in_any_script(self):
        long = "字" * 300  # 3 bytes a letter; titles are cut to what a row shows
        self.library = self.make(lambda item, kind: "T" * 24)  # a picture's token on every row
        titles = [movie(i, f"{long}{i}", year=long) for i in range(120)]
        genres = [(str(i), f"{long}{i}", 120) for i in range(200)]
        self.catalog.group_list["movies"] = genres
        for gid, _title, _count in genres:
            self.catalog.item_map[("movies", gid)] = titles
        keys = self.opened()
        self.library.genres("movies", 1, "字字")  # 100 genres and 50 titles at once
        genres_page = self.last("genres")
        self.library.titles("movies", next(iter(keys.values())), 0, "")
        for message in (genres_page, self.last("library")):
            encoded = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
            self.assertLessEqual(len(encoded), MAX_MESSAGE, message["t"])
        self.assertEqual(len(genres_page["rows"]), GENRES_PAGE)
        self.assertEqual(len(genres_page["titles"]), LIBRARY_PAGE)

    def test_a_finds_genres_past_the_first_hundred_come_a_page_at_a_time(self):
        """The genres a find matches 100 a page, the titles it finds 50 a page after them: the
        page where the genres end begins them."""
        genres = [(str(i), f"Drama {i}", 1) for i in range(160)]
        self.catalog.group_list["movies"] = genres
        for gid, _title, _count in genres:
            self.catalog.item_map[("movies", gid)] = [movie(int(gid), f"Drama film {gid}")]
        self.opened()
        pages = []
        for page in range(5):
            self.library.genres("movies", page, "drama")
            pages.append(self.last("genres"))
        self.assertEqual(pages[0]["found"], 160)
        self.assertEqual([m["pages"] for m in pages], [5] * 5)
        rows = [g["title"] for m in pages for g in m["rows"]]
        self.assertEqual(rows, [f"Drama {i}" for i in range(160)])
        self.assertEqual((len(pages[0]["rows"]), pages[0]["titles"]), (GENRES_PAGE, []))
        self.assertEqual(len(pages[1]["titles"]), LIBRARY_PAGE)  # with the last genres
        titles = [t["title"] for m in pages for t in m["titles"]]
        self.assertEqual(sorted(titles), sorted(f"Drama film {i}" for i in range(160)))

    def test_many_genres_come_a_page_at_a_time_inside_a_frame(self):
        many = [(str(i), f"Genre {i} " + "x" * 200, 1) for i in range(450)]
        self.catalog.group_list["movies"] = many
        self.opened()
        message = self.last("genres")
        self.assertEqual((len(message["rows"]), message["pages"]), (GENRES_PAGE, 5))
        self.assertLess(len(json.dumps(message, ensure_ascii=False).encode()), FRAME // 2)


class TypedCatalog(FakeCatalog):
    """A catalog whose providers' entries say which sections they have (P and Q films and
    series, R a playlist's live channels alone), and which reports a failed setup."""

    providerFailed = Signal(str, str)
    SECTIONS = {"P": ["live", "movies", "series"], "Q": ["movies", "series"], "R": ["live"]}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.names = ["P", "Q", "R"]
        self.chosen = []  # what select_provider was asked for

    def sections_of(self, name):
        return list(self.SECTIONS.get(name, []))

    def sections(self):
        if self.mixed:
            return ["live", "movies", "series"]
        return self.sections_of(self.name)

    def source(self):
        return ALL_PROVIDERS if self.mixed else self.name

    def select_provider(self, name):
        self.chosen.append(name)
        self.mixed = name == ALL_PROVIDERS
        if not self.mixed:
            self.name = name


def source_key(rows, title):
    return next(row["id"] for row in rows if row["title"] == title)


class ProviderLevelTests(unittest.TestCase):
    """2.16: with two providers or more that have films or series, the providers are a level
    above the genres: All providers, then each, the one shown marked. A choice goes through the
    phone's own catalog: the TV's Library stays where it is."""

    def setUp(self):
        groups = {"movies": [("1", "Drama", 2)], "series": [("9", "Crime", 1)]}
        self.tv = TypedCatalog(groups, {("movies", "1"): [movie(1), movie(2)]})
        self.own = TypedCatalog(groups, {("movies", "1"): [movie(1), movie(2)]})
        self.config = make_config()
        self.sent = []
        self.made = []
        self.library = PhoneLibrary(
            self.tv,
            self.config,
            WatchState(self.config),
            self.sent.append,
            cache=LibraryCache(),
            own=self.make_own,
        )
        self.addCleanup(self.library.deleteLater)

    def make_own(self):
        self.made.append(self.own)
        return self.own

    def last(self, kind):
        return [m for m in self.sent if m["t"] == kind][-1]

    def test_the_providers_with_films_or_series_all_providers_first(self):
        self.library.sources(3)
        message = self.last("libsources")
        self.assertEqual(message["n"], 3)
        rows = message["rows"]
        self.assertEqual([row["title"] for row in rows], ["All providers", "P", "Q"])  # not R
        self.assertEqual([row.get("on", False) for row in rows], [False, True, False])
        self.assertEqual(len({row["id"] for row in rows}), 3)
        self.assertNotIn("P", rows[1]["id"])  # a key, naming nothing

    def test_the_genres_say_there_is_a_level_above_and_which_provider_they_are(self):
        self.library.genres("movies", 0, "")
        message = self.last("genres")
        self.assertEqual((message["pick"], message["source"]), (True, "P"))
        self.library.genres("recordings", 0, "")  # every provider's: no level above
        self.assertNotIn("pick", self.last("genres"))

    def test_one_provider_with_films_has_no_level_above(self):
        self.tv.names = ["P", "R"]
        self.library.sources()
        self.assertEqual([row["title"] for row in self.last("libsources")["rows"]], ["P"])
        self.library.genres("movies", 0, "")
        self.assertEqual((self.last("genres")["pick"], self.last("genres")["source"]), (False, ""))

    def test_a_choice_goes_through_the_phones_own_catalog(self):
        self.library.sources()
        q = source_key(self.last("libsources")["rows"], "Q")
        self.library.genres("movies", 0, "", 5, source=q)
        self.assertEqual((self.made, self.own.chosen, self.tv.chosen), ([self.own], ["Q"], []))
        self.assertIs(self.library.catalog, self.own)
        self.assertTrue(self.library.mine)
        self.assertIn(("section", "movies"), self.own.requests)  # its own model asks it
        self.assertEqual(self.last("genres")["source"], "Q")
        self.library.sources()
        on = [row["title"] for row in self.last("libsources")["rows"] if row.get("on")]
        self.assertEqual(on, ["Q"])
        self.library.genres("movies", 0, "", source=q)  # the same again: nothing chosen again
        self.assertEqual((self.made, self.own.chosen), ([self.own], ["Q"]))

    def test_all_providers_is_every_one(self):
        self.library.sources()
        every = source_key(self.last("libsources")["rows"], "All providers")
        self.library.genres("movies", 0, "", source=every)
        self.assertEqual(self.own.chosen, [ALL_PROVIDERS])
        self.assertEqual(self.last("genres")["source"], "All providers")
        self.library.sources()
        self.assertTrue(self.last("libsources")["rows"][0].get("on"))

    def test_an_unknown_key_chooses_nothing(self):
        self.library.genres("movies", 0, "", source="gnothing")
        self.assertEqual((self.made, self.tv.chosen), ([], []))
        self.assertIs(self.library.catalog, self.tv)

    def test_a_section_the_source_lacks_shows_the_provider_that_has_it(self):
        """As the desktop Library (2.9.3): Movies of a playlist shows the one provider with
        films, or every provider when several have them; the phone's choice, not the TV's."""
        self.tv.name = "R"
        self.tv.names = ["R", "Q"]
        self.library.genres("movies", 0, "")
        self.assertEqual((self.own.chosen, self.tv.chosen), (["Q"], []))
        self.tv.names = self.own.names = ["R", "P", "Q"]
        self.own.name = "R"
        self.library.titles("series", "", 0, "")
        self.assertEqual(self.own.chosen, ["Q", ALL_PROVIDERS])


class FailedListTests(unittest.TestCase):
    """2.16: a provider whose lists fail (a server out of reach) says so on the phone, and why,
    as the desktop says it, also under Continue or My list; one still setting up shows Loading
    until it is ready or fails."""

    def setUp(self):
        self.catalog = TypedCatalog({"movies": []}, {})
        self.config = make_config()
        self.sent = []
        self.library = PhoneLibrary(
            self.catalog, self.config, WatchState(self.config), self.sent.append
        )
        self.addCleanup(self.library.deleteLater)

    def last(self):
        return [m for m in self.sent if m["t"] == "genres"][-1]

    def test_a_failed_section_says_why(self):
        self.library.genres("movies", 0, "")
        self.catalog.sectionFailed.emit("movies", "Couldn't reach the provider")
        self.assertTrue(wait_until(lambda: self.last().get("failed")))
        message = self.last()
        self.assertEqual(message["why"], "Couldn't reach the provider")
        self.assertFalse(message["loading"])
        self.assertTrue(message["pick"])  # the providers a tap away

    def test_still_setting_up_is_loading_and_its_failed_setup_says_why(self):
        self.library.genres("movies", 0, "")
        self.catalog.sectionFailed.emit("movies", PROVIDER_LOADING_MESSAGE)
        pause(SETTLE_WAIT_MS)
        self.assertTrue(self.last()["loading"])
        self.assertNotIn("failed", self.last())
        self.catalog.providerFailed.emit("Q", "Couldn't reach the provider")  # not the one shown
        pause(SETTLE_WAIT_MS)
        self.assertNotIn("failed", self.last())
        self.catalog.providerFailed.emit("P", "Couldn't reach the provider")
        self.assertTrue(wait_until(lambda: self.last().get("failed")))
        self.assertEqual(self.last()["why"], "Couldn't reach the provider")

    def test_said_under_continue_too(self):
        film = movie(7, "Salt Roads")
        history(self.config, film, "movie")
        resume(self.config, film, "movie")
        self.library.genres("movies", 0, "")
        self.catalog.sectionFailed.emit("movies", "Couldn't reach the provider")
        self.assertTrue(wait_until(lambda: self.last().get("failed")))
        self.assertEqual([row["title"] for row in self.last()["rows"]], ["Continue"])

    def test_a_why_never_carries_an_address(self):
        self.library.genres("movies", 0, "")
        self.catalog.sectionFailed.emit("movies", "Failed: http://user:pw@example.invalid/x")
        self.assertTrue(wait_until(lambda: self.last().get("failed")))
        self.assertNotIn("example.invalid", self.last()["why"])
        self.assertNotIn("pw", self.last()["why"])

    def test_a_later_load_clears_a_stale_failure_flag(self):
        self.library.genres("movies", 0, "")
        self.catalog.sectionFailed.emit("movies", "Couldn't reach the provider")
        self.assertTrue(wait_until(lambda: self.last().get("failed")))
        self.catalog.group_list["movies"] = [("1", "Drama", 1)]
        self.catalog.sectionReady.emit("movies")
        self.assertTrue(wait_until(lambda: not self.last().get("failed")))
        self.assertFalse(self.library._failed)
        self.assertEqual(self.library._failure, "")


class UnreachableProviderTests(unittest.TestCase):
    """2.16, the owner's: the provider the TV's Library shows can't be reached (its setup and
    its lists fail, real catalogs): the phone's Library says so, and why; it said Loading for
    ever before (its model never hears a failed setup)."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_the_phone_says_the_provider_cannot_be_reached(self):
        import tempfile

        from job_fixtures import ImmediateRunner
        from mixed_fixtures import DEMO, HARBOR, live_content, mixed_config, shut_hub
        from test_browsed_catalog import FakeEpg, ScriptedFactory
        from test_catalog_service import FakeWorker

        from services.browsed_catalog import BrowsedCatalog
        from services.catalogs import Catalogs

        class Unreachable(ScriptedFactory):
            def xtream(self, *args):
                return FakeWorker(fail="Couldn't reach the provider")

        directory = tempfile.TemporaryDirectory(prefix="qitv-unreachable-")
        self.addCleanup(directory.cleanup)
        config, registry = mixed_config(
            directory.name, [DEMO, HARBOR], {"Demo TV": live_content(["A"], {"News": [0]})}
        )
        self.addCleanup(registry._cache_writer.shutdown, wait=True)
        factory = Unreachable()
        factory.fail_setup("Harbor IPTV", "Couldn't reach the provider")
        catalogs = Catalogs(
            config,
            registry,
            runner=ImmediateRunner(),
            factory=factory,
            make_epg=lambda manager: FakeEpg(manager._pinned_provider),
        )
        self.addCleanup(shut_hub, catalogs)
        config.selected_provider_name = "Demo TV"
        config.library_provider_name = "Harbor IPTV"
        view = BrowsedCatalog(
            catalogs,
            config,
            source_key="library_provider_name",
            all_key="library_all_providers",
            mix_key="library_mix",
        )
        sent = []
        library = PhoneLibrary(view, config, WatchState(config), sent.append)
        self.addCleanup(library.deleteLater)
        library.genres("movies", 0, "")
        last = lambda: [m for m in sent if m["t"] == "genres"][-1]  # noqa: E731
        self.assertTrue(wait_until(lambda: last().get("failed")))
        self.assertEqual(last()["why"], "Couldn't reach the provider")
        self.assertFalse(last()["loading"])


class BackgroundFindTests(unittest.TestCase):
    """A large section's finds are a worker's: the phone's page says it is searching, then
    comes again with what the GUI thread would have found."""

    def setUp(self):
        patch = mock.patch.object(library, "BACKGROUND_FROM", 50)
        patch.start()
        self.addCleanup(patch.stop)
        self.jobs = JobRunner()

    def made(self, jobs):
        catalog, config, sent = catalog_with(), make_config(), []
        cache = LibraryCache(jobs)
        made = PhoneLibrary(catalog, config, WatchState(config), sent.append, cache=cache)
        self.addCleanup(made.deleteLater)
        made.genres("movies", 0, "")
        catalog.sectionReady.emit("movies")
        self.assertTrue(wait_until(lambda: not last(sent, "genres")["loading"]))
        return made, sent

    def test_a_find_among_the_genres_is_a_workers(self):
        small, small_sent = self.made(None)
        phone, sent = self.made(self.jobs)
        folds = OnThreads(library.fold)
        with mock.patch.object(library, "fold", folds):
            phone.genres("movies", 0, "movie 1")
            first = last(sent, "genres")
            self.assertEqual((first["titles"], first["searching"]), ([], True))
            self.assertTrue(wait_until(lambda: last(sent, "genres")["titles"]))
        small.genres("movies", 0, "movie 1")
        self.assertEqual(titles(last(sent, "genres")), titles(last(small_sent, "genres")))
        self.assertFalse(last(sent, "genres")["searching"])
        self.assertLess(folds.gui, 10)  # the find's own words, not 121 titles

    def test_a_find_in_a_genre_is_a_workers(self):
        small, small_sent = self.made(None)
        phone, sent = self.made(self.jobs)
        for made, got in ((small, small_sent), (phone, sent)):
            drama = next(g["id"] for g in last(got, "genres")["rows"] if g["title"] == "Drama")
            made.titles("movies", drama, 0, "")
        self.assertTrue(wait_until(lambda: last(sent, "library")["items"]))
        folds = OnThreads(library.fold)
        with mock.patch.object(library, "fold", folds):
            phone.titles("movies", drama, 0, "movie 2")
            first = last(sent, "library")
            self.assertEqual((first["items"], first["searching"]), ([], True))
            self.assertTrue(wait_until(lambda: last(sent, "library")["items"]))
        small.titles("movies", drama, 0, "movie 2")
        names = [[t["title"] for t in last(got, "library")["items"]] for got in (sent, small_sent)]
        self.assertEqual(names[0], names[1])
        self.assertTrue(names[0])
        self.assertLess(folds.gui, 10)


def last(sent, kind):
    found = [m for m in sent if m["t"] == kind]
    return found[-1] if found else None


def titles(message):
    return [t["title"] for t in message["titles"]]


if __name__ == "__main__":
    unittest.main()


def rec_file(path, channel, title, start):
    return {
        "id": f"recording:{path.rsplit('/', 1)[-1]}",
        "name": title,
        "path": path,
        "added": str(int(start)),
        "_recording": True,
        "_title": title,
        "_channel": channel,
        "_provider": "Demo TV",
        "_logo": "",
        "_start": start,
        "_stop": start + 2700,
        "_size": 10,
    }


class PhoneRecordingsTests(unittest.TestCase):  # 2.9.7: the phone's Recordings section
    def setUp(self):
        from services import recording_desk as desk
        from services.recordings_library import RecordingsLibrary

        self.desk = desk
        self.config = make_config()
        self.sent = []
        files = [
            rec_file("/r/c.ts", "Harbor Sports", "Night Match", 3_000.0),
            rec_file("/r/b.ts", "Northwind News", "Evening News", 2_000.0),
            rec_file("/r/a.ts", "Northwind News", "Kitchen Stories", 1_000.0),
        ]
        self.entries = [
            desk.Entry(
                "rec:sched:x",
                desk.NOW,
                "Evening News",
                tone=desk.REC,
                status="REC",
                buttons=(desk.button(desk.WATCH), desk.button(desk.STOP, desk.DANGER)),
                channel="Northwind News",
            ),
            desk.Entry(
                "airing:t@100000",
                desk.COMING,
                "Late film",
                buttons=(desk.button(desk.EDIT), desk.button(desk.SKIP)),
                start=100_000.0,
                channel="Harbor News 24",
            ),
            desk.Entry("add:coming", desk.COMING, "", buttons=(desk.button(desk.ADD_TIMER),)),
            desk.Entry("rule:s", desk.RULES, "Kitchen Stories"),
        ]
        rec_library = RecordingsLibrary(
            lambda: files, lambda: {}, WatchState(self.config), self.config
        )
        self.library = PhoneLibrary(
            catalog_with(),
            self.config,
            WatchState(self.config),
            self.sent.append,
            rec_library=rec_library,
            rec_entries=lambda: list(self.entries),
        )
        self.addCleanup(self.library.deleteLater)

    def last(self, kind):
        return [m for m in self.sent if m["t"] == kind][-1]

    def rows(self, find=""):
        self.library.genres("recordings", 0, find)
        return self.last("genres")

    def test_its_rows_are_coming_up_all_and_each_channel(self):
        rows = [(r["title"], r.get("count")) for r in self.rows()["rows"]]
        self.assertEqual(
            rows,
            [("Coming up", 2), ("All", 3), ("Northwind News", 2), ("Harbor Sports", 1)],
        )
        self.assertEqual(self.last("genres")["section"], "recordings")

    def test_a_channels_recordings_play_and_say_when(self):
        keys = {r["title"]: r["id"] for r in self.rows()["rows"]}
        self.library.titles("recordings", keys["Northwind News"], 0, "")
        page = self.last("library")
        self.assertEqual([i["title"] for i in page["items"]], ["Evening News", "Kitchen Stories"])
        self.assertTrue(all(i["plays"] for i in page["items"]))
        self.assertTrue(page["items"][0]["sub"].startswith("Northwind News · "))
        kind, (item, item_kind, _items) = self.library.handles.get(page["items"][0]["id"])
        self.assertEqual((kind, item_kind, item["path"]), ("title", "recording", "/r/b.ts"))

    def test_coming_up_lists_airings_with_their_own_actions(self):
        keys = {r["title"]: r["id"] for r in self.rows()["rows"]}
        self.library.titles("recordings", keys["Coming up"], 0, "")
        items = self.last("library")["items"]
        self.assertEqual([i["title"] for i in items], ["Evening News", "Late film"])
        self.assertNotIn("plays", items[0])
        self.assertEqual(  # Watch (on the TV) and Stop, as the desktop's row
            items[0]["acts"],
            [
                {"do": "watch", "label": "Watch", "danger": False},
                {"do": "stop", "label": "Stop", "danger": True},
            ],
        )
        self.assertEqual(items[1]["acts"], [{"do": "skip", "label": "Skip", "danger": False}])
        self.assertEqual(
            self.library.handles.get(items[1]["id"]), ("desk", ("airing:t@100000", ("skip",)))
        )

    def test_coming_up_rows_are_the_homes_what_records_now_with_its_end(self):  # 2.9.7
        keys = {r["title"]: r["id"] for r in self.rows()["rows"]}
        self.library.titles("recordings", keys["Coming up"], 0, "")
        now, late = self.last("library")["items"]
        self.assertEqual(late["channel"], "Harbor News 24")
        self.assertRegex(late["time"], r"^\d\d:\d\d$")  # a thin numeral, the day under it
        self.assertTrue(late["day"])
        self.assertNotIn("until", late)
        self.assertEqual(now["channel"], "Northwind News")
        self.assertIn("until", now)  # the warm row's line
        self.assertIn("elapsed_s", now)

    def test_rows_carry_the_desktops_badges_and_their_channel(self):  # 2.9.7: one look
        keys = {r["title"]: r["id"] for r in self.rows()["rows"]}
        self.library.titles("recordings", keys["Coming up"], 0, "")
        now, late = self.last("library")["items"]
        self.assertEqual(now["badge"], {"text": "REC", "tone": "live"})
        self.assertEqual(now["ch"], "Northwind News")
        self.assertNotIn("badge", late)  # no status of its own: none
        self.library.titles("recordings", keys["Northwind News"], 0, "")
        first = self.last("library")["items"][0]
        self.assertEqual(first["badge"], {"text": "NEW", "tone": "accent"})
        self.assertEqual(first["len"], "45 min")
        self.assertEqual(first["ch"], "Northwind News")

    def test_cards_carry_their_hue_and_tiles_their_tint(self):  # 2.9.7
        from ui.library.poster_grid import card_hue
        from ui.remote_snapshots import tint

        keys = {r["title"]: r["id"] for r in self.rows()["rows"]}
        self.library.titles("recordings", keys["Northwind News"], 0, "")
        first = self.last("library")["items"][0]
        self.assertEqual(first["tint"], tint("Northwind News"))
        self.assertEqual(first["hue"], round(card_hue("Northwind News"), 3))
        self.library.titles("recordings", keys["Coming up"], 0, "")
        late = self.last("library")["items"][1]
        self.assertEqual(late["tint"], tint("Harbor News 24"))

    def home(self):
        return self.rows()["home"]

    def test_the_home_has_what_records_the_next_airings_and_the_latest(self):  # 2.9.7
        keys = {r["title"]: r["id"] for r in self.rows()["rows"]}
        home = self.home()
        self.assertEqual([n["title"] for n in home["now"]], ["Evening News"])
        self.assertEqual([a["do"] for a in home["now"][0]["acts"]], ["watch", "stop"])
        (late,) = home["coming"]
        self.assertEqual((late["title"], late["channel"]), ("Late film", "Harbor News 24"))
        self.assertRegex(late["time"], r"^\d\d:\d\d$")
        self.assertTrue(late["day"])
        self.assertEqual(
            [r["title"] for r in home["recent"]], ["Night Match", "Evening News", "Kitchen Stories"]
        )
        self.assertEqual((home["recorded"], home["more"]), (3, 0))
        self.assertEqual(home["coming_key"], keys["Coming up"])

    def test_a_recording_now_shows_once(self):
        desk = self.desk
        self.entries[0] = desk.Entry(
            "rec:sched:t@100000", desk.NOW, "Late film", status="REC", channel="Harbor News 24"
        )
        home = self.home()
        self.assertEqual([n["title"] for n in home["now"]], ["Late film"])
        self.assertEqual(home["coming"], [])  # its airing isn't repeated below it

    def test_many_recording_now_are_compact_rows_four_at_most(self):
        desk = self.desk
        now = [
            desk.Entry(f"rec:b{k}", desk.NOW, f"Channel {k}", channel=f"Channel {k}")
            for k in range(6)
        ]
        self.entries[:1] = now
        home = self.home()
        self.assertEqual(len(home["now"]), 4)
        # the rest stay as rows, at Coming up's head, each with its end (its Stop reachable)
        titles = [c["title"] for c in home["coming"]]
        self.assertEqual(titles, ["Channel 4", "Channel 5", "Late film"])
        self.assertIn("until", home["coming"][0])

    def test_a_recording_waiting_for_a_stream_is_no_rec_and_shows_once(self):  # 2.9.7
        desk = self.desk
        self.entries.insert(
            1,
            desk.Entry(
                "wait:t@100000",
                desk.NOW,
                "Late film",
                tone=desk.WARN,
                status="Waiting",
                buttons=(desk.button(desk.TRY_NOW, desk.ACCENT), desk.button(desk.SKIP)),
                channel="Harbor News 24",
            ),
        )
        home = self.home()
        self.assertEqual([n["title"] for n in home["now"]], ["Evening News"])  # it doesn't record
        (waiting,) = home["coming"]  # at Coming up's head; its airing isn't listed again
        self.assertEqual(waiting["kind"], "WAITING")
        self.assertEqual(waiting["badge"]["tone"], "warn")
        self.assertEqual([a["do"] for a in waiting["acts"]], ["try_now", "skip"])

    def test_coming_up_lists_a_recording_now_once(self):  # 2.9.7: as the home
        desk = self.desk
        self.entries[0] = desk.Entry(
            "rec:sched:t@100000", desk.NOW, "Late film", status="REC", channel="Harbor News 24"
        )
        keys = {r["title"]: (r["id"], r.get("count")) for r in self.rows()["rows"]}
        self.assertEqual(keys["Coming up"][1], 1)
        self.library.titles("recordings", keys["Coming up"][0], 0, "")
        self.assertEqual([i["title"] for i in self.last("library")["items"]], ["Late film"])

    def test_a_push_with_nothing_new_issues_no_handles(self):  # 2.9.7: the phone's stay good
        self.rows()
        issued = len(self.library.handles._items)
        for _ in range(3):  # the desk refreshes every 2 s while the TV shows it
            self.library._push()
        self.assertEqual(len(self.library.handles._items), issued)

    def test_a_push_resends_the_home_when_its_actions_change(self):  # 2.9.7
        import dataclasses

        desk = self.desk
        self.rows()
        sent = len(self.sent)
        self.entries[0] = dataclasses.replace(
            self.entries[0], buttons=(desk.button(desk.STOP, desk.DANGER),)
        )
        self.library._push()
        self.assertEqual(len(self.sent), sent + 1)
        self.assertEqual([a["do"] for a in self.home()["now"][0]["acts"]], ["stop"])

    def test_a_find_sends_no_home(self):
        self.assertNotIn("home", self.rows("night"))

    def test_a_find_narrows_the_channels_and_finds_recordings(self):
        message = self.rows("night")
        self.assertEqual([t["title"] for t in message["titles"]], ["Night Match"])
        self.assertTrue(message["titles"][0]["plays"])
