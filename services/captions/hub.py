"""2.16: our own models' newest files, from their repositories' latest commits on the Hugging Face
Hub (models.HUB_FILES says which files of which repository QiTV reads). No Qt.

`check()` asks the Hub for each repository's latest commit and its files' sizes and sha256 (one
small request each: /api/models/<repo>/revision/main with the files' LFS details) and records
what it says in hub.json (models.record_hub); a download of a model then fetches those files,
checked against that sha256 (models.needed, models.TURKISH_UPDATE_KEY). An answer without every
file QiTV reads there, in LFS (whose sha256 the Hub states), or not well formed, changes nothing:
the models read what they have. It runs
on a worker thread, at most once a day (`due`), and an answer that doesn't come changes nothing
(the models read what they have).
"""

from __future__ import annotations

import logging
from pathlib import Path
import time
from typing import Any, Callable, Optional

from services.captions import models
from services.lazy_import import lazy_module
from services.redact import safe_message
from services.vlc_profile import DEFAULT_USER_AGENT

logger = logging.getLogger(__name__)
requests = lazy_module("requests")

API = models.HUB_SITE + "api/models/{repo}/revision/main"
EVERY_S = 24 * 3600  # how often the Hub is asked
TIMEOUT = (10, 20)  # connect, read (s)


def due(root: Optional[Path] = None, now: Optional[float] = None) -> bool:
    """The Hub wasn't asked in the last day: never, a day ago or more, or at a time ahead of
    the clock."""
    checked = models.read_hub(root)["checked"]
    current = time.time() if now is None else now
    return checked <= 0 or not 0 <= current - checked < EVERY_S


def parse(repo: str, answer: Any) -> Optional[dict]:
    """The Hub's answer for `repo` as a record ({"commit", "files": {path: (size, sha256)}},
    only QiTV's files of it); None when it isn't one."""
    if not isinstance(answer, dict) or not models.is_commit(answer.get("sha")):
        return None
    wanted = set(models.hub_paths(repo))
    files = {}
    siblings = answer.get("siblings")
    for sibling in siblings if isinstance(siblings, list) else ():
        if not isinstance(sibling, dict) or sibling.get("rfilename") not in wanted:
            continue
        lfs = sibling.get("lfs")
        if not isinstance(lfs, dict):
            continue  # not in LFS: no sha256 to check it by
        size, sha = lfs.get("size"), lfs.get("sha256")
        if type(size) is int and size > 0 and models.is_sha256(sha):
            files[sibling["rfilename"]] = (size, sha)
    if set(files) != wanted:
        return None  # a file QiTV reads isn't there as it should be: what's here stays
    return {"commit": answer["sha"], "files": files}


def check(
    root: Optional[Path] = None,
    get: Optional[Callable[..., Any]] = None,
    now: Optional[float] = None,
) -> bool:
    """Ask the Hub for our repositories' latest commits and record them. True when a model's
    files there changed since the last answer. A repository that doesn't answer keeps its last
    record; when none answers, nothing is recorded (it's asked again at the next start)."""
    base = models.captions_root() if root is None else Path(root)
    fetch = get or _get
    repos: dict[str, dict] = {}
    for repo in models.hub_repos():
        try:
            record = parse(repo, fetch(API.format(repo=repo)))
        except Exception as error:  # offline, the Hub down, an answer that isn't JSON
            logger.info(
                "AI captions: %s's latest files were not looked up (%s)", repo, safe_message(error)
            )
            continue
        if record is None:
            logger.warning("AI captions: the Hub's answer for %s was not understood", repo)
            continue
        repos[repo] = record
    if not repos:
        return False
    changed = models.record_hub(base, time.time() if now is None else now, repos)
    if changed:
        for repo, record in repos.items():
            logger.info(
                "AI captions: %s's latest commit is %s (%d of QiTV's files there)",
                repo,
                record["commit"][:8],
                len(record["files"]),
            )
    return changed


def _get(url: str) -> Any:
    response = requests.get(
        url,
        params={"blobs": "true"},
        headers={"User-Agent": DEFAULT_USER_AGENT},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()
