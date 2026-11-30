"""QA walk-through: every action, menu, right-click item, dialog, option and window of YDM, driven like a user would.

Anything that would leave the test (opening a file or the browser, the internet, installing tools, putting the PC
to sleep) is swapped for a recorder. Every exception raised inside Qt's event handlers is collected (Qt only
prints those and carries on), and the run fails on any of them. Prints QA OK at the end.
    .venv\\Scripts\\python tests\\test_qa.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import types
import urllib.request
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="ydm-qa-")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

if os.environ.get("QA_TRACE"):
    import faulthandler
    faulthandler.dump_traceback_later(int(os.environ["QA_TRACE"]), exit=True)
ERRORS: list[str] = []
CALLS: list[tuple] = []
CHECKS = [0]


def _hook(t, v, tb):
    text = "".join(traceback.format_exception(t, v, tb))
    ERRORS.append(text)
    print(text, file=sys.stderr, flush=True)


sys.excepthook = _hook
threading.excepthook = lambda a: ERRORS.append("".join(traceback.format_exception(a.exc_type, a.exc_value,
                                                                                    a.exc_traceback)))


def check(cond, what):
    CHECKS[0] += 1
    if not cond:
        raise AssertionError(what)


# ---- a server with files ------------------------------------------------------------------------------------
DATA = os.urandom(6 * 1024 * 1024)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if "/missing" in self.path:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        rng = self.headers.get("Range")
        a, b = 0, len(DATA) - 1
        if rng:
            x, y = re.match(r"bytes=(\d+)-(\d*)", rng).groups()
            a, b = int(x), (int(y) if y else b)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(DATA)}")
        else:
            self.send_response(200)
        body = DATA[a:b + 1]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        pause = 0.5 if "/crawl/" in self.path else 0.08 if "/slow/" in self.path else 0.0
        try:
            for i in range(0, len(body), 128 * 1024):
                self.wfile.write(body[i:i + 128 * 1024])
                if pause:
                    time.sleep(pause)
        except OSError:
            pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
srv.daemon_threads = True
srv.handle_error = lambda *a: None
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"

# ---- Qt, with everything that leaves the test recorded instead ----------------------------------------------
from PySide6.QtCore import QEventLoop, QMimeData, QPoint, Qt, QTimer, QUrl  # noqa: E402
from PySide6.QtGui import QDropEvent, QGuiApplication  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QLineEdit, QMenu, QMessageBox,  # noqa: E402
                               QSpinBox, QTimeEdit)

import webbrowser  # noqa: E402
import subprocess  # noqa: E402

from ydm.config import Settings  # noqa: E402
from ydm.engine import DownloadManager, Status  # noqa: E402
from ydm.engine.item import EXPIRED, LOGIN_NEEDED  # noqa: E402
from ydm.gui import theme, hudbar  # noqa: E402
import ydm.gui.main_window as mw  # noqa: E402
import ydm.gui.download_window as dwm  # noqa: E402
import ydm.gui.dialogs as dlgm  # noqa: E402
from ydm.server import LocalServer  # noqa: E402


def pump(sec=0.05):
    loop = QEventLoop()
    QTimer.singleShot(int(sec * 1000), loop.quit)
    loop.exec()


def rec(name):
    return lambda *a, **k: CALLS.append((name, a))


for mod in (mw, dwm):
    mod.open_path = rec("open")
    mod.reveal_in_folder = rec("reveal")
dwm.open_with = rec("open_with")
dlgm.open_path = rec("open")
webbrowser.open = rec("browser")


def _no_program(*a, **k):
    CALLS.append(("program", a))
    raise AssertionError(f"YDM tried to run a program: {a}")


mw.subprocess = types.SimpleNamespace(Popen=_no_program, SubprocessError=subprocess.SubprocessError,
                                      run=_no_program)
mw.updater.check = lambda *a, **k: None
mw.tools.install = rec("tool_install")
mw.tools.update_ytdlp = lambda *a, **k: None
mw.tools.update_gallery_dl = lambda *a, **k: None
dlgm.startup.set_enabled = rec("startup")

ANSWERS = {"question": QMessageBox.Yes, "text": "", "multi": "", "save": "", "dir": ""}


class FakeBox:                      # PySide calls Qt's own methods, so the modules get these stand-ins instead
    Yes, No, Ok, Cancel = QMessageBox.Yes, QMessageBox.No, QMessageBox.Ok, QMessageBox.Cancel

    @staticmethod
    def question(*a, **k):
        CALLS.append(("question", a[2] if len(a) > 2 else ""))
        return ANSWERS["question"]

    information = warning = critical = about = staticmethod(rec("message"))


class FakeFiles:
    getSaveFileName = staticmethod(lambda *a, **k: (ANSWERS["save"], ""))
    getExistingDirectory = staticmethod(lambda *a, **k: ANSWERS["dir"])


class FakeInput:
    getText = staticmethod(lambda *a, **k: (ANSWERS["text"], bool(ANSWERS["text"])))
    getMultiLineText = staticmethod(lambda *a, **k: (ANSWERS["multi"], bool(ANSWERS["multi"])))


MENUS: list[QMenu] = []


class RecMenu(QMenu):
    def exec(self, *a, **k):
        MENUS.append(self)


import ydm.gui.dashboard as dbm  # noqa: E402
for mod in (mw, dwm, dlgm, dbm):
    for name, fake in (("QMessageBox", FakeBox), ("QFileDialog", FakeFiles), ("QInputDialog", FakeInput)):
        if hasattr(mod, name):
            setattr(mod, name, fake)
mw.QMenu = RecMenu

DIALOGS: dict = {"CountdownDialog": "reject"}     # never shut down / sleep the PC
SEEN_DIALOGS: list[str] = []


def _fake_exec(self):
    name = type(self).__name__
    SEEN_DIALOGS.append(name)
    self.show()
    pump(0.1)
    answer = DIALOGS.get(name, "reject")
    if callable(answer):
        answer = answer(self)
    if answer == "accept":
        self.accept()
        return 1
    self.reject()
    return 0


dlgm.Dialog.exec = _fake_exec                     # every YDM dialog is a dialogs.Dialog (a Python class)


def trigger_all(menu: QMenu, skip=()) -> list[str]:
    """Click every item of a menu (and its submenus), except those named in skip."""
    done = []
    for a in menu.actions():
        if a.isSeparator() or not a.isEnabled():
            continue
        if a.menu():
            done += trigger_all(a.menu(), skip)
            continue
        if any(s in a.text() for s in skip):
            continue
        if os.environ.get("QA_TRACE"):
            print("  click:", a.text(), flush=True)
        a.trigger()
        pump(0.05)
        done.append(a.text())
    return done


# ---- the app, with downloads in every state ---------------------------------------------------------------
app = QApplication(sys.argv)
app.setStyle("Fusion")
app.setStyleSheet(theme.QSS)
DL = os.path.join(os.environ["APPDATA"], "dl")
os.makedirs(DL)
s = Settings(download_dir=DL, show_add_dialog=False, watch_network=False, auto_update=False)
s.save()
m = DownloadManager(s)
w = mw.MainWindow(m, s)
w.resize(1300, 800)
w.show()
server = LocalServer(19777, lambda p: w.browser_request.emit(p), lambda p: {"title": "x", "options": []},
                     lambda p: {"ok": True})
server.start()
pump(0.3)


def wait(item, states, t=30):
    end = time.time() + t
    while (item.status not in states or item.id in m._running) and time.time() < end:
        pump(0.1)
    pump(0.3)                                   # after a download: the duplicate check reads the file briefly
    check(item.status in states, f"{item.filename or item.url}: {item.status} {item.error}")


done = m.add(base + "/done.bin")
wait(done, {Status.COMPLETED})
gone = m.add(base + "/gone.bin")
wait(gone, {Status.COMPLETED})
os.remove(gone.path)
paused = m.add(base + "/slow/paused.bin")
while paused.downloaded < 1024 * 1024:
    pump(0.05)
m.pause(paused.id)
wait(paused, {Status.PAUSED})
queued = m.add(base + "/queued.bin", start=False)
m.pause(queued.id)
expired = m.add(base + "/exp.bin", start=False)
expired.status, expired.error = Status.ERROR, f"{EXPIRED}: renew the address"
login = m.add(base + "/login.bin", start=False)
login.status, login.error = Status.ERROR, f"{LOGIN_NEEDED}: enter a user name and password"
broken = m.add(base + "/missing.bin")
wait(broken, {Status.ERROR}, 60)
video = m.add("https://video.example/watch?v=1", kind="video", start=False)
video.status = Status.PAUSED
ftp = m.add("ftp://files.example/f.iso", start=False)
ftp.status = Status.PAUSED
w.refresh()
pump(1.0)
ALL = [done, gone, paused, queued, expired, login, broken, video, ftp]
print(f"downloads in every state: {[i.label for i in ALL]}")


def select(*items):
    from PySide6.QtCore import QItemSelectionModel
    w.table.clearSelection()
    for it in items:
        row = w.model.ids.index(it.id)
        w.table.selectionModel().select(w.model.index(row, 0),
                                        QItemSelectionModel.Select | QItemSelectionModel.Rows)
    pump(0.05)


# 1. shortcuts: none used twice (an ambiguous shortcut does nothing at all in Qt)
keys = {}
for a in w.actions() + [x for menu in w.menubar.findChildren(QMenu) for x in menu.actions()]:
    k = a.shortcut().toString()
    if k:
        keys.setdefault(k, set()).add(a.text().replace("&", ""))
dupes = {k: v for k, v in keys.items() if len(v) > 1}
check(not dupes, f"shortcuts used twice: {dupes}")
print(f"OK {len(keys)} shortcuts, all different")

# 2. every row: its right-click menu, every item in it
ANSWERS["text"] = base + "/renewed.bin"
DIALOGS["RenewDialog"] = lambda d: (setattr(d, "choice", "paste"), "accept")[1]
DIALOGS["LoginDialog"] = lambda d: (d.user.setText("qa") if hasattr(d, "user") else None, "accept")[1]
DIALOGS["MirrorsDialog"] = "accept"
clicked = 0
for it in ALL:
    select(it)
    rect = w.table.visualRect(w.model.index(w.model.ids.index(it.id), 1))
    MENUS.clear()
    w._context_menu(rect.center())
    check(MENUS, f"no menu for {it.label}")
    names = trigger_all(MENUS[-1], skip=("Remove from list", "Delete with file", "Restart from zero"))
    clicked += len(names)
    w.refresh()
    pump(0.1)
print(f"OK right-click menus: {clicked} items clicked across {len(ALL)} downloads in different states")
for it in (paused, queued, video, ftp):                     # the menu resumed some: settle them
    m.pause(it.id)
pump(0.5)

# 3. every toolbar / menu action, with one and with several downloads selected
skip_text = ("Exit", "Check for updates", "Install video tools", "Update yt-dlp")
ran = []
for sel in ([done], [paused, queued], []):
    if sel:
        select(*sel)
    else:
        w.table.clearSelection()
    for menu in w.menubar.findChildren(QMenu):
        if menu.title().replace("&", "") in ("When everything finishes",):
            continue
        for a in menu.actions():
            if a.isSeparator() or a.menu() or not a.isEnabled() or any(t in a.text() for t in skip_text):
                continue
            if a.text() in ("Delete", "Clear finished", "Clear missing"):
                continue                        # later, on purpose
            ANSWERS["multi"] = ""
            a.trigger()
            pump(0.1)
            ran.append(a.text().replace("&", ""))
            for ww in list(w._windows):         # a download window opened (Add URL): close it again
                ww.close()
            if w._dashboard is not None:
                w._dashboard.close()
            pump(0.05)
check("Dashboard" in ran and "Options" in ran and "Add URL" in ran, ran)
w.set_compact(False)
print(f"OK {len(set(ran))} menu actions ({len(ran)} runs)")

# 4. the sidebar filters, search, every column sorted both ways
for name, node in w._tree_items.items():
    w.sidebar.setCurrentItem(node)
    pump(0.05)
w.sidebar.setCurrentItem(w._tree_items["All downloads"])
w.search.setText("paused")
pump(0.2)
check(w.model.ids == [paused.id], f"search: {w.model.ids}")
w.search.clear()
for col in range(w.model.columnCount()):
    for order in (Qt.AscendingOrder, Qt.DescendingOrder):
        w.table.sortByColumn(col, order)
        pump(0.02)
w.table.sortByColumn(6, Qt.DescendingOrder)
print("OK sidebar, search, sorting")

# 5. Options: every page, every field changed, saved, read back
def change_everything(d):
    for widget in [x for kind in (QCheckBox, QSpinBox, QComboBox, QTimeEdit, QLineEdit) for x in d.findChildren(kind)]:
        if widget is getattr(d, "startup_box", None) or not widget.isEnabled():
            continue
        if isinstance(widget, QCheckBox):
            widget.setChecked(not widget.isChecked())
        elif isinstance(widget, QSpinBox):
            widget.setValue(min(widget.maximum(), widget.value() + 1))
        elif isinstance(widget, QComboBox) and widget.count() > 1:
            widget.setCurrentIndex((widget.currentIndex() + 1) % widget.count())
    for i in range(d.nav.count()):
        d.nav.setCurrentRow(i)
        pump(0.03)
    return "accept"


before = asdict(s)
DIALOGS["SettingsDialog"] = change_everything
w.open_settings(0)
pump(0.3)
after_mem = asdict(w.settings)
on_disk = asdict(Settings.load())
changed = sorted(k for k in before if before[k] != after_mem[k])
check(len(changed) >= 20, f"only {changed} changed")
diff = {k: (after_mem[k], on_disk[k]) for k in after_mem if k not in ("proxy_pass", "layout_version") and after_mem[k] != on_disk[k]}
check(not diff, f"saved settings differ from the ones in use: {diff}")
print(f"OK Options: {len(changed)} settings changed, saved and read back the same")
# back to quiet test settings
for k, v in before.items():
    setattr(s, k, v)
s.save()
m.apply_settings(s)
w.apply_theme(s.accent, s.signal, s.bar_colors, s.ui_mode, s.design, s.bar_style, s.icon_style)
pump(0.2)

# 6. every design × light/dark × bar × icon style paints without trouble
n = 0
for design in theme.DESIGNS:
    for mode in ("dark", "light"):
        w.apply_theme(s.accent, s.signal, s.bar_colors, mode, design)
        pump(0.05)
        w.grab()
        n += 1
for bar in hudbar.BAR_STYLES if hasattr(hudbar, "BAR_STYLES") else theme.BAR_STYLES:
    for icon_style in ("line", "thin", "duotone"):
        w.apply_theme(s.accent, s.signal, s.bar_colors, "dark", "studio", bar, icon_style)
        pump(0.03)
        w.grab()
        n += 1
w.apply_theme(s.accent, s.signal, s.bar_colors, "dark", "studio", "", "")
print(f"OK {n} looks painted")

# 7. the tray menu
names = trigger_all(w._tray_menu, skip=("Exit", "Check for updates"))
for ww in list(w._windows):
    ww.close()
print(f"OK tray menu: {names}")

# 8. adding links: paste, several at once, drag and drop, the clipboard watcher
QGuiApplication.clipboard().setText(f"{base}/a1.bin\n{base}/a2.bin")
DIALOGS["BatchDialog"] = "accept"
w.paste_links()
pump(0.4)
check("BatchDialog" in SEEN_DIALOGS, "paste of two links didn't offer the batch dialog")
md = QMimeData()
md.setUrls([QUrl(base + "/dropped.bin")])
w.dropEvent(QDropEvent(QPoint(50, 50).toPointF(), Qt.CopyAction, md, Qt.LeftButton, Qt.NoModifier))
pump(0.3)
check(any(x.url.endswith("/dropped.bin") for x in m.items()) or any(
    ww.url_edit.text().endswith("/dropped.bin") for ww in w._windows), "dropped link went nowhere")
for ww in list(w._windows):
    ww.close()
s.watch_clipboard = True
QGuiApplication.clipboard().setText(base + "/copied.zip")
pump(0.3)
check(any(ww.url_edit.text().endswith("/copied.zip") for ww in w._windows), "copied link not offered")
for ww in list(w._windows):
    ww.close()
s.watch_clipboard = False
print("OK paste, batch, drop, clipboard")

# 9. a download window from start to finish, every button
dw = w.open_download_window(url=base + "/crawl/window.bin")
pump(0.6)
dw.btn_video.click(); pump(0.3); dw.btn_file.click(); pump(0.3)   # mode switch (the video page can't be read)
dw._show_login(True); dw.login_user.setText("u"); dw.login_pass.setText("p")
ANSWERS["dir"] = os.path.join(DL, "picked")
dw._browse(); check(dw.dir_edit.text().endswith("picked"), dw.dir_edit.text())
ANSWERS["save"] = os.path.join(DL, "picked", "chosen.bin")
dw._save_as_setup(); check(dw.name_edit.text() == "chosen.bin", dw.name_edit.text())
dw.open_box.setChecked(True); dw.open_box.setChecked(False)
dw._mirrors()
dw._start(True)
pump(0.5)
item = m.get(dw.item_id)
dw._connections_changed(3); pump(0.3)
check(item.connections == 3, item.connections)
dw._copy_address(); check(QGuiApplication.clipboard().text() == item.url, "address not copied")
dw._toggle_pause(); pump(0.8); check(item.status == Status.PAUSED, item.status)
dw._toggle_pause(); pump(0.3)
wait(item, {Status.COMPLETED}, 60)
pump(0.5)
check(item.path == os.path.join(DL, "picked", "chosen.bin") and os.path.getsize(item.path) == len(DATA), item.path)
dw._open_folder(); dw._open_with()
ANSWERS["save"] = os.path.join(DL, "renamed.bin")
dw._save_as(); pump(0.2)
check(item.path == os.path.join(DL, "renamed.bin") and os.path.exists(item.path), item.path)
dw._open_file()
check(("open", (item.path,)) in CALLS, "Open didn't open the file")
lw = w.open_download_window(url=base + "/crawl/later.bin"); pump(0.6); lw._start(False); pump(0.6)
later = next(x for x in m.items() if x.url.endswith("/later.bin"))
check(later.status == Status.PAUSED and not later.pending, later.status)
cw = w.open_download_window(url=base + "/crawl/cancel.bin"); pump(0.8)
cid = cw.item_id
cw.close(); pump(0.8)
check(m.get(cid) is None, "closing a window without Start left its download behind")
ew = w.open_download_window(url=base + "/slow/esc.bin"); pump(0.4)
QTest.keyClick(ew, Qt.Key_Escape); pump(0.3)
check(ew not in w._windows, "Esc didn't close the window")
print("OK download window: every button")

# 10. renew, login, mirrors, missing file, from the list
w.renew_address(expired.id); pump(0.2)
check(expired.url.endswith("/renewed.bin"), expired.url)
w.login_for(login.id); w.mirrors_for(paused.id)
w._open_item(w.model.index(w.model.ids.index(gone.id), 1)); pump(0.2)
check(w.banner.isVisible() and "isn't in" in w.banner.text.text(), w.banner.text.text())
w.banner.hide()
print("OK renew, login, mirrors, missing file")

# 11. the local server: what the extension talks to
def post(path, payload, origin="chrome-extension://abc"):
    req = urllib.request.Request(f"http://127.0.0.1:19777{path}", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **({"Origin": origin} if origin else {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


with urllib.request.urlopen("http://127.0.0.1:19777/ping", timeout=5) as r:
    check(json.loads(r.read())["app"] == "YDM", "ping")
check(post("/add", {"url": base + "/srv.bin"})[0] == 200, "add from the extension")
check(post("/add", {"url": base + "/srv.bin"}, origin="https://evil.example")[0] == 403, "a web page could add")
check(post("/add", {"url": base + "/srv.bin"}, origin="null")[0] == 403, "a page that hides its origin could add")
check(post("/add", {"url": base + "/cli.bin"}, origin=None)[0] == 200, "a local program (no Origin) was refused")
check(post("/probe", {"url": base + "/x"})[0] == 200 and post("/info", {"url": base})[0] == 200, "probe/info")
check(post("/nothing", {})[0] == 404, "unknown path")
req = urllib.request.Request("http://127.0.0.1:19777/add", data=b"{not json", method="POST",
                             headers={"Origin": "chrome-extension://abc"})
try:
    urllib.request.urlopen(req, timeout=5)
    bad = 200
except urllib.error.HTTPError as e:
    bad = e.code
check(bad == 400, f"broken JSON answered {bad}")
pump(0.5)
print("OK local server: ping, add, probe, info; web pages and broken requests refused")

# 12. the dashboard, every period, clear history
dash = w.open_dashboard(); pump(0.3)
for b in dash._span_buttons:
    b.click(); pump(0.05)
dash.chart.mouseMoveEvent  # hover handlers exist
dash._clear(); pump(0.2)
check(m.stats.total() == 0, "history not cleared")
dash.close(); pump(0.2)
print("OK dashboard")

# 13. queue, stop all, delete, clear finished, clear missing
w.start_queue(); w.stop_queue(); w.toggle_queue(); w.toggle_queue(); m.pause_all(); pump(0.3)
select(queued); w.delete_selected(False); pump(0.5)
check(m.get(queued.id) is None, "Delete didn't remove it")
select(done); w.delete_selected(True); pump(0.5)
check(m.get(done.id) is None and not os.path.exists(done.path), "Delete with file left the file")
w.clear_missing(); pump(0.3)
check(m.get(gone.id) is None, "Clear missing kept a missing file")
w.clear_finished(); pump(0.3)
check(not any(x.status == Status.COMPLETED for x in m.visible()), "Clear finished kept a finished download")
print("OK queue, stop all, delete (with and without file), clear finished, clear missing")

# 14. "when everything finishes": asks first, and a No keeps the PC on
w.when_done = "shutdown"
w._all_done(); pump(0.2)
check("CountdownDialog" in SEEN_DIALOGS and not [c for c in CALLS if c[0] == "program"], "shut down without asking")
w.when_done = "nothing"
print("OK when everything finishes: asks, and No means no")

# 15. closing: to the tray, then quit
w.close(); pump(0.2)
check(not w.isVisible() and w.tray.isVisible() or not w.tray.isVisible(), "close didn't go to the tray")
server.stop()
w.quit()
pump(0.3)

real = [e for e in ERRORS if "ConnectionAbortedError" not in e and "ConnectionResetError" not in e]
if real:
    print(f"\n{len(real)} ERROR(S) inside the app:")
    for e in real:
        print(e)
    raise SystemExit(1)
print(f"\nQA OK: {CHECKS[0]} checks, dialogs seen: {sorted(set(SEEN_DIALOGS))}, "
      f"recorded instead of done: {sorted({c[0] for c in CALLS})}")
