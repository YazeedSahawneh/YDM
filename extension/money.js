// YDM money: reads an amount of money out of a bit of text ("100 USD", "$1,299.99", "JD 50", "٢٥٠ دينار"),
// converts between currencies and keeps the exchange rates (fetched at most every few hours, kept in
// storage.local, so the right-click menu works offline with the last rates).
// Used by the background (right-click menu), content.js (what is selected) and exchange.js (the converter
// page). Plain functions, so they run under node too.

const Money = (() => {
  // Currencies pegged to the dollar: right even before the first rates arrive (or with no network at all).
  const PEGS = { USD: 1, JOD: 0.709, SAR: 3.75, AED: 3.6725, QAR: 3.64, BHD: 0.376, OMR: 0.3845 };
  const FAVORITES = ["JOD", "USD", "EUR", "SAR", "AED", "GBP"];
  const MAX_AGE = 6 * 3600e3;                     // rates older than this are fetched again
  const SOURCES = [
    ["open.er-api.com", "https://open.er-api.com/v6/latest/USD", (j) => j && j.result === "success" &&
      { rates: j.rates, updated: (j.time_last_update_unix || 0) * 1000 }],
    ["currency-api (jsDelivr)", "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.json",
      (j) => j && j.usd && { rates: Object.fromEntries(Object.entries(j.usd).map(([k, v]) => [k.toUpperCase(), v])),
                             updated: Date.parse(j.date || "") || 0 }],
  ];

  const ISO = new Set(typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("currency")
    : ["USD", "EUR", "GBP", "JOD", "SAR", "AED", "QAR", "KWD", "BHD", "OMR", "EGP", "IQD", "LBP", "SYP", "TRY",
       "ILS", "JPY", "CNY", "INR", "CAD", "AUD", "CHF", "MAD", "TND", "DZD", "LYD", "RUB", "KRW", "SEK", "NOK", "DKK"]);
  let namer = null;
  try { namer = new Intl.DisplayNames(["en"], { type: "currency" }); } catch { /* old browser */ }
  const name = (code) => { try { return (namer && namer.of(code)) || code; } catch { return code; } };

  // Symbols and words, longest first (so "US$" wins over "$" and "دينار كويتي" over "دينار").
  // The bare ones (dinar, riyal, $) mean the most likely currency for YDM's user; the code is always exact.
  const WORDS = [
    ["US$", "USD"], ["CA$", "CAD"], ["C$", "CAD"], ["AU$", "AUD"], ["A$", "AUD"], ["NZ$", "NZD"], ["HK$", "HKD"],
    ["S$", "SGD"], ["R$", "BRL"], ["MX$", "MXN"], ["CN¥", "CNY"], ["€", "EUR"], ["£", "GBP"], ["¥", "JPY"],
    ["₹", "INR"], ["₩", "KRW"], ["₺", "TRY"], ["₪", "ILS"], ["₽", "RUB"], ["₴", "UAH"], ["₱", "PHP"], ["฿", "THB"],
    ["₫", "VND"], ["₦", "NGN"], ["zł", "PLN"], ["﷼", "SAR"], ["$", "USD"],
    ["canadian dollars", "CAD"], ["canadian dollar", "CAD"], ["australian dollars", "AUD"], ["australian dollar", "AUD"],
    ["kuwaiti dinars", "KWD"], ["kuwaiti dinar", "KWD"], ["bahraini dinar", "BHD"], ["iraqi dinars", "IQD"],
    ["iraqi dinar", "IQD"], ["jordanian dinars", "JOD"], ["jordanian dinar", "JOD"], ["qatari riyals", "QAR"],
    ["qatari riyal", "QAR"], ["omani rials", "OMR"], ["omani rial", "OMR"], ["saudi riyals", "SAR"], ["saudi riyal", "SAR"],
    ["moroccan dirham", "MAD"], ["egyptian pounds", "EGP"], ["egyptian pound", "EGP"], ["lebanese pounds", "LBP"],
    ["lebanese pound", "LBP"], ["turkish lira", "TRY"], ["swiss francs", "CHF"], ["swiss franc", "CHF"],
    ["dollars", "USD"], ["dollar", "USD"], ["bucks", "USD"], ["euros", "EUR"], ["euro", "EUR"], ["pounds", "GBP"],
    ["pound", "GBP"], ["sterling", "GBP"], ["dinars", "JOD"], ["dinar", "JOD"], ["jds", "JOD"], ["jd", "JOD"],
    ["riyals", "SAR"], ["riyal", "SAR"], ["dirhams", "AED"], ["dirham", "AED"], ["dhs", "AED"], ["shekels", "ILS"],
    ["shekel", "ILS"], ["nis", "ILS"], ["lira", "TRY"], ["yen", "JPY"], ["yuan", "CNY"], ["rmb", "CNY"],
    ["rupees", "INR"], ["rupee", "INR"],
    ["دينار أردني", "JOD"], ["دينار اردني", "JOD"], ["دينار كويتي", "KWD"], ["دينار بحريني", "BHD"],
    ["دينار عراقي", "IQD"], ["دينار ليبي", "LYD"], ["دينار تونسي", "TND"], ["دينار جزائري", "DZD"],
    ["ريال سعودي", "SAR"], ["ريال قطري", "QAR"], ["ريال عماني", "OMR"], ["ريال يمني", "YER"],
    ["درهم إماراتي", "AED"], ["درهم اماراتي", "AED"], ["درهم مغربي", "MAD"],
    ["جنيه إسترليني", "GBP"], ["جنيه استرليني", "GBP"], ["جنيه مصري", "EGP"], ["ليرة لبنانية", "LBP"],
    ["ليرة سورية", "SYP"], ["ليرة تركية", "TRY"], ["دولار أمريكي", "USD"], ["دولار امريكي", "USD"],
    ["دولار كندي", "CAD"], ["دولار أسترالي", "AUD"],
    ["دولارات", "USD"], ["دولارا", "USD"], ["دولار", "USD"], ["يورو", "EUR"], ["دنانير", "JOD"], ["دينار", "JOD"],
    ["ريالات", "SAR"], ["ريال", "SAR"], ["دراهم", "AED"], ["درهم", "AED"], ["جنيهات", "EGP"], ["جنيه", "EGP"],
    ["ليرة", "TRY"], ["شيكل", "ILS"], ["شيقل", "ILS"], ["ين", "JPY"], ["يوان", "CNY"],
    ["د.أ", "JOD"], ["د.ك", "KWD"], ["ر.س", "SAR"], ["ر.ق", "QAR"], ["د.إ", "AED"], ["ج.م", "EGP"], ["ل.ل", "LBP"],
  ].map(([w, c]) => [w.toLowerCase(), c]).sort((a, b) => b[0].length - a[0].length);

  const MULT = [["billion", 1e9], ["million", 1e6], ["thousand", 1e3], ["مليار", 1e9], ["مليون", 1e6], ["ألف", 1e3],
                ["الف", 1e3], ["bn", 1e9], ["k", 1e3], ["m", 1e6]];

  // Arabic-Indic and Persian digits, the Arabic decimal and thousands marks, odd spaces and minus signs
  function plain(text) {
    return String(text || "")
      .replace(/[٠-٩]/g, (d) => String(d.charCodeAt(0) - 0x0660))
      .replace(/[۰-۹]/g, (d) => String(d.charCodeAt(0) - 0x06F0))
      .replace(/٫/g, ".").replace(/٬/g, ",")
      .replace(/[    ]/g, " ").replace(/[−‒–]/g, "-")
      .replace(/[‎‏؜]/g, "")
      .replace(/\s+/g, " ").trim();
  }

  // "1,234.56" "1.234,56" "1 234,5" "1'234" "12,5" "0.709" → a number (null if it isn't one)
  function number(s) {
    s = s.replace(/[ '’]/g, "");                    // group spaces and apostrophes
    const dots = (s.match(/\./g) || []).length, commas = (s.match(/,/g) || []).length;
    let t = s;
    if (dots && commas) {
      const dec = s.lastIndexOf(".") > s.lastIndexOf(",") ? "." : ",";
      t = t.split(dec === "." ? "," : ".").join("").replace(dec, ".");
    } else if (commas > 1 || dots > 1) {
      t = t.replace(/[.,]/g, "");
    } else if (commas === 1) {
      t = /^\d{1,3},\d{3}$/.test(t) ? t.replace(",", "") : t.replace(",", ".");
    }
    const n = Number(t);
    return Number.isFinite(n) ? n : null;
  }

  const NUM = /\d{1,3}(?:[ ,.'’]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?/g;
  const LETTER = /[A-Za-z؀-ۿ]/;

  // One amount of money in a short bit of text: { amount, currency (code or ""), text } or null.
  // The currency is the symbol, code or word nearest to the number; "" when there is none (a bare number).
  function parse(input) {
    const raw = plain(input);
    if (!raw || raw.length > 80) return null;
    const glued = (m) => {                        // digits glued to letters (A4, mp3, 2nd, v10) aren't amounts
      if (/[A-Za-z]/.test(raw[m.index - 1] || "")) return true;
      const after = raw.slice(m.index + m[0].length).match(/^[A-Za-z]+/);
      if (!after) return false;
      const w = after[0].toLowerCase();             // …but 2k, 100USD and 50JD are
      return !(MULT.some(([x]) => x === w) || ISO.has(w.toUpperCase()) || WORDS.some(([x]) => x === w));
    };
    const nums = [...raw.matchAll(NUM)].filter((m) => !glued(m));
    if (nums.length !== 1) return null;
    const m = nums[0];
    let amount = number(m[0]);
    if (amount === null) return null;
    let start = m.index, end = m.index + m[0].length;
    if (raw[start - 1] === "-" && !/\d/.test(raw[start - 2] || "")) { amount = -amount; start--; }
    // a multiplier right after the number: 2k, 1.5 million, ٣ مليون
    const tail = raw.slice(end).toLowerCase();
    for (const [w, f] of MULT) {
      const re = new RegExp(`^ ?${w.replace(/\./g, "\\.")}(?![A-Za-z\\u0600-\\u06FF])`);
      const hit = tail.match(re);
      if (hit) { amount *= f; end += hit[0].length; break; }
    }
    // the currency: codes (USD, usd), symbols and words, nearest to the number wins
    const lower = raw.toLowerCase();
    let best = null;
    const consider = (code, at, len) => {
      const gap = at + len <= start ? start - (at + len) : at >= end ? at - end : -1;
      if (gap < 0 || gap > 3) return;              // touching the number, or one space / a colon away
      if (!best || gap < best.gap || (gap === best.gap && len > best.len)) best = { code, gap, len, at };
    };
    for (const cm of raw.matchAll(/(?<![A-Za-z])[A-Za-z]{3}(?![A-Za-z])/g)) {
      const code = cm[0].toUpperCase();
      if (ISO.has(code)) consider(code, cm.index, 3);
    }
    for (const [w, code] of WORDS) {
      let from = 0;
      for (;;) {
        const at = lower.indexOf(w, from);
        if (at < 0) break;
        from = at + 1;
        const before = lower[at - 1] || " ", after = lower[at + w.length] || " ";
        if (LETTER.test(w[0]) && LETTER.test(before) && !/[؀-ۿ]/.test(w[0])) continue;   // "kd" in "kids"
        if (LETTER.test(w[w.length - 1]) && LETTER.test(after)) continue;
        consider(code, at, w.length);
      }
    }
    // the rest of the text must be short: "100 USD", "Price: $5", not a sentence that holds a number
    const cut = best ? [Math.min(start, best.at), Math.max(end, best.at + best.len)] : [start, end];
    const rest = (raw.slice(0, cut[0]) + " " + raw.slice(cut[1])).replace(/[^A-Za-z؀-ۿ]+/g, "");
    if (rest.length > (best ? 14 : 8)) return null;
    return { amount, currency: best ? best.code : "", text: raw.slice(cut[0], cut[1]).trim() };
  }

  function convert(amount, from, to, rates) {
    const a = (rates && rates[from]) || PEGS[from], b = (rates && rates[to]) || PEGS[to];
    if (!a || !b) return null;
    return (amount / a) * b;
  }

  function decimals(code) {
    try { return new Intl.NumberFormat("en", { style: "currency", currency: code }).resolvedOptions().maximumFractionDigits; }
    catch { return 2; }
  }
  // 70.900 JOD, 1,234.56 USD, 0.002431 USD (small results keep four significant digits)
  function format(value, code, withCode = true) {
    if (value === null || value === undefined || !Number.isFinite(value)) return "–";
    const d = decimals(code);
    const opts = Math.abs(value) > 0 && Math.abs(value) < 10 ** -d * 100
      ? { maximumSignificantDigits: 4 } : { minimumFractionDigits: d, maximumFractionDigits: d };
    const s = new Intl.NumberFormat("en-US", opts).format(value);
    return withCode ? `${s} ${code}` : s;
  }
  // one unit, for the "1 USD = 0.709 JOD" line
  function rateText(from, to, rates) {
    const r = convert(1, from, to, rates);
    if (r === null) return "";
    const s = new Intl.NumberFormat("en-US", { maximumSignificantDigits: r >= 100 ? 7 : 5 }).format(r);
    return `1 ${from} = ${s} ${to}`;
  }

  // a small calculator: 100*3, (250+50)/2, 1,250 - 10%, ١٠٠×٣
  function calc(input) {
    const s = plain(input).replace(/[×xX]/g, "*").replace(/[÷:]/g, "/");
    const toks = s.match(/\d[\d ,.'’]*\d(?:[.,]\d+)?|\d+(?:[.,]\d+)?|[-+*/()%]|\S/g) || [];
    let i = 0;
    const peek = () => toks[i];
    const fail = () => { throw new Error("bad"); };
    function atom() {
      const t = toks[i++];
      if (t === "(") { const v = sum(); if (toks[i++] !== ")") fail(); return v; }
      if (t === "-") return -atom();
      if (t === "+") return atom();
      if (t === undefined || !/\d/.test(t)) fail();
      const n = number(t.trim());
      if (n === null) fail();
      if (peek() === "%") { i++; return n / 100; }
      return n;
    }
    function product() {
      let v = atom();
      while (peek() === "*" || peek() === "/") v = toks[i++] === "*" ? v * atom() : v / atom();
      return v;
    }
    function sum() {
      let v = product();
      while (peek() === "+" || peek() === "-") {
        const op = toks[i++];
        const start = i;
        let w = product();
        if (toks[i - 1] === "%" && i === start + 2) w = v * w;      // 200 - 10% = 180, like a pocket calculator
        v = op === "+" ? v + w : v - w;
      }
      return v;
    }
    try {
      if (!toks.length) return null;
      const v = sum();
      return i === toks.length && Number.isFinite(v) ? v : null;
    } catch { return null; }
  }

  // ---- rates ---------------------------------------------------------------------------------------
  // store: { get(key) → Promise<value>, set(key, value) → Promise }. Returns { rates, updated, fetched, source }.
  let memo = null, pending = null;
  async function rates(store, { fetchFn = (typeof fetch === "function" ? fetch : null), force = false } = {}) {
    if (!memo && store) memo = (await store.get("moneyRates")) || null;
    if (!force && memo && Date.now() - memo.fetched < MAX_AGE) return memo;
    if (!pending) {
      pending = (async () => {
        for (const [source, url, read] of SOURCES) {
          try {
            const r = await fetchFn(url, { cache: "no-store", signal: AbortSignal.timeout(8000) });
            if (!r.ok) continue;
            const got = read(await r.json());
            if (!got || !got.rates || !got.rates.EUR) continue;
            const clean = {};
            for (const [k, v] of Object.entries(got.rates)) if (/^[A-Z]{3}$/.test(k) && v > 0) clean[k] = v;
            clean.USD = 1;
            memo = { rates: clean, updated: got.updated || Date.now(), fetched: Date.now(), source };
            if (store) await store.set("moneyRates", memo);
            return memo;
          } catch { /* the next source */ }
        }
        return memo || { rates: { ...PEGS }, updated: 0, fetched: 0, source: "" };
      })().finally(() => { pending = null; });
    }
    return pending;
  }
  const cached = () => memo || { rates: { ...PEGS }, updated: 0, fetched: 0, source: "" };
  // the stored rates without fetching (quick: the right-click menu can't wait for the network)
  async function load(store) {
    if (!memo && store) memo = (await store.get("moneyRates")) || null;
    return cached();
  }
  const stale = () => !memo || Date.now() - memo.fetched >= MAX_AGE;
  const known = (code, r) => !!((r && r.rates && r.rates[code]) || PEGS[code]);

  return { parse, convert, format, rateText, calc, rates, cached, load, stale, known, name, decimals, plain, number,
           FAVORITES, PEGS, ISO, MAX_AGE, _reset: () => { memo = null; pending = null; } };
})();

if (typeof module !== "undefined") module.exports = Money;
