from __future__ import annotations

import re
from urllib.parse import urlparse

from PySide6.QtCore import QObject, QRectF, QRunnable, QSize, QThreadPool, QTime, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QFileDialog, QFormLayout, QGridLayout,
                               QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QPushButton, QRadioButton, QScrollArea, QSpinBox, QStackedWidget, QTimeEdit,
                               QVBoxLayout, QWidget)

from .. import browsers, startup, tools, updater, vault
from ..config import APP_NAME, APP_VERSION, UPDATE_REPO, Settings
from ..engine import Status
from ..engine.auth import LOGINS
from ..utils import open_path
from . import frame, hudbar, icons, theme

VIDEO_SITES = ("youtube.com", "youtu.be", "vimeo.com", "tiktok.com", "instagram.com", "facebook.com",
               "fb.watch", "x.com", "twitter.com", "dailymotion.com", "twitch.tv", "reddit.com",
               "soundcloud.com", "bilibili.com")
URL_RE = re.compile(r"(?:https?|ftps?)://[^\s\"'<>]+", re.I)


def _segment_qss(index: int, count: int) -> str:
    """Joined toggle buttons (File | Video, Dark | Light | Match Windows)."""
    radius = ""
    if index > 0:
        radius += "border-top-left-radius:0; border-bottom-left-radius:0; margin-left:-1px;"
    if index < count - 1:
        radius += "border-top-right-radius:0; border-bottom-right-radius:0;"
    return (f"QPushButton {{ padding: 6px 12px; {radius} }}"
            f"QPushButton:checked {{ background: {theme.SELECT}; border-color: {theme.ACCENT_INK}; "
            f"color: {theme.ACCENT_INK}; }}")


def _card_qss() -> str:
    """A design card in Options → Appearance: two lines, accent outline when picked."""
    return (f"QPushButton {{ text-align: left; padding: 8px 12px; }}"
            f"QPushButton:checked {{ background: {theme.SELECT}; border-color: {theme.ACCENT_INK}; "
            f"color: {theme.TEXT}; }}")


def looks_like_video_page(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(host == s or host.endswith("." + s) for s in VIDEO_SITES)


def find_urls(text: str) -> list[str]:
    seen, out = set(), []
    for u in URL_RE.findall(text or ""):
        u = u.rstrip(").,;]")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


class Dialog(frame.Frameless, QDialog):
    """Base: YDM's own title bar (title + close), consistent margins."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.titlebar = frame.TitleBar(self, height=32, maximize=False, minimize=False, ground="BG")
        self.install_title_bar(self.titlebar, overlay=True)

    def showEvent(self, event):
        theme.apply_window_chrome(self)
        super().showEvent(event)


def _hairline() -> QFrame:
    f = QFrame()
    f.setObjectName("hairline")
    f.setFrameShape(QFrame.NoFrame)
    return f


# ---------------------------------------------------------------- background work
class _Signals(QObject):
    done = Signal(int, object)
    failed = Signal(int, str)


class _Job(QRunnable):
    def __init__(self, ticket: int, fn, *args):
        super().__init__()
        self.ticket, self.fn, self.args = ticket, fn, args
        self.signals = _Signals()

    def run(self):
        try:
            result, error = self.fn(*self.args), None
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).replace("ERROR: ", "")
            result, error = None, (msg.splitlines()[0][:200] if msg else exc.__class__.__name__)
        try:
            if error is None:
                self.signals.done.emit(self.ticket, result)
            else:
                self.signals.failed.emit(self.ticket, error)
        except RuntimeError:
            pass                        # dialog already closed


# ------------------------------------------------------------------- batch add
class BatchDialog(Dialog):
    """Several links at once (pasted text, dropped text, a list from a page)."""

    def __init__(self, urls: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add several downloads")
        self.setMinimumSize(620, 420)
        title = QLabel(f"{len(urls)} links found")
        title.setObjectName("title")
        self.list = QListWidget()
        self.list.setObjectName("choices")
        for u in urls:
            it = QListWidgetItem(u)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.list.addItem(it)
        self.start_now = True
        later = QPushButton("Add to queue")
        now = QPushButton("Start all")
        now.setObjectName("primary")
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        later.clicked.connect(lambda: self._done(False))
        now.clicked.connect(lambda: self._done(True))
        row = QHBoxLayout()
        row.addStretch(1)
        for b in (cancel, later, now):
            row.addWidget(b)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(title)
        hint = QLabel("Untick anything you don't want. They download in order, a few at a time.")
        hint.setObjectName("muted")
        lay.addWidget(hint)
        lay.addWidget(self.list, 1)
        lay.addLayout(row)

    def _done(self, start: bool):
        self.start_now = start
        self.accept()

    def urls(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]


# ----------------------------------------------------------------- login
class LoginDialog(Dialog):
    """User name and password for a server that asks (HTTP Basic/Digest/NTLM or FTP)."""

    def __init__(self, host: str = "", user: str = "", parent=None, ask_host: bool = False,
                 note: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Login")
        self.setMinimumWidth(420)
        title = QLabel(f"Log in to {host}" if host and not ask_host else "Site login")
        title.setObjectName("title")
        sub = QLabel(note or "YDM answers Basic, Digest and NTLM logins, and FTP. "
                             "For Windows domains write DOMAIN\\user.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        self.host = QLineEdit(host)
        self.host.setPlaceholderText("example.com (also covers its subdomains)")
        self.user = QLineEdit(user)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.remember = QCheckBox("Remember for this site")
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        if ask_host:
            form.addRow("Site", self.host)
        form.addRow("User name", self.user)
        form.addRow("Password", self.password)
        if not ask_host:
            form.addRow("", self.remember)
        ok = QPushButton("Save" if ask_host else "Log in")
        ok.setObjectName("primary")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addLayout(form)
        lay.addWidget(_hairline())
        lay.addLayout(row)
        (self.user if not user else self.password).setFocus()

    def values(self) -> tuple[str, str, str, bool]:
        return (self.host.text().strip().lower(), self.user.text().strip(), self.password.text(),
                self.remember.isChecked())


# ------------------------------------------------------------- renew address
class MirrorsDialog(Dialog):
    """Other addresses of the same file: YDM takes pieces from all of them at once."""

    def __init__(self, item, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Mirrors")
        self.setMinimumWidth(560)
        title = QLabel("Download from several servers")
        title.setObjectName("title")
        sub = QLabel("Paste other addresses of this same file, one per line (a mirror list, another CDN). "
                     "Each server has its own connection limit, so together they're faster. YDM checks every "
                     "one first: same size and the same bytes, or it isn't used.")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        self.edit = QPlainTextEdit("\n".join(item.mirrors))
        self.edit.setPlaceholderText("https://mirror.example.org/file.iso")
        self.edit.setFixedHeight(110)
        self.status = QListWidget()
        self.status.setObjectName("choices")
        state_ink = {"ok": "Completed", "checking": "Queued", "bad": "Error"}
        for s in item.sources:
            text = {"ok": "in use", "checking": "checking…", "bad": "not used"}.get(s["state"], s["state"])
            if s["state"] == "ok" and s.get("limit"):
                text += f" · takes {s['limit']} connection{'s' * (s['limit'] != 1)}"
            if s.get("note"):
                text += f" · {s['note']}"
            it = QListWidgetItem(f"{s['host']}{'  (original)' if s.get('primary') else ''}  —  {text}")
            it.setForeground(theme.ink(state_ink.get(s["state"], "Queued")))
            it.setToolTip(s.get("url", ""))
            self.status.addItem(it)
        self.status.setTextElideMode(Qt.ElideMiddle)
        self.status.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.status.setVisible(bool(item.sources))
        self.status.setFixedHeight(min(160, 10 + 32 * max(1, len(item.sources))))
        ok = QPushButton("Use these")
        ok.setObjectName("primary")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addWidget(self.edit)
        lay.addWidget(self.status)
        lay.addWidget(_hairline())
        lay.addLayout(row)

    def urls(self) -> list[str]:
        return find_urls(self.edit.toPlainText())


class RenewDialog(Dialog):
    """The link of an unfinished download stopped working: get a fresh one, keep the progress."""

    def __init__(self, name: str, page: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Renew download address")
        self.setMinimumWidth(500)
        self.choice = ""
        title = QLabel("Renew the address")
        title.setObjectName("title")
        body = QLabel(f"<b>{name}</b> keeps what it already downloaded. Click its download link again "
                      "in the browser: YDM catches the fresh link, checks it is the same file, and "
                      "carries on from where it stopped.")
        body.setWordWrap(True)
        body.setTextFormat(Qt.RichText)
        hint = QLabel("No browser page? Paste the new link instead.")
        hint.setObjectName("muted")
        self.btn_page = icons.put(QPushButton(" Open the page and wait" if page else " Wait for the link"),
                                  "open", "on_accent", 16)
        self.btn_page.setObjectName("primary")
        self.btn_page.setDefault(True)
        paste = icons.put(QPushButton(" Paste a link…"), "link", "text", 16)
        cancel = QPushButton("Cancel")
        self.btn_page.clicked.connect(lambda: self._pick("wait"))
        paste.clicked.connect(lambda: self._pick("paste"))
        cancel.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(paste)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(self.btn_page)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(body)
        lay.addWidget(hint)
        lay.addWidget(_hairline())
        lay.addLayout(row)

    def _pick(self, choice: str):
        self.choice = choice
        self.accept()


# ------------------------------------------------------- when-done countdown
class CountdownDialog(Dialog):
    def __init__(self, action: str, seconds: int = 30, parent=None):
        super().__init__(parent)
        self.action, self.left = action, seconds
        self.setWindowTitle(APP_NAME)
        self.label = QLabel()
        self.label.setObjectName("title")
        sub = QLabel("All downloads have finished.")
        sub.setObjectName("muted")
        cancel = QPushButton("Cancel")
        now = QPushButton(f"{action} now")
        now.setObjectName("primary")
        cancel.clicked.connect(self.reject)
        now.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(now)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.addWidget(sub)
        lay.addWidget(self.label)
        lay.addLayout(row)
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._tick(first=True)

    def _tick(self, first: bool = False):
        if not first:
            self.left -= 1
        if self.left <= 0:
            self.timer.stop()
            self.accept()
            return
        self.label.setText(f"{self.action} in {self.left} s")


# ---------------------------------------------------------------- settings dialog
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
PAGES = ["General", "Connection", "Scheduler", "Browser", "Video", "Proxy & logins", "Appearance", "Updates"]
PROXY_MODES = [("none", "No proxy"), ("system", "Use the Windows proxy settings"),
               ("http", "HTTP proxy"), ("socks5", "SOCKS5 proxy")]


class _Swatch(QPushButton):
    """A theme preset: the accent as a disc, the meter colour as a bar under it."""

    def __init__(self, name: str, accent: str, signal: str):
        super().__init__()
        self.name, self.accent, self.signal = name, accent, signal
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(name)
        self.setFixedSize(QSize(46, 46))
        self.setStyleSheet("QPushButton { background: transparent; border: 1px solid transparent; border-radius: 8px; }"
                           f"QPushButton:hover {{ border-color: {theme.LINE}; }}")

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.isChecked():
            p.setPen(QColor(theme.TEXT))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self.accent))
        p.drawEllipse(QRectF(11, 7, 24, 24))
        p.setBrush(QColor(self.signal))
        p.drawRoundedRect(QRectF(11, 35, 24, 4), 2, 2)
        p.end()


class _BarPreview(QWidget):
    """The progress bar at a few points, in the colours being chosen."""

    STOPS = [(0.12, Status.DOWNLOADING), (0.64, Status.DOWNLOADING), (0.55, Status.PAUSED), (1.0, Status.COMPLETED)]

    ICONS = ("add", "resume", "pause", "folder", "video", "music", "archive", "settings")

    def __init__(self):
        super().__init__()
        self.setFixedHeight(24 * len(self.STOPS) + 34)
        self._font = theme.number_font(8.5)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setFont(self._font)
        for i, (frac, status) in enumerate(self.STOPS):
            y = i * 24 + 4
            color = hudbar.draw_bar(p, QRectF(0, y, self.width() - 110, 14), None, fraction=frac, status=status)
            p.setPen(color)
            label = f"{frac * 100:.0f}%" + ("  paused" if status == Status.PAUSED else "")
            p.drawText(QRectF(self.width() - 100, y - 3, 100, 20), Qt.AlignLeft | Qt.AlignVCenter, label)
        y = 24 * len(self.STOPS) + 6
        for i, name in enumerate(self.ICONS):
            p.drawPixmap(i * 34, y, icons.pixmap(name, "text", 22))
        p.end()



class SettingsDialog(Dialog):
    install_tools = Signal()
    check_updates = Signal()
    update_ytdlp = Signal()
    # accent, signal, bar colours, ui mode, design, bar style, icon style: applied live, undone on Cancel
    theme_preview = Signal(str, str, str, str, str, str, str)

    def __init__(self, settings: Settings, parent=None, open_tab: int = 0):
        super().__init__(parent)
        self.setWindowTitle("Options")
        self.setMinimumSize(720, 470)
        self.resize(900, 640)
        self.s = settings
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(190)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        nav_icons = ["settings", "speed", "scheduler", "link", "video", "globe", "palette", "update"]
        for name, ic in zip(PAGES, nav_icons):
            QListWidgetItem(icons.icon(ic, "muted", 18), name, self.nav).setData(Qt.UserRole, ic)
        self.pages = QStackedWidget()

        # General
        g, gf = self._page("General", "Where files go and how YDM behaves.")
        self.dir_edit = QLineEdit(settings.download_dir)
        browse = icons.put(QPushButton(""), "folder", "text", 16)
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.dir_edit, 1)
        row.addWidget(browse)
        gf.addRow("Download folder", row)
        self.remember_box = QCheckBox(f"Always save to {settings.remember_dir}  (picked in a download window)"
                                      if settings.remember_dir else "Always save to the folder I pick in a download window")
        self.remember_box.setChecked(bool(settings.remember_dir))
        self.remember_box.setEnabled(bool(settings.remember_dir))
        self.remember_box.setToolTip("Untick to go back to the download folder above")
        gf.addRow("", self.remember_box)
        self.cat_box = QCheckBox("Sort into category folders (Video, Music, Programs…)")
        self.cat_box.setChecked(settings.use_category_folders)
        gf.addRow("", self.cat_box)
        self.tray_box = QCheckBox("Closing the window keeps YDM running in the tray")
        self.tray_box.setChecked(settings.minimize_to_tray)
        gf.addRow("", self.tray_box)
        self._startup_was = startup.is_enabled()
        self.startup_box = QCheckBox("Start YDM when Windows starts (in the tray)")
        self.startup_box.setChecked(self._startup_was)
        self.startup_box.setToolTip("The same switch as YDM in Task Manager → Startup apps")
        self.startup_box.setVisible(startup.supported())
        gf.addRow("", self.startup_box)
        self.prestart_box = QComboBox()
        self.prestart_box.addItem("Start downloading right away, while I choose where to save it", True)
        self.prestart_box.addItem("Wait until I press Start download", False)
        self.prestart_box.setCurrentIndex(0 if settings.prestart else 1)
        self.prestart_box.setToolTip("A new download's window asks for the name and the folder. Right away: the "
                                     "file is already coming down meanwhile (nothing is lost when you pick "
                                     "another folder). Wait: nothing downloads until you press Start download.")
        gf.addRow("New downloads", self.prestart_box)
        self.existing_box = QComboBox()
        for key, label in (("ask", "Ask me"), ("keep", "Keep both (the new one gets a number)"),
                           ("replace", "Replace the old file"), ("skip", "Skip the download")):
            self.existing_box.addItem(label, key)
        self.existing_box.setCurrentIndex(max(0, self.existing_box.findData(settings.existing_action)))
        self.existing_box.setToolTip("When a file with the same name is already in the folder, or the same link "
                                     "was downloaded before, or a finished download turns out to be the same file "
                                     "as one you have under another name.")
        gf.addRow("File already there", self.existing_box)
        self.window_box = QCheckBox("Show a small window for each download (progress, then Open / Open folder)")
        self.window_box.setChecked(settings.progress_window)
        gf.addRow("", self.window_box)
        self.finish_box = QCheckBox("When a download finishes, show its window (Open / Open folder)")
        self.finish_box.setChecked(settings.finish_window)
        self.finish_box.setToolTip("Off: the window closes by itself when the download is done")
        gf.addRow("", self.finish_box)
        self.notify_box = QCheckBox("Windows notification when a download fails")
        self.notify_box.setChecked(settings.notify_on_complete)
        gf.addRow("", self.notify_box)
        self.clip_box = QCheckBox("Offer to download links I copy")
        self.clip_box.setChecked(settings.watch_clipboard)
        gf.addRow("", self.clip_box)

        # Connection
        c, cf = self._page("Connection", "More connections are faster only until your line is full or the server "
                                         "says no. On Automatic, YDM measures the speed while it adds connections, "
                                         "stops where more stop helping, and remembers the best count per server.")
        self.auto_conn = QCheckBox("Automatic (fastest count per server)")
        self.auto_conn.setChecked(settings.auto_connections)
        cf.addRow("Connections", self.auto_conn)
        self.conn = QSpinBox()
        self.conn.setRange(1, 32)
        self.conn.setValue(settings.connections)
        self.conn.setEnabled(not settings.auto_connections)
        self.auto_conn.toggled.connect(lambda on: self.conn.setEnabled(not on))
        cf.addRow("Fixed count", self.conn)
        self.active = QSpinBox()
        self.active.setRange(1, 10)
        self.active.setValue(settings.max_active)
        cf.addRow("Downloads at the same time", self.active)
        self.limit = QSpinBox()
        self.limit.setRange(0, 1_000_000)
        self.limit.setSuffix(" KB/s")
        self.limit.setSpecialValueText("Unlimited")
        self.limit.setValue(settings.speed_limit_kbps)
        cf.addRow("Speed limit", self.limit)
        self.net_box = QCheckBox("Watch the network: wait when it drops, reconnect at once when it changes")
        self.net_box.setChecked(settings.watch_network)
        self.net_box.setToolTip("Wi-Fi to cable, another Wi-Fi, a VPN: the old connections are dead, so YDM "
                                "reconnects right away instead of waiting for them to time out. Downloads carry on "
                                "where they were. The Dashboard lists every change.")
        cf.addRow("Network", self.net_box)

        # Scheduler
        sc, sf = self._page("Scheduler", "Unfinished and queued downloads start at the start time and pause at "
                                         "the stop time. A window like 23:00 → 07:00 runs overnight.")
        self.sched_box = QCheckBox("Only download queued files inside this time window")
        self.sched_box.setChecked(settings.scheduler_enabled)
        sf.addRow("", self.sched_box)
        self.start_time = QTimeEdit(QTime.fromString(settings.scheduler_start, "HH:mm"))
        self.stop_time = QTimeEdit(QTime.fromString(settings.scheduler_stop, "HH:mm"))
        for w in (self.start_time, self.stop_time):
            w.setDisplayFormat("HH:mm")
        sf.addRow("Start at", self.start_time)
        sf.addRow("Stop at", self.stop_time)
        days_row = QHBoxLayout()
        self.day_boxes = []
        for i, name in enumerate(DAYS):
            b = QCheckBox(name)
            b.setChecked(i in settings.scheduler_days)
            self.day_boxes.append(b)
            days_row.addWidget(b)
        sf.addRow("Days", days_row)

        # Browser
        b, bf = self._page("Browser", "The YDM extension hands browser downloads and videos to this app, "
                                      "so you never copy a link by hand.")
        self.confirm_box = QCheckBox("Ask where to save files sent from the browser (Options → General: start "
                                     "right away or wait)")
        self.confirm_box.setChecked(settings.show_add_dialog)
        bf.addRow("", self.confirm_box)
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(settings.port)
        bf.addRow("Extension port", self.port)
        found = browsers.installed()
        brow = QHBoxLayout()
        brow.setSpacing(6)
        self.browser_buttons = []
        for name, program, page, how_to in found:
            btn = QPushButton(name)
            btn.setToolTip(f"Opens {name}'s extensions page and the extension folder. {how_to}")
            btn.clicked.connect(lambda _=False, p=program, u=page, n=name, h=how_to: self._add_to_browser(p, u, n, h))
            brow.addWidget(btn)
            self.browser_buttons.append(btn)
        folder = icons.put(QPushButton(" Extension folder"), "folder", "text", 16)
        folder.clicked.connect(lambda: open_path(str(browsers.extension_dir())))
        brow.addWidget(folder)
        brow.addStretch(1)
        bf.addRow("Add it to", brow)
        self.browser_how = QLabel("Pick your browser: YDM opens its extensions page and the extension folder. "
                                  "Chrome, Edge, Brave, Opera: turn on Developer mode, click Load unpacked, pick the "
                                  "folder. Firefox: Load Temporary Add-on…, pick manifest.json in the folder (for "
                                  "good: YDM-Firefox.xpi from the release page, then about:addons → ⚙ → Install "
                                  "Add-on From File).")
        self.browser_how.setObjectName("muted")
        self.browser_how.setWordWrap(True)
        bf.addRow(self.browser_how)

        # Video
        v, vf = self._page("Video", "YDM uses yt-dlp to find the video on a page, then downloads it with its "
                                    "own multi-connection engine.")
        self.tools_status = QLabel()
        self.tools_status.setWordWrap(True)
        vf.addRow("Video tools", self.tools_status)
        tools_btn = icons.put(QPushButton(" Install / repair"), "tools", "text", 16)
        tools_btn.clicked.connect(self.install_tools.emit)
        ytdlp_btn = icons.put(QPushButton(" Update yt-dlp now"), "refresh", "text", 16)
        ytdlp_btn.clicked.connect(self.update_ytdlp.emit)
        trow = QHBoxLayout()
        trow.addWidget(tools_btn)
        trow.addWidget(ytdlp_btn)
        trow.addStretch(1)
        vf.addRow("", trow)
        self._refresh_tools()

        # Proxy & logins
        n, nf = self._page("Proxy & logins", "A proxy carries web and video downloads (FTP connects directly). "
                                             "Saved logins answer servers that ask for a user name and password.")
        self.proxy_mode = QComboBox()
        for key, label in PROXY_MODES:
            self.proxy_mode.addItem(label, key)
        self.proxy_mode.setCurrentIndex(max(0, [k for k, _ in PROXY_MODES].index(settings.proxy_mode)
                                            if settings.proxy_mode in dict(PROXY_MODES) else 0))
        nf.addRow("Proxy", self.proxy_mode)
        self.proxy_host = QLineEdit(settings.proxy_host)
        self.proxy_host.setPlaceholderText("proxy.example.com")
        self.proxy_port = QSpinBox()
        self.proxy_port.setRange(1, 65535)
        self.proxy_port.setValue(settings.proxy_port or 8080)
        hp = QHBoxLayout()
        hp.addWidget(self.proxy_host, 1)
        hp.addSpacing(6)
        hp.addWidget(QLabel("Port"))
        hp.addWidget(self.proxy_port)
        nf.addRow("Address", hp)
        self.proxy_user = QLineEdit(settings.proxy_user)
        self.proxy_user.setPlaceholderText("Only if the proxy asks")
        self.proxy_pass = QLineEdit(vault.reveal(settings.proxy_pass))
        self.proxy_pass.setEchoMode(QLineEdit.Password)
        self.proxy_pass.setPlaceholderText("Password")
        up = QHBoxLayout()
        up.addWidget(self.proxy_user, 1)
        up.addWidget(self.proxy_pass, 1)
        nf.addRow("Proxy login", up)
        self.proxy_test = icons.put(QPushButton(" Test"), "globe", "text", 16)
        self.proxy_test.clicked.connect(self._test_proxy)
        self.proxy_result = QLabel("")
        self.proxy_result.setObjectName("muted")
        tp = QHBoxLayout()
        tp.addWidget(self.proxy_test)
        tp.addWidget(self.proxy_result, 1)
        nf.addRow("", tp)
        self.proxy_mode.currentIndexChanged.connect(self._proxy_fields)
        self._proxy_fields()

        self.logins = QListWidget()
        self.logins.setObjectName("choices")
        self.logins.setFixedHeight(118)
        self._fill_logins()
        add_login = icons.put(QPushButton(" Add…"), "key", "text", 16)
        add_login.clicked.connect(self._add_login)
        del_login = QPushButton("Remove")
        del_login.clicked.connect(self._remove_login)
        lr = QHBoxLayout()
        lr.addWidget(add_login)
        lr.addWidget(del_login)
        lr.addStretch(1)
        lcol = QVBoxLayout()
        lcol.setSpacing(6)
        lcol.addWidget(self.logins)
        lcol.addLayout(lr)
        nf.addRow("Site logins", lcol)

        # Appearance
        a, af = self._page("Appearance", "Pick a design, then fine-tune its progress bar, icons and colours. "
                                         "It changes right away; Cancel puts it back.")
        self._accent, self._signal = settings.accent, settings.signal
        self._saved_theme = (settings.accent, settings.signal, settings.bar_colors, settings.ui_mode,
                             settings.design, settings.bar_style, settings.icon_style)
        design_row = QGridLayout()
        design_row.setSpacing(8)
        self.design_group = QButtonGroup(self)
        for n, (key, d) in enumerate(theme.DESIGNS.items()):
            b = QPushButton(f"{d['label']}\n{d['blurb']}")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setProperty("design", key)
            b.setMinimumSize(150, 54)
            b.setStyleSheet(_card_qss())
            b.setChecked(settings.design == key)
            self.design_group.addButton(b)
            design_row.addWidget(b, n // 3, n % 3)
        self.design_group.buttonClicked.connect(lambda _b: self._design_changed())
        af.addRow("Design", design_row)
        self.bar_style = QComboBox()
        self.icon_style = QComboBox()
        for combo, styles, current in ((self.bar_style, theme.BAR_STYLES, settings.bar_style),
                                       (self.icon_style, theme.ICON_STYLES, settings.icon_style)):
            combo.addItem("", "")                       # "As the design (…)", filled in by _style_labels
            for key, label in styles.items():
                combo.addItem(label, key)
            combo.setCurrentIndex(max(0, combo.findData(current)))
            combo.currentIndexChanged.connect(lambda _i: self._emit_theme())
        self._style_labels()
        styles_row = QHBoxLayout()
        styles_row.setSpacing(8)
        for label, combo in (("Progress bar", self.bar_style), ("Icons", self.icon_style)):
            cap = QLabel(label)
            cap.setObjectName("muted")
            styles_row.addWidget(cap)
            styles_row.addWidget(combo, 1)
        af.addRow("Style", styles_row)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(0)
        self.mode_group = QButtonGroup(self)
        for i, (key, label, ic) in enumerate((("dark", " Dark", "moon"), ("light", " Light", "sun"),
                                              ("system", " Match Windows", "settings"))):
            b = icons.put(QPushButton(label), ic, "text", 16)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setProperty("mode", key)
            b.setStyleSheet(_segment_qss(i, 3))
            b.setChecked(settings.ui_mode == key)
            self.mode_group.addButton(b)
            mode_row.addWidget(b)
        mode_row.addStretch(1)
        self.mode_group.buttonClicked.connect(lambda _b: self._emit_theme())
        af.addRow("Mode", mode_row)
        sw_row = QHBoxLayout()
        sw_row.setSpacing(4)
        self.swatches = QButtonGroup(self)
        for name, (acc, sig) in theme.PRESETS.items():
            sw = _Swatch(name, acc, sig)
            sw.setChecked(acc.upper() == settings.accent.upper() and sig.upper() == settings.signal.upper())
            sw.clicked.connect(lambda _=False, acc=acc, sig=sig: self._pick_colors(acc, sig))
            self.swatches.addButton(sw)
            sw_row.addWidget(sw)
        sw_row.addStretch(1)
        af.addRow("Theme", sw_row)
        custom = QHBoxLayout()
        self.btn_accent = QPushButton(" Controls colour…")
        self.btn_signal = QPushButton(" Meter colour…")
        self.btn_accent.clicked.connect(lambda: self._custom_color(True))
        self.btn_signal.clicked.connect(lambda: self._custom_color(False))
        custom.addWidget(self.btn_accent)
        custom.addWidget(self.btn_signal)
        custom.addStretch(1)
        af.addRow("Custom", custom)
        self.bar_shift = QRadioButton("Shifts with progress: red → amber → yellow → green")
        self.bar_theme = QRadioButton("Always the meter colour")
        (self.bar_shift if settings.bar_colors != "theme" else self.bar_theme).setChecked(True)
        self.bar_shift.toggled.connect(lambda _: self._emit_theme())
        bar_col = QVBoxLayout()
        bar_col.setSpacing(6)
        bar_col.addWidget(self.bar_shift)
        bar_col.addWidget(self.bar_theme)
        af.addRow("Bar colour", bar_col)
        self.preview = _BarPreview()
        af.addRow("Preview", self.preview)
        self._paint_custom_buttons()

        # Updates
        u, uf = self._page("Updates", "New versions of YDM install themselves: no reinstalling by hand, and "
                                      "downloads in progress carry on after the restart.")
        uf.addRow("Installed version", QLabel(APP_VERSION))
        self.auto_box = QCheckBox("Look for new versions by itself (when YDM starts and every 4 hours)")
        self.auto_box.setChecked(settings.auto_update)
        self.auto_box.setToolTip("A new version downloads in the background; you don't have to check by hand.")
        uf.addRow("", self.auto_box)
        self.install_box = QComboBox()
        self.install_box.addItem("Tell me, and I restart YDM with one click", "ask")
        self.install_box.addItem("Install it by itself when nothing is downloading", "idle")
        self.install_box.setCurrentIndex(max(0, self.install_box.findData(settings.update_install)))
        self.install_box.setToolTip("By itself: YDM waits until no download is running and no download window is "
                                    "open, counts down 20 seconds (you can say Not now), then restarts into the "
                                    "new version. Queued downloads carry on after the restart.")
        self.install_box.setEnabled(settings.auto_update)
        self.auto_box.toggled.connect(self.install_box.setEnabled)
        uf.addRow("When it's ready", self.install_box)
        check = icons.put(QPushButton(" Check now"), "update", "text", 16)
        check.clicked.connect(self.check_updates.emit)
        check.setEnabled(updater.enabled())
        crow = QHBoxLayout()
        crow.addWidget(check)
        crow.addStretch(1)
        uf.addRow("", crow)
        if not updater.enabled():
            off = QLabel("Update checks are off in this build: set UPDATE_REPO in ydm/config.py to your "
                         "GitHub owner/repo.")
            off.setObjectName("muted")
            off.setWordWrap(True)
            uf.addRow(off)
        elif not updater.can_install():
            src = QLabel(f"Running from source: updates are announced here; install them with git pull. "
                         f"Releases: github.com/{UPDATE_REPO}")
            src.setObjectName("muted")
            src.setWordWrap(True)
            uf.addRow(src)

        save = QPushButton("Save")
        save.setObjectName("primary")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        btns = QHBoxLayout()
        btns.setContentsMargins(22, 12, 22, 16)
        btns.addStretch(1)
        btns.addWidget(cancel)
        btns.addWidget(save)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self.pages, 1)
        right.addWidget(_hairline())
        right.addLayout(btns)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.nav)
        lay.addLayout(right, 1)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(open_tab)

    # ------------------------------------------------------------ proxy & logins
    def _proxy_fields(self):
        mode = self.proxy_mode.currentData()
        manual = mode in ("http", "socks5")
        for w in (self.proxy_host, self.proxy_port, self.proxy_user, self.proxy_pass):
            w.setEnabled(manual)
        self.proxy_test.setEnabled(mode != "none")
        self.proxy_result.setText("")

    def _test_proxy(self):
        from ..engine import net
        url = net.proxy_url(self.proxy_mode.currentData(), self.proxy_host.text().strip(), self.proxy_port.value(),
                            self.proxy_user.text().strip(), self.proxy_pass.text())
        if not url:
            self.proxy_result.setText("No proxy found in the Windows settings.")
            return
        self.proxy_result.setText("Testing…")

        def probe():
            import time as _t
            t0 = _t.monotonic()
            with net.client(proxy=url, timeout=10) as c:
                r = c.get("https://www.gstatic.com/generate_204")
            return r.status_code, _t.monotonic() - t0

        job = _Job(0, probe)
        job.signals.done.connect(lambda _t, res: self.proxy_result.setText(
            f"Works: answered in {res[1] * 1000:.0f} ms." if res[0] in (200, 204) else f"Proxy answered HTTP {res[0]}."))
        job.signals.failed.connect(lambda _t, msg: self.proxy_result.setText(f"Didn't work: {msg}"))
        self._proxy_job = job
        QThreadPool.globalInstance().start(job)

    def _fill_logins(self):
        self.logins.clear()
        for host, user in LOGINS.all():
            it = QListWidgetItem(icons.icon("key", theme.MUTED, 16), f"{host}    {user}")
            it.setData(Qt.UserRole, host)
            self.logins.addItem(it)
        if not self.logins.count():
            it = QListWidgetItem("None yet. Logins you tick “Remember” on show up here.")
            it.setFlags(Qt.NoItemFlags)
            self.logins.addItem(it)

    def _add_login(self):
        dlg = LoginDialog(parent=self, ask_host=True)
        if dlg.exec():
            host, user, password, _ = dlg.values()
            if host and user:
                LOGINS.save(host, user, password)
                self._fill_logins()

    def _remove_login(self):
        it = self.logins.currentItem()
        if it and it.data(Qt.UserRole):
            LOGINS.remove(it.data(Qt.UserRole))
            self._fill_logins()

    # ---------------------------------------------------------------- appearance
    def _bar_mode(self) -> str:
        return "theme" if self.bar_theme.isChecked() else "shift"

    def _design(self) -> str:
        b = self.design_group.checkedButton()
        return b.property("design") if b else "studio"

    def _look(self) -> tuple:
        return (self._accent, self._signal, self._bar_mode(), self._ui_mode(), self._design(),
                self.bar_style.currentData() or "", self.icon_style.currentData() or "")

    def _style_labels(self):
        d = theme.DESIGNS[self._design()]
        self.bar_style.setItemText(0, f"As the design ({theme.BAR_STYLES[d['bar']]})")
        self.icon_style.setItemText(0, f"As the design ({theme.ICON_STYLES[d['icons']]})")

    def _design_changed(self):
        # a new design brings its own bar and icons; the combos go back to "As the design"
        for combo in (self.bar_style, self.icon_style):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._style_labels()
        self._emit_theme()

    def _ui_mode(self) -> str:
        b = self.mode_group.checkedButton()
        return b.property("mode") if b else "dark"

    def _pick_colors(self, accent: str, signal: str):
        self._accent, self._signal = accent, signal
        self._emit_theme()

    def _custom_color(self, accent: bool):
        start = QColor(self._accent if accent else self._signal)
        c = QColorDialog.getColor(start, self, "Controls colour" if accent else "Meter colour")
        if not c.isValid():
            return
        self.swatches.setExclusive(False)           # a custom pick isn't one of the presets
        for b in self.swatches.buttons():
            b.setChecked(False)
        self.swatches.setExclusive(True)
        if accent:
            self._accent = c.name().upper()
        else:
            self._signal = c.name().upper()
        self._emit_theme()

    def _paint_custom_buttons(self):
        self.btn_accent.setIcon(icons.icon("palette", self._accent, 16))
        self.btn_signal.setIcon(icons.icon("speed", self._signal, 16))

    def _emit_theme(self):
        self.theme_preview.emit(*self._look())
        self._restyle()

    def _restyle(self):
        """After a live theme switch: this dialog's own hand-set colours."""
        self._paint_custom_buttons()
        for i in range(self.nav.count()):
            it = self.nav.item(i)
            it.setIcon(icons.icon(it.data(Qt.UserRole), "muted", 18))
        for i, b in enumerate(self.mode_group.buttons()):
            b.setStyleSheet(_segment_qss(i, 3))
        for b in self.design_group.buttons():
            b.setStyleSheet(_card_qss())
        theme.apply_window_chrome(self)
        self.preview.update()
        for b in self.swatches.buttons():
            b.update()

    def reject(self):
        if self._look() != self._saved_theme:
            self.theme_preview.emit(*self._saved_theme)
        super().reject()

    def _page(self, title: str, blurb: str) -> tuple[QWidget, QFormLayout]:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(26, 22, 26, 10)
        outer.setSpacing(6)
        t = QLabel(title)
        t.setObjectName("title")
        d = QLabel(blurb)
        d.setObjectName("muted")
        d.setWordWrap(True)
        form = QFormLayout()
        form.setContentsMargins(0, 14, 0, 0)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        outer.addWidget(t)
        outer.addWidget(d)
        outer.addLayout(form)
        outer.addStretch(1)
        # a page taller than the window scrolls instead of squeezing its rows
        scroll = QScrollArea()
        scroll.setObjectName("page")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(w)
        self.pages.addWidget(scroll)
        return w, form

    def _refresh_tools(self):
        missing = tools.missing_for_video()
        if not missing:
            ff = tools.ffmpeg_path() or "on PATH"
            rt = next(iter(tools.js_runtimes()), "none")
            self.tools_status.setText(f"Ready  ·  FFmpeg {ff}  ·  JavaScript: {rt}")
        else:
            self.tools_status.setText("Missing: " + ", ".join(tools.NAMES.get(m, m) for m in missing)
                                      + ". Without them videos stop at 720p, YouTube may fail and "
                                        "photos from social sites can't be saved.")

    def _add_to_browser(self, program: str, page: str, name: str, how_to: str):
        try:
            browsers.open_extensions_page(program, page)
        except OSError as exc:
            self.browser_how.setText(f"Couldn't start {name}: {exc}")
            return
        open_path(str(browsers.extension_dir()))
        self.browser_how.setText(f"{name}: {how_to}  The folder is open in Explorer: "
                                 f"{browsers.extension_dir()}")

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Download folder", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def updated_settings(self) -> Settings:
        s = self.s
        s.download_dir = self.dir_edit.text().strip() or s.download_dir
        s.use_category_folders = self.cat_box.isChecked()
        s.minimize_to_tray = self.tray_box.isChecked()
        if self.startup_box.isChecked() != self._startup_was:
            try:
                startup.set_enabled(self.startup_box.isChecked())
            except OSError:
                pass
        s.notify_on_complete = self.notify_box.isChecked()
        s.finish_window = self.finish_box.isChecked()
        s.watch_clipboard = self.clip_box.isChecked()
        s.connections = self.conn.value()
        s.auto_connections = self.auto_conn.isChecked()
        s.max_active = self.active.value()
        s.speed_limit_kbps = self.limit.value()
        s.scheduler_enabled = self.sched_box.isChecked()
        s.scheduler_start = self.start_time.time().toString("HH:mm")
        s.scheduler_stop = self.stop_time.time().toString("HH:mm")
        s.scheduler_days = [i for i, b in enumerate(self.day_boxes) if b.isChecked()]
        s.port = self.port.value()
        s.show_add_dialog = self.confirm_box.isChecked()
        s.auto_update = self.auto_box.isChecked()
        s.update_install = self.install_box.currentData()
        s.progress_window = self.window_box.isChecked()
        s.prestart = bool(self.prestart_box.currentData())
        s.existing_action = self.existing_box.currentData()
        s.watch_network = self.net_box.isChecked()
        s.proxy_mode = self.proxy_mode.currentData()
        s.proxy_host = self.proxy_host.text().strip()
        s.proxy_port = self.proxy_port.value()
        s.proxy_user = self.proxy_user.text().strip()
        s.proxy_pass = vault.protect(self.proxy_pass.text())
        (s.accent, s.signal, s.bar_colors, s.ui_mode, s.design, s.bar_style,
         s.icon_style) = self._look()
        if not self.remember_box.isChecked():
            s.remember_dir = ""
        return s
