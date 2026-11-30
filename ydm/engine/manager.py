"""Download manager: owns all items, the queue, the scheduler and persistence.

It is GUI-agnostic (plain threads). The GUI polls `items()` and calls the
public methods; listeners get ("completed"|"error", item) callbacks.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from .. import vault
from ..config import Settings, app_data_dir, category_for
from ..utils import same_content
from . import auth, net
from .ftp_downloader import FtpDownloader
from .http_downloader import HttpDownloader
from .item import DownloadItem, Status
from .limiter import RateLimiter
from .netwatch import NetState, NetWatch
from .stats import Stats
from .video_downloader import VideoDownloader

SCHEMES = ("http://", "https://", "ftp://", "ftps://")


def _same_name(ours: str, theirs: str) -> bool:
    """'setup (2).exe' (renamed to avoid a clash) is the same file as 'setup.exe'."""
    import re
    strip = lambda n: re.sub(r" \(\d+\)(?=\.[^.]*$|$)", "", n).lower()
    return strip(ours) == strip(theirs)


CRASH_ROLLBACK = 1024 * 1024     # after a crash, re-fetch the last 1 MB of every piece (may not have hit the disk)


class DownloadManager:
    def __init__(self, settings: Settings, store_path: Path | None = None):
        self.settings = settings
        self.store_path = store_path or (app_data_dir() / "downloads.json")
        self.limiter = RateLimiter(settings.speed_limit_kbps * 1024)
        self._items: dict[str, DownloadItem] = {}
        self._running: dict[str, tuple[object, threading.Thread]] = {}
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str, DownloadItem], None]] = []
        self._speed_state: dict[str, tuple[int, float]] = {}
        self._speed_lock = threading.Lock()      # the ticker and a finishing download both settle bytes
        self._dirty = False
        self._closing = False
        self.queue_running = not settings.scheduler_enabled
        self._sched_was_inside: bool | None = None
        self.renew_wait: str | None = None     # item waiting for a fresh link from the browser
        self.stats = Stats(self.store_path.parent / "stats.json")
        self.offline = False                   # the network is down: the queue waits
        self._net_held: set[str] = set()        # stopped because the network dropped or changed: they go on
        self.net = NetWatch(self._net_changed)
        self._apply_proxy()
        self._load()
        self.stats.backfill(self._items.values())
        if settings.watch_network:
            self.net.start()
        self._ticker = threading.Thread(target=self._tick_loop, daemon=True)
        self._ticker.start()
        # its own thread: a file on a network drive that's gone can take seconds to answer
        threading.Thread(target=self._files_loop, daemon=True).start()

    # ------------------------------------------------------------- queries
    def items(self) -> list[DownloadItem]:
        with self._lock:
            return list(self._items.values())

    def get(self, item_id: str) -> DownloadItem | None:
        return self._items.get(item_id)

    def visible(self) -> list[DownloadItem]:
        return [i for i in self.items() if not i.pending]

    def total_speed(self) -> float:
        return sum(i.speed for i in self.items() if i.status in Status.ACTIVE)

    @property
    def network(self) -> NetState:
        return self.net.state

    def same_url(self, url: str, exclude: str = "") -> DownloadItem | None:
        """The newest other download of this address (finished or not), if there is one."""
        key = url.strip().split("#", 1)[0]
        found = [i for i in self.items() if i.id != exclude and not i.pending and i.url.split("#", 1)[0] == key]
        return max(found, key=lambda i: i.added, default=None)

    def add_listener(self, fn: Callable[[str, DownloadItem], None]) -> None:
        self._listeners.append(fn)

    # ------------------------------------------------------------ commands
    def add(self, url: str, *, kind: str = "file", filename: str = "", save_dir: str = "",
            headers: dict | None = None, start: bool = True, video_format: str = "",
            connections: int | None = None, title: str = "", pending: bool = False,
            convert: str = "") -> DownloadItem:
        """pending=True keeps it out of the list until confirm(); with start=True it downloads meanwhile."""
        item = DownloadItem(url=url.strip(), kind=kind, filename=filename, save_dir=save_dir,
                            headers=headers or {}, video_format=video_format, title=title,
                            connections=connections or self.settings.connections,
                            auto_connections=self.settings.auto_connections and not connections,
                            pending=pending, convert=convert)
        if filename:
            item.category = "Video" if kind == "video" else category_for(filename)
        elif kind == "video":
            item.category = "Video"
        with self._lock:
            self._items[item.id] = item
            self._dirty = True
        if start:
            self.start(item.id)
        elif pending:
            item.status = Status.PAUSED       # waits for Start (the queue leaves pending items alone too)
        return item

    def peek(self, item_id: str) -> None:
        """For a download that waits for Start: its name and size, from the server, without downloading it."""
        item = self._items.get(item_id)
        if not item or item.kind != "file" or not item.url.lower().startswith(("http://", "https://")):
            return

        def run():
            from . import linkcheck
            found = linkcheck.peek(item.url, item.headers)
            if found and item.id in self._items and item.id not in self._running and not item.segments:
                name, size = found
                if name and not item.filename:
                    item.filename = name
                    item.category = category_for(name)
                if size > 0:
                    item.total = size
        threading.Thread(target=run, daemon=True).start()

    def add_gallery(self, post, save_dir: str = "", start: bool = True) -> list[DownloadItem]:
        """Every photo/video of a post (engine.gallery.Post) as its own download, in the queue.
        Files that need yt-dlp (HLS videos) go in as video items."""
        items = []
        for f in post.files:
            if f.kind == "video":
                item = self.add(f.url, kind="video", save_dir=save_dir, headers=f.headers, start=False,
                                title=post.title)
            else:
                item = self.add(f.url, filename=f.filename, save_dir=save_dir, headers=f.headers, start=False)
            self.queue(item.id)
            items.append(item)
        if start and items:
            self.start_queue()
        return items

    def start(self, item_id: str) -> None:
        with self._lock:
            item = self._items.get(item_id)
            if not item or item_id in self._running or item.status == Status.COMPLETED:
                return
            item.error = ""
            item.status = Status.CONNECTING
            if item.kind == "video":
                cls = VideoDownloader
            elif item.url.lower().startswith(("ftp://", "ftps://")):
                cls = FtpDownloader
            else:
                cls = HttpDownloader
            dl = cls(item, self.limiter, self.resolve_dir)
            t = threading.Thread(target=self._run, args=(item, dl), daemon=True)
            self._running[item_id] = (dl, t)
            self._speed_state[item_id] = (item.downloaded, time.monotonic())
        t.start()

    def confirm(self, item_id: str, *, filename: str = "", save_dir: str = "",
                connections: int | None = None, start: bool = True) -> None:
        """The user accepted a pre-started download. Name/folder apply when it finishes,
        so nothing already downloaded is thrown away."""
        item = self._items.get(item_id)
        if not item:
            return
        item.pending = False
        fresh = item_id not in self._running and not item.segments and not item.downloaded \
            and item.status != Status.COMPLETED                # nothing fetched yet: no file to move later
        if fresh:
            if filename:
                item.filename = filename
                item.category = "Video" if item.kind == "video" else category_for(filename)
            if save_dir:
                item.save_dir = save_dir
        else:
            if filename and filename != item.filename:
                item.dest_name = filename
            if save_dir and save_dir != item.save_dir:
                item.dest_dir = save_dir
        self._dirty = True
        if item.status == Status.COMPLETED and (item.dest_name or item.dest_dir):
            self._move_finished(item)          # it finished while the window was still open
            return
        if connections and connections != item.connections:
            self.set_connections(item_id, connections)
        if not start:
            threading.Thread(target=self._park, args=(item_id,), daemon=True).start()
        elif item.status not in Status.ACTIVE and item.status != Status.COMPLETED:
            self.start(item_id)

    def rename(self, item_id: str, filename: str = "", save_dir: str = "") -> None:
        """Save as: a new name and/or folder. Finished files move now; running ones when they finish."""
        item = self._items.get(item_id)
        if not item:
            return
        if filename and filename != item.filename:
            item.dest_name = filename
        if save_dir and os.path.normcase(os.path.abspath(save_dir)) != os.path.normcase(os.path.abspath(item.save_dir or ".")):
            item.dest_dir = save_dir
        if item.status == Status.COMPLETED and (item.dest_name or item.dest_dir):
            self._move_finished(item)
        self._dirty = True

    def later(self, item_id: str) -> None:
        """Download later: stop now, keep it in the list (Resume or Start queue continues it)."""
        item = self._items.get(item_id)
        if item:
            item.pending = False
            self._dirty = True
            threading.Thread(target=self._park, args=(item_id,), daemon=True).start()

    def discard(self, item_id: str) -> None:
        """Cancel a pre-started download: stop it and delete what it fetched (non-blocking)."""
        threading.Thread(target=self.remove, args=(item_id,), kwargs={"delete_file": True}, daemon=True).start()

    @staticmethod
    def _move_finished(item: DownloadItem) -> None:
        import shutil
        from ..utils import unique_path
        target = Path(item.dest_dir or item.save_dir) / (item.dest_name or item.filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and os.path.normcase(str(target)) != os.path.normcase(item.path):
            if item.on_exists == "replace" and target.is_file():
                try:
                    os.remove(target)
                except OSError:
                    target = unique_path(target)
            else:
                target = unique_path(target)
        try:
            shutil.move(item.path, target)
            item.save_dir, item.filename = str(target.parent), target.name
        except OSError:
            pass
        item.dest_dir = item.dest_name = ""

    def _park(self, item_id: str) -> None:
        self.pause(item_id)
        self._wait_stopped(item_id)
        item = self._items.get(item_id)
        if item and item.status not in (Status.COMPLETED, Status.ERROR):
            item.status = Status.PAUSED        # a queued item would start again at once
            self._dirty = True

    def set_connections(self, item_id: str, n: int) -> None:
        """Change a download's connection count; a running one adjusts on the fly."""
        item = self._items.get(item_id)
        if not item:
            return
        item.connections = max(1, min(64, int(n)))
        item.auto_connections = False
        entry = self._running.get(item_id)
        if entry and hasattr(entry[0], "set_connections"):
            entry[0].set_connections(item.connections)
        self._dirty = True

    def add_mirrors(self, item_id: str, urls: list[str]) -> None:
        """Other addresses of the same file. A running download checks them and uses them at once."""
        item = self._items.get(item_id)
        if not item:
            return
        entry = self._running.get(item_id)
        if entry and hasattr(entry[0], "add_mirrors"):
            entry[0].add_mirrors(urls)
        else:
            known = set(item.mirrors) | {item.url}
            new = [u for u in dict.fromkeys(urls) if u.lower().startswith(("http://", "https://")) and u not in known]
            item.mirrors = (list(item.mirrors) + new)[:8]
        self._dirty = True

    def set_auto_connections(self, item_id: str) -> None:
        """Hand the connection count back to YDM; it takes effect from the next start/resume."""
        item = self._items.get(item_id)
        if item:
            item.auto_connections = True
            self._dirty = True

    def set_login(self, item_id: str, user: str, password: str, remember: bool = False) -> None:
        """Login for one download (Basic / Digest / NTLM / FTP). Restarts it if it was waiting for one."""
        item = self._items.get(item_id)
        if not item:
            return
        item.auth_user, item.auth_pass = user, vault.protect(password)
        if remember and user:
            from urllib.parse import urlsplit
            auth.LOGINS.save(urlsplit(item.url).hostname or "", user, password)
        self._dirty = True
        if item.status == Status.ERROR:
            self.start(item_id)

    def set_on_exists(self, item_id: str, mode: str) -> None:
        """A file with this download's name is there: "" keeps both (a new name), "replace" overwrites it."""
        item = self._items.get(item_id)
        if not item:
            return
        item.on_exists = mode
        if mode == "replace" and item.name_taken and not item.dest_name:
            item.dest_name = item.name_taken      # back to the name it should have had
        self._dirty = True

    def resolve_duplicate(self, item_id: str, choice: str) -> None:
        """A finished download is the same file as one already there. keep: both stay; skip: this new copy
        goes and its entry stands for the file you had (an older entry for that file leaves the list);
        replace: the old file goes (and its entry)."""
        item = self._items.get(item_id)
        if not item or not item.duplicate_of:
            return
        other, item.duplicate_of = item.duplicate_of, ""
        self._dirty = True
        same = lambda o: o.id != item.id and o.path and os.path.normcase(o.path) == os.path.normcase(other)
        if choice == "skip":
            try:
                os.remove(item.path)
            except OSError:
                pass
            item.save_dir, item.filename = os.path.split(other)
            item.note = f"You already had this file: {item.filename}"
        elif choice == "replace":
            try:
                os.remove(other)
            except OSError:
                pass
            item.note = f"Same file as {os.path.basename(other)}: the old copy was deleted"
        else:
            return
        with self._lock:
            for o in list(self._items.values()):
                if same(o):
                    self._items.pop(o.id, None)

    def _check_duplicate(self, item: DownloadItem) -> None:
        """The same bytes under another name: a finished download from the list, or a file in the same folder."""
        action = self.settings.existing_action
        if action == "keep" or not item.path or not os.path.isfile(item.path):
            return
        other = self._same_content(item)
        if not other:
            return
        item.duplicate_of = other
        self._dirty = True
        if action in ("skip", "replace"):
            self.resolve_duplicate(item.id, action)
        self._emit("duplicate", item)

    def _same_content(self, item: DownloadItem) -> str:
        try:
            size = os.path.getsize(item.path)
        except OSError:
            return ""
        if size < 1024:
            return ""                             # tiny files are alike by chance; not worth asking about
        me = os.path.normcase(os.path.abspath(item.path))
        seen, cands = {me}, []

        def add(p: str):
            key = os.path.normcase(os.path.abspath(p))
            if key not in seen:
                seen.add(key)
                cands.append(p)
        for o in self.items():
            if o.id != item.id and o.status == Status.COMPLETED and o.path:
                try:
                    if os.path.getsize(o.path) == size:
                        add(o.path)
                except OSError:
                    pass
        try:
            with os.scandir(item.save_dir) as it:
                for n, e in enumerate(it):
                    if n > 5000:
                        break
                    if e.is_file() and not e.name.endswith((".ydm", ".part")) and e.stat().st_size == size:
                        add(e.path)
        except OSError:
            pass
        return next((c for c in cands if same_content(item.path, c)), "")

    def queue(self, item_id: str) -> None:
        item = self._items.get(item_id)
        if item and item_id not in self._running and item.status != Status.COMPLETED:
            item.status = Status.QUEUED
            self._dirty = True

    def pause(self, item_id: str) -> None:
        with self._lock:
            entry = self._running.get(item_id)
            item = self._items.get(item_id)
        if entry:
            entry[0].stop()
        elif item and item.status == Status.QUEUED:
            item.status = Status.PAUSED
            self._dirty = True

    def restart(self, item_id: str) -> None:
        item = self._items.get(item_id)
        if not item:
            return
        self.pause(item_id)
        self._wait_stopped(item_id)
        for p in self._partial_files(item):
            try:
                os.remove(p)
            except OSError:
                pass
        item.segments, item.parts, item.total, item.downloaded = [], [], -1, 0
        item.status, item.missing = Status.PAUSED, False
        self.start(item_id)

    def remove(self, item_id: str, delete_file: bool = False) -> None:
        self.pause(item_id)
        self._wait_stopped(item_id)
        with self._lock:
            item = self._items.pop(item_id, None)
            self._dirty = True
        if item:
            for p in self._partial_files(item) + ([item.path] if delete_file and item.path else []):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass

    def refresh_url(self, item_id: str, url: str, headers: dict | None = None, start: bool = True) -> None:
        """Swap in a fresh link (expired or changed) and keep the progress made so far.
        The engine checks the new link serves a file of the same size before writing anything."""
        item = self._items.get(item_id)
        if not item or not url.lower().startswith(SCHEMES):
            return
        if self.renew_wait == item_id:
            self.renew_wait = None
        was_running = item_id in self._running
        self.pause(item_id)
        self._wait_stopped(item_id)
        item.url = url.strip()
        if headers:
            item.headers = {**item.headers, **{k: v for k, v in headers.items() if v}}
        item.error = ""
        item.retries = 0
        self._dirty = True
        if start and (was_running or item.status in (Status.ERROR, Status.PAUSED, Status.QUEUED)):
            self.start(item_id)

    def find_renewal(self, filename: str, size: int) -> DownloadItem | None:
        """A link just arrived from the browser: is it the fresh address of a download whose
        link expired? The one the user is renewing wins; otherwise an unfinished file
        download with the same name and the same size."""
        if self.renew_wait:
            item = self._items.get(self.renew_wait)
            if item and item.status != Status.COMPLETED:
                return item
            self.renew_wait = None
        if size <= 0:
            return None
        same_size = [i for i in self.visible()
                     if i.kind == "file" and i.status in (Status.ERROR, Status.PAUSED)
                     and i.total == size and i.downloaded > 0]
        if filename:
            named = [i for i in same_size if _same_name(i.dest_name or i.filename, filename)]
            # an expired one first, then the most recent
            return max(named, key=lambda i: (i.expired, i.added), default=None)
        # the browser often can't tell the name yet; the exact byte count of one expired download is enough
        expired = [i for i in same_size if i.expired]
        return expired[0] if len(expired) == 1 else None

    def mark_seen(self, item_id: str) -> None:
        item = self._items.get(item_id)
        if item and not item.seen:
            item.seen = True
            self._dirty = True

    @staticmethod
    def _partial_files(item: DownloadItem) -> list[str]:
        files = [item.part_path] if item.part_path else []
        for part in item.parts:              # video streams downloaded separately
            if item.save_dir and part.get("filename"):
                files.append(os.path.join(item.save_dir, part["filename"]) + ".ydm")
        return files

    def start_queue(self) -> None:
        self.queue_running = True

    def stop_queue(self) -> None:
        self.queue_running = False

    def pause_all(self) -> None:
        for item in self.items():
            self.pause(item.id)

    def resume_all(self) -> None:
        for item in self.items():
            if item.status in (Status.PAUSED, Status.ERROR) and not item.pending:
                self.queue(item.id)
        self.queue_running = True

    def apply_settings(self, settings: Settings) -> None:
        self.settings = settings
        self.limiter.set_rate(settings.speed_limit_kbps * 1024)
        self._sched_was_inside = None
        self._apply_proxy()
        if settings.watch_network and not self.net.running:
            self.net.start()
        elif not settings.watch_network and self.net.running:
            self.net.stop()
            self._back_online()

    # ------------------------------------------------------------- network
    def _net_changed(self, kind: str, old: NetState, new: NetState) -> None:
        """The network dropped, came back, or is another one now. Dropped: stop what's running and wait.
        Back: carry on. Another network: the old connections are dead, so reconnect right away instead of
        waiting for them to time out (downloads continue where they were)."""
        if kind == "offline":
            self.stats.event("offline", "The network is gone", old.name, old.address)
            self.offline = True
            self._hold_running("Waiting for the network")
            for item in self.items():
                if item.status == Status.QUEUED and not item.pending:
                    item.note = "Waiting for the network"
        elif kind == "online":
            self.stats.event("online", "Back online", new.name, new.address)
            self._back_online()
        else:
            what = f"{old.label} → {new.label}"
            self.stats.event("changed", what, new.name, new.address)
            self._hold_running("Network changed: reconnecting")
            self._back_online(keep_note=True)
        self._emit("network", None)

    def _hold_running(self, note: str) -> None:
        for item_id in list(self._running):
            item = self._items.get(item_id)
            if not item:
                continue
            item.note = note
            self._net_held.add(item_id)
            self.pause(item_id)
        for item_id in list(self._net_held):
            threading.Thread(target=self._requeue_held, args=(item_id,), daemon=True).start()

    def _requeue_held(self, item_id: str) -> None:
        """Once a held download has stopped: back in the queue (it waits while offline), or, if its window is
        still open (pending), started again as soon as the network is there."""
        self._wait_stopped(item_id)
        item = self._items.get(item_id)
        if not item or item_id not in self._net_held:
            return
        if item.status in (Status.PAUSED, Status.ERROR):
            item.error = ""
            if not item.pending:
                item.status = Status.QUEUED
                self._net_held.discard(item_id)
            elif not self.offline:
                self._net_held.discard(item_id)
                self.start(item_id)
        else:
            self._net_held.discard(item_id)       # it finished meanwhile

    def _back_online(self, keep_note: bool = False) -> None:
        self.offline = False
        for item_id in list(self._net_held):
            item = self._items.get(item_id)
            if item is None:
                self._net_held.discard(item_id)
            elif item_id not in self._running and item.pending and item.status == Status.PAUSED:
                self._net_held.discard(item_id)
                self.start(item_id)               # its window is open; the queue leaves pending ones alone
            elif item_id not in self._running and item.status == Status.QUEUED:
                self._net_held.discard(item_id)   # the queue takes it from here
        if not keep_note:
            for item in self.items():
                if item.note == "Waiting for the network":
                    item.note = ""

    def _transient(self, item: DownloadItem) -> bool:
        return any(t in item.error for t in self._TRANSIENT)

    def _apply_proxy(self) -> None:
        s = self.settings
        net.configure_proxy(s.proxy_mode, s.proxy_host, s.proxy_port, s.proxy_user, vault.reveal(s.proxy_pass))

    def resolve_dir(self, item: DownloadItem) -> str:
        if self.settings.remember_dir:
            return self.settings.remember_dir
        base = Path(self.settings.download_dir)
        if self.settings.use_category_folders:
            base = base / (item.category or "Other")
        return str(base)

    def shutdown(self, resume_later: bool = False) -> None:
        """Stop everything and save. resume_later=True (app update) queues the
        downloads that were running so they continue after the restart."""
        self._closing = True
        self.net.stop()
        running = list(self._running)
        for item_id, (dl, _t) in list(self._running.items()):
            dl.stop()
        for item_id in running:
            self._wait_stopped(item_id, timeout=5)
        if resume_later:
            for item_id in running:
                item = self._items.get(item_id)
                if item and item.status in (Status.PAUSED, *Status.ACTIVE):
                    item.status = Status.QUEUED
        self.save()
        self.stats.save(force=True)

    # ------------------------------------------------------------ internals
    def _wait_stopped(self, item_id: str, timeout: float = 10) -> None:
        entry = self._running.get(item_id)
        if entry:
            entry[1].join(timeout)

    def _run(self, item: DownloadItem, dl) -> None:
        try:
            dl.run()
        finally:
            self._settle(item)
            with self._lock:
                self._running.pop(item.id, None)
                self._dirty = True
        if item.status == Status.COMPLETED:
            item.seen = False
            item.retries = 0
            item.note = ""
            if item.dest_name or item.dest_dir:       # "Save as" while a video was still downloading
                self._move_finished(item)
            self.stats.record(item)
            try:
                self._check_duplicate(item)
            except Exception:  # noqa: BLE001 - a failed check must not lose the download
                pass
            if item.pending:
                self.save()
                return                        # finished before the user confirmed; the window reports it
        elif item.status == Status.ERROR and self.offline and self._transient(item):
            item.status, item.error = Status.QUEUED, ""   # the network dropped under it: go on when it's back
            item.note = "Waiting for the network"
            self.save()
            return
        elif item.status == Status.ERROR and not self._closing and self._worth_retrying(item):
            item.retries += 1                 # network hiccup: try again in 10 s, 20 s, 30 s
            timer = threading.Timer(10 * item.retries, self._retry, args=(item.id,))
            timer.daemon = True
            timer.start()
            self.save()
            return
        self.save()
        if item.status in (Status.COMPLETED, Status.ERROR):
            self._emit(item.status.lower(), item)

    _TRANSIENT = ("Could not connect", "timed out", "Connection", "Server is busy", "HTTP 5", "HTTP 429")

    def _worth_retrying(self, item: DownloadItem) -> bool:
        if item.kind == "video" and item.expired:
            return item.retries < 2            # a video re-reads its page, which gives fresh links
        return item.retries < 3 and any(t in item.error for t in self._TRANSIENT)

    def _retry(self, item_id: str) -> None:
        item = self._items.get(item_id)
        if item and item.status == Status.ERROR and not self._closing:
            item.status = Status.QUEUED

    def _emit(self, event: str, item: DownloadItem | None) -> None:
        for fn in self._listeners:
            try:
                fn(event, item)
            except Exception:  # noqa: BLE001
                pass

    def check_files(self) -> list[DownloadItem]:
        """Finished downloads whose file was deleted or moved since. Returns the newly missing ones."""
        gone = []
        for item in self.items():
            if item.status != Status.COMPLETED or not item.path:
                item.missing = False
                continue
            was, item.missing = item.missing, not os.path.exists(item.path)
            if item.missing and not was:
                gone.append(item)
        return gone

    def _files_loop(self) -> None:
        while not self._closing:
            self.check_files()
            time.sleep(4)

    def _tick_loop(self) -> None:
        last_save = last_stats = time.monotonic()
        was_busy = False
        while not self._closing:
            time.sleep(0.5)
            self._update_speeds()
            self._scheduler_tick()
            self._fill_slots()
            busy = bool(self._running) or any(i.status == Status.QUEUED for i in self.items())
            if was_busy and not busy:
                self._emit("all_done", None)      # drives "when finished: sleep / shut down"
            was_busy = busy
            now = time.monotonic()
            if self._running and now - last_save > 3 or self._dirty:
                self.save()
                last_save = now
            if now - last_stats > 15:
                self.stats.save()
                last_stats = now

    def _settle(self, item: DownloadItem) -> None:
        """A download stopped (finished, paused, failed): count what came in since the last tick."""
        now = time.monotonic()
        with self._speed_lock:
            prev = self._speed_state.pop(item.id, None)
        if prev is None:
            return
        got, dt = item.downloaded - prev[0], now - prev[1]
        if got > 0:
            self.stats.add_bytes(got)
            item.active_seconds += max(0.0, dt)
            if dt >= 0.05:                         # a download quicker than a tick still has a top speed
                item.peak_speed = max(item.peak_speed, got / dt)

    def _update_speeds(self) -> None:
        now = time.monotonic()
        came = 0
        for item_id in list(self._running):
            item = self._items.get(item_id)
            if not item:
                continue
            with self._speed_lock:
                if item_id not in self._speed_state:
                    continue                      # it just stopped: _settle counted it
                prev_bytes, prev_t = self._speed_state[item_id]
                dt = now - prev_t
                if dt <= 0:
                    continue
                got = item.downloaded - prev_bytes
                self._speed_state[item_id] = (item.downloaded, now)
            inst = max(0.0, got / dt)
            item.speed = inst if item.speed == 0 else item.speed * 0.7 + inst * 0.3
            if got > 0:
                came += got
            if item.status == Status.DOWNLOADING:
                item.active_seconds += dt
                if item.speed > item.peak_speed:
                    item.peak_speed = item.speed
                if item.note and got > 0 and item.note != "Waiting for the network":
                    item.note = ""                # reconnected and moving again
            elif item.note == "Waiting for the network" and got > 0:
                item.note = ""
            if item.total > 0 and item.speed > 1:
                item.eta = (item.total - item.downloaded) / item.speed
            else:
                item.eta = -1
        self.stats.add_bytes(came)
        if came:
            self.stats.note_speed(sum(self._items[i].speed for i in list(self._running) if i in self._items))

    def _fill_slots(self) -> None:
        if not self.queue_running or self.offline:
            return
        with self._lock:
            free = self.settings.max_active - len(self._running)
            if free <= 0:
                return
            queued = sorted((i for i in self._items.values()
                             if i.status == Status.QUEUED and i.id not in self._running and not i.pending),
                            key=lambda i: i.added)
        for item in queued[:free]:
            self.start(item.id)

    def _scheduler_tick(self) -> None:
        s = self.settings
        if not s.scheduler_enabled:
            return
        inside = self._in_window(datetime.now())
        if inside == self._sched_was_inside:
            return
        self._sched_was_inside = inside
        if inside:
            for item in self.items():           # wake paused/unfinished items
                if item.status in (Status.PAUSED, Status.ERROR) and not item.pending:
                    item.status = Status.QUEUED
            self.queue_running = True
        else:
            self.queue_running = False
            for item_id in list(self._running):
                item = self._items.get(item_id)
                self.pause(item_id)
                if item:
                    threading.Thread(target=self._requeue_after_stop, args=(item,), daemon=True).start()

    def _requeue_after_stop(self, item: DownloadItem) -> None:
        self._wait_stopped(item.id)
        if item.status == Status.PAUSED:
            item.status = Status.QUEUED     # continues in the next window

    def _in_window(self, now: datetime) -> bool:
        s = self.settings
        try:
            start = datetime.strptime(s.scheduler_start, "%H:%M").time()
            stop = datetime.strptime(s.scheduler_stop, "%H:%M").time()
        except ValueError:
            return True
        t = now.time()
        if start <= stop:
            return now.weekday() in s.scheduler_days and start <= t < stop
        # window crosses midnight (e.g. 23:00 -> 07:00): belongs to the start day
        if t >= start:
            return now.weekday() in s.scheduler_days
        return t < stop and (now.weekday() - 1) % 7 in s.scheduler_days

    # ---------------------------------------------------------- persistence
    def _load(self) -> None:
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for d in data.get("items", []):
            try:
                item = DownloadItem.from_dict(d)
            except TypeError:
                continue
            if item.pending:                     # closed before the user confirmed it
                for p in self._partial_files(item):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                continue
            if item.status in Status.ACTIVE:
                # still "downloading" on disk means YDM didn't shut down cleanly (crash, power cut):
                # re-fetch the last bit of each piece, which may never have reached the disk, and carry on
                for seg in item.segments:
                    seg.done = max(0, seg.done - CRASH_ROLLBACK)
                for part in item.parts:
                    for seg in part.get("segments", []):
                        seg["done"] = max(0, seg.get("done", 0) - CRASH_ROLLBACK)
                item.downloaded = sum(seg.done for seg in item.segments) if item.segments else item.downloaded
                item.status = Status.QUEUED
            self._items[item.id] = item

    def save(self) -> None:
        with self._lock:
            payload = {"version": 1, "items": [i.to_dict() for i in self._items.values()]}
            # serialise segments under the item lock-free snapshot; small race is harmless
            self._dirty = False
        tmp = self.store_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, self.store_path)
        except OSError:
            pass
