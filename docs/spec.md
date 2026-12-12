# Clipboard Link Opener — spec

See README.md for behaviour and settings.

## Pipeline

```
ClipboardWatcher (poll every 200 ms for a sequence change)
  -> Handler.accepts_source(owner executable) before requesting text
  -> bounded read and ownership/sequence check
  -> Handler.accepts_source(source) with current settings
  -> normalize(text, home, allow_wrapped_urls=...) -> Target(path|url, line)
  -> decide(target, policy) -> Decision(open|folder|reveal|url|reject)
  -> plan_launch(decision, vaults) -> LaunchPlan(kind, arg)
  -> Deduper (suppress consecutive identical plans within 2 seconds)
  -> launch(plan) via os.startfile / xdg-open / subprocess.Popen
```

## Reading the clipboard

`src/osinfo.py` selects the platform. A paused handler, missing valid policy or
disallowed owner stops processing before text retrieval. With `source_apps: []`
the user explicitly allows every owner, including unknown ones. The maximum
input length is 2,048 Unicode characters. A partial result is discarded.

- Windows (`src/watcher.py`) checks the owner and reads `CF_UNICODETEXT` in one
  clipboard open. It locks the native handle and copies at most 8,194 bytes
  (UTF-16 pairs and a terminator), bounded by `GlobalSize`. A missing terminator
  or malformed text invalidates the read. A busy clipboard or sequence change
  triggers a retry.
- Linux (`src/watcher_x11.py`) tracks XFixes owner changes separately for
  CLIPBOARD and PRIMARY. Repeated changes to one selection coalesce. A pending
  CLIPBOARD takes priority and the remaining selection wakes the next poll.
  PRIMARY waits for mouse release and 0.5 seconds of stable text. A new explicit
  copy interrupts that wait. Wayland sessions are refused.
- X-Resource supplies the owner PID and `/proc/<pid>/exe` supplies the executable
  name. An unverified window property (`_NET_WM_PID`) cannot authorize a copy.
  A single `GetProperty` reads up to 2,048 four-byte units of `UTF8_STRING`.
  INCR, other types, invalid UTF-8 and nonzero `bytes_after` are rejected.
  If the owner changes during conversion, retry on the next poll.

## Targets and launch plans

- `src/normalize.py` strips wrappers and punctuation, joins wrapped paths and
  parses `:line`, `#Lline`, `file://` and `~`. HTTP(S) requires a single line
  unless `allow_wrapped_urls` is true. Multiple recognizable targets are refused.
  Windows accepts drive, Git Bash and WSL paths. Linux uses absolute POSIX paths.
- `src/policy.py` rejects UNC and NTFS alternate streams before disk access.
  Windows checks drives and reparse points before resolving the path. Linux
  resolves both target and allowed roots against one mount table snapshot.
  Each component is checked before `lstat`, including symlink targets. A `..`
  steps up from the resolved directory. Root checks, existence checks, file
  inspection and launch all use the resulting path. A failed traversal or
  unreadable mount table blocks the target.
- For files without a line number, `AUTO_OPEN_EXTENSIONS` lists the only formats
  eligible for opening (see README). Other formats and `reveal_extensions` are
  selected in Explorer or via `FileManager1.ShowItems` (fallback on Linux opens
  the parent directory). Linux also reveals non-regular files, executable bits
  and ELF, PE or shebang headers.
- `src/opener.py` routes line numbers through `vscode://file/`. Markdown in an
  Obsidian vault uses `obsidian://open` unless Windows has a line number. Linux
  drops the line in Obsidian and uses `gedit [+N]` outside a vault. Linux HTML
  without a line opens in Chrome or Chromium. Linux commands are looked up
  only in `/usr/local/bin:/usr/bin:/bin`. Other eligible files and HTTP(S)
  use the default application.
- Deduplication compares the launch method and arguments. Different editor
  lines or handlers can launch immediately. Rejected copies leave the last
  plan unchanged.

## Settings, logging and build

`src/config.py` creates a missing configuration only at startup, using
exclusive creation. Invalid or missing settings on reload preserve the last
valid policy. Without a valid policy the handler opens nothing. Changes to
the Obsidian vault list are picked up on the next copy.

`src/app.py` manages the single-instance mutex or flock, tray and rotating log.
Copy records contain the action, reason and source executable. Launch errors
record the exception class because the message can contain the target.

The Windows build script enters its own directory before installing dependencies.
PyInstaller writes the executable and spec under `build` and uses
`build\pyinstaller` for intermediate work. There is no recursive cleanup.

## Safety notes

- Executables are never started from a copy. With a line number they go to VS Code via URI, which only displays them.
- `code.cmd` is not used: batch files re-parse arguments, so a crafted file name could inject commands.
- Content present at startup is never opened.
- Linux: the D-Bus call gets a percent-encoded `file://` URI, so a file name cannot break out of the GVariant string. A local mount that is reached through a network mount is rejected too, since looking it up crosses the network directory.
