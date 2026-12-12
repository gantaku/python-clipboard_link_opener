"""X11 ownership, bounded conversions and pending selections without a display."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.normalize import MAX_LENGTH
from src.policy import Policy, source_allowed
from src.watcher import ClipboardBusy
from src.watcher_x11 import X11Clipboard


@pytest.fixture
def clipboard(monkeypatch):
    clip = X11Clipboard()
    clip._display = Mock()
    clip._display.pending_events.return_value = 0
    clip._clipboard, clip._primary = 1, 2
    clip._utf8, clip._property, clip._incr = 3, 4, 5
    clip._window = Mock(id=6)
    clip._owner = Mock(return_value=7)
    clip._client_pid = Mock(return_value=10)
    monkeypatch.setattr("src.watcher_x11.exe_name", lambda pid: "code" if pid == 10 else "other")
    clip.sequence()  # startup baseline, as in ClipboardWatcher.run
    return clip


def notify(clip, selection):
    clip._on_owner_change(SimpleNamespace(selection=selection, owner=7))


@pytest.mark.parametrize("server_pid", [None, 99])
def test_only_server_verified_sources_can_request_text(clipboard, server_pid):
    policy = Policy((), source_apps=frozenset({"code"}))
    clipboard._source_filter = lambda source: source_allowed(source, policy)
    clipboard._client_pid.return_value = server_pid
    clipboard._window_pid = Mock(return_value=10)  # untrusted window claims to be code
    clipboard._convert = Mock(return_value="private")
    notify(clipboard, clipboard._clipboard)
    assert clipboard.read()[0] is None
    clipboard._window_pid.assert_not_called()
    clipboard._convert.assert_not_called()


def test_explicit_any_source_setting_allows_unknown_owner(clipboard):
    clipboard._client_pid.return_value = None
    clipboard._window_pid = Mock(return_value=10)
    clipboard._convert = Mock(return_value="ok")
    notify(clipboard, clipboard._clipboard)
    assert clipboard.read() == ("ok", None)


@pytest.mark.parametrize("order", [(1, 2), (2, 1), (2, 2, 1, 1)])
def test_both_selections_get_a_turn_with_explicit_copy_first(clipboard, order):
    clipboard._read_primary = Mock(return_value=("selection", "code"))
    clipboard._convert = Mock(return_value="copy")
    before = clipboard.sequence()
    for selection in order:
        notify(clipboard, selection)
    first = clipboard.sequence()
    assert first != before
    assert clipboard.read() == ("copy", "code")
    second = clipboard.sequence()
    assert second != first
    assert clipboard.read() == ("selection", "code")
    assert clipboard.sequence() == second
    assert clipboard.read() == (None, None)


def test_busy_copy_and_changes_during_conversion_are_not_lost(clipboard):
    def convert(selection):
        notify(clipboard, clipboard._primary)
        return "copy"

    clipboard._convert = convert
    clipboard._owner.side_effect = [7, 8, 8, 8]
    clipboard._read_primary = Mock(return_value=("new", "code"))
    notify(clipboard, clipboard._clipboard)
    with pytest.raises(ClipboardBusy):
        clipboard.read()
    assert clipboard.read() == ("copy", "code")
    assert clipboard.read() == ("new", "code")
    assert clipboard.read() == (None, None)


def test_a_queued_primary_is_skipped_if_disabled_before_read(clipboard):
    notify(clipboard, clipboard._primary)
    clipboard._watch_primary = lambda: False
    clipboard._read_primary = Mock(return_value=("selection", "code"))
    assert clipboard.read() == (None, None)
    clipboard._read_primary.assert_not_called()


def test_copy_interrupts_a_drag_and_primary_is_retried(clipboard, monkeypatch):
    monkeypatch.setattr("src.watcher_x11.time.sleep", lambda _: None)
    clipboard._buttons_up = Mock(side_effect=[False, True])
    clipboard._pump = lambda: notify(clipboard, clipboard._clipboard)
    clipboard._convert = Mock(return_value="copy")
    notify(clipboard, clipboard._primary)
    with pytest.raises(ClipboardBusy):
        clipboard.read()
    assert clipboard.read() == ("copy", "code")
    clipboard._pump = lambda: None
    clipboard._buttons_up = Mock(return_value=True)
    clipboard._convert.return_value = "selected"
    assert clipboard.read() == ("selected", "code")


def test_startup_selection_is_not_delivered_with_a_later_copy(clipboard):
    clipboard._started = False
    notify(clipboard, clipboard._primary)
    clipboard.sequence()
    notify(clipboard, clipboard._clipboard)
    clipboard._convert = Mock(return_value="copy")
    assert clipboard.read() == ("copy", "code")
    assert clipboard.read() == (None, None)


@pytest.mark.parametrize(
    "data, remaining, prop_type, expected",
    [
        ("😀".encode() * MAX_LENGTH, 0, 3, "😀" * MAX_LENGTH),
        (b"a" * (MAX_LENGTH + 1), 0, 3, None),
        (b"https://example.com", 100000, 3, None),
        (b"abc", 0, 5, None),  # INCR
        (b"\xff", 0, 3, None),
    ],
    ids=["max-unicode", "too-many-characters", "partial-result", "incremental", "invalid-utf8"],
)
def test_conversion_makes_one_bounded_request(clipboard, monkeypatch, data, remaining, prop_type, expected):
    constants = SimpleNamespace(CurrentTime=0, NONE=0, SelectionNotify=31, AnyPropertyType=0)
    monkeypatch.setitem(sys.modules, "Xlib", SimpleNamespace(X=constants))
    clipboard._pump = Mock(return_value=SimpleNamespace(property=clipboard._property))
    clipboard._window.get_property.return_value = SimpleNamespace(
        value=data, property_type=prop_type, format=8, bytes_after=remaining
    )
    clipboard._window.get_full_property.return_value = clipboard._window.get_property.return_value
    assert clipboard._convert(clipboard._clipboard) == expected
    clipboard._window.get_property.assert_called_once_with(
        clipboard._property, clipboard._utf8, 0, MAX_LENGTH
    )
    clipboard._window.get_full_property.assert_not_called()
