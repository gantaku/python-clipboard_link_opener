# Clipboard Link Opener

A tiny Windows / Linux (X11) tray app that **opens a local file path or URL the moment you copy it** — no pasting into Explorer or the Run box.

Built for AI coding tools (Claude Code, Codex, …) that print file paths as plain text in the terminal. With Windows Terminal's `copyOnSelect`, or simply selecting text in a Linux terminal, selecting a path is enough to open it.

[日本語](#日本語) · [Linux](#linux)

## How it works

Copy a path (or select it in Windows Terminal) and it opens:

| Copied text | Opens with |
|---|---|
| Single-line `https://…` / `http://…` | Default browser |
| A folder | Explorer |
| `app.py:42`, `app.py:42:7`, `app.py#L42` | VS Code at that line (`vscode://` URI) |
| `.md` inside an Obsidian vault | Obsidian |
| Text and data (`.txt .log .md .json .yaml .yml .toml`) | Default app |
| Documents and web pages (`.pdf .docx .xlsx .pptx .html .htm .xhtml`) | Default app |
| Images (`.png .jpg .jpeg .gif .webp .bmp`) | Default app |
| Any other file without a line number, including `.py .lnk .docm .xlsb .xls .doc .ppt .one .iso .vhd .accdb .cer` and files without an extension | Explorer selects the file without opening it |

Accepted notations: `C:\…`, `C:/…`, `~/…`, `/c/…` (Git Bash), `/mnt/c/…` (WSL), `file:///C:/…`.
Surrounding backticks, quotes, brackets and trailing punctuation are stripped. Paths hard-wrapped by the terminal are joined. By default an HTTP(S) URL must contain no line breaks, including a trailing newline.

## Safety

Opening whatever lands on the clipboard is risky, so it is deliberately narrow:

- **Whole-text match only.** The reader accepts up to 2,048 characters. Longer inputs are discarded in full. Selecting a sentence that contains a path does nothing.
- **Source app filter.** The owner is checked before requesting text. By default only terminals and editors count (Windows Terminal, conhost, WezTerm, Alacritty, mintty, Tabby, VS Code, Cursor, Windsurf, Claude). Copies from browsers, chat apps and unknown owners are skipped.
- **Allowed roots.** Paths must exist under an allowed folder (default: your user profile). `..` and junctions/symlinks are resolved before the check.
- **Local paths only.** Mapped network drives and links that lead to a share are rejected by reading the links themselves, before anything follows them. NTFS alternate data streams (`x.exe::$DATA`) and UNC paths (`\\server\share`) are rejected without touching them.
- **File types.** Both platforms limit automatic opening to the extensions in the table. A line suffix sends a file to an editor. File extensions alone cannot establish that a document is safe.
- **No shell.** Explorer is started by absolute path, VS Code through a URI (`code.cmd` would re-parse arguments).
- Content already on the clipboard at startup is ignored. Consecutive copies that produce the same launch command within 2 seconds open once. Copying `app.py:42` and then `app.py:43` jumps to both lines.

## Install

1. Build `build\clipboard_link_opener.exe` with `build.bat` (see below) and run it, or run `pythonw run.py`. A blue icon appears in the tray.
2. To start with Windows: press `Win + R`, enter `shell:startup`, and put a shortcut to the exe there.

Tray menu: Pause / Open settings / Open log / Quit.

## Settings

`%APPDATA%\clipboard_link_opener\config.json` is created on first run. Changes apply from the next copy.

```json
{
  "open_urls": true,
  "allow_wrapped_urls": false,
  "allowed_roots": ["~"],
  "source_apps": ["windowsterminal.exe", "code.exe", "..."],
  "reveal_extensions": []
}
```

| Key | Meaning |
|---|---|
| `open_urls` | `false` to stop opening http(s) links |
| `allow_wrapped_urls` | Only set to `true` if you need to rejoin wrapped URLs. Text on the next line can become part of the URL sent to the site |
| `allowed_roots` | Folders paths must be under (`~` = user profile) |
| `source_apps` | Allowed executable names. `[]` allows any app, including unknown owners |
| `reveal_extensions` | Extra extensions to reveal only, e.g. `[".pdf"]`. This setting cannot enable an unlisted format |

The app creates defaults only at startup if the settings file is missing. If the file disappears or contains invalid settings, automatic opening stops until a valid file is saved. While paused, use the tray to allow one launch within the next 60 seconds.

The log (`%APPDATA%\clipboard_link_opener\app.log`) records the action, reason and source app. It omits copied URLs and paths. Logs from older versions may still contain them.

## Build / test

Requires Windows 10/11 and Python 3.10+.

```cmd
pip install -r requirements.txt
python -m pytest -q
build.bat
```

Optional tests overwrite the real clipboard. Only plain text within the size limit can be restored.

```cmd
set CLO_LIVE_CLIPBOARD=1
python -m pytest -q tests/test_watcher_live.py
```

`build.bat` switches to its own directory first. PyInstaller writes `build\clipboard_link_opener.exe` and keeps its intermediate files under `build`. The batch file leaves the caller's build and dist folders alone. `pythonw run.py` runs the app without building.

## Linux

Runs on X11 sessions (tested on Ubuntu 22.04 / GNOME). Wayland sessions are refused: the app that made a copy cannot be identified there, so nothing would be safe to open.

What differs from Windows:

| | Linux |
|---|---|
| Notations | `~/…`, `/home/…`, `file:///…` (`/c/…` and `/mnt/c/…` are ordinary paths, `C:\…` is not a path). File names containing `:` are not opened (the Windows stream guard is kept) |
| What is watched | CLIPBOARD (Ctrl+Shift+C) and PRIMARY (selection) are tracked separately. If both change, CLIPBOARD goes first. PRIMARY waits for mouse release and 0.5 s of stable text. `watch_primary: false` turns it off |
| Source app | With source filtering enabled, X-Resource must supply the owner's PID. If it cannot, the copy is ignored. The name comes from `/proc/<pid>/exe` (`gnome-terminal-server`, `wezterm-gui`, `kitty`, `code`, …). Terminals written in Python share an interpreter with other Python programs and are excluded by default |
| Opens with | `xdg-open` (default app, browser, `vscode://`, `obsidian://`). Exceptions: `.html` / `.htm` / `.xhtml` go to Chrome by name (`google-chrome`, else Chromium; never the text/html default). `.md` never goes to VS Code: inside a vault Obsidian (a line number is dropped), outside `gedit` (at the line) |
| Reveal only | The Windows list plus `.desktop .AppImage .sh .run .deb .rpm .snap .flatpakref …`, any file with an execute bit, and ELF / PE / `#!` files. They are selected in the file manager (`org.freedesktop.FileManager1.ShowItems`), or their folder is opened |
| Network | Paths are walked component by component against `/proc/self/mountinfo`. NFS, SMB/CIFS, autofs, 9p and FUSE are rejected before access. A `..` after a symlink uses the link target's parent. The checked path is used for opening |
| Settings / log | `$XDG_CONFIG_HOME/clipboard_link_opener/` (usually `~/.config/clipboard_link_opener/`) |
| Single instance | `flock` on `$XDG_RUNTIME_DIR/clipboard_link_opener.lock` |
| Tray | pystray (AppIndicator when its GObject bindings are installed, otherwise a plain X11 tray icon). Without any tray the app keeps working in the background |

Install (creates `.venv` in the checkout and an entry in `~/.config/autostart/`):

```sh
scripts/install-linux.sh
scripts/install-linux.sh --remove   # stop starting at login
```

Or run it by hand: `python3 -m venv --system-site-packages .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python run.py`.

Tests: `python -m pytest -q` runs the shared tests and `tests/test_linux.py`; Windows-only tests are skipped. With `CLO_LIVE_CLIPBOARD=1`, `tests/test_watcher_x11_live.py` uses the real X11 selections (needs `xclip` to put the previous text back).

## Prior art

Clipboard managers such as [CopyQ](https://github.com/hluk/CopyQ) (automatic commands with a window filter), KDE [Klipper](https://userbase.kde.org/Klipper) (regex actions, browsers excluded by default) and [Clipnik](https://github.com/mpeutz/Clipnik) (per-app copy rules, open/reveal actions) can do similar things as part of a larger tool. This project does only this one job, with safe defaults and no setup.

## License

MIT

---

## 日本語

コピーしたローカルファイルのパスや URL を、貼り付けずにそのまま開く Windows 常駐ツールです。Claude Code などの AI コーディングツールがターミナルに平文で出すパスを、Windows Terminal で選択する（`copyOnSelect` で自動的にコピーされる）だけで開けます。

- コピー全体が 2,048 文字以内のパスか URL のときに開きます。URL は末尾も含めて改行のないものが対象です。`allow_wrapped_urls: true` にすると折り返しを連結します。次の行の文字もアクセス先に送られることがあるので注意してください。パスの折り返しは従来どおり連結します。
- 本文を読む前にコピー元を確認します。既定ではターミナルとエディタが対象です。`source_apps` を空配列にすると、コピー元が不明な場合も許可します。
- 存在するパスで、許可したフォルダの下にあるものだけを開きます。
- 自動で開くのは冒頭の表にある文書・画像などに限ります。行番号のない `.xlsb`・`.xls`・`.doc`・`.ppt`、実行ファイルや未分類の形式は選択表示します。`reveal_extensions` で選択表示する形式を追加できます。
- 2 秒以内に同じ起動方法・引数が続いたときだけ重複を省きます。同じファイルの別の行には続けて移動できます。
- ネットワークドライブや、共有フォルダにつながるリンクは開きません（リンクをたどる前に判定します）。
- 既定設定の作成は起動時に限ります。稼働中に設定ファイルが消えたり壊れたりした場合は、自動起動が保留されます。トレイに理由が表示され、修正保存後の次のコピーで設定が再確認されます。
- ログには処理結果・理由・コピー元を記録します。コピーした URL とパスは記録しません。旧版のログはそのまま残ります。
- 設定は `%APPDATA%\clipboard_link_opener\config.json` にあり、URL を開かないようにするなら `open_urls: false` にします。

### Linux

- X11 のセッションで動きます（Ubuntu 22.04 / GNOME で確認）。Wayland では、どのアプリがコピーしたか分からないので、何も開かずに止まります。
- ターミナルで選択するだけ（PRIMARY）でも開きます。マウスのボタンが離れ、同じ文字が 0.5 秒続いてから読むので、ドラッグの途中で開くことはありません。止めるなら `watch_primary: false` にします。
- 明示コピー（CLIPBOARD）とマウス選択が同時に届くと、明示コピーから順に両方を処理します。
- コピー元の制限中は、X-Resource で所有者の PID を確認できた場合に実行ファイル名（`gnome-terminal-server`、`wezterm-gui`、`code` など）を照合します。確認できないコピーは無視します。
- 実行権限の付いたファイル、`.desktop`・`.sh`・AppImage などは開かず、ファイルマネージャで選択して見せるだけです。
- NFS・SMB・sshfs などのネットワーク上の場所や FUSE のマウントは、シンボリックリンクの先にあっても、触る前に拒否します。
- 設定とログは `~/.config/clipboard_link_opener/` にあります。`scripts/install-linux.sh` を実行すると、ログイン時に自動で起動するよう登録されます。


### 次の1件だけ開く

トレイで「一時停止」を選び、「次の1件だけ開く（60秒以内）」を選びます。許可されたリンクかファイルを1件開いた時点で一時停止に戻ります。拒否したコピーは数えません。60秒以内に開かなかった場合も一時停止に戻ります。
