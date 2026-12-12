"""Watch the X11 CLIPBOARD and PRIMARY selections (Linux).

Plugs into ``ClipboardWatcher`` as its ``sequence`` / ``reader`` pair:
XFixes owner-change events bump the sequence, and a read returns the text
together with the executable of the process that owns the selection.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

from src.normalize import MAX_LENGTH
from src.watcher import ClipboardBusy

log = logging.getLogger(__name__)

CONVERT_TIMEOUT = 1.0
# PRIMARY changes while the mouse drags, so it is read only once the buttons are
# up and the text has stayed the same for STABLE_SECONDS.
STABLE_SECONDS = 0.5
RELEASE_TIMEOUT = 30.0
STABLE_TRIES = 10
TICK = 0.05


class X11Clipboard:
    """``sequence()`` and ``read()`` for ClipboardWatcher. Use from one thread only."""

    def __init__(
        self,
        watch_primary: Callable[[], bool] = lambda: True,
        source_filter: Callable[[str | None], bool] | None = None,
    ):
        self._watch_primary = watch_primary
        self._source_filter = source_filter
        self._display = None
        self._count = 0
        self._pending: set[int] = set()
        self._started = False

    # --- ClipboardWatcher interface -------------------------------------------

    def sequence(self) -> int:
        self._ensure_open()
        self._pump()
        if not self._started:
            # The watcher's first poll establishes the startup baseline. Do not
            # deliver an old PRIMARY on the next unrelated CLIPBOARD event.
            self._pending.clear()
            self._started = True
        return self._count

    def read(self) -> tuple[str | None, str | None]:
        self._ensure_open()
        if not self._pending:
            return None, None
        selection = self._clipboard if self._clipboard in self._pending else self._primary
        # Pop before conversion: events pumped during the read are new work.
        self._pending.remove(selection)
        try:
            if selection == self._primary:
                return self._read_primary() if self._watch_primary() else (None, None)
            return self._read_once(selection)
        except ClipboardBusy:
            self._pending.add(selection)
            raise
        finally:
            if self._pending:
                # ClipboardWatcher consumes one result per sequence change.
                self._count += 1

    # --- setup -----------------------------------------------------------------

    def open(self) -> None:
        """Connect now, so a missing display or extension fails at startup."""
        self._ensure_open()

    def _ensure_open(self) -> None:
        if self._display is not None:
            return
        from Xlib import X, display
        from Xlib.ext import xfixes

        # After startup only the watcher thread uses this connection.
        self._display = display.Display()
        if not self._display.has_extension("XFIXES"):
            raise RuntimeError("the X server has no XFIXES extension")
        self._display.xfixes_query_version()
        root = self._display.screen().root
        self._root = root
        # Unmapped helper window that receives converted selections.
        self._window = root.create_window(0, 0, 1, 1, 0, X.CopyFromParent)
        atom = self._display.intern_atom
        self._clipboard = atom("CLIPBOARD")
        self._primary = atom("PRIMARY")
        self._utf8 = atom("UTF8_STRING")
        self._property = atom("CLIPBOARD_LINK_OPENER")
        for selection in (self._clipboard, self._primary):
            self._display.xfixes_select_selection_input(
                root, selection, xfixes.XFixesSetSelectionOwnerNotifyMask
            )
        self._display.flush()

    # --- events ----------------------------------------------------------------

    def _pump(self, until: Callable | None = None):
        """Handle queued events; return the first event ``until`` accepts, if any."""
        found = None
        while self._display.pending_events():
            event = self._display.next_event()
            # By name: python-xlib loads extension modules a second time, so the
            # event class is not the one `from Xlib.ext import xfixes` gives.
            if type(event).__name__ == "SetSelectionOwnerNotify":
                self._on_owner_change(event)
            elif found is None and until is not None and until(event):
                found = event
        return found

    def _on_owner_change(self, event) -> None:
        if event.selection not in (self._clipboard, self._primary):
            return
        if not event.owner or (event.selection == self._primary and not self._watch_primary()):
            self._pending.discard(event.selection)
            return
        self._count += 1
        self._pending.add(event.selection)

    # --- reading ---------------------------------------------------------------

    def _read_once(self, selection: int) -> tuple[str | None, str | None]:
        owner = self._owner(selection)
        if not owner:
            return None, None
        source = self._owner_exe(owner)
        if self._source_filter is not None and not self._source_filter(source):
            return None, source
        text = self._convert(selection)
        if self._owner(selection) != owner:
            raise ClipboardBusy()  # replaced while reading; read the new one next tick
        return text, source

    def _read_primary(self) -> tuple[str | None, str | None]:
        if not self._wait_for_release():
            log.info("PRIMARY ignored: mouse button still held")
            return None, None
        text, source = self._read_once(self._primary)
        for _ in range(STABLE_TRIES):
            if text is None:
                return None, source
            self._sleep(STABLE_SECONDS)
            if not self._buttons_up():
                if not self._wait_for_release():
                    return None, None
            again, again_source = self._read_once(self._primary)
            if again == text and again_source == source:
                return text, source
            text, source = again, again_source
        return None, None

    def _buttons_up(self) -> bool:
        from Xlib import X

        mask = self._root.query_pointer().mask
        return not mask & (X.Button1Mask | X.Button2Mask | X.Button3Mask)

    def _wait_for_release(self) -> bool:
        deadline = time.monotonic() + RELEASE_TIMEOUT
        while time.monotonic() < deadline:
            if self._buttons_up():
                return True
            self._sleep(TICK)
        return False

    def _sleep(self, seconds: float) -> None:
        time.sleep(seconds)
        self._pump()
        if self._clipboard in self._pending:
            raise ClipboardBusy()  # interrupt a drag or stability wait for an explicit copy

    def _owner(self, selection: int) -> int:
        owner = self._display.get_selection_owner(selection)
        return getattr(owner, "id", owner) or 0

    def _convert(self, selection: int) -> str | None:
        from Xlib import X

        self._window.delete_property(self._property)
        self._window.convert_selection(selection, self._utf8, self._property, X.CurrentTime)
        self._display.flush()
        deadline = time.monotonic() + CONVERT_TIMEOUT
        notify = None
        while notify is None and time.monotonic() < deadline:
            notify = self._pump(
                lambda e: e.type == X.SelectionNotify and e.requestor.id == self._window.id
                and e.selection == selection and e.target == self._utf8
            )
            if notify is None:
                time.sleep(0.01)
        if notify is None or notify.property != self._property:
            return None
        # X11 lengths are in four-byte units. This fits MAX_LENGTH Unicode
        # characters even at four bytes each, without fetching the remainder.
        prop = self._window.get_property(self._property, self._utf8, 0, MAX_LENGTH)
        self._window.delete_property(self._property)
        self._display.flush()
        if prop is None or prop.property_type != self._utf8 or prop.format != 8 or prop.bytes_after:
            return None  # includes INCR and truncated properties
        try:
            text = bytes(prop.value).decode("utf-8")
        except UnicodeDecodeError:
            return None
        return text if len(text) <= MAX_LENGTH else None

    def _owner_exe(self, window: int) -> str | None:
        # A client can set _NET_WM_PID to any value. Trust only the X server.
        pid = self._client_pid(window)
        return exe_name(pid) if pid else None

    def _client_pid(self, window: int) -> int | None:
        # X-Resource asks the server which local process holds the connection that
        # created the window; GTK's clipboard window carries no _NET_WM_PID.
        try:
            from Xlib.ext import res

            if not self._display.has_extension("X-Resource"):
                return None
            reply = self._display.res_query_client_ids(
                [{"client": window, "mask": res.LocalClientPIDMask}]
            )
            for client in reply.ids:
                if client.spec.mask == res.LocalClientPIDMask and client.value:
                    return int(client.value[0])
        except Exception as error:  # never let the watcher thread die
            log.error("X-Resource PID lookup failed (%s)", type(error).__name__)
        return None


class TrayHostWatch(threading.Thread):
    """Call ``on_change`` once when a new X11 tray host takes over.

    The host owns the ``_NET_SYSTEM_TRAY_S<screen>`` selection. A different
    non-zero owner than the one at start means the icon must be docked again.
    """

    POLL_SECONDS = 2.0

    def __init__(self, on_change: Callable[[], None], owner: Callable[[], int] | None = None):
        super().__init__(name="tray-host-watch", daemon=True)
        self._on_change = on_change
        self._owner = owner
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        disp = None
        try:
            owner = self._owner
            if owner is None:
                disp, owner = _tray_owner_reader()
            first = owner()
            while not self._stop_event.wait(self.POLL_SECONDS):
                current = owner()
                if current and current != first:
                    self._on_change()
                    return
        except Exception:  # never take the app down over the icon
            log.exception("tray host watch failed")
        finally:
            if disp is not None:
                disp.close()


def _tray_owner_reader():
    from Xlib import display

    disp = display.Display()
    selection = disp.intern_atom(f"_NET_SYSTEM_TRAY_S{disp.get_default_screen()}")

    def owner() -> int:
        found = disp.get_selection_owner(selection)
        return getattr(found, "id", found) or 0

    return disp, owner


def exe_name(pid: int, readlink: Callable[[str], str] = os.readlink) -> str | None:
    """Lower-case executable name of ``pid``. None when it cannot be read."""
    try:
        target = readlink(f"/proc/{pid}/exe")
    except OSError:
        return None
    # An executable replaced by an upgrade still runs; the kernel marks it.
    target = target.removesuffix(" (deleted)")
    return os.path.basename(target).lower() or None


def session_problem(environ: dict | None = None) -> str | None:
    """Why this session cannot be watched safely, or None."""
    environ = os.environ if environ is None else environ
    if environ.get("XDG_SESSION_TYPE", "").lower() == "wayland" or environ.get("WAYLAND_DISPLAY"):
        # Through XWayland only X clients are visible, so most copies would have no owner.
        return "Wayland では動作しません（X11 のセッションでログインしてください）"
    if not environ.get("DISPLAY"):
        return "X11 のディスプレイがありません（DISPLAY が未設定）"
    return None
