"""Tray-resident app: watch the clipboard and open copied paths / URLs."""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from functools import partial
from logging.handlers import RotatingFileHandler
from pathlib import Path

from src import __version__
from src.config import (
    ConfigError,
    app_dir,
    load_config,
    load_obsidian_vaults,
    obsidian_config_path,
)
from src.normalize import normalize
from src.opener import launch, plan_launch
from src.osinfo import IS_WINDOWS
from src.policy import decide, source_allowed
from src.watcher import ClipboardWatcher, Deduper, read_clipboard

log = logging.getLogger("clipboard_link_opener")

MUTEX_NAME = "Local\\clipboard_link_opener"
ERROR_ALREADY_EXISTS = 183
LOCK_NAME = "clipboard_link_opener.lock"


class Handler:
    """Check the source, normalize text, apply policy, then dedup and launch.

    Settings and the Obsidian vault list are reloaded when either file changes.
    Invalid or missing settings suspend launches until the next valid save.
    """

    def __init__(self, config_path: Path, home: Path):
        self._config_path = config_path
        self._home = home
        self._dedup = Deduper()
        self._notice_lock = threading.Lock()
        self._notices: dict[str, int] = {}
        self._loaded_key: tuple | None = None
        self._policy = None
        self._vaults: tuple[Path, ...] = ()
        self.paused = threading.Event()
        self._launch_lock = threading.Lock()
        self._once_until = 0.0
        self.on_status_change = None
        self._reload_if_changed(initial=True)

    def _remember(self, category: str) -> None:
        # Only fixed labels enter the tray; never retain copied text or OS errors.
        with self._notice_lock:
            self._notices[category] = self._notices.pop(category, 0) + 1
            if len(self._notices) > 3:
                self._notices.pop(next(iter(self._notices)))

    def recent_notice(self) -> str:
        with self._notice_lock:
            return " / ".join(f"{key} {count}件" for key, count in
                              reversed(self._notices.items())) or "該当なし"

    def watch_primary(self) -> bool:
        """Linux: whether X11 PRIMARY (selection without an explicit copy) is watched."""
        self._reload_if_changed()
        return self._policy is not None and self._policy.watch_primary

    def toggle_pause(self) -> None:
        with self._launch_lock:
            self._once_until = 0.0
            if self.paused.is_set():
                self.paused.clear()
            else:
                self.paused.set()

    def arm_once(self) -> None:
        with self._launch_lock:
            if self.paused.is_set():
                self._once_until = time.monotonic() + 60

    def waiting_once(self) -> bool:
        return self.paused.is_set() and time.monotonic() < self._once_until

    def tray_status(self) -> str:
        if self._policy is None:
            return "設定を読み込めないため自動起動を停止中"
        if self.waiting_once():
            return "次の1件だけ許可中"
        return "一時停止中" if self.paused.is_set() else "監視中"

    def accepts_source(self, source: str | None) -> bool:
        """Check before requesting any clipboard data, and again before use."""
        if self.paused.is_set() and not self.waiting_once():
            return False
        self._reload_if_changed()
        if self._policy is None:
            self._remember("設定ファイルの読み込み失敗")
            log.warning("ignored (no valid settings yet) from %r", source)
            return False
        if not source_allowed(source, self._policy):
            self._remember("許可外のアプリ（source_apps）")
            log.info("ignored (source not allowed) from %r", source)
            return False
        return True

    def __call__(self, text: str, source: str | None = None) -> None:
        if not self.accepts_source(source):
            return
        target = normalize(text, self._home, allow_wrapped_urls=self._policy.allow_wrapped_urls)
        if target is None:
            return
        decision = decide(target, self._policy)
        if decision.action == "reject":
            self._remember({
                "outside allowed roots": "許可外の場所（allowed_roots）",
                "url opening is disabled": "URL無効（open_urls）",
                "does not exist": "ファイルが見つかりません",
            }.get(decision.reason, "安全上の制限"))
            log.info("rejected (%s) from %r", decision.reason, source)
            return
        plan = plan_launch(decision, self._vaults)
        # Dedup only what is about to open, so an ignored or rejected copy
        # never suppresses the next real one (Codex review #6).
        if plan is None:
            self._remember("起動先が未設定")
            return
        with self._launch_lock:
            # 参照先の検査中に停止・期限切れになった場合も開かない。
            if self.paused.is_set() and not self.waiting_once():
                return
            if not self._dedup.should_fire(plan):
                self._remember("重複コピー")
                return
            try:
                launch(plan)
                self._once_until = 0.0
                log.info("%s from %r", decision.action, source)
            except (OSError, ValueError) as error:
                self._remember("関連アプリの起動失敗")
                log.warning("launch failed (%s) from %r", type(error).__name__, source)

    def _change_key(self) -> tuple:
        return (_mtime_ns(self._config_path), _mtime_ns(obsidian_config_path()))

    def _reload_if_changed(self, *, initial: bool = False) -> None:
        before = self._change_key()
        if before == self._loaded_key:
            return
        if self._policy is None and self._loaded_key and before[0] == self._loaded_key[0]:
            # Obsidianの更新だけでは、不正な設定を読み直さない。
            return
        try:
            policy = load_config(self._config_path, self._home, create=initial)
        except ConfigError as error:
            log.error("invalid settings (%s); nothing will open", error)
            self._once_until = 0.0
            policy = None
        vaults = load_obsidian_vaults(obsidian_config_path())
        old_valid = self._policy is not None
        self._policy = policy
        self._vaults = vaults
        # A save during the read leaves the key unrecorded, so the next copy reloads.
        after = self._change_key()
        self._loaded_key = after if after == before else None
        if old_valid != (policy is not None) and self.on_status_change:
            self.on_status_change()
        if policy is not None:
            log.info(
                "config loaded: roots=%d open_urls=%s sources=%d vaults=%d",
                len(policy.allowed_roots),
                policy.open_urls,
                len(policy.source_apps),
                len(vaults),
            )


def _mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def setup_logging(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "app.log"
    handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    return log_path


def acquire_single_instance():
    if not IS_WINDOWS:
        return acquire_lock_file(lock_path())
    import win32api
    import win32event

    mutex = win32event.CreateMutex(None, False, MUTEX_NAME)
    if win32api.GetLastError() == ERROR_ALREADY_EXISTS:
        return None
    return mutex


def lock_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    return (Path(runtime) if os.path.isabs(runtime) else app_dir()) / LOCK_NAME


def acquire_lock_file(path: Path):
    """Open file holding an exclusive flock, or None if another instance holds it.

    The kernel drops the lock when the process exits, so a crash leaves nothing stale.
    """
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")  # noqa: SIM115 - kept open for the life of the process
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def open_with_default_app(path: Path) -> None:
    if IS_WINDOWS:
        os.startfile(str(path))  # noqa: S606
    else:
        from src.opener import LaunchPlan

        launch(LaunchPlan("shell", str(path)))


def import_pystray():
    """pystray, or None when no tray backend works (the app then runs without a tray)."""
    try:
        import pystray

        return pystray
    except Exception as error:  # noqa: BLE001 - a missing GI namespace raises ValueError
        if IS_WINDOWS or os.environ.get("PYSTRAY_BACKEND"):
            log.warning("tray unavailable: %s", error)
            return None
    # Without the AppIndicator GI bindings, fall back to a plain X11 tray icon.
    os.environ["PYSTRAY_BACKEND"] = "xorg"
    try:
        import pystray

        return pystray
    except Exception as error:  # noqa: BLE001
        log.warning("tray unavailable: %s", error)
        return None


def make_icon_image(paused: bool):
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    color = (128, 128, 128, 255) if paused else (37, 99, 235, 255)
    draw.rounded_rectangle((4, 4, 60, 60), radius=12, fill=color)
    # Two chain links
    draw.rounded_rectangle((12, 24, 36, 40), radius=8, outline="white", width=5)
    draw.rounded_rectangle((28, 24, 52, 40), radius=8, outline="white", width=5)
    return image


def run_tray(
    handler: Handler,
    watcher: ClipboardWatcher | None,
    config_path: Path,
    log_path: Path,
    pystray=None,
    notice: str | None = None,
) -> None:
    if pystray is None:
        import pystray

    title = f"Clipboard Link Opener {__version__}"
    if notice:
        title += f"（{notice}）"

    def toggle_pause(icon, _item):
        handler.toggle_pause()
        paused = handler.paused.is_set()
        icon.icon = make_icon_image(paused)
        icon.title = f"{title}（{handler.tray_status()}）"
        log.info("paused" if paused else "resumed")

    def open_file(path: Path):
        return lambda _icon, _item: open_with_default_app(path)

    quitting = threading.Event()

    def quit_app(icon, _item):
        quitting.set()
        if watcher is not None:
            watcher.stop()
        icon.stop()

    def show_reasons(icon, _item):
        if getattr(icon, "HAS_NOTIFICATION", False):
            icon.notify(handler.recent_notice(), "直近の理由（種類別）")
        else:
            icon.title = f"{title} — {handler.recent_notice()}"

    menu = pystray.Menu(
        pystray.MenuItem(
            "一時停止", toggle_pause, checked=lambda _item: handler.paused.is_set()
        ),
        pystray.MenuItem(
            "直近に開かなかった理由を確認",
            show_reasons,
        ),
        pystray.MenuItem(
            lambda _: "次の1件を待機中（最長60秒）" if handler.waiting_once() else "次の1件だけ開く（60秒以内）",
            lambda _icon, _item: handler.arm_once(),
            enabled=lambda _: handler.paused.is_set() and not handler.waiting_once(),
        ),
        pystray.MenuItem(lambda _: handler.tray_status(), lambda _icon, _item: None, enabled=False),
        pystray.MenuItem("設定ファイルを開く", open_file(config_path)),
        pystray.MenuItem("ログを開く", open_file(log_path)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("終了", quit_app),
    )

    def new_icon():
        paused = handler.paused.is_set()
        shown = f"{title}（{handler.tray_status()}）"
        icon = pystray.Icon("clipboard_link_opener", make_icon_image(paused), shown, menu)

        def update_status():
            if not quitting.is_set():
                icon.title = f"{title}（{handler.tray_status()}）"

        handler.on_status_change = update_status
        return icon

    if IS_WINDOWS or not uses_x11_tray(pystray):
        new_icon().run()
        return
    run_redocking(new_icon, quitting)


def uses_x11_tray(pystray) -> bool:
    return getattr(pystray.Icon, "__module__", "") == "pystray._xorg"


def run_redocking(new_icon, quitting: threading.Event, watch_factory=None) -> None:
    """Run an X11 tray icon, recreating it whenever the tray host is replaced.

    GNOME rebuilds its tray (e.g. around the lock screen); pystray tries to
    re-dock only once, at that moment, and the icon stays gone afterwards.
    """
    if watch_factory is None:
        from src.watcher_x11 import TrayHostWatch as watch_factory
    while not quitting.is_set():
        icon = new_icon()
        watch = watch_factory(on_change=icon.stop)
        watch.start()
        try:
            icon.run()
        finally:
            watch.stop()
        if not quitting.is_set():
            log.info("tray host changed; showing the icon again")
            quitting.wait(1.0)


def main() -> int:
    if not IS_WINDOWS:
        return main_linux()
    directory = app_dir()
    log_path = setup_logging(directory)
    mutex = acquire_single_instance()
    if mutex is None:
        log.info("already running; exit")
        return 0
    log.info("start %s", __version__)
    config_path = directory / "config.json"
    handler = Handler(config_path, Path.home())
    reader = partial(read_clipboard, source_filter=handler.accepts_source)
    watcher = ClipboardWatcher(handler, reader=reader)
    watcher.start()
    try:
        run_tray(handler, watcher, config_path, log_path)
    finally:
        watcher.stop()
        log.info("stop")
    return 0


def main_linux() -> int:
    import signal

    from src.watcher_x11 import X11Clipboard, session_problem

    directory = app_dir()
    log_path = setup_logging(directory)
    lock = acquire_single_instance()
    if lock is None:
        log.info("already running; exit")
        return 0
    log.info("start %s", __version__)
    config_path = directory / "config.json"
    handler = Handler(config_path, Path.home())

    problem = session_problem()
    watcher = None
    if problem:
        # The copying app cannot be identified, so nothing is opened at all.
        log.error("not watching: %s", problem)
    else:
        clipboard = X11Clipboard(
            watch_primary=handler.watch_primary, source_filter=handler.accepts_source
        )
        try:
            # Fail at start rather than logging the same error every poll.
            clipboard.open()
        except Exception as error:  # noqa: BLE001
            problem = f"X11 に接続できません: {error}"
            log.error("not watching: %s", problem)
        else:
            watcher = ClipboardWatcher(
                handler, sequence=clipboard.sequence, reader=clipboard.read
            )
            watcher.start()

    pystray = import_pystray()
    try:
        if pystray is not None:
            try:
                run_tray(handler, watcher, config_path, log_path, pystray, problem)
                return 0
            except Exception:  # noqa: BLE001 - no tray host: keep working without one
                log.exception("tray failed; running without a tray")
        if watcher is None:
            return 1
        stopped = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(signum, lambda *_args: stopped.set())
        log.info("running without a tray")
        while not stopped.wait(1.0):
            if not watcher.is_alive():
                log.error("clipboard watcher stopped")
                return 1
        return 0
    finally:
        if watcher is not None:
            watcher.stop()
        log.info("stop")


if __name__ == "__main__":
    sys.exit(main())
