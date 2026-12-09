"""Checking for, downloading and launching a QiTV update; no widgets (they are ui/'s).

`check_for_updates` asks GitHub for the latest release on a QThread, `start_download` fetches
it on another, and `perform_update` launches it once the background work stopped
(`call_before_update`): on Windows the new executable replaces this one; on macOS the disk
image opens and QiTV quits, for the user to drag the new QiTV over this one (Finder cannot
replace a running app). A zip (a release before the disk images) and Linux: the user replaces
the app. What the user sees (the update prompt, progress and errors) is the `UpdateUI` the
caller passes: ui/update_dialogs.py's dialogs.
"""

import itertools
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Callable, List, Optional, Protocol, Tuple, TypeAlias
import weakref

from PySide6.QtCore import (
    QCoreApplication,
    QObject,
    QStandardPaths,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from packaging.version import parse

from services.config_manager import ConfigManager, get_app_version
from services.i18n import tr
from services.lazy_import import lazy_module
from services.redact import safe_message
from services.thread_cleanup import ThreadCleanup, has_pending_threads

logger = logging.getLogger(__name__)
requests = lazy_module("requests")

# Platform-specific asset name patterns
ASSET_PATTERNS = {
    "Windows": "qitv-windows.exe",
    # qitv-macos-universal or qitv-macos-intel: a .dmg and a .zip (a .zip alone before 2.3)
    "Darwin": "qitv-macos",
    "Linux": "qitv-linux",
}
# A cancelled download's `failed` message: English, never shown (ui/update_dialogs.py).
DOWNLOAD_CANCELLED = "Download cancelled"
# How long `open` may take to hand the disk image to macOS (it returns once macOS has it).
OPEN_TIMEOUT_S = 15.0


class UpdateUI(Protocol):
    """What the user sees of an update (ui/update_dialogs.py)."""

    def up_to_date(self) -> None: ...  # a manual check found nothing newer

    def check_failed(self, message: str) -> None: ...  # a manual check failed

    def update_available(self, info: dict, config_manager, manual: bool) -> None: ...

    def launch_failed(self, downloaded_path: str, release_url: str) -> None: ...

    def downloaded(self, downloaded_path: str) -> None: ...  # replace the app by hand

    # macOS: quit and open the disk image now? `then(yes)` once answered (2.13.1: nothing waits)
    def confirm_quit_and_open(self, then: Callable[[bool], None]) -> None: ...

    # Windows, its download's card taken away: quit and install now? `then(yes)` (2.13.1)
    def confirm_quit_and_install(self, then: Callable[[bool], None]) -> None: ...

    # 2.6: quit while recording? `then(quit)` once answered
    def confirm_stop_recordings(self, question: str, then: Callable[[bool], None]) -> None: ...


# Keep references to background threads/workers to avoid premature GC
_update_jobs: List[Tuple[QThread, "UpdateWorker"]] = []
# Run before a self-update waits for background threads, and undone when its launch fails
# (weak: a closed window may go).
_Hook: TypeAlias = "weakref.WeakMethod[Callable[[], None]]"
_before_update: List[Tuple[_Hook, Optional[_Hook]]] = []
_undo_update: List[_Hook] = []
_quit_note: Optional[Callable[[], Optional[Callable[[], str]]]] = None  # set_quit_note's


def call_before_update(
    method: Callable[[], None], undo: Optional[Callable[[], None]] = None
) -> None:
    """Run the bound `method` before a self-update waits for background threads (Windows's,
    or macOS's disk image).

    For work whose thread stays up for the whole run until told to stop: the live
    time-shift engine's supervisor (services/live/engine.py) would make the wait endless.
    `undo` runs if the update then fails to launch and QiTV goes on. Each runs once: an
    owner that goes on registers again.
    """
    _before_update[:] = [hook for hook in _before_update if hook[0]() is not None]
    _before_update.append(
        (weakref.WeakMethod(method), weakref.WeakMethod(undo) if undo is not None else None)
    )


def _call(refs: List[_Hook], what: str) -> None:
    for ref in refs:
        method = ref()
        if method is None:
            continue
        try:
            method()
        except Exception:
            logger.exception("Could not %s", what)


def _run_before_update() -> None:
    hooks, _before_update[:] = list(_before_update), []
    _call([stop for stop, _undo in hooks], "prepare for the update")
    _undo_update.extend(undo for stop, undo in hooks if undo is not None and stop() is not None)


def _undo_before_update() -> None:
    hooks, _undo_update[:] = list(_undo_update), []
    _call(hooks, "go on after the failed update")


class UpdateWorker(QObject):
    finished = Signal(object)
    error = Signal(str)

    @Slot()
    def run(self):
        repo = "ozankaraali/QiTV"
        api_url = f"https://api.github.com/repos/{repo}/releases/latest"
        try:
            response = requests.get(api_url, timeout=5)
            response.raise_for_status()
            latest_release = response.json()
            latest_version = extract_version_from_tag(latest_release.get("name", ""))
            if latest_version and compare_versions(latest_version, get_app_version()):
                assets = latest_release.get("assets", [])
                download_url, file_size = get_download_url_for_platform(assets)
                self.finished.emit(
                    {
                        "version": latest_version,
                        "url": latest_release.get("html_url", ""),
                        "download_url": download_url,
                        "file_size": file_size,
                    }
                )
            else:
                self.finished.emit(None)
        except requests.RequestException as e:
            self.error.emit(str(e))


def check_for_updates(
    config_manager: Optional[ConfigManager] = None,
    manual: bool = False,
    ui: Optional[UpdateUI] = None,
):
    """Check for updates in background.

    Args:
        config_manager: Used to persist skip-version and reminder preferences.
        manual: If True, bypass skipped-version check and show "up to date"
                or error dialogs. Automatic checks (manual=False) are silent
                when no newer version is available and honour the skipped
                version stored in config.
        ui: What the user sees (None: the log only).
    """
    thread = QThread()
    worker = UpdateWorker()
    worker.moveToThread(thread)

    update_result = None
    update_error = None

    def on_finished(result):
        nonlocal update_result
        update_result = result
        thread.quit()

    def on_error(msg):
        nonlocal update_error
        update_error = msg
        thread.quit()

    def _cleanup(_thread):
        _update_jobs.remove((thread, worker))
        app = QCoreApplication.instance()
        if update_error is not None:
            logger.warning("Error checking for updates: %s", safe_message(update_error))
            if manual and app and ui is not None:
                QTimer.singleShot(0, app, lambda: ui.check_failed(update_error))
            return
        if app is None or ui is None:
            return
        if update_result:
            version = update_result.get("version", "")
            # For automatic checks, skip if user previously chose to skip this version
            if (
                not manual
                and config_manager
                and version
                and config_manager.skipped_update_version == version
            ):
                logger.debug("Skipping update dialog for version %s (user skipped)", version)
                return
            QTimer.singleShot(
                0, app, lambda: ui.update_available(update_result, config_manager, manual)
            )
        elif manual:
            QTimer.singleShot(0, app, ui.up_to_date)

    thread.started.connect(worker.run)
    worker.finished.connect(on_finished, Qt.DirectConnection)
    worker.error.connect(on_error, Qt.DirectConnection)
    ThreadCleanup(thread, worker).finished.connect(_cleanup)
    _update_jobs.append((thread, worker))
    thread.start()


def save_settings(config_manager: ConfigManager) -> None:
    """Save the update preferences; a locked or read-only config.json is logged, not raised
    (as TVWindow.save_config does): the update flow goes on, the setting applies until quit."""
    try:
        config_manager.save_config()
    except Exception as e:
        logger.warning("Couldn't save the settings: %s", safe_message(e))


def skip_version(config_manager: Optional[ConfigManager], version: str):
    """Record a version to skip in future automatic checks."""
    if config_manager is None:
        logger.warning("Cannot skip version: no config_manager provided")
        return
    config_manager.skipped_update_version = version
    save_settings(config_manager)
    logger.info("Skipping future prompts for version %s", version)


def disable_update_reminders(config_manager: Optional[ConfigManager]):
    """Turn off automatic update checks entirely.

    Re-enable in Settings or via Help > Check for Updates.
    """
    if config_manager is None:
        logger.warning("Cannot disable update reminders: no config_manager provided")
        return
    config_manager.check_updates = False
    save_settings(config_manager)
    logger.info("Automatic update reminders disabled")


def extract_version_from_tag(tag):
    # Handle common tag formats like 'v1.2.3', 'release-1.2.3', or '1.2.3'
    match = re.search(r"(\d+\.\d+\.\d+)", tag)
    if match:
        return match.group(0)
    else:
        logger.info("Unexpected version format found: '%s'", tag)
        return None


def compare_versions(latest_version, current_version):
    return parse(latest_version) > parse(current_version)


def get_download_url_for_platform(assets: list) -> Tuple[Optional[str], int]:
    """Returns (download_url, file_size) for the current platform's asset."""
    system = platform.system()
    pattern = ASSET_PATTERNS.get(system)

    if not pattern:
        return None, 0

    if system == "Darwin":
        # Intel Macs get the Intel build, Apple silicon the universal one; the disk image
        # before the zip (a release before 2.3 has zips alone), then any macOS build.
        machine = "intel" if platform.machine() == "x86_64" else "universal"
        builds = [asset for asset in assets if pattern in asset.get("name", "")]
        if builds:
            best = min(
                builds,
                key=lambda asset: (
                    machine not in asset.get("name", ""),
                    not is_disk_image(asset.get("name", "")),
                ),
            )
            return best.get("browser_download_url"), best.get("size", 0)
    else:
        for asset in assets:
            name = asset.get("name", "")
            if name == pattern or name.startswith(pattern):
                return asset.get("browser_download_url"), asset.get("size", 0)

    return None, 0


def is_disk_image(name: str) -> bool:
    """A macOS disk image (.dmg): QiTV.app beside a shortcut to Applications."""
    return name.lower().endswith(".dmg")


def get_downloads_folder() -> Path:
    """Where an update downloads: on macOS QiTV's own cache folder (2.7.1: macOS asks before an
    app touches the Downloads folder, and an ad-hoc signed app's Allow may not stick, so it
    asked again and again), made when missing; elsewhere the user's Downloads folder as the
    system names it (a Linux desktop in another language has its own name for it), made when
    missing, else the home folder."""
    if platform.system() == "Darwin":
        folder = Path.home() / "Library" / "Caches" / "QiTV" / "Updates"
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    if location:
        try:
            Path(location).mkdir(parents=True, exist_ok=True)
            return Path(location)
        except OSError as e:
            logger.warning(
                "No Downloads folder (%s): the update goes to the home folder", safe_message(e)
            )
    return Path.home()


def download_target(folder: Path, filename: str, url: str, running: Optional[str] = None) -> Path:
    """Where the update from `url` is saved: `filename` in `folder`; but never over the program
    running now (`running`, by default a packaged QiTV's own file): a browser saves QiTV in
    Downloads and it runs from there, and the system refuses the write (Windows: permission
    denied; Linux: text file busy). Then the name takes the release's version, beside it
    (qitv-windows-2.9.0.exe)."""
    target = folder / filename
    if running is None and getattr(sys, "frozen", False):
        running = sys.executable
    try:
        clash = bool(running) and target.exists() and os.path.samefile(target, str(running))
    except OSError:
        clash = False
    if not clash:
        return target
    # The release's tag is in its download address: .../releases/download/v2.9.0/<asset>
    found = re.search(r"\d+\.\d+\.\d+", url.rsplit("/", 1)[0])
    stem, suffix = os.path.splitext(filename)
    return folder / f"{stem}-{found.group(0) if found else 'new'}{suffix}"


_parts = itertools.count(1)  # each download's own part file (2.13.1: never two writers of one)


def part_path(download_path: Path) -> Path:
    """Where a download is written before it takes `download_path`'s name: a hidden file of
    this run (its pid) and this download (a number) alone."""
    return download_path.with_name(f".{download_path.name}.{os.getpid()}.{next(_parts)}.part")


def _make_runnable(path: Path) -> None:
    """A Linux build as downloaded cannot start: it may run for whoever may read it."""
    try:
        mode = path.stat().st_mode
        path.chmod(mode | (mode & 0o444) >> 2)
    except OSError as e:
        logger.warning("The update could not be made runnable: %s", safe_message(e))


class UpdateDownloader(QObject):
    """Downloads update file in background thread with progress reporting."""

    progress = Signal(int, int)  # bytes_downloaded, total_bytes
    finished = Signal(str)  # path to downloaded file
    error = Signal(str)

    def __init__(self, url: str, expected_size: int):
        super().__init__()
        self.url = url
        self.expected_size = expected_size
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    @Slot()
    def run(self):
        part: Optional[Path] = None  # the download under way, under a name of its own
        try:
            # Extract filename from URL
            filename = self.url.split("/")[-1]
            download_path = download_target(get_downloads_folder(), filename, self.url)
            # Written under another name, then renamed: the file of that name is replaced
            # whole, never rewritten (macOS may still have an earlier update's image mounted
            # from it, and would not open this one; a copy of QiTV may be running from it).
            part = part_path(download_path)

            # Use longer read timeout for large files
            response = requests.get(self.url, stream=True, timeout=(30, 120))
            response.raise_for_status()

            total_size = int(response.headers.get("content-length", self.expected_size))
            downloaded = 0
            last_progress_update = 0
            chunk_size = 65536  # 64KB chunks for better performance

            with open(part, "wb") as f:
                for chunk in response.iter_content(chunk_size=chunk_size):
                    if self._cancelled:
                        self.error.emit(DOWNLOAD_CANCELLED)
                        return

                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        # Throttle progress updates to every 500KB to avoid overwhelming the Qt
                        # event loop
                        if (
                            downloaded - last_progress_update >= 512 * 1024
                            or downloaded >= total_size
                        ):
                            self.progress.emit(downloaded, total_size)
                            last_progress_update = downloaded

            # Verify download size: a disk image whole (`open` succeeds before macOS checks
            # it, and QiTV would quit for a damaged one), anything else within 10%.
            short = (
                downloaded < total_size
                if is_disk_image(filename)
                else downloaded < total_size * 0.9
            )
            if total_size > 0 and short:
                self.error.emit(
                    tr(
                        "Download incomplete: {done}/{total} bytes",
                        done=downloaded,
                        total=total_size,
                    )
                )
                return

            os.replace(part, download_path)
            part = None
            if platform.system() == "Linux":
                _make_runnable(download_path)
            self.finished.emit(str(download_path))

        except requests.RequestException as e:  # shown by the download dialog
            self.error.emit(tr("Download failed: {error}", error=e))
        except OSError as e:
            self.error.emit(tr("Failed to save file: {error}", error=e))
        finally:
            if part is not None:  # cancelled, short or failed: nothing half-written stays
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass


# Keep reference to download jobs to avoid GC
_download_jobs: List[Tuple[QThread, UpdateDownloader]] = []


def start_download(
    download_url: str,
    file_size: int,
    *,
    progress: Callable[[int, int], None],
    finished: Callable[[str], None],
    failed: Callable[[str], None],
) -> Callable[[], None]:
    """Download the update on a QThread; returns what cancels it.

    The callbacks run on the GUI thread: `progress(downloaded, total)`, then `finished(path)`
    or `failed(message)` (also "Download cancelled"). One at a time (2.13.1): while one runs,
    another is refused (logged; its callbacks never run, and what it returns cancels nothing):
    ui/update_dialogs.py shows the one running instead.
    """
    if _download_jobs:
        logger.warning("An update download runs already: another one is not started")
        return lambda: None
    thread = QThread()
    downloader = UpdateDownloader(download_url, file_size)
    downloader.moveToThread(thread)

    # QTimer.singleShot(0, app, fn) ensures fn runs on the main/GUI thread.
    # Signals from a blocking worker delivered via QueuedConnection to Python
    # closures lack thread affinity and may run on the worker thread, which
    # crashes macOS (NSWindow operations must be on the Main Thread).
    app = QCoreApplication.instance()
    downloaded_path = None
    download_error = None
    completed = False

    def on_progress(downloaded: int, total: int):
        def _update():
            if not completed:
                progress(downloaded, total)

        if app:
            QTimer.singleShot(0, app, _update)

    def on_finished(path: str):
        nonlocal downloaded_path
        downloaded_path = path
        thread.quit()

    def on_error(error_msg: str):
        nonlocal download_error
        download_error = error_msg
        thread.quit()

    def _cleanup(_thread):
        nonlocal completed
        completed = True
        _download_jobs.remove((thread, downloader))
        if app:
            if downloaded_path is not None:
                path = downloaded_path
                QTimer.singleShot(0, app, lambda: finished(path))
            elif download_error is not None:
                message = download_error
                QTimer.singleShot(0, app, lambda: failed(message))

    thread.started.connect(downloader.run)
    downloader.progress.connect(on_progress, Qt.DirectConnection)
    downloader.finished.connect(on_finished, Qt.DirectConnection)
    downloader.error.connect(on_error, Qt.DirectConnection)
    ThreadCleanup(thread, downloader).finished.connect(_cleanup)

    _download_jobs.append((thread, downloader))
    thread.start()
    return downloader.cancel


def set_quit_note(note: Optional[Callable[[], str]]) -> None:
    """2.6: what quitting now would stop, as a question ("" while nothing would): asked
    before an update quits QiTV (the window's recordings). Held weakly when a method."""
    global _quit_note
    if note is None:
        _quit_note = None
    elif hasattr(note, "__self__"):
        _quit_note = weakref.WeakMethod(note)
    else:
        _quit_note = lambda: note  # noqa: E731


def _unless_kept_recording(ui: UpdateUI, go: Callable[[], None]) -> None:
    """`go` (the update quits QiTV), but while channels record only once the user said to
    stop them: kept, the update does not quit. Asked when it is to quit, not before."""
    ref = _quit_note
    note = ref() if ref is not None else None
    question = note() if note is not None else ""
    if not question:
        go()
        return
    ui.confirm_stop_recordings(question, lambda stop: go() if stop else None)


def linux_replace_target(
    executable: Optional[str] = None, *, frozen: Optional[bool] = None
) -> Optional[str]:
    """The installed Linux binary that an in-app update can atomically replace, or None
    when running from source or from a read-only folder (e.g. /usr/local/bin)."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if not is_frozen:
        return None
    if executable is None:
        from services.file_types import own_executable

        executable = own_executable()
    target = os.path.realpath(executable)
    parent = os.path.dirname(target) or "."
    if not os.path.isfile(target) or not os.access(parent, os.W_OK | os.X_OK):
        return None
    return target


def _replace_linux_binary(downloaded_path: str, target: str) -> None:
    """Stage `downloaded_path` beside `target` and atomically rename it into place.

    POSIX rename replaces the directory entry while the old inode keeps executing, so the
    running binary can safely overwrite itself before launching the new copy.
    """
    target_path = Path(target)
    staged = target_path.with_name(f".{target_path.name}.{os.getpid()}.update")
    try:
        mode = 0o755
        try:
            mode = stat.S_IMODE(os.stat(target).st_mode) | 0o755
        except OSError:
            pass
        shutil.copy2(downloaded_path, staged)
        os.chmod(staged, mode)
        os.replace(staged, target)
    except OSError:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        if not os.path.samefile(downloaded_path, target):
            os.unlink(downloaded_path)
    except OSError:
        pass


def _linux_relaunch_env() -> dict[str, str]:
    """Clean environment for the newly replaced Linux binary: strip this PyInstaller run's
    bundle paths (LD_LIBRARY_PATH, bundled VLC/CA variables, PyInstaller 6.9+ parent-process
    tracking, splash IPC) so the new process unpacks fresh instead of reusing this process's
    temp dir."""
    from services.external_players import player_env

    env = player_env(system="Linux", frozen=True)
    for var in (
        "_MEIPASS2",
        "_PYI_SPLASH_IPC",
        "_PYI_ARCHIVE_FILE",
        "_PYI_APPLICATION_HOME_DIR",
        "_PYI_PARENT_PROCESS_LEVEL",
    ):
        env.pop(var, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env["PYINSTALLER_SUPPRESS_SPLASH_SCREEN"] = "1"
    return env


def perform_update(
    downloaded_path: str, release_url: str, ui: UpdateUI, *, ask_first: bool = False
):
    """Execute platform-specific update process; each question answers through its callback
    (2.13.1), the update going on from the answer. `ask_first`: the download went on unseen
    (its card taken away), or came in earlier: Windows and Linux ask too before QiTV quits
    for it, as macOS always does."""
    system = platform.system()

    if system == "Windows":

        def install() -> None:
            _unless_kept_recording(
                ui, lambda: _perform_windows_update(downloaded_path, release_url, ui)
            )

        if ask_first:  # Or not now: the new QiTV waits in Downloads, offered at the next check
            ui.confirm_quit_and_install(lambda now: install() if now else None)
        else:
            install()
    elif system == "Linux" and (linux_target := linux_replace_target()) is not None:

        def install_linux() -> None:
            _unless_kept_recording(
                ui, lambda: _perform_linux_update(downloaded_path, release_url, linux_target, ui)
            )

        if ask_first:
            ui.confirm_quit_and_install(lambda now: install_linux() if now else None)
        else:
            install_linux()
    elif system == "Darwin" and is_disk_image(downloaded_path):

        def answered(now: bool) -> None:
            if now:  # Or not now: the image waits in Downloads.
                _unless_kept_recording(
                    ui, lambda: _perform_macos_update(downloaded_path, release_url, ui)
                )

        ui.confirm_quit_and_open(answered)
    else:
        ui.downloaded(downloaded_path)  # a zip, or an unreplaceable Linux install: by hand


def _perform_linux_update(
    downloaded_path: str, release_url: str, target: str, ui: Optional[UpdateUI] = None
):
    """Linux: replace the binary off the GUI thread, launch the new copy with --replacing
    (so single_instance waits for this process to finish quitting), then quit."""
    app = QCoreApplication.instance()
    _run_before_update()  # once: later retries find nothing left to stop
    if app and has_pending_threads():
        QTimer.singleShot(
            25,
            app,
            lambda: _perform_linux_update(downloaded_path, release_url, target, ui),
        )
        return

    def finish(error: Optional[OSError]) -> None:
        if error is not None:
            logger.error("Failed to install update: %s", safe_message(error))
            _launch_failed(downloaded_path, release_url, ui)
            return
        try:
            subprocess.Popen(
                [target, "--replacing"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=_linux_relaunch_env(),
            )
            _close_all_windows(app)
        except OSError as e:
            logger.error("Failed to launch update: %s", safe_message(e))
            _launch_failed(downloaded_path, release_url, ui)

    def worker() -> None:
        err: Optional[OSError] = None
        try:
            _replace_linux_binary(downloaded_path, target)
        except OSError as e:
            err = e
        if app is not None:
            QTimer.singleShot(0, app, lambda: finish(err))
        else:
            finish(err)

    threading.Thread(target=worker, name="qitv-linux-update", daemon=True).start()


def _perform_windows_update(downloaded_path: str, release_url: str, ui: Optional[UpdateUI] = None):
    """Windows: launch new exe with --replace flag, then quit."""
    app = QCoreApplication.instance()
    _run_before_update()  # once: later retries find nothing left to stop
    if app and has_pending_threads():
        QTimer.singleShot(
            25, app, lambda: _perform_windows_update(downloaded_path, release_url, ui)
        )
        return

    # The installed QiTV, which the new copy writes itself over: for PyInstaller,
    # sys.executable is the original .exe (not the temp extraction folder); in a run that is
    # itself an update's copy, it is the installed one that copy replaced (file_types).
    from services.file_types import own_executable

    original_exe = own_executable()

    try:
        # Launch the downloaded exe with --replace flag. It shows no splash (main.wants_splash),
        # nor its bootloader's: that one would stand on top for its whole unpack, before its
        # Python could close it (PyInstaller reads the variable as the exe starts).
        subprocess.Popen(
            [downloaded_path, "--replace", original_exe],
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            env=dict(os.environ, PYINSTALLER_SUPPRESS_SPLASH_SCREEN="1"),
        )

        _close_all_windows(app)

    except OSError as e:
        logger.error("Failed to launch update: %s", safe_message(e))
        _launch_failed(downloaded_path, release_url, ui)


def _perform_macos_update(downloaded_path: str, release_url: str, ui: Optional[UpdateUI] = None):
    """macOS: open the downloaded disk image, then quit, so that the user can drag its QiTV
    onto Applications (Finder cannot replace a running app)."""
    app = QCoreApplication.instance()
    _run_before_update()  # once: later retries find nothing left to stop
    if app and has_pending_threads():
        QTimer.singleShot(25, app, lambda: _perform_macos_update(downloaded_path, release_url, ui))
        return
    try:
        # `open` exits once macOS has the image (Finder then shows its window); its exit is
        # polled, never waited for.
        process = subprocess.Popen(
            ["open", downloaded_path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as e:
        logger.error("Failed to open the update: %s", safe_message(e))
        _launch_failed(downloaded_path, release_url, ui)
        return
    deadline = time.monotonic() + OPEN_TIMEOUT_S
    _when_opened(process, deadline, downloaded_path, release_url, ui)


def _when_opened(
    process: subprocess.Popen,
    deadline: float,
    downloaded_path: str,
    release_url: str,
    ui: Optional[UpdateUI],
) -> None:
    """Quit once `open` handed the disk image to macOS (polled: the GUI never waits)."""
    app = QCoreApplication.instance()
    code = process.poll()
    if code is None and app is not None and time.monotonic() < deadline:
        QTimer.singleShot(
            50, app, lambda: _when_opened(process, deadline, downloaded_path, release_url, ui)
        )
        return
    if code == 0:
        _close_all_windows(app)
        return
    logger.error("Failed to open the update: %s", "no answer" if code is None else f"exit {code}")
    _launch_failed(downloaded_path, release_url, ui)


def _close_all_windows(app: Optional[QCoreApplication]) -> None:
    """Run the normal window shutdown paths, then QiTV quits (a QApplication's)."""
    close_all = getattr(app, "closeAllWindows", None)
    if close_all is not None:
        close_all()


def _launch_failed(downloaded_path: str, release_url: str, ui: Optional[UpdateUI]) -> None:
    _undo_before_update()  # QiTV goes on: restart what the update stopped
    if ui is not None:
        ui.launch_failed(downloaded_path, release_url)
