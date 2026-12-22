from functools import partial
from http.server import BaseHTTPRequestHandler
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from http_fixtures import ThreadingLoopbackHTTPServer
import meteorjson as orjson
import requests

from services import provider_api, workers
from services.account_check import check_xtream
from services.catalog import format_xtream_episodes, friendly_error
from services.failure_reasons import EXPIRED_MESSAGE
from services.provider_api import (
    known_http_only,
    xtream_base,
    xtream_choose_resolved_base,
    xtream_hls,
    xtream_player_api_url,
    xtream_stream_url,
    xtream_xmltv_url,
)
from services.workers import (
    _XTREAM_CATALOG_ACTIONS,
    XtreamLoaderWorker,
    XtreamSeriesInfoWorker,
    _resolve_xtream_base,
    _xtream_item,
)


class ResolvedBaseTests(unittest.TestCase):
    def test_without_an_advertised_base_the_users_url_gives_scheme_and_host(self):
        for url, base in (
            ("http://panel.example:8080/", "http://panel.example:8080"),
            ("https://panel.example/player_api.php", "https://panel.example"),
            ("panel.example", "http://panel.example"),
            ("panel.example:8080", "http://panel.example:8080"),
            ("http://panel.example/xc/", "http://panel.example/xc"),  # under a path
        ):
            with self.subTest(url=url):
                self.assertEqual(_resolve_xtream_base({}, url), base)


class XtreamRequestTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.allowed_formats = ["m3u8", "ts"]
        self.prefix = ""  # the path the panel is served under
        self.elsewhere = 404  # what the API's file answers anywhere else: 404, or 200 (a page)
        self.account: dict = {}  # the sign-in's account fields beyond the formats
        self.refused = False  # every list asked answers the account alone (as when expired)
        self.cut = ""  # appended to the names: half an emoji, as a panel that cut them
        roots = patch.dict(provider_api._answered_at_root, clear=True)  # this test's session
        roots.start()
        self.addCleanup(roots.stop)
        for memory in (
            patch.object(provider_api, "_http_only", set()),
            patch.dict(workers._https_bases, clear=True),
        ):
            memory.start()
            self.addCleanup(memory.stop)
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                query = parse_qs(url.query)
                action = query.get("action", [None])[0]
                fixture.requests.append((url.path, action))
                if url.path.endswith("/player_api.php") and url.path != (
                    f"{fixture.prefix}/player_api.php"
                ):
                    page = b"<html><body>It works!</body></html>"
                    self.send_response(fixture.elsewhere)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)
                    return
                if url.path != f"{fixture.prefix}/player_api.php":
                    self.send_error(403, "Media must not be opened during catalog loading")
                    return
                if action is None:
                    payload = {
                        "server_info": {
                            "url": "127.0.0.1",
                            "server_protocol": "https",
                            "port": "1",
                            "https_port": "443",
                            "timezone": "Europe/Berlin",
                            "time_now": "2026-01-20 15:05:30",
                            "timestamp_now": 1768917930,
                        },
                        "user_info": {
                            "allowed_output_formats": fixture.allowed_formats,
                            **fixture.account,
                        },
                    }
                elif fixture.refused:
                    payload = {"user_info": dict(fixture.account), "server_info": {}}
                elif action in ("get_live_categories", "get_vod_categories"):
                    payload = [{"category_id": "10", "category_name": "Fixture" + fixture.cut}]
                elif action == "get_live_streams":
                    payload = [
                        {"stream_id": 7, "name": "Live" + fixture.cut, "category_id": "10"},
                        {
                            "stream_id": 9,
                            "name": "Archive",
                            "category_id": "10",
                            "tv_archive": 1,
                            "tv_archive_duration": "3",
                        },
                    ]
                elif action == "get_vod_streams":
                    payload = [
                        {
                            "stream_id": 8,
                            "name": "Movie",
                            "category_id": "10",
                            "container_extension": "mkv",
                        }
                    ]
                else:
                    self.send_error(400, "Unexpected API action")
                    return
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingLoopbackHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

    def load_catalog(self, content_type, server=None, **kwargs):
        worker = XtreamLoaderWorker(server or self.base, "user", "password", content_type, **kwargs)
        results = []
        errors = []
        worker.finished.connect(results.append)
        worker.error.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        return results[0]

    def test_live_catalog_only_fetches_api_and_preserves_explicit_scheme_and_port(self):
        catalog = self.load_catalog("itv")
        self.assertEqual(
            self.requests,
            [
                ("/player_api.php", None),
                ("/player_api.php", "get_live_categories"),
                ("/player_api.php", "get_live_streams"),
            ],
        )
        self.assertEqual(catalog["contents"][0]["cmd"], f"{self.base}/live/user/password/7.ts")

    def test_an_expired_account_says_so_instead_of_loading_an_empty_list(self):
        self.account = {"auth": 1, "status": "Expired", "exp_date": "1783641600"}
        self.refused = True
        for content_type in ("itv", "vod"):
            with self.subTest(content_type=content_type):
                worker = XtreamLoaderWorker(self.base, "user", "password", content_type)
                results, errors = [], []
                worker.finished.connect(results.append)
                worker.error.connect(errors.append)
                with self.assertNoLogs("services.workers", "WARNING"):
                    worker.run()
                self.assertEqual((results, errors), ([], [EXPIRED_MESSAGE]))
                self.assertEqual(friendly_error(errors[0]), EXPIRED_MESSAGE)  # shown as it is

    def test_a_name_cut_mid_emoji_is_mended_so_the_list_can_be_saved(self):
        # The JSON escape of half an emoji's pair: requests' json kept it, and every save of
        # the settings failed once the channel was in the watch history.
        self.cut = " " + chr(0xD83D)
        catalog = self.load_catalog("itv")
        self.assertEqual(catalog["contents"][0]["name"], "Live " + chr(0xFFFD))
        self.assertEqual(catalog["categories"][1]["title"], "Fixture " + chr(0xFFFD))
        orjson.dumps(catalog)  # its cache, a watch history entry: written

    def test_the_archive_and_the_panels_time_zone_are_kept_compactly(self):
        catalog = self.load_catalog("itv")
        plain, archived = catalog["contents"]
        self.assertNotIn("archive_days", plain)  # only a channel with an archive has the key
        self.assertEqual(archived["archive_days"], 3)
        self.assertEqual((catalog["timezone"], catalog["tz_offset"]), ("Europe/Berlin", 60))

    def test_hls_only_provider_does_not_need_a_stream_probe(self):
        self.allowed_formats = ["m3u8"]
        catalog = self.load_catalog("itv")
        self.assertEqual(catalog["contents"][0]["cmd"], f"{self.base}/live/user/password/7.m3u8")
        self.assertTrue(all(path == "/player_api.php" for path, _ in self.requests))

    def test_movie_catalog_uses_container_metadata_without_opening_media(self):
        catalog = self.load_catalog("vod")
        self.assertEqual(
            self.requests,
            [
                ("/player_api.php", None),
                ("/player_api.php", "get_vod_categories"),
                ("/player_api.php", "get_vod_streams"),
            ],
        )
        self.assertEqual(catalog["contents"][0]["cmd"], f"{self.base}/movie/user/password/8.mkv")

    def test_a_panel_advertising_https_it_does_not_serve_loads_over_http(self):
        # 2.7.1: it advertises an HTTPS port nothing answers on, and its own port speaks only
        # HTTP: its films and their streams stay on HTTP (HTTPS was never answered)
        catalog = self.load_catalog("vod", prefer_https=True)
        self.assertEqual(catalog["resolved_base"], self.base)
        self.assertEqual(catalog["contents"][0]["cmd"], f"{self.base}/movie/user/password/8.mkv")
        self.assertTrue(known_http_only(f"{self.base}/live/user/password/7.ts"))
        self.requests.clear()  # the run remembers: the next list asks no HTTPS
        with patch.object(requests.Session, "request", wraps=requests.Session().request) as asked:
            self.load_catalog("itv", prefer_https=True)
        self.assertFalse(any(str(c.args[1]).startswith("https://") for c in asked.call_args_list))

    def test_a_panel_under_a_path_is_asked_and_played_under_it(self):
        self.prefix = "/xc"  # it advertises 127.0.0.1:1 over https, its own address
        for server in (f"{self.base}/xc", f"{self.base}/xc/", f"{self.base}/xc/player_api.php"):
            with self.subTest(server=server):
                self.requests.clear()
                catalog = self.load_catalog("itv", server)
                self.assertEqual(
                    self.requests,
                    [
                        ("/xc/player_api.php", None),
                        ("/xc/player_api.php", "get_live_categories"),
                        ("/xc/player_api.php", "get_live_streams"),
                    ],
                )
                self.assertEqual(catalog["resolved_base"], f"{self.base}/xc")
                cmd = catalog["contents"][0]["cmd"]
                self.assertEqual(cmd, f"{self.base}/xc/live/user/password/7.ts")
        self.assertEqual(provider_api._answered_at_root, {})  # never asked at the root

    def test_a_stray_path_on_a_panel_at_the_root_falls_back_to_the_root_once(self):
        # 2.2.0 and older cut every address to its host: a saved '…/c/' worked. Its panel
        # sits at the root: the path answers 404 (or a web server's page), the root is asked
        # once and used from then on, the catalog, the account check and the guide alike.
        for elsewhere in (404, 200):
            with self.subTest(elsewhere=elsewhere):
                provider_api._answered_at_root.clear()
                self.requests.clear()
                self.elsewhere = elsewhere
                saved = f"{self.base}/c/"
                with self.assertLogs("services.provider_api", "INFO") as logs:
                    catalog = self.load_catalog("itv", saved)
                self.assertEqual(
                    self.requests,
                    [
                        ("/c/player_api.php", None),
                        ("/player_api.php", None),
                        ("/player_api.php", "get_live_categories"),
                        ("/player_api.php", "get_live_streams"),
                    ],
                )
                self.assertEqual(catalog["resolved_base"], self.base)
                self.assertEqual(
                    catalog["contents"][0]["cmd"], f"{self.base}/live/user/password/7.ts"
                )
                for line in logs.output:  # no address, no credential
                    for secret in ("127.0.0.1", "password", "/c"):
                        self.assertNotIn(secret, line)
                self.requests.clear()  # remembered: no second try under the path
                self.load_catalog("vod", saved)
                self.assertNotIn(("/c/player_api.php", None), self.requests)
                self.requests.clear()
                check_xtream(saved, "user", "password")
                self.assertEqual(self.requests, [("/player_api.php", None)])
                self.assertEqual(
                    xtream_xmltv_url(saved, "u", "p"),
                    f"{self.base}/xmltv.php?username=u&password=p",
                )

    def test_the_account_check_falls_back_to_the_root_too(self):
        check_xtream(f"{self.base}/c/", "user", "password")
        self.assertEqual(self.requests, [("/c/player_api.php", None), ("/player_api.php", None)])
        self.assertEqual(provider_api._answered_at_root, {f"{self.base}/c": self.base})

    def test_a_panel_found_nowhere_is_asked_twice_at_most(self):
        self.prefix = "/xc"  # neither under the saved '/c' nor at the root
        worker = XtreamLoaderWorker(f"{self.base}/c", "user", "password", "itv")
        errors = []
        worker.error.connect(errors.append)
        worker.run()
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.requests, [("/c/player_api.php", None), ("/player_api.php", None)])
        self.assertEqual(provider_api._answered_at_root, {})
        self.requests.clear()
        check_xtream(f"{self.base}/c", "user", "password")
        self.assertEqual(self.requests, [("/c/player_api.php", None), ("/player_api.php", None)])


class _Answer:
    """A Player API answer as `requests` gives it."""

    def __init__(self, body, status=200):
        self.status_code = status
        self.ok = status < 400
        self._body = body
        self.content = body.encode() if isinstance(body, str) else json.dumps(body).encode()

    def json(self):
        return json.loads(self.content)

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(str(self.status_code))

    def close(self):
        pass


class HttpsPanelTests(unittest.TestCase):
    """2.7.1: an Xtream panel's lists and streams come over HTTPS when it answers its sign-in
    there (on the HTTPS port it advertises, or its own); over HTTP otherwise."""

    INFO = {"url": "panel.example.test", "port": "80", "https_port": "443"}

    def setUp(self):
        for memory in (
            patch.object(provider_api, "_http_only", set()),
            patch.dict(workers._https_bases, clear=True),
            patch.dict(provider_api._answered_at_root, clear=True),
        ):
            memory.start()
            self.addCleanup(memory.stop)
        self.asked = []

    def sign_in(self, over_https, prefer_https=True):
        def get(url, **kwargs):
            parts = urlsplit(url)
            self.asked.append(f"{parts.scheme}://{parts.netloc}")
            if parts.scheme == "https":
                if isinstance(over_https, Exception):
                    raise over_https
                return over_https
            return _Answer({"user_info": {"auth": 1}, "server_info": self.INFO})

        worker = SimpleNamespace(
            base_url="http://panel.example.test",
            username="u",
            password="p",
            verify_ssl=True,
            prefer_https=prefer_https,
        )
        return workers._xtream_sign_in(get, worker)[1]

    def test_a_panel_answering_over_https_has_its_lists_and_streams_over_https(self):
        panel = _Answer({"user_info": {"auth": 1}, "server_info": self.INFO})
        with self.assertLogs("services.workers", "INFO") as logs:
            self.assertEqual(self.sign_in(panel), "https://panel.example.test")
        self.assertEqual(self.asked, ["http://panel.example.test", "https://panel.example.test"])
        self.assertIn("HTTPS", logs.output[0])
        self.assertNotIn("panel.example", "".join(logs.output))

    def test_a_panel_advertising_https_it_does_not_serve_stays_on_http(self):
        refused = requests.ConnectionError("Connection refused")
        self.assertEqual(self.sign_in(refused), "http://panel.example.test")
        self.assertTrue(known_http_only("http://panel.example.test/live/u/p/1.ts"))

    def test_an_https_answer_that_is_not_the_panel_keeps_http(self):
        for answer in (_Answer("<html>It works!</html>"), _Answer({}), _Answer({}, 404)):
            with self.subTest(answer=answer.content):
                workers._https_bases.clear()
                self.assertEqual(self.sign_in(answer), "http://panel.example.test")

    def test_the_answer_over_https_is_asked_once_a_run(self):
        panel = _Answer({"user_info": {"auth": 1}, "server_info": self.INFO})
        self.sign_in(panel)
        self.asked.clear()
        self.assertEqual(self.sign_in(panel), "https://panel.example.test")
        self.assertEqual(self.asked, ["http://panel.example.test"])

    def test_without_https_preferred_nothing_is_asked_over_https(self):
        panel = _Answer({"user_info": {"auth": 1}, "server_info": self.INFO})
        self.assertEqual(self.sign_in(panel, prefer_https=False), "http://panel.example.test")
        self.assertEqual(self.asked, ["http://panel.example.test"])


class XtreamBaseTests(unittest.TestCase):
    """Every Xtream address is built on the same base: a panel's path is kept when the saved
    server address has one, and an address without one gives scheme and host as before."""

    BASES = (
        ("http://panel.example.test:8080", "http://panel.example.test:8080"),
        ("http://panel.example.test:8080/", "http://panel.example.test:8080"),
        ("panel.example.test:8080", "http://panel.example.test:8080"),
        (" https://panel.example.test ", "https://panel.example.test"),
        ("http://panel.example.test/player_api.php", "http://panel.example.test"),
        ("http://panel.example.test/get.php?username=u&password=p", "http://panel.example.test"),
        ("http://panel.example.test/xc", "http://panel.example.test/xc"),
        ("http://panel.example.test/xc/", "http://panel.example.test/xc"),
        ("http://panel.example.test:8080/xc/player_api.php", "http://panel.example.test:8080/xc"),
        ("https://panel.example.test/a/b/xmltv.php", "https://panel.example.test/a/b"),
    )

    def test_the_base_of_each_address(self):
        for server, base in self.BASES:
            with self.subTest(server=server):
                self.assertEqual(xtream_base(server), base)
                self.assertEqual(
                    xtream_player_api_url(server, "u", "p", action="get_live_streams"),
                    f"{base}/player_api.php?username=u&password=p&action=get_live_streams",
                )
                self.assertEqual(
                    xtream_xmltv_url(server, "u", "p"), f"{base}/xmltv.php?username=u&password=p"
                )

    def test_the_advertised_host_serves_a_panel_without_a_path(self):
        info = {"url": "cdn.example.test", "port": "80", "server_protocol": "http"}
        for server in ("http://panel.example.test", "http://panel.example.test/player_api.php"):
            with self.subTest(server=server):
                self.assertEqual(
                    xtream_choose_resolved_base(info, server), "http://cdn.example.test"
                )

    def test_a_panel_under_a_path_keeps_the_users_address(self):
        info = {"url": "10.0.0.5", "port": "25461", "server_protocol": "http"}
        server = "http://panel.example.test/xc/"
        self.assertEqual(xtream_choose_resolved_base(info, server), "http://panel.example.test/xc")
        self.assertEqual(_resolve_xtream_base({}, server), "http://panel.example.test/xc")

    def test_streams_and_episodes_are_under_the_path(self):
        base = "http://panel.example.test/xc"
        self.assertEqual(
            xtream_stream_url(base, "live", "u", "p", 7, "ts"), f"{base}/live/u/p/7.ts"
        )
        season = {"episodes": [{"id": 31, "container_extension": "mp4"}]}
        [episode] = format_xtream_episodes(season, base, "ts", "u", "p")
        self.assertEqual(episode["cmd"], f"{base}/series/u/p/31.mp4")


class XtreamHlsTests(unittest.TestCase):
    """A channel's address as a phone's browser plays it: Safari plays HLS, not MPEG-TS."""

    def test_a_channels_ts_address_becomes_its_m3u8(self):
        base = "http://panel.example.test:8080/xc"
        self.assertEqual(xtream_hls(f"{base}/live/u/p/7.ts", "u", "p"), f"{base}/live/u/p/7.m3u8")
        self.assertEqual(  # https, a query and a password with a slash all hold
            xtream_hls("https://p.example.test/live/u/a/b/7.ts?token=x", "u", "a/b"),
            "https://p.example.test/live/u/a/b/7.m3u8?token=x",
        )

    def test_other_addresses_stay(self):
        for url in (
            "http://p.example.test/live/u/p/7.m3u8",  # HLS already
            "http://p.example.test/movie/u/p/9.mp4",  # a film plays as it is
            "http://p.example.test/series/u/p/31.mkv",
            "http://p.example.test/live/someone/else/7.ts",  # not this account's
            "http://p.example.test/channel.ts",
        ):
            with self.subTest(url=url):
                self.assertEqual(xtream_hls(url, "u", "p"), url)


class XtreamItemTests(unittest.TestCase):
    """A Player API stream becomes a catalog item of its kind."""

    def item(self, stream, kind):
        prefix = _XTREAM_CATALOG_ACTIONS[kind][2]  # as the loader binds it
        address = partial(xtream_stream_url, "http://p:8", prefix, "u", "pw")
        return _xtream_item(stream, kind, address, "ts", 4)

    def test_each_kind(self):
        live = {"stream_id": 7, "name": "News", "category_id": "3", "epg_channel_id": "news.test"}
        self.assertEqual(
            self.item(live, "itv"),
            {
                "id": 7,
                "number": "4",  # its place, without a number of its own
                "name": "News",
                "logo": "",
                "tv_genre_id": "3",
                "cmd": "http://p:8/live/u/pw/7.ts",
                "xmltv_id": "news.test",
            },
        )
        film = {"stream_id": 8, "num": 2, "container_extension": "mkv", "category_ids": [5, 6]}
        film.update(stream_icon="i.png", plot="Plot", rating="7", releasedate="2026")
        item = self.item(film, "vod")
        self.assertEqual((item["number"], item["name"], item["logo"]), ("2", "Stream 8", "i.png"))
        self.assertEqual((item["tv_genre_id"], item["cmd"]), ("5", "http://p:8/movie/u/pw/8.mkv"))
        self.assertEqual(
            [item[k] for k in ("description", "rating", "year", "container_extension")],
            ["Plot", "7", "2026", "mkv"],
        )
        show = {"series_id": 9, "name": "Show", "cover": "c.png", "plot": "P", "year": "2025"}
        item = self.item(show, "series")
        self.assertEqual((item["cmd"], item["logo"], item["tv_genre_id"]), ("", "c.png", "None"))
        self.assertEqual((item["plot"], item["rating"], item["year"]), ("P", "", "2025"))
        self.assertIsNone(self.item({"name": "No id"}, "itv"))

    def test_when_a_title_was_added_is_kept_for_the_librarys_new_shelf(self):
        film = {"stream_id": 8, "name": "Film", "added": "1761400000"}
        self.assertEqual(self.item(film, "vod")["added"], "1761400000")
        show = {"series_id": 9, "name": "Show", "last_modified": "1761300000"}
        self.assertEqual(self.item(show, "series")["added"], "1761300000")
        for stream, kind in (
            ({"stream_id": 8, "name": "Film"}, "vod"),
            ({"stream_id": 8, "name": "Film", "added": "0"}, "vod"),
            ({"stream_id": 8, "name": "Film", "added": "soon"}, "vod"),
            ({"stream_id": 7, "name": "News", "added": "1761400000"}, "itv"),  # a channel: none
        ):
            with self.subTest(stream=stream):
                self.assertNotIn("added", self.item(stream, kind))

    def test_a_titles_tmdb_id_is_kept_for_its_subtitles(self):
        film = {"stream_id": 8, "name": "Film", "tmdb": "4242"}
        self.assertEqual(self.item(film, "vod")["tmdb"], "4242")
        show = {"series_id": 9, "name": "Show", "tmdb_id": 77}
        self.assertEqual(self.item(show, "series")["tmdb"], "77")
        for stream, kind in (
            ({"stream_id": 8, "name": "Film", "tmdb": ""}, "vod"),
            ({"stream_id": 8, "name": "Film", "tmdb": "0"}, "vod"),
            ({"stream_id": 7, "name": "News", "tmdb": "5"}, "itv"),  # a channel: none
        ):
            with self.subTest(stream=stream):
                self.assertNotIn("tmdb", self.item(stream, kind))

    def test_a_series_info_puts_its_tmdb_id_on_each_season(self):
        answer = {
            "info": {"name": "Show", "tmdb_id": "77"},
            "episodes": {"1": [{"id": 31, "info": {"tmdb_id": 9001}}], "2": [{"id": 32}]},
        }

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return answer

        results = []
        worker = XtreamSeriesInfoWorker("http://p:8", "u", "pw", "9", resolved_base="http://p:8")
        worker.finished.connect(results.append)
        with patch.object(workers, "requests") as fake:
            fake.get.return_value = Response()
            worker.run()
        seasons = results[0]["seasons"]
        self.assertEqual([season["series_tmdb"] for season in seasons], ["77", "77"])
        answer["info"] = {"name": "Show"}  # none: none on the seasons
        with patch.object(workers, "requests") as fake:
            fake.get.return_value = Response()
            worker.run()
        self.assertNotIn("series_tmdb", results[1]["seasons"][0])

    def test_an_episode_plays_from_the_series_path(self):
        season = {"episodes": [{"id": 31, "title": "Pilot", "container_extension": "mp4"}]}
        [episode] = format_xtream_episodes(season, "http://p:8", "ts", "u", "pw")
        self.assertEqual(episode["cmd"], "http://p:8/series/u/pw/31.mp4")


if __name__ == "__main__":
    unittest.main()
