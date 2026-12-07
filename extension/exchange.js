// The money converter page: an amount (a small calculator: 250*4, 1,200 - 15%, ١٠٠), from / to, the result,
// and the same amount in "your currencies" (which are also the lines of the right-click menu).
// Rates come from the background (Money.rates: fetched at most every 6 hours, kept in storage.local).

(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ` +
    `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
  const ICON = {
    swap: '<path d="M4 8.5h13.5M14 5l3.5 3.5L14 12"/><path d="M20 15.5H6.5M10 12l-3.5 3.5L10 19"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 5V4H4v12h1"/>',
    refresh: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>',
    x: '<path d="M6 6l12 12M18 6L6 18"/>',
  };
  const DEFAULTS = { moneyOn: true, moneyFrom: "USD", moneyFavorites: Money.FAVORITES, moneyLast: null };
  let prefs = { ...DEFAULTS };
  let R = Money.cached();                 // { rates, updated, fetched, source }
  let from = "USD", to = "JOD";

  let toastTimer = 0;
  function toast(text, bad = false) {
    const t = $("toast");
    t.textContent = text;
    t.classList.toggle("err", bad);
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), 2200);
  }
  const save = (o) => { Object.assign(prefs, o); return chrome.storage.local.set(o).catch(() => {}); };
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function codes() {
    const all = new Set([...Object.keys(R.rates || {}), ...Object.keys(Money.PEGS)]);
    return [...all].filter((c) => /^[A-Z]{3}$/.test(c)).sort();
  }
  const label = (c) => { const n = Money.name(c); return n && n !== c ? `${c} · ${n}` : c; };

  function fillSelect(sel, value, withFavorites = true) {
    const fav = prefs.moneyFavorites.filter((c) => Money.known(c, R));
    const rest = codes().filter((c) => !withFavorites || !fav.includes(c));
    const opt = (c) => `<option value="${c}">${esc(label(c))}</option>`;
    sel.innerHTML = (withFavorites && fav.length
      ? `<optgroup label="Your currencies">${fav.map(opt).join("")}</optgroup><optgroup label="All currencies">` : "")
      + rest.map(opt).join("") + (withFavorites && fav.length ? "</optgroup>" : "");
    if (value && !sel.querySelector(`option[value="${value}"]`)) sel.insertAdjacentHTML("afterbegin", opt(value));
    sel.value = value;
  }
  function fillAll() {
    fillSelect($("from"), from);
    fillSelect($("to"), to);
    fillSelect($("moneyFrom"), prefs.moneyFrom, false);
    const add = $("add");
    add.innerHTML = `<option value="">Add a currency…</option>` + codes().filter((c) => !prefs.moneyFavorites.includes(c))
      .map((c) => `<option value="${c}">${esc(label(c))}</option>`).join("");
  }

  function amountValue() {
    const raw = $("amount").value;
    const v = Money.calc(raw);
    if (v !== null) return v;
    const p = Money.parse(raw);             // "100 USD" pasted in: take the number (and the currency)
    return p ? p.amount : null;
  }

  function render() {
    const raw = $("amount").value.trim();
    const amount = amountValue();
    $("amount").classList.toggle("bad", !!raw && amount === null);
    const isSum = amount !== null && /[-+*/×÷()%]/.test(raw.replace(/^-/, ""));
    $("sum").textContent = isSum ? `= ${Money.format(amount, from, false)}` : raw && amount === null ? "Not a number" : "";
    const v = amount === null ? null : Money.convert(amount, from, to, R.rates);
    $("fromLine").textContent = amount === null ? "" : `${Money.format(amount, from)} =`;
    $("value").innerHTML = v === null ? "–" : `${esc(Money.format(v, to, false))}<small>${esc(to)}</small>`;
    $("toName").textContent = Money.name(to);
    const back = Money.rateText(to, from, R.rates);
    $("rate").textContent = Money.convert(1, from, to, R.rates) === null
      ? "No rate for this pair yet: connect to the internet and press Refresh."
      : `${Money.rateText(from, to, R.rates)}   ·   ${back}`;
    $("copy").disabled = v === null;
    $("copy").innerHTML = `${svg(ICON.copy)}Copy`;
    renderList(amount);
    save({ moneyLast: { amount: raw, from, to } });
  }

  function renderList(amount) {
    const list = $("list");
    list.innerHTML = "";
    prefs.moneyFavorites.forEach((c) => {
      const line = document.createElement("div");
      line.className = "line" + (c === to ? " on" : "") + (c === from ? " from" : "");
      const v = amount === null ? null : Money.convert(amount, from, c, R.rates);
      line.innerHTML = `<button class="pick" title="Convert into ${esc(c)}"><span class="code">${esc(c)}</span>
        <span class="nm">${esc(Money.name(c))}</span>
        <span class="v">${v === null ? "–" : esc(Money.format(v, c, false))}</span></button>
        <button class="rm" title="Take ${esc(c)} off your currencies" aria-label="Remove ${esc(c)}">${svg(ICON.x)}</button>`;
      line.querySelector(".pick").addEventListener("click", () => {
        if (c === from) { from = to; }
        to = c;
        $("from").value = from;
        fillSelect($("to"), to);
        render();
      });
      line.querySelector(".rm").addEventListener("click", () => {
        save({ moneyFavorites: prefs.moneyFavorites.filter((x) => x !== c) }).then(() => { fillAll(); render(); });
      });
      list.append(line);
    });
    if (!prefs.moneyFavorites.length) list.innerHTML = `<div class="muted small">Add the currencies you use.</div>`;
  }

  function meta() {
    const when = R.updated ? new Date(R.updated).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "";
    $("meta").textContent = R.source ? `Rates of ${when}` : "Offline: only the currencies fixed to the dollar";
    $("source").textContent = R.source
      ? `Rates from ${R.source}, updated ${when}; YDM fetches them again after 6 hours. Dinar, riyal, dirham and ` +
        "the other currencies fixed to the dollar work offline too."
      : "No rates yet: YDM fetches them when you're online. Dinar, riyal, dirham and the other currencies fixed " +
        "to the dollar work already.";
  }

  async function loadRates(force = false) {
    const b = $("refresh");
    b.classList.add("busy");
    b.disabled = true;
    const before = R.fetched;
    try {
      const got = await chrome.runtime.sendMessage({ type: "money-rates", force });
      if (got && got.rates) R = got;
    } catch {
      try { R = await Money.rates({ get: async (k) => (await chrome.storage.local.get(k))[k],
                                    set: (k, v) => chrome.storage.local.set({ [k]: v }) }, { force }); }
      catch { /* keep what we have */ }
    }
    b.classList.remove("busy");
    b.disabled = false;
    if (force) toast(R.fetched > before ? "Rates updated" : "Couldn't reach the rates service: showing the last rates", R.fetched <= before);
    meta();
    fillAll();
    render();
  }

  async function start() {
    $("refresh").innerHTML = `${svg(ICON.refresh)}Refresh`;
    $("swap").innerHTML = svg(ICON.swap);
    prefs = { ...DEFAULTS, ...(await chrome.storage.local.get(DEFAULTS)) };
    if (!Array.isArray(prefs.moneyFavorites)) prefs.moneyFavorites = [...Money.FAVORITES];
    const q = new URLSearchParams(location.hash.slice(1));
    const last = prefs.moneyLast || {};
    from = q.get("from") || last.from || prefs.moneyFrom || "USD";
    to = q.get("to") || last.to || prefs.moneyFavorites.find((c) => c !== from) || "EUR";
    if (to === from) to = prefs.moneyFavorites.find((c) => c !== from) || (from === "USD" ? "EUR" : "USD");
    $("amount").value = q.get("amount") || last.amount || "100";
    $("moneyOn").checked = prefs.moneyOn;
    try { R = await chrome.runtime.sendMessage({ type: "money-rates" }) || R; } catch { /* below */ }
    meta();
    fillAll();
    render();
    if (Money.convert(1, from, to, R.rates) === null || !R.source) loadRates();

    $("amount").addEventListener("input", () => {
      const p = Money.parse($("amount").value);           // typing "50 EUR" sets From
      if (p && p.currency && p.currency !== from && Money.known(p.currency, R)) { from = p.currency; $("from").value = from; }
      render();
    });
    $("from").addEventListener("change", (e) => { from = e.target.value; render(); });
    $("to").addEventListener("change", (e) => { to = e.target.value; render(); });
    $("swap").addEventListener("click", () => {
      [from, to] = [to, from];
      fillSelect($("from"), from);
      fillSelect($("to"), to);
      render();
    });
    $("copy").addEventListener("click", copyResult);
    $("refresh").addEventListener("click", () => loadRates(true));
    $("add").addEventListener("change", (e) => {
      const c = e.target.value;
      if (!c) return;
      save({ moneyFavorites: [...prefs.moneyFavorites, c] }).then(() => { fillAll(); render(); toast(`${c} added`); });
    });
    $("moneyOn").addEventListener("change", (e) => save({ moneyOn: e.target.checked }));
    $("moneyFrom").addEventListener("change", (e) => save({ moneyFrom: e.target.value }));
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c" && !String(getSelection()) &&
          !(document.activeElement && document.activeElement.selectionStart !== document.activeElement.selectionEnd)) {
        e.preventDefault();
        copyResult();
      }
    });
    chrome.storage.onChanged.addListener((c) => {
      if (c.moneyRates && c.moneyRates.newValue) { R = c.moneyRates.newValue; meta(); fillAll(); render(); }
    });
    $("amount").focus();
    $("amount").select();
  }

  async function copyResult() {
    const amount = amountValue();
    const v = amount === null ? null : Money.convert(amount, from, to, R.rates);
    if (v === null) return;
    const text = Money.format(v, to, false);
    try {
      await navigator.clipboard.writeText(text);
      toast(`Copied ${text}`);
    } catch { toast("The browser didn't allow copying", true); }
  }

  start();
})();
