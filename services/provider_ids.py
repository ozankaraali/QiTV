"""Which provider an item came from (QiTV 2.1, mixed providers).

Every catalog item carries its provider's name under PROVIDER_KEY, so channels, films and
episodes from several providers can share one list and still play, favorite and resume at
the right one.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from services.i18n import N_, translate

PROVIDER_KEY = "_provider"
ALL_PROVIDERS = "@all"
# The source that mixes every provider, as it is named: shown with translate().
ALL_PROVIDERS_TITLE = N_("All providers")
# Plan 4: the links opened with Open Link, kept in network_streams.json (never a provider of
# the list): what their items are stamped with when no configured account owns them.
NETWORK_PROVIDER = "@network"
# i18n: the links opened with File → Open Link…, kept to play again (a list's name)
NETWORK_TITLE = N_("Network streams")

_GROUP_SEPARATOR = "\x1f"


def provider_of(item: dict) -> str:
    """The provider an item came from; "" when it is not stamped."""
    return str(item.get(PROVIDER_KEY) or "")


def id_is_place(item: Mapping[str, Any]) -> bool:
    """Whether `item`'s id is only its place in a playlist, not its provider's own number for
    it: the playlist reader counts the channels as it reads them (services.m3u), so the id is
    another channel's once the provider adds or removes a line above it. Such an item carries
    its `group` (the reader's field, None without a group title; a provider's API gives none:
    theirs are `tv_genre_id` and `category_id`) and a whole number for an id (a radio
    directory's station has the directory's own id, a text). What is kept across loads of the
    list (a hidden channel, a scheduled recording, the history) tells such a channel by its
    address."""
    key = item.get("id")
    return "group" in item and isinstance(key, int) and not isinstance(key, bool)


def provider_title(name: str) -> str:
    """A provider's name as a row shows it: Network streams' in the active language."""
    return translate(NETWORK_TITLE) if name == NETWORK_PROVIDER else name


def stamp(items: Iterable[dict], provider: str) -> None:
    """Mark items as coming from `provider`, in place (an earlier stamp is overwritten)."""
    for item in items:
        item[PROVIDER_KEY] = provider


def with_provider(item: dict, provider: str) -> dict:
    """A stamped shallow copy: history and search results keep the stored item untouched."""
    copy = dict(item)
    copy[PROVIDER_KEY] = provider
    return copy


def mixed_group_id(provider: str, group_id: str) -> str:
    """One group of one provider inside a list that mixes providers."""
    return f"{provider}{_GROUP_SEPARATOR}{group_id}"


def split_group_id(key: str) -> tuple[str, str]:
    """(provider, group id) of a mixed group id; ("", key) for an ordinary one."""
    provider, separator, group_id = key.partition(_GROUP_SEPARATOR)
    if not separator:
        return "", key
    return provider, group_id
