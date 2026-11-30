import hashlib, os, sys, threading, time, tempfile, re
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ydm.config import Settings
from ydm.engine import DownloadManager, Status

DATA = os.urandom(24 * 1024 * 1024 + 12345)
OTHER = os.urandom(len(DATA))
SHA = hashlib.sha256(DATA).hexdigest()

ACTIVE = [0]; ACTIVE_LOCK = threading.Lock(); MAX_SEEN = [0]; LIMIT3 = [0]
GROUPS, GMAX, GBYTES, DEAD = {}, {}, {}, [False]       # mirror tests
TOOL_FILES = {}                                        # tools install test

VALID = ["A"]          # /exp/<token>: only the current token works (an expiring link)


def _digest_ok(header, method, path):
    import hashlib as h
    f = dict(re.findall(r'(\w+)="?([^",]+)"?', header))
    md5 = lambda x: h.md5(x.encode()).hexdigest()
    ha1, ha2 = md5(f"u:ydm:p"), md5(f"{method}:{f.get('uri')}")
    want = md5(f"{ha1}:{f.get('nonce')}:{f.get('nc')}:{f.get('cnonce')}:{f.get('qop')}:{ha2}")
    return f.get("username") == "u" and f.get("response") == want


BIG = bytes(200 * 1024 * 1024)        # only the auto-connection tests (never finished)


class _Bucket:
    def __init__(self, rate):
        self.rate, self.t, self.lock = rate, time.monotonic(), threading.Lock()
    def take(self, n):
        with self.lock:
            self.t = max(self.t, time.monotonic()) + n / self.rate
            wait = self.t - time.monotonic()
        if wait > 0:
            time.sleep(wait)


TOTAL_BUCKET = _Bucket(3 * 1024 * 1024)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def _refuse(self, code, extra=()):
        self.send_response(code)
        for k, v in extra:
            self.send_header(k, v)
        self.send_header("Content-Length", "0"); self.end_headers()
    def do_GET(self):
        if self.path.startswith("/tool/"):       # tools install test: a program file
            body = TOOL_FILES.get(self.path.rsplit("/", 1)[-1], b"")
            self.send_response(200 if body else 404); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        if "/exp/" in self.path and self.path.rsplit("/", 1)[-1] != VALID[0]:
            return self._refuse(403)
        got = self.headers.get("Authorization", "")
        if "secret-basic" in self.path and got != "Basic dTpw":                       # u:p
            return self._refuse(401, [("WWW-Authenticate", 'Basic realm="ydm"')])
        if "secret-digest" in self.path and not (got.startswith("Digest ") and _digest_ok(got, "GET", self.path)):
            return self._refuse(401, [("WWW-Authenticate", 'Digest realm="ydm", qop="auth", nonce="n0nce42", '
                                                          'algorithm=MD5')])
        g = re.search(r"/grp-(\w+)/", self.path)
        if g:
            return self._serve_group(g.group(1))
        if "percap" in self.path or "totalcap" in self.path:
            return self._serve_capped()
        if "limit3" in self.path:            # 3 parallel connections; extras get a 403 or are cut off
            with ACTIVE_LOCK:
                full = LIMIT3[0] >= 3
                if not full:
                    LIMIT3[0] += 1
            if full:
                if "cut" in self.path:
                    self.close_connection = True
                    return                      # hang up without an answer
                return self._refuse(403)
            try: return self._serve()
            finally:
                with ACTIVE_LOCK: LIMIT3[0] -= 1
        if "throttle" in self.path:          # allows at most 4 parallel connections
            with ACTIVE_LOCK:
                if ACTIVE[0] >= 4:
                    self.send_response(429); self.send_header("Content-Length", "0"); self.end_headers(); return
                ACTIVE[0] += 1; MAX_SEEN[0] = max(MAX_SEEN[0], ACTIVE[0])
            try: return self._serve()
            finally:
                with ACTIVE_LOCK: ACTIVE[0] -= 1
        self._serve()
    def _serve_group(self, g):
        """Mirror tests: each group is its own server allowing 2 connections (429 beyond).
        other = same size, different bytes; short = a different size; D = 403 once DEAD;
        M = announces mirror B in a Metalink Link header."""
        if g == "D" and DEAD[0]:
            return self._refuse(403)
        with ACTIVE_LOCK:
            if GROUPS.get(g, 0) >= 2:
                return self._refuse(429)
            GROUPS[g] = GROUPS.get(g, 0) + 1
            GMAX[g] = max(GMAX.get(g, 0), GROUPS[g])
        try:
            data = OTHER if g == "other" else DATA[:-1000] if g == "short" else DATA
            a, b = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "bytes=0-")).groups()
            a = int(a); b = int(b) if b else len(data) - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
            self.send_header("Content-Length", str(b - a + 1))
            if g == "M":
                self.send_header("Link", f'<http://localhost:{srv.server_port}/grp-B/f.bin>; rel=duplicate; pri=1, '
                                         f'<http://127.0.0.1:{srv.server_port}/x.css>; rel=stylesheet')
            self.end_headers()
            for i in range(a, b + 1, 256 * 1024):
                piece = data[i:min(i + 256 * 1024, b + 1)]
                try:
                    self.wfile.write(piece)
                except OSError:
                    return
                with ACTIVE_LOCK:
                    GBYTES[g] = GBYTES.get(g, 0) + len(piece)
                time.sleep(0.03)
        finally:
            with ACTIVE_LOCK:
                GROUPS[g] -= 1

    def _serve_capped(self):
        """percap: each connection gets 256 KB/s. totalcap: all connections share 3 MB/s."""
        a, b = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", "bytes=0-")).groups()
        a = int(a); b = int(b) if b else len(BIG) - 1
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {a}-{b}/{len(BIG)}")
        self.send_header("Content-Length", str(b - a + 1)); self.end_headers()
        step = 32 * 1024
        for i in range(a, b + 1, step):
            n = min(step, b + 1 - i)
            if "totalcap" in self.path:
                TOTAL_BUCKET.take(n)
            else:
                time.sleep(n / (256 * 1024))
            try:
                self.wfile.write(BIG[i:i + n])
            except OSError:
                return

    def _serve(self):
        ranges = "norange" not in self.path
        rng = self.headers.get("Range")
        if ranges and rng:
            a, b = re.match(r"bytes=(\d+)-(\d*)", rng).groups()
            a = int(a); b = int(b) if b else len(DATA) - 1
            body = DATA[a:b + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(DATA)}")
        else:
            body = DATA
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", 'attachment; filename="test file.zip"')
        self.end_headers()
        # throttle a bit so pause can catch it mid-flight
        for i in range(0, len(body), 256 * 1024):
            try:
                self.wfile.write(body[i:i + 256 * 1024])
            except OSError:                 # client hung up (pause, retired connection)
                return
            time.sleep(0.25 if "crawl" in self.path else 0.03 if ("slow" in self.path or "/exp/" in self.path)
                       else 0.004)

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
srv.handle_error = lambda *a: None          # clients hanging up mid-response is normal here
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"

tmp = Path(tempfile.mkdtemp())
from ydm.engine.hosts import HOSTS
HOSTS._path = tmp / "hosts.json"           # keep the real host memory untouched
s = Settings(download_dir=str(tmp / "dl"), connections=8, auto_connections=False)   # fixed counts below
m = DownloadManager(s, store_path=tmp / "store.json")

def wait(item, states, t=60):
    end = time.time() + t
    while time.time() < end:
        if item.status in states: return
        time.sleep(0.1)
    raise SystemExit(f"timeout waiting {states}, now {item.status} {item.error}")

def check(item):
    got = hashlib.sha256(Path(item.path).read_bytes()).hexdigest()
    assert got == SHA, "hash mismatch"
    assert not os.path.exists(item.part_path)

# 1. segmented + pause/resume
it = m.add(base + "/file")
while it.downloaded < 6 * 1024 * 1024: time.sleep(0.05)
print("segments while running:", len(it.segments), "resumable:", it.resumable, "file:", it.filename, "cat:", it.category)
m.pause(it.id); wait(it, {Status.PAUSED})
d1 = it.downloaded; print("paused at", d1)
m.save()
# simulate restart: new manager reading store
m2 = DownloadManager(s, store_path=tmp / "store.json")
it2 = m2.get(it.id); print("reloaded:", it2.status, it2.downloaded, len(it2.segments))
m2.start(it2.id); wait(it2, {Status.COMPLETED, Status.ERROR})
print("result:", it2.status, it2.error, "segments split to:", "n/a")
check(it2); print("OK segmented+resume sha matches:", it2.path)

# 2. no-range server
it3 = m2.add(base + "/norange")
wait(it3, {Status.COMPLETED, Status.ERROR}); print("norange:", it3.status, it3.error, it3.filename, it3.resumable)
check(it3); print("OK single-connection")

# 3. speed limit
s.speed_limit_kbps = 2048; m2.apply_settings(s)
it4 = m2.add(base + "/file"); t0 = time.time()
time.sleep(3); rate = it4.downloaded / (time.time() - t0)
print(f"limited rate ~{rate/1024:.0f} KB/s (limit 2048)")
m2.pause(it4.id); wait(it4, {Status.PAUSED})
s.speed_limit_kbps = 0; m2.apply_settings(s)

# 4. queue with max_active
s.max_active = 1; m2.apply_settings(s)
a = m2.add(base + "/file", start=False); b = m2.add(base + "/file", start=False)
m2.queue(a.id); m2.queue(b.id); time.sleep(1.5)
print("queue states:", a.status, b.status)
assert not (a.status in Status.ACTIVE and b.status in Status.ACTIVE), "max_active ignored"
wait(b, {Status.COMPLETED}, 90); print("both done:", a.status, b.status, a.filename, b.filename)
check(a); check(b)

# 5. server that refuses a 5th connection: extra workers retire, the host limit is remembered
s.max_active = 3; s.connections = 8; m2.apply_settings(s)
t = m2.add(base + "/throttle")
wait(t, {Status.COMPLETED, Status.ERROR}, 90)
print("throttled:", t.status, t.error, "max parallel:", MAX_SEEN[0], "remembered limit:", HOSTS.limit("127.0.0.1"))
assert t.status == Status.COMPLETED, t.error
check(t)
assert HOSTS.limit("127.0.0.1") and HOSTS.limit("127.0.0.1") <= 4

# 6. sparse pre-allocation (Windows) and probe-connection reuse: a tiny file needs exactly one request
if os.name == "nt":
    from ydm.engine.http_downloader import _preallocate
    sp = tmp / "sparse.bin"; t0 = time.time(); _preallocate(str(sp), 4 * 1024 ** 3); took = time.time() - t0
    import ctypes
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(sp))
    assert attrs & 0x200, "file is not sparse"
    assert sp.stat().st_size == 4 * 1024 ** 3, "wrong size"
    assert took < 0.5, f"pre-allocating 4 GB took {took:.1f}s (zero-filling?)"
    sp.unlink(); print(f"OK sparse pre-allocation (4 GB in {took*1000:.0f} ms)")

HOSTS._data.clear()                         # forget the throttle test's limit of 4 for 127.0.0.1

# 8. connection count changed while downloading: more join, then surplus ones leave
lv = m2.add(base + "/crawl-live", connections=2)
wait(lv, {Status.DOWNLOADING}); time.sleep(0.8)
before = sum(1 for x in lv.segments if x.active)
m2.set_connections(lv.id, 8); time.sleep(1.0)
more = sum(1 for x in lv.segments if x.active)
m2.set_connections(lv.id, 3); time.sleep(1.0)
fewer = sum(1 for x in lv.segments if x.active)
print(f"live connections: {before} -> {more} -> {fewer}")
assert before <= 2 and more >= 6 and fewer <= 3, (before, more, fewer)
wait(lv, {Status.COMPLETED, Status.ERROR}, 90); assert lv.status == Status.COMPLETED, lv.error
check(lv); print("OK live connection change")

# "Download later" parks it: paused, and the queue doesn't start it again by itself
lt = m2.add(base + "/crawl-later", connections=2)
wait(lt, {Status.DOWNLOADING}); m2.later(lt.id); wait(lt, {Status.PAUSED}); time.sleep(1.5)
assert lt.status == Status.PAUSED, lt.status
m2.remove(lt.id, delete_file=True); print("OK download later")

# 9. logins: Basic, Digest, user:pass@ in the address
from ydm.engine.item import LOGIN_NEEDED, EXPIRED
from ydm.engine import auth
import json
auth.LOGINS._path = tmp / "logins.json"
na = m2.add(base + "/secret-basic")
wait(na, {Status.ERROR, Status.COMPLETED}); assert na.error.startswith(LOGIN_NEEDED), na.error
m2.set_login(na.id, "u", "p")
wait(na, {Status.COMPLETED, Status.ERROR}); assert na.status == Status.COMPLETED, na.error; check(na)
dg = m2.add(base + "/secret-digest", connections=6, start=False); m2.set_login(dg.id, "u", "p"); m2.start(dg.id)
wait(dg, {Status.COMPLETED, Status.ERROR}); assert dg.status == Status.COMPLETED, dg.error; check(dg)
ui = m2.add(base.replace("http://", "http://u:p@") + "/secret-basic")
wait(ui, {Status.COMPLETED, Status.ERROR}); assert ui.status == Status.COMPLETED, ui.error; check(ui)
auth.LOGINS.save("127.0.0.1", "u", "p"); sl = m2.add(base + "/secret-digest")
wait(sl, {Status.COMPLETED, Status.ERROR}); assert sl.status == Status.COMPLETED, sl.error; check(sl)
stored = json.loads((tmp / "logins.json").read_text())["127.0.0.1"]["password"]
assert stored.startswith("dpapi:" if os.name == "nt" else "b64:"), "password stored in clear"
print("OK logins (basic, digest, address, saved site login)")

# 10. expired link: resume fails as expired, the fresh link from the browser is matched and continues
ex = m2.add(base + "/exp/A", connections=4)
while ex.downloaded < 3 * 1024 * 1024: time.sleep(0.05)
m2.pause(ex.id); wait(ex, {Status.PAUSED}); got_before = ex.downloaded
VALID[0] = "B"
m2.start(ex.id); wait(ex, {Status.ERROR}); assert ex.expired, ex.error
print("expired:", ex.error)
assert m2.find_renewal("test file.zip", len(DATA)) is ex
assert m2.find_renewal("other.zip", len(DATA)) is None
assert m2.find_renewal("", len(DATA)) is ex           # name unknown yet: the exact size of the one expired item
assert m2.find_renewal("", len(DATA) - 1) is None
m2.refresh_url(ex.id, base + "/exp/B")
wait(ex, {Status.COMPLETED, Status.ERROR}, 90); assert ex.status == Status.COMPLETED, ex.error; check(ex)
print(f"OK renewed (kept {got_before // 1024 // 1024} MB already downloaded)")

# 11. crash: a store still saying "Downloading" resumes by itself, re-fetching the last MB of each piece
import json
cr = m2.add(base + "/slow-crash", connections=4)
while cr.downloaded < 3 * 1024 * 1024: time.sleep(0.05)
m2.pause(cr.id); wait(cr, {Status.PAUSED}); m2.save()
store = json.loads((tmp / "store.json").read_text())
for d in store["items"]:
    if d["id"] == cr.id: d["status"] = "Downloading"; saved = [x["done"] for x in d["segments"]]
(tmp / "crash.json").write_text(json.dumps(store))
m2.remove(cr.id)
m3 = DownloadManager(s, store_path=tmp / "crash.json"); c3 = m3.get(cr.id)
assert c3.status in (Status.QUEUED, *Status.ACTIVE), c3.status
assert all(x.done == max(0, d - 1024 * 1024) for x, d in zip(c3.segments, saved))
wait(c3, {Status.COMPLETED, Status.ERROR}, 90); assert c3.status == Status.COMPLETED, c3.error; check(c3)
m3.shutdown(); print("OK crash resume")

# 12. FTP (needs pyftpdlib, a test-only package)
try:
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import ThreadedFTPServer
except ImportError:
    print("skip FTP test (pip install pyftpdlib)")
else:
    import logging; logging.getLogger("pyftpdlib").setLevel(logging.ERROR)
    root = tmp / "ftp"; root.mkdir(); (root / "big file.bin").write_bytes(DATA)
    au = DummyAuthorizer(); au.add_user("u", "p", str(root)); au.add_anonymous(str(root))
    class FH(FTPHandler):
        authorizer = au
        passive_ports = range(52000, 52200)
    fsrv = ThreadedFTPServer(("127.0.0.1", 0), FH); fsrv.max_cons_per_ip = 5
    threading.Thread(target=fsrv.serve_forever, kwargs={"handle_exit": False}, daemon=True).start()
    fport = fsrv.address[1]
    fa = m2.add(f"ftp://u:p@127.0.0.1:{fport}/big%20file.bin", connections=8)
    wait(fa, {Status.COMPLETED, Status.ERROR}, 90)
    assert fa.status == Status.COMPLETED, fa.error; check(fa)
    print("ftp:", fa.filename, "resumable:", fa.resumable, "host limit learned:", HOSTS.limit("127.0.0.1"))
    fb = m2.add(f"ftp://127.0.0.1:{fport}/big%20file.bin", connections=3)
    wait(fb, {Status.COMPLETED, Status.ERROR}, 90); assert fb.status == Status.COMPLETED, fb.error; check(fb)
    fc = m2.add(f"ftp://u:wrong@127.0.0.1:{fport}/big%20file.bin")
    wait(fc, {Status.ERROR, Status.COMPLETED}, 60); assert fc.error.startswith(LOGIN_NEEDED), fc.error
    fsrv.close_all(); print("OK FTP (login, anonymous, wrong password)")

# 6a. servers that refuse extra connections rudely (403, or hanging up) instead of 429/503
for how in ("403", "cut"):
    HOSTS._data.clear()
    rf = m2.add(base + f"/slow-limit3-{how}/f.bin", connections=8)
    wait(rf, {Status.COMPLETED, Status.ERROR}, 120)
    assert rf.status == Status.COMPLETED, f"{how}: {rf.error}"
    check(rf)
    assert HOSTS.limit("127.0.0.1") == 3, (how, HOSTS._data)
    print(f"refused with {how}: completed on 3 connections, limit remembered")
HOSTS._data.clear()
print("OK servers that refuse extra connections (403 / hang up)")

# 6e. mirrors: several servers with the same file, each with its own limit
HOSTS._data.clear()
lh = base.replace("127.0.0.1", "localhost")          # another host name = another server to YDM
mi = m2.add(base + "/grp-A/f.bin", connections=8, start=False)
m2.add_mirrors(mi.id, [lh + "/grp-B/f.bin", lh + "/grp-other/f.bin", lh + "/grp-short/f.bin", "ftp://x/y"])
assert len(mi.mirrors) == 3, mi.mirrors              # ftp isn't a mirror; duplicates are dropped
m2.add_mirrors(mi.id, [lh + "/grp-B/f.bin"]); assert len(mi.mirrors) == 3
m2.start(mi.id)
wait(mi, {Status.COMPLETED, Status.ERROR}, 120)
assert mi.status == Status.COMPLETED, mi.error
check(mi)
src = {s["url"].split("/grp-")[1].split("/")[0]: s for s in mi.sources}
# the mirror really helped: more than its 64 KB check sample (how much more depends on which server is quicker)
assert src["B"]["state"] == "ok" and GBYTES.get("B", 0) > 512 * 1024, (src["B"], GBYTES)
assert GMAX["A"] <= 2 and GMAX["B"] <= 2, GMAX                 # each server's own limit held
assert src["other"]["state"] == "bad" and "don't match" in src["other"]["note"], src["other"]
assert src["short"]["state"] == "bad" and "different file" in src["short"]["note"], src["short"]
assert GBYTES.get("other", 0) <= 64 * 1024 and GBYTES.get("short", 0) <= 64 * 1024   # only the check sample
assert HOSTS.limit("localhost") == 2 and HOSTS.limit("127.0.0.1") == 2, HOSTS._data
print(f"mirrors: A {GBYTES['A'] // 2**20} MB + B {GBYTES['B'] // 2**20} MB, 2 connections each; "
      f"other: {src['other']['note']}; short: {src['short']['note']}")

# the original link dies halfway: the mirror finishes the file
HOSTS._data.clear(); GBYTES.clear()
md = m2.add(base + "/grp-D/f.bin", connections=4, start=False)
m2.add_mirrors(md.id, [lh + "/grp-E/f.bin"]); m2.start(md.id)
end = time.time() + 60
while time.time() < end and not (md.downloaded > 6 * 2**20 and GBYTES.get("E", 0) > 0): time.sleep(0.05)
DEAD[0] = True
wait(md, {Status.COMPLETED, Status.ERROR}, 120); DEAD[0] = False
assert md.status == Status.COMPLETED, md.error
check(md)
print(f"original died at {GBYTES.get('D', 0) // 2**20} MB: the mirror sent {GBYTES['E'] // 2**20} MB, file intact")

# a server that announces its mirrors itself (Metalink/HTTP Link: rel=duplicate)
HOSTS._data.clear(); GBYTES.clear()
mm = m2.add(base + "/grp-M/f.bin", connections=6)
wait(mm, {Status.COMPLETED, Status.ERROR}, 120)
assert mm.status == Status.COMPLETED, mm.error
check(mm)
assert mm.mirrors == [lh + "/grp-B/f.bin"], mm.mirrors        # the stylesheet link isn't a mirror
assert GBYTES.get("B", 0) > 512 * 1024, GBYTES                # it sent real pieces, not just the check sample
from ydm.engine.http_downloader import _metalink_xml
meta4 = ('<?xml version="1.0"?><metalink xmlns="urn:ietf:params:xml:ns:metalink"><file name="f.iso">'
         '<size>418381824</size><url location="am" priority="1">https://a.example/f.iso</url>'
         '<url priority="2">https://b.example/f.iso?x=1&amp;y=2</url><url>ftp://c.example/f.iso</url>'
         '<metaurl mediatype="torrent">https://a.example/f.iso.torrent</metaurl></file></metalink>')
assert _metalink_xml(meta4, 418381824) == ["https://a.example/f.iso", "https://b.example/f.iso?x=1&y=2"]
assert _metalink_xml(meta4, 5) == []                          # a list for another file is ignored
HOSTS._data.clear()
print("OK mirrors (limits add up, wrong files refused, a dead link covered, Metalink found)")

# 6b. automatic connection count
from ydm.engine.http_downloader import AUTO_START, _Tuner
t = _Tuner(6, 32)
steps, rate = [], lambda n: min(n, 14) * 1e6          # each connection 1 MB/s until the line is full at 14
for _ in range(80):
    got = t.feed(rate(t.n), 10**12)
    if got is not None: steps.append(got)
    if t.settled: break
assert steps[:3] == [9, 13, 19], steps
assert t.settled and t.n == 13 and t.best_n == 13, (t.n, t.best_n, steps)      # 19 bought nothing: back to 13
t2 = _Tuner(6, 32)
for _ in range(20):
    t2.feed(5e6, 10**12)                               # full line already: one try up, then back
assert t2.settled and t2.n == 6, t2.n
print("tuner:", steps, "-> settles at", t.n)

s_auto = Settings(download_dir=str(tmp / "dl-auto"))
assert s_auto.auto_connections
ma = DownloadManager(s_auto, store_path=tmp / "store-auto.json")
HOSTS._data.clear()
pc = ma.add(base + "/percap/big.bin")
assert pc.auto_connections
wait(pc, {Status.DOWNLOADING}, 30)
assert pc.connections == AUTO_START, pc.connections
end = time.time() + 25
while time.time() < end and pc.connections < 13: time.sleep(0.2)
assert pc.connections >= 13, f"auto mode didn't add connections on a per-connection cap: {pc.connections}"
print("auto, per-connection cap: climbed to", pc.connections, "connections")
ma.set_connections(pc.id, 4)                          # the user takes over
assert not pc.auto_connections
time.sleep(1.5)
assert pc.connections == 4 and sum(1 for x in pc.segments if x.active) <= 4
ma.discard(pc.id)

HOSTS._data.clear()
tc = ma.add(base + "/totalcap/big.bin")
wait(tc, {Status.DOWNLOADING}, 30)
seen = set()
end = time.time() + 22
while time.time() < end:
    seen.add(tc.connections); time.sleep(0.2)
    if len(seen) > 1 and tc.connections == AUTO_START: break
assert tc.connections == AUTO_START and max(seen) > AUTO_START, (seen, tc.connections)
print("auto, shared cap: tried", sorted(seen), "-> back to", tc.connections)
ma.pause(tc.id); wait(tc, {Status.PAUSED}, 15)
assert HOSTS.best("127.0.0.1") == AUTO_START, HOSTS._data
ma.discard(tc.id); ma.shutdown()
print("OK auto connections (climbs on per-connection caps, holds on a full line, remembers per server)")

# 6c. photos / posts (gallery-dl's JSON → downloads)
from ydm.engine import gallery
msgs = [[2, {"username": "nasa", "fullname": "NASA", "description": "Saturn\nrings", "post_shortcode": "C1"}],
        [3, "https://scontent.cdninstagram.com/a.jpg?sig=1", {"username": "nasa", "post_shortcode": "C1", "num": 1,
                                                            "extension": "jpg"}],
        [3, "https://scontent.cdninstagram.com/b.jpg?sig=2", {"username": "nasa", "post_shortcode": "C1", "num": 2,
                                                            "extension": "jpg"}],
        [3, "ytdl:https://www.instagram.com/p/C1/", {"username": "nasa", "post_shortcode": "C1", "num": 3,
                                                   "extension": "mp4"}]]
post = gallery.parse("https://www.instagram.com/p/C1/", msgs,
                     {"Cookie": "sessionid=x", "User-Agent": "UA"})
assert [f.filename for f in post.files] == ["nasa_C1.jpg", "nasa_C1_2.jpg", "nasa_C1_3.mp4"], post.files
assert post.title == "Saturn rings" and post.uploader == "NASA" and post.photos == 2
assert post.files[2].kind == "video" and post.files[2].url == "https://www.instagram.com/p/C1/"
assert "Cookie" not in post.files[0].headers                  # never hand the page's cookies to the CDN
assert post.files[2].headers["Cookie"] == "sessionid=x" and post.files[0].headers["Referer"].endswith("/p/C1/")
assert post.label() == "All 2 photos + 1 video", post.label()
try:
    gallery.parse("https://www.instagram.com/p/C2/", [[-1, {"error": "AbortExtraction",
                                                             "message": "HTTP redirect to login page"}]])
    raise SystemExit("an error answer should raise")
except RuntimeError as exc:
    assert "Log in" in str(exc), exc
cf = gallery._cookie_file("https://www.instagram.com/p/C1/", "sessionid=abc; csrftoken=def")
lines = Path(cf).read_text().splitlines(); os.unlink(cf)
assert lines[1].split("\t") == [".instagram.com", "TRUE", "/", "TRUE", "0", "sessionid", "abc"], lines
if gallery.available():
    pics = gallery.collect(base + "/pics/photo.jpg")         # gallery-dl's direct-link support, end to end
    assert [f.filename for f in pics.files] == ["photo.jpg"], pics.files
    got = m2.add_gallery(pics, save_dir=str(tmp / "posts"))
    wait(got[0], {Status.COMPLETED, Status.ERROR}, 60)
    assert got[0].status == Status.COMPLETED and got[0].category == "Images", got[0].error
    check(got[0])
    print("OK posts (gallery-dl listing, names, cookies stay on the site, files downloaded)")
else:
    print("OK posts parsing (skip gallery-dl end to end: pip install gallery-dl)")

# 6c2. installing gallery-dl: try each source until one downloads and actually runs
from ydm import tools
venv_gdl = Path(sys.executable).parent / ("gallery-dl.exe" if os.name == "nt" else "gallery-dl")
if os.name == "nt" and venv_gdl.exists():
    TOOL_FILES["broken.exe"] = b"MZ not really a program" * 100
    TOOL_FILES["good.exe"] = venv_gdl.read_bytes()      # the venv's own launcher: a program that runs
    saved = tools._gallery_dl_sources, tools.tools_dir
    tdir = tmp / "tools"; tdir.mkdir()
    tools.tools_dir = lambda: tdir
    tools._gallery_dl_sources = lambda: [base + "/tool/missing.exe", base + "/tool/broken.exe", base + "/tool/good.exe"]
    try:
        got = tools.install("gallery-dl")
        assert got == str(tdir / "gallery-dl.exe") and tools._runs(Path(got)), got
        tools._gallery_dl_sources = lambda: [base + "/tool/missing.exe", base + "/tool/broken.exe"]
        (tdir / "gallery-dl.exe").unlink()
        try:
            tools.install("gallery-dl"); raise SystemExit("a source that doesn't run must not be installed")
        except RuntimeError as exc:
            assert "didn't start" in str(exc) and not (tdir / "gallery-dl.exe").exists(), exc
    finally:
        tools._gallery_dl_sources, tools.tools_dir = saved
    print("OK gallery-dl install (a missing or broken source is skipped, only a working program is kept)")

# 6d. start with Windows: same switch as Task Manager's Startup apps
from ydm import startup
if startup.supported():
    import winreg
    startup.NAME = "YDM-selftest"
    try:
        startup.set_enabled(True); assert startup.is_enabled()
        startup.set_enabled(False); assert not startup.is_enabled()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.RUN) as k:
            assert "--minimized" in winreg.QueryValueEx(k, startup.NAME)[0]   # still listed, just disabled
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.APPROVED, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, startup.NAME, 0, winreg.REG_BINARY, bytes([2]) + bytes(11))  # Task Manager: Enable
        assert startup.is_enabled()
    finally:
        for key in (startup.RUN, startup.APPROVED):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, startup.NAME)
            except OSError:
                pass
    print("OK start with Windows (on/off shared with Task Manager)")

# 6f. a finished file deleted from its folder: the list says so, and it can be fetched again
from ydm.engine.item import MISSING
assert mm.status == Status.COMPLETED and not mm.missing and m2.check_files() == []
os.remove(mm.path)
assert m2.check_files() == [mm] and mm.missing and mm.label == MISSING
assert m2.check_files() == []                      # reported once, still marked
assert "missing" not in mm.to_dict()               # worked out at each start, not saved
m2.restart(mm.id)
assert not mm.missing
wait(mm, {Status.COMPLETED, Status.ERROR}, 120); assert mm.status == Status.COMPLETED, mm.error
check(mm); assert m2.check_files() == [] and mm.label == Status.COMPLETED
print("OK deleted file noticed (File missing) and downloaded again")

# 6g. the extension asks before taking a download from the browser: can YDM fetch it by itself?
from http.server import BaseHTTPRequestHandler as _BH, ThreadingHTTPServer as _TS
from ydm.engine import linkcheck


class _Gate(_BH):
    def log_message(self, *a): pass
    def do_GET(self):
        p = self.path
        if p.startswith("/file"):                       # needs the browser's cookie
            ok = "sid=1" in (self.headers.get("Cookie") or "")
            body = b"x" if ok else b""
            self.send_response(206 if ok else 403)
            if ok: self.send_header("Content-Range", "bytes 0-0/100"); self.send_header("Content-Type", "application/zip")
        elif p.startswith("/page"):                     # a login / check page instead of the file
            body = b"<html>sign in</html>"; self.send_response(200); self.send_header("Content-Type", "text/html")
        elif p.startswith("/form"):
            body = b""; self.send_response(405)
        else:
            body = b""; self.send_response(404)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)


gate = _TS(("127.0.0.1", 0), _Gate); threading.Thread(target=gate.serve_forever, daemon=True).start()
g = f"http://127.0.0.1:{gate.server_port}"
assert linkcheck.check(g + "/file", {"Cookie": "sid=1"}, "application/zip")["ok"]
r = linkcheck.check(g + "/file", {}, "application/zip"); assert not r["ok"] and "browser" in r["reason"], r
r = linkcheck.check(g + "/page", {}, "application/pdf"); assert not r["ok"] and "web page" in r["reason"], r
assert linkcheck.check(g + "/page", {}, "text/html")["ok"]           # an HTML file that is meant to be HTML
r = linkcheck.check(g + "/form", {}, ""); assert not r["ok"] and "form" in r["reason"], r
r = linkcheck.check(g + "/gone", {}, ""); assert not r["ok"] and "only works inside the browser" in r["reason"], r
r = linkcheck.check("http://127.0.0.1:1/x", {}, ""); assert not r["ok"] and "couldn't reach" in r["reason"], r
gate.shutdown()
print("OK link check (what YDM can fetch by itself stays with YDM, the rest stays in the browser)")

# 6h. a streamed video (HLS: a master playlist, two qualities, the video in pieces): the whole video, joined
SEGS = {f"/hls/hi{i}.ts": bytes([i]) * (150_000 + i) for i in range(6)}
class _Hls(_BH):
    def log_message(self, *a): pass
    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/hls/master.m3u8":
            body = (b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=320x180\nlo.m3u8\n"
                    b"#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\nhi.m3u8\n")
            ctype = "application/vnd.apple.mpegurl"
        elif p in ("/hls/hi.m3u8", "/hls/lo.m3u8"):
            body = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n" +
                    "".join(f"#EXTINF:4.0,\n{name.rsplit('/', 1)[1]}\n" for name in SEGS) + "#EXT-X-ENDLIST\n").encode()
            ctype = "application/vnd.apple.mpegurl"
        elif p in SEGS:
            body, ctype = SEGS[p], "video/mp2t"
        else:
            body, ctype = b"", "text/plain"
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)


hls = _TS(("127.0.0.1", 0), _Hls); threading.Thread(target=hls.serve_forever, daemon=True).start()
hv = m2.add(f"http://127.0.0.1:{hls.server_port}/hls/master.m3u8", kind="video", video_format="best")
wait(hv, {Status.COMPLETED, Status.ERROR}, 120)
assert hv.status == Status.COMPLETED, hv.error
got = open(hv.path, "rb").read()
want = b"".join(SEGS.values())
assert got == want, (len(got), len(want))                 # every piece, in order (the best quality's)
hls.shutdown()
print(f"OK a streamed video (HLS, {len(SEGS)} pieces) downloads whole: {len(got):,} bytes, pieces in order")

# 8. 1.10: the file is already there; the same file under another name; waiting for Start; analytics; network
from ydm.engine.netwatch import NetState, NetWatch
from ydm.engine.stats import Stats
s3 = Settings(download_dir=str(tmp / "dl3"), connections=4, auto_connections=False, watch_network=False)
m3 = DownloadManager(s3, store_path=tmp / "store3.json")
DONE_EVENTS: set = set()
m3.add_listener(lambda ev, item: DONE_EVENTS.add(item.id) if item and ev in ("completed", "error") else None)
def settled(item, t=60):                     # finished, and the after-work (duplicate check) done too
    end = time.time() + t
    while item.id not in DONE_EVENTS and time.time() < end: time.sleep(0.05)
    assert item.id in DONE_EVENTS, (item.status, item.error)
a1 = m3.add(base + "/file"); settled(a1); check(a1)
assert a1.filename == "test file.zip" and not a1.name_taken and not a1.duplicate_of
a2 = m3.add(base + "/file"); settled(a2); check(a2)
assert a2.filename == "test file (1).zip" and a2.name_taken == "test file.zip", (a2.filename, a2.name_taken)
assert a2.duplicate_of == a1.path, a2.duplicate_of                       # same bytes: asks (default)
m3.resolve_duplicate(a2.id, "skip")                                        # skip: the new copy goes
assert not os.path.exists(str(tmp / "dl3" / "test file (1).zip")) and a2.path == a1.path   # stands for yours
assert m3.get(a1.id) is None and m3.get(a2.id) is a2 and "already had" in a2.note            # one entry left
a1 = a2
Path(a1.path).write_bytes(b"an older, different file" * 100)
a3 = m3.add(base + "/file", start=False); m3.set_on_exists(a3.id, "replace"); m3.start(a3.id); settled(a3)
check(a3); assert a3.path == a1.path and len(os.listdir(tmp / "dl3")) == 1, os.listdir(tmp / "dl3")   # replaced
a4 = m3.add(base + "/file", filename="other name.zip"); settled(a4); check(a4)
assert a4.duplicate_of == a1.path                                          # different name, same bytes
m3.resolve_duplicate(a4.id, "replace")                                     # replace: the old one goes
assert os.path.exists(a4.path) and not os.path.exists(a1.path) and not m3.get(a1.id) and not m3.get(a3.id)
s3.existing_action = "skip"
a5 = m3.add(base + "/file", filename="third.zip"); settled(a5)
assert not os.path.exists(str(tmp / "dl3" / "third.zip")) and a5.path == a4.path and m3.get(a4.id) is None
assert len(os.listdir(tmp / "dl3")) == 1                                   # skipped by itself: one file
print("OK already there: keep both, replace, skip; the same file under another name found")

s3.existing_action = "keep"
p = m3.add(base + "/file", pending=True, start=False)
assert p.status == Status.PAUSED
m3.resume_all(); time.sleep(1.5)
assert p.status == Status.PAUSED and p.downloaded == 0 and p.id not in m3._running     # waits for Start
m3.peek(p.id)
end = time.time() + 10
while (p.total != len(DATA) or p.filename != "test file.zip") and time.time() < end: time.sleep(0.05)
assert p.total == len(DATA) and p.filename == "test file.zip" and not list((tmp / "dl3").glob("*.ydm"))
m3.confirm(p.id, filename="chosen.zip", save_dir=str(tmp / "picked"))
settled(p); check(p)
assert p.path == str(tmp / "picked" / "chosen.zip") and not p.dest_name, p.path
print("OK waits for Start: name and size read without downloading, then saved where chosen")

st = m3.stats
rec = next(r for r in st.recent() if r["id"] == p.id)
assert rec["size"] == len(DATA) and rec["seconds"] > 0 and rec["avg"] > 0 and rec["peak"] > 0, rec
assert st.total() >= 4 * len(DATA) and sum(b for _t, b in st.series("hour")) >= 4 * len(DATA)
assert sum(b for _t, b in st.series("month")) == st.total() and len(st.series("day")) == 24
kinds = {k["category"]: k for k in st.by_type()}
assert kinds["Compressed"]["count"] >= 4, kinds
assert st.speeds()["average"] > 0 and st.speeds()["peak"] >= rec["peak"] * 0.5
st.save(force=True); again = Stats(st.path)
assert again.total() == st.total() and len(again.records) == len(st.records)
print(f"OK analytics: {st.total() // 2**20} MB recorded, average {st.speeds()['average'] / 2**20:.0f} MB/s, "
      f"peak {st.speeds()['peak'] / 2**20:.0f} MB/s, by type {[(k['category'], k['count']) for k in st.by_type()]}")

net_now = [NetState(True, "10.0.0.5", "Home")]
m3.net = NetWatch(m3._net_changed, reader=lambda: net_now[0], confirm=1); m3.net.state = net_now[0]
n1 = m3.add(base + "/crawl/net.bin")
while n1.downloaded < 2 * 2**20: time.sleep(0.05)
net_now[0] = NetState(False); m3.net.poll()
end = time.time() + 15
while n1.status != Status.QUEUED and time.time() < end: time.sleep(0.05)
assert m3.offline and n1.status == Status.QUEUED and n1.label == "Waiting for the network", (n1.status, n1.label)
held = n1.downloaded; time.sleep(1.5)
assert n1.status == Status.QUEUED and n1.downloaded == held                # the queue waits for the network
net_now[0] = NetState(True, "10.0.0.5", "Home"); m3.net.poll()
end = time.time() + 15
while n1.downloaded <= held and time.time() < end: time.sleep(0.05)
assert not m3.offline and n1.downloaded > held and n1.note == "", n1.note  # back: it carries on
before = n1.downloaded
net_now[0] = NetState(True, "192.168.1.20", "Office"); m3.net.poll()       # another network
end = time.time() + 15
while n1.status not in (Status.QUEUED, Status.PAUSED) and time.time() < end: time.sleep(0.02)
assert n1.note == "Network changed: reconnecting", n1.note
settled(n1, 120); check(n1)
assert n1.note == "" and [e["kind"] for e in st.recent_events()][:3] == ["changed", "online", "offline"]
assert "Home · 10.0.0.5 → Office · 192.168.1.20" in st.recent_events()[0]["detail"]
print(f"OK network: dropped at {held // 2**20} MB -> waited -> went on; changed network -> reconnected at "
      f"{before // 2**20} MB; file intact")
m3.shutdown()

# 7. bad url
e = m2.add(base.replace(str(srv.server_port), "1") + "/x")
wait(e, {Status.ERROR}, 60); print("error item:", e.error)
m2.shutdown(); m.shutdown()
print("ALL GOOD")
