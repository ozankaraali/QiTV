"""The Library's series view: header, season chips and a virtualized episodes list (spec §5.3).

Units: 1 u = 1% of the Library screen's width (this widget's width). Everything is painted;
the episodes list is a model/view that only paints the visible rows. The widget never takes
keyboard focus: the Library controller routes keys to ``move_by``/``activate``/``escape``/
``page``.

The mouse (2.9.3: the review found the chips and the Start over pill were paint only): ‹ before
the title goes back as Esc does, a click on a season's chip shows that season, and a click on
an episode plays it from where it stopped; a click on its "↺ Start over" pill (on the row
highlighted, or under the pointer, of an episode begun) plays it from its beginning.

The poster is 14u wide at 2:3 (21u tall), but is capped to the header height minus 2u so it
never overflows the 34% header: at 16:9 it comes out slightly narrower than 14u.
"""

from collections.abc import Callable
import logging
import re

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QFont, QFontMetrics, QMouseEvent, QPainter
from PySide6.QtWidgets import QStyle, QStyledItemDelegate

from services.catalog import shown_label
from services.failure_reasons import SIGN_IN_AGAIN_MESSAGE, shown_message
from services.i18n import N_, tr, translate
from services.library import Details
from services.navigation import episode_key, item_key
from ui.keymap import key_hint
from ui.library.poster_grid import poster_url
from ui.overlays.base import TooltipWidget
from ui.overlays.channel_rows import ChannelListView, CutTexts, is_hovered, paint_hover
from ui.overlays.painting import (
    Units,
    draw_icon,
    draw_logo,
    draw_progress,
    elided,
    fill_round,
    ui_units,
)
from ui.theme import FOCUS_FILL_ALPHA, PALETTE, RADIUS_CARD, qcolor

logger = logging.getLogger(__name__)

HEADER_FRACTION = 0.34
POSTER_W_U = 14.0
MARGIN_U = 3.0
TITLE_U = 2.6
META_U = 1.2
PLOT_U = 1.15
PLOT_LINES = 3
CHIP_H_U = 3.4
CHIP_FONT_U = 1.1
CHIP_PAD_U = 1.3
CHIP_GAP_U = 0.8
ROW_H_U = 5.0
BACK_U = 2.4  # 2.9.3: ‹ before the title (Esc), this square
BACK_GAP_U = 0.8
CHIP_HOVER_ALPHA = 0.13  # a chip (or ‹) under the pointer; the others' 0.07
SEASON_DEBOUNCE_MS = 250
WATCHED_AT = 0.9
# What the series view shows instead of its episodes: shown with translate().
LOADING_TEXT = N_("Loading…")
ERROR_TEXT = N_("Couldn't load — click or press Enter to retry")
EMPTY_SEASONS_TEXT = N_("No seasons")  # i18n: a series in the Library without seasons
EMPTY_EPISODES_TEXT = N_("No episodes")  # i18n: a season in the Library without episodes

SEASONS, EPISODES = "seasons", "episodes"

NumberRole = Qt.UserRole + 40
TitleRole = Qt.UserRole + 41
DurationRole = Qt.UserRole + 42
ProgressRole = Qt.UserRole + 43


def is_resumable(progress: float | None) -> bool:
    return progress is not None and 0 < progress < WATCHED_AT


def episode_number(episode: dict, row: int) -> str:
    for key in ("number", "episode_num", "series"):
        value = episode.get(key)
        if value not in (None, ""):
            return str(value)
    return str(row + 1)


def _minutes(value) -> int | None:
    """Minutes from STB minutes (number or numeric string) or Xtream "HH:MM:SS"/"MM:SS"."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text.isdecimal():
        return int(text)
    match = re.fullmatch(r"(\d+)\s*(?:min|m)", text, re.IGNORECASE)
    if match:
        return int(match.group(1))
    parts = text.split(":")
    if 2 <= len(parts) <= 3 and all(part.strip().isdecimal() for part in parts):
        nums = [int(part) for part in parts]
        if len(nums) == 2:
            return nums[0]  # MM:SS
        return nums[0] * 60 + nums[1] + (1 if nums[2] >= 30 else 0)
    return None


def episode_duration(episode: dict) -> str:
    """ "N min", or "1h 05m" above an hour; "" when unknown."""
    sources = [episode]
    for key in ("info", "description"):
        if isinstance(episode.get(key), dict):
            sources.append(episode[key])
    minutes: int | None = None
    for source in sources:
        secs = source.get("duration_secs")
        if secs not in (None, "") and str(secs).isdecimal() and int(secs):
            minutes = round(int(secs) / 60)
        else:
            minutes = _minutes(source.get("duration"))
        if minutes:
            break
    if not minutes or minutes <= 0:
        return ""
    if minutes >= 60:
        # i18n: a running time, abbreviated (1h 5m)
        return tr("{h}h {m}m", h=minutes // 60, m=f"{minutes % 60:02d}")
    return tr("{n} min", n=minutes)  # i18n: an episode's running time in minutes, abbreviated


class EpisodesModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[dict] = []
        self._provider: Callable[[dict], float | None] | None = None
        self._progress: dict[str, float | None] = {}

    def set_episodes(self, items: list[dict]) -> None:
        self.beginResetModel()
        self._items = list(items)
        self._progress.clear()
        self.endResetModel()

    def set_provider(self, provider: Callable[[dict], float | None] | None) -> None:
        self._provider = provider
        self.refresh_progress()

    def refresh_progress(self) -> None:
        self._progress.clear()
        if self._items:
            self.dataChanged.emit(self.index(0), self.index(len(self._items) - 1))

    def item(self, row: int) -> dict:
        return self._items[row]

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def row_of(self, key: str) -> int:
        for row, item in enumerate(self._items):
            if episode_key(item) == key:
                return row
        return -1

    def progress(self, row: int) -> float | None:
        item = self._items[row]
        key = episode_key(item)
        if key not in self._progress:
            value: float | None = None
            if self._provider is not None:
                try:
                    value = self._provider(item)
                except Exception:
                    logger.exception("progress provider failed")
            self._progress[key] = value
        return self._progress[key]

    def data(self, index, role=Qt.DisplayRole):
        row = index.row()
        if not index.isValid() or not 0 <= row < len(self._items):
            return None
        item = self._items[row]
        if role == NumberRole:
            return episode_number(item, row)
        if role in (TitleRole, Qt.DisplayRole):
            title = str(item.get("ename") or item.get("name") or item.get("title") or "")
            return shown_label(title)  # the loaders' "Episode 5" in the active language
        if role == DurationRole:
            return episode_duration(item)
        if role == ProgressRole:
            return self.progress(row)
        return None


def start_over_rect(units: Units, row: QRectF) -> QRectF:
    """Where an episode row begun (resumable, so never watched: no ✓) draws its "↺ Start
    over" pill, in the row's coordinates: left of its running time."""
    u = units.u
    right = row.right() - 1.8 * u - 7.0 * u
    width = 9.5 * u
    return QRectF(right - width, row.center().y() - 1.5 * u, width - 0.8 * u, 3.0 * u)


class EpisodeRowDelegate(CutTexts, QStyledItemDelegate):
    def _units(self, widget) -> Units:
        return ui_units(getattr(widget, "units_width", 100) or 100)

    def sizeHint(self, option, index) -> QSize:
        return QSize(0, self._units(option.widget).px(ROW_H_U))

    def paint(self, p: QPainter, option, index) -> None:
        units = self._units(option.widget)
        u = units.u
        rect = QRectF(option.rect)
        selected = bool(option.state & QStyle.State_Selected)
        active = bool(getattr(option.widget, "focus_active", False))
        p.save()
        paint_hover(p, option, index, u, 1.0, (0.3, 0.25))
        if selected:
            box = rect.adjusted(0.3 * u, 0.25 * u, -0.3 * u, -0.25 * u)
            if active:
                fill_round(p, box, qcolor(PALETTE.accent, FOCUS_FILL_ALPHA), 1.0 * u)
                p.setRenderHint(QPainter.Antialiasing, True)
                p.setPen(qcolor(PALETTE.accent))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(box.adjusted(0.75, 0.75, -0.75, -0.75), 1.0 * u, 1.0 * u)
            else:
                fill_round(p, box, qcolor(PALETTE.text, 0.06), 1.0 * u)

        progress = index.data(ProgressRole)
        watched = progress is not None and progress >= WATCHED_AT
        resuming = is_resumable(progress)
        # The pill shows on the highlighted row, and (2.9.3) on the row under the pointer,
        # where a click on it starts the episode over.
        show_button = resuming and ((selected and active) or is_hovered(option, index))
        left = rect.x() + 1.8 * u
        right = rect.right() - 1.8 * u

        p.setFont(units.font(1.1, QFont.Weight.Bold))
        p.setPen(qcolor(PALETTE.accent))
        p.drawText(
            QRectF(left, rect.y(), 4.5 * u, rect.height()),
            Qt.AlignLeft | Qt.AlignVCenter,
            # i18n: an episode's number in the Library's episode list (E: episode); max ~2 letters
            tr("E{n}", n=index.data(NumberRole)),
        )

        duration = index.data(DurationRole) or ""
        dur_w = 7.0 * u
        p.setFont(units.font(1.0))
        p.setPen(qcolor(PALETTE.text, 0.5))
        p.drawText(
            QRectF(right - dur_w, rect.y(), dur_w, rect.height()),
            Qt.AlignRight | Qt.AlignVCenter,
            duration,
        )
        check_w = 2.4 * u if watched else 0.0
        if watched:
            p.setFont(units.font(1.3, QFont.Weight.Bold))
            p.setPen(qcolor(PALETTE.ok))
            p.drawText(
                QRectF(right - dur_w - check_w, rect.y(), check_w, rect.height()),
                Qt.AlignCenter,
                "✓",
            )

        btn_w = 9.5 * u if show_button else 0.0
        if show_button:
            btn = start_over_rect(units, rect)
            if selected and getattr(option.widget, "button_active", False):
                fill_round(p, btn, qcolor(PALETTE.accent, FOCUS_FILL_ALPHA), 1.5 * u)
                p.setRenderHint(QPainter.Antialiasing, True)
                p.setPen(qcolor(PALETTE.accent))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(btn.adjusted(0.75, 0.75, -0.75, -0.75), 1.5 * u, 1.5 * u)
            else:
                fill_round(p, btn, qcolor(PALETTE.text, 0.12), 1.5 * u)
            p.setFont(units.font(1.0, QFont.Weight.DemiBold))
            p.setPen(qcolor(PALETTE.text))
            # i18n: button on an episode row: play it from its beginning
            p.drawText(btn, Qt.AlignCenter, "↺ " + tr("Start over"))

        title_x = left + 5.0 * u
        title_w = right - dur_w - check_w - btn_w - 1.0 * u - title_x
        p.setFont(units.font(1.2))
        p.setPen(qcolor(PALETTE.text))
        shift = -0.55 * u if resuming else 0.0
        title = str(index.data(TitleRole) or "")
        shown = elided(p, title, title_w)
        self.note_cut(index, [(title, shown)])
        p.drawText(
            QRectF(title_x, rect.y() + shift, title_w, rect.height()),
            Qt.AlignLeft | Qt.AlignVCenter,
            shown,
        )
        if resuming:
            bar = QRectF(title_x, rect.center().y() + 1.35 * u, title_w, 0.35 * u)
            draw_progress(p, bar, float(progress))
        p.restore()


class EpisodesView(ChannelListView):
    """The virtualized list; ``focus_active`` selects the accent focus style."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.focus_active = False
        self.button_active = False  # the focused row's "Start over" button has focus
        self.pressed_at: QPointF | None = None  # the last left press (the viewport's)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()  # not a selection: the row's menu follows, the current row stays
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.pressed_at = event.position()
        super().mousePressEvent(event)

    def start_over_rect(self, row: int) -> QRectF:
        """The row's "↺ Start over" pill (the viewport's coordinates); empty when the
        episode is not begun."""
        model = self.model()
        if not isinstance(model, EpisodesModel) or not 0 <= row < model.rowCount():
            return QRectF()
        if not is_resumable(model.progress(row)):
            return QRectF()
        units = ui_units(self.units_width or 100)
        return start_over_rect(units, QRectF(self.visualRect(model.index(row))))


class SeriesView(TooltipWidget):
    seasonSelected = Signal(object)  # season dict (preview/load)
    episodeActivated = Signal(object, object)  # (season, episode)
    startOverRequested = Signal(object, object)
    retryRequested = Signal()
    backRequested = Signal()  # Esc / ← from the seasons row's first chip
    # A right-click on an episode row (season, episode, global position): the shell's menu.
    episodeContextRequested = Signal(object, object, QPoint)

    def __init__(self, posters, parent=None) -> None:
        super().__init__(parent)
        self._posters = posters
        self._series: dict = {}
        self._details: Details | None = None
        self._seasons: list[dict] | None = None
        self._seasons_error: str | None = None
        self._season: dict | None = None
        self._season_idx = 0
        self._episodes: list[dict] | None = None
        self._episodes_error: str | None = None
        self._zone = SEASONS
        self._button = False  # focus is on the current row's Start over button
        self._moved = False  # the user chose a zone; don't pull focus back to the episodes
        self._poster_url = ""
        self._plot_lines_cache: tuple[int, str, list[str]] | None = None
        self._hover: str | int | None = None  # 2.9.3: "back", or a season chip's index
        self.setMouseTracking(True)

        self._model = EpisodesModel(self)
        self._delegate = EpisodeRowDelegate(self)
        self._view = EpisodesView(self)
        self._view.setModel(self._model)
        self._view.setItemDelegate(self._delegate)
        self._view.rowClicked.connect(self._on_row_clicked)
        self._view.customContextMenuRequested.connect(self._on_row_context)
        self._view.hide()

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(SEASON_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._emit_season)

        if posters is not None:
            posters.logoReady.connect(self._on_poster_ready)
        self._layout()

    # ---- data ---------------------------------------------------------------------------
    def set_details(self, details: Details, poster: str = "") -> None:
        """The same series' details (and poster, when given) told anew: its seasons stay."""
        self._details = details
        self._plot_lines_cache = None
        if poster and poster != self._poster_url:
            self._poster_url = poster
            if self._posters is not None:
                self._posters.request([poster])
        self.update()

    def set_series(self, series: dict, details: Details, poster: str = "") -> None:
        """`poster`: its URL when not the series' own (2.8: TMDB's)."""
        self._series = series
        self._details = details
        self._seasons = None
        self._seasons_error = None
        self._season = None
        self._season_idx = 0
        self._episodes = None
        self._episodes_error = None
        self._model.set_episodes([])
        self._debounce.stop()
        self._zone = SEASONS
        self._button = False
        self._moved = False
        self._plot_lines_cache = None
        self._poster_url = poster or poster_url(series)
        if self._poster_url and self._posters is not None:
            self._posters.request([self._poster_url])
        self._sync()

    def set_seasons(
        self, seasons: list[dict] | None, error: str | None = None, *, current: dict | None = None
    ) -> None:
        """Show the seasons. `current` opens at that season, but only while the view has no
        season yet for this series: a repeated result never moves the user back."""
        self._seasons = seasons
        self._seasons_error = error
        if seasons:
            keys = [item_key(s) for s in seasons]
            shown = item_key(self._season) if self._season is not None else None
            if shown in keys:
                self._season_idx = keys.index(shown)
            else:
                wanted = item_key(current) if current is not None else None
                self._season_idx = keys.index(wanted) if wanted in keys else 0
                self._season = seasons[self._season_idx]
                self._episodes = None
                self._episodes_error = None
                self._model.set_episodes([])
        self._sync()

    def set_episodes(
        self,
        season: dict,
        episodes: list[dict] | None,
        error: str | None = None,
        *,
        current: dict | None = None,
    ) -> None:
        """Show a season's episodes. `current` opens at that episode, but only while no
        episode of the list is current yet: a repeated result keeps the user's row."""
        if self._season is not None and item_key(season) != item_key(self._season):
            return  # a superseded season's result
        previous = self.current_episode()
        if previous is None:
            previous = current
        self._season = season
        self._episodes = episodes
        self._episodes_error = error
        self._button = False
        self._model.set_episodes(episodes or [])
        if episodes:
            row = self._model.row_of(episode_key(previous)) if previous is not None else -1
            index = self._model.index(max(0, row))
            self._view.setCurrentIndex(index)
            self._view.scrollTo(index)
            if not self._moved:
                self._zone = EPISODES
        elif self._zone == EPISODES:
            self._zone = SEASONS
        self._sync()

    def set_progress_provider(self, fn: Callable[[dict], float | None]) -> None:
        self._model.set_provider(fn)

    def current_season(self) -> dict | None:
        return self._season

    def current_episode(self) -> dict | None:
        if self._status() or not self._view.currentIndex().isValid():
            return None
        return self._model.item(self._view.currentIndex().row())

    def current_episode_rect(self) -> QRect | None:
        """The highlighted episode's row, in global coordinates (2.13.1: the menu key's menu
        opens beside it); None while no episode is highlighted (the seasons have the keys)."""
        if self._zone != EPISODES or self.current_episode() is None:
            return None
        rect = self._view.visualRect(self._view.currentIndex())
        return QRect(self._view.viewport().mapToGlobal(rect.topLeft()), rect.size())

    @property
    def focus_zone(self) -> str:
        return self._zone

    def row_badges(self, row: int) -> str:
        progress = self._model.progress(row) if 0 <= row < self._model.rowCount() else None
        return "✓" if progress is not None and progress >= WATCHED_AT else ""

    # ---- state ---------------------------------------------------------------------------
    def _status(self) -> str:
        """The message replacing the episodes list, or '' when the list is shown."""
        for error in (self._seasons_error, self._episodes_error):
            if error == SIGN_IN_AGAIN_MESSAGE:
                return shown_message(error)  # 2.8: a media server's: where to sign in again
            if error:
                return translate(ERROR_TEXT)
        if self._seasons is None and self._episodes is None:
            return translate(LOADING_TEXT)
        if self._seasons is not None and not self._seasons and self._episodes is None:
            return translate(EMPTY_SEASONS_TEXT)
        if self._episodes is None:
            return translate(LOADING_TEXT)
        if not self._episodes:
            return translate(EMPTY_EPISODES_TEXT)
        return ""

    def _is_error(self) -> bool:
        return bool(self._seasons_error or self._episodes_error)

    def _sync(self) -> None:
        self._view.setVisible(not self._status())
        self._view.focus_active = self._zone == EPISODES
        self._view.button_active = self._button and self._zone == EPISODES
        self._view.viewport().update()
        self.update()

    # ---- keys ----------------------------------------------------------------------------
    def move_by(self, dx: int, dy: int) -> None:
        if self._zone == SEASONS:
            self._move_seasons(dx, dy)
        elif dx:
            self._move_button(dx)
        else:
            self._move_episodes(dy)

    def page(self, delta: int) -> None:
        """PageUp/PageDown: move the episodes selection by whole visible pages."""
        if self._zone != EPISODES or not self._model.rowCount():
            return
        row_h = max(1, self._view.sizeHintForRow(0))
        visible = max(1, self._view.viewport().height() // row_h)
        self._select_row(self._view.currentIndex().row() + delta * visible)

    def _select_row(self, row: int) -> None:
        row = min(self._model.rowCount() - 1, max(0, row))
        index = self._model.index(row)
        self._button = False
        self._view.setCurrentIndex(index)
        self._view.scrollTo(index)
        self._sync()

    def _current_resumable(self) -> bool:
        row = self._view.currentIndex().row()
        return 0 <= row < self._model.rowCount() and is_resumable(self._model.progress(row))

    def _move_button(self, dx: int) -> None:
        if dx > 0 and self._current_resumable() and not self._button:
            self._button = True
        elif dx < 0 and self._button:
            self._button = False
        else:
            return
        self._sync()

    def _move_seasons(self, dx: int, dy: int) -> None:
        seasons = self._seasons or []
        if dx:
            if dx < 0 and self._season_idx == 0:
                self.backRequested.emit()
                return
            idx = min(len(seasons) - 1, max(0, self._season_idx + dx))
            if seasons and idx != self._season_idx:
                self._show_season(idx)
                self._debounce.start()
        elif dy > 0 and self._episodes:
            self._moved = True
            self._zone = EPISODES
            self._sync()

    def _show_season(self, idx: int) -> None:
        """Season `idx` is the current one; its episodes are asked for by the caller."""
        seasons = self._seasons or []
        self._season_idx = idx
        self._season = seasons[idx]
        self._episodes = None
        self._episodes_error = None
        self._model.set_episodes([])
        self._sync()

    def select_season(self, idx: int) -> None:
        """2.9.3: a click on a season's chip: that season at once (the keys' wait is for
        stepping through the chips), the keys' focus on the chips, where the click was."""
        seasons = self._seasons or []
        if not 0 <= idx < len(seasons):
            return
        self._moved = True
        self._button = False
        self._zone = SEASONS
        self._debounce.stop()
        if idx != self._season_idx or self._episodes is None:
            self._show_season(idx)
            self._emit_season()
        else:
            self._sync()

    def _move_episodes(self, dy: int) -> None:
        if not dy or not self._model.rowCount():
            return
        row = self._view.currentIndex().row()
        if dy < 0 and row <= 0:
            if self._seasons:
                self._moved = True
                self._button = False
                self._zone = SEASONS
                self._sync()
            return
        self._select_row(row + dy)

    def activate(self) -> None:
        if self._is_error():
            self.retryRequested.emit()
            return
        if self._zone == SEASONS:
            if self._debounce.isActive():
                self._debounce.stop()
                self._emit_season()
            elif self._episodes:
                self._moved = True
                self._zone = EPISODES
                self._sync()
            return
        episode = self.current_episode()
        if episode is not None and self._season is not None:
            if self._button:
                self.startOverRequested.emit(self._season, episode)
            else:
                self.episodeActivated.emit(self._season, episode)

    def escape(self) -> bool:
        self.backRequested.emit()
        return True

    def _emit_season(self) -> None:
        if self._season is not None:
            self.seasonSelected.emit(self._season)

    def _on_notice(self, event: QMouseEvent) -> bool:
        """A left click on "Couldn't load", where the episodes would be."""
        below = event.position().y() >= self._view.y()
        return event.button() == Qt.MouseButton.LeftButton and below and self._is_error()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            target = self._target_at(event.position())
            if target == "back":
                event.accept()
                self.backRequested.emit()
                return
            if isinstance(target, int):
                event.accept()
                self.select_season(target)
                return
        if self._on_notice(event):
            event.accept()  # its release retries
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._target_at(event.position()) is not None:
            event.accept()  # a quick second click on a chip: the same season, not twice
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._set_hover(self._target_at(event.position()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._set_hover(None)
        super().leaveEvent(event)

    def _set_hover(self, target: str | int | None) -> None:
        if target != self._hover:
            self._hover = target
            self.setCursor(Qt.PointingHandCursor if target is not None else Qt.ArrowCursor)
            self.update()

    def _target_at(self, point: QPointF) -> str | int | None:
        """What a click at `point` presses: "back" (‹), a season chip's index, or None."""
        if self.back_rect().contains(point):
            return "back"
        for idx, rect in enumerate(self.chip_rects()):
            if rect.contains(point):
                return idx
        return None

    def tooltip_at(self, pos: QPointF) -> str | None:
        """‹ names what it does and its key; elsewhere QWidget's (none)."""
        if self.back_rect().contains(pos):
            return key_hint(tr("Back"), "Esc")
        return None

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._on_notice(event):  # retries, as Enter does
            event.accept()
            self.retryRequested.emit()
            return
        super().mouseReleaseEvent(event)

    def _on_row_clicked(self, row: int) -> None:
        pressed = self._view.pressed_at
        start_over = pressed is not None and self._view.start_over_rect(row).contains(pressed)
        self._moved = True
        self._zone = EPISODES
        self._button = start_over  # a click on its ↺ Start over pill: from the beginning
        self._view.setCurrentIndex(self._model.index(row))
        self._sync()
        self.activate()

    def _on_row_context(self, pos: QPoint) -> None:
        index = self._view.indexAt(pos)  # `pos` is the viewport's
        if index.isValid() and self._season is not None:
            episode = self._model.item(index.row())
            global_pos = self._view.viewport().mapToGlobal(pos)
            self.episodeContextRequested.emit(self._season, episode, global_pos)

    def _on_poster_ready(self, url: str) -> None:
        if url == self._poster_url:
            self.update()

    # ---- geometry ------------------------------------------------------------------------
    def _units(self) -> Units:
        return ui_units(max(1, self.width()))

    def _header_h(self) -> float:
        """34% of the view's height, but (2.9.3) never taller than the whole poster and its
        margin: past the controls' cap the units stop growing, the height does not."""
        full = (POSTER_W_U * 1.5 + 2.0) * self._units().u
        return min(self.height() * HEADER_FRACTION, full)

    def _poster_rect(self, units: Units) -> QRectF:
        u = units.u
        ph = min(POSTER_W_U * 1.5 * u, self._header_h() - 2.0 * u)
        return QRectF(MARGIN_U * u, 1.0 * u, ph * 2 / 3, ph)

    def back_rect(self) -> QRectF:
        """‹ (2.9.3): before the title, on its line: back where the series was opened from."""
        units = self._units()
        u = units.u
        x = self._poster_rect(units).right() + 2.5 * u
        size = BACK_U * u
        middle = 1.0 * u + TITLE_U * u * 1.4 / 2  # the title line's
        return QRectF(x, middle - size / 2, size, size)

    def chip_rects(self) -> list[QRectF]:
        """The season chips as painted (this widget's coordinates), cut to the chips' row:
        it scrolls so that the current one shows."""
        seasons = self._seasons or []
        if not seasons:
            return []
        units = self._units()
        u = units.u
        area = self._chips_rect()
        fm = QFontMetrics(units.font(CHIP_FONT_U, QFont.Weight.DemiBold))
        rects: list[QRectF] = []
        x = 0.0
        for i, season in enumerate(seasons):
            w = fm.horizontalAdvance(self.season_label(season, i)) + 2 * CHIP_PAD_U * u
            rects.append(QRectF(x, 0, w, area.height()))
            x += w + CHIP_GAP_U * u
        cur = rects[min(self._season_idx, len(rects) - 1)]
        shift = max(0.0, cur.right() - area.width())
        return [r.translated(area.x() - shift, area.y()).intersected(area) for r in rects]

    def _chips_rect(self) -> QRectF:
        u = self._units().u
        return QRectF(
            MARGIN_U * u, self._header_h() + 1.0 * u, self.width() - 2 * MARGIN_U * u, CHIP_H_U * u
        )

    def _layout(self) -> None:
        units = self._units()
        top = round(self._header_h() + (CHIP_H_U + 2.6) * units.u)
        self._view.units_width = units.width
        self._view.setGeometry(
            units.px(MARGIN_U) - 1,
            top,
            max(1, self.width() - 2 * units.px(MARGIN_U) + 2),
            max(1, self.height() - top),
        )
        self._plot_lines_cache = None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout()
        self._view.doItemsLayout()

    # ---- painting ------------------------------------------------------------------------
    def season_label(self, season: dict, idx: int) -> str:
        # o_name: the provider's own name; normalize_seasons prefixes `name` with the series.
        name = str(season.get("o_name") or season.get("name") or season.get("title") or "")
        name = name.strip()
        if name:
            return shown_label(name)  # the loaders' "Season 2" in the active language
        # i18n: a season without a name of its own
        return tr("Season {n}", n=season.get("season_number") or idx + 1)

    def _wrap(self, text: str, fm: QFontMetrics, width: int, lines: int) -> list[str]:
        key = (width, text)
        if self._plot_lines_cache and self._plot_lines_cache[:2] == key:
            return self._plot_lines_cache[2]
        words = text.split()
        out: list[str] = []
        current = ""
        i = 0
        while i < len(words) and len(out) < lines:
            trial = f"{current} {words[i]}".strip()
            if fm.horizontalAdvance(trial) <= width or not current:
                current = trial
                i += 1
            else:
                out.append(current)
                current = ""
        if current and len(out) < lines:
            out.append(current)
            current = ""
        if i < len(words) and out:  # more text than lines: elide the last line
            out[-1] = fm.elidedText(" ".join([out[-1]] + words[i:]), Qt.ElideRight, width)
        self._plot_lines_cache = (width, text, out)
        return out

    def _meta_line(self) -> str:
        d = self._details
        if d is None:
            return ""
        parts = [d.year, d.duration, d.genre]
        if d.rating:
            parts.append(f"★ {d.rating}")
        return " · ".join(str(part) for part in parts if part)

    def paintEvent(self, event) -> None:
        units = self._units()
        u = units.u
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing, True)
            self._paint_header(p, units)
            self._paint_chips(p, units)
            status = self._status()
            if status:
                area = QRectF(0, self._view.y(), self.width(), self.height() - self._view.y())
                p.setFont(units.font(1.4))
                color = qcolor(PALETTE.text, 1.0 if self._is_error() else 0.5)
                p.setPen(color)
                p.drawText(area.adjusted(0, 0, 0, -6 * u), Qt.AlignCenter, status)
        finally:
            p.end()

    def _paint_header(self, p: QPainter, units: Units) -> None:
        u = units.u
        poster = self._poster_rect(units)
        name = str((self._details.title if self._details else "") or self._series.get("name") or "")
        pixmap = (
            self._posters.pixmap(self._poster_url) if self._posters and self._poster_url else None
        )
        draw_logo(p, poster, name, pixmap, RADIUS_CARD * u / 10)
        back = self.back_rect()
        hovered = self._hover == "back"
        if hovered:
            fill_round(p, back, qcolor(PALETTE.text, CHIP_HOVER_ALPHA), back.height() / 2)
        tone = qcolor(PALETTE.accent) if hovered else qcolor(PALETTE.text, 0.75)
        draw_icon(p, "chevron_left", back.adjusted(0.3 * u, 0.3 * u, -0.3 * u, -0.3 * u), tone)
        x = back.right() + BACK_GAP_U * u
        width = self.width() - x - MARGIN_U * u
        y = 1.0 * u
        p.setFont(units.font(TITLE_U, QFont.Weight.Bold))
        p.setPen(qcolor(PALETTE.text))
        title_h = TITLE_U * u * 1.4
        p.drawText(
            QRectF(x, y, width, title_h), Qt.AlignLeft | Qt.AlignVCenter, elided(p, name, width)
        )
        y += title_h + 0.4 * u
        meta = self._meta_line()
        p.setFont(units.font(META_U))
        p.setPen(qcolor(PALETTE.text, 0.62))
        meta_h = META_U * u * 1.5
        if meta:
            p.drawText(
                QRectF(x, y, width, meta_h), Qt.AlignLeft | Qt.AlignVCenter, elided(p, meta, width)
            )
        y += meta_h + 0.6 * u
        plot = (self._details.plot if self._details else "") or ""
        if plot:
            font = units.font(PLOT_U)
            p.setFont(font)
            p.setPen(qcolor(PALETTE.text, 0.8))
            fm = QFontMetrics(font)
            line_h = PLOT_U * u * 1.45
            for i, line in enumerate(self._wrap(plot, fm, int(width), PLOT_LINES)):
                p.drawText(
                    QRectF(x, y + i * line_h, width, line_h), Qt.AlignLeft | Qt.AlignVCenter, line
                )

    def _paint_chips(self, p: QPainter, units: Units) -> None:
        seasons = self._seasons or []
        if not seasons:
            return
        u = units.u
        area = self._chips_rect()
        font = units.font(CHIP_FONT_U, QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        rects: list[QRectF] = []
        x = 0.0
        for i, season in enumerate(seasons):
            w = fm.horizontalAdvance(self.season_label(season, i)) + 2 * CHIP_PAD_U * u
            rects.append(QRectF(x, 0, w, area.height()))
            x += w + CHIP_GAP_U * u
        cur = rects[min(self._season_idx, len(rects) - 1)]
        shift = max(0.0, cur.right() - area.width())
        p.save()
        p.setClipRect(area.adjusted(-2, -4, 2, 4))
        p.setFont(font)
        radius = CHIP_H_U * u / 2
        focused = self._zone == SEASONS
        for i, (season, r) in enumerate(zip(seasons, rects)):
            box = r.translated(area.x() - shift, area.y())
            current = i == self._season_idx
            hovered = self._hover == i
            if current and focused:
                fill_round(p, box, qcolor(PALETTE.accent, FOCUS_FILL_ALPHA), radius)
                p.setPen(qcolor(PALETTE.accent))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(box.adjusted(0.75, 0.75, -0.75, -0.75), radius, radius)
            else:
                fill_round(
                    p, box, qcolor(PALETTE.text, CHIP_HOVER_ALPHA if hovered else 0.07), radius
                )
            p.setPen(qcolor(PALETTE.text, 1.0 if current or hovered else 0.62))
            p.drawText(box, Qt.AlignCenter, self.season_label(season, i))
            if current and not focused:
                underline = QRectF(
                    box.x() + 1.2 * u, box.bottom() + 0.25 * u, box.width() - 2.4 * u, 0.25 * u
                )
                fill_round(p, underline, qcolor(PALETTE.accent), 0.125 * u)
        p.restore()
