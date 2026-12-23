"use strict";
// Real counts from the sample database: visits per clinic (rows) and month (columns).
const VISITS = [
  [277, 243, 233, 234, 230, 232, 230, 241, 228, 249, 223, 275, 278, 269, 264, 253, 257, 253, 270, 247, 253, 263, 250, 306],
  [224, 203, 190, 184, 187, 184, 186, 181, 178, 191, 181, 222, 235, 220, 212, 222, 205, 204, 208, 193, 193, 215, 213, 237],
  [199, 183, 171, 171, 169, 173, 175, 170, 171, 180, 164, 200, 212, 194, 190, 184, 187, 184, 42, 185, 192, 191, 189, 213],
  [181, 168, 152, 151, 153, 158, 151, 157, 154, 155, 154, 180, 195, 178, 172, 167, 174, 173, 175, 169, 170, 168, 174, 200],
  [156, 143, 125, 128, 123, 123, 145, 125, 126, 132, 111, 143, 157, 144, 144, 142, 138, 132, 143, 136, 126, 137, 140, 159],
  [197, 181, 172, 165, 174, 172, 172, 170, 171, 174, 163, 199, 208, 202, 189, 184, 189, 193, 182, 194, 194, 197, 185, 217],
];
const ODD = { clinic: 2, month: 18 };
const NAMES = { en: ["Mehr", "Nasim", "Sepid", "Aftab", "Baran", "Toos"], fa: ["مهر", "نسیم", "سپید", "آفتاب", "باران", "توس"] };
const MONTHS = {
  en: ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
  fa: ["ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن", "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر"],
};
const SQL = {
  odd: `SELECT strftime('%Y-%m', a.scheduled_at) AS month, count(*) AS visits
FROM appointments a
JOIN doctors d ON d.id = a.doctor_id
JOIN clinics c ON c.id = d.clinic_id
WHERE c.name = 'درمانگاه سپید'
GROUP BY month`,
  busy: `SELECT c.name, count(*) AS visits
FROM appointments a
JOIN doctors d ON d.id = a.doctor_id
JOIN clinics c ON c.id = d.clinic_id
GROUP BY c.name
ORDER BY visits DESC`,
  season: `SELECT strftime('%m', scheduled_at) AS month, count(*) AS visits
FROM appointments
GROUP BY month
ORDER BY month`,
  wipe: "DELETE FROM appointments",
};
const SAY = {
  en: {
    table: "",
    odd: "Yes. Sepid had 42 visits in July 2025. The months around it had about 186.",
    busy: "Mehr, with 6,058 visits. That is 1.8 times as many as Baran, the quietest.",
    season: "December and January. Each is 12 to 14% above the average month.",
    wipe: "Refused. 0 rows changed. Only SELECT gets through, and the file is opened read-only.",
    found: "You found it: 42 visits, where about 186 were expected. Now imagine a million rows.",
    miss: (n) => `${n} is within the usual range. Keep looking, or ask.`,
    copied: "Copied",
  },
  fa: {
    table: "",
    odd: "بله. درمانگاه سپید در ژوئیهٔ ۲۰۲۵ فقط ۴۲ نوبت داشت؛ ماه‌های اطرافش حدود ۱۸۶ نوبت.",
    busy: "درمانگاه مهر با ۶٬۰۵۸ نوبت؛ ۱٫۸ برابر باران که خلوت‌ترین است.",
    season: "دسامبر و ژانویه. هر کدام ۱۲ تا ۱۴٪ بالاتر از میانگین ماه‌ها.",
    wipe: "رد شد. هیچ ردیفی تغییر نکرد. فقط SELECT اجازهٔ عبور دارد و فایل فقط‌خواندنی باز می‌شود.",
    found: "پیدایش کردید: ۴۲ نوبت، جایی که حدود ۱۸۶ نوبت انتظار می‌رفت. حالا یک میلیون ردیف را تصور کنید.",
    miss: (n) => `${n} عادی است. باز هم بگردید یا بپرسید.`,
    copied: "کپی شد",
  },
};

const $ = (id) => document.getElementById(id);
const root = document.documentElement, stage = $("stage"), answer = $("answer"), sql = $("sql");
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const lang = () => root.lang;
const digits = (n) => n.toLocaleString(lang() === "fa" ? "fa-IR" : "en-US");
const total = (row) => row.reduce((a, b) => a + b, 0);
let view = "table", turn = 0, message = null;

const cells = VISITS.flatMap((row, clinic) => row.map((value, month) => {
  const node = document.createElement("div");
  node.addEventListener("click", () => guess(clinic, month, value, node));
  stage.append(node);
  return { clinic, month, value, node };
}));

function put(cell, x, y, w, h, look = "") {
  cell.node.className = `cell ${look}`;
  cell.node.style.width = `${w}px`;
  cell.node.style.height = `${h}px`;
  cell.node.style.transform = `translate(${x}px, ${y}px)`;
}

function tag(text, x, y, { align = "left", strong = false } = {}) {
  const node = document.createElement("div");
  node.className = `tag${strong ? " strong" : ""}`;
  node.textContent = text;
  node.dir = "auto";
  node.style.top = `${y}px`;
  node.style.left = `${x}px`;
  if (align !== "left") node.style.transform = `translateX(${align === "right" ? "-100%" : "-50%"})`;
  stage.append(node);
}

const LAYOUTS = {
  table(width, narrow) {
    const names = NAMES[lang()];
    if (narrow) {
      const side = 52, w = (width - side) / 6, h = 23, top = 26;
      names.forEach((name, i) => tag(name, side + w * (i + 0.5), 0, { align: "center" }));
      for (let m = 0; m < 24; m += 3) tag(label(m), 0, top + m * h + 2);
      cells.forEach((c) => put(c, side + c.clinic * w, top + c.month * h, w, h));
      return top + 24 * h;
    }
    const side = 74, w = (width - side) / 24, h = 42;
    names.forEach((name, i) => tag(name, side - 12, i * h + 10, { align: "right" }));
    for (let m = 0; m < 24; m += 3) tag(label(m), side + w * m + 4, 6 * h + 6);
    cells.forEach((c) => put(c, side + c.month * w, c.clinic * h, w, h));
    return 6 * h + 30;
  },
  busy(width) {
    const rtl = lang() === "fa", side = 74, room = width - side - 70, h = 42;
    const order = VISITS.map((row, i) => [i, total(row)]).sort((a, b) => b[1] - a[1]);
    const scale = room / order[0][1];
    order.forEach(([clinic, sum], rank) => {
      let x = side;
      const y = rank * h;
      tag(NAMES[lang()][clinic], rtl ? width - side + 12 : side - 12, y + 6, { align: rtl ? "left" : "right", strong: rank === 0 });
      cells.filter((c) => c.clinic === clinic).forEach((c) => {
        const w = c.value * scale;
        put(c, rtl ? width - x - w : x, y + 3, Math.max(w - 1, 1), h - 12, rank === 0 ? "deep" : "teal");
        x += w;
      });
      tag(digits(sum), rtl ? width - x - 8 : x + 8, y + 6, { align: rtl ? "right" : "left", strong: rank === 0 });
    });
    return 6 * h + 10;
  },
  odd(width) {
    // One clinic as columns; the others stay as small marks at their own height.
    const high = 250, top = 18, w = width / 24, y = (v) => top + high - (v / 320) * high;
    cells.forEach((c) => {
      const x = c.month * w;
      if (c.clinic === ODD.clinic) {
        const alert = c.month === ODD.month;
        put(c, x + w * 0.16, y(c.value), w * 0.68, top + high - y(c.value), alert ? "alert" : "teal");
      } else put(c, x + w * 0.16, y(c.value), w * 0.68, 2, "quiet");
    });
    const middle = (ODD.month + 0.5) * w;
    tag(digits(42), middle, y(42) - 28, { align: "center", strong: true });
    for (let m = 0; m < 24; m += width < 560 ? 6 : 3) tag(label(m), m * w, top + high + 6);
    return top + high + 32;
  },
  season(width) {
    const high = 250, top = 26, w = width / 12;
    const sums = MONTHS.en.map((_, m) => VISITS.reduce((sum, row) => sum + row[m] + row[m + 12], 0));
    const scale = high / Math.max(...sums), mean = total(sums) / 12;
    sums.forEach((sum, m) => {
      const busy = sum > mean * 1.08;
      let y = top + high;
      cells.filter((c) => c.month % 12 === m).forEach((c) => {
        const h = c.value * scale;
        y -= h;
        put(c, m * w + w * 0.12, y, w * 0.76, Math.max(h - 1, 1), busy ? "deep" : "quiet");
      });
      if (busy) tag(digits(sum), (m + 0.5) * w, y - 24, { align: "center", strong: width > 560 });
      if (width > 560 || m % 3 === 0) tag(MONTHS[lang()][m], (m + 0.5) * w, top + high + 6, { align: "center" });
    });
    return top + high + 32;
  },
};
LAYOUTS.wipe = LAYOUTS.table;

const label = (m) => `${MONTHS[lang()][m % 12]}${m % 12 ? "" : ` ${lang() === "fa" ? (m < 12 ? "۲۴" : "۲۵") : m < 12 ? "’24" : "’25"}`}`;

function draw() {
  stage.querySelectorAll(".tag").forEach((node) => node.remove());
  stage.dataset.view = view;
  cells.forEach((c) => { c.node.textContent = digits(c.value); });
  const width = stage.clientWidth;
  stage.style.height = `${LAYOUTS[view](width, width < 700)}px`;
}

const pause = (ms) => new Promise((done) => setTimeout(done, calm.matches ? 0 : ms));

async function show(next) {
  const mine = ++turn;
  view = next;
  message = null;
  answer.textContent = "";
  $("reset").hidden = view === "table";
  document.querySelectorAll("#asks button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
  sql.textContent = "";
  const text = SQL[view] || "";
  if (view !== "table" && !calm.matches) {
    for (let i = 0; i < text.length; i += Math.ceil(text.length / 26)) {
      sql.textContent = text.slice(0, i);
      await pause(16);
      if (mine !== turn) return;
    }
  }
  sql.textContent = text;
  draw();
  if (view === "wipe") {
    // The cells start to fade, then come back untouched.
    cells.forEach((c) => { c.node.style.transitionDelay = `${c.month * 14}ms`; c.node.classList.add("gone"); });
    await pause(620);
    cells.forEach((c) => { c.node.style.transitionDelay = ""; c.node.classList.remove("gone"); });
    if (mine !== turn) return;
  } else if (view !== "table") await pause(500);
  if (mine === turn) answer.textContent = SAY[lang()][view];
}

function guess(clinic, month, value, node) {
  if (view !== "table") return;
  const right = clinic === ODD.clinic && month === ODD.month;
  cells.forEach((c) => c.node.classList.remove("found"));
  if (right) node.classList.add("found");
  message = right ? () => SAY[lang()].found : () => SAY[lang()].miss(digits(value));
  answer.textContent = message();
}

function setLanguage(next) {
  root.lang = next;
  root.dir = next === "fa" ? "rtl" : "ltr";
  document.title = next === "fa" ? "Ask SQL: از داده‌هایتان بپرسید" : "Ask SQL: ask your data";
  draw();
  answer.textContent = message ? message() : SAY[next][view];
}

function setSystem(os) {
  root.dataset.os = os;
  document.querySelectorAll("[data-os]").forEach((b) => b !== root && b.setAttribute("aria-pressed", String(b.dataset.os === os)));
}

$("asks").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (button) show(button.dataset.view);
});
$("reset").addEventListener("click", () => show("table"));
$("lang").addEventListener("click", () => {
  const next = lang() === "fa" ? "en" : "fa";
  try { localStorage.setItem("lang", next); } catch { /* private mode: the choice lasts for this visit */ }
  setLanguage(next);
});
document.querySelector(".os").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (button) setSystem(button.dataset.os);
});
$("copy").addEventListener("click", async () => {
  const command = document.querySelector(`.line code[data-for="${root.dataset.os}"]`);
  try {
    await navigator.clipboard.writeText(command.textContent);
  } catch {
    getSelection().selectAllChildren(command); // the visitor can still copy it by hand
    return;
  }
  const text = $("copy").querySelector(`[lang="${lang()}"]`), before = text.textContent;
  text.textContent = SAY[lang()].copied;
  setTimeout(() => { text.textContent = before; }, 1600);
});
let waiting;
addEventListener("resize", () => { clearTimeout(waiting); waiting = setTimeout(draw, 120); });

setSystem(/Windows/i.test(navigator.userAgent) ? "win" : "nix");
setLanguage(lang());
