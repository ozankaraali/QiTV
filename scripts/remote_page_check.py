"""Drive the phone remote's real page in headless Chrome against an in-process remote hub.

    uv run --with playwright python scripts/remote_page_check.py --scenario all
    uv run --with playwright python scripts/remote_page_check.py --scenario hold --shots DIR

Nothing shows on screen: Chrome runs headless and the hub listens on 127.0.0.1 only. Each
scenario prints PASS or FAIL; the exit code is 1 if any failed. Needs Google Chrome installed
(or --chrome PATH) and Playwright (`--with playwright`). Scenarios: vectors (the page's Noise
against tests/fixtures/noise_vectors.json), pair-home, scan-again, hold, hidden-releases and the
second screen's; with --relay (a local `wrangler dev` of the QiTV relay, e.g. http://127.0.0.1:8787,
or the deployed one): pair-relay, hop, hop-once, hop-memory, hop-back-on-loss, relay-banner,
silent-tv, two-tvs, scan-again-relay, and page-versions when QITV_KEPT_PAGE names a page the relay keeps
beside the newest (a copy of its public/p/<id>/ at public/p/<another id>/, that id added to
public/pages.json's "kept").
"""

from __future__ import annotations

import argparse
import asyncio
import colorsys
from datetime import datetime
import json
import math
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urlsplit, urlunsplit
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from services.captions.languages import QWEN_LANGUAGES, own_name  # noqa: E402
from services.remote import net  # noqa: E402
from services.remote.hub import RemoteHub, web_dir  # noqa: E402
from services.remote.protocol import (  # noqa: E402
    Answered,
    CaptionsLanguage,
    CaptionsModel,
    CaptionsSwitch,
    CaptionsTranslate,
    CastTo,
    CloseSearch,
    Code,
    Forgot,
    Get,
    Opened,
    OpenItem,
    OpenLinkCard,
    Paired,
    Position,
    Press,
    Query,
    QuitQiTV,
    RecAct,
    RefreshLists,
    Schedule,
    Status,
    Timer,
    ToTv,
    TrackPick,
    Typed,
    WatchHere,
)

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
VECTORS = ROOT / "tests" / "fixtures" / "noise_vectors.json"


class Recorder:
    def __init__(self) -> None:
        self.events: list[object] = []
        self._lock = threading.Lock()

    def __call__(self, event: object) -> None:
        with self._lock:
            self.events.append(event)

    def mark(self) -> int:
        with self._lock:
            return len(self.events)

    def wait(
        self,
        kind: type,
        timeout: float = 5.0,
        where: Callable[[Any], bool] = lambda e: True,
        after: int = 0,
    ) -> Any:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                found = [e for e in self.events[after:] if isinstance(e, kind) and where(e)]
            if found:
                return found[0]
            time.sleep(0.01)
        raise AssertionError(f"no {kind.__name__} after #{after}")

    def of(self, kind: type, after: int = 0) -> list:
        with self._lock:
            return [e for e in self.events[after:] if isinstance(e, kind)]


def _png(
    width: int, height: int, pixel: Callable[[int, int], tuple[int, ...]], alpha: bool
) -> bytes:
    """A PNG of `pixel(x, y)`'s colours (RGB, or RGBA with `alpha`), written here."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            rows.extend(pixel(x, y))
    header = struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + chunk(b"IEND", b"")
    )


def _rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return round(r * 255), round(g * 255), round(b * 255)


def invented_poster(n: int) -> bytes:
    """An invented 2:3 poster: a sky in its own hue, a sun, hills, a bar where a title goes."""
    width, height, hue = 240, 360, (0.07 + n * 0.23) % 1.0
    sun = (width * 0.5, height * 0.36, width * 0.2)

    def pixel(x: int, y: int) -> tuple[int, ...]:
        hill = height * (0.6 + 0.05 * math.sin(x / width * math.tau * 1.5 + n))
        if height * 0.8 <= y <= height * 0.84 and width * 0.16 <= x <= width * 0.84:
            return (238, 242, 246)
        if y > hill:
            return _rgb(hue + 0.5, 0.45, 0.22 + 0.1 * (height - y) / height)
        if (x - sun[0]) ** 2 + (y - sun[1]) ** 2 <= sun[2] ** 2:
            return _rgb(hue + 0.1, 0.35, 0.98)
        return _rgb(hue, 0.6, 0.35 + 0.5 * y / height)

    return _png(width, height, pixel, alpha=False)


def invented_logo(n: int) -> bytes:
    """An invented channel logo on a transparent ground: a disc and a wordmark's bars."""
    width, height, hue = 160, 80, (0.55 + n * 0.29) % 1.0
    colour = (*_rgb(hue, 0.65, 0.95), 255)
    light = (238, 242, 246, 255)

    def pixel(x: int, y: int) -> tuple[int, ...]:
        if (x - 36) ** 2 + (y - 40) ** 2 <= 28**2:
            return colour
        if 76 <= x <= 150 and (18 <= y <= 34 or (44 <= y <= 56 and x <= 128)):
            return light
        return (0, 0, 0, 0)

    return _png(width, height, pixel, alpha=True)


class InventedImages:
    """QiTV's image cache as the home door reads it (services/image_manager.py), for the page's
    pictures: invented posters and logos made here, by the name an address ends in
    (poster-<n>.png, logo-<n>.png; flaky-<n>.png: a poster whose first download fails). Nothing
    goes to the network."""

    def __init__(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="qitv-page-pictures-"))
        self.flaky: set[str] = set()  # those whose first download failed already

    async def cache_image_from_url(self, session: Any, url: str, iconified: bool) -> Optional[str]:
        name = url.rsplit("/", 1)[-1]
        if name.startswith("flaky-"):
            if url not in self.flaky:
                self.flaky.add(url)
                return None
            name = "poster-" + name.removeprefix("flaky-")
        path = self.folder / name
        if not path.exists():
            kind, _, number = name.removesuffix(".png").partition("-")
            if not number.isdigit() or kind not in ("poster", "logo"):
                return None
            maker = invented_poster if kind == "poster" else invented_logo
            path.write_bytes(maker(int(number)))
        return str(path)

    async def cache_image_from_base64(self, image_str: str, iconified: bool) -> Optional[str]:
        return None

    def discard(self, path: str) -> None:
        pass


PICTURES = InventedImages()


class Rig:
    """A hub on 127.0.0.1 and a headless Chrome page (a phone-sized viewport)."""

    def __init__(
        self, playwright: Any, chrome: str, shots: Optional[Path], relay: Optional[str] = None
    ) -> None:
        self.events = Recorder()
        self.relay = relay
        self.hubs: list[RemoteHub] = []
        self.hub = self.add_hub("Living room", self.events)
        self.base = f"http://127.0.0.1:{self.hub.port}/"
        self.browser = playwright.chromium.launch(executable_path=chrome, headless=True)
        self.context = self.browser.new_context(
            viewport={"width": 390, "height": 844}, device_scale_factor=2, has_touch=False
        )
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.allowed: list[str] = []  # console errors a scenario causes on purpose
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("console", self._console)
        self.shots = shots

    def add_hub(self, name: str, events: Recorder) -> RemoteHub:
        hub = RemoteHub(
            events, web_dir(), ports=[0], host="127.0.0.1", tv_name=name, images=PICTURES
        )
        config = {"version": 1, "enabled": True, "relay": bool(self.relay)}
        if self.relay:
            config["relay_url"] = self.relay
        hub.start(config)
        if not hub.ready.wait(5):
            raise RuntimeError("the hub did not start")
        if self.relay:
            events.wait(Status, timeout=15, where=lambda e: e.relay == "online")
        self.hubs.append(hub)
        return hub

    def close(self) -> None:
        self.browser.close()
        for hub in self.hubs:
            hub.stop()

    def _console(self, message: Any) -> None:
        # A socket to an address that is gone is expected (hop-back-on-loss); other errors fail.
        expected = ("WebSocket connection to", "ERR_CONNECTION_REFUSED", *self.allowed)
        if message.type == "error" and not any(text in message.text for text in expected):
            self.errors.append(message.text)

    def pair_url(self, hub: Optional[RemoteHub] = None, events: Optional[Recorder] = None) -> str:
        hub, events = hub or self.hub, events or self.events
        mark = events.mark()
        hub.set_pairing(True)
        url = events.wait(Code, where=lambda e: bool(e.url), after=mark).url
        if self.relay and url.startswith(self.relay):
            return url
        parts = urlsplit(url)  # the QR names the LAN address; this hub listens on loopback
        return urlunsplit((parts.scheme, f"127.0.0.1:{hub.port}", parts.path, "", parts.fragment))

    def pair(self) -> None:
        mark = self.events.mark()
        self.page.goto(self.pair_url())
        self.events.wait(Opened, after=mark)
        self.page.wait_for_selector("[data-screen=remote]:not([hidden])", timeout=5000)

    def shot(self, name: str) -> None:
        if self.shots is not None:
            self.shots.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(self.shots / f"{name}.png"))


def aim(rig: Rig, selector: str) -> None:
    """Move to where a finger would press `selector`: its icon (a d-pad wedge's box is the
    whole pad, its centre is OK), else its middle."""
    icon = rig.page.locator(f"{selector} svg")
    target = icon if icon.count() else rig.page.locator(selector)
    box = target.first.bounding_box()
    assert box is not None, f"{selector} not on the page"
    rig.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def press_hold(rig: Rig, selector: str, ms: int) -> None:
    aim(rig, selector)
    rig.page.mouse.down()
    rig.page.wait_for_timeout(ms)
    rig.page.mouse.up()


# ---- scenarios -------------------------------------------------------------------------------

VECTOR_JS = """
async (vectors) => {
  const n = await import("/noise.js");
  const hex = (s) => Uint8Array.from(s.match(/../g) || [], (b) => parseInt(b, 16));
  const eq = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
  const fails = [];
  for (const v of vectors) {
    const pattern = v.protocol_name.includes("KK") ? "KK" : "NKpsk0";
    const key = (name) => (name in v ? n.Keypair.fromPrivate(hex(v[name])) : null);
    const mk = (side, initiator) => new n.HandshakeState(pattern, {
      initiator, prologue: hex(v[side + "_prologue"]), s: key(side + "_static"),
      rs: v[side + "_remote_static"] ? hex(v[side + "_remote_static"]) : null,
      psk: v[side + "_psks"] ? hex(v[side + "_psks"][0]) : null, e: key(side + "_ephemeral"),
    });
    const init = mk("init", true), resp = mk("resp", false);
    let ciphers = null;
    v.messages.forEach((m, i) => {
      const fromInit = i % 2 === 0;
      const payload = hex(m.payload);
      let out;
      if (!ciphers) {
        const [w, r] = fromInit ? [init, resp] : [resp, init];
        out = w.writeMessage(payload);
        if (!eq(r.readMessage(out), payload)) fails.push(`${pattern} ${i}: read back`);
        if (init.finished && resp.finished) {
          const [i1, i2] = init.split(), [r1, r2] = resp.split();
          ciphers = { i: i1, r: r2, iIn: r1, rIn: i2 };
        }
      } else {
        const [w, r] = fromInit ? [ciphers.i, ciphers.iIn] : [ciphers.r, ciphers.rIn];
        out = w.encrypt(new Uint8Array(0), payload);
        if (!eq(r.decrypt(new Uint8Array(0), out), payload)) fails.push(`${pattern} ${i}: open`);
      }
      if (!eq(out, hex(m.ciphertext))) fails.push(`${pattern} message ${i} differs`);
    });
    if (!eq(init.handshakeHash, hex(v.handshake_hash))) fails.push(`${pattern} hash differs`);
  }
  return fails;
}
"""


def scenario_vectors(rig: Rig) -> None:
    rig.page.goto(rig.base)
    vectors = json.loads(VECTORS.read_text())["vectors"]
    fails = rig.page.evaluate(VECTOR_JS, vectors)
    assert fails == [], fails


def scenario_pair_home(rig: Rig) -> None:
    from services import i18n

    i18n.set_language("tr")  # QiTV in Turkish: the phone follows
    mark = rig.events.mark()
    rig.page.goto(rig.pair_url())
    paired = rig.events.wait(Paired, after=mark)
    rig.events.wait(Opened, after=mark)
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])", timeout=5000)
    assert rig.page.evaluate("location.hash") == "", "the code stayed in the address"
    assert paired.name.endswith("Chrome"), paired.name
    lang = rig.page.evaluate("document.documentElement.lang")
    assert lang == "tr", f"the page's language is {lang!r}, QiTV's is tr"
    guide = rig.page.inner_text("[data-tab=guide]")
    assert guide == i18n.translate("Guide") != "Guide", guide  # QiTV's words arrived
    i18n.set_language(None)
    rig.shot("remote")
    # Reloading reconnects with the stored key, no code needed.
    mark = rig.events.mark()
    rig.page.goto(rig.base)
    rig.events.wait(Opened, after=mark)
    assert not rig.events.of(Paired, after=mark), "a reload paired again"


def scenario_scan_again(rig: Rig) -> None:
    """A code scanned with the camera while the page is open only changes the open page's
    address after the #, without loading it again: the page pairs from it all the same."""
    rig.pair()
    mark = rig.events.mark()
    rig.page.goto(rig.pair_url())  # the same page, another code: the browser stays on the page
    rig.events.wait(Paired, after=mark, timeout=10)
    rig.events.wait(Opened, after=mark)
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])", timeout=5000)
    assert rig.page.evaluate("location.hash") == "", "the code stayed in the address"


def scenario_hold(rig: Rig) -> None:
    rig.pair()
    mark = rig.events.mark()
    press_hold(rig, "[data-key=down]", 1200)
    up = rig.events.wait(Press, where=lambda e: not e.down, after=mark)
    downs = [e for e in rig.events.of(Press, after=mark) if e.down]
    assert [e.button for e in downs] == ["down"], downs
    assert up.button == "down" and up.steps in (22, 23), up


def scenario_hidden_releases(rig: Rig) -> None:
    rig.pair()
    aim(rig, "[data-key=down]")
    rig.page.mouse.down()
    mark = rig.events.mark()
    rig.page.wait_for_timeout(100)
    rig.page.evaluate(
        """() => { Object.defineProperty(document, "visibilityState", {value: "hidden",
             configurable: true}); document.dispatchEvent(new Event("visibilitychange")); }"""
    )
    started = time.monotonic()
    up = rig.events.wait(Press, where=lambda e: not e.down, after=mark, timeout=1.0)
    assert time.monotonic() - started < 0.5, "the release took too long"
    assert up.button == "down", up
    rig.page.mouse.up()


def wait_url(rig: Rig, prefix: str, timeout: float = 10.0) -> None:
    # Playwright's sync API only learns of navigations inside its own calls: wait with it.
    try:
        rig.page.wait_for_url(lambda url: url.startswith(prefix), timeout=timeout * 1000)
    except Exception as error:
        raise AssertionError(f"the page is at {rig.page.url}, not {prefix}") from error


def scenario_pair_relay(rig: Rig) -> None:
    mark = rig.events.mark()
    rig.page.goto(rig.pair_url())
    paired = rig.events.wait(Paired, after=mark, timeout=10)
    relay = rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark)
    assert relay.device_id == paired.device_id
    # Same network (localhost): the page hops straight to QiTV's own page with a ticket.
    home = rig.events.wait(Opened, where=lambda e: e.door == "home", after=mark, timeout=10)
    assert home.device_id == paired.device_id
    wait_url(rig, rig.base)
    assert "#" not in rig.page.url, "the ticket stayed in the address"


def scenario_page_versions(rig: Rig) -> None:
    """A QiTV carrying an older page the relay keeps: the phone moves to that page, and opens there
    next time; a page the relay doesn't keep leaves the phone where it is. QITV_KEPT_PAGE names a
    kept page beside the newest (this script's docstring says how to set one up)."""
    older = os.environ.get("QITV_KEPT_PAGE", "")
    assert rig.relay and older, "needs --relay and QITV_KEPT_PAGE"
    core = rig.hub._core
    core._page_id = older
    mark = rig.events.mark()
    rig.page.goto(rig.pair_url())  # pairs on the newest page, which moves to the older one
    rig.events.wait(Paired, after=mark, timeout=10)
    rig.events.wait(Opened, where=lambda e: e.door == "home", after=mark, timeout=15)
    tv = rig.page.evaluate("JSON.parse(localStorage.getItem('qitv-remote')).last")
    mark = rig.events.mark()
    rig.page.goto(f"{rig.relay}/#b.{tv}")  # the relay again, staying there: the older page at once
    wait_url(rig, f"{rig.relay}/p/{older}/")
    rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=10)
    core._page_id = "f" * 16  # a page the relay doesn't keep (a development build's)
    mark = rig.events.mark()
    rig.page.goto(f"{rig.relay}/#b.{tv}")  # to the older page it remembers; there it stays
    rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=10)
    rig.page.wait_for_timeout(1500)
    url = rig.page.evaluate("location.href")  # (Playwright's page.url lags a replace)
    assert url.startswith(f"{rig.relay}/p/{older}/"), url
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])")


def scenario_hop(rig: Rig) -> None:
    scenario_pair_relay(rig)
    mark = rig.events.mark()
    rig.page.goto(f"{rig.relay}/")  # the home-screen icon: the relay address, no code
    rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=10)
    rig.events.wait(Opened, where=lambda e: e.door == "home", after=mark, timeout=10)
    wait_url(rig, rig.base)
    assert not rig.events.of(Paired, after=mark), "opening again paired again"


def scenario_hop_back_on_loss(rig: Rig) -> None:
    scenario_pair_relay(rig)
    core = rig.hub._core
    loop = rig.hub._loop
    assert loop is not None
    mark = rig.events.mark()
    asyncio.run_coroutine_threadsafe(core._runner.cleanup(), loop).result(5)  # the home door goes
    rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=15)
    wait_url(rig, rig.relay or "", timeout=15)
    rig.page.wait_for_timeout(1000)
    assert rig.page.url.startswith(rig.relay or ""), "it hopped back to the dead address"


def scenario_scan_again_relay(rig: Rig) -> None:
    """scan-again on the relay's page: the code reaches the page open at the relay's address."""
    scenario_pair_relay(rig)
    mark = rig.events.mark()
    rig.page.goto(f"{rig.relay}/#b.")  # the relay page without hopping
    rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=10)
    mark = rig.events.mark()
    rig.page.goto(rig.pair_url())  # the same page, another code
    rig.events.wait(Paired, after=mark, timeout=10)


def scenario_two_tvs(rig: Rig) -> None:
    scenario_pair_relay(rig)
    other_events = Recorder()
    other = rig.add_hub("Bedroom", other_events)
    mark = other_events.mark()
    rig.page.goto(rig.pair_url(other, other_events))
    other_events.wait(Paired, after=mark, timeout=10)
    other_events.wait(Opened, where=lambda e: e.door == "home", after=mark, timeout=10)
    wait_url(rig, f"http://127.0.0.1:{other.port}/")  # its hop home is over before we leave
    rig.page.goto(f"{rig.relay}/#b.")  # the relay page without hopping; chooses below
    rig.page.wait_for_selector("#tvButton.chooser", timeout=10000)
    rig.page.click("#tvButton")
    rig.page.wait_for_selector("#menuSheet:not([hidden])")
    names = rig.page.locator("#menuList button").all_inner_texts()
    assert "Living room" in names and "Bedroom" in names, names
    mark = rig.events.mark()
    rig.page.locator("#menuList button", has_text="Living room").click()
    rig.events.wait(Opened, after=mark, timeout=10)


SCENARIOS: dict[str, Callable[[Rig], None]] = {
    "vectors": scenario_vectors,
    "pair-home": scenario_pair_home,
    "scan-again": scenario_scan_again,
    "hold": scenario_hold,
    "hidden-releases": scenario_hidden_releases,
}
# ---- the second screen (the check answers as QiTV would, with invented content) ----------

NOW = time.time()


def programme(title: str, start_min: float, stop_min: float) -> dict:
    return {"title": title, "start": NOW + start_min * 60, "stop": NOW + stop_min * 60}


STATE = {
    "t": "state",
    "context": "player",
    "section": "live",
    "now": {
        "kind": "live",
        "num": "1",
        "name": "Harbourline News",
        "now": programme("Evening bulletin", -20, 25),
        "next": programme("Weather on the hour", 25, 30),
        "behind_s": 0,
    },
    "volume": 40,
    "muted": False,
    "recording": False,
    "pip": False,
    "multiview": False,
}
GUIDE = {
    "t": "guide",
    "list": "g2",
    "title": "All",
    "count": 3,
    "find": "",
    "page": 0,
    "pages": 1,
    "loading": False,
    "rows": [
        {
            "id": "h1",
            "num": "1",
            "name": "Harbourline News",
            "playing": True,
            "now": programme("Evening bulletin", -20, 25),
            "next": programme("Weather", 25, 30),
        },
        {
            "id": "h2",
            "num": "2",
            "name": "Fernvale Sports",
            "playing": False,
            "now": programme("Second half", -40, 10),
            "next": None,
        },
        {
            "id": "h3",
            "num": "3",
            "name": "Quillmoor Docs",
            "playing": False,
            "now": None,
            "next": None,
        },
    ],
}
CHANNELS = {  # the Remote tab's list: the Guide's rows without programmes
    **GUIDE,
    "t": "channels",
    "rows": [{k: v for k, v in r.items() if k not in ("now", "next")} for r in GUIDE["rows"]],
}
RESULTS = {
    "t": "results",
    "q": "harb",
    "groups": [
        {"kind": "live", "items": [{"id": "r1", "title": "Harbourline News", "sub": ""}]},
        {"kind": "movies", "items": [{"id": "r2", "title": "Harbour Lights", "sub": ""}]},
    ],
}
GROUPS = {
    "t": "groups",
    "find": "",
    "page": 0,
    "pages": 1,
    "loading": False,
    "rows": [
        {"id": "g1", "title": "★ Favorites", "count": 1},
        {"title": "Provider A", "header": True},
        {"id": "g2", "title": "All", "count": 3},
        {"id": "g3", "title": "News", "count": 1},
    ],
}
GENRES = {
    "t": "genres",
    "section": "movies",
    "find": "",
    "page": 0,
    "pages": 1,
    "loading": False,
    "rows": [
        {"id": "g1", "title": "Continue", "count": 2},
        {"title": "Provider A", "header": True},
        {"id": "g2", "title": "Drama", "count": 60},
    ],
}


def titles_page(page: int, count: int, find: str = "") -> dict:
    items = [
        {"id": f"d{page}-{i}", "title": f"Drama {page}-{i}", "sub": "2001"} for i in range(count)
    ]
    if page == 0:
        items[0] = {"id": "c1", "title": "Harbour Lights", "sub": "1998", "progress": 0.4}
    head = {"t": "library", "section": "movies", "genre": "g2", "title": "Drama", "count": 60}
    return {**head, "find": find, "page": page, "pages": 2, "items": items, "loading": False}


def channels_page(page: int, pages: int, playing: int = -1) -> dict:
    rows = [
        {
            "id": f"c{page}-{i}",
            "num": str(page * 50 + i + 1),
            "name": f"Channel {page * 50 + i + 1}",
            "playing": i == playing,
            "now": None,
            "next": None,
        }
        for i in range(50)
    ]
    head = {"t": "guide", "list": "g2", "title": "All", "count": pages * 50, "find": ""}
    return {**head, "page": page, "pages": pages, "rows": rows, "loading": False}


def labelled(rig: Rig, field: str) -> None:
    """A find box is named by a label of its own, just before it, saying what its placeholder
    says: iOS AutoFill read the switch beside the Remote tab's ("Phone") as its label and
    offered phone numbers."""
    found = rig.page.evaluate(
        """(id) => { const input = document.getElementById(id);
          const label = input.previousElementSibling;
          return [label && label.tagName === 'LABEL' && label.htmlFor === id,
                  label ? label.textContent : '', input.placeholder]; }""",
        field,
    )
    named, text, placeholder = found
    assert named and text and text == placeholder, (field, found)


def answer(rig: Rig, sid: str, ask: Any, message: dict) -> None:
    """QiTV's answer to `ask`, carrying its number back as QiTV's do (an unnumbered message
    reads as QiTV's own resend, which the page takes only for what it shows)."""
    rig.hub.send(sid, {**message, "n": ask.n})


def paired_sid(rig: Rig) -> str:
    mark = rig.events.mark()
    rig.pair()
    return rig.events.wait(Opened, after=mark).sid


def scenario_now_playing(rig: Rig) -> None:
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.locator("#nowName", has_text="Harbourline News").wait_for()
    assert "Evening bulletin" in rig.page.inner_text("#nowShow")
    width = rig.page.evaluate("parseFloat(document.getElementById('nowProg').style.width)")
    assert 30 < width < 60, width
    assert rig.page.locator(".seg [data-section=live].on").count() == 1
    rig.shot("now-playing")
    mark = rig.events.mark()
    rig.page.click("#now")
    rig.events.wait(Press, where=lambda e: e.button == "info" and not e.down, after=mark)


def scenario_remote_look(rig: Rig) -> None:
    """2.9.7: the Remote tab in the TV's language on a narrow phone: the HUD banner (the TV's
    tile colour), a long name cut short, nothing pushed off the screen, the switch in the
    channel list's header."""
    sid = paired_sid(rig)
    rig.page.set_viewport_size({"width": 320, "height": 700})
    name = "Harbourline News and Weather for Everyone"
    rig.hub.send(sid, {**STATE, "now": {**STATE["now"], "name": name, "tint": "#6a5f9e"}})
    rig.page.locator("#nowName", has_text="Harbourline News").wait_for()
    assert rig.page.locator("#now.hud").count() == 1
    colour = rig.page.evaluate(
        "getComputedStyle(document.getElementById('nowLogo')).backgroundColor"
    )
    assert colour == "rgb(106, 95, 158)", colour
    right = rig.page.evaluate("document.getElementById('listButton').getBoundingClientRect().right")
    assert right <= 320, right
    # calm: the banner alone across the screen (Channels an icon in the top line), its line
    # across its foot
    now = rig.page.locator("#now").bounding_box()
    assert now is not None and now["width"] >= 320 - 40 - 1, now
    track = rig.page.locator("#nowTrack").bounding_box()
    assert track is not None and track["width"] >= now["width"] - 30, (track, now)
    assert rig.page.locator(".top #listButton").is_visible()
    assert rig.page.locator("#tabs svg").count() == 0  # the tabs as words, as the TV's
    bar = rig.page.evaluate(
        "getComputedStyle(document.querySelector('#tabs .on'), '::before').backgroundColor"
    )
    assert bar == "rgb(224, 138, 95)", bar  # the orange bar over the tab open
    assert not rig.page.locator(".top .where").is_visible()  # the switch: Guide and Library
    rig.shot("remote-look")
    for selector in ("#listButton", "#menuButton"):  # a finger's 44 px
        assert rig.page.evaluate(HIT_44, selector), selector
    rig.hub.send(sid, {**STATE, "now": {"kind": "movie", "name": "Harbour Lights", "sub": "2024"}})
    rig.page.locator("#nowName", has_text="Harbour Lights").wait_for()
    assert rig.page.locator("#nowTrack").is_hidden()  # no length known: no empty line
    mark = rig.events.mark()
    rig.page.click("#listButton")
    answer(
        rig, sid, rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark), CHANNELS
    )
    rig.page.wait_for_selector("#zapRows .row >> nth=1")
    switch = rig.page.locator("#zap .where .switch")
    assert switch.get_attribute("role") == "switch"
    assert switch.get_attribute("aria-checked") == "false"
    box = switch.bounding_box()
    assert box is not None and box["x"] + box["width"] <= 320, box
    rig.shot("remote-look-list")


def scenario_guide_look(rig: Rig) -> None:
    """2.9.7: the Guide as the TV's channel menu: a thin number, the tile in the TV's colour,
    what's on with its line (a row without a programme has none, nor a Next line), the channel
    the TV plays as the warm row (no orange bar), no grey-filled find box."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    rows = [dict(r) for r in GUIDE["rows"]]
    rows[0]["tint"] = "#6a5f9e"
    rows[-1] = {k: v for k, v in rows[-1].items() if k not in ("now", "next")}
    answer(
        rig,
        sid,
        rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark),
        {**GUIDE, "rows": rows},
    )
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    first = rig.page.locator("#guideRows .row").nth(0)
    assert first.locator(".rnum.thin").inner_text() == rows[0]["num"]
    colour = first.locator(".logo").evaluate("e => getComputedStyle(e).backgroundColor")
    assert colour == "rgb(106, 95, 158)", colour
    assert rig.page.locator("#guideRows .row-next").count() == 0  # calm: no Next lines
    assert rig.page.locator("#guideRows .row").nth(2).locator(".prog").count() == 0
    playing = rig.page.locator("#guideRows .row.playing")
    shadow = playing.evaluate("e => getComputedStyle(e).boxShadow")
    assert "3px 0px 0px" not in shadow, shadow  # the warm row's edge, not the old orange bar
    fill = rig.page.evaluate(
        "getComputedStyle(document.getElementById('guideFind')).backgroundColor"
    )
    assert fill in ("rgba(0, 0, 0, 0)", "transparent"), fill  # an outline, not a grey box
    assert rig.page.locator(".top .where .switch").is_visible()  # in the top line
    size = rig.page.evaluate("getComputedStyle(document.getElementById('guideTitle')).fontSize")
    assert float(size[:-2]) <= 26, size  # a heading, not a giant title
    rig.shot("guide-look")


def scenario_library_look(rig: Rig) -> None:
    """2.9.7: the Library as the TV's: its tabs underlined, Refresh an icon, a genre's titles
    as the Library's generated cards two to a row (the TV's hue), a long title on two lines."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    assert rig.page.locator("#libraryChips.seg").count() == 1
    assert rig.page.locator("#libraryRefresh svg").count() == 1
    for selector in (".top .where .switch", "#libraryRefresh"):  # a finger's 44 px
        assert rig.page.evaluate(HIT_44, selector), selector
    assert not rig.page.locator("#libraryTitle").is_visible()  # the tabs say where
    switch = rig.page.locator(".top .where .switch").bounding_box()
    chips = rig.page.locator("#libraryChips").bounding_box()
    assert switch and chips and switch["y"] + switch["height"] <= chips["y"], (switch, chips)
    rig.shot("library-look-genres")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row.branch", has_text="Drama").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark)
    page = titles_page(0, 6)
    long = "A Very Long Documentary Title About the Salt Roads of Old"
    page["items"][1] = {"id": "c2", "title": long, "sub": "2024", "hue": 0.3, "plays": True}
    answer(rig, sid, ask, page)
    rig.page.wait_for_selector("#libraryRows .card >> nth=5")
    assert rig.page.locator("#libraryRows.cards").count() == 1
    card = rig.page.locator("#libraryRows .card").nth(1)
    box = card.bounding_box()
    assert box is not None and 1.4 < box["height"] / box["width"] < 1.6, box  # 2:3, as the TV's
    background = card.evaluate("e => getComputedStyle(e).backgroundImage")
    assert "linear-gradient" in background, background
    title = card.locator(".card-title")
    lines = title.evaluate(
        "e => Math.round(e.clientHeight / parseFloat(getComputedStyle(e).lineHeight))"
    )
    assert lines <= 2, lines
    below = rig.page.locator("#libraryRows .card").nth(3).bounding_box()
    assert below is not None and below["y"] >= box["y"] + box["height"], (box, below)  # no overlap
    assert title.is_visible()
    rig.shot("library-look")


LOADED = "(s) => [...document.querySelectorAll(s)].filter((i) => i.naturalWidth > 0).length"


def scenario_pictures(rig: Rig) -> None:
    """At home, QiTV's pictures over its tiles and cards: the now-playing logo (kept while it
    is drawn again), the Guide's logos, the Library's posters (2:3, as the cards were: nothing
    moves when they land, a poster says its own title). A picture that fails leaves its card as
    it was; it is asked for again after 20 s while its card shows, not before."""
    rig.allowed.append("404")  # the picture that fails, on purpose
    sid = paired_sid(rig)
    shelf = rig.hub.pictures

    def logo(n: int) -> str:
        return shelf.issue(sid, f"https://logos.invalid/logo-{n}.png", "logo")

    def poster(n: int) -> str:
        return shelf.issue(sid, f"https://posters.invalid/poster-{n}.png", "poster")

    tile = rig.page.locator("#nowLogo")
    rig.hub.send(sid, STATE)
    rig.page.locator("#nowName", has_text="Harbourline News").wait_for()
    before = tile.bounding_box()
    rig.hub.send(sid, {**STATE, "now": {**STATE["now"], "tint": "#6a5f9e", "img": logo(1)}})
    rig.page.wait_for_selector("#nowLogo img.pic.in")
    assert rig.page.evaluate(LOADED, "#nowLogo img.pic") == 1
    assert tile.bounding_box() == before, (before, tile.bounding_box())
    shown = rig.page.evaluate("document.querySelector('#nowLogo img.pic').dataset.token")
    rig.page.wait_for_timeout(1300)  # drawn again each second: the same picture stays
    assert rig.page.locator("#nowLogo img.pic").count() == 1
    assert rig.page.evaluate("document.querySelector('#nowLogo img.pic').dataset.token") == shown
    fit = rig.page.evaluate("getComputedStyle(document.querySelector('#nowLogo img')).objectFit")
    assert fit == "contain", fit  # a logo whole, as the TV draws it
    rig.page.wait_for_timeout(300)  # its fade in
    rig.shot("shot-now-playing")
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    rows = [{**row, "img": logo(i + 1)} for i, row in enumerate(GUIDE["rows"])]
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark)
    answer(rig, sid, ask, {**GUIDE, "rows": rows})
    rig.page.wait_for_selector("#guideRows .row .logo img.pic.in >> nth=2")
    assert rig.page.evaluate(LOADED, "#guideRows .logo img.pic") == 3
    initials = (
        rig.page.locator("#guideRows .logo").nth(0).evaluate("e => getComputedStyle(e).color")
    )
    assert initials == "rgba(0, 0, 0, 0)", initials  # its initials go with its picture
    rig.page.wait_for_timeout(300)
    rig.shot("shot-guide-logos")
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row.branch", has_text="Drama").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark)
    page = titles_page(0, 6)
    for i, item in enumerate(page["items"]):
        item.update(img=poster(i + 1), hue=round((0.1 + i * 0.17) % 1, 3), plays=True)
    page["items"][2]["img"] = "AAAAAAAAAAAAAAAAAAAAAA"  # a token QiTV never gave: it fails
    flaky = shelf.issue(sid, "https://posters.invalid/flaky-4.png", "poster")
    page["items"][3]["img"] = flaky  # its host fails once, then answers
    requests: list[str] = []
    rig.page.on("request", lambda request: requests.append(request.url))
    answer(rig, sid, ask, page)
    rig.page.wait_for_selector("#libraryRows .card >> nth=5")
    cards = rig.page.locator("#libraryRows .card")
    rig.page.wait_for_function(
        "() => document.querySelectorAll('#libraryRows .card img.pic.in').length === 4"
    )
    without = (
        "(n) => { const c = document.querySelectorAll('#libraryRows .card')[n];"
        " return c && !c.querySelector('img'); }"
    )
    rig.page.wait_for_function(without, arg=2)
    rig.page.wait_for_function(without, arg=3)
    failed_at = time.monotonic()
    rig.page.wait_for_timeout(1000)
    rig.hub.send(sid, page)  # drawn again (QiTV's own resend) soon after: not asked again
    rig.page.wait_for_selector("#libraryRows .card >> nth=5")
    rig.page.wait_for_timeout(500)
    assert sum(flaky in url for url in requests) == 1, requests
    # 20 s on, while its card shows, it is asked for again: and now it comes.
    rig.page.wait_for_function(
        "(n) => { const c = document.querySelectorAll('#libraryRows .card')[n];"
        " const i = c && c.querySelector('img.pic.in'); return i && i.naturalWidth > 0; }",
        arg=3,
        timeout=30000,
    )
    waited = time.monotonic() - failed_at
    assert 19 <= waited <= 28, waited
    failed, pictured = cards.nth(2), cards.nth(0)
    assert "linear-gradient" in failed.evaluate("e => getComputedStyle(e).backgroundImage")
    title = failed.evaluate("e => getComputedStyle(e.querySelector('.card-title')).color")
    assert title == "rgb(255, 255, 255)", title
    assert "pictured" not in (failed.get_attribute("class") or "")
    assert "pictured" in (pictured.get_attribute("class") or "")
    title = pictured.evaluate("e => getComputedStyle(e.querySelector('.card-title')).color")
    assert title == "rgba(0, 0, 0, 0)", title
    assert "Harbour Lights" in pictured.inner_text()  # its name, for a screen reader too
    fit = pictured.evaluate("e => getComputedStyle(e.querySelector('img')).objectFit")
    assert fit == "cover", fit
    boxes = [cards.nth(i).bounding_box() for i in range(6)]
    for box in boxes:  # 2:3 each, the failed card as large as the pictured ones
        assert box is not None and 1.45 < box["height"] / box["width"] < 1.55, box
        assert abs(box["width"] - boxes[0]["width"]) < 0.5, boxes
    picture = pictured.locator("img").bounding_box()
    assert picture is not None and boxes[0] is not None
    assert abs(picture["height"] - boxes[0]["height"]) < 1, (picture, boxes[0])  # it fills its card
    rig.page.wait_for_timeout(300)
    rig.shot("shot-library-posters")
    # The one QiTV never gave was asked twice: at first, and once 20 s on (then it waits longer).
    assert sum("AAAAAAAAAAAAAAAAAAAAAA" in url for url in requests) == 2, requests


KNOB_SIDE = """(s) => {
  const sw = document.querySelector(s);
  const knob = sw.querySelector('.knob').getBoundingClientRect();
  const box = sw.getBoundingClientRect();
  return knob.left + knob.width / 2 > box.left + box.width / 2 ? 'right' : 'left';
}"""


HIT_44 = """(s) => {
  const e = document.querySelector(s);
  const b = e.getBoundingClientRect();
  const x = b.left + b.width / 2, y = b.top + b.height / 2;
  return [[x, y - 21], [x, y + 21], [x - 21, y], [x + 21, y]].every(([px, py]) => {
    const hit = document.elementFromPoint(px, py);
    return hit !== null && (hit === e || e.contains(hit));
  });
}"""


def scenario_timetable_here(rig: Rig) -> None:
    """2.9.7: watching on the phone, a timetable's Watch names the channel above the player:
    its name alone (not its number and tile's initials run together)."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    rig.page.click(".top .where .switch")  # on: a tap plays here
    rig.page.wait_for_selector(".top .where .switch[aria-checked=true]")
    mark = rig.events.mark()
    rig.page.locator("#guideRows .row", has_text="Harbourline News").locator(".row-tap").click()
    rig.events.wait(Get, where=lambda e: e.what == "timetable", after=mark)
    rig.page.wait_for_selector("[data-screen=timetable]:not([hidden])")
    assert rig.page.get_attribute("#timetableName .logo", "aria-hidden") == "true"
    mark = rig.events.mark()
    rig.page.click("#timetableWatch")
    rig.events.wait(WatchHere, after=mark)
    name = rig.page.inner_text("#playerName")
    assert name == "Harbourline News", name


def scenario_library_narrow(rig: Rig) -> None:
    """2.9.7: the Library's tabs in the longest words (Filipino) on a 320-px phone: on one line,
    nothing pushed off the screen."""
    from services import i18n

    i18n.set_language("fil")
    try:
        sid = paired_sid(rig)
    finally:
        i18n.set_language(None)
    rig.page.set_viewport_size({"width": 320, "height": 640})
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    fit = rig.page.evaluate(
        """() => { const tabs = [...document.querySelectorAll('#libraryChips button')];
        const tops = new Set(tabs.map((b) => Math.round(b.getBoundingClientRect().top)));
        const refresh = document.getElementById('libraryRefresh').getBoundingClientRect();
        return { lines: tops.size, refreshIn: refresh.right <= innerWidth,
                 page: document.documentElement.scrollWidth <= innerWidth,
                 tall: tabs.every((b) => b.getBoundingClientRect().height <= 40) }; }"""
    )
    rig.shot("library-narrow")
    assert fit == {"lines": 1, "refreshIn": True, "page": True, "tall": True}, fit


def scenario_rtl_look(rig: Rig) -> None:
    """2.9.7: right to left (Arabic, Hebrew, Persian, Urdu): a switch that is off has its knob
    on the inline-start side (the right), the Library's and Search's "Show on TV" alike."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.evaluate("document.documentElement.dir = 'rtl'")
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    assert rig.page.get_attribute(".top .where .switch", "aria-checked") == "false"
    assert rig.page.evaluate(KNOB_SIDE, ".top .where .switch") == "right"
    rig.shot("rtl-look")
    rig.page.click("[data-tab=remote]")
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])")
    rig.page.click("#searchButton")
    rig.page.wait_for_selector("[data-screen=search]:not([hidden])")
    toggle = rig.page.locator("#searchTv")
    assert toggle.get_attribute("role") == "switch", toggle.get_attribute("role")
    assert toggle.get_attribute("aria-checked") == "false"
    assert rig.page.evaluate(KNOB_SIDE, "#searchTv") == "right"
    rig.shot("rtl-search")


def scenario_screen_reader(rig: Rig) -> None:
    """What a screen reader says on the phone: the icon buttons in QiTV's language, Mute
    pressed while muted, and which bottom tab is open."""
    from services import i18n

    i18n.set_language("tr")
    try:
        sid = paired_sid(rig)
        menu = i18n.translate("Menu")
        rig.page.wait_for_selector(f'#menuButton[aria-label="{menu}"]', timeout=5000)
        for selector, english in (
            ("#menuButton", "Menu"),
            ("[data-key=up]", "Up"),
            ("[data-key=ok]", "OK"),  # its face says OK, as a remote's; its name is the language's
            ("[data-key=volup]", "Volume up"),
            ("[data-key=pp]", "Play or pause"),
            ("[data-key=chdown]", "Channel down"),
        ):
            label = rig.page.get_attribute(selector, "aria-label")
            assert label == i18n.translate(english) != english, (selector, label)
    finally:
        i18n.set_language(None)
    mute = "[data-key=mute]"
    assert rig.page.get_attribute(mute, "aria-pressed") == "false"
    rig.hub.send(sid, {**STATE, "muted": True})
    rig.page.wait_for_selector(f"{mute}[aria-pressed=true]", timeout=5000)
    rig.hub.send(sid, STATE)
    rig.page.wait_for_selector(f"{mute}[aria-pressed=false]", timeout=5000)
    assert rig.page.get_attribute("[data-tab=remote]", "aria-current") == "page"
    rig.page.click("[data-tab=guide]")
    rig.page.wait_for_selector("[data-tab=guide][aria-current=page]", timeout=5000)
    assert rig.page.get_attribute("[data-tab=remote]", "aria-current") is None
    faint = rig.page.evaluate(
        "getComputedStyle(document.documentElement).getPropertyValue('--faint').trim()"
    )
    assert faint == "rgba(238, 242, 246, 0.6)", faint


def scenario_back_to(rig: Rig) -> None:
    """2.6: while the TV offers where a channel come back to was left, the phone shows Resume
    with when; a tap asks the TV to go back; it goes once the TV no longer offers it."""
    sid = paired_sid(rig)
    rig.hub.send(sid, {**STATE, "back": "20:10"})
    rig.page.locator("#backTo", has_text="20:10").wait_for()
    assert "Resume" in rig.page.inner_text("#backTo"), rig.page.inner_text("#backTo")
    rig.shot("back-to")
    mark = rig.events.mark()
    rig.page.click("#backTo")
    rig.events.wait(Press, where=lambda e: e.button == "back_to" and not e.down, after=mark)
    rig.hub.send(sid, STATE)
    rig.page.locator("#backTo").wait_for(state="hidden")


def scenario_ask(rig: Rig) -> None:
    """2.6: QiTV's question on the phone that asked (stop a recording for its Watch?): a
    sheet over everything with the safe answer first; each answer carries the question's
    number back; Keep recording says nothing opened; a question gone on the TV closes, and so
    does one a reconnect left (its answer would go to a session that is gone)."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.locator("#nowName", has_text="Harbourline News").wait_for()
    question = "No stream is free: Harbourline News is recording. Stop the recording?"
    ask = {"t": "ask", "id": 7, "text": question, "yes": "Stop recording", "no": "Keep recording"}
    rig.hub.send(sid, ask)
    rig.page.locator("#askSheet").wait_for()
    assert rig.page.inner_text("#askText") == question, rig.page.inner_text("#askText")
    rig.shot("ask")
    mark = rig.events.mark()
    rig.page.click("#askYes")
    rig.events.wait(Answered, where=lambda e: e.n == 7 and e.yes, after=mark)
    rig.page.locator("#askSheet").wait_for(state="hidden")
    rig.hub.send(sid, {**ask, "id": 8})
    rig.page.locator("#askSheet").wait_for()
    mark = rig.events.mark()
    rig.page.click("#veil", position={"x": 20, "y": 20})  # tapped away: keep recording
    rig.events.wait(Answered, where=lambda e: e.n == 8 and not e.yes, after=mark)
    rig.hub.send(sid, {**ask, "id": 9})
    rig.page.locator("#askSheet").wait_for()
    rig.hub.send(sid, {"t": "unask", "id": 9})  # settled on the TV
    rig.page.locator("#askSheet").wait_for(state="hidden")
    rig.hub.send(sid, {**ask, "id": 10})
    rig.page.locator("#askSheet").wait_for()
    mark = rig.events.mark()
    rig.page.evaluate("import('./app.js').then((m) => m.default.conn.ws.close())")  # it slept
    rig.events.wait(Opened, after=mark, timeout=15)
    rig.page.locator("#askSheet").wait_for(state="hidden")  # the old session's: gone (2.9)


def scenario_rec_line(rig: Rig) -> None:
    """2.6: what records in the background shows under the now-playing card with its time;
    its menu goes back to the channel or stops the recording."""
    sid = paired_sid(rig)
    since = int(time.time()) - 3723
    rig.hub.send(sid, {**STATE, "rec": [{"id": "b1", "name": "Quayside Sport", "since": since}]})
    rig.page.locator("#recLine", has_text="Quayside Sport").wait_for()
    shown = rig.page.inner_text("#recTime")
    assert shown.startswith("1:02:"), shown
    rig.shot("rec-line")
    mark = rig.events.mark()
    rig.page.click("#recLine")
    rig.page.locator("#menuList button", has_text="Quayside Sport").click()
    rig.events.wait(RecAct, where=lambda e: e.slot == "b1" and e.act == "back", after=mark)
    rig.page.click("#recLine")
    rig.page.locator("#menuList button.danger").click()
    rig.events.wait(RecAct, where=lambda e: e.slot == "b1" and e.act == "stop", after=mark)
    rig.hub.send(sid, STATE)
    rig.page.locator("#recLine").wait_for(state="hidden")


def scenario_guide_tune(rig: Rig) -> None:
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")  # where the TV's channel list is
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark)
    assert (ask.list, ask.page, ask.find) == ("", 0, ""), ask
    answer(rig, sid, ask, GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    assert rig.page.locator("#guideRows .row.playing").count() == 1
    assert rig.page.inner_text("#guideTitle").startswith("All"), rig.page.inner_text("#guideTitle")
    assert rig.page.locator("#guideUp").is_visible()
    rig.shot("guide")
    mark = rig.events.mark()  # ▶ tunes at once
    rig.page.locator("#guideRows .row", has_text="Fernvale Sports").locator(".side").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "h2"
    mark = rig.events.mark()  # the row opens the channel's card, tuning nothing
    rig.page.locator("#guideRows .row", has_text="Fernvale Sports").locator(".row-tap").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "timetable", after=mark)
    assert ask.handle == "h2", ask
    assert not rig.events.of(OpenItem, after=mark)
    rig.page.click("#timetableBack")
    mark = rig.events.mark()  # up to the groups, into another, then find in it
    rig.page.click("#guideUp")
    ask = rig.events.wait(Get, where=lambda e: e.what == "groups", after=mark)
    assert (ask.page, ask.find) == (0, ""), ask
    answer(rig, sid, ask, GROUPS)
    rig.page.wait_for_selector("#guideRows .row.branch >> nth=2")
    labelled(rig, "guideFind")  # the groups' placeholder, the label with it
    assert rig.page.locator("#guideRows .group", has_text="Provider A").count() == 1
    assert rig.page.locator("#guideUp").is_hidden()
    rig.shot("groups")
    mark = rig.events.mark()
    rig.page.fill("#guideFind", "new")
    ask = rig.events.wait(Get, where=lambda e: e.what == "groups" and e.find == "new", after=mark)
    news = [row for row in GROUPS["rows"] if row["title"] == "News"]
    answer(rig, sid, ask, dict(GROUPS, find="new", rows=news))
    rig.page.wait_for_selector("#guideRows .row.branch")
    assert rig.page.locator("#guideRows .row.branch").count() == 1
    mark = rig.events.mark()
    rig.page.locator("#guideRows .row.branch", has_text="News").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark)
    assert (ask.list, ask.page, ask.find) == ("g3", 0, ""), ask
    mark = rig.events.mark()
    rig.page.fill("#guideFind", "fern")
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide" and e.find == "fern", after=mark)
    assert (ask.list, ask.page) == ("g3", 0), ask


def scenario_channel_list(rig: Rig) -> None:
    """Channels swaps the remote's arrows for the channel list, where the TV is, with the volume
    and channel buttons still below; a row tunes; groups and find as the Guide's; Channels again
    brings the arrows back, and the choice holds when the page opens again."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    mark = rig.events.mark()
    rig.page.click("#listButton")
    ask = rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark)
    assert (ask.list, ask.page, ask.find) == ("", 0, ""), ask
    answer(rig, sid, ask, CHANNELS)
    rig.page.wait_for_selector("#zapRows .row >> nth=2")
    assert rig.page.locator("#pad").is_hidden(), "the arrows still show"
    assert rig.page.locator("[data-key=volup]").is_visible(), "the volume went"
    assert rig.page.locator("#zapRows .row.playing").count() == 1
    assert rig.page.inner_text("#zapTitle").startswith("All"), rig.page.inner_text("#zapTitle")
    labelled(rig, "zapFind")
    rig.shot("channel-list")
    mark = rig.events.mark()  # a row tunes
    rig.page.locator("#zapRows .row", has_text="Fernvale Sports").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "h2"
    tuned = {**STATE["now"], "num": "2", "name": "Fernvale Sports"}
    rig.hub.send(sid, {**STATE, "now": tuned})  # the TV tuned: Watching moves
    rig.page.locator("#zapRows .row.playing", has_text="Fernvale Sports").wait_for(timeout=5000)
    assert rig.page.locator("#zapRows .row.playing").count() == 1
    mark = rig.events.mark()  # up to the groups, into one, then find in it
    rig.page.click("#zapUp")
    ask = rig.events.wait(Get, where=lambda e: e.what == "chgroups", after=mark)
    answer(rig, sid, ask, {**GROUPS, "t": "chgroups"})
    rig.page.wait_for_selector("#zapRows .row.branch >> nth=2")
    rig.shot("channel-list-groups")
    mark = rig.events.mark()
    rig.page.locator("#zapRows .row.branch", has_text="News").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark)
    assert ask.list == "g3", ask
    mark = rig.events.mark()
    rig.page.fill("#zapFind", "fern")
    ask = rig.events.wait(
        Get, where=lambda e: e.what == "channels" and e.find == "fern", after=mark
    )
    assert ask.list == "g3", ask
    rig.page.click("#listButton")  # the arrows again
    assert rig.page.locator("#pad").is_visible() and rig.page.locator("#zap").is_hidden()
    mark = rig.events.mark()
    rig.page.click("#listButton")
    rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark)
    mark = rig.events.mark()
    rig.page.reload()  # opened again: the list, where the TV is
    ask = rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark, timeout=10)
    assert ask.list == "", ask
    assert rig.page.locator("#zap").is_visible() and rig.page.locator("#pad").is_hidden()
    rig.page.set_viewport_size({"width": 320, "height": 568})
    answer(rig, rig.events.wait(Opened, after=mark).sid, ask, CHANNELS)
    rig.page.wait_for_selector("#zapRows .row >> nth=2")
    rig.shot("channel-list-narrow")


def scenario_find_both(rig: Rig) -> None:
    """On the groups, the find shows the groups it matches and, below them, the channels it
    finds: in the Guide (a row's ▶ tunes) and in the Remote tab's list (a row tunes)."""
    sid = paired_sid(rig)
    news = [row for row in GROUPS["rows"] if row["title"] == "News"]
    found = {**GROUPS, "find": "new", "rows": news, "channels": GUIDE["rows"][:1], "found": 1}
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark)
    mark = rig.events.mark()
    rig.page.click("#guideUp")
    rig.events.wait(Get, where=lambda e: e.what == "groups", after=mark)
    assert "channel" in (rig.page.get_attribute("#guideFind", "placeholder") or "")
    mark = rig.events.mark()
    rig.page.fill("#guideFind", "new")
    ask = rig.events.wait(Get, where=lambda e: e.what == "groups" and e.find == "new", after=mark)
    answer(rig, sid, ask, found)
    rig.page.locator("#guideRows .group", has_text="Channels").wait_for(timeout=5000)
    assert rig.page.locator("#guideRows .row.branch").count() == 1
    rig.shot("guide-find-both")
    mark = rig.events.mark()
    rig.page.locator("#guideRows .row", has_text="Harbourline News").locator(".side").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "h1"
    rig.page.click("[data-tab=remote]")
    mark = rig.events.mark()
    rig.page.click("#listButton")
    rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark)
    mark = rig.events.mark()
    rig.page.click("#zapUp")
    rig.events.wait(Get, where=lambda e: e.what == "chgroups", after=mark)
    mark = rig.events.mark()
    rig.page.fill("#zapFind", "new")
    ask = rig.events.wait(Get, where=lambda e: e.what == "chgroups" and e.find == "new", after=mark)
    bare = [{k: v for k, v in r.items() if k not in ("now", "next")} for r in GUIDE["rows"][:1]]
    answer(rig, sid, ask, {**found, "t": "chgroups", "channels": bare})
    rig.page.locator("#zapRows .group", has_text="Channels").wait_for(timeout=5000)
    mark = rig.events.mark()
    rig.page.locator("#zapRows .row", has_text="Harbourline News").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "h1"


def scenario_watch_here(rig: Rig) -> None:
    """Watching on this phone: More's Watch on this phone docks a player above the channel list
    and asks for what the TV plays; a channel tapped then plays here (its link in the player);
    the TV taking over stops it; TV | Phone switches, TV handing it back."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    rig.shot("more-watch-here")
    mark = rig.events.mark()
    rig.page.click("#watchHere")
    watch = rig.events.wait(WatchHere, after=mark)
    assert watch.handle == "", watch
    ask = rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark)
    answer(rig, sid, ask, CHANNELS)
    rig.page.wait_for_selector("#zapRows .row >> nth=2")
    assert rig.page.locator("#player").is_visible(), "no player"
    assert rig.page.locator("[data-key=volup]").is_hidden(), "the TV's buttons still show"
    assert rig.page.locator("#listButton").is_hidden(), "Channels shows while watching here"
    assert rig.page.locator("#zap .where .switch[aria-checked=true]").count() == 1
    rig.hub.send(sid, {"t": "play", "failed": True})  # nothing on the TV: pick one here
    rig.page.locator("#playerName", has_text="below").wait_for(timeout=5000)
    mark = rig.events.mark()
    rig.page.locator("#zapRows .row", has_text="Fernvale Sports").click()
    watch = rig.events.wait(WatchHere, after=mark)
    assert watch.handle == "h2", watch
    assert not rig.events.of(OpenItem, after=mark), "the TV was tuned"
    # A provider's stream is on another address than the page: the page's policy lets it in
    # (localhost is another origin than 127.0.0.1; the file is no video, so the player errs).
    rig.page.evaluate(
        "window.blocked = []; document.addEventListener('securitypolicyviolation', "
        "(e) => window.blocked.push(e.violatedDirective + ' ' + e.blockedURI))"
    )
    link = f"http://localhost:{rig.hub.port}/icon-192.png?stream=2"
    rig.hub.send(sid, {"t": "play", "url": link, "name": "Fernvale Sports", "num": "2"})
    rig.page.locator("#playerOut").wait_for(timeout=8000)  # it can't play this: the way out
    src = rig.page.evaluate("document.getElementById('video').getAttribute('src')")
    assert src == link, src
    assert rig.page.inner_text("#playerName") == "Fernvale Sports"
    blocked = rig.page.evaluate("window.blocked")
    assert not blocked, f"the page's policy blocked the stream: {blocked}"
    # Picture in picture as the page is left, where the browser does it (its own controls have
    # the button).
    assert rig.page.get_attribute("#video", "autopictureinpicture") is not None
    rig.shot("watch-here")
    rig.hub.send(sid, {"t": "play", "url": "javascript:alert(1)"})  # only http(s) plays
    rig.page.wait_for_timeout(300)
    assert rig.page.evaluate("document.getElementById('video').getAttribute('src')") == link
    # The Library, watching here: the player stays above it, the switch says Phone; a film
    # plays here, a series opens its seasons on the TV.
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    assert rig.page.locator("#player").is_visible(), "the player went with the tab"
    assert rig.page.locator(".top .where .switch[aria-checked=true]").count() == 1
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row.branch", has_text="Drama").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark)
    titles = [
        {"id": "m1", "title": "Harbour Lights", "sub": "1998", "plays": True},
        {"id": "s1", "title": "Harbour Watch", "sub": ""},
    ]
    head = {"t": "library", "section": "movies", "genre": "g2", "title": "Drama", "count": 2}
    answer(rig, sid, ask, {**head, "find": "", "page": 0, "pages": 1, "items": titles})
    rig.page.wait_for_selector("#libraryRows .row >> nth=1")
    rig.shot("watch-here-library")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row", has_text="Harbour Lights").click()
    assert rig.events.wait(WatchHere, after=mark).handle == "m1"
    assert rig.page.inner_text("#playerName") == "Harbour Lights"
    # It goes on where it stopped ("start"), reporting nothing before it got there; then how
    # far it got goes to QiTV (paused here), for the TV to go on from.
    film = f"http://localhost:{rig.hub.port}/icon-192.png?film=m1"
    rig.hub.send(sid, {"t": "play", "url": film, "name": "Harbour Lights", "start": 4320})
    rig.page.wait_for_function(
        "(url) => document.getElementById('video').getAttribute('src') === url", arg=film
    )
    mark = rig.events.mark()
    rig.page.evaluate("""() => { const v = document.getElementById('video');
          let at = 0;
          Object.defineProperty(v, 'duration', { value: 5400, configurable: true });
          Object.defineProperty(v, 'currentTime', {
            configurable: true, get: () => at, set: (value) => { at = value; } });
          v.dispatchEvent(new Event('timeupdate'));
          v.dispatchEvent(new Event('loadedmetadata')); }""")
    assert rig.page.evaluate("document.getElementById('video').currentTime") == 4320
    rig.page.wait_for_timeout(300)
    # nothing before where it goes on (a report at 4320 s, once there, is right: the media
    # element's own timeupdate may send it)
    early = [e.position_ms for e in rig.events.of(Position, after=mark) if e.position_ms < 4320000]
    assert not early, f"it reported {early} before going on"
    mark = rig.events.mark()
    rig.page.evaluate("""() => { const v = document.getElementById('video');
          v.currentTime = 4381; v.dispatchEvent(new Event('pause')); }""")
    where = rig.events.wait(Position, where=lambda e: e.position_ms != 4320000, after=mark)
    assert (where.position_ms, where.length_ms) == (4381000, 5400000), where
    # A film no phone plays (its sound, say): QiTV says why, where its name was, in full.
    rig.hub.send(sid, {"t": "play", "failed": True, "why": "sound"})
    rig.page.locator("#playerName", has_text="sound").wait_for(timeout=5000)
    assert rig.page.locator(".player-cap.why").count() == 1
    assert rig.page.evaluate("document.getElementById('video').getAttribute('src')") is None
    rig.shot("watch-here-why")
    # A recording (2.8) asked for through the relay: QiTV says it plays from home.
    rig.hub.send(sid, {"t": "play", "failed": True, "why": "rec_relay"})
    rig.page.locator("#playerName", has_text="recordings").wait_for(timeout=5000)
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row", has_text="Harbour Watch").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "s1"
    assert not rig.events.of(WatchHere, after=mark), "a series played here"
    rig.page.click("[data-tab=remote]")
    rig.hub.send(sid, {"t": "stop"})  # the TV took over
    rig.page.locator("#banner", has_text="TV").wait_for(timeout=5000)
    assert rig.page.locator("#player").is_hidden() and rig.page.locator("#now").is_visible()
    assert rig.page.locator("#zap .where .switch[aria-checked=false]").count() == 1
    mark = rig.events.mark()
    rig.page.click("#zap .where .switch")  # on: here
    rig.events.wait(WatchHere, after=mark)
    mark = rig.events.mark()
    rig.page.click("#zap .where .switch")  # off: the TV
    rig.events.wait(ToTv, after=mark)
    assert rig.page.locator("#player").is_hidden()


def scenario_providers(rig: Rig) -> None:
    """With two providers, the groups have the providers above them: All providers, then each;
    the one chosen is asked for once (source) and its groups come with its name."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    mark = rig.events.mark()
    rig.page.click("#guideUp")
    ask = rig.events.wait(Get, where=lambda e: e.what == "groups", after=mark)
    answer(rig, sid, ask, {**GROUPS, "pick": True, "source": "Provider A"})
    rig.page.wait_for_selector("#guideRows .row.branch >> nth=2")
    assert rig.page.inner_text("#guideTitle").startswith("Provider A"), rig.page.inner_text(
        "#guideTitle"
    )
    assert rig.page.locator("#guideUp").is_visible(), "no way up to the providers"
    assert rig.page.inner_text("#guideUp") == "Providers", rig.page.inner_text("#guideUp")
    mark = rig.events.mark()
    rig.page.click("#guideUp")
    ask = rig.events.wait(Get, where=lambda e: e.what == "sources", after=mark)
    sources = [
        {"id": "s0", "title": "All providers"},
        {"id": "s1", "title": "Provider A", "on": True},
        {"id": "s2", "title": "Provider B"},
    ]
    answer(rig, sid, ask, {"t": "sources", "rows": sources})
    rig.page.wait_for_selector("#guideRows .row.branch >> nth=2")
    assert rig.page.locator("#guideRows .row.branch.on", has_text="Provider A").count() == 1
    assert rig.page.locator("#guideFind").is_hidden() and rig.page.locator("#guideUp").is_hidden()
    rig.shot("providers")
    mark = rig.events.mark()
    rig.page.locator("#guideRows .row.branch", has_text="All providers").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "groups", after=mark)
    assert ask.source == "s0", ask
    answer(rig, sid, ask, {**GROUPS, "pick": True, "source": "All providers"})
    rig.page.locator("#guideTitle", has_text="All providers").wait_for(timeout=5000)
    mark = rig.events.mark()
    rig.page.fill("#guideFind", "news")  # the find asks again, without choosing again
    ask = rig.events.wait(Get, where=lambda e: e.what == "groups" and e.find == "news", after=mark)
    assert ask.source == "", ask


def scenario_guide_pages(rig: Rig) -> None:
    """Opened on the TV's channel, page 3 of 5: the channel shows, the pages above and below
    come as the list scrolls, and what shows stays put."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark)
    mark = rig.events.mark()
    answer(rig, sid, ask, channels_page(2, 5, playing=10))
    rig.page.wait_for_selector("#guideRows .row.playing")
    assert rig.page.locator("#guideRows .row.playing").is_visible()
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide" and e.page == 1, after=mark)
    assert ask.list == "g2", ask
    top = rig.page.evaluate(
        "document.querySelector('#guideRows .playing').getBoundingClientRect().top"
    )
    answer(rig, sid, ask, channels_page(1, 5))
    rig.page.wait_for_selector("#guideRows .row >> nth=99")
    moved = rig.page.evaluate(
        "document.querySelector('#guideRows .playing').getBoundingClientRect().top"
    )
    assert abs(moved - top) < 2, (top, moved)  # the page above went above
    mark = rig.events.mark()
    rig.page.locator("#guideRows .row >> nth=99").scroll_into_view_if_needed()
    rig.events.wait(Get, where=lambda e: e.what == "guide" and e.page == 3, after=mark)


def scenario_timetable(rig: Rig) -> None:
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    mark = rig.events.mark()
    rig.page.locator("#guideRows .row", has_text="Harbourline News").locator(".row-tap").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "timetable", after=mark)
    assert ask.handle == "h1", ask
    rig.page.wait_for_selector("[data-screen=timetable]:not([hidden])")
    loading = {"t": "timetable", "id": "h1", "name": "Harbourline News", "num": "1", "rows": []}
    rig.hub.send(sid, dict(loading, loading=True))  # its guide is still on its way
    rig.page.locator("#timetableRows .empty", has_text="Loading").wait_for()
    rows = [
        dict(programme("Morning edition", -140, -80), id="p1"),  # the archive keeps it
        dict(programme("Midday", -80, -20)),  # past, not kept
        dict(programme("Evening bulletin", -20, 25), on=True, id="h1", about="The day's news."),
        dict(programme("Weather", 25, 55)),
    ]
    for row in rows:
        row.setdefault("on", False)
    rig.hub.send(sid, dict(loading, rows=rows))
    rig.page.wait_for_selector("#timetableRows .slot >> nth=3")
    assert rig.page.locator("#timetableRows .slot.playing").count() == 1
    assert rig.page.locator("#timetableRows .slot.still").count() == 1
    assert rig.page.locator("[data-tab=guide].on").count() == 1
    rig.shot("timetable")
    mark = rig.events.mark()
    rig.page.locator("#timetableRows .slot", has_text="Morning edition").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "p1"
    mark = rig.events.mark()
    rig.page.click("#timetableWatch")
    assert rig.events.wait(OpenItem, after=mark).handle == "h1"
    rig.page.click("#timetableBack")
    rig.page.wait_for_selector("[data-screen=guide]:not([hidden])")


def scenario_search_mirror(rig: Rig) -> None:
    """Search is the phone's own: the TV's search isn't opened, the text goes to QiTV (not to
    the TV's search), the results show, a tap opens one, Enter only puts the keyboard away.
    Show on TV: the TV's search opens and shows what is typed, Enter presses its OK."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("#searchButton")
    rig.page.wait_for_selector("[data-screen=search]:not([hidden])")
    assert rig.page.evaluate("document.activeElement.id") == "searchInput"
    rig.page.keyboard.type("harb", delay=30)
    query = rig.events.wait(Query, where=lambda e: e.text == "harb", after=mark)
    assert not query.tv, query
    assert not rig.events.of(Press, after=mark), "the TV's search was opened"
    rig.hub.send(sid, RESULTS)
    rig.page.wait_for_selector("#searchRows .row >> nth=1")
    groups = rig.page.locator("#searchRows .group").all_inner_texts()
    assert len(groups) == 2, groups
    rig.shot("search")
    rig.hub.send(sid, {**RESULTS, "q": "har", "groups": []})  # an older text's: not shown
    rig.page.wait_for_timeout(300)
    assert rig.page.locator("#searchRows .row").count() == 2
    mark = rig.events.mark()
    rig.page.locator("#searchRows .row", has_text="Harbour Lights").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "r2"
    mark = rig.events.mark()
    rig.page.focus("#searchInput")
    rig.page.keyboard.press("Enter")
    rig.page.wait_for_timeout(400)
    assert not rig.events.of(Press, after=mark), "Enter pressed the TV's OK"
    mark = rig.events.mark()  # Show on TV
    rig.page.click("#searchTv")
    rig.events.wait(Press, where=lambda e: e.button == "search" and not e.down, after=mark)
    query = rig.events.wait(Query, where=lambda e: e.text == "harb" and e.tv, after=mark)
    assert rig.page.locator("#searchTv[aria-checked=true]").count() == 1
    mark = rig.events.mark()
    rig.page.focus("#searchInput")
    rig.page.keyboard.press("Enter")
    rig.events.wait(Press, where=lambda e: e.button == "ok" and not e.down, after=mark)


def scenario_library_open(rig: Rig) -> None:
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    assert (ask.section, ask.page, ask.find) == ("movies", 0, ""), ask
    answer(rig, sid, ask, GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    assert rig.page.locator("#libraryRows .group", has_text="Provider A").count() == 1
    assert rig.page.locator("#libraryChips").is_visible()
    rig.shot("genres")
    mark = rig.events.mark()  # the find finds genres and, below them, the section's titles
    rig.page.fill("#libraryFind", "harb")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres" and e.find == "harb", after=mark)
    harbour = {"id": "c1", "title": "Harbour Lights", "sub": "1998"}
    found = {**GENRES, "find": "harb", "rows": [], "titles": [harbour], "found": 1}
    answer(rig, sid, ask, found)
    rig.page.locator("#libraryRows .group", has_text="Movies").wait_for()
    rig.shot("genres-find")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row", has_text="Harbour Lights").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "c1"
    mark = rig.events.mark()
    rig.page.fill("#libraryFind", "")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres" and e.find == "", after=mark)
    answer(rig, sid, ask, GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    mark = rig.events.mark()  # into a genre; its titles come as the list scrolls
    rig.page.locator("#libraryRows .row.branch", has_text="Drama").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark)
    assert (ask.section, ask.genre, ask.page, ask.find) == ("movies", "g2", 0, ""), ask
    answer(rig, sid, ask, titles_page(0, 50))
    rig.page.wait_for_selector("#libraryRows .row >> nth=49")
    assert rig.page.inner_text("#libraryTitle").startswith("Drama")
    assert rig.page.locator("#libraryChips").is_hidden()
    assert rig.page.locator("#libraryUp").is_visible()
    rig.shot("library")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row >> nth=49").scroll_into_view_if_needed()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library" and e.page == 1, after=mark)
    assert ask.genre == "g2", ask
    answer(rig, sid, ask, titles_page(1, 10))
    rig.page.wait_for_selector("#libraryRows .row >> nth=59")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row", has_text="Harbour Lights").click()
    assert rig.events.wait(OpenItem, after=mark).handle == "c1"
    mark = rig.events.mark()  # the find box searches the genre, on QiTV
    rig.page.fill("#libraryFind", "harb")
    ask = rig.events.wait(Get, where=lambda e: e.what == "library" and e.find == "harb", after=mark)
    assert (ask.genre, ask.page) == ("g2", 0), ask
    mark = rig.events.mark()  # back up; Series; a failed load offers a retry
    rig.page.click("#libraryUp")
    rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    mark = rig.events.mark()
    rig.page.click("#libraryChips [data-lib=series]")
    ask = rig.events.wait(
        Get, where=lambda e: e.what == "genres" and e.section == "series", after=mark
    )
    failed = {"t": "genres", "section": "series", "find": "", "page": 0, "pages": 1, "rows": []}
    answer(rig, sid, ask, dict(failed, loading=False, failed=True))
    rig.page.wait_for_selector("#libraryRows .again")
    mark = rig.events.mark()
    rig.page.click("#libraryRows .again")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    assert (ask.section, ask.page) == ("series", 0), ask


def scenario_library_providers(rig: Rig) -> None:
    """2.16: with two providers or more that have films, the Library's genres have the
    providers above them, as the channel list's groups: All providers, then each; the one
    chosen is asked for once (source) and its genres come under its name. A provider whose
    lists failed says why, under Continue too, with the providers a tap away. An older QiTV
    says nothing of providers: no level above (as before), also for a phone that was on it
    when it came back to such a QiTV; Recordings have none either."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    assert ask.source == "", ask
    answer(rig, sid, ask, GENRES)  # an older QiTV's answer
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    for hidden in ("#libraryUp", "#libraryTitle"):  # no level above, the tabs say where
        assert rig.page.locator(hidden).is_hidden(), hidden
    failed = {
        **GENRES,
        "rows": [{"id": "g1", "title": "Continue", "count": 2}],
        "pick": True,
        "source": "Media Server",
        "failed": True,
        "why": "Couldn't reach the provider",
    }
    mark = rig.events.mark()
    rig.page.click("#libraryChips [data-lib=movies]")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    answer(rig, sid, ask, failed)
    rig.page.locator("#libraryRows .empty .why", has_text="Couldn't reach the provider").wait_for()
    assert rig.page.locator("#libraryRows .row.branch", has_text="Continue").count() == 1
    title = rig.page.inner_text("#libraryTitle")
    assert title == "Media Server", title
    assert rig.page.inner_text("#libraryUp") == "Providers", rig.page.inner_text("#libraryUp")
    assert rig.page.locator("#libraryChips").is_visible()
    rig.shot("library-failed")
    mark = rig.events.mark()
    rig.page.click("#libraryUp")
    ask = rig.events.wait(Get, where=lambda e: e.what == "libsources", after=mark)
    sources = [
        {"id": "s0", "title": "All providers"},
        {"id": "s1", "title": "Media Server", "on": True},
        {"id": "s2", "title": "Provider B"},
    ]
    answer(rig, sid, ask, {"t": "libsources", "rows": sources})
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=2")
    assert rig.page.locator("#libraryRows .row.branch.on", has_text="Media Server").count() == 1
    assert rig.page.inner_text("#libraryTitle") == "Providers"
    for hidden in ("#libraryFind", "#libraryUp", "#libraryChips"):
        assert rig.page.locator(hidden).is_hidden(), hidden
    rig.shot("library-providers")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row.branch", has_text="Provider B").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    assert (ask.source, ask.section) == ("s2", "movies"), ask
    answer(rig, sid, ask, {**GENRES, "pick": True, "source": "Provider B"})
    rig.page.locator("#libraryTitle", has_text="Provider B").wait_for(timeout=5000)
    assert rig.page.locator("#libraryRows .empty").count() == 0
    mark = rig.events.mark()
    rig.page.fill("#libraryFind", "drama")  # the find asks again, without choosing again
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres" and e.find == "drama", after=mark)
    assert ask.source == "", ask
    answer(rig, sid, ask, {**GENRES, "find": "drama", "pick": True, "source": "Provider B"})
    rig.page.fill("#libraryFind", "")
    mark = rig.events.mark()
    rig.page.click("#libraryChips [data-lib=recordings]")
    ask = rig.events.wait(Get, where=lambda e: e.section == "recordings", after=mark)
    assert rig.page.locator("#libraryUp").is_hidden()
    assert rig.page.locator("#libraryTitle").is_hidden()
    # On the providers level, the phone comes back to a QiTV whose hello doesn't say
    # "libsources" (another TV, an older QiTV): the genres again, and no level above them.
    mark = rig.events.mark()
    rig.page.click("#libraryChips [data-lib=movies]")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    answer(rig, sid, ask, {**GENRES, "pick": True, "source": "Provider B"})
    rig.page.locator("#libraryTitle", has_text="Provider B").wait_for(timeout=5000)
    mark = rig.events.mark()
    rig.page.click("#libraryUp")
    rig.events.wait(Get, where=lambda e: e.what == "libsources", after=mark)
    core = rig.hub._core
    hello = core.hello
    core.hello = lambda: {k: v for k, v in hello().items() if k != "can"}
    mark = rig.events.mark()
    rig.page.evaluate("import('./app.js').then((m) => m.default.conn.ws.close())")  # it slept
    rig.events.wait(Opened, after=mark, timeout=15)
    again = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark, timeout=10)
    answer(rig, again.sid, again, {**GENRES, "pick": True, "source": "Provider B"})
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    asked = [e.what for e in rig.events.of(Get, after=mark)]
    assert "libsources" not in asked, asked  # never asked of a QiTV that can't answer it
    assert rig.page.locator("#libraryChips").is_visible()
    assert rig.page.locator("#libraryFind").is_visible()
    for hidden in ("#libraryUp", "#libraryTitle"):  # (its "pick" not trusted)
        assert rig.page.locator(hidden).is_hidden(), hidden


def scenario_recordings(rig: Rig) -> None:
    """2.9.7: the Library's Recordings: its rows, a recording that plays, an airing's own
    actions (a menu of what QiTV listed), each sent back by its row's handle."""
    from services.remote.protocol import DeskAct

    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    mark = rig.events.mark()
    rig.page.click("#libraryChips [data-lib=recordings]")
    ask = rig.events.wait(
        Get, where=lambda e: e.what == "genres" and e.section == "recordings", after=mark
    )
    rows = [
        {"id": "k1", "title": "Coming up", "count": 2},
        {"id": "k2", "title": "All", "count": 3},
        {"id": "k3", "title": "Northwind News", "count": 2},
    ]
    head = {"t": "genres", "section": "recordings", "find": "", "page": 0, "pages": 1}
    answer(rig, sid, ask, {**head, "rows": rows, "loading": False})
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=2")
    rig.shot("recordings")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row.branch", has_text="Coming up").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark)
    assert (ask.section, ask.genre) == ("recordings", "k1"), ask
    stop = {"do": "stop", "label": "Stop", "danger": True}
    skip = {"do": "skip", "label": "Skip", "danger": False}
    rec = {"text": "REC", "tone": "live"}
    items = [
        {
            "id": "a1",
            "title": "Evening News",
            "sub": "Northwind News",
            "acts": [stop],
            "badge": rec,
        },
        {"id": "a2", "title": "Late film", "sub": "Fri 01:00 · Harbor News 24", "acts": [skip]},
    ]
    page = {"t": "library", "section": "recordings", "genre": "k1", "title": "Coming up"}
    answer(rig, sid, ask, {**page, "count": 2, "find": "", "page": 0, "pages": 1, "items": items})
    rig.page.wait_for_selector("#libraryRows .row >> nth=1")
    assert rig.page.inner_text("#libraryUp") == "Recordings"  # back up to Recordings' rows
    assert rig.page.locator("#libraryRows .tag.live", has_text="REC").count() == 1  # as the TV's
    rig.shot("recordings-coming")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row", has_text="Late film").click()
    rig.page.wait_for_selector("#menuList button")
    assert rig.page.inner_text("#menuTitle") == "Late film"
    rig.shot("recordings-acts")
    rig.page.locator("#menuList button", has_text="Skip").click()
    act = rig.events.wait(DeskAct, after=mark)
    assert (act.handle, act.do) == ("a2", "skip"), act
    assert rig.events.of(OpenItem, after=mark) == []  # an airing doesn't open as a title


def scenario_recordings_home(rig: Rig) -> None:
    """2.9.7: the phone's Recordings opens on one page, as the desktop's Tonight: what records
    now (one banner, a compact row each, Stop and Watch), the next airings (Coming up › for
    the rest), the latest recordings as cards, All recordings › for the channels' rows."""
    from services.remote.protocol import DeskAct

    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    mark = rig.events.mark()
    rig.page.click("#libraryChips [data-lib=recordings]")
    ask = rig.events.wait(
        Get, where=lambda e: e.what == "genres" and e.section == "recordings", after=mark
    )
    stop = {"do": "stop", "label": "Stop", "danger": True}
    watch = {"do": "watch", "label": "Watch", "danger": False}
    now = [
        {
            "id": f"n{k}",
            "title": t,
            "channel": c,
            "tint": "#6a5f9e",
            "elapsed_s": 600,
            "until": time.time() + 1800,
            "acts": [watch, stop],
        }
        for k, (t, c) in enumerate(
            [
                ("Evening News", "Northwind News"),
                ("Night Match", "Harbor Sports"),
                ("", "Copperline World"),
            ]
        )
    ]
    skip = {"do": "skip", "label": "Skip", "danger": False}
    coming = [
        {
            "id": "a1",
            "title": "Late film",
            "channel": "Harbor News 24",
            "tint": "#2f6f7a",
            "time": "01:00",
            "day": "FRI",
            "kind": "REPEATS",
            "acts": [skip],
        },
        {
            "id": "a2",
            "title": "Kitchen Stories",
            "channel": "Northwind News",
            "tint": "#6a5f9e",
            "time": "20:00",
            "day": "SAT",
            "kind": "NO STREAM FREE",
            "badge": {"text": "NO STREAM FREE", "tone": "warn"},  # a clash: the TV's yellow
            "acts": [skip],
        },
    ]
    recent = [
        {
            "id": "r1",
            "title": "Night Match",
            "sub": "Harbor Sports · Thu 5 Nov",
            "hue": 0.7,
            "len": "1h 52m",
            "badge": {"text": "NEW", "tone": "accent"},
            "plays": True,
        },
        {
            "id": "r2",
            "title": "Morning Show",
            "sub": "Northwind News · Wed 4 Nov",
            "hue": 0.1,
            "len": "52 min",
            "plays": True,
        },
    ]
    home = {
        "now": now,
        "coming": coming,
        "more": 3,
        "coming_key": "k1",
        "recent": recent,
        "recorded": 4,
    }
    rows = [
        {"id": "k1", "title": "Coming up", "count": 5},
        {"id": "k2", "title": "All", "count": 4},
        {"id": "k3", "title": "Northwind News", "count": 2},
    ]
    head = {"t": "genres", "section": "recordings", "find": "", "page": 0, "pages": 1}
    answer(rig, sid, ask, {**head, "rows": rows, "home": home, "loading": False})
    rig.page.wait_for_selector("#libraryRows .rechud")
    assert rig.page.locator("#libraryRows .rechud").count() == 1
    assert rig.page.locator("#libraryRows .rechud .rec-now").count() == 3
    assert rig.page.locator("#libraryRows .coming").count() == 2
    assert rig.page.locator("#libraryRows .card").count() == 2
    rig.shot("recordings-home")
    assert rig.page.locator("#libraryRows .row.coming .tag.warn").count() == 1  # as the TV's
    clock = rig.page.locator("#libraryRows .rec-now").nth(2).locator(".sub")
    first = clock.inner_text()
    rig.page.wait_for_timeout(2200)  # two of the page's 1-second ticks
    assert clock.inner_text() != first, first  # it counts on, as the TV's
    card = rig.page.locator("#libraryRows .cardrow .card").first.bounding_box()
    assert card and card["height"] > card["width"] * 0.55, card  # 16:10, not a 50 px button
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .rec-now").nth(0).locator("button", has_text="Stop").click()
    act = rig.events.wait(DeskAct, after=mark)
    assert (act.handle, act.do) == ("n0", "stop"), act
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .more", has_text="Coming up").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark)
    assert (ask.section, ask.genre) == ("recordings", "k1"), ask
    # every airing as the home drew them; what records now the warm row with its line
    recording = {
        **now[0],
        "time": "21:00",
        "day": "THU",
        "kind": "REC",
        "badge": {"text": "REC", "tone": "live"},
    }
    page = {"t": "library", "section": "recordings", "genre": "k1", "title": "Coming up"}
    listed = [recording, *coming]
    answer(rig, sid, ask, {**page, "count": 3, "find": "", "page": 0, "pages": 1, "items": listed})
    rig.page.wait_for_selector("#libraryRows .row.coming >> nth=2")
    assert rig.page.locator("#libraryRows .row.coming.playing").count() == 1
    assert rig.page.locator("#libraryRows .row.coming.playing .prog").count() == 1
    assert rig.page.locator("#libraryRows .row.coming.playing .tag.live").count() == 1
    rig.shot("recordings-coming-all")
    mark = rig.events.mark()
    rig.page.click("#libraryUp")  # back: the home again
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    answer(rig, sid, ask, {**head, "rows": rows, "home": home, "loading": False})
    rig.page.wait_for_selector("#libraryRows .rechud")
    rig.page.locator("#libraryRows .more", has_text="All recordings").click()
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    titles = rig.page.locator("#libraryRows .row.branch .title").all_inner_texts()
    assert titles == ["All", "Northwind News"], titles  # Coming up is the home's own
    assert rig.page.locator("#libraryUp").is_visible()
    rig.shot("recordings-all")
    rig.page.click("#libraryUp")  # the home again
    rig.page.wait_for_selector("#libraryRows .rechud")


def scenario_lists_after_reconnect(rig: Rig) -> None:
    """An answer to an earlier ask shows nothing; after a reconnect (the phone slept) the list
    shown comes again, asked by its key, which holds across sessions."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    mark = rig.events.mark()
    rig.page.locator("#libraryRows .row.branch", has_text="Drama").click()
    ask = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark)
    rig.hub.send(sid, {**titles_page(0, 50), "n": ask.n + 7})  # another ask's answer
    rig.page.wait_for_timeout(500)
    assert rig.page.locator("#libraryRows .row").count() == 0, "an earlier ask's answer showed"
    answer(rig, sid, ask, titles_page(0, 50))
    rig.page.wait_for_selector("#libraryRows .row >> nth=49")
    mark = rig.events.mark()
    rig.page.evaluate("import('./app.js').then((m) => m.default.conn.ws.close())")  # it slept
    rig.events.wait(Opened, after=mark, timeout=15)
    again = rig.events.wait(Get, where=lambda e: e.what == "library", after=mark, timeout=10)
    assert (again.section, again.genre, again.page) == ("movies", "g2", 0), again
    answer(rig, again.sid, again, titles_page(0, 50))  # its new session's
    rig.page.wait_for_selector("#libraryRows .row >> nth=49")


def scenario_more_numpad(rig: Rig) -> None:
    paired_sid(rig)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    rig.shot("more")
    mark = rig.events.mark()
    rig.page.click("#moreSheet [data-key=d7]")
    rig.events.wait(Press, where=lambda e: e.button == "d7" and not e.down, after=mark)
    rig.page.click("#moreSheet [data-close]")
    rig.page.wait_for_selector("#moreSheet", state="hidden")


def scenario_stop(rig: Rig) -> None:
    """2.6: Stop: nothing plays on the TV, nothing streams (as X and ■ there); 2.16: on the
    remote itself, between Search and More (More no longer has it)."""
    paired_sid(rig)
    stop = rig.page.locator(".trio [data-key=stop]")
    assert stop.is_visible() and stop.inner_text().strip() == "Stop", stop.inner_text()
    keys = rig.page.evaluate(
        "[...document.querySelectorAll('.trio > button')].map((b) => b.dataset.key || b.id)"
    )
    assert keys == ["back", "searchButton", "stop", "moreButton"], keys
    mark = rig.events.mark()
    stop.click()
    rig.events.wait(Press, where=lambda e: e.button == "stop" and not e.down, after=mark)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    assert rig.page.locator("#moreSheet [data-key=stop]").count() == 0, "a second Stop in More"


TRIO_LAYOUT = """() => {
  const all = (s) => [...document.querySelectorAll(s)];
  const keys = all('.trio > .round').map((b) => b.getBoundingClientRect());
  const rings = all('.trio .round .b').map((b) => b.getBoundingClientRect());
  const words = all('.trio .round > span:last-child');
  const tall = (w) => w.getBoundingClientRect().height > 1.8 * parseFloat(getComputedStyle(w).fontSize);
  return {
    keys: keys.length,
    touching: keys.slice(1).filter((b, i) => b.left < keys[i].right + 2).length,
    out: keys.filter((b) => b.left < 0 || b.right > innerWidth).length,
    smallest: Math.min(...rings.map((r) => Math.min(r.width, r.height))),
    wrapped: words.filter((w) => tall(w) || w.scrollWidth > w.clientWidth + 1).length,
  };
}"""


def scenario_pad_stop(rig: Rig) -> None:
    """2.16: the remote's four keys under the pad (Back, Search, Stop, More) on 320, 375 and 430
    px phones, with Resume and REC shown, in English and in the longest words (Greek): none off
    the screen, none touching another, each a finger's size, each word on one line."""
    from services import i18n

    for language in ("", "el"):
        i18n.set_language(language or None)
        try:
            sid = paired_sid(rig)
        finally:
            i18n.set_language(None)
        since = int(time.time()) - 60
        rec = [{"id": "b1", "name": "Quayside", "since": since}]
        rig.hub.send(sid, {**STATE, "back": "20:10", "rec": rec})
        rig.page.locator("#recLine").wait_for()
        for width, height in ((320, 568), (375, 667), (430, 932)):
            rig.page.set_viewport_size({"width": width, "height": height})
            rig.page.wait_for_timeout(200)
            rig.shot(f"pad-{language or 'en'}-{width}x{height}")
            fit = rig.page.evaluate(SMALL_LAYOUT)
            assert fit == {"out": [], "okFits": True}, (language, width, fit)
            trio = rig.page.evaluate(TRIO_LAYOUT)
            assert trio["keys"] == 4 and trio["touching"] == 0 and trio["out"] == 0, trio
            assert trio["smallest"] >= 40 and trio["wrapped"] == 0, (language, width, trio)
        rig.page.set_viewport_size({"width": 390, "height": 844})


def scenario_pip_close(rig: Rig) -> None:
    """While the TV shows a small picture, More's button says it closes it."""
    sid = paired_sid(rig)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    pip = rig.page.locator("#moreSheet [data-key=pip]")
    assert pip.inner_text().strip() == "Picture in picture", pip.inner_text()
    rig.hub.send(sid, dict(STATE, pip=True, recording=True))
    rig.page.locator("#moreSheet [data-key=pip].on").wait_for()
    # lit as it records: the remote's own Record key (2.7.2: no longer under More)
    assert rig.page.locator(".cluster [data-key=record].on").count() == 1
    assert rig.page.locator("#moreSheet [data-key=record]").count() == 0
    assert pip.inner_text().strip() == "Close picture in picture", pip.inner_text()
    rig.shot("more-pip")
    mark = rig.events.mark()
    pip.click()
    rig.events.wait(Press, where=lambda e: e.button == "pip" and not e.down, after=mark)
    rig.hub.send(sid, dict(STATE, pip=False))
    rig.page.locator("#moreSheet [data-key=pip]:not(.on)").wait_for()
    assert pip.inner_text().strip() == "Picture in picture", pip.inner_text()


def scenario_add_home(rig: Rig) -> None:
    """2.7.2: the menu offers Add to Home Screen; without a browser's install prompt it shows
    the steps; the LIVE key lights while the channel plays behind its live point."""
    sid = paired_sid(rig)
    rig.hub.send(sid, dict(STATE, now=dict(STATE["now"], behind_s=90)))
    rig.page.locator(".cluster [data-key=live].behind").wait_for()
    rig.page.click("#menuButton")
    rig.page.wait_for_selector("#menuSheet:not([hidden])")
    rig.page.locator("#menuList button", has_text="Add to Home Screen").click()
    rig.page.locator("#menuSheet:not([hidden]) .step").first.wait_for()
    assert rig.page.locator("#menuTitle").inner_text() == "Add to Home Screen"
    rig.shot("add-home")
    rig.hub.send(sid, STATE)
    rig.page.locator(".cluster [data-key=live]:not(.behind)").wait_for()


def scenario_guide_follows_tv(rig: Rig) -> None:
    """A Guide opened where the TV is follows the TV's channel: Watching moves, and a channel
    beyond the rows shown opens the Guide where the TV is again; a group the phone chose stays."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.locator("#guideRows .row.playing", has_text="Harbourline News").wait_for()
    sports = dict(STATE["now"], num="2", name="Fernvale Sports")
    mark = rig.events.mark()
    rig.hub.send(sid, dict(STATE, now=sports))  # zapped on the computer, within the rows
    rig.page.locator("#guideRows .row.playing", has_text="Fernvale Sports").wait_for()
    assert rig.page.locator("#guideRows .row.playing").count() == 1
    assert rig.page.locator("#guideRows .row.playing em").inner_text() == "Watching"
    rig.page.wait_for_timeout(500)
    assert not rig.events.of(Get, after=mark), "a channel in the rows needs no new list"
    far = dict(STATE["now"], num="77", name="Larkspur Kids")
    mark = rig.events.mark()
    rig.hub.send(sid, dict(STATE, now=far))  # a channel beyond the rows: where the TV is now
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark)
    assert (ask.list, ask.page, ask.find) == ("", 0, ""), ask
    answer(rig, sid, ask, GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    mark = rig.events.mark()  # the phone picks a group: the Guide stops following
    rig.page.click("#guideUp")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "groups", after=mark), GROUPS)
    mark = rig.events.mark()
    rig.page.locator("#guideRows .row.branch", has_text="News").click()
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    mark = rig.events.mark()
    rig.hub.send(sid, dict(STATE, now=far))
    rig.hub.send(sid, dict(STATE, now=sports))
    rig.page.locator("#guideRows .row.playing", has_text="Fernvale Sports").wait_for()
    rig.page.wait_for_timeout(800)
    assert not rig.events.of(Get, after=mark), "a group the phone chose followed the TV"


def drag(rig: Rig, dx: float, dy: float, hold_ms: int) -> None:
    box = rig.page.locator("#touchpad").bounding_box()
    assert box is not None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    rig.page.mouse.move(x, y)
    rig.page.mouse.down()
    rig.page.mouse.move(x + dx, y + dy, steps=4)
    rig.page.wait_for_timeout(hold_ms)
    rig.page.mouse.up()


def scenario_touchpad(rig: Rig) -> None:
    paired_sid(rig)
    rig.page.click("#menuButton")
    rig.page.locator("#menuList button", has_text="touchpad").click()
    rig.page.wait_for_selector("#touchpad:not([hidden])")
    rig.shot("touchpad")
    mark = rig.events.mark()
    drag(rig, 0, 60, 0)  # a flick down: one step
    up = rig.events.wait(Press, where=lambda e: not e.down, after=mark)
    assert (up.button, up.steps) == ("down", 1), up
    mark = rig.events.mark()
    drag(rig, 60, 0, 1200)  # a drag right that stays down: a held arrow from 250 ms
    up = rig.events.wait(Press, where=lambda e: not e.down, after=mark)
    assert up.button == "right" and up.steps >= 14, up  # held ~950 ms: steps_for(950) = 15
    mark = rig.events.mark()
    rig.page.click("#touchpad")  # a tap: OK
    rig.events.wait(Press, where=lambda e: e.button == "ok" and not e.down, after=mark)
    # The narrowest phone, the longest hint (Turkish): the hint stays inside the touchpad.
    rig.page.set_viewport_size({"width": 320, "height": 568})
    turkish = "Gezinmek için kaydırın · Tamam için dokunun"
    rig.page.evaluate("t => { document.querySelector('#touchpad span').textContent = t; }", turkish)
    pad = rig.page.locator("#touchpad").bounding_box()
    hint = rig.page.locator("#touchpad span").bounding_box()
    assert pad and hint, (pad, hint)
    inside = (
        hint["x"] >= pad["x"]
        and hint["y"] >= pad["y"]
        and hint["x"] + hint["width"] <= pad["x"] + pad["width"]
        and hint["y"] + hint["height"] <= pad["y"] + pad["height"]
    )
    assert inside, (pad, hint)
    rig.shot("touchpad-narrow")
    rig.page.reload()  # remembered on this phone
    rig.page.wait_for_selector("#touchpad:not([hidden])")


def touch_drag(rig: Rig, x: float, y: float, dy: float, *, steps: int = 6, ms: int = 120) -> None:
    """A finger at (x, y) moved `dy` down and lifted (Chrome's touch emulation)."""
    cdp = rig.page.context.new_cdp_session(rig.page)
    cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for k in range(1, steps + 1):
        point = {"x": x, "y": y + dy * k / steps}
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
        rig.page.wait_for_timeout(ms / steps)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


def scenario_sheet_swipe(rig: Rig) -> None:
    """2.8.10: More's sheet dragged down from its top closes, and a short drag springs back; a
    drag that starts on a key leaves it open; while it is open the remote under it holds still
    (an iPhone scrolled the page under a sheet a swipe could not scroll)."""
    paired_sid(rig)
    sheet = "#moreSheet"
    rig.page.click("#moreButton")
    rig.page.wait_for_selector(f"{sheet}:not([hidden])")
    held = rig.page.evaluate(
        "() => [document.body.classList.contains('sheet-open'),"
        " getComputedStyle(document.querySelector('.remote')).overflowY]"
    )
    assert held == [True, "hidden"], held
    grab = rig.page.locator(f"{sheet} .grab").bounding_box()
    assert grab is not None
    x, y = grab["x"] + grab["width"] / 2, grab["y"] + grab["height"] / 2
    touch_drag(rig, x, y, 40)  # short: it springs back
    rig.page.wait_for_timeout(300)
    state = rig.page.evaluate(
        "s => [document.querySelector(s).hidden, document.querySelector(s).style.transform]", sheet
    )
    assert state == [False, ""], state
    key = rig.page.locator(f"{sheet} [data-key=d5]").bounding_box()
    assert key is not None
    touch_drag(rig, key["x"] + key["width"] / 2, key["y"] + key["height"] / 2, 300)
    rig.page.wait_for_timeout(300)
    assert rig.page.evaluate("s => document.querySelector(s).hidden", sheet) is False
    rig.shot("sheet-open")
    touch_drag(rig, x, y, 320)  # down from its top: it closes
    rig.page.wait_for_selector(sheet, state="hidden")
    after = rig.page.evaluate(
        "() => [document.body.classList.contains('sheet-open'),"
        " getComputedStyle(document.querySelector('.remote')).overflowY,"
        " document.getElementById('veil').hidden]"
    )
    assert after == [False, "auto", True], after


def scenario_forget_clean(rig: Rig) -> None:
    """Forget this TV asks first (a tap beside the question forgets nothing); confirmed, the
    page goes to the scan screen and stays there, no reconnect after it."""
    paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("#menuButton")
    rig.page.locator("#menuList button", has_text="Forget this TV").click()
    rig.page.locator("#menuList .ask-text", has_text="Living room").wait_for()
    rig.shot("forget-ask")
    rig.page.click("#veil", position={"x": 20, "y": 20})  # tapped away: nothing forgotten
    rig.page.wait_for_selector("#menuSheet", state="hidden")
    rig.page.wait_for_timeout(300)
    assert not rig.events.of(Forgot, after=mark), "forgotten without the second tap"
    assert rig.page.locator("[data-screen=remote]").is_visible()
    rig.page.click("#menuButton")
    rig.page.locator("#menuList button", has_text="Forget this TV").click()
    rig.page.locator("#menuList .ask-buttons .keep").click()  # Cancel: nothing either
    rig.page.wait_for_timeout(300)
    assert not rig.events.of(Forgot, after=mark), "Cancel forgot the TV"
    rig.page.click("#menuButton")
    rig.page.locator("#menuList button", has_text="Forget this TV").click()
    rig.page.locator("#menuList .ask-buttons .stop").click()
    rig.events.wait(Forgot, after=mark)
    rig.page.wait_for_selector("[data-screen=scan]:not([hidden])")
    rig.page.wait_for_timeout(1500)  # past any retry
    assert rig.page.locator("#banner").is_hidden(), rig.page.inner_text("#banner")


def scenario_quit(rig: Rig) -> None:
    """2.16: More → Quit QiTV (a QiTV whose hello says "quit") asks first, as Forget does: a
    tap beside the question or Cancel quits nothing; Quit sends it once. QiTV's goodbye then
    says it was closed. An older QiTV's hello says nothing of it: no Quit QiTV."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    mark = rig.events.mark()
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    button = rig.page.locator("#quitApp")
    assert button.is_visible() and button.inner_text().strip() == "Quit QiTV", "no Quit QiTV"
    acts = rig.page.locator("#moreSheet .acts").bounding_box()
    box = button.bounding_box()
    assert acts and box and box["width"] > acts["width"] * 0.9, "Quit QiTV is no row of its own"
    rig.shot("more-quit")
    button.click()
    rig.page.locator("#menuList .ask-text", has_text="Quit QiTV on the computer?").wait_for()
    assert rig.page.inner_text("#menuTitle") == "Quit QiTV"
    assert rig.page.locator("#moreSheet").is_hidden()
    rig.shot("quit-ask")
    rig.page.click("#veil", position={"x": 20, "y": 20})  # tapped away: nothing quits
    rig.page.wait_for_selector("#menuSheet", state="hidden")
    rig.page.click("#moreButton")
    rig.page.click("#quitApp")
    rig.page.locator("#menuList .ask-buttons .keep", has_text="Cancel").click()
    rig.page.wait_for_timeout(300)
    assert not rig.events.of(QuitQiTV, after=mark), "quit without the second tap"
    rig.page.click("#moreButton")
    rig.page.click("#quitApp")
    rig.page.locator("#menuList .ask-buttons .stop", has_text="Quit").click()
    rig.events.wait(QuitQiTV, where=lambda e: e.sid == sid, after=mark)
    rig.page.wait_for_timeout(300)
    assert len(rig.events.of(QuitQiTV, after=mark)) == 1
    # An older QiTV: no "can" in its hello.
    core = rig.hub._core
    hello = core.hello
    core.hello = lambda: {k: v for k, v in hello().items() if k != "can"}
    mark = rig.events.mark()
    rig.page.reload()
    rig.events.wait(Opened, after=mark)
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])")
    rig.page.wait_for_timeout(300)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    assert rig.page.locator("#quitApp").is_hidden(), "Quit QiTV for a QiTV that can't quit"


def scenario_choose_tv(rig: Rig) -> None:
    """Choosing a TV (the one connected too) connects once, with no reconnecting after it; Pair
    another TV then stays on the scan screen."""
    paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("#tvButton")
    rig.page.locator("#menuList button", has_text="Living room").click()
    rig.events.wait(Opened, after=mark)
    rig.page.wait_for_timeout(3000)  # the old loop reconnected every 0.5–1 s
    opened = rig.events.of(Opened, after=mark)
    assert len(opened) == 1, f"{len(opened)} connections after one choice"
    assert rig.page.locator("#banner").is_hidden(), rig.page.inner_text("#banner")
    mark = rig.events.mark()  # replaced while open, as switching TVs does
    rig.page.evaluate("import('./app.js').then((m) => m.connect(m.default.tvId))")
    rig.events.wait(Opened, after=mark)
    rig.page.wait_for_timeout(2000)
    assert len(rig.events.of(Opened, after=mark)) == 1, "the replaced connection came back"
    rig.page.click("#tvButton")
    rig.page.locator("#menuList button", has_text="Pair another TV").click()
    rig.page.wait_for_selector("[data-screen=scan]:not([hidden])")
    rig.page.wait_for_timeout(1500)
    assert rig.page.locator("[data-screen=scan]").is_visible(), "the scan screen went away"


def scenario_ask_swipe(rig: Rig) -> None:
    """QiTV's question swiped away answers as a tap beside it does: no, nothing stops."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    ask = {"t": "ask", "id": 5, "text": "Stop the recording?", "yes": "Stop", "no": "Keep"}
    rig.hub.send(sid, ask)
    rig.page.locator("#askSheet").wait_for()
    grab = rig.page.locator("#askSheet .grab").bounding_box()
    assert grab is not None
    mark = rig.events.mark()
    touch_drag(rig, grab["x"] + grab["width"] / 2, grab["y"] + grab["height"] / 2, 320)
    rig.events.wait(Answered, where=lambda e: e.n == 5 and not e.yes, after=mark)
    rig.page.wait_for_selector("#askSheet", state="hidden")
    rig.page.click("#moreButton")  # another sheet swiped away answers nothing
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    grab = rig.page.locator("#moreSheet .grab").bounding_box()
    assert grab is not None
    mark = rig.events.mark()
    touch_drag(rig, grab["x"] + grab["width"] / 2, grab["y"] + grab["height"] / 2, 320)
    rig.page.wait_for_selector("#moreSheet", state="hidden")
    rig.page.wait_for_timeout(300)
    assert not rig.events.of(Answered, after=mark)


def scenario_library_refresh(rig: Rig) -> None:
    """The Library's Refresh says so for a moment, then the line goes (QiTV never says when
    a refresh ends)."""
    paired_sid(rig)
    rig.page.click("[data-tab=library]")
    mark = rig.events.mark()
    rig.page.click("#libraryRefresh")
    rig.events.wait(RefreshLists, after=mark)
    rig.page.locator("#banner", has_text="Refreshing").wait_for()
    rig.page.locator("#banner").wait_for(state="hidden", timeout=6000)


def scenario_qitv_stops(rig: Rig) -> None:
    """QiTV quits (or its phone remote is turned off): the phone says so and keeps saying it
    while it tries again, slowly, never "Reconnecting…"."""
    paired_sid(rig)
    rig.hub.stop()
    rig.page.locator("#banner", has_text="closed on the computer").wait_for(timeout=5000)
    rig.page.wait_for_timeout(7000)  # past the first tries (5 s, then 10 s)
    shown = rig.page.inner_text("#banner")
    assert "closed on the computer" in shown, shown


def scenario_find_searching(rig: Rig) -> None:
    """A find says Searching… while QiTV still searches its other providers, Nothing found
    once it is done."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    mark = rig.events.mark()
    rig.page.fill("#guideFind", "zz")
    ask = rig.events.wait(Get, where=lambda e: e.what == "guide" and e.find == "zz", after=mark)
    empty = {**GUIDE, "find": "zz", "count": 0, "rows": [], "searching": True}
    answer(rig, sid, ask, empty)
    rig.page.locator("#guideRows .empty", has_text="Searching").wait_for()
    rig.hub.send(sid, {**empty, "searching": False})  # QiTV's own resend: the search is over
    rig.page.locator("#guideRows .empty", has_text="Nothing found").wait_for()


def scenario_guide_remembers(rig: Rig) -> None:
    """The Guide tab comes back where the phone left it, its group and its find, as the
    Library's does; the Guide tab tapped while it shows goes where the TV is."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    mark = rig.events.mark()
    rig.page.click("#guideUp")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "groups", after=mark), GROUPS)
    rig.page.wait_for_selector("#guideRows .row.branch >> nth=2")
    mark = rig.events.mark()
    rig.page.fill("#guideFind", "new")
    rig.events.wait(Get, where=lambda e: e.what == "groups" and e.find == "new", after=mark)
    rig.page.click("[data-tab=remote]")
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    ask = rig.events.wait(Get, where=lambda e: e.what in ("groups", "guide"), after=mark)
    assert (ask.what, ask.find) == ("groups", "new"), ask
    assert rig.page.input_value("#guideFind") == "new"
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")  # again: where the TV is
    ask = rig.events.wait(Get, where=lambda e: e.what in ("groups", "guide"), after=mark)
    assert (ask.what, ask.list, ask.find) == ("guide", "", ""), ask
    mark = rig.events.mark()  # the Library keeps its find too
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    mark = rig.events.mark()
    rig.page.fill("#libraryFind", "harb")
    rig.events.wait(Get, where=lambda e: e.what == "genres" and e.find == "harb", after=mark)
    rig.page.click("[data-tab=remote]")
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    ask = rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark)
    assert ask.find == "harb", ask


def scenario_search_done_tv(rig: Rig) -> None:
    """With Show on TV on, Done closes the TV's search too; without it, the TV is left alone."""
    paired_sid(rig)
    rig.page.click("#searchButton")
    mark = rig.events.mark()
    rig.page.click("#searchDone")
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])")
    rig.page.wait_for_timeout(300)
    assert not rig.events.of(CloseSearch, after=mark), "the phone's own search closed the TV's"
    rig.page.click("#searchButton")
    rig.page.click("#searchTv")  # Show on TV
    rig.page.keyboard.type("harb", delay=30)
    mark = rig.events.mark()
    rig.page.click("#searchDone")
    rig.events.wait(CloseSearch, after=mark)
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])")
    rig.page.click("#searchButton")
    mark = rig.events.mark()
    rig.page.click("#searchTv")  # off again: the TV's search closes
    rig.events.wait(CloseSearch, after=mark)


SMALL_LAYOUT = """() => {
  const box = (s) => document.querySelector(s).getBoundingClientRect();
  const ok = document.querySelector('.ok');
  const tabs = box('#tabs');
  const shown = ['#pad', '.cluster', '.trio', '.seg', '.nowbar', '#backTo', '#recLine'];
  const out = shown.filter((s) => { const b = box(s);
    return b.bottom > tabs.top + 0.5 || b.right > innerWidth + 0.5 || b.left < -0.5; });
  return {out, okFits: ok.scrollWidth <= ok.clientWidth};
}"""


def scenario_small_screens(rig: Rig) -> None:
    """With Resume and REC shown, in Turkish (its OK is "Tamam"), the whole remote fits above
    the tabs on a 320 × 568 phone and the usual ones, upright or on its side."""
    from services import i18n

    i18n.set_language("tr")
    try:
        sid = paired_sid(rig)
    finally:
        i18n.set_language(None)
    since = int(time.time()) - 60
    lines = {**STATE, "back": "20:10", "rec": [{"id": "b1", "name": "Quayside", "since": since}]}
    rig.hub.send(sid, lines)
    rig.page.locator("#recLine").wait_for()
    # 2.9.7: flat, as the TV's pieces (no moulded gloss): OK printed as a remote prints it,
    # Resume a raised button, the REC line the warm row with its red tag
    look = rig.page.evaluate(
        """() => { const css = (s, p) => getComputedStyle(document.querySelector(s))[p];
        return [css('.pad', 'backgroundImage'), css('.ok', 'backgroundImage'),
                document.querySelector('.ok').textContent, css('.resume', 'backgroundColor'),
                css('#recLine .rec', 'backgroundColor')]; }"""
    )
    assert look == ["none", "none", "OK", "rgb(21, 27, 35)", "rgb(214, 69, 58)"], look
    for width, height in ((320, 568), (375, 667), (390, 844), (667, 375), (844, 390)):
        rig.page.set_viewport_size({"width": width, "height": height})
        rig.page.wait_for_timeout(200)
        fit = rig.page.evaluate(SMALL_LAYOUT)
        rig.shot(f"remote-{width}x{height}")
        assert fit == {"out": [], "okFits": True}, (width, height, fit)


def scenario_hello_keeps_now(rig: Rig) -> None:
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.locator("#nowName", has_text="Harbourline News").wait_for()
    rig.hub.send(
        sid, {"t": "hello", "proto": 1, "tv": "Living room", "door": "home", "strings": {}}
    )
    rig.page.wait_for_timeout(300)
    assert rig.page.inner_text("#nowName") == "Harbourline News", rig.page.inner_text("#nowName")


def scenario_cast(rig: Rig) -> None:
    """2.8: More's Cast to a TV lists what QiTV found (looking until then); a tap casts there,
    Stop casting brings the picture back; a list that arrives under another menu leaves it."""
    sid = paired_sid(rig)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    mark = rig.events.mark()
    rig.page.click("#castTo")
    rig.events.wait(Get, where=lambda e: e.what == "cast", after=mark)
    rig.page.locator("#menuList", has_text="Looking for devices").wait_for()
    rig.hub.send(sid, {"t": "cast", "devices": [{"name": "Den", "on": False}], "on": ""})
    mark = rig.events.mark()
    rig.page.locator("#menuList button", has_text="Den").click()
    rig.events.wait(CastTo, where=lambda e: e.to == "Den", after=mark)
    rig.page.click("#moreButton")
    rig.page.click("#castTo")
    rig.hub.send(sid, {"t": "cast", "devices": [{"name": "Den", "on": True}], "on": "Den"})
    rig.page.locator("#menuList button.danger").wait_for()
    rig.shot("cast")
    mark = rig.events.mark()
    rig.page.click("#menuList button.danger")
    rig.events.wait(CastTo, where=lambda e: e.to == "", after=mark)
    since = int(time.time()) - 60
    rig.hub.send(sid, {**STATE, "rec": [{"id": "b1", "name": "Quayside Sport", "since": since}]})
    rig.page.locator("#recLine", has_text="Quayside Sport").wait_for()
    rig.page.click("#recLine")
    rig.hub.send(sid, {"t": "cast", "devices": [{"name": "Den", "on": False}], "on": ""})
    rig.page.wait_for_timeout(300)
    title = rig.page.inner_text("#menuTitle")
    assert title == "REC", f"a cast list replaced the REC menu: {title!r}"


TRACKS = {
    "t": "tracks",
    "of": 4,
    "playing": True,
    "sound": [
        {"id": 257, "name": "Türkçe", "on": True},
        {"id": 258, "name": "English · AC-3 5.1", "on": False},
    ],
    "subs": [{"id": 3, "name": "English", "on": False}],
    "ai": {"on": False, "going": False, "note": ""},
}
MODELS = {  # 2.9: the speech model, Settings' choice, stepped on the AI captions row
    "model": "auto",
    "models": [
        {"id": "auto", "name": "Automatic (1.7B)"},
        {"id": "small", "name": "Faster (0.6B)"},
        {"id": "large", "name": "More accurate (1.7B)"},
    ],
}
TRANSLATE = {  # 2.10: the Translate to row while they are on, and its list (Off first)
    "translate": "",
    "translate_note": "Off",
    "translate_langs": [
        {"id": "", "name": "Off"},
        {"id": "Turkish", "name": "Türkçe"},
        {"id": "English", "name": "English"},
    ],
}
TRACKS["ai"] = {**TRACKS["ai"], **MODELS}
AI_ON = {
    "on": True,
    "going": False,
    "note": "Catching up…",
    "lang": "Turkish",
    "lang_note": "Türkçe · automatic",
    "langs": [{"id": "auto", "name": "Auto"}]
    + [{"id": name, "name": own_name(name)} for name in QWEN_LANGUAGES],
    **MODELS,
}


def ticked(rig: Rig) -> list[str]:
    return rig.page.locator("#tracksList .choice.current .label").all_inner_texts()


def scenario_tracks(rig: Rig) -> None:
    """2.9: More's Subtitles and Sound list the TV's tracks as its panels name them; a tap picks
    from the list it shows (its "of" goes back); AI captions' download question asks over the
    sheet, which comes back once answered; a download on its way is called off by a tap (its
    row kept while only its note changes); the language list picks one; each list QiTV sends
    redraws the sheet open; a closed sheet says so."""
    sid = paired_sid(rig)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    rig.page.locator("#soundButton").scroll_into_view_if_needed()
    rig.shot("tracks-more")
    mark = rig.events.mark()
    rig.page.click("#subtitlesButton")
    rig.events.wait(Get, where=lambda e: e.what == "tracks", after=mark)
    rig.page.locator("#tracksList", has_text="Loading").wait_for()
    rig.hub.send(sid, TRACKS)
    rig.page.locator("#tracksList .choice", has_text="AI captions").wait_for()
    assert rig.page.inner_text("#tracksTitle") == "Subtitles", rig.page.inner_text("#tracksTitle")
    labels = rig.page.locator("#tracksList .choice .label").all_inner_texts()
    assert labels == ["Off", "English", "AI captions"], labels
    ai_row = rig.page.locator("#tracksList .stepped")
    assert ai_row.locator(".step-value").inner_text() == "Automatic (1.7B)"
    mark = rig.events.mark()
    ai_row.locator(".step-more").click()  # the next model; the row stays off
    rig.events.wait(CaptionsModel, where=lambda e: (e.model, e.of) == ("small", 4), after=mark)
    ai_row.locator(".step-less").click()  # round the three, from the list QiTV sent
    rig.events.wait(CaptionsModel, where=lambda e: e.model == "large", after=mark)
    assert not rig.events.of(CaptionsSwitch, after=mark), "a step turned them on or off"
    rig.hub.send(sid, {**TRACKS, "ai": {**TRACKS["ai"], "model": "large"}})
    rig.page.locator("#tracksList .stepped.lit .step-value", has_text="More accurate").wait_for()
    rig.shot("tracks-model-step")
    rig.hub.send(sid, TRACKS)
    rig.page.locator("#tracksList .step-value", has_text="Automatic").wait_for()
    assert ticked(rig) == ["Off"], ticked(rig)
    mark = rig.events.mark()
    rig.page.locator("#tracksList .choice", has_text="English").click()
    rig.events.wait(TrackPick, where=lambda e: (e.kind, e.track, e.of) == ("sub", 3, 4), after=mark)
    assert not rig.page.locator("#tracksSheet").is_hidden(), "a pick closed the sheet"
    rig.page.locator("#tracksList .choice", has_text="AI captions").click()
    rig.events.wait(CaptionsSwitch, where=lambda e: e.on and e.of == 4, after=mark)
    question = "AI captions need a speech model on this computer: 900 MB to download once."
    ask = {"t": "ask", "id": 11, "text": question, "yes": "Download", "no": "Not now"}
    rig.hub.send(sid, ask)
    rig.page.locator("#askSheet").wait_for()
    assert rig.page.locator("#tracksSheet").is_hidden(), "the question shows over nothing else"
    rig.shot("tracks-question")
    mark = rig.events.mark()
    rig.page.click("#askYes")
    rig.events.wait(Answered, where=lambda e: e.n == 11 and e.yes, after=mark)
    rig.events.wait(Get, where=lambda e: e.what == "tracks", after=mark)  # back to Subtitles
    rig.page.locator("#tracksSheet").wait_for()
    going = {"on": False, "going": True, **MODELS}
    rig.hub.send(sid, {**TRACKS, "ai": {**going, "note": "Downloading 40%"}})
    rig.page.locator("#tracksList .choice", has_text="Downloading 40%").wait_for()
    row = rig.page.locator("#tracksList .choice", has_text="AI captions").element_handle()
    rig.hub.send(sid, {**TRACKS, "ai": {**going, "note": "Downloading 41%"}})
    rig.page.locator("#tracksList .choice", has_text="Downloading 41%").wait_for()
    assert row.evaluate("el => el.isConnected"), "a note's change redrew the row: a tap is lost"
    rig.shot("tracks-downloading")
    mark = rig.events.mark()
    rig.page.locator("#tracksList .choice", has_text="AI captions").click()  # calls it off
    rig.events.wait(CaptionsSwitch, where=lambda e: not e.on, after=mark)
    rig.hub.send(sid, {**TRACKS, "ai": AI_ON})
    rig.page.locator("#tracksList .choice", has_text="Türkçe · automatic").wait_for()
    assert ticked(rig) == ["AI captions"], ticked(rig)  # Off is not: they show
    rig.shot("tracks-subtitles")
    rig.page.locator("#tracksList .choice", has_text="Türkçe · automatic").click()
    assert rig.page.inner_text("#tracksTitle") == "Language", rig.page.inner_text("#tracksTitle")
    assert ticked(rig) == ["Türkçe"], ticked(rig)
    rig.shot("tracks-languages")
    mark = rig.events.mark()
    rig.page.locator("#tracksList .choice", has_text="English").click()
    rig.events.wait(
        CaptionsLanguage, where=lambda e: (e.language, e.of) == ("English", 4), after=mark
    )
    assert rig.page.inner_text("#tracksTitle") == "Subtitles"  # back, as the panel's list
    rig.hub.send(sid, {**TRACKS, "ai": {**AI_ON, **TRANSLATE}})  # 2.10: Translate to
    rig.page.locator("#tracksList .choice", has_text="Translate to").click()
    assert rig.page.inner_text("#tracksTitle") == "Translate to"
    assert ticked(rig) == ["Off"], ticked(rig)
    rig.shot("tracks-translate")
    mark = rig.events.mark()
    rig.page.locator("#tracksList .choice", has_text="Türkçe").click()
    rig.events.wait(
        CaptionsTranslate, where=lambda e: (e.target, e.of) == ("Turkish", 4), after=mark
    )
    assert rig.page.inner_text("#tracksTitle") == "Subtitles"  # back, as the panel's list
    mark = rig.events.mark()
    rig.page.click("#veil", position={"x": 20, "y": 20})
    rig.page.locator("#tracksSheet").wait_for(state="hidden")
    rig.events.wait(Get, where=lambda e: e.what == "tracks_closed", after=mark)  # no more lists
    rig.page.click("#moreButton")
    mark = rig.events.mark()
    rig.page.click("#soundButton")
    rig.events.wait(Get, where=lambda e: e.what == "tracks", after=mark)
    rig.hub.send(sid, TRACKS)
    rig.page.locator("#tracksList .choice.current", has_text="Türkçe").wait_for()
    assert rig.page.inner_text("#tracksTitle") == "Sound", rig.page.inner_text("#tracksTitle")
    rig.shot("tracks-sound")
    rig.page.locator("#tracksList .choice", has_text="AC-3").click()
    rig.events.wait(TrackPick, where=lambda e: (e.kind, e.track) == ("sound", 258), after=mark)
    rig.hub.send(sid, {"t": "tracks", "of": 5, "playing": False, "sound": [], "subs": []})
    rig.page.locator("#tracksList", has_text="Nothing playing").wait_for()


def scenario_schedule(rig: Rig) -> None:
    """2.8: a programme to come records at its time from the timetable (once or its series),
    a scheduled one cancels; the chips' taps never tune the row."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    rig.page.locator("#guideRows .row", has_text="Harbourline News").locator(".row-tap").click()
    rig.page.wait_for_selector("[data-screen=timetable]:not([hidden])")
    table = {"t": "timetable", "id": "h1", "name": "Harbourline News", "num": "1"}
    later = dict(programme("Weather", 25, 55), on=False, sched="s4", rec=False)
    rig.hub.send(sid, dict(table, rows=[later]))
    rig.page.wait_for_selector("#timetableRows .slot .chip >> nth=1")
    rig.shot("schedule")
    mark = rig.events.mark()
    rig.page.locator("#timetableRows .chip", has_text="Record").click()
    rig.events.wait(Schedule, where=lambda e: e.handle == "s4" and e.do == "once", after=mark)
    rig.page.locator("#timetableRows .chip", has_text="Series").click()
    rig.events.wait(Schedule, where=lambda e: e.do == "series", after=mark)
    rig.hub.send(sid, dict(table, rows=[dict(later, sched="s5", rec=True)]))
    rig.page.locator("#timetableRows .chip", has_text="Cancel recording").click()
    rig.events.wait(Schedule, where=lambda e: e.handle == "s5" and e.do == "cancel", after=mark)
    assert not rig.events.of(OpenItem, after=mark), "a chip's tap tuned the row"


KICK = "https://kick.com/examplechannel"


def scenario_typing(rig: Rig) -> None:
    """2.15: a text box on the TV has the keys: the sheet shows its name and text, the field
    focused; what is typed goes a moment after the last key (never a letter at a time), a
    paste at once after it, Go after it as Enter; the box gone closes the sheet. A password
    box is masked and empty, its Go alone Enter while nothing was typed; Done closes the
    sheet for that box (named again, it stays closed; the next box opens it)."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.locator("#nowName", has_text="Harbourline News").wait_for()
    rig.hub.send(sid, {"t": "field", "id": 7, "label": "Find a genre or channel", "text": "har"})
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    assert rig.page.inner_text("#typeLabel") == "Find a genre or channel"
    assert rig.page.input_value("#typeInput") == "har"
    assert rig.page.evaluate("document.activeElement.id") == "typeInput"
    assert rig.page.get_attribute("#typeInput", "enterkeyhint") == "go"
    mark = rig.events.mark()
    rig.page.press("#typeInput", "End")
    rig.page.type("#typeInput", "bourline", delay=30)
    rig.events.wait(Typed, where=lambda e: e.text == "harbourline", after=mark)
    sent = rig.events.of(Typed, after=mark)
    assert len(sent) <= 2, [e.text for e in sent]  # a moment after the last key, not each
    assert all(e.box == 7 and not e.enter for e in sent), sent
    rig.shot("typing")
    mark = rig.events.mark()
    rig.page.fill("#typeInput", KICK)  # a paste
    rig.page.press("#typeInput", "Enter")  # Go: the text, then Enter
    go = rig.events.wait(Typed, where=lambda e: e.enter, after=mark)
    assert (go.box, go.text) == (7, KICK), go
    rig.hub.send(sid, {"t": "field"})
    rig.page.wait_for_selector("#typeSheet", state="hidden")
    assert rig.page.locator("#veil").is_hidden()
    # A password box: masked, its text never shown (QiTV never sends it).
    rig.hub.send(sid, {"t": "field", "id": 8, "label": "Password", "secret": True})
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    assert rig.page.get_attribute("#typeInput", "type") == "password"
    assert rig.page.input_value("#typeInput") == ""
    mark = rig.events.mark()
    rig.page.press("#typeInput", "Enter")  # nothing typed: Enter alone, the password kept
    rig.events.wait(Press, where=lambda e: e.button == "ok" and not e.down, after=mark)
    assert not rig.events.of(Typed, after=mark), "an empty text replaced the password"
    rig.page.type("#typeInput", "hunter2", delay=20)
    typed = rig.events.wait(Typed, where=lambda e: e.text == "hunter2", after=mark)
    assert typed.box == 8
    rig.shot("typing-password")
    rig.page.click("#typeDone")
    rig.page.wait_for_selector("#typeSheet", state="hidden")
    assert rig.page.locator("#veil").is_hidden(), "the veil stayed over the remote"
    rig.hub.send(sid, {"t": "field", "id": 8, "label": "Password", "secret": True})
    rig.page.wait_for_timeout(300)
    assert rig.page.locator("#typeSheet").is_hidden(), "Done's box opened it again"
    rig.hub.send(sid, {"t": "field", "id": 9, "label": "Username", "text": "demo"})
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    assert rig.page.get_attribute("#typeInput", "type") == "text"
    assert rig.page.input_value("#typeInput") == "demo"
    # A quiet box (typing would start it: Settings' find): no sheet; the keyboard opens it.
    rig.page.click("#typeDone")
    assert rig.page.locator("#typeButton").is_visible(), "no keyboard for the closed box"
    rig.hub.send(
        sid, {"t": "field", "id": 11, "label": "Find a setting", "text": "", "quiet": True}
    )
    rig.page.wait_for_timeout(300)
    assert rig.page.locator("#typeSheet").is_hidden(), "a quiet box opened the sheet"
    assert rig.page.locator("#typeButton").is_visible()
    assert rig.page.get_attribute("#typeButton", "aria-label") == "Find a setting"
    rig.shot("typing-keyboard-button")
    rig.page.click("#typeButton")
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    assert rig.page.inner_text("#typeLabel") == "Find a setting"
    assert rig.page.locator("#typeButton").is_hidden()
    mark = rig.events.mark()
    rig.page.press("#typeInput", "Enter")  # Go with nothing typed: nothing on the TV
    rig.page.wait_for_selector("#typeSheet", state="hidden")
    rig.page.wait_for_timeout(200)
    assert not rig.events.of(Press, after=mark), "an empty Go pressed OK on the TV"
    assert not rig.events.of(Typed, after=mark)
    rig.page.click("#typeButton")
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    rig.page.fill("#typeInput", "subtitles")
    typed = rig.events.wait(Typed, after=mark)
    assert (typed.box, typed.text) == (11, "subtitles"), typed
    rig.hub.send(sid, {"t": "field"})
    rig.page.wait_for_selector("#typeSheet", state="hidden")
    assert rig.page.locator("#typeButton").is_hidden()
    rig.hub.send(sid, {"t": "field", "id": 9, "label": "Username", "text": "demo"})
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    # The numpad's digits typed into the channel list's find (More open): no sheet over them.
    rig.page.click("#typeDone")
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    rig.hub.send(sid, {"t": "field", "id": 10, "label": "Find a genre or channel", "text": "5"})
    rig.page.wait_for_timeout(300)
    assert rig.page.locator("#typeSheet").is_hidden(), "the sheet covered the numpad"
    assert rig.page.locator("#moreSheet").is_visible()
    # The phone's own search (Show on TV opened the TV's): the TV's box opens no sheet over it.
    rig.page.click("#moreSheet [data-close=moreSheet]")  # the numpad's Done
    rig.page.click("#searchButton")
    rig.page.wait_for_selector("[data-screen=search]:not([hidden])")
    rig.page.fill("#searchInput", "harb")
    label = "Search movies, series and channels"
    rig.hub.send(sid, {"t": "field", "id": 13, "label": label, "text": "harb"})
    rig.page.wait_for_timeout(300)
    assert rig.page.locator("#typeSheet").is_hidden(), "the sheet covered the phone's search"
    assert rig.page.evaluate("document.activeElement.id") == "searchInput"
    assert rig.page.locator("#typeButton").is_visible()
    rig.page.click("#searchDone")
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])")
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    # Over the phone's Library: the TV's Library search has the keys.
    rig.page.click("#moreSheet [data-close=moreSheet]")  # the numpad's Done
    mark = rig.events.mark()
    rig.page.click("[data-tab=library]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "genres", after=mark), GENRES)
    rig.page.wait_for_selector("#libraryRows .row.branch >> nth=1")
    label = "Search movies, series and channels"
    rig.hub.send(sid, {"t": "field", "id": 12, "label": label, "text": "harb"})
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    assert rig.page.inner_text("#typeLabel") == label
    rig.shot("typing-library")


def scenario_open_link(rig: Rig) -> None:
    """2.15: More → Open a link (a QiTV whose hello says "link"): the sheet at once (in the
    tap: the phone's keyboard up) and the TV's card opens; a link pasted before the card's field
    is named goes into it once it is, and Go plays it. An older QiTV's hello says nothing of it:
    no Open a link. While it waits, a box that is not the card's (a password's, say) takes
    nothing; once the card's is named, what was pasted goes in; a password box after it is
    masked. A second Open link (QiTV names the same card's box again) types again; a card that
    never comes (a question has the TV's keys) takes the sheet away after a moment."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    assert rig.page.locator("#openLink").is_visible(), "no Open a link"
    last = rig.page.locator("#quitApp").bounding_box()  # 2.16: Quit QiTV's, Stop's before
    acts = rig.page.locator("#moreSheet .acts").bounding_box()
    assert last and acts and last["width"] > acts["width"] * 0.9, "no last row of its own"
    rig.shot("more")
    mark = rig.events.mark()
    rig.page.click("#openLink")
    rig.events.wait(OpenLinkCard, after=mark)
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    assert rig.page.locator("#moreSheet").is_hidden()
    assert rig.page.inner_text("#typeLabel") == "Open a link"
    assert rig.page.evaluate("document.activeElement.id") == "typeInput"
    rig.page.fill("#typeInput", KICK)
    rig.page.wait_for_timeout(400)
    assert not rig.events.of(Typed, after=mark), "typed before the card's field was named"
    rig.hub.send(sid, {"t": "field", "id": 2, "label": "Password", "secret": True})  # not it
    rig.page.wait_for_timeout(300)
    assert not rig.events.of(Typed, after=mark), "typed into a box that is not the card's"
    assert rig.page.inner_text("#typeLabel") == "Open a link"
    assert rig.page.get_attribute("#typeInput", "type") == "text"
    link = {"t": "field", "id": 3, "label": "Open a link", "text": "", "link": True}
    rig.hub.send(sid, link)
    typed = rig.events.wait(Typed, after=mark)
    assert (typed.box, typed.text, typed.enter) == (3, KICK, False), typed
    assert rig.page.input_value("#typeInput") == KICK  # kept, not the card's empty text
    rig.shot("open-link")
    rig.page.press("#typeInput", "Enter")
    go = rig.events.wait(Typed, where=lambda e: e.enter, after=mark)
    assert (go.box, go.text) == (3, KICK)
    # A password box after it (the keys moved): masked, empty.
    rig.hub.send(sid, {"t": "field", "id": 4, "label": "Password", "secret": True})
    rig.page.wait_for_function("document.getElementById('typeInput').type === 'password'")
    assert rig.page.input_value("#typeInput") == ""
    rig.hub.send(sid, {"t": "field"})  # the card took it and went
    rig.page.wait_for_selector("#typeSheet", state="hidden")
    # Open link again, the card's box named again (QiTV answers each Open link with it).
    for again in range(2):
        rig.page.click("#moreButton")
        rig.page.click("#openLink")
        rig.page.wait_for_selector("#typeSheet:not([hidden])")
        rig.hub.send(sid, link)
        mark = rig.events.mark()
        rig.page.fill("#typeInput", KICK + "?n=" + str(again))
        typed = rig.events.wait(Typed, after=mark)
        assert typed.box == 3 and typed.text.endswith(str(again)), typed
        rig.page.click("#typeDone")  # Done: the box closed for it, until Open link again
        rig.page.wait_for_selector("#typeSheet", state="hidden")
    # A card that never comes: the sheet goes after a moment.
    rig.page.click("#moreButton")
    rig.page.click("#openLink")
    rig.page.wait_for_selector("#typeSheet:not([hidden])")
    rig.page.wait_for_selector("#typeSheet", state="hidden", timeout=6000)
    assert rig.page.locator("#veil").is_hidden()
    # An older QiTV: no "can" in its hello.
    core = rig.hub._core
    hello = core.hello
    core.hello = lambda: {k: v for k, v in hello().items() if k != "can"}
    mark = rig.events.mark()
    rig.page.reload()
    rig.events.wait(Opened, after=mark)
    rig.page.wait_for_selector("[data-screen=remote]:not([hidden])")
    rig.page.wait_for_timeout(300)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    assert rig.page.locator("#openLink").is_hidden(), "Open a link for a QiTV that can't open it"


def scenario_watch_offline(rig: Rig) -> None:
    """2.15: Watch on this phone of a channel that isn't live: the phone says so, and plays it
    once QiTV hands it the stream."""
    sid = paired_sid(rig)
    rig.hub.send(sid, STATE)
    rig.page.click("#moreButton")
    rig.page.wait_for_selector("#moreSheet:not([hidden])")
    mark = rig.events.mark()
    rig.page.click("#watchHere")
    watch = rig.events.wait(WatchHere, after=mark)
    assert watch.waits, "the page did not say it shows a wait"
    ask = rig.events.wait(Get, where=lambda e: e.what == "channels", after=mark)
    answer(rig, sid, ask, CHANNELS)
    rig.page.wait_for_selector("#zapRows .row >> nth=2")
    rig.hub.send(sid, {"t": "play", "failed": True, "why": "offline", "name": "examplechannel"})
    rig.page.locator("#playerName", has_text="live").wait_for(timeout=5000)
    text = rig.page.inner_text("#playerName")
    assert text == "This channel isn't live now · It plays as soon as it's live", text
    assert rig.page.locator(".player-cap.why").count() == 1
    rig.shot("watch-offline")
    link = f"http://localhost:{rig.hub.port}/icon-192.png?stream=kick"
    rig.hub.send(sid, {"t": "play", "url": link, "name": "examplechannel · Kick", "num": ""})
    rig.page.wait_for_function(
        "(url) => document.getElementById('video').getAttribute('src') === url", arg=link
    )
    assert rig.page.inner_text("#playerName") == "examplechannel · Kick"


def scenario_timer(rig: Rig) -> None:
    """2.8: a channel with no guide records at a time from its timetable: on chosen days, or
    once; a time gone by cannot be sent; QiTV's answer shows by the button."""
    sid = paired_sid(rig)
    mark = rig.events.mark()
    rig.page.click("[data-tab=guide]")
    answer(rig, sid, rig.events.wait(Get, where=lambda e: e.what == "guide", after=mark), GUIDE)
    rig.page.wait_for_selector("#guideRows .row >> nth=2")
    rig.page.locator("#guideRows .row", has_text="Harbourline News").locator(".row-tap").click()
    rig.page.wait_for_selector("[data-screen=timetable]:not([hidden])")
    table = {"t": "timetable", "id": "h1", "name": "Harbourline News", "num": "1", "rows": []}
    offset = datetime.now().astimezone().utcoffset()
    here = int(offset.total_seconds() // 60) if offset is not None else 0
    rig.hub.send(sid, dict(table, timer=True, tz=here))
    rig.page.wait_for_selector("#timerOpen:visible")
    rig.page.click("#timerOpen")
    rig.page.wait_for_selector("#timerForm:not([hidden])")
    assert rig.page.locator("#timerClock").is_hidden(), "the same clock: nothing to say"
    assert rig.page.is_enabled("#timerSchedule"), "the next hour can be scheduled at once"
    rig.page.select_option("#timerRepeat", "days")
    assert not rig.page.is_enabled("#timerSchedule"), "no day ticked"
    rig.page.locator("#timerDays .chip >> nth=0").click()
    rig.page.locator("#timerDays .chip >> nth=2").click()
    rig.page.fill("#timerFrom", "23:30")
    rig.page.fill("#timerTo", "01:00")
    rig.page.fill("#timerName", "Late film")
    hint = rig.page.inner_text("#timerHint")
    assert hint == "Ends the next day.", hint
    rig.shot("timer-form")
    mark = rig.events.mark()
    rig.page.click("#timerSchedule")
    asked = rig.events.wait(Timer, where=lambda e: e.handle == "h1", after=mark)
    assert (asked.title, asked.begin, asked.minutes, asked.days, asked.day) == (
        "Late film",
        23 * 60 + 30,
        90,
        (0, 2),
        "",
    ), asked
    assert rig.page.locator("#timerForm").is_hidden()
    rig.hub.send(sid, {"t": "timer", "id": "h1", "text": "Records Harbourline News 23:30–01:00"})
    rig.page.locator("#timerNote", has_text="Records Harbourline News").wait_for()
    rig.shot("timer-sent")
    rig.page.click("#timerOpen")  # once, today, at a time already over
    rig.page.fill("#timerFrom", "00:00")
    rig.page.fill("#timerTo", "00:01")
    assert not rig.page.is_enabled("#timerSchedule"), "a time gone by was offered"
    assert rig.page.inner_text("#timerHint") == "That time has passed."
    rig.page.click("#timerCancel")
    rig.hub.send(sid, dict(table, timer=True, tz=here + 180))  # QiTV three hours ahead
    rig.page.wait_for_function(
        "document.querySelector('#timerOpen') && !document.querySelector('#timerBar').hidden"
    )
    rig.page.click("#timerOpen")
    clock = rig.page.inner_text("#timerClock")
    assert clock.startswith("Times are QiTV's clock:"), clock
    rig.shot("timer-clock")


SCENARIOS.update(
    {
        "cast": scenario_cast,
        "typing": scenario_typing,  # 2.15
        "open-link": scenario_open_link,
        "watch-offline": scenario_watch_offline,
        "tracks": scenario_tracks,
        "schedule": scenario_schedule,
        "timer": scenario_timer,
        "forget-clean": scenario_forget_clean,
        "quit": scenario_quit,  # 2.16
        "hello-keeps-now": scenario_hello_keeps_now,
        "now-playing": scenario_now_playing,
        "screen-reader": scenario_screen_reader,
        "back-to": scenario_back_to,
        "ask": scenario_ask,
        "stop": scenario_stop,
        "pad-stop": scenario_pad_stop,  # 2.16
        "rec-line": scenario_rec_line,
        "guide-tune": scenario_guide_tune,
        "channel-list": scenario_channel_list,
        "find-both": scenario_find_both,
        "providers": scenario_providers,
        "watch-here": scenario_watch_here,
        "guide-pages": scenario_guide_pages,
        "timetable": scenario_timetable,
        "search-mirror": scenario_search_mirror,
        "library-open": scenario_library_open,
        "library-providers": scenario_library_providers,  # 2.16
        "remote-look": scenario_remote_look,
        "guide-look": scenario_guide_look,
        "library-look": scenario_library_look,
        "recordings-home": scenario_recordings_home,
        "rtl-look": scenario_rtl_look,
        "timetable-here": scenario_timetable_here,
        "library-narrow": scenario_library_narrow,
        "recordings": scenario_recordings,
        "lists-after-reconnect": scenario_lists_after_reconnect,
        "more-numpad": scenario_more_numpad,
        "pip-close": scenario_pip_close,
        "add-home": scenario_add_home,
        "guide-follows-tv": scenario_guide_follows_tv,
        "touchpad": scenario_touchpad,
        "sheet-swipe": scenario_sheet_swipe,
        "choose-tv": scenario_choose_tv,
        "ask-swipe": scenario_ask_swipe,
        "library-refresh": scenario_library_refresh,
        "qitv-stops": scenario_qitv_stops,
        "find-searching": scenario_find_searching,
        "guide-remembers": scenario_guide_remembers,
        "search-done-tv": scenario_search_done_tv,
        "small-screens": scenario_small_screens,
        "pictures": scenario_pictures,
    }
)


def scenario_hop_once(rig: Rig) -> None:
    scenario_pair_relay(rig)
    for _ in range(2):  # the home-screen icon, opened twice more at home
        mark = rig.events.mark()
        rig.page.goto(f"{rig.relay}/")
        rig.events.wait(Opened, where=lambda e: e.door == "home", after=mark, timeout=10)
        wait_url(rig, rig.base)
    keys = rig.hub._core.store.devices[0].keys
    assert len(keys) == 2, [k.door for k in keys]  # its relay key and one home key, not more


def scenario_hop_memory(rig: Rig) -> None:
    net.home_ipv4 = lambda: "127.0.0.2"  # an address this phone can't reach (guest Wi-Fi)
    try:
        mark = rig.events.mark()
        rig.page.goto(rig.pair_url())
        rig.events.wait(Paired, after=mark, timeout=10)
        rig.page.wait_for_timeout(6500)  # it hopped; the address hangs; the deadline passes
        assert rig.page.url.startswith(rig.relay or ""), rig.page.url
        mark = rig.events.mark()
        rig.page.click("[data-key=ok]")  # still a working remote, through the relay
        rig.events.wait(Press, where=lambda e: e.button == "ok", after=mark, timeout=5)
        mark = rig.events.mark()
        rig.page.goto(f"{rig.relay}/")  # opened again: no second hop into the void
        rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=10)
        rig.page.wait_for_timeout(2000)
        assert rig.page.url.startswith(rig.relay or ""), rig.page.url
        rig.page.click("#menuButton")
        assert rig.page.locator("#menuList button", has_text="Connect directly").count() == 1
    finally:
        net.home_ipv4 = lambda: "127.0.0.1"


def scenario_relay_banner(rig: Rig) -> None:
    scenario_pair_relay(rig)
    mark = rig.events.mark()
    rig.page.goto(f"{rig.relay}/#b.")
    rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=10)
    rig.hub.stop()  # QiTV quits: its goodbye reaches the phone through the relay too
    rig.page.locator("#banner", has_text="closed on the computer").wait_for(timeout=3000)
    # The next try (5 s on) finds no QiTV in the room: the relay's word, which says the same.
    rig.page.locator("#banner", has_text="reachable").wait_for(timeout=10000)
    rig.page.wait_for_timeout(1500)
    assert "reachable" in rig.page.inner_text("#banner"), rig.page.inner_text("#banner")


def scenario_silent_tv(rig: Rig) -> None:
    """A QiTV whose computer went to sleep leaves its socket open at the relay and answers
    nothing: the phone gives up on a handshake after 8 s and tries again as after any failure
    (never "Connecting…" for good), and is back once QiTV answers."""
    scenario_pair_relay(rig)
    client = rig.hub._core.relay

    async def asleep(data: bytes) -> None:
        return None

    client._on_frame = asleep  # frames reach the TV's socket and go nowhere
    sockets: list[float] = []
    rig.page.on("websocket", lambda ws: sockets.append(time.monotonic()))
    started = time.monotonic()
    rig.page.goto(f"{rig.relay}/#b.")  # the relay page without hopping
    rig.page.locator("#banner", has_text="Reconnecting").wait_for(timeout=12000)
    waited = time.monotonic() - started
    assert 7 < waited < 11, f"gave up after {waited:.1f} s"
    deadline = time.monotonic() + 5
    while len(sockets) < 2 and time.monotonic() < deadline:
        rig.page.wait_for_timeout(100)
    assert len(sockets) >= 2, "no second try"
    mark = rig.events.mark()
    del client._on_frame  # QiTV wakes up: the try under way or the next one gets through
    rig.events.wait(Opened, where=lambda e: e.door == "relay", after=mark, timeout=20)
    rig.page.locator("#banner").wait_for(state="hidden", timeout=5000)


RELAY_SCENARIOS: dict[str, Callable[[Rig], None]] = {
    "hop-once": scenario_hop_once,
    "hop-memory": scenario_hop_memory,
    "relay-banner": scenario_relay_banner,
    "silent-tv": scenario_silent_tv,
    "pair-relay": scenario_pair_relay,
    "hop": scenario_hop,
    "page-versions": scenario_page_versions,
    "hop-back-on-loss": scenario_hop_back_on_loss,
    "two-tvs": scenario_two_tvs,
    "scan-again-relay": scenario_scan_again_relay,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--scenario", default="all", choices=["all", *SCENARIOS, *RELAY_SCENARIOS])
    parser.add_argument("--relay", default=None, help="a local relay, e.g. http://127.0.0.1:8787")
    parser.add_argument("--chrome", default=CHROME)
    parser.add_argument("--shots", type=Path, default=None)
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    every = {**SCENARIOS, **(RELAY_SCENARIOS if args.relay else {})}
    names = list(every) if args.scenario == "all" else [args.scenario]
    if args.scenario == "all" and not os.environ.get("QITV_KEPT_PAGE"):
        names = [name for name in names if name != "page-versions"]  # needs a kept page
    if args.relay:
        net.home_ipv4 = lambda: "127.0.0.1"  # the hubs listen on loopback: hop there
    failed = 0
    with sync_playwright() as playwright:
        for name in names:
            relay = args.relay if name in RELAY_SCENARIOS else None  # home ones: no relay at all
            rig = Rig(playwright, args.chrome, args.shots, relay)
            try:
                every[name](rig)
                if rig.errors:
                    raise AssertionError(f"page errors: {rig.errors}")
                print(f"PASS {name}")
            except Exception as error:  # report every scenario, then fail at the end
                failed += 1
                print(f"FAIL {name}: {error}")
            finally:
                rig.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
