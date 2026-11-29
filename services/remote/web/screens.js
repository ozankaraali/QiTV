// The second screen: what QiTV says is on, the guide, the search's results, the Library and the
// TV's subtitles and sound, drawn from QiTV's snapshots (ui/remote_snapshots.py). Taps send back
// the opaque handles QiTV gave; nothing here knows a stream's address. Also the d-pad's touchpad
// mode.
import app, { banner, closeSheets, menuItem, nameField, openSheet, press, release, send, show, t, tap } from "./app.js";
import * as store from "./store.js";

const $ = (id) => document.getElementById(id);
const COLORS = ["#2f5d73", "#2f6b52", "#3d4f7a", "#7a5a2f", "#5a3d6b", "#6b4a3a"];
const FLICK_PX = 24;
const TAP_PX = 10;
const HOLD_MS = 250;
const QUERY_DEBOUNCE_MS = 150;

const words = {
  nothing_playing: "Nothing playing",
  watching: "Watching",
  watch: "Watch",
  on_now: "Now",
  from_start: "Watch from the start",
  no_programmes: "No programme guide for this channel",
  guide: "Guide",
  library: "Library",
  pip: "Picture in picture",
  close_pip: "Close picture in picture",
  groups: "Groups",
  genres: "Genres",
  guide_find: "Find a channel",
  find_group: "Find a group or channel",
  providers: "Providers",
  find_genre: "Find a genre or title",
  find_title: "Find a title",
  load_failed: "Couldn't load this list",
  try_again: "Try again",
  channels: "Channels",
  movies: "Movies",
  series: "Series",
  no_results: "Nothing found",
  searching: "Searching…",
  nothing_here: "Nothing here yet",
  loading: "Loading…",
  use_touchpad: "Use a touchpad",
  use_buttons: "Use buttons",
  watch_here: "Watch on this phone",
  opening_here: "Opening on this phone…",
  show_on_tv: "Show on TV",
  phone: "Phone",
  coming_up: "Coming up",
  recently_recorded: "Recently recorded",
  all_recordings: "All recordings ›",
  pick_here: "Pick a channel below to watch it here",
  now_on_tv: "Now playing on the TV",
  open_player: "Open in the phone's player",
  film_format: "This film doesn't play on a phone. Tap TV to watch it there.",
  film_sound: "This film's sound doesn't play on a phone. Tap TV to watch it there.",
  film_relay: "The relay can't carry films. To watch this one on the phone, be at home on QiTV's network (not a guest network or a VPN).",
  film_provider: "The film didn't open. Tap TV to watch it there.",
  rec_format: "This recording doesn't play on a phone. Tap TV to watch it there.",
  rec_sound: "This recording's sound doesn't play on a phone. Tap TV to watch it there.",
  rec_relay: "The relay can't carry recordings. To watch this one on the phone, be at home on QiTV's network (not a guest network or a VPN).",
  rec_open: "The recording didn't open. Tap TV to watch it there.",
  asked_elsewhere: "QiTV asked about the recording on another screen: nothing opened on this phone",
  back_to: "Resume · {time}",
  rec: "REC",
  go_back: "Go back to {channel}",
  stop_recording: "Stop recording",
  recording_kept: "The recording goes on: nothing opened on this phone",
  record: "Record",
  go_live: "Go live",
  cast_to: "Cast to a TV",
  stop_casting: "Stop casting",
  looking_devices: "Looking for devices…",
  refresh: "Refresh",
  refreshing: "Refreshing films and series…",
  no_casting: "Casting isn't available on this computer",
  record_series: "Series",
  cancel_recording: "Cancel recording",
  next_day: "Ends the next day.",
  passed: "That time has passed.",
  no_day: "Choose at least one day.",
  no_length: "From and To are the same.",
  timer_failed: "Couldn't schedule that recording",
  tv_clock: "Times are QiTV's clock: {time} there now.",
  subtitles: "Subtitles",
  sound: "Sound",
  subtitles_off: "Off",
  ai_captions: "AI captions",
  language: "Language",
  translate_to: "Translate to",
  no_audio: "No audio tracks",
  no_subtitles: "No subtitles",
  open_link: "Open a link",
  not_live: "This channel isn't live now",
  plays_when_live: "It plays as soon as it's live",
  quit_qitv: "Quit QiTV",
  quit_ask: "Quit QiTV on the computer? To use it again, open it there.",
  quit: "Quit",
};
const w = (key) => (t(key) === key ? words[key] || key : t(key));

// ---- helpers ------------------------------------------------------------------------------

function initials(name) {
  return (name || "")
    .split(/\s+/)
    .filter(Boolean)
    .map((part) => part[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
}

function colour(name) {
  let hash = 0;
  for (const c of name || "") hash = (hash * 31 + c.charCodeAt(0)) >>> 0;
  return COLORS[hash % COLORS.length];
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function clock(seconds) {
  const d = new Date(seconds * 1000);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function share(programme, nowS = Date.now() / 1000) {
  if (!programme || !programme.start || !programme.stop || programme.stop <= programme.start) return 0;
  return Math.min(1, Math.max(0, (nowS - programme.start) / (programme.stop - programme.start)));
}

// `img`: QiTV's picture for it at home (a channel's logo, a title's poster), over the tile.
function logoTile(name, className = "logo", hue = name, tint = "", img = "") {
  const tile = el("div", className, initials(name));
  // 2.9.7: the TV's own colour when it sends it; else a recording's channel's (`hue`)
  tile.style.background = tint || colour(hue);
  picture(tile, img, className === "poster" ? "cover" : "contain");
  return tile;
}

// ---- pictures, at home -------------------------------------------------------------------
// On a session through QiTV's own door (at home), a row may carry its picture's token ("img"):
// the picture comes from QiTV, by that token alone (nothing here names where it comes from).
// Through the relay rows carry none, and the page draws its cards and tiles as before. A card
// or tile stays as it is under its picture until that loads, and is all there is if it fails.
// One that failed is asked for again 20 s on while it shows (QiTV may have it by then: a busy
// moment, a host slow once), then whenever it is drawn anew, waiting twice as long each time.

const PICTURE_RETRY_MS = 20000;
const PICTURE_RETRY_MAX_MS = 600000;
let pictures = false; // this session came through QiTV's own door
const failedPictures = new Map(); // token → { at, times }: when it last failed, how often

function pictureWaits(token) {
  const failed = failedPictures.get(token);
  if (!failed) return false;
  const wait = Math.min(PICTURE_RETRY_MS * 2 ** (failed.times - 1), PICTURE_RETRY_MAX_MS);
  return Date.now() - failed.at < wait;
}

function picture(box, token, fit = "cover") {
  if (!pictures || typeof token !== "string" || !/^[\w-]{16,64}$/.test(token)) return null;
  box.dataset.pic = token; // what a retry looks for
  box.dataset.fit = fit;
  if (pictureWaits(token)) return null;
  const img = document.createElement("img");
  img.className = `pic ${fit}`;
  img.alt = ""; // the card's or the row's name says what it is
  img.loading = "lazy";
  img.decoding = "async";
  img.draggable = false;
  img.dataset.token = token;
  img.addEventListener("load", () => {
    failedPictures.delete(token);
    img.classList.add("in");
    box.classList.add("pictured");
  }, { once: true });
  img.addEventListener("error", () => {
    box.classList.remove("pictured");
    img.remove();
    pictureFailed(token);
  }, { once: true });
  img.src = `/img/${token}`;
  box.prepend(img); // under the card's title, badges and line
  return img;
}

function pictureFailed(token) {
  const failed = failedPictures.get(token);
  if (failed && Date.now() - failed.at < 1000) return; // the same failure, in another of its boxes
  const times = failed ? failed.times + 1 : 1;
  failedPictures.set(token, { at: Date.now(), times });
  if (times > 1) return; // from now on: when it is drawn anew
  setTimeout(() => {
    // Once, 20 s on: every card or tile still showing it, drawn since or not, asks again.
    for (const box of document.querySelectorAll(`[data-pic="${token}"]`)) {
      if (!box.querySelector("img.pic")) picture(box, token, box.dataset.fit);
    }
  }, PICTURE_RETRY_MS + 100);
}

// A tile's initials, beside the picture that may cover them (drawn again, the picture stays).
function tileText(tile, text) {
  const node = Array.from(tile.childNodes).find((child) => child.nodeType === Node.TEXT_NODE);
  if (!node) tile.prepend(text);
  else if (node.nodeValue !== text) node.nodeValue = text;
}

// The now-playing tile's picture: kept while its token stays (it's drawn every second).
function nowPicture(token, fit) {
  const logo = $("nowLogo");
  const shown = logo.querySelector("img.pic");
  if (shown && shown.dataset.token === token && shown.classList.contains(fit)) return;
  if (shown) shown.remove();
  logo.classList.remove("pictured");
  if (!token) delete logo.dataset.pic; // nothing for a retry to find here
  picture(logo, token, fit);
}

// 2.9.7: a channel's number (or a time) as the TV's menu draws it: thin, in its own column.
function rowNum(text) {
  return el("span", "rnum thin", text || "");
}

// 2.9.7: a recording's or an airing's label, as its tile on the TV says it (REC, ONCE, NEW…)
function tag(text, tone = "quiet") {
  return el("span", `tag ${tone}`, text);
}

function pressable(node) {
  node.addEventListener("pointerdown", () => node.classList.add("pressed"));
  for (const type of ["pointerup", "pointercancel", "pointerleave"]) node.addEventListener(type, () => node.classList.remove("pressed"));
}

// A tap opens `handle` on the TV; watching on this phone, one that `plays` (a channel, a film,
// an episode) plays here instead, `name` (and `num`) above it meanwhile.
function tapRow(row, handle, { plays = false, num = "", name = "" } = {}) {
  pressable(row);
  row.addEventListener("click", () => {
    if (navigator.vibrate) navigator.vibrate(8);
    if (here && plays) watchHandle(handle, num, name);
    else send({ t: "open", id: handle });
  });
}

// ---- what's on ----------------------------------------------------------------------------

let current = null; // the last state, with when it arrived
let film = null; // {pos, len, at, playing}

function onState(message) {
  current = message;
  const now = message.now;
  film = now && now.kind !== "live" && now.len_ms ? { pos: now.pos_ms || 0, len: now.len_ms, at: Date.now(), playing: !!now.playing } : null;
  drawNow();
  for (const button of document.querySelectorAll(".seg [data-section]")) {
    button.classList.toggle("on", button.dataset.section === message.section && message.context !== "guide");
  }
  const guide = document.querySelector(".seg [data-key=guide]");
  if (guide) guide.classList.toggle("on", message.context === "guide");
  const mute = document.querySelector("[data-key=mute]");
  if (mute) {
    mute.classList.toggle("on", !!message.muted);
    mute.setAttribute("aria-pressed", String(!!message.muted)); // a screen reader: muted or not
  }
  for (const [key, on] of [["record", message.recording], ["multiview", message.multiview]]) {
    for (const button of document.querySelectorAll(`[data-key=${key}]`)) button.classList.toggle("on", !!on); // lit while the TV does it
  }
  for (const [key, word] of [["record", "record"], ["live", "go_live"]]) {
    for (const button of document.querySelectorAll(`.cluster [data-key=${key}]`)) button.setAttribute("aria-label", w(word));
  }
  const pip = document.querySelector("#moreSheet [data-key=pip]");
  if (pip) {
    pip.classList.toggle("on", !!message.pip); // a small picture shows: the button closes it
    pip.querySelector("span").textContent = w(message.pip ? "close_pip" : "pip");
  }
  const back = $("backTo"); // 2.6: the TV offers where the channel come back to was left
  if (back) {
    back.hidden = !message.back;
    if (message.back) $("backToText").textContent = w("back_to").replace("{time}", message.back);
  }
  recordings = Array.isArray(message.rec) ? message.rec : [];
  drawRec();
  followTv(now && now.kind === "live" ? liveKey(now.num, now.name) : "");
}

// ---- 2.6: what records in the background, and QiTV's question --------------------------

let recordings = []; // [{id, name, since}] from the TV's state
let askId = null; // the number of the question shown, which the answer carries back
let askOver = ""; // 2.9: the Subtitles or Sound sheet it came over, shown again once answered

function recClock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const rest = String(s % 60).padStart(2, "0");
  return h ? `${h}:${m}:${rest}` : `${m}:${rest}`;
}

function drawRec() {
  const line = $("recLine");
  if (!line) return;
  line.hidden = recordings.length === 0;
  if (!recordings.length) return;
  $("recName").textContent = recordings.map((r) => r.name).join(", ");
  const one = recordings.length === 1 && Number(recordings[0].since) > 0;
  $("recTime").textContent = one ? recClock(Date.now() / 1000 - Number(recordings[0].since)) : "";
}

function openRecMenu() {
  const list = $("menuList");
  list.replaceChildren();
  $("menuTitle").textContent = w("rec");
  for (const r of recordings) {
    list.append(menuItem(w("go_back").replace("{channel}", r.name), () => send({ t: "rec", id: r.id, do: "back" })));
    list.append(menuItem(w("stop_recording"), () => send({ t: "rec", id: r.id, do: "stop" }), "danger"));
  }
  openSheet("menuSheet");
}

function onAsk(message) {
  if (typeof message.id !== "number") return;
  if (askId === null) askOver = tracksShown(); // 2.9: AI captions' download, from Subtitles
  closeSheets();
  askId = message.id;
  $("askText").textContent = message.text || "";
  $("askYes").textContent = message.yes || "";
  $("askNo").textContent = message.no || "";
  openSheet("askSheet");
  if (navigator.vibrate) navigator.vibrate(12);
}

// An answer from the sheet's buttons goes back to the sheet the question came over; one by a
// tap beside it or a swipe (`back` false) closes everything, as the gesture says.
function answer(yes, back = true) {
  if (askId === null) return;
  send({ t: "answer", id: askId, yes });
  askId = null;
  closeSheets();
  backFromAsk(back);
}

function onUnask(message) {
  if (message.id !== askId) return;
  askId = null;
  closeSheets();
  backFromAsk(true); // answered on the TV
}

function backFromAsk(back) {
  const over = askOver;
  askOver = "";
  if (back && over) openTracks(over);
}

function bindRec() {
  $("recLine").addEventListener("click", openRecMenu);
  $("askYes").addEventListener("click", () => answer(true));
  $("askNo").addEventListener("click", () => answer(false));
  app.ondismiss = () => answer(false, false); // tapped beside or swiped away: nothing stops
}

function drawNow() {
  const now = current && current.now;
  const name = $("nowName");
  const live = $("nowLive");
  const toLive = document.querySelector(".cluster [data-key=live]");
  toLive.classList.remove("behind"); // lit only while a live channel plays behind its live point
  if (!now) {
    name.textContent = w("nothing_playing");
    $("nowNum").textContent = "";
    $("nowShow").textContent = "";
    $("nowWord").hidden = true;
    $("nowTrack").hidden = true;
    $("nowProg").style.width = "0%";
    live.hidden = true;
    const logo = $("nowLogo");
    tileText(logo, "TV");
    logo.style.background = "";
    nowPicture("", "contain");
    return;
  }
  name.textContent = now.name || "";
  const logo = $("nowLogo");
  tileText(logo, initials(now.name) || "TV");
  logo.style.background = now.tint || colour(now.name); // 2.9.7: the TV's own tile colour
  nowPicture(now.img || "", now.kind === "live" ? "contain" : "cover"); // its logo, its poster
  if (now.kind === "live") {
    $("nowNum").textContent = now.num || "";
    live.hidden = false;
    const behind = now.behind_s || 0;
    live.classList.toggle("behind", behind > 0);
    toLive.classList.toggle("behind", behind > 0);
    live.textContent = behind > 0 ? `−${Math.floor(behind / 60)}:${String(behind % 60).padStart(2, "0")}` : t("live") === "live" ? "LIVE" : t("live");
    $("nowShow").textContent = now.now ? now.now.title : "";
    $("nowWord").hidden = !now.now; // "Now", as the TV's banner, when the guide says what's on
    $("nowTrack").hidden = !now.now; // no programme, no empty line
    $("nowProg").style.width = `${(share(now.now) * 100).toFixed(1)}%`;
  } else {
    $("nowNum").textContent = "";
    live.hidden = true;
    $("nowWord").hidden = true;
    $("nowTrack").hidden = !film; // 2.9.7: no length known, no empty line
    $("nowShow").textContent = now.sub || "";
    let pos = film ? film.pos + (film.playing ? Date.now() - film.at : 0) : 0;
    if (film) pos = Math.min(pos, film.len);
    $("nowProg").style.width = film ? `${((pos / film.len) * 100).toFixed(1)}%` : "0%";
  }
}

// ---- channel lists: the Guide's and the Remote tab's ---------------------------------------
// The channel list as the TV has it: its groups (★ Favorites, ⟲ Recent, the provider's), then a
// group's channels a page at a time. It opens where the TV's list is, on the channel playing. The
// find box searches the level shown, the whole of it, on QiTV. In the Guide a row opens the
// channel's card (what's on, what follows, Watch) and the ▶ at its end tunes at once; the Remote
// tab's list shows no programmes, and a row tunes.

// `watching`: the channel the TV shows, as "num|name".
let watching = "";

function liveKey(num, name) {
  return `${num || ""}|${name || ""}`;
}

// The Watching mark on the row of the channel the TV shows, on every page loaded.
function markWatching(row, on) {
  row.classList.toggle("playing", on); // 2.9.7: the warm row (its word for screen readers only)
  const badge = row.querySelector(".row-top em");
  if (on && !badge) row.querySelector(".row-top").append(el("em", "sr", w("watching")));
  else if (!on && badge) badge.remove();
}

function guideRow(row) {
  const item = el("div", `row split${row.playing ? " playing" : ""}`);
  item.dataset.live = liveKey(row.num, row.name);
  const hit = el("button", "row-tap");
  hit.type = "button";
  // 2.9.7: as the TV's channel menu: the thin number, the tile in the TV's colour, the
  // channel and what's on with its line (calm: no Next line)
  hit.append(rowNum(row.num), logoTile(row.name, "logo", row.name, row.tint, row.img));
  const main = el("div", "row-main");
  const top = el("div", "row-top");
  top.append(el("span", "title", row.name));
  if (row.playing) top.append(el("em", "sr", w("watching")));
  main.append(top);
  if (row.now) {
    main.append(el("div", "row-now", row.now.title));
    const bar = el("div", "prog");
    const fill = el("i");
    fill.style.width = `${(share(row.now) * 100).toFixed(1)}%`;
    bar.append(fill);
    main.append(bar);
  }
  hit.append(main);
  pressable(hit);
  hit.addEventListener("click", () => openTimetable(row.id, row.num, row.name));
  const side = el("button", "side");
  side.type = "button";
  side.setAttribute("aria-label", w("watch"));
  side.innerHTML = '<svg><use href="#i-play"/></svg>';
  tapRow(side, row.id, { plays: true, num: row.num, name: row.name }); // tunes the TV, or plays here
  item.append(hit, side);
  return item;
}

function zapRow(row) {
  const item = el("button", `row${row.playing ? " playing" : ""}`);
  item.type = "button";
  item.dataset.live = liveKey(row.num, row.name);
  item.append(rowNum(row.num), logoTile(row.name, "logo", row.name, row.tint, row.img)); // 2.9.7
  const main = el("div", "row-main");
  const top = el("div", "row-top");
  top.append(el("span", "title", row.name));
  if (row.playing) top.append(el("em", "sr", w("watching")));
  main.append(top);
  item.append(main);
  tapRow(item, row.id, { plays: true, num: row.num, name: row.name }); // the TV, or here
  return item;
}

// `ids`: its elements; `asks`: what it asks QiTV for, the groups and a group's channels (QiTV's
// answers are of the same names); `following`: opened where the TV is, it follows the TV's
// channel until the phone picks a group or finds.
// With two providers or more, the providers are a level above the groups (`pick`): All
// providers, then each; the one chosen is the phone's lists' (`source`), never the TV's.
function channelList({ ids, asks, top, row, shown }) {
  const list = newList({ level: "channels", key: "", title: "", total: null, following: false, pick: false, source: "", switchTo: "" });
  const box = () => $(ids.rows);
  let findTimer = null;
  const showLevel = () => {
    const level = list.level;
    const up = $(ids.up);
    up.hidden = level === "sources" || (level === "groups" && !list.pick);
    up.querySelector("span").textContent = w(level === "channels" ? "groups" : "providers");
    let title = list.title || w(top);
    if (level === "sources") title = w("providers");
    else if (level === "groups") title = (list.pick && list.source) || w(top);
    setTitle($(ids.title), title, level === "channels" ? list.total : null);
    $(ids.find).hidden = level === "sources";
    $(ids.find).placeholder = level === "groups" ? w("find_group") : w("guide_find");
    nameField($(ids.find));
  };
  const askPage = (page) => {
    if (list.level === "sources") {
      ask(list, { what: asks[2] });
    } else if (list.level === "groups") {
      const message = { what: asks[0], page, find: list.find };
      if (list.switchTo) message.source = list.switchTo; // the provider chosen, once
      list.switchTo = "";
      ask(list, message);
    } else {
      ask(list, { what: asks[1], list: list.key, page, find: list.find });
    }
  };
  const openAt = (level, key = "", title = "", source = "", find = "") => {
    const following = level === "channels" && !key; // where the TV is
    if (level === "sources") find = ""; // no find box there
    Object.assign(list, { level, key, title, total: null, find, following, switchTo: source });
    $(ids.find).value = find;
    showLevel();
    startList(box(), list);
    askPage(0);
  };
  const onSources = (message) => {
    if (list.level !== "sources" || !answers(list, message)) return;
    const rows = message.rows.map((source) => {
      const item = branchRow(source, () => openAt("groups", "", "", source.id));
      item.classList.toggle("on", !!source.on);
      return item;
    });
    placePage(box(), list, { ...message, page: 0, pages: 1, find: "" }, rows, () => openAt("sources"));
  };
  const onGroups = (message) => {
    if (list.level !== "groups" || message.find !== list.find || !answers(list, message)) return;
    Object.assign(list, { pick: !!message.pick, source: message.source || "" });
    showLevel();
    const rows = message.rows.map((group) => branchRow(group, () => openAt("channels", group.id, group.title)));
    const found = message.channels || []; // what the find found among every channel, below its groups
    if (found.length && (message.page === 0 || rows.length)) rows.push(el("div", "group", w("channels"))); // where they begin
    rows.push(...found.map(row));
    placePage(box(), list, message, rows, () => openAt("groups"));
  };
  const onChannels = (message) => {
    if (list.level !== "channels" || message.find !== list.find || !answers(list, message)) return;
    if (!("n" in message) && message.list !== list.key) return; // QiTV's own resend: of this group
    const opening = list.opening;
    Object.assign(list, { key: message.list, title: message.title, total: message.count });
    showLevel();
    const retry = () => openAt("channels", list.key, list.title);
    placePage(box(), list, message, message.rows.map(row), retry);
    const on = opening && box().querySelector(".playing");
    if (on) on.scrollIntoView({ block: "center" }); // the TV's channel, in view
  };
  // The TV changed channel (on the computer, or from here): Watching moves; opened where the TV
  // is, the list follows it, to its row when loaded, else to where the TV's list is now.
  const follow = (live) => {
    let found = null;
    for (const item of box().querySelectorAll(".row[data-live]")) {
      const on = !!live && item.dataset.live === live;
      markWatching(item, on);
      if (on) found = item;
    }
    if (!live || !list.following || !shown() || list.opening) return;
    if (found) found.scrollIntoView({ block: "nearest" });
    else openAt("channels");
  };
  const bind = () => {
    $(ids.up).addEventListener("click", () => openAt(list.level === "channels" ? "groups" : "sources"));
    const find = $(ids.find);
    find.addEventListener("input", () => {
      clearTimeout(findTimer);
      findTimer = setTimeout(() => {
        list.find = find.value.trim();
        list.following = false; // the phone looks for something: the TV's zaps don't move it
        startList(box(), list);
        askPage(0);
      }, QUERY_DEBOUNCE_MS);
    });
    pageOnScroll(box(), list, askPage);
  };
  // A reconnect is a new session: what shows comes again (its groups' keys hold).
  const reopen = () => openAt(list.level, list.level === "channels" ? list.key : "", list.title);
  // Back to the list as the phone left it, its level, group and find (asked again: the TV's
  // lists may have changed meanwhile); never opened, or still following the TV: where the TV is.
  const resume = () => {
    if (!list.ask || list.following) openAt("channels");
    else openAt(list.level, list.level === "channels" ? list.key : "", list.title, "", list.find);
  };
  app.handlers[asks[0]] = onGroups;
  app.handlers[asks[1]] = onChannels;
  app.handlers[asks[2]] = onSources;
  return { list, openAt, reopen, resume, follow, bind };
}

const guide = channelList({
  ids: { rows: "guideRows", up: "guideUp", title: "guideTitle", find: "guideFind" },
  asks: ["groups", "guide", "sources"],
  top: "guide",
  row: guideRow,
  shown: () => !document.querySelector("[data-screen=guide]").hidden,
});
const zap = channelList({
  ids: { rows: "zapRows", up: "zapUp", title: "zapTitle", find: "zapFind" },
  asks: ["chgroups", "channels", "chsources"],
  top: "channels",
  row: zapRow,
  shown: () => zapping() && !document.querySelector("[data-screen=remote]").hidden,
});

function followTv(live) {
  if (live === watching) return;
  watching = live;
  guide.follow(live);
  zap.follow(live);
}

// The tab: where the phone was, its group and find, as the Library's; tapped again while it
// shows (or at first), where the TV's channel list is.
function openGuide(again = false) {
  if (again) guide.openAt("channels");
  else guide.resume();
}

let timetableFor = "";

function bindGuide() {
  guide.bind();
  zap.bind();
  $("timetableBack").addEventListener("click", () => show("guide"));
  $("timetableWatch").addEventListener("click", () => {
    if (navigator.vibrate) navigator.vibrate(8);
    if (!timetableFor) return;
    if (here) watchHandle(timetableFor, "", timetableLabel);
    else send({ t: "open", id: timetableFor });
  });
}

// ---- a channel's card: its timetable ------------------------------------------------------

let timetableLabel = ""; // the timetable's channel name, as the player's caption says it

function timetableTitle(num, name, tint = "", img = "") {
  const title = $("timetableName");
  title.replaceChildren(); // 2.9.7: as the TV's banner: the thin number, the tile, the name
  timetableLabel = name || "";
  if (num) title.append(el("span", "num thin", num));
  const tile = logoTile(name, "logo", name, tint, img);
  tile.setAttribute("aria-hidden", "true"); // its initials: the name says it
  title.append(tile, el("span", "tname", name || ""));
}

let timerOffered = false; // the timetable shown says QiTV records (with its time-shift helper)
let tvOffset = null; // QiTV's computer's clock, minutes from UTC (its times are that clock's)

function openTimetable(id, num, name) {
  timetableFor = id;
  timerOffered = false;
  closeTimer();
  $("timerNote").textContent = "";
  timetableTitle(num, name);
  $("timetableRows").replaceChildren(el("div", "empty", w("loading")));
  show("timetable");
  send({ t: "get", what: "timetable", id });
}

function slotRow(slot, nowS) {
  const past = slot.stop <= nowS;
  const row = el(slot.id ? "button" : "div", `row slot${slot.on ? " playing" : ""}${past && !slot.id ? " still" : ""}`);
  if (slot.id) row.type = "button";
  row.append(el("div", "slot-time thin", clock(slot.start))); // 2.9.7: a thin numeral
  const main = el("div", "row-main");
  const top = el("div", "row-top");
  top.append(el("span", "title", slot.title));
  if (slot.on) top.append(el("em", "", w("on_now")));
  main.append(top);
  if (slot.on) {
    const bar = el("div", "prog");
    const fill = el("i");
    fill.style.width = `${(share(slot, nowS) * 100).toFixed(1)}%`;
    bar.append(fill);
    main.append(bar);
  } else if (past && slot.id) {
    main.append(el("div", "row-next", w("from_start")));
  }
  if (slot.about) main.append(el("div", "about", slot.about));
  if (slot.sched) main.append(schedChips(slot)); // 2.8: record it at its time, or cancel
  row.append(main);
  if (slot.id) tapRow(row, slot.id);
  return row;
}

// A programme still to come (or on now): QiTV records it at its time (once, or every airing:
// series), or cancels a scheduled one. The chips' taps are their own, not the row's.
function schedChips(slot) {
  const chips = el("div", "sched");
  const chip = (text, what, className) => {
    const button = el("button", `chip ${className}`, text);
    button.type = "button";
    for (const type of ["pointerdown", "pointerup", "click"]) {
      button.addEventListener(type, (event) => event.stopPropagation());
    }
    button.addEventListener("click", () => send({ t: "sched", id: slot.sched, do: what }));
    return button;
  };
  if (slot.rec) {
    chips.append(chip(`● ${w("cancel_recording")}`, "cancel", "on danger"));
  } else {
    chips.append(chip(`● ${w("record")}`, "once", "rec"), chip(w("record_series"), "series", ""));
  }
  return chips;
}

// ---- Record at a time (2.8): the timetable's channel from one time to another, once on a day
// or on chosen weekdays, guide or not. Times are the TV's clock's; an end before the start is
// the next day's. QiTV says what it scheduled (or why not) on the line by the button.

const pad2 = (n) => String(n).padStart(2, "0");
const isoDay = (date) => `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
const hhmm = (date) => `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;

// Now on QiTV's computer's clock, as a Date whose fields read that clock (the phone's own
// when the timetable said nothing).
function tvNow() {
  const now = new Date();
  if (tvOffset === null) return now;
  return new Date(now.getTime() + (tvOffset + now.getTimezoneOffset()) * 60000);
}

function minutesOf(value) {
  const [hours, minutes] = (value || "").split(":").map(Number);
  return hours * 60 + minutes; // NaN while empty
}

function bindTimer() {
  const days = $("timerDays");
  for (let day = 0; day < 7; day += 1) {
    // 2024-01-01 was a Monday: the phone's own short day names, Monday first
    const name = new Date(2024, 0, 1 + day).toLocaleDateString([], { weekday: "short" });
    const button = el("button", "chip", name);
    button.type = "button";
    button.dataset.day = String(day);
    button.addEventListener("click", () => {
      button.classList.toggle("on");
      checkTimer();
    });
    days.append(button);
  }
  $("timerOpen").addEventListener("click", openTimer);
  $("timerCancel").addEventListener("click", closeTimer);
  for (const id of ["timerRepeat", "timerDay", "timerFrom", "timerTo"]) {
    $(id).addEventListener("input", checkTimer);
    $(id).addEventListener("change", checkTimer);
  }
  $("timerForm").addEventListener("submit", (event) => {
    event.preventDefault();
    sendTimer();
  });
}

function openTimer() {
  const now = tvNow();
  const start = new Date(now.getTime());
  start.setSeconds(0, 0);
  start.setMinutes(start.getMinutes() + ((5 - (start.getMinutes() % 5)) % 5)); // the next five
  const stop = new Date(start.getTime() + 3600 * 1000);
  $("timerName").value = "";
  $("timerRepeat").value = "once";
  $("timerDay").min = isoDay(now);
  $("timerDay").value = isoDay(start);
  $("timerFrom").value = hhmm(start);
  $("timerTo").value = hhmm(stop);
  for (const button of $("timerDays").children) button.classList.remove("on");
  $("timerNote").textContent = "";
  const clock = $("timerClock");
  clock.hidden = tvOffset === null || tvOffset === -new Date().getTimezoneOffset();
  clock.textContent = clock.hidden ? "" : w("tv_clock").replace("{time}", hhmm(now));
  $("timerBar").hidden = true; // the form in its place
  $("timerForm").hidden = false;
  checkTimer();
}

function closeTimer() {
  $("timerForm").hidden = true;
  $("timerBar").hidden = !timerOffered;
}

function timerDays() {
  const kind = $("timerRepeat").value;
  if (kind === "daily") return [0, 1, 2, 3, 4, 5, 6];
  if (kind === "weekdays") return [0, 1, 2, 3, 4];
  if (kind !== "days") return [];
  return [...$("timerDays").children].filter((b) => b.classList.contains("on")).map((b) => Number(b.dataset.day));
}

// The message the form asks for, or none; `why`: the hint's word.
function timerChoice() {
  const begin = minutesOf($("timerFrom").value);
  const end = minutesOf($("timerTo").value);
  if (Number.isNaN(begin) || Number.isNaN(end)) return { why: "" };
  const minutes = (((end - begin) % 1440) + 1440) % 1440;
  if (!minutes) return { why: "no_length" };
  const once = $("timerRepeat").value === "once";
  const days = timerDays();
  if (!once && !days.length) return { why: "no_day" };
  const day = once ? $("timerDay").value : "";
  if (once) {
    const [year, month, date] = day.split("-").map(Number);
    const start = new Date(year, month - 1, date, Math.floor(begin / 60), begin % 60);
    if (Number.isNaN(start.getTime())) return { why: "" };
    if (start.getTime() + minutes * 60000 <= tvNow().getTime()) return { why: "passed" };
  }
  const title = $("timerName").value.trim();
  const message = { t: "timer", id: timetableFor, title, begin, minutes, days, day };
  return { message, why: end <= begin ? "next_day" : "" };
}

function checkTimer() {
  const once = $("timerRepeat").value === "once";
  $("timerDays").hidden = $("timerRepeat").value !== "days";
  $("timerDayLine").hidden = !once;
  const choice = timerChoice();
  $("timerHint").textContent = choice.why ? w(choice.why) : "";
  $("timerSchedule").disabled = !choice.message;
}

function sendTimer() {
  const choice = timerChoice();
  if (!choice.message || !timetableFor) return;
  if (navigator.vibrate) navigator.vibrate(8);
  send(choice.message);
  closeTimer();
}

function onTimer(message) {
  if (message.id !== timetableFor) return;
  $("timerNote").textContent = message.text || w(message.failed === "passed" ? "passed" : "timer_failed");
}

// ---- casting (2.8): QiTV sends what plays to a TV it finds (a Chromecast) ------------------

// The menu sheet shows other menus too: a list that arrives redraws only the cast list in view.
function onCast(message) {
  if ($("menuSheet").hidden || $("menuTitle").textContent !== w("cast_to")) return;
  drawCast(message);
}

function drawCast(message) {
  const list = $("menuList");
  list.replaceChildren();
  $("menuTitle").textContent = w("cast_to");
  for (const device of message.devices || []) {
    list.append(menuItem(device.name, () => send({ t: "cast", to: device.name }), device.on ? "current" : ""));
  }
  if (!(message.devices || []).length) {
    const note = el("p", "step", w(message.off ? "no_casting" : "looking_devices"));
    list.append(note);
  }
  if (message.on) list.append(menuItem(w("stop_casting"), () => send({ t: "cast", to: "" }), "danger"));
}

function bindCast() {
  const button = $("castTo");
  pressable(button);
  button.addEventListener("click", () => {
    closeSheets();
    drawCast({ devices: [], on: "" });
    openSheet("menuSheet");
    send({ t: "get", what: "cast" });
  });
}

// ---- 2.9: the TV's subtitles and sound, as its Subtitles and Sound panels list them --------

// What QiTV last said of the large picture: {of, playing, sound: [{id, name, on}], subs: [...],
// ai: {on, going, note, lang, lang_note, langs, model, models, translate, translate_note,
// translate_langs}} (ui/remote_snapshots.py tracks). A pick carries `of` back: one made in the
// list of what played before changes nothing. While the sheet shows one of its lists ("subs",
// "sound", "langs": AI captions' languages, or "trans": those they are translated into), QiTV
// sends each change.
let trackList = null;
let tracksView = "subs";
const TRACK_TITLES = { subs: "subtitles", sound: "sound", langs: "language", trans: "translate_to" };

function tracksShown() {
  return $("tracksSheet").hidden ? "" : tracksView;
}

function openTracks(view) {
  closeSheets();
  trackList = null; // until QiTV answers: what played when it was last open may be gone
  showTracks(view);
  openSheet("tracksSheet");
  send({ t: "get", what: "tracks" });
}

function showTracks(view) {
  tracksView = view;
  drawTracks();
  $("tracksSheet").scrollTop = 0;
  const chosen = (view === "langs" || view === "trans") && $("tracksList").querySelector(".current");
  if (chosen) chosen.scrollIntoView({ block: "nearest" }); // the language chosen, further down
}

function onTracks(message) {
  trackList = message;
  if (!$("tracksSheet").hidden) drawTracks();
}

function pickTrack(message) {
  if (navigator.vibrate) navigator.vibrate(8);
  if (trackList) send({ ...message, of: trackList.of });
}

// A row as the panel's: ticked when chosen, a note at its right, › where it opens a list.
function choiceRow(text, pick, { on = false, note = "", opens = false, up = false } = {}) {
  const row = el("button", `choice${on ? " current" : ""}${opens ? " opens" : ""}${up ? " up" : ""}`);
  row.type = "button";
  if (up) row.insertAdjacentHTML("beforeend", '<svg><use href="#i-left"/></svg>');
  row.append(el("span", "label", text));
  if (note) row.append(el("span", "muted", note));
  if (opens) row.insertAdjacentHTML("beforeend", '<svg><use href="#i-right"/></svg>');
  if (on) row.setAttribute("aria-current", "true"); // a screen reader says which is chosen
  pressable(row);
  row.addEventListener("click", pick);
  return row;
}

// 2.9, the owner's: AI captions' row also steps their speech model, as a game's quality (the TV's
// row: "AI captions  ‹ Automatic (1.7B) ›"): its ‹ › go round Automatic, Faster and More
// accurate, read at the tap; a tap elsewhere on it turns them on or off.
function modelSteps(row, ai) {
  const group = el("div", `stepped${ai.model !== "auto" ? " lit" : ""}`);
  const step = (delta) => {
    const now = trackList && trackList.ai;
    const models = (now && Array.isArray(now.models) && now.models) || [];
    const at = models.findIndex((model) => model.id === now.model);
    if (!models.length || at < 0) return;
    pickTrack({ t: "captions", model: models[(at + delta + models.length) % models.length].id });
  };
  const current = ai.models.find((model) => model.id === ai.model);
  const steps = el("span", "steps");
  for (const [delta, icon] of [[-1, "i-left"], [1, "i-right"]]) {
    const button = el("button", delta < 0 ? "step-less" : "step-more");
    button.type = "button";
    button.insertAdjacentHTML("beforeend", `<svg><use href="#${icon}"/></svg>`);
    pressable(button);
    button.addEventListener("click", () => step(delta));
    if (delta < 0) steps.append(button, el("span", "step-value", current ? current.name : ""));
    else steps.append(button);
  }
  group.append(row, steps);
  return group;
}

let drawnShape = ""; // the rows drawn, but for their notes: the same rows are kept (a tap lands)

function drawTracks() {
  const tracks = trackList;
  const ai = tracks && tracks.ai;
  if (tracksView === "langs" && !(ai && ai.on && Array.isArray(ai.langs))) tracksView = "subs"; // off meanwhile
  if (tracksView === "trans" && !(ai && ai.on && Array.isArray(ai.translate_langs))) tracksView = "subs"; // off meanwhile
  $("tracksTitle").textContent = w(TRACK_TITLES[tracksView]);
  const rows = [];
  const note = (key) => rows.push(el("p", "step", w(key)));
  if (!tracks) note("loading");
  else if (!tracks.playing) note("nothing_playing");
  else if (tracksView === "sound") {
    const sound = tracks.sound || [];
    for (const track of sound) {
      rows.push(choiceRow(track.name, () => pickTrack({ t: "track", kind: "sound", id: track.id }), { on: track.on }));
    }
    if (!sound.length) note("no_audio");
  } else if (tracksView === "langs") {
    rows.push(choiceRow(w("subtitles"), () => showTracks("subs"), { up: true }));
    for (const lang of ai.langs) {
      const pick = () => {
        pickTrack({ t: "captions", lang: lang.id });
        showTracks("subs"); // as the panel's list, back to Subtitles
      };
      rows.push(choiceRow(lang.name, pick, { on: lang.id === ai.lang }));
    }
  } else if (tracksView === "trans") {
    // 2.10: the languages AI captions are translated into, Off first, as the TV's list
    rows.push(choiceRow(w("subtitles"), () => showTracks("subs"), { up: true }));
    for (const lang of ai.translate_langs) {
      const pick = () => {
        pickTrack({ t: "captions", translate: lang.id });
        showTracks("subs");
      };
      rows.push(choiceRow(lang.name, pick, { on: lang.id === ai.translate }));
    }
  } else {
    const subs = tracks.subs || [];
    const shown = subs.some((track) => track.on) || (ai && (ai.on || ai.going)); // one source
    rows.push(choiceRow(w("subtitles_off"), () => pickTrack({ t: "track", kind: "sub", id: -1 }), { on: !shown }));
    for (const track of subs) {
      rows.push(choiceRow(track.name, () => pickTrack({ t: "track", kind: "sub", id: track.id }), { on: track.on }));
    }
    if (ai) {
      // On or off as the TV's row is now: a download on its way calls off too, as a tap there
      // does (read at the tap: the row may be kept across lists that only moved its note).
      const turn = () => {
        const now = trackList && trackList.ai;
        if (now) pickTrack({ t: "captions", on: !(now.on || now.going) });
      };
      // Ticked while their download is on its way too, as the TV's row: a tap calls it off.
      const row = choiceRow(w("ai_captions"), turn, { on: ai.on || ai.going, note: ai.note });
      rows.push(Array.isArray(ai.models) && ai.models.length ? modelSteps(row, ai) : row);
      if (ai.on) rows.push(choiceRow(w("language"), () => showTracks("langs"), { note: ai.lang_note, opens: true }));
      // 2.10: under Language, while they are on, as the TV's row
      if (ai.on && Array.isArray(ai.translate_langs)) rows.push(choiceRow(w("translate_to"), () => showTracks("trans"), { note: ai.translate_note, opens: true }));
    } else if (!subs.length) note("no_subtitles");
  }
  // Pushes come often (a download's percent): a list whose rows are the same but for their notes
  // keeps its rows and changes the notes, so a tap between touch and click is never lost.
  const shape = tracksView + "|" + rows.map((row) => (row.querySelector(".label") || row).textContent + (row.matches(".current") || row.querySelector(".current") ? "*" : "") + (row.classList.contains("opens") ? ">" : "") + ((row.querySelector(".step-value") || {}).textContent || "")).join("|");
  const list = $("tracksList");
  if (shape === drawnShape && list.children.length === rows.length) {
    rows.forEach((row, i) => {
      const note = row.querySelector(".muted");
      const kept = list.children[i].querySelector(".muted");
      if (note && kept) kept.textContent = note.textContent;
      else if (note) list.children[i].querySelector(".label").after(note);
      else if (kept) kept.remove();
    });
    return;
  }
  drawnShape = shape;
  list.replaceChildren(...rows);
}

function bindTracks() {
  for (const [id, view] of [["subtitlesButton", "subs"], ["soundButton", "sound"]]) {
    const button = $(id);
    pressable(button);
    button.addEventListener("click", () => openTracks(view));
  }
  // However it closes (a tap beside it, a swipe, a question over it), the TV stops sending its
  // changes; opened again, it asks again.
  new MutationObserver(() => {
    if ($("tracksSheet").hidden) {
      drawnShape = "";
      send({ t: "get", what: "tracks_closed" });
    }
  }).observe($("tracksSheet"), { attributes: true, attributeFilter: ["hidden"] });
}

function onTimetable(message) {
  if (message.id !== timetableFor) return;
  timetableTitle(message.num, message.name, message.tint, message.img);
  timerOffered = Boolean(message.timer);
  tvOffset = Number.isInteger(message.tz) ? message.tz : null;
  if ($("timerForm").hidden) $("timerBar").hidden = !timerOffered;
  const nowS = Date.now() / 1000;
  const rows = [];
  let day = new Date().toDateString();
  for (const slot of message.rows) {
    const date = new Date(slot.start * 1000);
    if (date.toDateString() !== day) {
      day = date.toDateString(); // past midnight (or before it): the day it is
      rows.push(el("div", "group", date.toLocaleDateString([], { weekday: "long", day: "numeric", month: "short" })));
    }
    rows.push(slotRow(slot, nowS));
  }
  const box = $("timetableRows");
  const empty = el("div", "empty", w(message.loading ? "loading" : "no_programmes"));
  box.replaceChildren(...(rows.length ? rows : [empty]));
  const on = box.querySelector(".slot.playing");
  box.scrollTop = on ? on.offsetTop - box.offsetTop : 0; // what's on at the top, earlier above
}

// ---- lists a page at a time ---------------------------------------------------------------

function newList(extra) {
  return { find: "", lo: 0, hi: 0, pages: 1, asking: false, askedAt: 0, ask: 0, opening: false, ...extra };
}

// Each ask is numbered and its answer carries the number back: a list takes only the answer to
// its latest ask (an earlier tap's comes too late to show), and QiTV's own resends (a list or a
// programme guide that arrived; no number) only while it isn't waiting for one.
let asks = 0;

function ask(list, message) {
  asks += 1;
  Object.assign(list, { ask: asks, asking: true, askedAt: Date.now() });
  send({ t: "get", ...message, n: asks });
}

function answers(list, message) {
  return "n" in message ? message.n === list.ask : !list.opening;
}

function setTitle(h1, text, total) {
  h1.replaceChildren(text || "");
  if (typeof total === "number") h1.append(el("small", "", total.toLocaleString()));
}

function startList(box, list) {
  Object.assign(list, { opening: true, lo: 0, hi: 0, pages: 1 });
  box.replaceChildren(el("div", "empty", w("loading")));
}

// A group or a genre: a tap goes into it. A provider's heading only names whose follow.
function branchRow(entry, open) {
  if (entry.header) return el("div", "group", entry.title);
  const row = el("button", "row branch");
  row.type = "button";
  row.append(el("span", "title", entry.title));
  if (typeof entry.count === "number") row.append(el("span", "count", entry.count.toLocaleString()));
  row.insertAdjacentHTML("beforeend", '<svg><use href="#i-right"/></svg>');
  pressable(row);
  row.addEventListener("click", open);
  return row;
}

// A list that failed, and (2.16) why, as QiTV says it: a tap asks again.
function failedNotice(retry, why = "") {
  const box = el("div", "empty", w("load_failed"));
  if (why) box.append(el("br"), el("span", "why", why));
  const again = el("button", "again", w("try_again"));
  again.type = "button";
  again.addEventListener("click", retry);
  box.append(el("br"), again);
  return box;
}

// What an empty page says: a find says Nothing found only once QiTV searched every provider
// (until then "searching", as the desktop's search says).
function emptyWord(message) {
  if (message.loading) return "loading";
  if (!message.find) return "nothing_here";
  return message.searching ? "searching" : "no_results";
}

// A page into `box`. The view's first replaces what showed; one QiTV sends again (a list that
// arrived, a programme guide that loaded) changes its rows in place; the next go below, the
// earlier above without moving what shows.
function placePage(box, list, message, rows, retry) {
  list.asking = false;
  list.pages = message.pages || 1;
  const page = message.page;
  for (const row of rows) row.dataset.page = page;
  const old = list.opening ? [] : [...box.querySelectorAll(`[data-page="${page}"]`)];
  if (list.opening || (!old.length && page >= list.lo && page <= list.hi)) {
    list.opening = false;
    list.lo = list.hi = page;
    if (rows.length) box.replaceChildren(...rows);
    else if (message.failed) box.replaceChildren(failedNotice(retry, message.why));
    else box.replaceChildren(el("div", "empty", w(emptyWord(message))));
    box.scrollTop = 0;
  } else if (old.length) {
    old[0].before(...rows);
    for (const node of old) node.remove();
  } else if (page === list.hi + 1) {
    box.append(...rows);
    list.hi = page;
  } else if (page === list.lo - 1) {
    const before = box.scrollHeight;
    box.prepend(...rows);
    box.scrollTop += box.scrollHeight - before;
    list.lo = page;
  }
}

const UNANSWERED_MS = 5000; // an ask never answered (QiTV went away) no longer holds the list

function pageOnScroll(box, list, more) {
  box.addEventListener("scroll", () => {
    if (list.opening || (list.asking && Date.now() - list.askedAt < UNANSWERED_MS)) return;
    if (box.scrollTop + box.clientHeight > box.scrollHeight - 400 && list.hi + 1 < list.pages) more(list.hi + 1);
    else if (box.scrollTop < 400 && list.lo > 0) more(list.lo - 1);
  });
}

// ---- search -------------------------------------------------------------------------------

let queryTimer = null;

// The search is the phone's own (the desktop's search, the TV's picture as it is) unless Show
// on TV is on: then the TV's search shows it too, as typing on its keyboard would.
let searchOnTv = store.setting("search_tv", "") === "on";

function openSearch() {
  show("search");
  const input = $("searchInput");
  input.value = "";
  $("searchRows").replaceChildren();
  input.focus();
  if (searchOnTv) tap("search"); // the TV's search opens
}

function sendQuery() {
  send({ t: "query", s: $("searchInput").value, tv: searchOnTv });
}

function useSearchOnTv(on) {
  searchOnTv = on;
  const toggle = $("searchTv");
  toggle.setAttribute("aria-checked", String(on)); // 2.9.7: a switch, as the TV | Phone one
  store.setSetting("search_tv", on ? "on" : "");
}

function onResults(message) {
  if (typeof message.q === "string" && message.q !== $("searchInput").value) return; // older text
  const box = $("searchRows");
  const titles = { live: w("channels"), movies: w("movies"), series: w("series") };
  const nodes = [];
  for (const group of message.groups || []) {
    nodes.push(el("div", "group", titles[group.kind] || group.kind));
    for (const item of group.items) {
      const row = el("button", "row");
      row.type = "button";
      row.append(group.kind === "live" ? logoTile(item.title) : logoTile(item.title, "poster"));
      const main = el("div", "row-main");
      const top = el("div", "row-top");
      top.append(el("span", "title", item.title));
      main.append(top);
      if (item.sub) main.append(el("div", "row-next", item.sub));
      row.append(main);
      tapRow(row, item.id, { plays: group.kind !== "series", name: item.title });
      nodes.push(row);
    }
  }
  if (!nodes.length && message.q) nodes.push(el("div", "empty", w("no_results")));
  box.replaceChildren(...nodes);
}

function bindSearch() {
  $("searchButton").addEventListener("click", openSearch);
  const input = $("searchInput");
  input.addEventListener("input", () => {
    clearTimeout(queryTimer);
    queryTimer = setTimeout(sendQuery, QUERY_DEBOUNCE_MS);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      clearTimeout(queryTimer);
      sendQuery();
      if (searchOnTv) tap("ok"); // the TV's highlighted result
      else input.blur(); // the phone's: its results, the keyboard out of the way
    }
  });
  const toggle = $("searchTv");
  pressable(toggle);
  toggle.addEventListener("click", () => {
    useSearchOnTv(!searchOnTv);
    if (searchOnTv) tap("search"); // shown on the TV from now on: its search opens
    else send({ t: "closesearch" }); // no longer: the TV's closes
    if (input.value) sendQuery();
  });
  useSearchOnTv(searchOnTv);
  $("searchDone").addEventListener("click", () => {
    input.blur();
    clearTimeout(queryTimer); // a text still to go would open the TV's search again
    if (searchOnTv) send({ t: "closesearch" }); // the TV's search closes too
    show("remote");
  });
}

// ---- the Library --------------------------------------------------------------------------
// A section's genres as the TV lists them (Continue, New and My list first), then a genre's
// titles a page at a time; the find box searches the level shown. QiTV browses with the phone's
// own copy of its Library: the TV stays where it is until a title is tapped.
// 2.16: with two providers or more that have films or series, the providers are a level above
// the genres (`pick`), as in the channel list: All providers, then each; the one chosen is the
// phone's Library's (`source`), never the TV's. Recordings are every provider's: none there.

// 2.9.7: Recordings opens on its home (`recView` "home"); All recordings › shows its rows
// ("rows"), from the answer kept (`recMessage`).
const library = newList({ section: "movies", level: "genres", genre: "", title: "", total: null, recView: "home", recMessage: null, pick: false, source: "", switchTo: "" });
let libraryTimer = null;
let librarySources = false; // 2.16: a QiTV whose hello says "libsources" answers that level

// A new session, maybe of another QiTV (one that doesn't answer the providers' level): the
// Library leaves that level for the genres, and shows none above them until QiTV says so.
function onLibraryHello(message) {
  const can = Array.isArray(message && message.can) ? message.can : [];
  librarySources = can.includes("libsources");
  if (librarySources) return;
  library.pick = false;
  if (library.level === "sources") library.level = "genres";
}

function showLibraryLevel() {
  const { level, section } = library;
  const genres = level === "genres";
  const sources = level === "sources"; // 2.16
  const picks = genres && library.pick && section !== "recordings"; // the providers above
  if (genres || sources) $("libraryRows").classList.remove("cards");
  const recRows = genres && section === "recordings" && library.recView === "rows"; // 2.9.7
  const up = $("libraryUp");
  up.hidden = sources || (genres && !recRows && !picks);
  up.querySelector("span").textContent = w(picks ? "providers" : section === "recordings" ? "recordings" : "genres");
  $("libraryChips").hidden = !genres;
  let title = genres ? w("library") : library.title;
  if (sources) title = w("providers");
  else if (picks) title = library.source || w("library");
  setTitle($("libraryTitle"), title, level === "titles" ? library.total : null);
  $("libraryTitle").hidden = genres && !picks; // 2.9.7: the tabs say where; a genre's name is its heading
  $("libraryFind").hidden = sources; // no find box there
  $("libraryFind").placeholder = genres ? w("find_genre") : w("find_title");
  nameField($("libraryFind"));
}

function openLibraryAt(level, genre = "", title = "", find = "", source = "") {
  if (level === "sources") find = "";
  Object.assign(library, { level, genre, title, total: null, find, switchTo: source });
  $("libraryFind").value = find;
  showLibraryLevel();
  startList($("libraryRows"), library);
  askLibrary(0);
}

function openLibrary() {
  // the tab: where the phone was, its find too (as the Guide's)
  if (library.level === "titles") openLibraryAt("titles", library.genre, library.title, library.find);
  else if (library.level === "sources") openLibraryAt("sources");
  else openLibraryAt("genres", "", "", library.find);
}

function askLibrary(page) {
  const { section, find } = library;
  if (library.level === "sources") {
    ask(library, { what: "libsources" }); // 2.16
  } else if (library.level === "genres") {
    const message = { what: "genres", section, page, find };
    if (library.switchTo) message.source = library.switchTo; // 2.16: the provider chosen, once
    library.switchTo = "";
    ask(library, message);
  } else {
    ask(library, { what: "library", section, genre: library.genre, page, find });
  }
}

// 2.16: the providers, the one shown marked; a tap shows its genres from now on.
function onLibSources(message) {
  if (library.level !== "sources" || !answers(library, message)) return;
  const rows = message.rows.map((source) => {
    const item = branchRow(source, () => openLibraryAt("genres", "", "", "", source.id));
    item.classList.toggle("on", !!source.on);
    return item;
  });
  placePage($("libraryRows"), library, { ...message, page: 0, pages: 1, find: "" }, rows, () => openLibraryAt("sources"));
}

// 2.9.7: a title as the TV Library's own generated card: a gradient in its hue (the TV's,
// else the page's colour), the title at its foot, how far it was watched; a recording's
// wide, with its length and NEW. A tap does what a row's did.
function libraryCard(item, wide) {
  const card = el("button", `row card${wide ? " landscape" : ""}`); // not .wide: the page's wide buttons
  card.type = "button";
  if (typeof item.hue === "number") {
    const hue = Math.round(item.hue * 360);
    card.style.backgroundImage = `linear-gradient(180deg, hsl(${hue} 40% 36%), hsl(${hue} 44% 16%))`;
  } else {
    card.style.backgroundImage = `linear-gradient(180deg, ${colour(item.title)}, #12161c)`;
  }
  if (!wide) picture(card, item.img, "cover"); // its poster over the card, at home
  if (item.len) card.append(el("span", "badge len", item.len));
  if (item.badge && item.badge.text) card.append(el("span", `badge ${item.badge.tone || "quiet"}`, item.badge.text));
  card.append(el("span", "card-title", item.title));
  if (wide && item.sub) card.append(el("span", "card-sub", item.sub));
  if (typeof item.progress === "number") {
    const bar = el("div", "prog");
    const fill = el("i");
    fill.style.width = `${(item.progress * 100).toFixed(1)}%`;
    bar.append(fill);
    card.append(bar);
  }
  tapRow(card, item.id, { plays: !!item.plays, name: item.title });
  return card;
}

function libraryRow(item) {
  const row = el("button", "row");
  row.type = "button";
  row.append(logoTile(item.title, "poster", item.ch || item.title, "", item.img));
  const main = el("div", "row-main");
  const top = el("div", "row-top");
  top.append(el("span", "title", item.title));
  if (item.badge && item.badge.text) top.append(tag(item.badge.text, item.badge.tone || "quiet"));
  if (item.len) top.append(tag(item.len));
  main.append(top);
  if (item.sub) main.append(el("div", "row-next", item.sub));
  if (typeof item.progress === "number") {
    const bar = el("div", "prog");
    const fill = el("i");
    fill.style.width = `${(item.progress * 100).toFixed(1)}%`;
    bar.append(fill);
    main.append(bar);
  }
  row.append(main);
  if (Array.isArray(item.acts)) {  // 2.9.7: an airing of Recordings: its own actions, here
    row.addEventListener("click", () => openActs(item));
    pressable(row);
    return row;
  }
  tapRow(row, item.id, { plays: !!item.plays, name: item.title });
  return row;
}

// 2.9.7: what an airing (or a recording now) lets the phone do, as QiTV listed it, in its
// language: each goes back by the row's handle, and the list comes again.
function openActs(item) {
  const list = $("menuList");
  list.replaceChildren();
  $("menuTitle").textContent = item.title;
  for (const act of item.acts) {
    list.append(menuItem(act.label, () => send({ t: "desk", id: item.id, do: act.do }), act.danger ? "danger" : ""));
  }
  openSheet("menuSheet");
}

function onGenres(message) {
  if (library.level !== "genres" || message.section !== library.section || message.find !== library.find) return;
  if (!answers(library, message)) return;
  // 2.9.7: the home is one page; the rows' later pages belong to All recordings ›
  if (library.section === "recordings" && !library.find && library.recView === "home" && message.page > 0) return;
  Object.assign(library, { pick: librarySources && !!message.pick, source: message.source || "" }); // 2.16
  showLibraryLevel();
  drawGenres(message);
}

function drawGenres(message) {
  const home = library.section === "recordings" ? message.home : null;
  if (home) {
    library.recMessage = message;
    if (library.recView !== "rows") {
      placePage($("libraryRows"), library, message, recHome(home), () => openLibraryAt("genres"));
      library.pages = 1;
      return;
    }
  }
  const listed = home ? message.rows.filter((genre) => genre.id !== home.coming_key) : message.rows;
  const rows = listed.map((genre) => branchRow(genre, () => openLibraryAt("titles", genre.id, genre.title)));
  const titles = message.titles || []; // what the find found in the whole section, below its genres
  if (titles.length && (message.page === 0 || rows.length)) rows.push(el("div", "group", w(library.section))); // where they begin
  rows.push(...titles.map(libraryRow));
  const retry = () => openLibraryAt("genres");
  // 2.16: the section's lists failed under Continue or My list: said below them, and why
  if (message.failed && rows.length && message.page === 0) rows.push(failedNotice(retry, message.why));
  placePage($("libraryRows"), library, message, rows, retry);
}

function onLibrary(message) {
  if (library.level !== "titles" || message.section !== library.section || message.find !== library.find) return;
  if (!answers(library, message)) return;
  if (!("n" in message) && message.genre !== library.genre) return; // QiTV's own resend: of this genre
  Object.assign(library, { genre: message.genre, title: message.title, total: message.count });
  showLibraryLevel();
  const retry = () => openLibraryAt("titles", library.genre, library.title);
  // 2.9.7: titles as the TV's cards, two to a row (an airing's row keeps its actions)
  const cards = !message.items.some((item) => Array.isArray(item.acts));
  const box = $("libraryRows");
  box.classList.toggle("cards", cards);
  const wide = library.section === "recordings";
  // an airing (it has its time) as the home's row
  const rows = message.items.map((item) => (cards ? libraryCard(item, wide) : "time" in item ? comingRow(item) : libraryRow(item)));
  placePage(box, library, message, rows, retry);
}

// ---- 2.9.7: Recordings' home, as the desktop's Tonight ---------------------------------------
// What records now (one banner, a compact row each, Watch and Stop), the next airings (a tap:
// what each allows), the latest recordings as cards, All recordings › for the channels' rows.

function homeCaption(text, count) {
  const line = el("div", "capt");
  line.append(el("span", "", text), el("span", "", typeof count === "number" ? count.toLocaleString() : ""));
  return line;
}

function moreLink(text, open) {
  const link = el("button", "more", text);
  link.type = "button";
  pressable(link);
  link.addEventListener("click", open);
  return link;
}

function recNowRow(rec, compact) {
  const line = el("div", "rec-now");
  const top = el("div", "rec-top");
  const channel = rec.channel || rec.title;
  top.append(logoTile(channel, "logo", channel, rec.tint));
  const main = el("div", "row-main");
  const name = el("div", "line");
  name.append(el("span", "name", channel), el("span", "live", `● ${w("rec")}`));
  main.append(name);
  const sub = el("div", "sub");
  if (rec.title && rec.title !== channel) sub.append(el("span", "nowword", w("now")), el("span", "", rec.title));
  else sub.append(el("span", "recclock", recClock(rec.elapsed_s || 0)));
  counts(line, rec);
  main.append(sub);
  const bar = recProgress(rec);
  if (bar) main.append(bar);
  top.append(main);
  line.append(top);
  // one recording: ▶ Watch and ■ Stop beneath it; two or more: the desktop's compact rows, the
  // same buttons as icons at each row's end (their names kept for a screen reader)
  const buttons = compact ? top : el("div", "rec-btns");
  for (const act of rec.acts || []) {
    const icon = REC_ICONS[act.do];
    const button = el("button", `btn${act.danger ? " danger" : ""}${compact && icon ? " icon" : ""}`);
    button.type = "button";
    if (icon) button.insertAdjacentHTML("beforeend", `<svg aria-hidden="true"><use href="#${icon}"/></svg>`);
    button.append(el("span", compact && icon ? "sr" : "", act.label));
    pressable(button);
    button.addEventListener("click", () => send({ t: "desk", id: rec.id, do: act.do }));
    buttons.append(button);
  }
  if (!compact) line.append(buttons);
  return line;
}

const REC_ICONS = { watch: "i-play", stop: "i-stop" };

// A recording under way counts on, as the TV's: its start and end kept on its node, its clock
// and line moved each second (tickRecs).
function counts(node, rec) {
  node.dataset.since = String(Date.now() / 1000 - (rec.elapsed_s || 0));
  if (rec.until > 0) node.dataset.until = String(rec.until);
}

function tickRecs() {
  const nowS = Date.now() / 1000;
  for (const node of document.querySelectorAll("#libraryRows [data-since]")) {
    const elapsed = Math.max(0, nowS - Number(node.dataset.since));
    const clock = node.querySelector(".recclock");
    if (clock) clock.textContent = recClock(elapsed);
    const until = Number(node.dataset.until || 0);
    const fill = node.querySelector(".prog i");
    if (fill && until > 0) fill.style.width = `${((elapsed / (elapsed + Math.max(0, until - nowS))) * 100).toFixed(1)}%`;
  }
}

// how far a recording under way has come: its line, from its elapsed time and its end (none
// without an end: one started with R)
function recProgress(rec) {
  const left = rec.until > 0 ? rec.until - Date.now() / 1000 : 0;
  if (left <= 0) return null;
  const bar = el("div", "prog");
  const fill = el("i");
  const elapsed = rec.elapsed_s || 0;
  fill.style.width = `${((elapsed / (elapsed + left)) * 100).toFixed(1)}%`;
  bar.append(fill);
  return bar;
}

// an airing as the TV's row: its time a thin numeral with the day under it, the tile, the title
// and its kind, the channel; the one recording now (in Coming up's full list) the warm row with
// ● REC and its line
function comingRow(airing) {
  const recording = !!(airing.badge && airing.badge.tone === "live");
  const row = el("button", `row coming${recording ? " playing" : ""}`);
  row.type = "button";
  const when = el("span", "rnum thin when");
  when.append(el("span", "", airing.time || ""), el("small", "", airing.day || ""));
  const channel = airing.channel || airing.title;
  row.append(when, logoTile(channel, "logo", channel, airing.tint));
  const main = el("div", "row-main");
  const top = el("div", "row-top");
  top.append(el("span", "title", airing.title));
  // its kind in its tone on the TV: a clash's or a wait's yellow
  const tone = recording ? "live" : (airing.badge && airing.badge.tone) || "quiet";
  if (airing.kind) top.append(tag(recording ? `● ${airing.kind}` : airing.kind, tone));
  main.append(top, el("div", "row-now", airing.channel || ""));
  const bar = recording ? recProgress(airing) : null;
  if (bar) main.append(bar);
  if (recording) counts(row, airing);
  row.append(main);
  pressable(row);
  row.addEventListener("click", () => openActs(airing));
  return row;
}

function recHome(home) {
  const nodes = [];
  if (home.now && home.now.length) {
    const banner = el("div", "rechud");
    for (const rec of home.now) banner.append(recNowRow(rec, home.now.length > 1));
    nodes.push(banner);
  }
  if (home.coming && home.coming.length) {
    nodes.push(homeCaption(w("coming_up"), home.coming.length + (home.more || 0)));
    nodes.push(...home.coming.map(comingRow));
    if (home.more > 0) {
      nodes.push(moreLink(`${w("coming_up")} ›`, () => openLibraryAt("titles", home.coming_key, w("coming_up"))));
    }
  }
  if (home.recent && home.recent.length) {
    nodes.push(homeCaption(w("recently_recorded"), home.recorded));
    const cards = el("div", "cardrow");
    cards.append(...home.recent.map((item) => libraryCard(item, true)));
    nodes.push(cards);
  }
  if (!nodes.length) nodes.push(el("div", "empty", w("nothing_here")));
  nodes.push(moreLink(w("all_recordings"), () => showRecView("rows")));
  return nodes;
}

// All recordings › and ‹ back: the answer kept, drawn the other way; no ask
function showRecView(view) {
  library.recView = view;
  showLibraryLevel();
  if (!library.recMessage) return;
  library.opening = true;
  drawGenres(library.recMessage);
}

function bindLibrary() {
  for (const chip of document.querySelectorAll("#libraryChips [data-lib]")) {
    chip.addEventListener("click", () => {
      for (const other of document.querySelectorAll("#libraryChips [data-lib]")) other.classList.toggle("on", other === chip);
      library.section = chip.dataset.lib;
      library.recView = "home"; // 2.9.7: Recordings opens on its home
      openLibraryAt("genres");
    });
  }
  $("libraryUp").addEventListener("click", () => {
    if (library.level === "genres" && library.section === "recordings") showRecView("home"); // 2.9.7
    else if (library.level === "genres") openLibraryAt("sources"); // 2.16: up to the providers
    else openLibraryAt("genres");
  });
  $("libraryRefresh").addEventListener("click", () => {  // 2.8: as the TV Library's ↻
    send({ t: "refresh" });
    note(w("refreshing")); // QiTV says nothing when it's done: the lists come again as they load
  });
  const find = $("libraryFind");
  find.addEventListener("input", () => {
    clearTimeout(libraryTimer);
    libraryTimer = setTimeout(() => {
      library.find = find.value.trim();
      startList($("libraryRows"), library);
      askLibrary(0);
    }, QUERY_DEBOUNCE_MS);
  });
  pageOnScroll($("libraryRows"), library, askLibrary);
}

// ---- the touchpad -------------------------------------------------------------------------

function useTouchpad(on) {
  $("pad").classList.toggle("touch", on);
  $("touchpad").hidden = !on;
  store.setSetting("dpad", on ? "touchpad" : "buttons");
}

function bindTouchpad() {
  const pad = $("touchpad");
  let start = null; // {x, y, t, dir, holding, timer, id}
  const direction = (dx, dy) => (Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : dy > 0 ? "down" : "up");
  pad.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    if (pad.setPointerCapture) pad.setPointerCapture(event.pointerId);
    start = { x: event.clientX, y: event.clientY, t: performance.now(), dir: null, holding: false, timer: null, far: 0 };
    pad.classList.add("pressed");
  });
  pad.addEventListener("pointermove", (event) => {
    if (!start) return;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    start.far = Math.max(start.far, Math.hypot(dx, dy));
    if (start.dir || start.far < FLICK_PX) return;
    start.dir = direction(dx, dy);
    const begin = () => {
      if (start && !start.holding) {
        start.holding = true;
        press(start.dir, null);
      }
    };
    const waited = performance.now() - start.t;
    if (waited >= HOLD_MS) begin();
    else start.timer = setTimeout(begin, HOLD_MS - waited);
  });
  const end = () => {
    if (!start) return;
    const done = start;
    start = null;
    pad.classList.remove("pressed");
    clearTimeout(done.timer);
    if (done.holding) release(done.dir);
    else if (done.dir) tap(done.dir); // a flick: one step
    else if (done.far < TAP_PX) tap("ok");
  };
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) pad.addEventListener(type, end);
}

// ---- the Remote tab's channel list --------------------------------------------------------
// Channels turns the remote's middle (sections, arrows, Back/Search/More) into the channel list,
// with what's on above it and the volume, play and channel buttons below; tapped again, back.

function zapping() {
  return !$("zap").hidden;
}

function useChannelList(on, open = true) {
  $("zap").hidden = !on;
  document.querySelector("[data-screen=remote]").classList.toggle("zapping", on);
  const button = $("listButton");
  button.classList.toggle("on", on);
  button.setAttribute("aria-pressed", String(on));
  store.setSetting("remote", on ? "channels" : "buttons");
  if (on && open) zap.openAt("channels"); // where the TV's channel list is
}

function bindChannelList() {
  const button = $("listButton");
  pressable(button);
  button.addEventListener("click", () => useChannelList(!zapping()));
  useChannelList(store.setting("remote", "buttons") === "channels", false); // opens on the hello
}

// ---- watching on this phone --------------------------------------------------------------
// Phone, in the channel list's TV | Phone: a player docks above the list and a tap on a channel
// plays it here, QiTV letting go of its own stream (one screen at a time); TV hands it back.
// More's Watch on this phone brings what the TV plays. A secure page (the relay's) can't play a
// plain-http stream inside it: that one opens in the phone's own player instead.

const NOTE_MS = 4000;
let noteTimer = null;
let here = false; // watching on this phone
let hereLink = "";

function note(text) {
  banner(text);
  clearTimeout(noteTimer);
  noteTimer = setTimeout(() => {
    if ($("banner").textContent === text) banner("");
  }, NOTE_MS);
}

function caption(num, name, why = false) {
  $("playerNum").textContent = num || "";
  $("playerName").textContent = name || "";
  $("playerName").parentElement.classList.toggle("why", why); // a reason wraps
}

function stopVideo() {
  const video = $("video");
  video.pause();
  video.removeAttribute("src");
  video.load();
  hereLink = "";
  $("playerOut").hidden = true;
}

// In a tap: a phone plays sound only from one, and once its player started from a tap it may
// start again later (the next channel, its link arriving after the tap).
function unlock() {
  const video = $("video");
  if (hereLink || video.dataset.unlocked) return;
  video.dataset.unlocked = "1";
  video.play().catch(() => {});
}

function useHere(on) {
  here = on;
  if (on && !zapping()) useChannelList(true);
  document.querySelector("[data-screen=remote]").classList.toggle("on-phone", on);
  document.body.toggleAttribute("data-watching", on); // 2.9.7: the top line's Channels hides
  // meanwhile (an attribute: the class .here is the Watch on this phone button's)
  $("player").hidden = !on;
  for (const toggle of document.querySelectorAll(".where .switch")) {
    toggle.setAttribute("aria-checked", on ? "true" : "false"); // 2.9.7: on, a tap plays here
  }
  if (!on) stopVideo();
}

// How far this phone got in a film or an episode (a live stream has no end): QiTV keeps it as
// the TV keeps its own, so the TV, or the Library's Continue, goes on from there.
const POSITION_MS = 15000;
let positionAt = 0;
let startAt = 0; // where a title goes on (s), until its length is known and it got there
let playing = -1; // the number of QiTV's "play" this one came with: each report says whose it is

function reportPosition(now = false) {
  const video = $("video");
  if (!hereLink || startAt > 0 || !Number.isFinite(video.duration) || video.duration <= 0) return;
  if (!now && Date.now() - positionAt < POSITION_MS) return;
  positionAt = Date.now();
  const report = { t: "pos", ms: Math.round(video.currentTime * 1000), len: Math.round(video.duration * 1000) };
  send(playing >= 0 ? { ...report, p: playing } : report);
}

function watchHandle(handle, num, name) {
  reportPosition(true); // what played here before, kept before it changes
  unlock();
  caption(num, name);
  send({ t: "watch", id: handle, wait: true }); // plays here (2.15: or waits, said here)
}

function startHere() {
  if (navigator.vibrate) navigator.vibrate(8);
  useHere(true);
  unlock();
  caption("", w("opening_here"));
  send({ t: "watch", wait: true }); // what the TV plays, if anything
}

// Why a film (or a recording) doesn't play here (QiTV's films.py, recorded.py and
// remote_controller.py say).
const FILM_WHY = {
  format: "film_format",
  sound: "film_sound",
  relay: "film_relay",
  provider: "film_provider",
  recording: "recording_kept",
  rec_format: "rec_format",
  rec_sound: "rec_sound",
  rec_relay: "rec_relay",
  rec_open: "rec_open",
  elsewhere: "asked_elsewhere", // its question gave way to a newer one: not "Opening…" for ever
  offline: "not_live", // 2.15: a site's channel that isn't live now: it plays here once it is
};

function onPlay(message) {
  const url = typeof message.url === "string" ? message.url : "";
  if (!/^https?:\/\//i.test(url)) {
    const why = FILM_WHY[message.why];
    if (here && why) {
      stopVideo();
      caption("", message.why === "offline" ? `${w(why)} · ${w("plays_when_live")}` : w(why), true);
    } else if (here && !hereLink) caption("", w("pick_here"));
    return;
  }
  if (!here) useHere(true);
  caption(message.num, message.name);
  if (location.protocol === "https:" && url.startsWith("http:")) {
    location.assign(url); // the phone's own player
    return;
  }
  hereLink = url;
  playing = Number.isInteger(message.p) ? message.p : -1;
  $("playerOut").hidden = true;
  startAt = Number(message.start) > 0 ? Number(message.start) : 0; // where it stopped
  positionAt = Date.now(); // the first report in a while, not at 0:00
  const video = $("video");
  video.src = url;
  video.play().catch(() => {}); // the first may wait for a tap on its ▶
}

function onStop() {
  if (!here) return;
  useHere(false);
  note(w("now_on_tv"));
}

function bindHere() {
  for (const toggle of document.querySelectorAll(".where .switch")) {
    toggle.addEventListener("click", () => {
      const phone = !here; // 2.9.7: the switch: on plays here, off on the TV
      if (phone) {
        startHere();
      } else {
        reportPosition(true); // the TV goes on from here
        send({ t: "totv" });
        useHere(false);
      }
    });
  }
  const watch = $("watchHere");
  pressable(watch);
  watch.addEventListener("click", () => {
    closeSheets();
    if (!here) startHere();
  });
  const video = $("video");
  video.addEventListener("loadedmetadata", () => {
    if (startAt > 0 && Number.isFinite(video.duration) && startAt < video.duration) video.currentTime = startAt;
    startAt = 0;
  });
  video.addEventListener("timeupdate", () => reportPosition());
  for (const type of ["pause", "ended"]) video.addEventListener(type, () => reportPosition(true));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") reportPosition(true);
  });
  window.addEventListener("pagehide", () => reportPosition(true));
  $("video").addEventListener("error", () => {
    if (hereLink) $("playerOut").hidden = false; // a stream this browser can't play
  });
  $("playerOut").addEventListener("click", () => {
    if (hereLink) location.assign(hereLink);
  });
}

// ---- 2.15: typing into the TV's text boxes, and Open link ---------------------------------
// QiTV says which of its text boxes the keys type into ("field": its number, its name, its text;
// a secret one only that it is: masked here, its text never sent; Open Link's says "link") or
// that none does ({t: "field"}). The sheet shows while one does: what is typed (or pasted)
// replaces the box's text as it is typed, a moment after the last key (never a burst); Go is
// Enter on the TV (with the text first, when it changed); Done closes it for that box. A box
// that typing would start ("quiet": the channel list's find, Settings' find, the Library's
// search) opens no sheet: the keyboard button in the top line does, as it does for a box Done
// closed. Open link (a QiTV whose hello says "link") opens the TV's Open Link card: the sheet
// comes at once, in the tap, so the phone's keyboard is up, and types into the card's field
// once QiTV names it (no other box); if it never does, the sheet goes.
const TYPE_DEBOUNCE_MS = 250;
const LINK_WAIT_MS = 4000; // Open link's card named by then, or the sheet goes
let box = null; // {id, secret, quiet}: QiTV's box the sheet types into (null: none yet)
let offered = null; // {id, label, secret, text, quiet}: the box the keys type into, sheet closed
let typeTimer = null; // the text still to go
let touched = false; // typed into (a secret box's text is never replaced untouched)
let dismissed = null; // the box Done closed: its sheet stays closed (the keyboard button opens it)
let awaitingLink = false; // Open link tapped: the card's field is on its way
let linkTimer = null;
let typingTv = null; // the TV the boxes are of (another's numbers are other boxes)

function typingShown() {
  return !$("typeSheet").hidden;
}

// The keyboard button: a box the TV's keys type into, the sheet closed.
function drawTypeButton() {
  const button = $("typeButton");
  button.hidden = !offered || typingShown();
  if (offered) button.setAttribute("aria-label", offered.label); // what typing there does
}

// The sheet goes (and the veil, when no other sheet shows).
function hideTyping() {
  if (!typingShown()) return;
  $("typeSheet").hidden = true;
  if (![...document.querySelectorAll(".sheet")].some((sheet) => !sheet.hidden)) {
    $("veil").hidden = true;
    document.body.classList.remove("sheet-open");
  }
}

function sendTyped(go = false) {
  clearTimeout(typeTimer);
  typeTimer = null;
  if (!box) return;
  const message = { t: "type", id: box.id, s: $("typeInput").value };
  if (offered && offered.id === box.id && !box.secret) offered.text = message.s; // as the TV has it
  send(go ? { ...message, go: true } : message);
}

function flushTyped() {
  if (typeTimer !== null) sendTyped();
}

function showTyping(label, secret, text) {
  const input = $("typeInput");
  $("typeLabel").textContent = label;
  input.type = secret ? "password" : "text";
  input.autocomplete = secret ? "new-password" : "off";
  input.value = text;
  touched = false;
  if (!typingShown()) openSheet("typeSheet");
  keepAboveKeyboard();
  drawTypeButton();
  try {
    input.focus({ preventScroll: true }); // the keyboard, where the phone allows it unasked
  } catch {
    // (an older browser's focus takes no options)
  }
}

function stopAwaitingLink() {
  awaitingLink = false;
  clearTimeout(linkTimer);
  linkTimer = null;
}

function onField(message) {
  const id = Number.isInteger(message.id) ? message.id : null;
  if (id === null) {
    box = null; // no box has the keys: closed, nothing more goes
    offered = null;
    clearTimeout(typeTimer);
    typeTimer = null;
    if (!awaitingLink) hideTyping();
    drawTypeButton();
    return;
  }
  if (box && box.id === id) return; // the same box (said again to a phone that came back)
  const secret = message.secret === true;
  const label = typeof message.label === "string" ? message.label : "";
  const text = !secret && typeof message.text === "string" ? message.text : "";
  if (awaitingLink) {
    if (message.link !== true) return; // Open link types into the card's field alone
    flushTyped();
    const typed = touched ? $("typeInput").value : null; // pasted before the card came
    stopAwaitingLink();
    box = { id, secret, quiet: false };
    offered = { id, label, secret, text, quiet: false };
    if (typed === null) {
      showTyping(label, secret, text);
      return;
    }
    $("typeLabel").textContent = label;
    $("typeInput").type = secret ? "password" : "text";
    touched = true;
    sendTyped();
    return;
  }
  flushTyped(); // the box before: its last letters (dropped there, if it is not it any more)
  const quiet = message.quiet === true;
  offered = { id, label, secret, text, quiet };
  const numpad = !$("moreSheet").hidden; // its digits typed into the channel list's find
  // The phone's own search shows (Show on TV opened the TV's), or one of its own fields has the
  // keyboard: the sheet would take it away.
  const field = document.activeElement;
  const own = document.body.dataset.shown === "search" || (field && field !== $("typeInput") && field.matches("input, textarea, select"));
  if (quiet || id === dismissed || numpad || own) {
    if (numpad) dismissed = id;
    if (typingShown()) {
      box = null; // (the box it typed into has the keys no more)
      hideTyping();
    }
    drawTypeButton();
    return;
  }
  box = { id, secret, quiet };
  showTyping(label, secret, text);
}

// The keyboard button: the sheet for the box offered (in the tap: the keyboard comes up).
function openOffered() {
  if (!offered) return;
  dismissed = null;
  box = { id: offered.id, secret: offered.secret, quiet: offered.quiet };
  showTyping(offered.label, offered.secret, offered.secret ? "" : offered.text);
}

function typingClosed() {
  flushTyped();
  if (box) dismissed = box.id;
  box = null;
  stopAwaitingLink();
  touched = false;
  $("typeSheet").style.bottom = "";
  $("typeInput").blur();
  drawTypeButton();
}

// iOS keeps a sheet fixed to the bottom under its keyboard: it rises over it.
function keepAboveKeyboard() {
  const view = window.visualViewport;
  if (!view || !typingShown()) return;
  const covered = Math.max(0, Math.round(window.innerHeight - view.height - view.offsetTop));
  $("typeSheet").style.bottom = covered ? `${covered}px` : "";
}

function openLink() {
  closeSheets(); // the More sheet
  box = null;
  dismissed = null;
  awaitingLink = true;
  showTyping(w("open_link"), false, ""); // in the tap: the keyboard comes up
  clearTimeout(linkTimer);
  linkTimer = setTimeout(() => {
    if (awaitingLink && !box) hideTyping(); // the card never came (a question has the keys)
  }, LINK_WAIT_MS);
  send({ t: "link" });
}

function onTypingHello(message) {
  const can = Array.isArray(message && message.can) ? message.can : [];
  $("openLink").hidden = !can.includes("link"); // an older QiTV can't answer it
  if (typingTv !== app.tvId) dismissed = null; // another TV's numbers are other boxes
  typingTv = app.tvId;
  // A new session: QiTV says again which box has the keys, if one does.
  box = null;
  offered = null;
  stopAwaitingLink();
  clearTimeout(typeTimer);
  typeTimer = null;
  hideTyping();
  drawTypeButton();
}

function bindTyping() {
  const input = $("typeInput");
  input.addEventListener("input", () => {
    touched = true;
    if (!box) return; // Open link's field still on its way: it goes once it is named
    clearTimeout(typeTimer);
    typeTimer = setTimeout(() => sendTyped(), TYPE_DEBOUNCE_MS);
  });
  const go = () => {
    if (!box) return;
    if (touched) sendTyped(true); // the text, then Enter (QiTV's where the box has the keys)
    else if (box.quiet) hideTyping(); // nothing typed where typing would start: nothing to do
    else if (box.secret) tap("ok"); // a password kept as it is: Enter alone
    else sendTyped(true); // the text as it is, then Enter
  };
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault(); // (no submit after it: Go once)
    go();
  });
  $("typeForm").addEventListener("submit", (event) => {
    event.preventDefault();
    go(); // a keyboard whose Go sends no Enter key
  });
  const done = $("typeDone");
  pressable(done);
  done.addEventListener("click", hideTyping);
  new MutationObserver(() => {
    if (!typingShown()) typingClosed();
  }).observe($("typeSheet"), { attributes: true, attributeFilter: ["hidden"] });
  const button = $("openLink");
  pressable(button);
  button.addEventListener("click", openLink);
  const keyboard = $("typeButton");
  pressable(keyboard);
  keyboard.addEventListener("click", openOffered);
  if (window.visualViewport) {
    for (const type of ["resize", "scroll"]) window.visualViewport.addEventListener(type, keepAboveKeyboard);
  }
}

// ---- 2.16: Quit QiTV -----------------------------------------------------------------------
// More's last row (a QiTV whose hello says "quit"): QiTV quits on the computer as its own Quit
// does, once the page asked, as Forget asks: the safe answer first and lit; a tap beside it or a
// swipe quits nothing. While channels record, QiTV's own question follows (Quit stops them).

function confirmQuit() {
  closeSheets(); // the More sheet
  const list = $("menuList");
  list.replaceChildren();
  $("menuTitle").textContent = w("quit_qitv");
  const buttons = el("div", "ask-buttons");
  buttons.append(menuItem(w("cancel"), () => {}, "keep"), menuItem(w("quit"), () => send({ t: "quit" }), "stop"));
  list.append(el("p", "ask-text", w("quit_ask")), buttons);
  openSheet("menuSheet");
}

function onQuitHello(message) {
  const can = Array.isArray(message && message.can) ? message.can : [];
  $("quitApp").hidden = !can.includes("quit"); // an older QiTV can't answer it
}

function bindQuit() {
  const button = $("quitApp");
  pressable(button);
  button.addEventListener("click", confirmQuit);
}

// ---- wiring -------------------------------------------------------------------------------

// A reconnect (the phone slept, the network changed) is a new session: the rows shown carry the
// old one's handles, so what shows comes again (its groups' and genres' keys hold).
let hellos = 0;

function onHello(message) {
  hellos += 1;
  onTypingHello(message); // 2.15
  onQuitHello(message); // 2.16
  onLibraryHello(message); // 2.16
  pictures = !!message && message.door === "home"; // QiTV's pictures come its own way alone
  if (zapping()) zap.reopen(); // the Remote tab's list, on the first hello too
  if (hellos === 1) return; // the first: nothing else is open yet
  if (askId !== null) {
    // The question was the old session's: QiTV no longer waits for this phone's answer (the
    // TV's card still asks). The sheet it came over shows again, as it is now.
    askId = null;
    closeSheets();
    backFromAsk(true);
  }
  if (tracksShown()) send({ t: "get", what: "tracks" }); // its changes come to this session
  const shown = (document.querySelector("[data-screen]:not([hidden])") || {}).dataset;
  const screen = shown ? shown.screen : "";
  if (screen === "guide" || screen === "timetable") {
    show("guide");
    guide.reopen();
  } else if (screen === "library") {
    openLibraryAt(library.level, library.genre, library.title);
  }
}

app.handlers.hello = onHello;
app.handlers.state = onState;
app.handlers.timetable = onTimetable;
app.handlers.timer = onTimer;
app.handlers.results = onResults;
app.handlers.genres = onGenres;
app.handlers.library = onLibrary;
app.handlers.libsources = onLibSources; // 2.16
app.handlers.play = onPlay;
app.handlers.stop = onStop;
app.handlers.ask = onAsk;
app.handlers.unask = onUnask;
app.handlers.cast = onCast;
app.handlers.tracks = onTracks;
app.handlers.field = onField; // 2.15
app.handlers["tab:guide"] = openGuide;
app.handlers["tab:library"] = openLibrary;
app.menuExtras.push(() => {
  const on = store.setting("dpad", "buttons") === "touchpad";
  const item = el("button", "", on ? w("use_buttons") : w("use_touchpad"));
  item.type = "button";
  item.addEventListener("click", () => {
    useTouchpad(!on);
    closeSheets();
  });
  return item;
});

export function install() {
  bindGuide();
  bindTimer();
  bindLibrary();
  bindSearch();
  bindTouchpad();
  useTouchpad(store.setting("dpad", "buttons") === "touchpad");
  bindChannelList();
  bindHere();
  bindRec();
  bindCast();
  bindTracks();
  bindTyping();
  bindQuit();
  setInterval(() => {
    if (current && !document.hidden) drawNow();
    if (recordings.length && !document.hidden) drawRec();
    if (library.section === "recordings" && !document.hidden) tickRecs(); // 2.9.7
  }, 1000);
}
