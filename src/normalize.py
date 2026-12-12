"""Turn copied text into an openable target (local path or http(s) URL).

Pure functions only: no disk access here. Existence and allowed-root checks
live in ``policy``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from src.osinfo import IS_WINDOWS

MAX_LENGTH = 2048

_WRAPPERS = (
    ("`", "`"),
    ('"', '"'),
    ("'", "'"),
    ("「", "」"),
    ("『", "』"),
    ("<", ">"),
    ("(", ")"),
    ("（", "）"),
)
# Fullwidth opening brackets and slashes are included because a selection often
# runs one character into the Japanese text that follows a path. Closing brackets
# are not: "資料（最終）" is a valid name.
_TRAILING_PUNCT = "。、，．,;:.：；（「『【／"

# ASCII only: Japanese has no spaces, so "https://a/x.htmlは…" would otherwise
# match as one URL. Terminals print non-ASCII URLs percent-encoded.
_URL_RE = re.compile(
    r"^https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$", re.IGNORECASE
)
_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_POSIX_DRIVE_RE = re.compile(r"^/(?:mnt/)?([A-Za-z])(?:/(.*))?$")
_LINE_RE = re.compile(r"^(?P<path>.+?)(?::(?P<line>\d+)(?::\d+|-\d+)?|#L(?P<gh>\d+))$")


@dataclass(frozen=True)
class Target:
    kind: Literal["path", "url"]
    path: Path | None = None
    line: int | None = None
    url: str | None = None


def normalize(text: str | None, home: Path, *, allow_wrapped_urls: bool = False) -> Target | None:
    """Return a Target when the whole text is a single path or URL, else None."""
    if not text or len(text) > MAX_LENGTH:
        return None
    candidate = _clean(_join_wrapped_lines(text))
    if not candidate:
        return None
    if _URL_RE.match(candidate):
        # Check the original input, including a break inside the scheme.
        if not allow_wrapped_urls and text.splitlines() != [text]:
            return None
        return Target(kind="url", url=candidate)
    if candidate.lower().startswith("file:"):
        # The line comes only from the URI fragment; a decoded "%23L10" is part of the name.
        parsed = _file_uri_to_path(candidate)
        if parsed is None:
            return None
        path_text, line = parsed
    else:
        path_text, line = _split_line_suffix(candidate)
        # `"C:\a.md":42` -> quotes remain around the path once the line is split off.
        path_text = _clean(path_text) if line is not None else path_text
    path = _to_windows_path(path_text, home) if IS_WINDOWS else _to_posix_path(path_text, home)
    if path is None:
        return None
    return Target(kind="path", path=path, line=line)


_TOKEN_START_RE = re.compile(
    r"^(?:https?://|file:|[A-Za-z]:[\\/]|~|/(?:mnt/)?[A-Za-z]/|\\)", re.IGNORECASE
)
# On Linux any "/" may start a new path, so a continuation starting with one is refused.
_POSIX_TOKEN_START_RE = re.compile(r"^(?:https?://|file:|~|/|\\)", re.IGNORECASE)
_URL_START_RE = re.compile(r"^https?://", re.IGNORECASE)


def _join_wrapped_lines(text: str) -> str:
    # Terminals hard-wrap long paths and indent the continuation. A continuation
    # that starts like a new path/URL means several items were copied: refuse.
    parts = [part.strip() for part in text.splitlines() if part.strip()]
    token_start = _TOKEN_START_RE
    if not IS_WINDOWS and not (parts and _URL_START_RE.match(parts[0])):
        # A wrapped URL may continue with "/": joined, it is still only a URL.
        token_start = _POSIX_TOKEN_START_RE
    if any(token_start.match(part) for part in parts[1:]):
        return ""
    return "".join(parts)


def _clean(text: str) -> str:
    previous = None
    while text != previous:
        previous = text
        text = text.strip().rstrip(_TRAILING_PUNCT)
        for left, right in _WRAPPERS:
            if len(text) >= 2 and text.startswith(left) and text.endswith(right):
                text = text[len(left) : -len(right)]
                break
    return text


def _file_uri_to_path(uri: str) -> tuple[str, int | None] | None:
    parts = urlsplit(uri)
    if parts.scheme.lower() != "file":
        return None
    path = unquote(parts.path)
    line = None
    if parts.fragment:
        match = re.fullmatch(r"L(\d+)", parts.fragment)
        if match:
            line = int(match.group(1))
        else:
            path += "#" + unquote(parts.fragment)
    host = parts.netloc
    if host and host.lower() != "localhost":
        return "\\\\" + host + path.replace("/", "\\"), line
    # "/C:/Users/..." -> "C:/Users/..."
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return path, line


def _split_line_suffix(text: str) -> tuple[str, int | None]:
    match = _LINE_RE.match(text)
    if not match:
        return text, None
    path = match.group("path")
    if re.fullmatch(r"[A-Za-z]", path):
        # "C:12" is not "C" + line 12.
        return text, None
    line = match.group("line") or match.group("gh")
    return path, int(line)


def _to_windows_path(text: str, home: Path) -> Path | None:
    # Spaces are fine: only whole-text matches that start like a path get here.
    if text == "~":
        return home
    if text.startswith(("~/", "~\\")):
        return home / text[2:].replace("/", "\\")
    if text.startswith(("\\\\", "//")):
        return Path("\\\\" + text[2:].replace("/", "\\"))
    if _DRIVE_RE.match(text):
        return Path(text.replace("/", "\\"))
    posix = _POSIX_DRIVE_RE.match(text)
    if posix:
        drive, rest = posix.group(1).upper(), posix.group(2) or ""
        return Path(f"{drive}:\\" + rest.replace("/", "\\"))
    return None


def _to_posix_path(text: str, home: Path) -> Path | None:
    # "/c/..." and "/mnt/c/..." are ordinary paths here, not Windows drives.
    if text == "~":
        return home
    if text.startswith("~/"):
        return home / text[2:]
    if text.startswith(("\\\\", "//")):
        # Kept as is so policy rejects it as a network path before any disk access.
        return Path(text)
    if text.startswith("/"):
        return Path(text)
    return None
