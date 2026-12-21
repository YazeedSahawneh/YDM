// YDM Integration — hands downloads and videos from Chrome, Edge, Brave, Opera and Firefox to the YDM
// desktop app. If YDM isn't running, the browser keeps the download as usual.
// One file for every browser: Chromium runs it as a service worker, Firefox as an event page
// (manifest "background" lists both); Firefox answers to the chrome.* names too.

if (typeof importScripts === "function") importScripts("shotdb.js", "money.js");   // Firefox loads them from the manifest

const DEFAULTS = { enabled: true, videoButton: true, imageButton: true, port: 9614, minSizeKB: 0, skipExt: "",
                   catchPlayable: true, catchPdf: false };
const bypass = new Set();          // URLs we deliberately give back to the browser

const getSettings = () => chrome.storage.local.get(DEFAULTS);
const base = (port) => `http://127.0.0.1:${port}`;

let lastSeen = 0;                  // when YDM last answered: skip the ping for back-to-back downloads

async function ping(port) {
  if (Date.now() - lastSeen < 15000) return true;
  // two tries, 2 s each: a YDM busy with fast downloads can be slow to answer, and a missed answer here
  // means the browser keeps the download without a word
  for (let i = 0; i < 2; i++) {
    try {
      const r = await fetch(`${base(port)}/ping`, { signal: AbortSignal.timeout(2000) });
      const ok = r.ok && (await r.json()).app === "YDM";
      if (ok) lastSeen = Date.now();
      return ok;
    } catch (e) {
      if (e && e.name !== "TimeoutError") return false;   // refused: YDM isn't running
    }
  }
  return false;
}

async function cookiesFor(url) {
  try {
    const list = await chrome.cookies.getAll({ url });
    return list.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch { return ""; }
}

async function sendToApp(payload) {
  const { port } = await getSettings();
  try {
    const r = await fetch(`${base(port)}/add`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...payload,
        cookies: await cookiesFor(payload.url),
        userAgent: navigator.userAgent,
      }),
      signal: AbortSignal.timeout(3000),
    });
    return r.ok;
  } catch { return false; }
}

async function probe(url, referrer, mime, port) {
  try {
    const r = await fetch(`${base(port)}/probe`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, referrer, mime, cookies: await cookiesFor(url), userAgent: navigator.userAgent }),
      signal: AbortSignal.timeout(12000),
    });
    if (r.status === 404) return { ok: true };       // an older YDM without the check: as before
    return await r.json();
  } catch {
    return { ok: false, reason: "YDM took too long to check the link" };
  }
}

// Shown in the popup: which download stayed in the browser, and why
async function keptInBrowser(name, reason) {
  await chrome.storage.session.set({ kept: { name, reason, at: Date.now() } });
  chrome.action.setBadgeBackgroundColor({ color: "#FFB547" }).catch(() => {});
  chrome.action.setBadgeText({ text: "web" }).catch(() => {});
  setTimeout(() => chrome.action.setBadgeText({ text: "" }).catch(() => {}), 5000);
}

function extOf(name) {
  const m = /\.([a-z0-9]{1,8})(?:$|\?)/i.exec(name || "");
  return m ? m[1].toLowerCase() : "";
}

// One link, one download. A link can reach both catchers: a site's download button opens the file's address in
// the tab, and the browser turns that into a download (Pixabay does this). Each side marks what it took; the other
// leaves it alone for a minute.
const ONE_MINUTE = 60000;
const seenAsDownload = new Map();                  // url -> when the browser started downloading it
const sentFromTab = new Map();                     // url -> when the tab catcher handed it to YDM
const recent = (map, urls) => urls.some((u) => u && Date.now() - (map.get(u) || 0) < ONE_MINUTE);

// ---- intercept normal browser downloads ------------------------------------
chrome.downloads.onCreated.addListener(async (item) => {
  const urls = [item.url, item.finalUrl].filter(Boolean);
  for (const u of urls) seenAsDownload.set(u, Date.now());          // before any await: the tab catcher checks it
  const s = await getSettings();
  const url = item.finalUrl || item.url;
  if (!s.enabled || !/^https?:/i.test(url) || item.state !== "in_progress") return;
  if (bypass.has(url)) { bypass.delete(url); return; }
  if (s.minSizeKB > 0 && item.totalBytes > 0 && item.totalBytes < s.minSizeKB * 1024) return;
  const skip = s.skipExt.split(",").map((x) => x.trim().toLowerCase()).filter(Boolean);
  if (skip.length && skip.includes(extOf(item.filename || url))) return;
  if (!(await ping(s.port))) return;               // app not running → leave it to the browser

  // Can YDM fetch this by itself? Some files need more than the link (a login token, a form the page
  // posts, a check page): those stay in the browser instead of failing in YDM. The browser keeps
  // downloading while YDM checks, so nothing is lost either way.
  const verdict = await probe(url, item.referrer || "", item.mime || "", s.port);
  if (!verdict.ok) {
    await keptInBrowser((item.filename || url).split(/[\\/]/).pop(), verdict.reason);
    return;
  }
  const [now] = await chrome.downloads.search({ id: item.id }).catch(() => []);
  if (!now || now.state === "complete") return;    // the browser already has it: one copy is enough

  try {
    await chrome.downloads.cancel(item.id);
    await chrome.downloads.erase({ id: item.id });
  } catch { /* already finished */ }
  if (recent(sentFromTab, urls)) return;           // the tab catcher already gave it to YDM

  const ok = await sendToApp({
    url, kind: "file",
    filename: (item.filename || "").split(/[\\/]/).pop(),
    referrer: item.referrer || "",
    fileSize: item.totalBytes,
  });
  if (!ok) {                                        // give it back to the browser
    bypass.add(url);
    chrome.downloads.download({ url });
  }
});

// ---- media sniffer: streams the page plays (listed in the popup) -----------
const MEDIA_TYPES = /^(video\/|audio\/|application\/(vnd\.apple\.mpegurl|x-mpegurl|dash\+xml))/i;
const MANIFEST = /\.(m3u8|mpd)(\?|$)/i;
// pieces of a stream (HLS / DASH segments): useless one by one
const FRAGMENT = /\.(ts|m4s|aac|vtt|webvtt|cmfv|cmfa)(\?|$)|(^|[\/_.-])(seg(ment)?|frag(ment)?|chunk)[-_]?\d+/i;
// query keys some players use to ask for one piece of a file: the whole file is the same address without them
const RANGE_KEYS = /^(range|bytestart|byteend|rn|rbuf|bytes|start_byte|end_byte)$/i;
function wholeFile(u) {
  const x = new URL(u);
  let piece = false;
  for (const k of [...x.searchParams.keys()]) if (RANGE_KEYS.test(k)) { x.searchParams.delete(k); piece = true; }
  const path = x.pathname.replace(/\/range\/\d+-\d*/i, "");
  if (path !== x.pathname) { x.pathname = path; piece = true; }
  return { url: x.href, piece };
}
const SKIP_HOSTS = /(^|\.)googlevideo\.com$|(^|\.)doubleclick\.net$|(^|\.)googlesyndication\.com$/i;
const key = (tabId) => `media:${tabId}`;

let remembering = Promise.resolve();               // one update at a time (responses arrive together)
function remember(tabId, entry) {
  remembering = remembering.then(async () => {
    const k = key(tabId);
    const list = (await chrome.storage.session.get(k))[k] || [];
    const had = list.find((m) => m.url === entry.url);
    if (had) {                                      // the same file again (another piece): keep the biggest size
      if (entry.size > had.size) { had.size = entry.size; await chrome.storage.session.set({ [k]: list }); }
      return;
    }
    list.unshift(entry);
    await chrome.storage.session.set({ [k]: list.slice(0, 25) });
    chrome.action.setBadgeBackgroundColor({ color: "#3DDBC0", tabId });
    chrome.action.setBadgeText({ text: String(list.length), tabId });
  }).catch(() => {});
  return remembering;
}
async function countSegment(tabId) {
  const k = `segs:${tabId}`;
  const n = ((await chrome.storage.session.get(k))[k] || 0) + 1;
  await chrome.storage.session.set({ [k]: n });
}
// An HLS playlist is either the master (every quality) or one quality's list of segments: read it to say which
async function playlistKind(url) {
  try {
    const r = await fetch(url, { credentials: "include", signal: AbortSignal.timeout(5000) });
    const text = (await r.text()).slice(0, 65536);
    if (text.includes("#EXT-X-STREAM-INF")) return "master";
    if (text.includes("#EXTINF")) return "quality";
  } catch { /* unreadable: list it plainly */ }
  return "";
}

chrome.webRequest.onResponseStarted.addListener(async (d) => {
  if (d.tabId < 0 || !/^https?:/i.test(d.url) || d.statusCode >= 400) return;
  let host = "";
  try { host = new URL(d.url).hostname; } catch { return; }
  if (SKIP_HOSTS.test(host)) return;                      // YouTube chunks: the video button handles YouTube
  const header = (name) => (d.responseHeaders || []).find((h) => h.name.toLowerCase() === name)?.value || "";
  const type = header("content-type").split(";")[0].trim();
  const page = d.initiator || d.documentUrl || d.originUrl || "";          // Chromium || Firefox
  const isManifest = MANIFEST.test(d.url) || /mpegurl|dash\+xml/i.test(type);
  if (isManifest) {
    const dash = /\.mpd(\?|$)/i.test(d.url) || /dash/i.test(type);
    const kind = dash ? "dash" : await playlistKind(d.url);
    const name = decodeURIComponent(new URL(d.url).pathname.split("/").pop() || host);
    return remember(d.tabId, { url: d.url, name, size: 0, type, kind: "video", stream: dash ? "dash" : kind || "hls", page });
  }
  if (!MEDIA_TYPES.test(type)) return;
  const { url, piece } = wholeFile(d.url);
  const range = /\/(\d+)\s*$/.exec(header("content-range"));
  if (!piece && !range && FRAGMENT.test(d.url)) return countSegment(d.tabId);
  // one piece of a bigger file (a player asking for 2 MB at a time): the whole file is what's worth having
  const size = range ? Number(range[1]) : Number(header("content-length")) || 0;
  if (size && size < 512 * 1024) return;
  const name = decodeURIComponent(new URL(url).pathname.split("/").pop() || host);
  remember(d.tabId, { url, name, size, type, kind: "file", whole: piece || !!range, page });
}, { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other"] }, ["responseHeaders"]);

// ---- files the browser opens itself (a video, a song, a PDF in a tab) -------------------------------------
// They never become downloads, so the download catcher never sees them. Remember what each tab is showing
// (the popup offers "Download with YDM"), and hand videos and music (and PDFs, if wanted) to YDM by itself.
const PLAYABLE = /^(video|audio)\//i;
chrome.webRequest.onResponseStarted.addListener(async (d) => {
  if (d.tabId < 0 || !/^https?:/i.test(d.url) || d.statusCode >= 400) return;
  const header = (name) => (d.responseHeaders || []).find((h) => h.name.toLowerCase() === name)?.value || "";
  // "attachment": the browser downloads it (the download catcher's job) and the tab keeps its page
  if (/^\s*attachment/i.test(header("content-disposition"))) return;
  const type = header("content-type").split(";")[0].trim().toLowerCase();
  const doc = `doc:${d.tabId}`;
  if (!type || /^text\/html|^application\/xhtml/.test(type)) { chrome.storage.session.remove(doc); return; }
  const size = Number(header("content-length")) || 0;
  const disp = /filename\*?=(?:UTF-8'')?"?([^";]+)/i.exec(header("content-disposition"));
  const name = decodeURIComponent((disp && disp[1]) || new URL(d.url).pathname.split("/").pop() || "file");
  await chrome.storage.session.set({ [doc]: { url: d.url, type, size, name } });
  const s = await getSettings();
  const wanted = s.enabled && ((s.catchPlayable && PLAYABLE.test(type)) || (s.catchPdf && type === "application/pdf"));
  // a reload isn't a new download, and a file the browser is downloading is the download catcher's
  if (!wanted || recent(sentFromTab, [d.url]) || !(await ping(s.port))) return;
  await new Promise((r) => setTimeout(r, 250));    // the browser says "download" right after the response starts
  if (recent(seenAsDownload, [d.url]) || recent(sentFromTab, [d.url])) return;
  sentFromTab.set(d.url, Date.now());
  const ok = await sendToApp({ url: d.url, kind: "file", filename: name, referrer: d.initiator || "", fileSize: size });
  if (!ok) sentFromTab.delete(d.url);
}, { urls: ["<all_urls>"], types: ["main_frame"] }, ["responseHeaders"]);

chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.url) {                                         // new page in this tab: forget old streams
    chrome.storage.session.remove([key(tabId), `segs:${tabId}`]);
    chrome.action.setBadgeText({ text: "", tabId });
  }
});
chrome.tabs.onRemoved.addListener((tabId) => chrome.storage.session.remove([key(tabId), `segs:${tabId}`, `doc:${tabId}`]));

// ---- right-click menus -----------------------------------------------------
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "ydm-text", title: "Copy with YDM", contexts: ["selection"] });
    chrome.contextMenus.create({ id: "ydm-link", title: "Download with YDM",
      contexts: ["link", "image", "video", "audio"] });
    chrome.contextMenus.create({ id: "ydm-video", title: "Download the video on this page with YDM",
      contexts: ["page", "video", "frame"] });
    chrome.contextMenus.create({ id: "ydm-post", title: "Save every photo and video of this post with YDM",
      contexts: ["link"], targetUrlPatterns: ["*://*.instagram.com/*", "*://*.facebook.com/*", "*://*.x.com/*",
        "*://*.twitter.com/*", "*://*.tiktok.com/*", "*://*.reddit.com/*", "*://*.pinterest.com/*",
        "*://*.threads.net/*", "*://*.threads.com/*", "*://*.tumblr.com/*", "*://bsky.app/*"] });
    chrome.contextMenus.create({ id: "ydm-all", title: "Download all links on this page with YDM",
      contexts: ["page"] });
    chrome.contextMenus.create({ id: "ydm-shot", title: "Screenshot with YDM", contexts: ["page", "image", "video"] });
    for (const [mode, title] of [["full", "Whole page"], ["visible", "Visible part"], ["area", "Select an area…"]]) {
      chrome.contextMenus.create({ id: `ydm-shot-${mode}`, parentId: "ydm-shot", title,
        contexts: ["page", "image", "video"] });
    }
    // money: one hidden line, shown only while a price is selected (moneyMenu fills in the number)
    chrome.contextMenus.create({ id: "ydm-money-0", title: "-", contexts: ["selection"], visible: false });
  });
});

// ---- money: a quiet extra. Select a price ("100 USD", "$25", "JD 50"), right-click, and one line shows it in
// your first currency; clicking it opens a small card with the others. Plain numbers don't count.
const MONEY_CARD = 6;              // currencies on the card
const MONEY_DEFAULTS = { moneyOn: true, moneyFavorites: Money.FAVORITES };
const moneyStore = { get: async (k) => (await chrome.storage.local.get(k))[k],
                     set: (k, v) => chrome.storage.local.set({ [k]: v }) };
let moneyNow = "";                 // what the menu shows now (identical updates are skipped)
let moneySel = null;               // the last amount a page reported

async function moneyTargets(from) {
  const s = await chrome.storage.local.get(MONEY_DEFAULTS);
  return { s, targets: (s.moneyFavorites || []).filter((c) => c !== from).slice(0, MONEY_CARD) };
}

async function moneyMenu(sel) {
  if (sel && !sel.currency) sel = null;          // a plain number isn't a price
  moneySel = sel;
  const rates = await Money.load(moneyStore);
  const from = sel ? sel.currency : "";
  const { s, targets } = await moneyTargets(from);
  let row = "";
  if (sel && s.moneyOn && targets.length) {
    const v = Money.convert(sel.amount, from, targets[0], rates.rates);
    if (v !== null) row = `${Money.format(sel.amount, from)}  ≈  ${Money.format(v, targets[0])}`;
  }
  if (row !== moneyNow) {
    moneyNow = row;
    await Promise.resolve(chrome.contextMenus.update("ydm-money-0", row ? { title: row, visible: true } : { visible: false }))
      .catch(() => {});
  }
  if (sel && Money.stale()) {      // old or no rates: fetch, then show the menu again with the new ones
    Money.rates(moneyStore).then(() => { if (moneySel === sel) { moneyNow = ""; moneyMenu(sel); } }, () => {});
  }
}

function openExchange(tab, q = {}) {
  const hash = new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined && v !== "")).toString();
  chrome.tabs.create({ url: chrome.runtime.getURL(`exchange.html${hash ? `#${hash}` : ""}`),
                       ...(tab ? { index: tab.index + 1, openerTabId: tab.id } : {}) });
}

async function moneyClicked(info, tab) {
  let sel = Money.parse(info.selectionText || "");
  if (!sel || !sel.currency) sel = moneySel;
  const from = sel ? sel.currency : "USD";
  const { targets } = await moneyTargets(from);
  const to = targets[0];
  if (!sel || !tab) {
    openExchange(tab, { amount: sel ? sel.amount : "", from, to });
    return;
  }
  const rates = await Money.load(moneyStore);
  const shown = await chrome.tabs.sendMessage(tab.id, { type: "money-show", amount: sel.amount, from, to, targets, rates },
                                              { frameId: info.frameId || 0 }).catch(() => false);
  if (!shown) openExchange(tab, { amount: sel.amount, from, to });       // a page the extension can't touch
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  let ok;
  if (String(info.menuItemId).startsWith("ydm-shot-")) {
    screenshot(tab, String(info.menuItemId).slice(9));
    return;
  }
  if (info.menuItemId === "ydm-text") {
    copyWithYdm(tab, info.frameId, info.selectionText);
    return;
  }
  if (String(info.menuItemId).startsWith("ydm-money-")) {
    moneyClicked(info, tab);
    return;
  }
  if (info.menuItemId === "ydm-link") {
    const url = info.linkUrl || info.srcUrl;
    if (!url || !/^https?:/i.test(url)) return;
    ok = await sendToApp({ url, kind: "file", referrer: info.pageUrl || "" });
  } else if (info.menuItemId === "ydm-post") {
    ok = await sendToApp({ url: info.linkUrl, kind: "gallery", referrer: info.pageUrl || "" });
  } else if (info.menuItemId === "ydm-all") {
    const links = await chrome.tabs.sendMessage(tab.id, { type: "collect-links" }).catch(() => []);
    ok = links.length ? await sendToApp({ url: links[0], urls: links, kind: "batch", referrer: info.pageUrl || "" }) : true;
  } else {
    const url = info.frameUrl && info.frameUrl !== info.pageUrl ? info.frameUrl : (tab?.url || info.pageUrl);
    ok = await sendToApp({ url, kind: "video", referrer: info.pageUrl || "" });
  }
  if (!ok) await flagOffline();
});

// streams first (the master playlist before single qualities), then whole files, biggest first
const rank = (m) => (m.stream === "master" || m.stream === "dash" ? 0 : m.stream === "hls" ? 1 : m.stream === "quality" ? 2 : 3)
  * 1e15 - (m.size || 0);

async function flagOffline() {
  await chrome.action.setBadgeBackgroundColor({ color: "#FF6B5E" });
  await chrome.action.setBadgeText({ text: "off" });
  setTimeout(() => chrome.action.setBadgeText({ text: "" }), 4000);
}

// ---- quality list for the on-page menu (asked when the button appears, so it's ready on click)
const infoCache = new Map();         // url -> { t, promise }

async function fetchInfo(url, referrer) {
  const { port } = await getSettings();
  try {
    const r = await fetch(`${base(port)}/info`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, referrer, cookies: await cookiesFor(url), userAgent: navigator.userAgent }),
      signal: AbortSignal.timeout(45000),
    });
    const data = await r.json();
    return r.ok ? data : { error: data.error || `HTTP ${r.status}` };
  } catch { return { offline: true }; }
}

function videoInfo(url, referrer) {
  const hit = infoCache.get(url);
  if (hit && Date.now() - hit.t < 4 * 60 * 1000) return hit.promise;
  const promise = fetchInfo(url, referrer).then((res) => {
    if (!res.options) infoCache.delete(url);            // don't keep failures
    return res;
  });
  infoCache.set(url, { t: Date.now(), promise });
  return promise;
}

// popup / content script → background
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.type === "video-info") {
    videoInfo(msg.url, sender.tab?.url || msg.url).then(reply);
    return true;
  }
  if (msg.type === "grab-video") {
    // a direct file (progressive MP4) goes in as a file; anything else (YouTube, blob:) as a video page
    const src = msg.src && /^https?:/i.test(msg.src) ? msg.src : "";
    let payload;
    if (src) payload = { url: src, kind: "file", referrer: msg.url };
    else if (msg.format) {
      payload = { url: msg.url, kind: "video", quick: true, video_format: msg.format, convert: msg.convert || "",
                  title: msg.title || "", referrer: sender.tab?.url || msg.url };
    } else payload = { url: msg.url, kind: "video", referrer: sender.tab?.url || msg.url };
    sendToApp(payload).then((ok) => { if (!ok) flagOffline(); reply(ok); });
    return true;
  }
  if (msg.type === "grab-photo") {
    // one picture straight away, or every photo/video of the post (YDM asks gallery-dl for the list)
    const payload = msg.post
      ? { url: msg.post, kind: "gallery", referrer: msg.page }
      : { url: msg.src, kind: "file", quick: true, referrer: msg.page };
    sendToApp(payload).then((ok) => { if (!ok) flagOffline(); reply(ok); });
    return true;
  }
  if (msg.type === "send-media") {
    sendToApp({ url: msg.url, kind: msg.kind, referrer: msg.page || "" }).then(reply);
    return true;
  }
  if (msg.type === "media-list" || msg.type === "media-here") {
    const tabId = msg.type === "media-here" ? sender.tab?.id : msg.tabId;
    const k = [key(tabId), `segs:${tabId}`, `doc:${tabId}`, "kept"];
    chrome.storage.session.get(k).then((r) => {
      const list = (r[key(tabId)] || []).slice().sort((a, b) => rank(a) - rank(b));
      // a plain object: messages drop extra fields on arrays
      reply({ list, segments: r[`segs:${tabId}`] || 0, doc: r[`doc:${tabId}`] || null, kept: r.kept || null });
    });
    return true;
  }
  if (msg.type === "ping") {
    getSettings().then((s) => ping(s.port)).then(reply);
    return true;
  }
  if (msg.type === "money-sel") {               // content: what is selected now (an amount, or null)
    moneyMenu(msg.sel && Number.isFinite(msg.sel.amount) ? { amount: msg.sel.amount, currency: String(msg.sel.currency || "") }
                                                         : null).then(() => reply(true), () => reply(false));
    return true;
  }
  if (msg.type === "money-open") {              // the page's bubble or the popup: the converter page
    openExchange(sender.tab, { amount: msg.amount, from: msg.from, to: msg.to });
    reply(true);
    return;
  }
  if (msg.type === "money-rates") {             // the converter page: the rates (force = Refresh)
    Money.rates(moneyStore, { force: !!msg.force }).then(reply, () => reply(Money.cached()));
    return true;
  }
  if (msg.type === "text-new") {                // the popup's "Text editor": an empty page
    chrome.tabs.create({ url: chrome.runtime.getURL("text.html") });
    reply(true);
    return;
  }
  if (msg.type === "shot") {                    // from the popup (it closes itself right after)
    chrome.tabs.get(msg.tabId).then((tab) => screenshot(tab, msg.mode), () => {});
    reply(true);
    return;
  }
});

// ---- screenshots (whole page / visible part / an area) → the editor page -------------------------
// The page scrolls itself one screen at a time (content.js), each screen is captured here, the screens
// go to IndexedDB (shotdb.js) and shot.html stitches, edits and saves them.
const SHOT_MAX_FRAMES = 60;       // a very long page (endless feeds) stops there, and says so
// Chrome allows two captures a second; Firefox has no such limit
const SHOT_GAP = /firefox/i.test(navigator.userAgent) ? 0 : 505;
let shooting = false, lastCapture = 0;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const toPage = (tabId, msg, frameId = 0) => chrome.tabs.sendMessage(tabId, msg, { frameId });

// The page itself doesn't scroll, but a frame that fills most of it does (statistics pop-ups, embedded apps:
// the content is another site's page in an <iframe>). Which frame, and where it sits on the screen?
// → { frameId, x, y, w, h } (page pixels of the top page) or null.
async function scrollingFrame(tabId) {
  let frames, boxes;
  try {
    frames = await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: () => {
      const de = document.scrollingElement || document.documentElement;
      let more = de.scrollHeight - innerHeight, seen = 0;
      for (const e of document.body ? document.body.querySelectorAll("*") : []) {    // or a panel inside it scrolls
        if (++seen > 6000) break;
        if (e.clientHeight < 200 || e.scrollHeight - e.clientHeight <= more) continue;
        if (/(auto|scroll|overlay)/.test(getComputedStyle(e).overflowY)) more = e.scrollHeight - e.clientHeight;
      }
      return { top: window.top === window, child: window.parent === window.top, w: innerWidth, h: innerHeight, more };
    } });
    [{ result: boxes }] = await chrome.scripting.executeScript({ target: { tabId, frameIds: [0] }, func: () =>
      [...document.querySelectorAll("iframe, frame")].map((f) => {
        const r = f.getBoundingClientRect();
        return { x: r.left + f.clientLeft, y: r.top + f.clientTop, w: f.clientWidth, h: f.clientHeight,
                 visible: getComputedStyle(f).visibility !== "hidden" };
      }).concat([{ vw: innerWidth, vh: innerHeight }]) });
  } catch { return null; }
  const { vw, vh } = boxes.pop();
  let best = null;
  for (const { frameId, result: f } of frames) {
    if (!f || f.top || !f.child || f.more < 40) continue;
    const box = boxes.find((b) => b.visible && Math.abs(b.w - f.w) <= 2 && Math.abs(b.h - f.h) <= 2);
    if (!box) continue;
    const x = Math.max(0, box.x), y = Math.max(0, box.y);
    const w = Math.min(vw, box.x + box.w) - x, h = Math.min(vh, box.y + box.h) - y;
    if (w * h < vw * vh * 0.35) continue;               // a small embed: the page is the picture, not the frame
    if (!best || w * h > best.w * best.h) best = { frameId, x, y, w, h };
  }
  return best;
}

chrome.commands?.onCommand.addListener(async (command, tab) => {
  tab = tab || (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
  if (command === "text-copy") copyWithYdm(tab, null, "");
  else if (command.startsWith("shot-")) screenshot(tab, command.slice(5));
});

// ---- "Copy with YDM": the selected text into the text editor (text.html) --------------------------------
// The page's own selection keeps its line breaks (the menu's selectionText squashes them into spaces), and a
// selection inside a text box is read from the box. Protected pages fall back to the menu's copy.
async function copyWithYdm(tab, frameId, fallback) {
  if (!tab) return;
  let text = fallback || "";
  try {
    const target = frameId === null || frameId === undefined ? { tabId: tab.id, allFrames: true } : { tabId: tab.id, frameIds: [frameId] };
    const results = await chrome.scripting.executeScript({ target, func: () => {
      const el = document.activeElement;
      if (el && (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && /^(text|search|url|email|tel)$/i.test(el.type))) &&
          el.selectionStart !== el.selectionEnd) return el.value.slice(el.selectionStart, el.selectionEnd);
      return String(getSelection() || "");
    } });
    const found = results.map((r) => r.result).find((r) => typeof r === "string" && r.trim());
    if (found) text = found;
  } catch { /* a page extensions can't read: keep the menu's copy */ }
  const rec = { id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), created: Date.now(), updated: Date.now(),
                title: tab.title || "", url: tab.url || "", text, lang: "auto" };
  try {
    await TextDB.put(rec);
    await TextDB.prune();
  } catch { /* the editor opens empty if this fails */ }
  chrome.tabs.create({ url: chrome.runtime.getURL(`text.html#${rec.id}`), index: tab.index + 1, openerTabId: tab.id });
}

async function pageReady(tabId) {
  try { if (await toPage(tabId, { type: "shot-ping" })) return true; } catch { /* not there yet */ }
  try {                                         // a tab that was open before the extension was (re)loaded
    await chrome.scripting.executeScript({ target: { tabId, frameIds: [0] }, files: ["content.js"] });
    return !!(await toPage(tabId, { type: "shot-ping" }));
  } catch { return false; }
}

// Takes the screen as soon as the quota allows; turning it into a Blob runs on in the background
// ({ blob: promise }: an async function would wait for a returned promise), so the page can already scroll on.
async function shoot(windowId) {
  const gap = SHOT_GAP - (Date.now() - lastCapture);
  if (gap > 0) await sleep(gap);
  lastCapture = Date.now();
  const url = await chrome.tabs.captureVisibleTab(windowId, { format: "png" });
  return { blob: fetch(url).then((r) => r.blob()) };
}
const grab = async (windowId) => (await shoot(windowId)).blob;

function shotBadge(tabId, text) {
  chrome.action.setBadgeBackgroundColor({ color: "#3DDBC0", tabId }).catch(() => {});
  chrome.action.setBadgeText({ text, tabId }).catch(() => {});
}

function friendly(err) {
  const m = String(err && err.message || err || "");
  if (/cannot access|chrome:\/\/|edge:\/\/|about:|extensions gallery|webstore|cannot be scripted|host permission|activeTab|not in effect/i.test(m)) {
    return "The browser doesn't let extensions capture this page (its own pages, the extension store and some PDFs).";
  }
  return m || "The capture stopped.";
}

async function screenshot(tab, mode) {
  if (shooting || !tab || !["full", "visible", "area"].includes(mode)) return;
  shooting = true;
  const rec = { id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), created: Date.now(),
                title: tab.title || "", url: tab.url || "", mode, frames: [], note: "", error: "" };
  let began = false, shotIn = 0;                  // shotIn: the frame that scrolls (0 = the page itself)
  try {
    const ready = await pageReady(tab.id);
    if (!ready && mode !== "visible") {
      rec.note = "This page doesn't let extensions scroll it, so only the visible part was captured.";
      mode = rec.mode = "visible";
    }
    const info = ready ? await toPage(tab.id, { type: "shot-ping" }) : null;
    if (info) { rec.vw = info.w; rec.dpr = info.dpr; }
    if (mode === "area") {
      const rect = await toPage(tab.id, { type: "shot-select" });
      if (!rect) return;                          // Esc: nothing to show
      rec.crop = rect;
      rec.frames.push({ y: 0, blob: await grab(tab.windowId) });
    } else if (mode === "visible") {
      rec.frames.push({ y: 0, blob: await grab(tab.windowId) });
    } else {
      let m = await toPage(tab.id, { type: "shot-begin" });
      began = true;
      Object.assign(rec, { vw: m.vw, dpr: m.dpr, rect: m.rect, inner: m.inner, title: m.title || rec.title });
      if (m.total <= m.view + 4) {                // nothing to scroll here: maybe a frame holds the page
        const f = await scrollingFrame(tab.id);
        if (f) {
          try { if (!(await toPage(tab.id, { type: "shot-ping" }, f.frameId))) throw new Error("no answer"); }
          catch { await chrome.scripting.executeScript({ target: { tabId: tab.id, frameIds: [f.frameId] }, files: ["content.js"] }); }
          const fm = await toPage(tab.id, { type: "shot-begin" }, f.frameId);
          if (fm && fm.total > fm.view + 4) {
            shotIn = f.frameId;
            m = fm;
            // the frame's own scrolling area, moved to where the frame is on the screen
            const x = f.x + fm.rect.x, y = f.y + fm.rect.y;
            rec.rect = { x, y, w: Math.min(fm.rect.w, f.x + f.w - x), h: Math.min(fm.rect.h, f.y + f.h - y) };
            rec.inner = true;
            rec.note = "The page shows its content in a frame: the frame was scrolled and captured.";
          } else if (fm) await toPage(tab.id, { type: "shot-end" }, f.frameId).catch(() => {});
        }
      }
      // Each step is a whole number of screen pixels (with 125 % scaling: a multiple of 4 page pixels), so every
      // screen is drawn exactly like the page itself, and 10 px less than a screen: the next screen covers the
      // last row of the one before (at 125 % that row is only half drawn) and the editor can check the join.
      const unit = [1, 2, 3, 4, 5, 6, 7, 8].find((n) => Math.abs(n * m.dpr - Math.round(n * m.dpr)) < 0.01) || 1;
      const step = Math.max(unit, Math.floor((m.view - 10) / unit) * unit);
      let y = 0, total = m.total, last = -1;
      const pending = [];                         // [scroll position, Blob promise] per screen
      rec.timing = [];
      try {
        for (let i = 0; ; i++) {
          const t0 = Date.now();
          const r = await toPage(tab.id, { type: "shot-scroll", y, index: i }, shotIn);
          if (!r) throw new Error("The page stopped answering.");
          if (!(await chrome.tabs.get(tab.id)).active) throw new Error("You switched tabs, so the capture stopped.");
          if (r.y <= last) break;                 // it doesn't scroll any further
          const t1 = Date.now();
          pending.push([r.y, (await shoot(tab.windowId)).blob]);
          rec.timing.push([t1 - t0, Date.now() - t1]);
          last = r.y;
          total = r.total;
          shotBadge(tab.id, `${Math.min(99, Math.round(((r.y + m.view) / total) * 100))}%`);
          if (r.y + m.view >= total - 1) break;
          if (pending.length >= SHOT_MAX_FRAMES) {
            rec.note = `The page is very long: its first ${pending.length} screens were captured.`;
            total = r.y + m.view;
            break;
          }
          y = (i + 1) * step;
        }
      } finally {
        for (const [y0, blob] of pending) rec.frames.push({ y: y0, blob: await blob.catch(() => null) });
        rec.frames = rec.frames.filter((f) => f.blob);
      }
      rec.total = total;
    }
  } catch (e) {
    rec.error = friendly(e);
  } finally {
    if (shotIn) await toPage(tab.id, { type: "shot-end" }, shotIn).catch(() => {});
    if (began) await toPage(tab.id, { type: "shot-end" }).catch(() => {});
    shotBadge(tab.id, "");
    shooting = false;
  }
  if (!rec.frames.length && !rec.error) return;
  try {
    await ShotDB.put(rec);
    await ShotDB.prune();
  } catch (e) {
    rec.error = `Couldn't keep the screenshot: ${e.message || e}`;
  }
  chrome.tabs.create({ url: chrome.runtime.getURL(`shot.html#${rec.id}`), index: tab.index + 1, openerTabId: tab.id });
}
