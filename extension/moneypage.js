// YDM money, the page side: tells the background when an amount of money is selected (its right-click
// menu then shows the amount in your currencies) and shows the result card next to the selection when
// one of those menu lines is clicked. The card lives in a closed shadow root, like the video button.

(() => {
  if (window.__ydmMoney || typeof Money === "undefined") return;
  window.__ydmMoney = true;

  // ---- what is selected -------------------------------------------------------------------------------
  let last = "", timer = 0;
  // a text box with something selected in it, else null
  function boxSelection() {
    const el = document.activeElement;
    if (!el || !(el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && /^(text|search|tel|url)$/i.test(el.type)))) return null;
    try {
      return el.selectionStart !== el.selectionEnd ? { el, text: el.value.slice(el.selectionStart, el.selectionEnd) } : null;
    } catch { return null; }
  }
  function selectedText() {
    const box = boxSelection();
    if (box) return box.text;
    try { return String(getSelection() || ""); } catch { return ""; }
  }
  function report() {
    clearTimeout(timer);
    const text = selectedText().trim();
    let sel = text && text.length <= 80 ? Money.parse(text) : null;
    if (sel && !sel.currency) sel = null;       // only prices: a plain number shows nothing
    // an empty selection says nothing (another frame may have the selection); other text clears the menu
    const key = sel ? `${sel.amount}|${sel.currency}` : text ? `text:${text.slice(0, 80)}` : "";
    if (!key || key === last) return;
    last = key;
    try {
      chrome.runtime.sendMessage({ type: "money-sel", sel: sel && { amount: sel.amount, currency: sel.currency } })
        .catch(() => {});
    } catch { /* the extension was reloaded: this page's script is an orphan */ }
  }
  document.addEventListener("selectionchange", () => { clearTimeout(timer); timer = setTimeout(report, 90); });
  document.addEventListener("mouseup", () => { clearTimeout(timer); timer = setTimeout(report, 0); }, true);
  document.addEventListener("contextmenu", report, true);

  // ---- the result card --------------------------------------------------------------------------------
  let host = null;
  const close = () => {
    if (!host) return;
    host.remove();
    host = null;
    removeEventListener("keydown", onKey, true);
    removeEventListener("pointerdown", onOutside, true);
    removeEventListener("scroll", onScroll, true);
  };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  const onOutside = (e) => { if (host && !e.composedPath().includes(host)) close(); };
  let scrollFrom = 0;
  const onScroll = () => { if (Math.abs(scrollY - scrollFrom) > 60) close(); };

  function anchor() {                       // where the selection is on screen
    const box = boxSelection();
    if (box) return box.el.getBoundingClientRect();
    try {
      const sel = getSelection();
      if (sel && sel.rangeCount) {
        const r = sel.getRangeAt(0).getBoundingClientRect();
        if (r.width || r.height) return r;
      }
    } catch { /* no selection */ }
    return { left: innerWidth / 2 - 150, right: innerWidth / 2 + 150, top: 80, bottom: 80 };
  }

  async function copy(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* not allowed here */ }
    const t = document.createElement("textarea");
    t.value = text;
    t.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
    document.documentElement.append(t);
    t.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { /* blocked */ }
    t.remove();
    return ok;
  }

  const CSS = `
    * { box-sizing: border-box; }
    .card { position: fixed; z-index: 2147483647; width: 304px; padding: 12px 14px 12px; border-radius: 10px;
      background: #191C20; border: 1px solid #2C3137; box-shadow: 0 14px 36px rgba(0, 0, 0, .5);
      font: 13px "Segoe UI", system-ui, sans-serif; color: #ECE8E1; direction: ltr; text-align: left;
      animation: in .14s ease-out; }
    @keyframes in { from { opacity: 0; transform: translateY(4px); } }
    @media (prefers-reduced-motion: reduce) { .card { animation: none; } }
    .head { display: flex; align-items: center; gap: 8px; color: #969BA2; font-size: 12px; }
    .head svg { width: 15px; height: 15px; color: #3DDBC0; flex: none; }
    .head span { flex: 1; }
    button { all: unset; box-sizing: border-box; cursor: pointer; }
    .x { display: grid; place-items: center; width: 24px; height: 24px; border-radius: 5px; color: #969BA2; }
    .x:hover { background: #22262B; color: #ECE8E1; }
    .x svg { width: 14px; height: 14px; }
    .from { margin-top: 8px; color: #969BA2; font-variant-numeric: tabular-nums; }
    .value { margin-top: 2px; font-size: 24px; font-weight: 600; line-height: 1.2; font-variant-numeric: tabular-nums;
      overflow-wrap: anywhere; }
    .value small { font-size: 15px; font-weight: 600; color: #969BA2; margin-left: 4px; }
    .name { color: #969BA2; font-size: 12px; margin-top: 1px; }
    .rate { margin-top: 8px; padding-top: 8px; border-top: 1px solid #2C3137; color: #969BA2; font-size: 12px;
      font-variant-numeric: tabular-nums; }
    .chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 10px; }
    .chip { height: 26px; padding: 0 9px; border-radius: 13px; border: 1px solid #2C3137; background: #121417;
      font: 600 12px "Segoe UI", system-ui, sans-serif; color: #ECE8E1; display: inline-flex; align-items: center; }
    .chip:hover { border-color: #3A4048; }
    .chip[aria-pressed="true"] { border-color: #FFB547; color: #FFB547; }
    .row { display: flex; gap: 6px; margin-top: 12px; }
    .btn { flex: 1; height: 32px; border-radius: 6px; border: 1px solid #2C3137; background: #22262B;
      display: inline-flex; align-items: center; justify-content: center; gap: 6px; font: 600 12.5px "Segoe UI", system-ui, sans-serif; }
    .btn:hover { border-color: #3A4048; background: #272C32; }
    .btn.primary { background: #FFB547; border-color: #FFB547; color: #1A1408; }
    .btn.primary:hover { background: #FFC266; border-color: #FFC266; }
    .btn svg { width: 15px; height: 15px; }
    button:focus-visible { outline: 2px solid #FFB547; outline-offset: 1px; }
  `;
  const svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
  const ICON = {
    money: '<path d="M4 8.5h13.5M14 5l3.5 3.5L14 12"/><path d="M20 15.5H6.5M10 12l-3.5 3.5L10 19"/>',
    x: '<path d="M6 6l12 12M18 6L6 18"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 5V4H4v12h1"/>',
    open: '<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  };
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function show(msg) {
    close();
    const rates = (msg.rates && msg.rates.rates) || {};
    let to = msg.to;
    host = document.createElement("div");
    host.style.cssText = "all: initial; position: fixed; z-index: 2147483647; top: 0; left: 0;";
    const root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `<style>${CSS}</style><div class="card" role="dialog" aria-label="Money converter"></div>`;
    const card = root.querySelector(".card");
    const when = msg.rates && msg.rates.updated
      ? new Date(msg.rates.updated).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
      : "";
    function render() {
      const v = Money.convert(msg.amount, msg.from, to, rates);
      const plainValue = v === null ? "" : Money.format(v, to, false);
      card.innerHTML = `
        <div class="head">${svg(ICON.money)}<span>Money converter</span>
          <button class="x" title="Close (Esc)" aria-label="Close">${svg(ICON.x)}</button></div>
        <div class="from">${esc(Money.format(msg.amount, msg.from))} =</div>
        <div class="value">${esc(plainValue || "–")}<small>${esc(to)}</small></div>
        <div class="name">${esc(Money.name(to))}</div>
        <div class="rate">${esc(Money.rateText(msg.from, to, rates))}${when ? ` · rates of ${esc(when)}` : msg.rates && msg.rates.source ? "" : " · fixed rate, offline"}</div>
        <div class="chips">${(msg.targets || []).map((c) => `<button class="chip" data-to="${esc(c)}" aria-pressed="${c === to}" title="${esc(Money.name(c))}">${esc(c)}</button>`).join("")}</div>
        <div class="row">
          <button class="btn primary" data-act="copy" title="Copy ${esc(plainValue)}">${svg(ICON.copy)}<span>Copy ${esc(plainValue)}</span></button>
          <button class="btn" data-act="open" title="Open the converter in a tab">${svg(ICON.open)}Converter</button>
        </div>`;
      card.querySelector(".x").addEventListener("click", close);
      card.querySelectorAll(".chip").forEach((b) => b.addEventListener("click", () => { to = b.dataset.to; render(); }));
      card.querySelector('[data-act="copy"]').addEventListener("click", async (e) => {
        const b = e.currentTarget;
        const ok = await copy(plainValue);
        b.innerHTML = ok ? `${svg(ICON.check)}<span>Copied</span>` : "<span>Copy blocked here</span>";
        setTimeout(() => { if (b.isConnected) b.innerHTML = `${svg(ICON.copy)}<span>Copy ${esc(plainValue)}</span>`; }, 1400);
      });
      card.querySelector('[data-act="open"]').addEventListener("click", () => {
        try { chrome.runtime.sendMessage({ type: "money-open", amount: msg.amount, from: msg.from, to }).catch(() => {}); }
        catch { /* orphaned */ }
        close();
      });
    }
    render();
    document.documentElement.append(host);
    // next to the selection: below it, or above when there's no room
    const a = anchor();
    const w = 304, h = card.offsetHeight;
    const left = Math.max(8, Math.min(innerWidth - w - 8, a.left));
    const below = a.bottom + 8;
    const top = below + h <= innerHeight - 8 ? below : Math.max(8, a.top - h - 8);
    card.style.left = `${left}px`;
    card.style.top = `${top}px`;
    scrollFrom = scrollY;
    addEventListener("keydown", onKey, true);
    addEventListener("pointerdown", onOutside, true);
    addEventListener("scroll", onScroll, true);
    card.querySelector('[data-act="copy"]').focus({ preventScroll: true });
  }

  chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
    if (msg.type !== "money-show") return;
    show(msg);
    reply(true);
  });
})();
