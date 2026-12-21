# YDM — project guide for Claude

YDM is a personal IDM-style download manager for **Windows**: a Python/PySide6 desktop app plus an MV3 extension for Chromium browsers (Chrome, Edge, Brave, Opera) and Firefox. It's built from scratch (no IDM code or reverse engineering) and is Yazeed's personal project.

## Run, test, build

```bat
run.bat                          :: first run creates .venv and installs requirements
.venv\Scripts\python main.py     :: run with a console (to see errors)
.venv\Scripts\python tests\test_engine.py   :: engine tests (local range server, ~30 s)
.venv\Scripts\python tests\test_gui.py      :: offscreen GUI smoke test + local endpoint
.venv\Scripts\python tests\test_qa.py       :: QA walk-through: every action, menu, dialog, option, window (~1 min)
build.bat                        :: PyInstaller → dist\YDM\YDM.exe, then Inno Setup → dist\YDM-Setup-<ver>.exe
python make_icons.py             :: redraw icons after changing ACCENT
```

The tests are plain scripts, not pytest. Each one prints `ALL GOOD` / `GUI OK` / `QA OK` on success and exits non-zero on failure. `test_qa.py` replaces everything that would leave the test (opening files, the browser, network checks, tool installs, shutdown) with recorders and fails on any exception raised inside Qt handlers; give a new menu item, dialog or button a line there. **Run `tests/test_engine.py` after any change under `ydm/engine/`.** It checks SHA-256 of downloaded files against the source, so it catches corruption from segment math. The FTP part needs `pip install pyftpdlib` (test-only; skipped without it).

## Architecture

```
main.py                         single-instance check (pings the port), starts Qt + LocalServer
ydm/config.py                   APP_NAME, ACCENT, CATEGORIES, Settings dataclass (%APPDATA%\YDM\settings.json)
ydm/server.py                   127.0.0.1:9614 — GET /ping, POST /add (extension → app; kind file|video|batch),
                                POST /info (quality list for the extension's on-page menu), POST /probe (can YDM fetch it?)
ydm/engine/linkcheck.py         check(url, headers, mime): a 1-byte GET to see if YDM can fetch a link without the browser;
                                peek(url, headers): the file's name and size (a download that waits for Start)
ydm/engine/stats.py             analytics (stats.json): bytes per minute/hour/day, one record per finished download, network events
ydm/engine/netwatch.py          NetWatch: offline / online / changed network (local route address + Wi-Fi name), confirmed twice
ydm/gui/dashboard.py            the analytics window (tiles, bandwidth columns, by-type bars, sites, network, recent table)
ydm/tools.py                    FFmpeg/Deno install into %APPDATA%\YDM	ools, yt-dlp zip override (hot update)
ydm/updater.py                  GitHub Releases (UPDATE_REPO) check → download setup → silent install /RELAUNCH
ydm/engine/item.py              DownloadItem / Segment dataclasses (persisted to downloads.json)
ydm/engine/http_downloader.py   probe → pre-allocate → N worker threads → dynamic split → finalize
ydm/engine/video_downloader.py  yt-dlp wrapper (progress hooks, pause via exception in hook)
ydm/engine/manager.py           queue, max_active slots, scheduler window, speed/ETA, persistence
ydm/engine/limiter.py           shared token-bucket rate limiter
ydm/engine/hosts.py             per-host connection limit learned from 429/503 (hosts.json, 7-day expiry)
ydm/engine/net.py               shared SSL context + httpx clients (warm_up at start), 1 MB socket reads, proxy
ydm/engine/ftp_downloader.py    FTP/FTPS on the same segment engine (one session per piece, REST + RETR)
ydm/engine/auth.py              logins: AutoAuth (Basic/Digest/NTLM via pyspnego), SiteLogins (logins.json)
ydm/engine/gallery.py           photos/posts from social sites: gallery-dl.exe -J lists them, the engine downloads them
ydm/startup.py                  start with Windows: HKCU Run + StartupApproved (the same switch as Task Manager)
ydm/browsers.py                 installed browsers (App Paths) and their extensions pages, the extension folder
ydm/gui/frame.py                YDM's own window edges: TitleBar + Frameless mixin (WM_NCCALCSIZE / WM_NCHITTEST)
ydm/vault.py                    passwords at rest: DPAPI on Windows (base64 elsewhere, tests only)
installer/YDM.iss               Inno Setup script (per-user install, shortcuts, optional start-with-Windows)
ydm/gui/download_window.py      IDM-style small window per download: pre-start → choose → progress → done
ydm/gui/hudbar.py               the progress bar (HUD gauge, colour by %), used in the list, details pane, window
ydm/gui/                        main_window, dialogs (Batch, Settings, Login, Renew, Countdown), models (table),
                                widgets (SpeedMeter, DetailsPane, Banner), icons (drawn glyphs), theme (tokens + QSS)
extension/                      MV3: background.js (catch downloads, media sniffer, menus, screenshot capture), content.js
                                (video/photo button, page side of screenshots), popup, shot.html/js/css (screenshot editor),
                                shotdb.js (IndexedDB: ShotDB captures, TextDB texts), pdf.js (tiny JPEG-per-page PDF writer),
                                text.html/js/css (text editor: Copy with YDM), textkit.js (its tools), yaml.js (YAML reader/writer),
                                markdown.js (safe Markdown → HTML for the preview), money.js (amounts in text, conversion, rates),
                                moneypage.js (content: selection → money menu, the result card), exchange.html/js/css
```

### How a download works
1. `_probe()` sends `GET` with `Range: bytes=0-`. A `206` with `Content-Range: …/total` means it's resumable. The open response is kept in `self._first` and becomes segment 0's connection (no wasted round-trip).
2. The file is pre-allocated as `<name>.ydm` (sparse on Windows, then `truncate(total)`) and split into `connections` segments (capped by `hosts.limit`), minimum `MIN_SEGMENT` (1 MB).
3. Worker threads call `_next_segment()`. When no segment is free, a worker **steals half of the largest active segment** (down to `2 * STEAL_MIN`). This is dynamic segmentation. `_watch()` measures each connection every second and flags ones below `SLOW_RATIO` of the median for reconnect; a 429/503 on an extra connection retires that worker and the host's limit is recorded.
4. Each worker writes at `seg.pos` with `seek` + `write`. Progress lives in `Segment.done` and is saved every ~3 s, so a pause or crash can resume.
5. `_finalize()` checks the size, then `os.replace(.ydm → final)`.
6. Servers without range support fall back to `_run_single()` (one connection, restarts from 0 on retry).
7. Auto mode (`item.auto_connections`, default from `Settings.auto_connections`): `_connections()` starts at `hosts.best(host)` or `AUTO_START`, and `_Tuner` (fed once a second by `_watch`) steps up while a step buys ≥10 % more total speed, then settles on the best count and re-probes every 30 s; the best count is saved with `hosts.note_best`. A 429/503 stops tuning (the host limit wins). Any user change (`set_connections`) turns auto off for that item; the tuner itself uses `_resize`.
8. `set_connections(n)` changes the count while it runs: new workers join (they steal), surplus ones raise `_Surplus` between chunks and leave their piece to the others. The join loop in `_run_segmented` waits on `self._threads`, which can grow.

`FtpDownloader` subclasses `HttpDownloader` and only replaces `_probe`, `_open_range` and `_open_full` (each returns an object with `iter_raw`/`close`). Errors that retrying can't fix raise `Fatal` (no retries).

### Logins, proxy, expired links
- Credentials: the item's own (`auth_user`/`auth_pass`, vault-protected) > `user:pass@` in the URL > `auth.LOGINS` by host or parent domain. `AutoAuth` learns the scheme from the first 401 and then sends it up front.
- Proxy: `net.configure_proxy()` (called by `DownloadManager._apply_proxy`) sets the proxy for every `net.client()` and for yt-dlp. FTP ignores it. Proxy auth is Basic (HTTP proxy) or SOCKS5 user/password.
- Expired links: a resumed range answered 401/403/404/410, or a different total size, raises `Fatal` with `item.EXPIRED` / `item.LOGIN_NEEDED` as the error prefix (`item.expired`, `item.needs_login`). `manager.find_renewal()` matches the next browser link (the one the user is renewing, else same name + size, else the one expired item of that exact size) and `refresh_url()` continues it. Video items re-read the page instead (auto retry).
- Crash resume: an item still `Downloading` in downloads.json at load means YDM didn't shut down cleanly; each piece is rolled back 1 MB (`CRASH_ROLLBACK`) and the item is queued.

### The list
`widgets.DownloadTable` (a `QTableView`) adds box selection: a press records the point in list coordinates (scroll included), a drag past `startDragDistance` draws `_Band` (accent, read at paint time) and selects every row the box's height touches (`verticalHeader().logicalIndexAt`), Ctrl adds to the earlier selection, Esc restores it, a timer scrolls near the top/bottom edge. While `table.selecting` is on, `MainWindow.refresh` doesn't refresh the model (rows moving under the box would confuse it).

### Analytics
`manager._update_speeds` (every 0.5 s) hands each tick's new bytes to `stats.add_bytes` and the total speed to `note_speed`; `_settle` (when a download stops) counts what came in since the last tick, so a download quicker than a tick still counts (bytes, `active_seconds`, `peak_speed`). `item.active_seconds` / `item.peak_speed` are persisted, so a resumed download keeps its time and top speed. On completion `stats.record(item)` stores {name, category, size, seconds, avg, peak, host}; `stats.backfill` adds finished items from before 1.10 (no speed). `Stats` is its own file, so *Clear finished* keeps the history; the dashboard's *Clear history* empties it. Charts read the theme at paint time; marks use `theme.INK["Downloading"]` (the signal as it reads on the ground).

### The file is already there
Three cases, one setting (`Settings.existing_action`: ask | keep | replace | skip). Same name in the folder: `_layout` keeps both (`unique_path`) and remembers the taken name in `item.name_taken`; `item.on_exists == "replace"` writes the wanted name and `_finalize` / `_move_finished` overwrite. Same link before: `manager.same_url`. Same bytes under another name (after it finishes): `_check_duplicate` → `_same_content` (finished list items and files in the same folder of the same size, `utils.same_content`: whole up to 256 MB, 24 samples beyond) sets `item.duplicate_of` and emits "duplicate"; `resolve_duplicate(keep|skip|replace)` (skip: this entry now stands for the file you had; an older entry for that file leaves the list). The download window shows `ChoiceRow`s: before Start (toggles, applied by `_start`) and after a duplicate finishes (buttons). Quick browser adds without a window follow the setting (`MainWindow._quick_clash`); "ask" opens the window.

### Network
`NetWatch` (own thread, every 2 s, a reading must repeat) calls `manager._net_changed`: offline → `_hold_running` (pause, note "Waiting for the network", requeue; `_fill_slots` waits while `offline`), online → `_back_online`, changed → reconnect at once (pause + requeue, they continue from their progress). `item.note` (runtime) shows in the Status column (`item.label`) and the download window. A download that fails while offline goes back to the queue instead of the error state. Every change is a stats event (the dashboard lists them). Tests replace the reader (`NetWatch(reader=…)`) and call `poll()`.

### Threading rules
- The engine is plain `threading`. The GUI polls `manager.items()` every 500 ms with a `QTimer`. Never touch Qt widgets from engine threads. Use the `MainWindow.item_event` / `browser_request` signals.
- `HttpDownloader._lock` guards segment boundaries and `item.downloaded`. **Replace `item.segments` with a new list instead of mutating it in place** (the save thread iterates it).
- Pausing = `downloader.stop()` sets an Event. Workers check it per chunk. Status becomes `Paused`.

### Pre-start (IDM-style)
With `Settings.prestart` off, the pending item is added with `start=False` (status Paused, the queue skips pending items) and `manager.peek` reads its name and size; `confirm` on an item that fetched nothing sets `filename`/`save_dir` directly (no `dest_*`). Otherwise a link from the browser or Add URL starts downloading immediately as a `pending` item (hidden from the list, see `DownloadManager.visible()`). `DownloadWindow` shows it filling while the user picks a name/folder. `confirm()` stores them in `dest_name`/`dest_dir`, which `_finalize()` applies at the end, so no bytes are thrown away. Cancel/close calls `discard()`. Pending items left over from a crash are deleted on load.

### Speed notes (measured)
- Never `fh.truncate()` to pre-allocate on Windows: it writes zeros (about 3 s per GB before the first byte). `_set_size_sparse` uses `SetEndOfFile` on a sparse file (4 GB in ~0 ms). The engine test asserts this.
- Build httpx clients through `net.client()` (shared SSL context). A fresh context costs 0.25–1.2 s.
- Workers read with `iter_raw` and one lock per chunk; `net` raises httpcore's read size to 1 MB. The UI stays smooth (event-loop p99 about 2 ms at 50 MB/s).

### Mirrors
`item.mirrors` (persisted) are other addresses of the same file; `HttpDownloader.sources` holds a `_Source` per server at run time (`[0]` = the item's own address). Mirrors come from the user (`manager.add_mirrors`), from `Link: rel=duplicate` headers on the probe (`_metalink_mirrors`), or from Metalink XML asked for in the background for files ≥ 32 MB (`_ask_metalink`, `_metalink_xml`, size must match). `_check_mirror` compares SAMPLE bytes already on disk with the same range from the mirror before it's used. `_pick_source` gives each new connection to the server with the most room (own `limit`, `cool_until`), weighted by per-connection speed. A source whose link dies is dropped (`_drop` → `_SourceGone`) only while another good one exists; otherwise the old Fatal/expired path stands. Mirrors never get the item's cookies or login (`_mirror_http`). FTP doesn't use mirrors (`supports_mirrors = False`). `item.sources` is a runtime snapshot for the GUI.

### File missing
`manager.check_files()` runs on its own thread every 4 s (a vanished network drive can block) and sets the runtime `item.missing` for finished items whose file is gone; `item.label` is what the Status column shows. "Download again" is `manager.restart`; *Clear missing* (`MainWindow.clear_missing`) removes them from the list.

### Window edges
`gui/frame.py`: windows are `Qt.FramelessWindowHint`, then `Frameless._ydm_native_frame` puts `WS_CAPTION | WS_THICKFRAME` back on the HWND (on every show: Qt resets styles when window flags change), so Windows still draws the shadow and rounded corners and does Snap and resizing. `nativeEvent` answers `WM_NCCALCSIZE` (whole window = client area; when maximised, clamp to the monitor's work area) and `WM_NCHITTEST` (resize edges, `HTCAPTION` where `TitleBar.drags()`). Classes list `frame.Frameless` first: `MainWindow(frame.Frameless, QMainWindow)`, `DownloadWindow`, `dialogs.Dialog`. The main window's `TitleBar` is its `setMenuWidget` and holds the `QMenuBar` (in a container: a QMenuBar stretches to its parent's width), so never call `self.menuBar()` (it would replace the title bar). Off Windows the system frame stays and the bar only hosts the menus.

### Finish window
The engine's "completed" event goes to `MainWindow._finished`: an open `DownloadWindow` handles it (`finished()`: auto-confirms a pending file that finished before Start, opens the file if `item.open_when_done`, else shows the finish screen or closes itself when `Settings.finish_window` is off). A window hidden while its download ran (`_watched`) is opened again finished. There's no Windows notification for finished downloads (only `notify_on_complete` for failures). `item.open_when_done` is one-shot: whoever opens the file clears it.

### Designs
`theme.set_design(design, bar, icons)` (Settings `design`, `bar_style`, `icon_style`; "" = the design's own) sets `theme.DESIGN/BAR/ICONS/RADIUS/ROW/FONT_FAMILY` and re-applies the mode with the design's grounds over `MODES`; call `set_colors()` after it (rebuilds the QSS). Paint code reads `theme.BAR` through `hudbar.draw_bar()` (cells → `draw_hud_bar`, line, pill) and icons read `theme.ICONS` (the lru caches key on it), so `MainWindow.apply_theme(..., design, bar_style, icon_style)` restyles everything live; the list row height is `theme.ROW`. Numbers and legends stay in Segoe UI (`NUMBER_FAMILY`).

### Screenshots (extension)
Popup / Alt+Shift+Y / right-click → `background.screenshot(tab, mode)`. Full page: content.js `shot-begin` hides scrollbars, turns sticky elements static and picks the scrolling element (the window, or the biggest scrolling panel when the page itself doesn't scroll); the background asks for `shot-scroll` one screen at a time (fixed elements hidden from the second screen on), captures with `tabs.captureVisibleTab` at most twice a second (Chrome's quota), and `shot-end` puts everything back. Area: content.js draws the selection overlay. Captures go to IndexedDB (`ShotDB`, last 6 kept) and `shot.html#<id>` stitches them (scaled down only past canvas limits), edits (shapes in picture coordinates, undo = list snapshots) and saves (PNG/JPG via `<a download>`, PDF via `pdf.js`). Seams: scrolling uses `behavior: "instant"` and waits until the position stops moving (sites that smooth-scroll); each step is a whole number of screen pixels (a multiple of 4 page px at 125 %) and 10 px short of a screen, the editor places screens with the page's own `devicePixelRatio` (width ÷ width is off by rounding and drifts), checks each join against the rows already drawn (`register`, ±3 rows) and adds only the new rows. Chrome allows two `captureVisibleTab` calls a second, so a screen takes at least ~0.5 s; image conversion runs in the background while the page scrolls on. Messages go to frame 0, except when the page itself doesn't scroll (`total <= view`): `scrollingFrame()` asks every frame (`scripting.executeScript` allFrames) how far it scrolls and frame 0 where its iframes are, picks a direct child frame that covers ≥ 35 % of the screen and scrolls (matched to its iframe by size), and the capture runs there (`shotIn`; `rec.rect` moved to the frame's place on the screen). content.js answers `shot-*` messages in any frame, everything else in the top frame only. Blur pixelates the picture *with the edits drawn before it* (`pixelated()` caches per blur until one of those edits changes). Pages the browser protects get a clear message in the editor. The extension test (headless Edge over CDP) lives outside the repo; branded Chrome ignores `--load-extension`.

### Text editor (extension)
"Copy with YDM" (context menu on a selection, command `text-copy`, popup "Text editor") → `background.copyWithYdm()` reads the selection with `scripting.executeScript` in the clicked frame (`info.selectionText` squashes line breaks; text boxes are read from their own selection; password fields never), stores `{id, text, title, url}` in TextDB and opens `text.html#<id>`. `text.js`: a transparent textarea over a coloured `<pre>` (same font/padding; the pre is kept off the textarea's scrollbars), line numbers in a `<pre>` gutter, all edits through `document.execCommand("insertText")` so the browser's undo covers the tools, autosave to TextDB. `textkit.js` is plain functions (`TOOLS`: `[group, id, label, fn, {insert|password}]`, `validate`, `detect`, `encrypt`/`decrypt` = AES-256-GCM with PBKDF2-SHA256 600k, `YDM-AES256:` + base64(salt|iv|data)) and `yaml.js` is YDM's own YAML 1.2 reader/writer (no outside code); both run under node, so test them there (the suites live outside the repo).

### Catching downloads (extension)
One link, one download: a site's download button can open the file in the tab and the browser then downloads it (Pixabay: `Content-Disposition: attachment` on an audio file), which reaches both catchers. The tab catcher skips `attachment` responses, `onCreated` marks its URLs in `seenAsDownload` before its first await, the tab catcher waits 250 ms and backs off if the browser took it, and `onCreated` drops a link the tab catcher already sent (`sentFromTab`) after cancelling the browser's copy. The app also ignores the same file link from the browser within `BROWSER_REPEAT` (10 s) and shows the first one's window (`MainWindow._just_had`). `downloads.onCreated` doesn't cancel the browser's download straight away: it asks the app `POST /probe` (→ `linkcheck.check`, a `Range: bytes=0-0` GET with the page's cookies, referrer and user agent). Only when YDM can fetch it is the browser's copy cancelled and erased (and not if it already finished). Otherwise the browser keeps it and `keptInBrowser` stores `{name, reason}` in `storage.session.kept` for the popup (badge "web"). An older app without /probe (404) counts as yes. Files the browser opens itself (`main_frame` responses with a video/audio type, or PDF) never become downloads: `webRequest` records them as `doc:<tabId>` for the popup's file card and sends them on when `catchPlayable` / `catchPdf` are on. The media sniffer folds range-piece URLs (`RANGE_KEYS`: bytestart/byteend, range=, …) into one whole-file entry sized from `Content-Range`, labels HLS playlists `master` / `quality` (it reads the m3u8) and DASH, and only counts segment requests (`FRAGMENT`) instead of listing them. Streams go to the app as `kind: "video"` (yt-dlp's generic extractor downloads every piece, `concurrent_fragment_downloads`, and joins them); the engine test covers an HLS master → whole video.

### Money (extension)
`money.js` is plain functions (node-testable; the suite lives outside the repo): `parse(text)` finds one amount in a short selection (≤ 80 chars; codes, symbols and English/Arabic words, nearest to the number wins; Arabic-Indic digits; `1,234.56` / `1.234,56` / `1 234,5`; k / million / مليون; a bare number has currency ""), `convert` / `format` (Intl decimals: JOD 3), `calc` (a safe little calculator, no eval), `rates(store)` (open.er-api.com, fallback jsDelivr currency-api; kept in `storage.local.moneyRates`, refetched after 6 h; `PEGS` cover dollar-pegged currencies offline). `moneypage.js` (content script, every frame) reports the selection on `selectionchange` (debounced) as `money-sel`, prices only (a bare number is ignored); the background (`moneyMenu`) rewrites one hidden menu item `ydm-money-0` with the value in the first favourite, because a context menu can't change once it is open. The feature is kept out of the popup on purpose (the user wants it quiet). A click (`moneyClicked`) sends `money-show` to that frame (the card, closed shadow root) or opens `exchange.html#amount=&from=&to=` where the page can't be scripted. Favourites (`moneyFavorites`): the first is the menu line, the card shows up to `MONEY_CARD`.

### Stickers (screenshot editor)
Tool `sticker` (S): annotation `{type: "sticker", style, text, ax, ay, bx, by}`; styles in `STICKERS` (sensitive, caution, danger, confidential, redacted), drawn by `drawSticker` in picture pixels and always opaque inside the rectangle (only ≤ 6 px rounded corners). `drawTape` stacks bands for tall areas (each its own stripe phase, a dark seam between). While the sticker tool or a selected sticker is active, `.tools.sticker-mode` swaps the colour/size/font groups (`.paint`) for `#stickerOpts`, so the toolbar never wraps. Typing the words makes one undo step per visit to the box (`stickerTyping`).

### Text editor bar
`text.js` builds the bar from `BUILTIN` (id → icon, label, tooltip, action) plus pinned tools `tool:<id>`; the order is the `bar` pref (localStorage `ydm-text-bar`, default `DEFAULT_BAR`). Built-in buttons keep their ids (`format`, `lock`, `wrap`, …), so code that touches them checks they exist (a user can take any off). Pins come from the palette (`.pin` on each row) or the Customize dialog (`#custom`). The side pane (`#pane`) shows the preview (`markdown.js`; HTML goes into an `<iframe sandbox="">` with no scripts) or a compare (`TextKit.lineDiff`, unchanged runs folded). `TextDB.all()` feeds *Recent*.

### Photos and posts
`gallery.fetch_media_info()` runs yt-dlp and (for `SOCIAL` hosts, or when yt-dlp finds nothing) gallery-dl side by side; a post with photos gets an extra quality-list entry whose format is `gallery.OPTION` ("gallery"). Choosing it calls `MainWindow.save_post()` → `gallery.take()` (the cached listing; signed links expire) → `manager.add_gallery()`, one queued item per file (`ytdl:` entries become video items). gallery-dl is a separate program in `tools\` (GPL, so it's not bundled into the exe). Its GitHub releases carry no files any more: `tools._install_gallery_dl` takes the newest stable `gallery-dl.exe` from Codeberg's API, falls back to the official nightly build (gdl-org/builds), and keeps the first copy that runs `--version`; the dev venv's `gallery-dl.exe` is found too (`pip install gallery-dl`, test-only). The page's cookies go to gallery-dl as a temporary cookies.txt and are only forwarded to media URLs on the same site.

### Video
`VideoDownloader` asks yt-dlp for the streams (`extract_info(download=False)`, or the Add dialog's cached info). Plain HTTP(S) streams (YouTube video + audio) are downloaded by child `HttpDownloader`s in parallel and merged with FFmpeg; their segments are saved in `item.parts`, so a resume re-reads fresh links and continues. HLS/DASH/other protocols fall back to `ydl.process_info()`.

### Releases and updates
Raise `APP_VERSION`, commit, then `git tag -a v<version> -m "notes"` and push the tag: `.github/workflows/release.yml` builds `YDM-Setup-<version>.exe` on a Windows runner and attaches it to the release (it refuses a tag that doesn't match `APP_VERSION`). `updater.check()` reads the release list and skips a release whose installer isn't attached yet. Installed copies look at start (unless they looked within `UPDATE_AT_START`) and then every `UPDATE_EVERY` (4 h) from `MainWindow._maintenance`, a `QTimer` that runs for the life of the app (`Settings.auto_update`; yt-dlp/gallery-dl daily via `last_tools_check`). `updater.download` keeps the installer in `tools\updates` and reuses it when its size matches (older ones are deleted). `_update_ready` shows *Restart to install YDM x* in Help and the tray, a banner and (window hidden) a tray balloon (`_balloon(kind="update")`; clicking it opens the window); *Later* snoozes the same version for `SNOOZE`. `Settings.update_install == "idle"`: `_idle_tick` waits until `_busy_for_update()` is false (no active download, no visible download window, no modal), counts down `IDLE_COUNTDOWN` and calls `restart_to_update`. Restart via `updater.launch_installer` (Inno Setup `/VERYSILENT /RELAUNCH`). `manager.shutdown(resume_later=True)` queues running downloads so they continue after the restart. A new release also drops any stale `tools\yt-dlp.zip` override.

## Look
The UI follows the direction in `PRODUCT.md` / `DESIGN.md`: studio-rack hi-fi, graphite panels, signal-teal meters, amber only on pressable controls, one fixed ink per status (`theme.INK`). The user can change accent/signal (Options → Appearance): read colours from `theme.ACCENT`/`theme.SIGNAL` at paint time, never copy them into module constants; `MainWindow.apply_theme` re-applies the QSS and recolours icons, and `DownloadWindow.apply_theme` does the same for open windows. The progress bar colour comes from `theme.progress_color()` (`hudbar.BAR_MODE`). Light/dark: `theme.set_mode()` swaps the ground tokens (`theme.MODES`); never hard-code a colour in QSS or a widget, use a token. Set icons on persistent buttons/actions with `icons.put(target, name, role)` so `icons.retint()` can recolour them; `icons.icon(name, "muted")` takes a role name and resolves it at call time. Icons are drawn in `gui/icons.py`; don't add emoji or unicode glyphs as icons.

## Conventions
- Python 3.10+, type hints, `from __future__ import annotations`.
- Keep user-facing errors short and friendly (`_friendly_error`). They show in the Status column.
- Windows first: `os.startfile`, `explorer /select,`, `%APPDATA%`. Keep Linux fallbacks working because the tests run offscreen on Linux too.
- `.bat` files must keep **CRLF** line endings.
- Branding lives in `APP_NAME` / `ACCENT` (config.py) and `extension/manifest.json`. The extension checks `app === "YDM"` in `background.js`.

## Security
- The local server binds **127.0.0.1 only** and rejects any request whose `Origin` isn't a browser extension. This stops web pages from adding downloads. Keep that check.
- Cookies from the extension are stored in `downloads.json` (item headers). Don't log them.
- This is a clean-room app. Don't add code that bypasses DRM, paywalls or other software's licensing.

## Roadmap ideas (not done yet)
- Optional aria2c backend
- Per-download speed limit, checksum verification
- Auto connections: also probe *down* (fewer connections) on servers that slow down with many
- Digest/NTLM proxy authentication (only Basic and SOCKS5 user/password today); FTP through a proxy
- Playlist download for the video grabber
- Publish the extension to the Chrome Web Store / Edge Add-ons / addons.mozilla.org (needs developer accounts)
