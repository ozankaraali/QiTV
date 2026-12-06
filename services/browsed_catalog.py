"""What one page (the TV, the Library) browses: the catalog of the provider it shows.

QiTV 2.1 keeps one `CatalogService` per provider behind the `Catalogs` hub. A `BrowsedCatalog`
has the interface the screens already use and forwards it to the catalog of its page's
source, so the screens need not know there are several. Each page keeps its own source
(`selected_provider_name` for the TV, `library_provider_name` for the Library).

Signals come from the catalog of the current source only; `linkReady` and `linkFailed` come
from the hub, whichever provider an item belongs to.
"""

from __future__ import annotations

from datetime import datetime, tzinfo
import logging
from typing import Any, Callable, Optional, cast

from PySide6.QtCore import QObject, QTimer, Signal

from services.catalog import ALL_GROUP_ID, PROVIDER_LOADING_MESSAGE, CatalogService, Group
from services.catalogs import Catalogs
from services.epg_view import Programme
from services.i18n import N_
from services.parental import Parental
from services.provider_ids import (
    ALL_PROVIDERS,
    mixed_group_id,
    provider_of,
    split_group_id,
)
from services.provider_types import is_media_server
from services.redact import safe_message

logger = logging.getLogger(__name__)

# The signals of a catalog that its views re-emit while it is their source.
FORWARDED_SIGNALS = (
    "providerReady",
    "providerFailed",
    "sectionReady",
    "sectionFailed",
    "groupReady",
    "groupFailed",
    "epgReady",
    "seasonsReady",
    "seasonsFailed",
    "episodesReady",
    "episodesFailed",
)

# content_version() mixes in how often the source changed: two catalogs count versions apart.
_EPOCH_SHIFT = 32
_VERSION_MASK = (1 << _EPOCH_SHIFT) - 1
_TYPED_PROVIDERS = ("STB", "XTREAM")  # providers with movies and series besides live TV


class BrowsedCatalog(QObject):
    providerReady = Signal(str)
    providerFailed = Signal(str, str)
    sectionReady = Signal(str)
    sectionFailed = Signal(str, str)
    groupReady = Signal(str, str)
    groupFailed = Signal(str, str, str)
    epgReady = Signal()
    seasonsReady = Signal(str)
    seasonsFailed = Signal(str, str)
    episodesReady = Signal(str, str)
    episodesFailed = Signal(str, str, str)
    linkReady = Signal(int, str)
    linkFailed = Signal(int, str)

    def __init__(
        self,
        catalogs: Catalogs,
        config,
        *,
        source_key: str,
        all_key: str,
        mix_key: str = "",
        parent: Optional[QObject] = None,
    ):
        """`source_key` names the config setting that holds this page's provider and
        `all_key` the one that says it shows every provider (not used before 2.1's mixed
        pages). An empty `library_provider_name` means the selected provider. `mix_key` (2.8,
        the Library's) names the one that lists the providers its all mode mixes (empty:
        every one); without it all mode mixes every provider."""
        super().__init__(parent)
        self._catalogs = catalogs
        self.config = config
        self._source_key = source_key
        self._all_key = all_key
        self._mix_key = mix_key
        self._attached: dict[str, CatalogService] = {}
        self._epoch = 0
        # What all mode builds from the providers' lists, kept against their content versions:
        # ("groups"/"all", section) -> (versions, value). 200,000 channels are joined once.
        self._memo: dict[tuple[str, str], tuple[tuple, Any]] = {}
        self._seen_source = self._shown()
        # Why a provider's list of a section last failed to load, by (provider, section): the
        # mixed lists say it under the provider's heading while it has no groups.
        self._section_errors: dict[tuple[str, str], str] = {}
        # Providers whose setup failed: a list moving in all mode doesn't sign them in again
        # nor asks for their lists (the user asks: picking it, a refresh, or choosing All again).
        self._failed: set[str] = set()
        self._forwarding = ""  # the provider whose signal is being re-emitted (forwarding_from)
        catalogs.linkReady.connect(self.linkReady)
        catalogs.linkFailed.connect(self.linkFailed)
        catalogs.catalogCreated.connect(self._attach)
        catalogs.providersChanged.connect(self._on_providers_changed)
        for name in catalogs.created():
            self._attach(name)

    # --- the source ------------------------------------------------------------------
    def source(self) -> str:
        """The provider this page shows now (ALL_PROVIDERS when it mixes every provider)."""
        return ALL_PROVIDERS if self.all_providers() else self._single_source()

    def _single_source(self) -> str:
        """The provider this page shows when it shows one: its setting if that provider
        exists, else the first one (as a missing selection always fell back); "" when there
        are none. In all mode it is the provider the page returns to."""
        names = self._catalogs.names()
        wanted = str(getattr(self.config, self._source_key, "") or "")
        if not wanted and self._source_key != "selected_provider_name":
            wanted = str(self.config.selected_provider_name or "")
        if wanted in names:
            return wanted
        return names[0] if names else ""

    def all_providers(self) -> bool:
        """Whether the page mixes every provider."""
        return bool(getattr(self.config, self._all_key, False))

    def mixed_names(self) -> list[str]:
        """The providers all mode mixes, in Settings order: the ones the mix lists (2.8), or
        every one (a mix of fewer than two that are still in the list is every one)."""
        names = self._catalogs.names()
        chosen = getattr(self.config, self._mix_key, None) if self._mix_key else None
        wanted = set(chosen) if isinstance(chosen, list) else set()
        mixed = [name for name in names if name in wanted]
        return mixed if len(mixed) >= 2 else names

    def select_mix(self, names: list[str]) -> None:
        """Show these providers mixed (2.8, the Library's ticks): one is that provider alone,
        all of them (or none) is every provider."""
        wanted = set(names)
        chosen = [name for name in self._catalogs.names() if name in wanted]
        if len(chosen) == 1:
            self.select_provider(chosen[0])
            return
        everyone = len(chosen) == len(self._catalogs.names()) or not chosen
        if self._mix_key:
            setattr(self.config, self._mix_key, [] if everyone else chosen)
            self._save_choice()
        self._memo.clear()
        self._select_all(False)

    def shown_providers(self) -> set[str]:
        """The providers this page lists (Settings must not drop their catalogs): those it
        mixes in all mode, else its own."""
        if self.all_providers():
            return set(self.mixed_names())
        source = self._single_source()
        return {source} if source else set()

    def _on_providers_changed(self) -> None:
        """Settings edited the provider list: in all mode the page lists every provider, so a
        new one, or one rebuilt with its new settings, is set up (its lists join the others).
        The catalogs the hub dropped are let go, and what was built from them."""
        created = set(self._catalogs.created())
        for name in [n for n in self._attached if n not in created]:
            del self._attached[name]
        self._memo.clear()
        if self.all_providers():
            for name in self.mixed_names():
                self._catalogs.ensure(name)

    def catalog_for(self, item: dict) -> CatalogService:
        """The catalog an item came from (an unstamped item belongs to the source); KeyError
        when that provider is no longer in the list."""
        return self._catalogs.catalog(provider_of(item) or self._single_source())

    @property
    def catalogs(self) -> Catalogs:
        return self._catalogs

    def _for(self, item: dict) -> Optional[CatalogService]:
        """The catalog of an item's provider, None when that provider is gone."""
        name = provider_of(item) or self._single_source()
        if not name or name not in self._catalogs.names():
            return None
        return self._catalogs.catalog(name)

    def _cat(self, *, ensure: bool = False) -> Optional[CatalogService]:
        """The catalog of the single provider (in all mode, the one the page returns to)."""
        name = self._single_source()
        if not name:
            return None
        if ensure:
            self._catalogs.ensure(name)
        return self._catalogs.catalog(name)

    @property
    def provider_manager(self):
        """The ProviderManager of the provider shown (the registry when there is none)."""
        catalog = self._cat()
        return catalog.provider_manager if catalog is not None else self._catalogs.registry

    @property
    def epg_manager(self):
        catalog = self._cat()
        return catalog.epg_manager if catalog is not None else None

    # --- signals ---------------------------------------------------------------------
    def _attach(self, name: str) -> None:
        catalog = self._catalogs.catalog(name)
        if self._attached.get(name) is catalog:
            return
        self._attached[name] = catalog
        # A new catalog (a provider added, or rebuilt after an edit) counts its content
        # versions afresh: the mixed lists built before must not match them by chance.
        self._memo.clear()
        for signal_name in FORWARDED_SIGNALS:
            getattr(catalog, signal_name).connect(self._forwarder(name, signal_name))

    def _forwarder(self, name: str, signal_name: str) -> Callable[..., None]:
        def forward(*args: Any) -> None:
            self._note_section_state(name, signal_name, args)
            if self.all_providers():
                args = self._mixed_args(name, signal_name, args)
            elif self.source() != name and signal_name != "epgReady":
                return  # (a guide in use is repainted whichever provider the list shows)
            previous, self._forwarding = self._forwarding, name
            try:
                getattr(self, signal_name).emit(*args)
            finally:
                self._forwarding = previous

        return forward

    def forwarding_from(self) -> str:
        """The provider whose signal the page is re-emitting now ("" between them): in all
        mode a slot can tell whose list it hears about."""
        return self._forwarding

    def _note_section_state(self, name: str, signal_name: str, args: tuple) -> None:
        if signal_name == "sectionFailed" and args[1] != PROVIDER_LOADING_MESSAGE:
            self._section_errors[(name, args[0])] = str(args[1])
        elif signal_name == "sectionReady":
            self._section_errors.pop((name, args[0]), None)
        elif signal_name == "providerFailed":
            self._failed.add(name)
        elif signal_name == "providerReady":
            self._failed.discard(name)
            for key in [k for k in self._section_errors if k[0] == name]:
                del self._section_errors[key]

    def section_error(self, name: str, section: str) -> str:
        """Why provider `name`'s list of `section` last failed to load ("": it did not, or
        it was set up again since)."""
        return self._section_errors.get((name, section), "")

    @staticmethod
    def _mixed_args(name: str, signal_name: str, args: tuple) -> tuple:
        """A provider's group ids are mixed ids in a list that mixes providers."""
        if signal_name in ("groupReady", "groupFailed"):
            section, group_id, *rest = args
            if group_id != ALL_GROUP_ID:
                group_id = mixed_group_id(name, group_id)
            return (section, group_id, *rest)
        return args

    # --- providers -------------------------------------------------------------------
    def provider_names(self) -> list[str]:
        return self._catalogs.names()

    def current_provider(self) -> dict:
        if self.all_providers():
            return {"name": ALL_PROVIDERS, "type": "ALL"}
        catalog = self._cat()
        return catalog.current_provider() if catalog is not None else {}

    def current_provider_name(self) -> str:
        if self.all_providers():
            return ALL_PROVIDERS
        catalog = self._cat()
        return catalog.current_provider_name() if catalog is not None else ""

    def provider_entry(self, name: str) -> dict:
        """The settings of any provider by name (KeyError when it is not in the list)."""
        return self._catalogs.provider(name)

    def max_connections_of(self, name: str) -> Optional[int]:
        """What provider `name` reported as its simultaneous streams (None: unknown)."""
        return self._catalogs.max_connections(name)

    def archive_zone_of(self, name: str) -> Optional[tzinfo]:
        """The time zone provider `name`'s archive addresses are in (catch-up; None: not
        known)."""
        return self._catalogs.archive_zone(name)

    def xtream_zone_at(self, host: str) -> Optional[tzinfo]:
        """The time zone of a signed-in provider whose streams are at `host` (catch-up)."""
        return self._catalogs.xtream_zone_at(host)

    def catchup_source_of(self, name: str) -> str:
        """Provider `name`'s playlist-wide catch-up template ("" for none)."""
        return self._catalogs.catchup_source(name)

    def sign_in_again(self, name: str) -> None:
        """Sign provider `name` in again: a link asked next waits for it (an STB retry)."""
        self._failed.discard(name)
        self._catalogs.sign_in_again(name)

    def provider_type(self) -> str:
        if self.all_providers():
            return "ALL"
        catalog = self._cat()
        return catalog.provider_type() if catalog is not None else ""

    def _shown(self) -> object:
        """What the page lists: its provider, or the providers it mixes (2.8.1: another mix of
        as many providers is another list, whatever their versions add up to)."""
        if self.all_providers():
            return (ALL_PROVIDERS, *self.mixed_names())
        return self.source()

    def content_version(self) -> int:
        shown = self._shown()
        if shown != self._seen_source:
            self._seen_source = shown
            self._epoch += 1
        # 2.8: hiding or showing what is hidden changes the lists (2.9.1: tidying them too)
        hidden = self._hidden_state() << 2 * _EPOCH_SHIFT
        if self.all_providers():
            return hidden + (self._epoch << _EPOCH_SHIFT) + self._all_version()
        catalog = self._cat()
        return (
            hidden
            + (self._epoch << _EPOCH_SHIFT)
            + (catalog.content_version() if catalog is not None else 0)
        )

    def parental_state(self) -> int:
        """What parental controls hide now, and the groups hidden to tidy the lists (changes as
        content_version() does with them): a Library list worked out under another state is
        never shown meanwhile."""
        return self._hidden_state()

    def _hidden_state(self) -> int:
        guard = self._parental()
        tidy = getattr(self._catalogs, "hidden_groups", None)
        state = guard.state_version() if guard is not None else 0
        return state * 65536 + (tidy.version if tidy is not None else 0)

    def _all_version(self) -> int:
        """Changes whenever the content of any provider (or the provider list) does."""
        names = self.mixed_names()
        total = len(names) * 1_000_003
        for name in names:
            total += self._catalogs.catalog(name).content_version()
        return total & _VERSION_MASK

    def select_provider(self, name: Optional[str] = None, *, force_refresh: bool = False) -> None:
        """Show `name` (None: the current source). Its setup starts when it has not run (or
        failed) and `providerReady` follows when it is or becomes ready; nothing that plays
        is touched. `force_refresh` sets that provider up again. ALL_PROVIDERS shows every
        provider: the lists come from the caches at once, each setup starts beside."""
        if name == ALL_PROVIDERS:
            self._select_all(force_refresh)
            return
        if name is not None:
            if name not in self._catalogs.names():
                logger.warning("Not a provider in the list: nothing selected")
                return
            self._failed.discard(name)  # picked: it signs in again
            if self.all_providers():
                setattr(self.config, self._all_key, False)
                self._save_choice()
            if name != str(getattr(self.config, self._source_key, "") or ""):
                setattr(self.config, self._source_key, name)
                self._save_choice()
        if self.all_providers():
            self._select_all(force_refresh)
            return
        target = self._single_source()
        if not target:
            return
        if force_refresh:
            self._failed.discard(target)
            self._catalogs.select(target, force_refresh=True)
            return
        # Choosing a provider only moves what the page shows: its catalog is set up once
        # (never again while it is ready) and no other catalog is touched.
        self._catalogs.ensure(target)
        if self._catalogs.is_ready(target):
            self.providerReady.emit(target)  # its lists come from its cache at once

    def _save_choice(self) -> None:
        try:
            self.config.save_config()
        except Exception as e:
            # The setup still runs; the choice is saved with the next settings write.
            logger.warning("Couldn't save the provider choice: %s", safe_message(e))

    def _select_all(self, force_refresh: bool) -> None:
        if not self.all_providers():
            setattr(self.config, self._all_key, True)
            self._save_choice()
        self._failed.clear()  # All chosen (or refreshed): every provider is tried
        for name in self.mixed_names():
            if force_refresh:
                self._catalogs.select(name, force_refresh=True)
            else:
                self._catalogs.ensure(name)
        self.providerReady.emit(ALL_PROVIDERS)  # the lists come from the caches

    def loading_provider(self) -> Optional[str]:
        if self.all_providers():
            for name in self._catalogs.created():
                if name in self.mixed_names() and self._catalogs.catalog(name).is_loading():
                    return name
            return None
        catalog = self._cat()
        return catalog.loading_provider() if catalog is not None else None

    def is_loading(self) -> bool:
        if self.all_providers():
            return self.loading_provider() is not None
        catalog = self._cat()
        return catalog.is_loading() if catalog is not None else False

    def at_hand(self, section: str) -> bool:
        """Whether the page's list of `section` shows at once (CatalogService.at_hand: its
        provider is set up and asking for it loads nothing). Never in all mode."""
        if self.all_providers():
            return False
        catalog = self._cat()
        return catalog is not None and catalog.at_hand(section)

    def shutdown(self) -> None:
        """The window is closing: every catalog stops (the pages share them)."""
        self._catalogs.shutdown()

    # --- sections and content ------------------------------------------------------------
    def sections_of(self, name: str) -> list[str]:
        """The sections provider `name` has (from its entry: known before its setup)."""
        return self._sections_of(name)

    def _sections_of(self, name: str) -> list[str]:
        """The sections a provider has, from its entry in the list (known before its setup)."""
        try:
            kind = str(self._catalogs.provider(name).get("type", "")).upper()
        except KeyError:
            return []
        if is_media_server(kind):
            return ["movies", "series"]  # 2.8: a Jellyfin or Emby server
        return ["live", "movies", "series"] if kind in _TYPED_PROVIDERS else ["live"]

    def sections(self) -> list[str]:
        if self.all_providers():
            names = self.mixed_names()
            if not names:
                return []
            return (
                ["live", "movies", "series"]
                if any(len(self._sections_of(name)) > 1 for name in names)
                else ["live"]
            )
        catalog = self._cat()
        if catalog is None:
            return []
        if not catalog.current_provider():
            # Not set up yet (its type is read in its setup): its entry says, so that asking
            # for its films sets it up (the Library's source, beside the TV page's).
            return self._sections_of(self._single_source())
        return catalog.sections()

    def is_live(self, section: str) -> Optional[bool]:
        if self.all_providers():
            if section != "live":
                return False
            # A playlist's entries may be live or on demand: undecided while one is mixed in.
            typed = all(len(self._sections_of(n)) > 1 for n in self.mixed_names())
            return True if typed else None
        catalog = self._cat()
        return catalog.is_live(section) if catalog is not None else None

    def has_content(self, section: str) -> bool:
        if self.all_providers():
            return any(
                self._catalogs.catalog(name).has_content(section) for name in self._having(section)
            )
        catalog = self._cat()
        return catalog.has_content(section) if catalog is not None else False

    def request_section(self, section: str, *, force: bool = False, provider: str = "") -> None:
        """Ask for a section (every provider's in all mode, or only `provider`'s there: its
        setup just ended and the others answered already). In all mode a provider whose setup
        failed is not asked: its saved lists stay listed, its heading says why."""
        if self.all_providers():
            asked = False
            for name in self._having(section):
                if provider and name != provider:
                    continue
                if name in self._failed and not provider:
                    continue
                self._catalogs.ensure(name)
                self._catalogs.catalog(name).request_section(section, force=force)
                asked = True
            if not asked and not provider:
                # Every provider of the section failed to set up: nothing more will come.
                QTimer.singleShot(0, self, lambda: self._settle_all(section))
            return
        catalog = self._cat(ensure=True)
        if catalog is not None:
            catalog.request_section(section, force=force)

    def refresh_sections(self) -> int:
        """Load the films and series of the providers shown again (2.8: the Library's
        Refresh; `CatalogService.refresh_section`): every one mixed, else the source's. How
        many lists load (or load already, or will once their provider is set up)."""
        names = self.mixed_names() if self.all_providers() else [self.source()]
        loading = 0
        for name in names:
            if name not in self._catalogs.names():
                continue
            catalog = self._catalogs.catalog(name)
            for section in ("movies", "series"):
                if section in self._sections_of(name) and catalog.refresh_section(section):
                    loading += 1
        return loading

    def _settle_all(self, section: str) -> None:
        if self.all_providers():
            self.sectionReady.emit(section)  # the list is what the saved lists hold

    def provider_loaded(self, name: str, section: str) -> bool:
        """Whether provider `name` has its list of `section` (it may still set up or load)."""
        return name in self._catalogs.names() and self._catalogs.catalog(name).has_content(section)

    def groups(self, section: str) -> list[Group]:
        if self.all_providers():
            found = list(self._mixed_groups(section))
        else:
            catalog = self._cat()
            found = catalog.groups(section) if catalog is not None else []
        tidy = getattr(self._catalogs, "hidden_groups", None)
        if tidy is not None and tidy.entries():
            # 2.9.1: the groups hidden to tidy the lists are not listed (services.hidden_groups).
            found = [g for g in found if g.header or not tidy.hides(section, *self._group_of(g.id))]
        guard = self._parental()
        if guard is None or not guard.active():
            return found
        # 2.8: the groups parental controls hide while locked are not listed.
        return [
            g
            for g in found
            if g.header or not guard.hides_group(section, *self._group_of(g.id), title=g.title)
        ]

    def items(self, section: str, group_id: str) -> Optional[list[dict]]:
        if self.all_providers():
            found = self._mixed_items(section, group_id)
        else:
            catalog = self._cat()
            found = catalog.items(section, group_id) if catalog is not None else None
        guard = self._parental()
        if found is None or guard is None or not guard.active():
            return found
        if guard.hides_group(section, *self._group_of(group_id)):
            return []
        # 2.8: without the channels hidden while locked (`listed`: the providers' own lists)
        return guard.visible(section, found, listed=True)

    def _parental(self) -> Optional[Parental]:
        """The window's parental controls (2.8; None: none)."""
        return getattr(self._catalogs, "parental", None)

    def _group_of(self, group_id: str) -> tuple[str, str]:
        """(provider, its own group id) of a group as this catalog lists it."""
        name, own_id = split_group_id(group_id)
        if name:
            return name, own_id
        return self.current_provider_name(), str(group_id)

    def request_group(self, section: str, group_id: str) -> None:
        if self.all_providers():
            name, own_id = split_group_id(group_id)
            if not name or not own_id:
                # The mixed All, or a provider's heading: its sections as a whole.
                if not name:
                    self.request_section(section)
                elif name in self._having(section):
                    self._failed.discard(name)  # the user opened its heading
                    self._catalogs.ensure(name)
                    self._catalogs.catalog(name).request_section(section)
                return
            if name in self._having(section):
                self._failed.discard(name)  # the user opened its group
                self._catalogs.ensure(name)
                self._catalogs.catalog(name).request_group(section, own_id)
            return
        catalog = self._cat(ensure=True)
        if catalog is not None:
            catalog.request_group(section, group_id)

    # --- all providers -------------------------------------------------------------------
    def _having(self, section: str) -> list[str]:
        """The providers (in Settings order) that have this section."""
        return [name for name in self.mixed_names() if section in self._sections_of(name)]

    def _versions(self) -> tuple:
        return tuple(
            (name, self._catalogs.catalog(name).content_version()) for name in self.mixed_names()
        )

    def _mixed_groups(self, section: str) -> list[Group]:
        """The mixed All, then each provider's heading and its groups (mixed ids); a provider
        whose only group is its All lists that one under its heading."""
        versions = self._versions()
        hit = self._memo.get(("groups", section))
        if hit is not None and hit[0] == versions:
            return cast(list[Group], hit[1])
        rows: list[Group] = []
        total, any_all = 0, False
        for name in self._having(section):
            rows.append(Group(section, mixed_group_id(name, ""), name, None, name, True))
            own = self._catalogs.catalog(name).groups(section)
            alone = all(group.id == ALL_GROUP_ID for group in own)  # no groups but its All
            for group in own:
                if group.id == ALL_GROUP_ID:
                    any_all = True
                    total += group.count or 0
                    if not alone:
                        continue  # in the mixed All; its groups list it under its heading
                rows.append(
                    Group(section, mixed_group_id(name, group.id), group.title, group.count, name)
                )
        if any_all:
            rows.insert(0, Group(section, ALL_GROUP_ID, N_("All"), total))  # catalog.shown_label
        self._memo[("groups", section)] = (versions, rows)
        return rows

    def _mixed_items(self, section: str, group_id: str) -> Optional[list[dict]]:
        """The mixed All is every provider's All in Settings order (one list, built once per
        change of content: treat it as read-only); a mixed id is that provider's group."""
        name, own_id = split_group_id(group_id)
        if name:
            if not own_id or name not in self._having(section):
                return None
            return self._catalogs.catalog(name).items(section, own_id)
        if group_id != ALL_GROUP_ID:
            return None
        versions = self._versions()
        hit = self._memo.get(("all", section))
        if hit is not None and hit[0] == versions:
            return cast(list[dict], hit[1])
        joined: list[dict] = []
        loaded = False
        for provider in self._having(section):
            part = self._catalogs.catalog(provider).items(section, ALL_GROUP_ID)
            if part is not None:
                loaded = True
                joined.extend(part)
        result = joined if loaded else None
        self._memo[("all", section)] = (versions, result)
        return result

    def loaded_contents(self) -> dict[str, dict]:
        """The content each provider's catalog holds now (read only), by provider name."""
        return self._catalogs.loaded_contents()

    def seasons(self, series: dict) -> Optional[list[dict]]:
        catalog = self._for(series)
        return catalog.seasons(series) if catalog is not None else None

    def request_seasons(self, series: dict) -> None:
        catalog = self._for(series)
        if catalog is not None:
            catalog.request_seasons(series)

    def episodes(self, series: dict, season: dict) -> Optional[list[dict]]:
        catalog = self._for(series)
        return catalog.episodes(series, season) if catalog is not None else None

    def request_episodes(self, series: dict, season: dict) -> None:
        catalog = self._for(series)
        if catalog is not None:
            catalog.request_episodes(series, season)

    # --- links and guide -------------------------------------------------------------------
    def request_link(
        self, item: dict, *, section: str, is_episode: bool = False, quality: Any = None
    ) -> int:
        extra = {"quality": quality} if quality is not None else {}
        return self._catalogs.request_link(item, section=section, is_episode=is_episode, **extra)

    def media_menu(self, item: dict) -> Optional[dict]:
        """What the quality menu offers for a media server's title (2.8: its catalog's
        `media_menu`); None for any other."""
        catalog = self._for(item)
        menu = getattr(catalog, "media_menu", None) if catalog is not None else None
        return menu(item) if callable(menu) else None

    def request_archive_link(self, item: dict, programme: str) -> int:
        """The link of a programme's recording in the item's STB portal's archive (catch-up;
        see Catalogs.request_archive_link)."""
        return self._catalogs.request_archive_link(item, programme)

    def holds(self, request_id: int) -> bool:
        """Whether a link request waits for its provider's setup (see Catalogs.holds)."""
        return self._catalogs.holds(request_id)

    def forget(self, request_id: int) -> None:
        """Drop a link request held for its provider's setup (see Catalogs.forget)."""
        self._catalogs.forget(request_id)

    def programmes(self, channel: dict, now: datetime, limit: int = 8) -> list[Programme]:
        return self._catalogs.programmes(channel, now, limit)

    def refresh_epg(self, *, force: bool = False) -> None:
        catalog = self._cat()
        if catalog is not None:
            catalog.refresh_epg(force=force)
        self._catalogs.refresh_guides(skip=self.source(), force=force)

    def use_guides(self, names: set[str]) -> None:
        """The providers whose guides are in use (the others free their memory)."""
        self._catalogs.use_guides(names)

    def epg_ready(self) -> bool:
        catalog = self._cat()
        return catalog.epg_ready() if catalog is not None else False

    def max_connections(self) -> Optional[int]:
        catalog = self._cat()
        return catalog.max_connections() if catalog is not None else None

    def archive_zone(self) -> Optional[tzinfo]:
        catalog = self._cat()
        return catalog.archive_zone() if catalog is not None else None

    def catchup_source(self) -> str:
        catalog = self._cat()
        return catalog.catchup_source() if catalog is not None else ""
