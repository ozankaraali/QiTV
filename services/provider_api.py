import logging
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from services.redact import redact_url, safe_exc
from services.vlc_profile import DEFAULT_USER_AGENT

logger = logging.getLogger(__name__)

# Some panels' proxies answer the requests library's own agent ("python-requests/…") with
# 403: every provider request names the player the streams already go out as.
CLIENT_HEADERS = {"User-Agent": DEFAULT_USER_AGENT}


def base_from_url(url: str) -> str:
    """Extract base 'scheme://netloc' from a URL string."""
    try:
        # Avoid external dependency; simple split
        scheme_sep = url.find("://")
        if scheme_sep == -1:
            return url
        scheme = url[:scheme_sep]
        rest = url[scheme_sep + 3 :]
        netloc = rest.split("/", 1)[0]
        return f"{scheme}://{netloc}"
    except Exception as e:
        logger.warning("Failed to parse base from URL %s: %s", redact_url(url), safe_exc(e))
        return url


# The hosts ("host:port" of their HTTP address) that answered only over HTTP this run: they
# are asked over HTTP from then on (2.7.1: HTTPS is chosen by what answers).
_http_only: set[str] = set()


def _http_host(url: str) -> str:
    """`url`'s "host:port" when it is an HTTP address (80 when it names none), else ""."""
    try:
        parts = urlsplit(url.strip())
        if parts.scheme.lower() != "http" or not parts.hostname:
            return ""
        return f"{parts.hostname}:{parts.port or 80}"
    except ValueError:
        return ""


def remember_http_only(url: str) -> None:
    """The host of the HTTP address `url` did not answer over HTTPS: for the rest of the run
    it is asked over HTTP at once."""
    host = _http_host(url)
    if host:
        _http_only.add(host)


def known_http_only(url: str) -> bool:
    """Whether the host of the HTTP address `url` answered only over HTTP this run."""
    host = _http_host(url)
    return bool(host) and host in _http_only


def portal_http_only(provider: Mapping[str, Any]) -> bool:
    """Whether `provider` is an STB portal that answered only over HTTP this run (2.8.1): its
    links are asked over HTTP too, as an Xtream panel's, whatever host they name."""
    if str(provider.get("type") or "").upper() != "STB":
        return False
    return known_http_only(str(provider.get("url") or ""))


_LOCAL_HOSTS = ("localhost", "::1")


def stb_link_shape(link: str, portal: str) -> str:
    """What a portal's stream link is, for the log (2.8.1: why a portal's channels fail to open
    is read there): its scheme, whether it is on the portal's host, another, or this computer,
    its port, its path's length and ending, and the names of what it asks for (the empty ones
    named again). Never a host name, a path's words or a value."""
    try:
        parts = urlsplit(link.strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return "no address"
    if parts.scheme.lower() not in ("http", "https") or not host:
        return "no address"
    try:
        portal_host = (urlsplit(portal).hostname or "").lower()
    except ValueError:
        portal_host = ""
    if host in _LOCAL_HOSTS or host.startswith("127."):
        where = f"this computer ({host})"
    elif host == portal_host:
        where = "the portal's host"
    else:
        where = "another host"
    words = [w for w in parts.path.split("/") if w]
    ending = words[-1].rsplit(".", 1) if words else []
    path = f"a path of {len(words)} part{'' if len(words) == 1 else 's'} " + (
        f"ending in .{ending[1].lower()[:8]}" if len(ending) == 2 else "without an extension"
    )
    query = parse_qsl(parts.query, keep_blank_values=True)
    names = [name[:24] for name, _value in query]
    empty = [name[:24] for name, value in query if not value]
    shape = (
        f"{parts.scheme.lower()}, {where}, "
        f"{f'port {port}' if port else 'its default port'}, {path}, "
        f"asking {', '.join(names) if names else 'nothing'}"
    )
    return shape + (f" (empty: {', '.join(empty)})" if empty else "")


# A command's first word that names how a set-top box plays it (any other is "a word").
_PLAYER_WORDS = frozenset({"ffmpeg", "ffrt", "ffrt2", "ffrt3", "ffrt4", "auto"})


def stb_command_has_number(cmd: str) -> bool:
    """Whether a portal's command for a channel or title names its number: in its address's
    path (a box's placeholder, …/ch/<number>_, 2.8.3) or as its `stream` (a play link that
    some portals list as the command itself, 2.8.4)."""
    words = str(cmd or "").split()
    try:
        parts = urlsplit(words[-1]) if words else None
        query = parse_qsl(parts.query, keep_blank_values=True) if parts else []
    except ValueError:
        return False
    if parts is None:
        return False
    named = any(name == "stream" and any(c.isdecimal() for c in value) for name, value in query)
    return named or any(c.isdecimal() for c in parts.path)


def stb_command_link(cmd: str, portal: str) -> str:
    """The address of a portal's command when it plays as it is: on a server (not a box's
    `localhost` placeholder, unless the portal is there itself) and not naming an empty
    `stream`; "" otherwise. Some portals list each channel's play link as its command, and
    make one naming no channel of it when asked for a link (2.8.4): that listed link plays."""
    words = str(cmd or "").split()
    address = words[-1] if words else ""
    try:
        parts = urlsplit(address)
        host = (parts.hostname or "").lower()
        portal_host = (urlsplit(portal).hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""
    placeholder = (host in _LOCAL_HOSTS or host.startswith("127.")) and host != portal_host
    if placeholder or stb_link_names_no_stream(address):
        return ""
    return address


def stb_command_shape(cmd: str, portal: str) -> str:
    """A portal's command, for the log (2.8.3): its player's word, its address as
    `stb_link_shape` says it, and whether it holds a number. Never a value."""
    words = str(cmd or "").split()
    if not words:
        return "empty"
    lead = words[0].lower() if len(words) > 1 else ""
    player = f"{lead if lead in _PLAYER_WORDS else 'a word'} " if lead else ""
    number = "a number in it" if stb_command_has_number(cmd) else "no number in it"
    return f"{player}{stb_link_shape(words[-1], portal)}, {number}"


def stb_commands_summary(channels: Any, portal: str) -> str:
    """How many of a portal's channels have a number in their command, and the shape of one
    without (`stb_command_shape`), for the log (2.8.3)."""
    total = numbered = 0
    without = ""
    for channel in channels:
        if not isinstance(channel, dict):
            continue
        total += 1
        cmd = str(channel.get("cmd") or "")
        if stb_command_has_number(cmd):
            numbered += 1
        elif not without:
            without = stb_command_shape(cmd, portal)
    text = f"{total} channel{'' if total == 1 else 's'}, {numbered} with a number in its command"
    return text + (f"; one without: {without}" if without else "")


def stb_link_names_no_stream(link: str) -> bool:
    """Whether a portal's link asks for a `stream` it leaves empty: a link to nothing, which
    its server closes at once (what a portal makes of a command without a number, 2.8.3)."""
    try:
        query = parse_qsl(urlsplit(link.strip()).query, keep_blank_values=True)
    except ValueError:
        return False
    return any(name == "stream" and not value.strip() for name, value in query)


def https_fallback_candidates(url: str, prefer_https: bool) -> List[str]:
    """Return the URLs to try in order: the HTTPS form first when it is preferred (and its
    host has not answered only over HTTP this run)."""
    if prefer_https and url.startswith("http://") and not known_http_only(url):
        return ["https://" + url[len("http://") :], url]
    return [url]


def stb_portal_base(url: str, prefer_https: bool = False) -> str:
    """Reduce an STB portal URL to 'scheme://netloc', upgrading http when HTTPS is preferred
    (and the portal has not answered only over HTTP this run)."""
    parts = urlsplit(url)
    upgrade = prefer_https and parts.scheme == "http" and not known_http_only(url)
    scheme = "https" if upgrade else parts.scheme
    return f"{scheme}://{parts.netloc}"


_STALKER_PATH = "/stalker_portal"


def stb_api_base(url: str, prefer_https: bool = False) -> str:
    """Where an STB portal's API is (`<base>/portal.php`, `<base>/server/load.php`): the
    sign-in and every later request (lists, links, guide) ask there (2.8.12: the sign-in
    asked under the address as saved, "…/c//portal.php" for a pasted "…/c/" link, and the
    rest at the server's root). It is `stb_portal_base`, with the path up to a
    "/stalker_portal" in it kept (where such a portal is installed); a "/c/" (the box's
    page) and any other path are not part of it. An address without a scheme stays as it
    is, its trailing slashes dropped."""
    text = url.strip()
    if "://" not in text:
        return text.rstrip("/")
    path = urlsplit(text).path
    found = path.lower().find(_STALKER_PATH)
    kept = path[: found + len(_STALKER_PATH)] if found >= 0 else ""
    return stb_portal_base(text, prefer_https) + kept


def stb_endpoint(base: str) -> str:
    """Return the STB load.php endpoint given a base host URL."""
    return f"{base}/server/load.php"


def stb_create_link_url(
    base: str, content_type: str, cmd: str, *, is_episode: bool = False, series: Any = None
) -> str:
    """Build the STB create_link URL that resolves an item's cmd into a playable link.

    Episodes are requested as VOD with their episode number in ``series``. Unlike
    :func:`stb_request_url`, ``cmd`` keeps '/' unescaped and ``series`` is passed as-is,
    matching what portals have always received from this client.
    """
    if is_episode:
        link_type = "vod" if content_type == "series" else content_type
        series_query = f"&series={series}"
    else:
        link_type = content_type
        series_query = ""
    return (
        f"{stb_endpoint(base)}?type={link_type}&action=create_link"
        f"&cmd={quote(cmd)}{series_query}&JsHttpRequest=1-xml"
    )


def stb_archive_link_url(base: str, programme_id: str) -> str:
    """Build the STB create_link URL of a programme's recording in the portal's archive
    (catch-up): `type=tv_archive` with `cmd` "auto /media/<programme id>.mpg", and the other
    parameters as set-top boxes send them (an empty `series` and `forced_storage`,
    `disable_ad=0`, `download=0`). Its answer's `js.cmd` is the link, as a channel's is.

    Some portals also take a `position` (seconds into the programme): it is not sent, the
    player seeks within the recording instead, which every portal's link allows.
    """
    cmd = quote(f"auto /media/{programme_id}.mpg")
    return (
        f"{stb_endpoint(base)}?type=tv_archive&action=create_link&cmd={cmd}"
        "&series=&forced_storage=&disable_ad=0&download=0&JsHttpRequest=1-xml"
    )


def stb_request_url(
    base: str, content_type: str, action: str, params: Optional[Dict[str, str]] = None
) -> str:
    """Build a full STB request URL with consistent query encoding and required flags.

    Always appends JsHttpRequest flag. The 'params' dictionary is URL-encoded
    using RFC 3986 quoting (spaces as %20, not '+').
    """
    query = {"type": content_type, "action": action}
    if params:
        query.update(params)
    query["JsHttpRequest"] = "1-xml"
    # urlencode will quote parameter values; use RFC 3986 quoting via quote
    return f"{stb_endpoint(base)}?{urlencode(query, doseq=True, quote_via=quote)}"


# -----------------------------
# Xtream Codes helpers (Player API v2)
# -----------------------------


# What a server address may end in besides the path the panel is served under: an API file.
_XTREAM_FILES = ("player_api.php", "get.php", "xmltv.php", "panel_api.php")


def _ensure_base(url: str) -> str:
    """Normalize an Xtream server address to its base, 'scheme://host[:port][/path]'.

    Accepts 'domain:8080', 'http://domain:8080/', 'https://domain/player_api.php?…' and
    the like. A panel served under a path ('http://domain/xc') keeps it: its API and
    streams are under it. An address without one (most saved providers) gives
    'scheme://host[:port]' as before; an API file pasted with it ('…/player_api.php',
    'get.php', …), a trailing slash, a query or a fragment are dropped.
    """
    try:
        url = url.strip()
        if "://" not in url:
            # Default to http if scheme not provided; auth may instruct https later
            url = f"http://{url}"
        parts = urlsplit(url)
        segments = [s for s in parts.path.split("/") if s]
        if segments and segments[-1].lower() in _XTREAM_FILES:
            segments.pop()
        base = f"{parts.scheme}://{parts.netloc}"
        return f"{base}/{'/'.join(segments)}" if segments else base
    except Exception:
        return url


# This session's saved addresses with a path whose panel answered at its server's root instead
# (a stray path, 'http://host:8080/c/', that 2.2.0 and older cut off), by their base.
_answered_at_root: Dict[str, str] = {}


def xtream_base(url: str) -> str:
    """An Xtream server address's base: where its API files and streams are (its server's root
    once the panel answered there instead of under the address's path)."""
    base = _ensure_base(url)
    return _answered_at_root.get(base, base)


def xtream_sign_in_bases(url: str) -> List[str]:
    """Where to ask the panel of the address `url`, in order: its base, then, when that has a
    path, the server's root, once (`xtream_elsewhere`; `remember_xtream_root` when the root
    answers)."""
    base = xtream_base(url)
    root = base_from_url(base)
    return [base, root] if root != base else [base]


def xtream_elsewhere(response: Any) -> bool:
    """Whether a Player API answer under an address's path says the panel is not there: a 404,
    or a body that is not the API's JSON (a web server's page)."""
    if response.status_code == 404:
        return True
    if not response.content:
        return False
    try:
        response.json()
    except ValueError:
        return True
    return False


def remember_xtream_root(url: str, root: str) -> None:
    """The panel of the address `url` answered at its server's `root`: every address built for
    it uses the root from now on (this session)."""
    base = _ensure_base(url)
    if root != base and _answered_at_root.get(base) != root:
        _answered_at_root[base] = root
        logger.info(
            "The Xtream panel did not answer under its address's path but at its server's root;"
            " the root is used."
        )


def _xtream_path(url: str) -> str:
    """The path an Xtream server address's panel is served under ('/xc'), or ''."""
    return urlsplit(xtream_base(url)).path


def _build_xtream_url(
    base: str,
    endpoint: str,
    username: str,
    password: str,
    extra: Optional[Dict[str, str]] = None,
) -> str:
    """Build an Xtream Codes URL with consistent query encoding.

    All Xtream URLs follow the pattern: {base}/{endpoint}?username=U&password=P[&extra...]
    This factory centralizes URL construction and query encoding.
    """
    base = xtream_base(base)
    query = {"username": username, "password": password}
    if extra:
        query.update(extra)
    return f"{base}/{endpoint}?{urlencode(query, doseq=True, quote_via=quote)}"


def xtream_player_api_url(
    base: str,
    username: str,
    password: str,
    action: Optional[str] = None,
    extra: Optional[Dict[str, str]] = None,
) -> str:
    """Build a Player API URL.

    Example: {base}/player_api.php?username=U&password=P[&action=...]
    """
    params = {}
    if action:
        params["action"] = action
    if extra:
        params.update(extra)
    return _build_xtream_url(base, "player_api.php", username, password, params or None)


def xtream_signed_in(body: Any) -> bool:
    """Whether a Player API sign-in reply (no action) accepted the account.

    ``body`` is the parsed JSON, or None when the panel sent no JSON (some answer a
    wrong password with an empty 513). An accepted reply looks like:
    {"user_info": {"auth": 1, "status": "Active", "exp_date": "1794855950", ...},
     "server_info": {...}}
    A refused one is {"user_info": {"auth": 0}}, [] or None, depending on the panel.
    Verified means the account can watch: an expired, banned or disabled one is refused.
    """
    user_info = body.get("user_info") if isinstance(body, dict) else None
    if not isinstance(user_info, dict) or str(user_info.get("auth", "")).strip() != "1":
        return False
    status = str(user_info.get("status") or "Active").strip()
    return status.lower() == "active"


def xtream_choose_resolved_base(
    server_info: Dict[str, str], input_base: Optional[str] = None
) -> str:
    """Choose the correct base from Player API server_info payload.

    Respect the scheme of the address the panel answered at (never upgraded to HTTPS here:
    `xtream_https_bases` gives where to ask it over HTTPS, and only an answer there makes a
    base HTTPS). If no input_base is given, use the panel-advertised server_protocol.

    This avoids forcing HTTPS on providers that only serve HTTP or present
    self-signed certificates.
    """
    try:
        host = (server_info.get("url") or "").strip()
        if not host:
            return ""
        if input_base and _xtream_path(input_base):
            # A panel under a path sits behind a web server it doesn't know of: the host
            # and port it advertises are its own, not that server's. The user's address is
            # where its API and streams are.
            return xtream_base(input_base)

        # Determine preferred scheme from input_base if provided
        preferred_scheme = None
        preferred_port = None
        if input_base:
            try:
                b = base_from_url(_ensure_base(input_base))  # scheme://netloc
                scheme_sep = b.find("://")
                if scheme_sep != -1:
                    preferred_scheme = b[:scheme_sep]
                    netloc = b[scheme_sep + 3 :]
                    if ":" in netloc:
                        preferred_port = netloc.split(":", 1)[1]
            except Exception:
                pass

        # The answering address's scheme; the panel-advertised protocol without one
        scheme = (preferred_scheme or server_info.get("server_protocol") or "http").strip()

        # Choose port based on chosen scheme, prioritizing user's input port
        if preferred_port:
            port = preferred_port
        elif scheme == "https":
            # Prefer https_port only when scheme is explicitly https
            port = (
                str(server_info.get("https_port") or "").strip()
                or str(server_info.get("port") or "").strip()
            )
        else:
            port = str(server_info.get("port") or "").strip()

        # Omit standard ports
        if (scheme == "https" and port in ("", "443", "0")) or (
            scheme == "http" and port in ("", "80", "0")
        ):
            return f"{scheme}://{host}"
        return f"{scheme}://{host}:{port}"
    except Exception:
        # Fallback to empty; caller should handle
        return ""


def xtream_https_bases(base: str, server_info: Any) -> List[str]:
    """Where the panel signed in at the HTTP `base` may answer over HTTPS, in order: on the
    HTTPS port its sign-in advertises (`server_info`), then on `base`'s own port (443 for
    80); none when `base` is HTTPS already. A panel under a path keeps it."""
    parts = urlsplit(base)
    if parts.scheme != "http" or not parts.hostname:
        return []
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    info = server_info if isinstance(server_info, dict) else {}
    advertised = str(info.get("https_port") or "").strip()
    ports = [advertised] if advertised.isdecimal() and advertised != "0" else []
    ports.append("" if parts.port in (None, 80) else str(parts.port))
    bases: List[str] = []
    for port in ports:
        netloc = host if port in ("", "443") else f"{host}:{port}"
        candidate = urlunsplit(("https", netloc, parts.path, "", ""))
        if candidate not in bases:
            bases.append(candidate)
    return bases


def xtream_xmltv_url(base: str, username: str, password: str) -> str:
    """Build the XMLTV EPG URL for Xtream providers.

    Returns full EPG list for all streams in XMLTV format.
    Example: {base}/xmltv.php?username=U&password=P
    """
    return _build_xtream_url(base, "xmltv.php", username, password)


def xtream_stream_url(
    base: str, kind: str, username: str, password: str, stream_id: Any, ext: str
) -> str:
    """A stream's address on an Xtream panel: {base}/{kind}/{username}/{password}/{id}.{ext},
    `kind` being live, movie or series (an episode)."""
    return f"{base}/{kind}/{username}/{password}/{stream_id}.{ext}"


def xtream_hls(url: str, username: str, password: str) -> str:
    """An Xtream channel's MPEG-TS address (`{base}/live/{username}/{password}/{id}.ts`) as the
    HLS one the panel serves beside it (`….m3u8`), which a phone's browser plays; any other
    address as it is."""
    parts = urlsplit(url)
    marker = f"/live/{username}/{password}/"
    at = parts.path.find(marker) if username and password else -1
    if at < 0:
        return url
    stem, dot, ext = parts.path[at + len(marker) :].rpartition(".")
    if not dot or ext.lower() != "ts" or not stem or "/" in stem:
        return url
    return urlunsplit(parts._replace(path=f"{parts.path[: at + len(marker)]}{stem}.m3u8"))
