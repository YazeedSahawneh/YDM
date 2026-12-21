# YDM — Download Manager

A personal IDM-style download manager for Windows, written from scratch in Python.

**Features**
- **Automatic connection count**: YDM measures the speed while it adds connections (6 → 9 → 13 → 19…), keeps adding while each step still buys 10 % more, settles on the fastest count, tries again every 30 s, and remembers the best count per server for next time. A fixed count (1–32) is one click away (Options → Connection, or per download)
- **Mirrors (several servers at once)**: give a download other addresses of the same file (right-click → *Mirrors…*, or the Mirrors button in its window), or let YDM find them: servers that announce copies (Metalink headers, or the Metalink mirror list that MirrorCache/MirrorBrain sites like openSUSE send) are picked up by themselves. Every mirror is checked first (same size, same bytes), each server keeps its own connection limit so the limits add up, faster servers get more connections, and if one link dies the others finish the file. Measured on openSUSE's ISO: 10 MB/s from the main server, 25–42 MB/s with its mirrors, SHA-256 identical
- **Servers that refuse extra connections** (429/503, a 403, or just hanging up) no longer fail the download: the refused connection steps aside and the server's limit is remembered
- **File missing**: when a finished file is deleted or moved, the list says *File missing* (in red) instead of Completed, and opening it offers *Download again*. *Clear N missing* (above the list, or Downloads → Clear missing) takes them all off the list
- **Saves to your Downloads folder** (not a YDM subfolder), like the browser would; category folders are an option
- **Compact view**: the *Compact* button above the list (or Ctrl+M) turns YDM into a small window with just your downloads; *Full view* brings everything back
- **YDM's own window edges**: its own title bar (with the menus in it) on the main window, the download windows and the dialogs, while Windows keeps the shadow, rounded corners, Snap and resizing. A download window's title shows its progress and speed
- **Finish window, no double notification**: when a download is done its window says so (Open / Open folder); there's no Windows notification on top. A download you hid comes back finished. *Open when done* opens the file by itself, and *Don't show this window when a download finishes* turns the finish window off (Options → General turns it back on)
- **No waiting for Start**: a file that finishes downloading while its window still asks for a name and folder moves straight to the finish screen
- Multi-connection downloads with **dynamic segmentation**: a finished connection takes half of the largest remaining piece, down to 256 KB at the end, so speed stays high to the last byte
- **Speed tricks**: the first request's data is kept (no separate probe round-trip), files are pre-allocated sparse (no NTFS zero-fill stall on big files), slow connections are reconnected, and a server that refuses extra connections makes YDM back off and remember that server's limit
- **HTTP, HTTPS and FTP/FTPS**, all multi-connection (FTP uses one session per piece with `REST`)
- **Proxy**: HTTP or SOCKS5 (with a user name and password), or the Windows proxy settings (Options → Proxy & logins)
- **Logins**: HTTP Basic, Digest and NTLM/Negotiate, and FTP. Type one in the download window, put it in the address (`https://user:pass@host/…`), or save it per site; passwords are encrypted with Windows DPAPI
- **Change the connection count while a download runs**: new connections join at once, extra ones finish their piece and leave
- **Dashboard** (View → Dashboard, Ctrl+Shift+D, or the toolbar): speed now, today / last 7 days / all time, files finished, average and top speed; bandwidth over the last hour, 24 hours, 7 days or 30 days; downloads by file type; top sites; the network's drops and changes; and a table of recent downloads with each one's time, average and top speed. Clearing the list keeps the history (the dashboard has its own *Clear history*)
- **Start right away, or wait for Start** (Options → General → *New downloads*): right away, a new link is already downloading while you pick the name and folder (nothing is lost if you pick another folder); wait, it only reads the file's name and size until you press *Start download*
- **The file is already there** (Options → General → *File already there*: ask, keep both, replace, skip): a file with that name in the folder, a link you downloaded before, or a finished download that turns out to be the same bytes as a file you have under another name. The download window asks *Keep both / Replace / Skip* before you start, and *Keep both / Delete this copy / Delete the old one* after a duplicate finishes
- **Network changes**: when the network drops, downloads wait and carry on by themselves when it's back; when it changes (Wi-Fi to cable, another Wi-Fi, a VPN) they reconnect at once instead of hanging on dead connections. The download window shows the network, the main window says when it's gone, and the dashboard lists every change (Options → Connection → *Network*)
- **Select several downloads by dragging a box** over the list (from a row or the empty space under it), like File Explorer: Ctrl+drag adds to the selection, Esc puts it back, and the list scrolls when you drag past its edge. Then Delete, Resume, Stop or right-click works on all of them
- **Pause / resume** that survives restarts, crashes (a crashed download picks up by itself when YDM starts) and app updates; network errors retry by themselves
- **Renew expired downloads**: when a link stops working, right-click → *Renew download address*, then click the link in the browser again. YDM catches the fresh link, checks it is the same file (same size), and continues where it stopped
- **Download window** per download: starts before you confirm; Save as (name and folder, any time, even after it finished), Remember this folder, Cancel, Download later, Open with…, the address with a copy button, and the live connection count
- **Five designs**, in Options → Appearance: *Studio* (graphite rack, HUD meter), *Simple* (plain and quiet, a thin line bar, thin icons), *Modern* (soft and rounded, a pill bar, duotone icons), *Terminal* (green phosphor, monospace, square corners, a text-mode block meter) and *Ocean* (deep-sea blues, a liquid bar whose front ripples while bytes arrive). Mix them: any design with any of six progress bars (HUD cells, thin line, pill, terminal blocks, liquid wave, beads that show every connection) and any icon style (line, thin, duotone)
- **Light and dark mode** (or match Windows), plus theme colours, in Options → Appearance
- **HUD progress bar** that lights each slice of the file as it arrives, marks every working connection, and shifts colour with the percentage (red → amber → yellow → green); **theme colours** in Options → Appearance
- **Video grabber** (yt-dlp: YouTube and 1,800+ sites) with a quality list showing sizes. YouTube's video and audio streams are downloaded with YDM's own multi-connection engine at the same time and merged with FFmpeg
- **Photos, reels and posts from social sites** (Instagram, Facebook, X, Threads, TikTok, Reddit, Pinterest, Tumblr and a few hundred more, via gallery-dl): paste a post's link with *Video / photos*, or use the **Save photo** button / the video button on the page. "All N photos + M videos" saves the whole post in full size. Your browser's login for that site goes along, so posts your account can see work
- **Video tools on demand**: YDM downloads FFmpeg, Deno and gallery-dl itself (one click, once) and keeps yt-dlp and gallery-dl current between releases
- **Start with Windows** (in the tray): Options → General. It's the same switch as YDM in Task Manager → Startup apps, so turning it off in either place shows there too
- **Full-page screenshots** from the extension (like GoFullPage): the whole page (it scrolls for you, fixed headers don't repeat, inner scrolling panels like Gmail's work), the visible part, or an area you drag. They open in an editor: crop, pen, highlighter, arrow, box, text, blur for private details, undo/redo, zoom; then PNG, JPG, PDF (one long page, or A4 / Letter pages for printing) or Copy. Pages that show their content in a frame (statistics pop-ups, embedded apps) are captured whole too: YDM scrolls the frame. Alt+Shift+Y, the popup, or right-click → Screenshot with YDM
- **Copy with YDM** (right-click selected text, or Alt+Shift+T, or the popup's *Text editor*): the text opens in an editor that checks JSON, YAML and XML as you type (the line of the first problem is marked), colours them (and Markdown and HTML), numbers the lines, finds and replaces (also with regular expressions), and has a palette of 90 tools (Ctrl+Shift+P, like Notepad++'s plugins): format / minify / sort JSON, format YAML, XML and SQL, line up Markdown tables, JSON ⇄ YAML / CSV / .env / query string, JSON → TypeScript types, Base64 / Base64URL / Base32 / URL / HTML / Hex / Unicode / ROT13 encode and decode, gzip, JWT decode, MD5 / SHA-1 / SHA-256 / SHA-512 / HMAC-SHA256, hide passwords, keys and tokens, AES-256 encryption with a password, nine case styles, sort / shuffle / dedupe / number / join lines, CRLF ⇄ LF, pull out emails, links, IP addresses or numbers, UUIDs, timestamps, strong passwords and lorem ipsum. Copy it back, or save it as .txt, .json, .yaml, .xml, .md, .csv, .env and more. Open a file or drop one on it. It keeps the text as you type
- **Your own toolbar** in the text editor: pin any tool to the bar (the pin in the palette, or *Customize the bar*), take buttons off, put them in the order you like; *Preview* shows Markdown or HTML as it looks (live, scripts off), *Compare* shows what was added and removed against another text, *Recent* brings back earlier texts, and there's a light theme. Keys: Ctrl+G go to line, Ctrl+D duplicate line, Alt+↑/↓ move lines, Ctrl+Shift+K delete line, Ctrl+/ comment lines, Ctrl+Shift+V preview
- **Stickers in the screenshot editor** (S): cover private details with a *Sensitive information* label, yellow *Caution* tape, red *Danger* tape, a *Confidential* stamp or a black bar, instead of blurring them. They are solid (nothing underneath survives in the saved picture), a tall area gets several strips of tape, and the words can be your own
- **Prices in other currencies** (a quiet extra, nowhere in the popup): select a price on a page (*100 USD*, *$1,299.99*, *JD 50*, *٢٥٠ دينار*) and right-click it: one menu line shows it in your first currency (JOD to start with); clicking it opens a small card with the others and Copy. Plain numbers show nothing. The card's *Converter* button opens the full page: an amount that can be a sum (250\*4, 1,200 - 15%), any of 160 currencies, swap, and your own list. Rates come from open.er-api.com (backup: the currency-api on jsDelivr), are fetched at most every 6 hours, and the last ones keep working offline (the dinar, riyal, dirham and other currencies fixed to the dollar work even before the first fetch)
- **The screenshot editor** also moves and recolours what you drew (Select tool), edits text after it's placed (double-click), draws circles (Shift: perfect circle; boxes become squares), and Delete / arrow keys work on the selected shape. Text comes in 18 fonts, bold, italic, or on a coloured label; the drawing cursor is a white cross with a dark outline and a dot in the current colour, so it shows on white and dark pages alike
- **The Download video / Save photo button** goes in the corner you pick (drag it, or the corner squares in its menu or the popup), and hides for the page (×) or for a whole site
- **Downloads that need the browser stay in the browser**: before YDM takes a download over, it checks it can fetch the file by itself (some sites hand a file only to the browser that asked: a login token, a form, a one-time link). If it can't, the browser keeps its download and the popup says why, instead of a download that fails in YDM
- **Videos, audio and PDFs the browser opens in a tab** (instead of downloading them) are caught too: the popup's *This tab is a file* card, or automatically (Options in the popup)
- **Streamed videos**: a player that fetches the video 2 MB at a time is listed once, as the whole file, and HLS / DASH streams (the ones made of hundreds of small pieces) are listed as one stream (*every quality*) instead of their pieces; YDM downloads all the pieces and joins them into one video
- **Browser extension** for Chrome, Edge, Brave, Opera and Firefox: catches downloads automatically, a **Download video** button over videos and a **Save photo** button over big pictures (both find the post a feed item belongs to), "Save every photo and video of this post" on post links, a list of media streams the page plays, right-click "Download with YDM" / "Download all links"
- **Updates itself** from GitHub Releases: downloads the new version in the background, one click to restart, downloads carry on
- Queue, scheduler, speed limit, "when everything finishes: sleep / shut down", batch add, drag & drop and Ctrl+V for links, category folders, tray, a notification when a download fails

## 1. Run it

Requires **Python 3.10+** (python.org, tick "Add to PATH").

Double-click **`run.bat`**. The first run creates a virtual environment and installs dependencies.

Or manually:
```
pip install -r requirements.txt
python main.py
```

Video tools: YDM offers to install FFmpeg and Deno the first time you grab a video (Options → Video → Install). Without them videos are limited to combined formats, usually 720p.

## 2. Install the browser extension

Easiest: Options → Browser → click your browser. YDM opens its extensions page and the extension folder.

**Chrome, Edge, Brave, Opera**
1. Open `chrome://extensions` (`edge://extensions`, `brave://extensions`, `opera://extensions`)
2. Turn on **Developer mode**
3. Click **Load unpacked** and select the `extension` folder (installed copies: Start menu → *YDM browser extension folder*)
4. Pin the YDM icon; the popup should show **Connected** while the app is running

**Firefox** (121 or newer)
- To try it: open `about:debugging#/runtime/this-firefox` → **Load Temporary Add-on…** → pick `manifest.json` in the extension folder. Firefox forgets it when it closes.
- For good: Firefox only keeps add-ons that Mozilla has signed. Install `YDM-Firefox.xpi` from the release page (about:addons → ⚙ → *Install Add-on From File…*). The release workflow signs it when the repo has the `AMO_JWT_ISSUER` / `AMO_JWT_SECRET` secrets (free API keys from addons.mozilla.org → Developer Hub → *Manage API Keys*).
- If the popup says it needs access to all sites, click **Allow on all sites**.

If YDM isn't running, downloads stay in the browser as normal.

## 3. Build and release

Double-click **`build.bat`** → `dist\YDM\YDM.exe` plus the installer `dist\YDM-Setup-<version>.exe` (needs Inno Setup: `winget install -e --id JRSoftware.InnoSetup`). The installer adds Start menu/desktop shortcuts, an uninstaller, the browser extension folder and an optional "Start with Windows" (minimized to tray).

**In-app updates (one-time setup):** create a public GitHub repo, then set `UPDATE_REPO = "your-name/YDM"` in `ydm/config.py`.

**Each release** (GitHub builds the installer: `.github/workflows/release.yml`):
1. Raise `APP_VERSION` in `ydm/config.py` (e.g. `1.4.0` → `1.5.0`) and commit
2. Tag and push: `git tag -a v1.5.0 -m "What's new…"` then `git push origin main v1.5.0`
3. GitHub Actions builds `YDM-Setup-1.5.0.exe` on Windows (about 10 minutes) and attaches it to the release, with the tag message as the notes

To attach a missing installer to an existing tag: Actions → Release → Run workflow → enter the tag. `build.bat` still builds locally for testing.

Installed copies look for a new version by themselves when YDM starts and every 4 hours for as long as it runs (Options → Updates), download the setup in the background, then say so (a banner, a Windows notification when YDM is in the tray, and *Restart to install YDM x* in the Help and tray menus) and restart into it with one click. Or choose *Install it by itself when nothing is downloading*: YDM waits for a quiet moment, counts down 20 seconds (with *Not now*), and restarts into the new version. The installer runs silently and starts YDM again. Nobody reinstalls by hand.

## Make it yours

| What | Where |
|---|---|
| App name | `APP_NAME` / `APP_TITLE` in `ydm/config.py` (also rename it in `extension/manifest.json` and the `"YDM"` check in `background.js`) |
| Colours | Options → Appearance (presets and custom); defaults are `ACCENT` / `SIGNAL` in `ydm/config.py`, presets in `theme.PRESETS` |
| Update source | `UPDATE_REPO` in `ydm/config.py` |
| Categories / extensions | `CATEGORIES` in `ydm/config.py` |
| Video sites auto-detected in the Add dialog | `VIDEO_SITES` in `ydm/gui/dialogs.py` |
| Segment sizes, retries, slow-connection rule | constants at the top of `ydm/engine/http_downloader.py` |

After changing colours, run `python make_icons.py` to redraw the app and extension icons.

## How it's built

```
main.py                        app start, single instance, yt-dlp override, local server
ydm/config.py                  settings, categories, branding, update repo
ydm/server.py                  127.0.0.1:9614 endpoint for the extension (/ping, /add)
ydm/tools.py                   FFmpeg / Deno install, yt-dlp hot update
ydm/updater.py                 GitHub Releases check, download, silent install
ydm/engine/http_downloader.py  probe-as-first-segment → split → parallel ranges → steal/reconnect → finalize
ydm/engine/video_downloader.py yt-dlp finds streams; HTTP streams go through the segmented engine + FFmpeg merge
ydm/engine/manager.py          queue, scheduler, retries, speed calc, persistence (downloads.json)
ydm/engine/hosts.py            per-server connection limits learned from 429/503
ydm/gui/                       main window, dialogs, list model + meter, widgets, icons, theme
extension/                     MV3 extension for Chromium browsers and Firefox (background, content button, popup)
```

Data lives in `%APPDATA%\YDM` (`settings.json`, `downloads.json`, `hosts.json`, `tools\`). Unfinished files are saved as `name.ext.ydm` next to the final file.

**Security notes:** the local endpoint only listens on 127.0.0.1 and rejects requests from web pages (only extensions and local programs are accepted). Cookies forwarded by the extension are stored in `downloads.json` until the download is removed from the list. Updates are only taken from the GitHub repo in `UPDATE_REPO`.

**Please use it responsibly.** Only download content you have the right to download, and respect each site's terms.
