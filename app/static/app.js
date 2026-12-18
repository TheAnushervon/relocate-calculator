"use strict";
/* Релокейт-калькулятор: интерфейс без сборки.
   Правила безопасности: данные пользователя и сервера вставляются только как текст (textContent / createTextNode),
   ссылки проверяются на http(s). */

const TOKEN_KEY = "relocate_token";
const view = document.getElementById("view");
const state = { me: null };

// ---------------------------------------------------------------- утилиты DOM

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  let value;
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "value") value = v; // для select значение ставим после добавления option
    else if (k === "checked") el.checked = !!v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  if (value !== undefined) el.value = value;
  return el;
}

/** Заменяет содержимое элемента. Пустые значения (null, undefined, false) пропускаются:
    встроенный replaceChildren превратил бы null в текст «null». */
function setChildren(el, ...kids) {
  el.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
}

function safeLink(url, text) {
  let ok = false;
  try { const u = new URL(url); ok = u.protocol === "http:" || u.protocol === "https:"; } catch (_) { /* не ссылка */ }
  if (!ok) return h("span", {}, text || url);
  return h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text || url);
}

function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

const nf = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const money = (v) => (v === null || v === undefined ? "—" : `${nf.format(v)} USD`);
const num = (v) => (v === null || v === undefined ? "—" : nf.format(v));
const monthsText = (m) =>
  m === null || m === undefined ? "не достигается при текущих накоплениях" : m === 0 ? "уже готов по деньгам" : `${m} мес.`;
const dateText = (iso) => (iso ? new Date(iso).toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" }) : "—");

const VERDICT = { ready: "Готов", almost: "Почти готов", not_ready: "Не готов" };
const STATUS = { pass: "Хорошо", warn: "Внимание", fail: "Проблема" };
const KIND = { budget: "Бюджет", runway: "Финансовая подушка", entry: "Въезд", legal: "Юридические условия" };
const ENTRY = { visa_free: "Безвиз", evisa: "Электронная виза или виза по прилёту", visa_required: "Нужна виза", citizen: "Гражданин страны", unknown: "Нет данных" };
const KIND_ICON = { budget: "💰", runway: "🛟", entry: "🛂", legal: "⚖️" };
const KIND_SHORT = { budget: "Бюджет", runway: "Подушка", entry: "Въезд", legal: "Право" };
// гражданства, для которых в data/entry_rules.csv есть условия въезда (страны СНГ)
const CITIZENSHIPS = [
  ["AM", "Армения"], ["AZ", "Азербайджан"], ["BY", "Беларусь"], ["KZ", "Казахстан"], ["KG", "Кыргызстан"],
  ["MD", "Молдова"], ["RU", "Россия"], ["TJ", "Таджикистан"], ["TM", "Туркменистан"], ["UZ", "Узбекистан"],
];
/** Флаг-эмодзи по двухбуквенному коду страны. */
const flag = (code) => (/^[A-Z]{2}$/.test(code || "") ? String.fromCodePoint(...[...code].map((c) => 0x1f1a5 + c.charCodeAt(0))) : "🏳️");
const citizenshipName = (code) => (CITIZENSHIPS.find((c) => c[0] === code) || [code, code])[1];
const RESIDENCE = { none: "Нет", student: "Студент", work_permit: "Разрешение на работу", residence_permit: "Вид на жительство" };

/** Заголовок страницы: h1 + короткое пояснение, что здесь делать. */
const pageHead = (title, sub) => h("div", { class: "page-head" }, h("h1", {}, title), sub ? h("p", { class: "muted" }, sub) : null);
const chip = (text) => h("span", { class: "chip static" }, text);

const verdictBadge = (v) => h("span", { class: `badge ${v || "none"}` }, VERDICT[v] || "Нет данных");

// ---------------------------------------------------------------- уведомления и индикатор загрузки

let toastTimer = null;
function toast(message, kind) {
  const t = document.getElementById("toast");
  t.textContent = message;
  t.className = `toast ${kind || ""}`;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 4500);
}

let inflight = 0;
function setBusy(delta) {
  inflight += delta;
  document.getElementById("busy").hidden = inflight <= 0;
}

/** Блокирует кнопку на время действия и меняет её текст; всегда возвращает кнопку в исходное состояние. */
async function withButton(btn, busyText, fn) {
  const original = btn.textContent;
  btn.disabled = true;
  btn.textContent = busyText;
  try { return await fn(); } finally { btn.disabled = false; btn.textContent = original; }
}

// ---------------------------------------------------------------- работа с API

class ApiError extends Error {
  constructor(status, message, fields) { super(message); this.status = status; this.fields = fields || {}; }
}

const FIELD_MESSAGES = {
  missing: () => "Обязательное поле",
  greater_than_equal: (c) => `Не меньше ${c.ge}`,
  greater_than: (c) => `Больше ${c.gt}`,
  less_than_equal: (c) => `Не больше ${c.le}`,
  less_than: (c) => `Меньше ${c.lt}`,
  string_too_short: (c) => (c.min_length === 1 ? "Обязательное поле" : `Не короче ${c.min_length} символов`),
  string_too_long: (c) => `Не длиннее ${c.max_length} символов`,
  decimal_max_places: (c) => `Не больше ${c.decimal_places} знаков после запятой`,
  decimal_max_digits: () => "Слишком большое число",
  decimal_whole_digits: () => "Слишком большое число",
  decimal_parsing: () => "Введите число",
  decimal_type: () => "Введите число",
  int_parsing: () => "Введите целое число",
  int_type: () => "Введите целое число",
  string_pattern_mismatch: () => "Неверный формат",
  literal_error: () => "Недопустимое значение",
  extra_forbidden: () => "Лишнее поле",
  date_from_datetime_parsing: () => "Введите дату",
  date_parsing: () => "Введите дату",
  date_type: () => "Введите дату",
  value_error: (_c, msg) => String(msg || "").replace(/^Value error, /, ""),
};

function parseApiError(status, data) {
  let message;
  const fields = {};
  if (status === 422 && data && Array.isArray(data.detail)) {
    for (const e of data.detail) {
      const field = e.loc && e.loc.length ? String(e.loc[e.loc.length - 1]) : "";
      const text = (FIELD_MESSAGES[e.type] || ((_c, m) => m))(e.ctx || {}, e.msg);
      if (field && !(field in fields)) fields[field] = text;
    }
    message = "Проверьте выделенные поля.";
  } else if (status >= 500) {
    message = "Ошибка на сервере. Данные не сохранены, попробуйте ещё раз.";
  } else if (status === 403) {
    message = "Недостаточно прав для этого действия.";
  } else if (data && typeof data.detail === "string") {
    message = data.detail;
  } else {
    message = `Не удалось выполнить действие (код ${status}).`;
  }
  return new ApiError(status, message, fields);
}

/** Возвращает {status, data}. Бросает ApiError при ошибке. Никогда не сообщает об успехе, если запрос не удался. */
async function apiFull(path, { method = "GET", body, headers = {}, auth = true } = {}) {
  setBusy(+1);
  try {
    const init = { method, headers: { ...headers } };
    const token = localStorage.getItem(TOKEN_KEY);
    if (auth && token) init.headers.Authorization = `Bearer ${token}`;
    if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
    let resp;
    try {
      resp = await fetch(path, init);
    } catch (_) {
      throw new ApiError(0, "Ответ от сервера не получен (нет связи).");
    }
    if (resp.status === 204) return { status: 204, data: null };
    let data = null;
    try { data = await resp.json(); } catch (_) { /* пустой или не JSON */ }
    if (!resp.ok) {
      if (resp.status === 401 && auth) { forceLogout("Сессия истекла. Войдите заново."); }
      throw parseApiError(resp.status, data);
    }
    return { status: resp.status, data };
  } finally {
    setBusy(-1);
  }
}
const api = async (path, opts) => (await apiFull(path, opts)).data;

// ---------------------------------------------------------------- формы

let fieldCounter = 0;
function field({ label, name, hint, input, check }) {
  const id = `f-${name}-${++fieldCounter}`;
  input.id = id;
  input.name = name;
  const err = h("div", { class: "err", id: `err-${id}`, role: "alert" });
  input.setAttribute("aria-describedby", err.id);
  const lab = h("label", { for: id }, label);
  return h("div", { class: `field${check ? " check" : ""}`, "data-field": name },
    check ? [input, lab] : [lab, input], hint ? h("small", { class: "hint" }, hint) : null, err);
}

function setFieldErrors(root, errors) {
  root.querySelectorAll("[data-field]").forEach((box) => {
    const name = box.getAttribute("data-field");
    const input = box.querySelector("input, select");
    const msg = errors && errors[name];
    box.querySelector(".err").textContent = msg || "";
    if (input) { if (msg) input.setAttribute("aria-invalid", "true"); else input.removeAttribute("aria-invalid"); }
  });
}

/** "8 000,5" -> "8000.5"; возвращает null, если это не сумма с копейками. */
function parseMoney(raw) {
  const s = String(raw).trim().replace(/\s+/g, "").replace(",", ".");
  return /^\d{1,10}(\.\d{1,2})?$/.test(s) ? s : null;
}
function parseIntStrict(raw) {
  const s = String(raw).trim();
  return /^\d{1,9}$/.test(s) ? Number(s) : null;
}

const moneyInput = (value) => h("input", { type: "text", inputmode: "decimal", autocomplete: "off", value: value ?? "" });
const textInput = (value, extra) => h("input", { type: "text", autocomplete: "off", value: value ?? "", ...(extra || {}) });
const intInput = (value) => h("input", { type: "text", inputmode: "numeric", autocomplete: "off", value: value ?? "" });
const selectInput = (options, value) =>
  h("select", { value }, options.map(([v, l]) => h("option", { value: v }, l)));
/** Выбор гражданства из списка СНГ; чужой код из старого профиля остаётся в списке с пометкой. */
const citizenshipSelect = (value) => {
  const current = value || "TJ";
  const opts = CITIZENSHIPS.map(([c, n]) => [c, `${n} (${c})`]);
  if (!CITIZENSHIPS.some((c) => c[0] === current)) opts.push([current, `${current} (нет данных о въезде)`]);
  return selectInput(opts, current);
};

// ---------------------------------------------------------------- вход в систему

/** Один способ перехода: смена адреса сама вызывает route() (hashchange); если адрес уже тот же, зовём route() сами.
    Так страница рисуется один раз и не стирает уже введённое. */
function navigate(hash) {
  if (location.hash === hash) route();
  else location.hash = hash;
}

function forceLogout(message) {
  localStorage.removeItem(TOKEN_KEY);
  state.me = null;
  state.cit = null;
  if (message) sessionStorage.setItem("relocate_flash", message);
  navigate("#/login");
}

function pageLogin() {
  renderChrome();
  // сообщение хранится, пока человек не войдёт: страница входа может отрисоваться дважды (сразу и по смене адреса)
  const flash = sessionStorage.getItem("relocate_flash");
  let mode = "login";

  const errorBox = h("div", { class: "form-error", role: "alert" });
  const email = h("input", { type: "email", autocomplete: "email", required: true });
  const password = h("input", { type: "password", autocomplete: "current-password" });
  const submit = h("button", { type: "submit", class: "btn primary" }, "Войти");
  const title = h("h2", {}, "Вход");
  const switcher = h("button", { type: "button", class: "btn link" }, "Нет аккаунта? Зарегистрироваться");
  const passField = field({ label: "Пароль", name: "password", input: password, hint: "Не короче 8 символов" });
  const hintEl = passField.querySelector(".hint");

  function applyMode() {
    const login = mode === "login";
    title.textContent = login ? "Вход" : "Регистрация";
    submit.textContent = login ? "Войти" : "Зарегистрироваться";
    switcher.textContent = login ? "Нет аккаунта? Зарегистрироваться" : "Уже есть аккаунт? Войти";
    password.setAttribute("autocomplete", login ? "current-password" : "new-password");
    hintEl.hidden = login;
    errorBox.textContent = "";
  }

  const form = h("form", { novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    errorBox.textContent = "";
    setFieldErrors(form, {});
    const body = { email: email.value.trim(), password: password.value };
    if (!body.email || !body.password) {
      setFieldErrors(form, { email: body.email ? "" : "Введите email", password: body.password ? "" : "Введите пароль" });
      return;
    }
    await withButton(submit, mode === "login" ? "Входим…" : "Регистрируем…", async () => {
      try {
        if (mode === "register") await api("/auth/register", { method: "POST", body, auth: false });
        const t = await api("/auth/login", { method: "POST", body, auth: false });
        localStorage.setItem(TOKEN_KEY, t.access_token);
        sessionStorage.removeItem("relocate_flash");
        await loadMe();
        navigate("#/overview");
      } catch (err) {
        errorBox.textContent = err.message;
        setFieldErrors(form, err.fields);
      }
    });
  } },
    errorBox,
    h("div", { class: "form-grid" }, field({ label: "Email", name: "email", input: email }), passField),
    h("div", { class: "actions" }, submit, switcher));

  switcher.addEventListener("click", () => { mode = mode === "login" ? "register" : "login"; applyMode(); });
  applyMode();
  setChildren(view,
    h("div", { class: "hero narrow-hero" }, h("p", { class: "lead" }, "🌍 Релокейт-калькулятор"),
      h("p", {}, "Хватит ли денег, виз и условий для переезда? Сравните страны за минуту.")),
    h("div", { class: "card narrow" }, title, flash ? h("div", { class: "notice" }, flash) : null, form));
  email.focus();
}

async function loadMe() {
  state.me = await api("/me");
}

// ---------------------------------------------------------------- оболочка (меню)

const PAGES = [
  ["overview", "Обзор"],
  ["profiles", "Профили"],
  ["assess", "Оценка"],
  ["history", "История"],
  ["compare", "Сравнение"],
  ["countries", "Страны"],
];

function renderChrome() {
  const top = document.getElementById("topbar");
  top.hidden = !state.me;
  if (!state.me) return;
  const current = currentRoute().page;
  setChildren(document.getElementById("nav"), 
    ...PAGES.map(([id, label]) => h("a", { href: `#/${id}`, "aria-current": id === current ? "page" : null }, label)));
  document.getElementById("whoami").textContent = `${state.me.email}${state.me.role === "admin" ? " (admin)" : ""}`;
}

document.getElementById("logout").addEventListener("click", () => forceLogout("Вы вышли из системы."));

// ---------------------------------------------------------------- обзор: всё на одном экране

const SVG_NS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, String(v));
  for (const kid of kids.flat(Infinity)) el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return el;
}

/** Столбики «Сколько остаётся в месяц после жизни и аренды»: зелёный плюс, красный минус. Ширина столбиков в атрибутах SVG. */
function freeMoneyChart(rows) {
  const data = rows.filter((r) => r.has_data);
  const values = data.map((r) => r.free_money_usd);
  const lo = Math.min(0, ...values), hi = Math.max(0, ...values);
  const left = 150, width = 330, rowH = 34, span = hi - lo || 1;
  const whole = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
  const zeroX = left + (-lo / span) * width;
  const bars = data.map((r, i) => {
    const v = r.free_money_usd, w = Math.max(2, (Math.abs(v) / span) * width), y = i * rowH + 6;
    const x = v >= 0 ? zeroX : zeroX - w;
    return [
      svgEl("text", { x: left - 10, y: y + 17, "text-anchor": "end" }, `${flag(r.country_code)} ${r.country_name}`),
      svgEl("rect", { x, y, width: w, height: 22, rx: 5, class: v >= 0 ? "pos" : "neg" }),
      // подпись у отрицательного столбика ставим справа от нулевой линии, чтобы она не налезала на название страны
      svgEl("text", { x: v >= 0 ? x + w + 6 : zeroX + 6, y: y + 17, "text-anchor": "start", class: "val" }, whole.format(Math.round(v))),
    ];
  });
  return svgEl("svg", { class: "chart", viewBox: `0 0 ${left + width + 80} ${data.length * rowH + 12}`, role: "img", "aria-label": "Сколько остаётся в месяц по странам, USD" },
    bars, svgEl("line", { x1: zeroX, x2: zeroX, y1: 0, y2: data.length * rowH + 8, class: "zero" }));
}

async function pageOverview() {
  setChildren(view, h("div", { class: "hero" }, h("h1", {}, "Обзор"), h("p", {}, "Одна страница: выберите профиль и ожидаемый доход, и сразу видно, в какие страны переезд возможен, а в какие пока рано.")),
    h("div", { class: "card" }, "Загрузка…"));
  const profiles = await api("/profiles");
  const hero = h("div", { class: "hero" }, h("h1", {}, "Обзор"),
    h("p", {}, "Одна страница: выберите профиль и ожидаемый доход, и сразу видно, в какие страны переезд возможен, а в какие пока рано."));

  if (!profiles.length) { setChildren(view, hero, quickProfileCard()); return; }

  const profileSel = selectInput(profiles.map((p) => [p.id, p.name]), profiles[0].id);
  const income = moneyInput("3000");
  const slider = h("input", { type: "range", min: "500", max: "10000", step: "100", value: "3000", "aria-label": "Подобрать сумму ползунком" });
  const errorBox = h("div", { class: "form-error", role: "alert" });
  const info = h("div", { class: "chips" });
  const results = h("div");
  const detail = h("div");
  let rows = [], selected = null, seq = 0, timer = null;

  const current = () => profiles.find((p) => String(p.id) === String(profileSel.value));
  const drawInfo = () => {
    const p = current();
    setChildren(info,
      h("span", { class: "chip static" }, `Гражданство: ${citizenshipName(p.citizenship)}`),
      h("span", { class: "chip static" }, `Запас на ${p.target_runway_months} мес.`),
      h("span", { class: "chip static" }, `Сбережения ${money(p.savings_usd)}`));
  };

  function card(r) {
    const name = `${r.country_name} (${r.country_code})`;
    if (!r.has_data) {
      return h("div", { class: "country-card nodata" }, h("div", { class: "top" }, h("span", { class: "name" }, h("span", { class: "flag" }, flag(r.country_code)), name)),
        h("span", { class: "muted" }, "Нет данных: показатели страны ещё не внесены"));
    }
    const target = current().target_runway_months;
    const runwayShown = r.runway_months === null ? target : Math.min(r.runway_months, target);
    const when = r.months_to_ready === null ? "не достигается" : r.months_to_ready === 0 ? "готов по деньгам" : `${r.months_to_ready} мес.`;
    return h("button", { type: "button", class: `country-card ${r.verdict}`, "aria-pressed": String(selected === r.country_id), onclick: () => open(r, true) },
      h("div", { class: "top" }, h("span", { class: "name" }, h("span", { class: "flag" }, flag(r.country_code)), name), verdictBadge(r.verdict)),
      h("div", { class: "metric" }, "Остаётся в месяц", h("b", { class: r.free_money_usd < 0 ? "neg" : "pos" }, money(r.free_money_usd))),
      h("div", {},
        h("div", { class: "metric" }, "Запас сбережений", h("span", {}, r.runway_months === null ? "—" : `${num(r.runway_months)} из ${target} мес.`)),
        h("progress", { class: `bar ${r.statuses.runway || ""}`, max: String(target), value: String(runwayShown), "aria-label": "Запас сбережений относительно цели" })),
      h("div", { class: "metric" }, "До готовности", h("span", {}, when)),
      h("div", { class: "dots" }, ["budget", "runway", "entry", "legal"].map((k) => h("span", { class: `dot ${r.statuses[k] || ""}` }, KIND_SHORT[k]))));
  }

  function draw() {
    const withData = rows.filter((r) => r.has_data);
    setChildren(results,
      withData.length ? h("div", { class: "card" }, h("h2", {}, "Сколько остаётся в месяц, USD"), freeMoneyChart(rows),
        h("p", { class: "muted" }, "После налога, стоимости жизни и аренды в стране. Зелёный: остаётся, красный: не хватает.")) : null,
      h("div", { class: "country-grid" }, rows.map(card)),
      h("p", { class: "muted" }, "Расчёт без сохранения. Нажмите на страну, чтобы увидеть четыре пункта и сохранить оценку."));
  }

  async function load() {
    const m = parseMoney(income.value);
    if (m === null) { errorBox.textContent = "Введите ожидаемый доход числом, до 2 знаков после запятой"; return; }
    errorBox.textContent = "";
    const my = ++seq;
    try {
      const data = await api(`/compare?profile_id=${encodeURIComponent(profileSel.value)}&expected_income_usd=${encodeURIComponent(m)}`);
      if (my !== seq) return;          // пришёл устаревший ответ: пока печатали, запросили новый
      rows = data;
      draw();
      if (selected !== null) { const r = rows.find((x) => x.country_id === selected); if (r && r.has_data) await open(r, false); }
    } catch (err) { if (my === seq) errorBox.textContent = err.message; }
  }
  const schedule = () => { clearTimeout(timer); timer = setTimeout(load, 350); };

  async function open(r, scroll) {
    selected = r.country_id;
    draw();
    const m = parseMoney(income.value);
    if (m === null) return;
    const body = { profile_id: Number(profileSel.value), country_id: r.country_id, expected_income_usd: m };
    let p;
    try { p = await api("/assessments/preview", { method: "POST", body }); } catch (err) { toast(err.message, "error"); return; }
    const saveOut = h("div");
    const saveBtn = h("button", { type: "button", class: "btn primary" }, "Сохранить оценку");
    let key = null;
    saveBtn.addEventListener("click", async () => {
      key = key || uuid();     // при сбое повтор идёт с тем же ключом: сервер не создаст дубль
      await withButton(saveBtn, "Сохраняем…", async () => {
        try {
          const { status, data: a } = await apiFull("/assessments", { method: "POST", body, headers: { "Idempotency-Key": key } });
          key = null;
          setChildren(saveOut, h("div", { class: "notice ok" },
            status === 200 ? `Эта оценка уже была сохранена ранее (оценка №${a.id}). ` : `Оценка сохранена (№${a.id}). `, h("a", { href: "#/history" }, "Открыть историю")));
        } catch (err) {
          if (err.status === 409) key = null;
          setChildren(saveOut, h("div", { class: "form-error", role: "alert" },
            err.status === 0 || err.status >= 500 ? `${err.message} Нажмите «Сохранить оценку» ещё раз: повтор безопасен, дубль не создастся.` : err.message));
        }
      });
    });
    setChildren(detail,
      h("h2", {}, `${flag(r.country_code)} ${r.country_name}: подробности`),
      resultBlock({
        verdict: p.verdict, items: p.items, source: { date: p.indicator_collected_at, url: p.source_url }, entrySource: entrySourceOf(p),
        facts: [
          ["Доход после налога в стране", money(p.net_income_usd)],
          ["Расходы в стране в месяц", money(p.monthly_cost_usd)],
          ["Остаётся в месяц", money(p.free_money_usd)],
          ["Не хватает до целевого запаса", money(p.shortfall_usd)],
          ["До готовности по деньгам", monthsText(p.months_to_ready)],
        ] }),
      h("div", { class: "actions" }, saveBtn), saveOut);
    if (scroll) detail.scrollIntoView?.({ block: "start", behavior: "smooth" });
  }

  profileSel.addEventListener("change", () => { selected = null; setChildren(detail); drawInfo(); load(); });
  income.addEventListener("input", () => { const m = parseMoney(income.value); if (m !== null) slider.value = String(Math.min(10000, Math.max(500, Number(m)))); schedule(); });
  slider.addEventListener("input", () => { income.value = slider.value; schedule(); });

  setChildren(view, hero,
    h("div", { class: "card" }, errorBox,
      h("div", { class: "controls" },
        field({ label: "Профиль", name: "overview_profile", input: profileSel }),
        h("div", { class: "field", "data-field": "overview_income" },
          h("label", { for: "overview-income" }, "Ожидаемый доход в стране, USD в месяц (до налога)"),
          h("div", { class: "income-line" }, income, slider),
          h("div", { class: "err" }))),
      info),
    results, detail);
  income.id = "overview-income";
  drawInfo();
  await load();
}

/** Пустое состояние «Обзора»: профиль создаётся здесь же, без перехода на другую страницу. */
function quickProfileCard() {
  const f = {
    name: textInput("Базовый", { maxlength: 80 }), net_income_usd: moneyInput(""), savings_usd: moneyInput(""), monthly_expenses_usd: moneyInput(""),
    age: intInput(""), citizenship: citizenshipSelect("TJ"),
  };
  const errorBox = h("div", { class: "form-error", role: "alert" });
  const submit = h("button", { type: "submit", class: "btn primary" }, "Создать профиль и посмотреть страны");
  const form = h("form", { novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    errorBox.textContent = "";
    const local = {};
    const body = { name: f.name.value.trim(), citizenship: f.citizenship.value };
    for (const k of ["net_income_usd", "savings_usd", "monthly_expenses_usd"]) {
      const m = parseMoney(f[k].value);
      if (m === null) local[k] = "Введите сумму числом, до 2 знаков после запятой"; else body[k] = m;
    }
    const age = parseIntStrict(f.age.value);
    if (age === null) local.age = "Введите целое число"; else body.age = age;
    if (!body.name) local.name = "Обязательное поле";
    setFieldErrors(form, local);
    if (Object.keys(local).length) { errorBox.textContent = "Проверьте выделенные поля."; return; }
    await withButton(submit, "Создаём…", async () => {
      try {
        await api("/profiles", { method: "POST", body });
        toast("Профиль сохранён", "ok");
        await pageOverview();
      } catch (err) { errorBox.textContent = err.message; setFieldErrors(form, err.fields); }
    });
  } },
    errorBox,
    h("div", { class: "form-grid" },
      field({ label: "Название профиля", name: "name", input: f.name }),
      field({ label: "Доход сейчас, USD в месяц", name: "net_income_usd", input: f.net_income_usd, hint: "После налогов" }),
      field({ label: "Сбережения, USD", name: "savings_usd", input: f.savings_usd }),
      field({ label: "Расходы сейчас, USD в месяц", name: "monthly_expenses_usd", input: f.monthly_expenses_usd }),
      field({ label: "Возраст", name: "age", input: f.age, hint: "От 16 до 100" }),
      field({ label: "Гражданство", name: "citizenship", input: f.citizenship, hint: "От него зависят условия въезда" })),
    h("div", { class: "actions" }, submit));
  return h("div", { class: "card" }, h("h2", {}, "С чего начать"),
    h("p", { class: "muted" }, "Профилей пока нет. Заполните шесть полей, остальное (стаж, языки, запас на 6 месяцев) можно уточнить позже на странице «Профили»."), form);
}

// ---------------------------------------------------------------- профили

async function pageProfiles() {
  const holder = h("div");
  setChildren(view, pageHead("Профили", "Кто переезжает: доход, сбережения, расходы и цель по запасу. Заполняется один раз, потом профиль выбирается на «Обзоре»."), holder);
  let editing = null; // null | "new" | id

  async function refresh() {
    const profiles = await api("/profiles");
    draw(profiles);
  }

  function draw(profiles) {
    const cards = profiles.map((p) => h("article", { class: "profile-card", "aria-label": `Профиль ${p.name}` },
      h("div", { class: "top" }, h("h3", {}, p.name), chip(`${flag(p.citizenship)} ${citizenshipName(p.citizenship)}`)),
      h("dl", { class: "facts compact" }, [
        ["Доход в месяц", money(p.net_income_usd)],
        ["Расходы в месяц", money(p.monthly_expenses_usd)],
        ["Откладываю в месяц", money(p.net_income_usd - p.monthly_expenses_usd)],
        ["Сбережения", money(p.savings_usd)],
      ].map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
      h("div", { class: "chips" }, chip(`Возраст ${p.age}`), chip(`Запас на ${p.target_runway_months} мес.`),
        p.profession ? chip(p.profession) : null),
      h("div", { class: "actions" },
        h("button", { type: "button", class: "btn small", onclick: () => { editing = p; draw(profiles); } }, "Изменить"),
        h("button", { type: "button", class: "btn small danger", "aria-label": `В архив: ${p.name}`, onclick: (e) => archive(p, e.currentTarget) }, "В архив"))));

    setChildren(holder,
      h("div", { class: "actions top-actions" }, h("button", { type: "button", class: "btn primary", onclick: () => { editing = "new"; draw(profiles); } }, "Новый профиль")),
      profiles.length
        ? h("div", { class: "profile-grid" }, cards)
        : h("div", { class: "card" }, h("p", { class: "muted" }, "Профилей пока нет. Создайте первый: он нужен для оценки (или сделайте это сразу на «Обзоре»).")),
      editing ? profileForm(editing === "new" ? null : editing, profiles) : null);
  }

  async function archive(p, btn) {
    if (!confirm(`Перенести профиль «${p.name}» в архив? Сохранённые оценки останутся.`)) return;
    await withButton(btn, "…", async () => {
      try {
        await api(`/profiles/${p.id}`, { method: "DELETE" });
        toast("Профиль перенесён в архив", "ok");
        await refresh();
      } catch (err) { toast(err.message, "error"); }
    });
  }

  function profileForm(existing, profiles) {
    const v = existing || {};
    const f = {
      name: textInput(v.name, { maxlength: 80 }),
      net_income_usd: moneyInput(v.net_income_usd),
      savings_usd: moneyInput(v.savings_usd),
      monthly_expenses_usd: moneyInput(v.monthly_expenses_usd),
      age: intInput(v.age),
      experience_years: intInput(v.experience_years ?? 0),
      profession: textInput(v.profession),
      languages: textInput(v.languages),
      citizenship: citizenshipSelect(v.citizenship),
      residence_status: selectInput(Object.entries(RESIDENCE), v.residence_status || "none"),
      diploma_recognized: h("input", { type: "checkbox", checked: v.diploma_recognized }),
      criminal_record: h("input", { type: "checkbox", checked: v.criminal_record }),
      target_runway_months: intInput(v.target_runway_months ?? 6),
      dependents: intInput(v.dependents ?? 0),
    };
    const errorBox = h("div", { class: "form-error", role: "alert" });
    const submit = h("button", { type: "submit", class: "btn primary" }, "Сохранить профиль");

    const form = h("form", { novalidate: true, class: "card", onsubmit: async (e) => {
      e.preventDefault();
      errorBox.textContent = "";
      const local = {};
      const body = {
        name: f.name.value.trim(),
        profession: f.profession.value.trim() || null,
        languages: f.languages.value.trim() || null,
        citizenship: f.citizenship.value,
        residence_status: f.residence_status.value,
        diploma_recognized: f.diploma_recognized.checked,
        criminal_record: f.criminal_record.checked,
      };
      for (const k of ["net_income_usd", "savings_usd", "monthly_expenses_usd"]) {
        const m = parseMoney(f[k].value);
        if (m === null) local[k] = "Введите сумму числом, до 2 знаков после запятой (например, 2500 или 2500,50)";
        else body[k] = m;
      }
      for (const k of ["age", "experience_years", "target_runway_months", "dependents"]) {
        const n = parseIntStrict(f[k].value);
        if (n === null) local[k] = "Введите целое число";
        else body[k] = n;
      }
      if (!body.name) local.name = "Обязательное поле";
      setFieldErrors(form, local);
      if (Object.keys(local).length) { errorBox.textContent = "Проверьте выделенные поля."; return; }

      await withButton(submit, "Сохраняем…", async () => {
        try {
          await api(existing ? `/profiles/${existing.id}` : "/profiles", { method: existing ? "PUT" : "POST", body });
          toast("Профиль сохранён", "ok");
          editing = null;
          await refresh();
        } catch (err) {
          // форма остаётся с введёнными данными, успех не показываем
          errorBox.textContent = err.message;
          setFieldErrors(form, err.fields);
        }
      });
    } },
      h("h2", {}, existing ? `Профиль: ${existing.name}` : "Новый профиль"),
      errorBox,
      h("div", { class: "form-grid" },
        field({ label: "Название профиля", name: "name", input: f.name, hint: "Например, «Базовый» или «Если найду удалёнку»" }),
        field({ label: "Доход сейчас, USD в месяц", name: "net_income_usd", input: f.net_income_usd, hint: "После налогов" }),
        field({ label: "Сбережения, USD", name: "savings_usd", input: f.savings_usd }),
        field({ label: "Расходы сейчас, USD в месяц", name: "monthly_expenses_usd", input: f.monthly_expenses_usd }),
        field({ label: "Возраст", name: "age", input: f.age, hint: "От 16 до 100" }),
        field({ label: "Стаж, лет", name: "experience_years", input: f.experience_years }),
        field({ label: "Профессия", name: "profession", input: f.profession }),
        field({ label: "Языки", name: "languages", input: f.languages, hint: "Например, ru, en" }),
        field({ label: "Гражданство", name: "citizenship", input: f.citizenship, hint: "От него зависят условия въезда в страну" }),
        field({ label: "Статус пребывания сейчас", name: "residence_status", input: f.residence_status }),
        field({ label: "Запас на сколько месяцев нужен, мес.", name: "target_runway_months", input: f.target_runway_months, hint: "От 1 до 36" }),
        field({ label: "Иждивенцы, человек", name: "dependents", input: f.dependents, hint: "От 0 до 20. Сохраняется в профиле, в расчёт пока не входит" }),
        field({ label: "Диплом признан в стране назначения", name: "diploma_recognized", input: f.diploma_recognized, check: true }),
        field({ label: "Есть судимость", name: "criminal_record", input: f.criminal_record, check: true })),
      h("div", { class: "actions" }, submit,
        h("button", { type: "button", class: "btn", onclick: () => { editing = null; draw(profiles); } }, "Отмена")));
    return form;
  }

  await refresh();
}

// ---------------------------------------------------------------- оценка

function resultBlock({ verdict, facts, items, source, entrySource }) {
  const emoji = { ready: "✅", almost: "⚠️", not_ready: "⛔" }[verdict] || "•";
  return h("div", { class: "card", id: "result" },
    h("div", { class: `verdict ${verdict || ""}` }, h("span", { class: "emoji" }, emoji), h("span", { class: "big" }, "Итог:"), verdictBadge(verdict)),
    h("dl", { class: "facts" }, facts.map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd", {}, v)))),
    h("ul", { class: "items" }, items.map((i) => h("li", { class: i.status },
      h("div", { class: "head" },
        h("span", { class: "kind" }, h("span", { class: "icon" }, KIND_ICON[i.kind] || ""), h("span", { class: "label" }, KIND[i.kind] || i.kind)),
        h("span", { class: `badge ${i.status}` }, STATUS[i.status] || i.status)),
      h("span", { class: "note" }, i.note)))),
    source ? h("p", { class: "muted" }, "Показатели страны на ", source.date, ". Источник: ", safeLink(source.url, "ссылка")) : null,
    entrySource ? h("p", { class: "muted" }, `Условия въезда для гражданства ${citizenshipName(entrySource.citizenship)}${entrySource.date ? ` на ${entrySource.date}` : ""}. Источник: `, safeLink(entrySource.url, "ссылка")) : null);
}

/** Источник условий въезда из снимка сохранённой оценки (у старых оценок его нет). */
const snapEntrySource = (snap) => {
  const e = snap && snap.entry_rule;
  return e && e.source_url ? { url: e.source_url, date: e.collected_at, citizenship: e.citizenship } : null;
};
const entrySourceOf = (r) => (r.entry_source_url ? { url: r.entry_source_url, date: r.entry_collected_at, citizenship: r.entry_citizenship } : null);

async function pageAssess() {
  setChildren(view, pageHead("Оценка", "Подробный расчёт одной страны для выбранного профиля. С сохранением в историю."), h("div", { class: "card" }, "Загрузка…"));
  const [profiles, countries] = await Promise.all([api("/profiles"), api("/countries")]);
  if (!profiles.length) {
    setChildren(view, pageHead("Оценка", "Подробный расчёт одной страны для выбранного профиля. С сохранением в историю."),
      h("div", { class: "card" }, h("p", {}, "Для оценки нужен профиль."), h("a", { class: "btn primary", href: "#/profiles" }, "Создать профиль")));
    return;
  }

  const profileSel = selectInput(profiles.map((p) => [p.id, p.name]), profiles[0].id);
  const countrySel = selectInput(countries.map((c) => [c.id, `${c.name} (${c.code})`]), countries[0]?.id);
  const income = moneyInput("");
  const errorBox = h("div", { class: "form-error", role: "alert" });
  const out = h("div");
  const previewBtn = h("button", { type: "button", class: "btn" }, "Рассчитать (без сохранения)");
  const saveBtn = h("button", { type: "button", class: "btn primary" }, "Рассчитать и сохранить");
  let pending = null; // {sig, key}: ключ идемпотентности живёт, пока не будет успешного сохранения

  const form = h("div", { class: "card" },
    h("h2", {}, "Куда и на каких условиях"),
    errorBox,
    h("div", { class: "form-grid" },
      field({ label: "Профиль", name: "profile_id", input: profileSel }),
      field({ label: "Страна", name: "country_id", input: countrySel }),
      field({ label: "Ожидаемый доход в стране, USD в месяц (до налога)", name: "expected_income_usd", input: income,
        hint: "Сколько, по вашим расчётам, вы будете зарабатывать там" })),
    h("div", { class: "actions" }, previewBtn, saveBtn));

  function read() {
    setFieldErrors(form, {});
    errorBox.textContent = "";
    const m = parseMoney(income.value);
    if (m === null) {
      setFieldErrors(form, { expected_income_usd: "Введите сумму числом, до 2 знаков после запятой" });
      errorBox.textContent = "Проверьте выделенные поля.";
      return null;
    }
    return { profile_id: Number(profileSel.value), country_id: Number(countrySel.value), expected_income_usd: m };
  }

  const show = (node) => { setChildren(out, node); node.scrollIntoView?.({ block: "nearest" }); };

  previewBtn.addEventListener("click", async () => {
    const body = read();
    if (!body) return;
    await withButton(previewBtn, "Считаем…", async () => {
      try {
        const r = await api("/assessments/preview", { method: "POST", body });
        show(h("div", {},
          h("div", { class: "notice" }, "Это расчёт без сохранения: в истории его не будет."),
          resultBlock({
            verdict: r.verdict, items: r.items,
            source: { date: r.indicator_collected_at, url: r.source_url }, entrySource: entrySourceOf(r),
            facts: [
              ["Доход после налога в стране", money(r.net_income_usd)],
              ["Расходы в стране в месяц", money(r.monthly_cost_usd)],
              ["Остаётся в месяц", money(r.free_money_usd)],
              ["Сбережений хватит на", r.runway_months === null ? "расходы нулевые" : `${num(r.runway_months)} мес.`],
              ["Не хватает до целевого запаса", money(r.shortfall_usd)],
              ["До готовности по деньгам", monthsText(r.months_to_ready)],
            ] })));
      } catch (err) {
        setChildren(out);
        errorBox.textContent = err.message;
        setFieldErrors(form, err.fields);
      }
    });
  });

  saveBtn.addEventListener("click", async () => {
    const body = read();
    if (!body) return;
    const sig = JSON.stringify(body);
    // тот же запрос после сбоя повторяется с тем же ключом: сервер не создаст дубль
    if (!pending || pending.sig !== sig) pending = { sig, key: uuid() };
    await withButton(saveBtn, "Сохраняем…", async () => {
      try {
        const { status, data: a } = await apiFull("/assessments", { method: "POST", body, headers: { "Idempotency-Key": pending.key } });
        pending = null;
        const snap = a.indicators_snapshot || {};
        show(h("div", {},
          h("div", { class: "notice ok" },
            status === 200
              ? `Эта оценка уже была сохранена ранее (оценка №${a.id}). Повторный запрос дубль не создал. `
              : `Оценка сохранена (№${a.id}). `,
            h("a", { href: "#/history" }, "Открыть историю")),
          resultBlock({
            verdict: a.verdict, items: a.items,
            source: snap.collected_at ? { date: snap.collected_at, url: snap.source_url } : null, entrySource: snapEntrySource(snap),
            facts: [
              ["Ожидаемый доход", money(a.expected_income_usd)],
              ["Не хватает до целевого запаса", money(a.shortfall_usd)],
              ["До готовности по деньгам", monthsText(a.months_to_ready)],
            ] })));
      } catch (err) {
        // ложного «сохранено» нет, введённые данные остаются на месте
        if (err.status === 409) pending = null;
        setChildren(out);
        if (err.status === 0) {
          // запрос мог дойти до сервера, а ответ потеряться: честно говорим «не знаем» и предлагаем безопасный повтор
          errorBox.textContent = "Ответ не получен, поэтому неизвестно, сохранилась ли оценка. "
            + "Нажмите «Рассчитать и сохранить» ещё раз: повтор безопасен, дубль не создастся.";
        } else if (err.status >= 500) {
          errorBox.textContent = `${err.message} Нажмите «Рассчитать и сохранить» ещё раз: повтор безопасен, дубль не создастся.`;
        } else {
          errorBox.textContent = err.message;
        }
        setFieldErrors(form, err.fields);
      }
    });
  });

  setChildren(view, pageHead("Оценка", "Подробный расчёт одной страны для выбранного профиля. С сохранением в историю."), form, out);
}

// ---------------------------------------------------------------- история

async function pageHistory() {
  setChildren(view, pageHead("История оценок", "Сохранённые оценки: что считали, когда и для какого профиля."), h("div", { class: "card" }, "Загрузка…"));
  const countries = await api("/countries");
  const filter = selectInput([["", "Все страны"], ...countries.map((c) => [c.id, c.name])], "");
  const list = h("div");
  const detail = h("div");

  const PAGE = 50;
  let shown = [];        // оценки, которые уже на экране
  let hasMore = false;   // есть ли ещё (запрашиваем на одну больше страницы, чтобы это узнать)

  function drawList() {
    if (!shown.length) { setChildren(list, h("p", { class: "muted" }, "Сохранённых оценок пока нет.")); return; }
    const rowOf = (r) => h("tr", {},
      h("td", {}, dateText(r.created_at)), h("td", {}, `${flag(r.country_code)} ${r.country_code}`), h("td", {}, verdictBadge(r.verdict)),
      h("td", { class: "num" }, money(r.expected_income_usd)), h("td", { class: "num" }, money(r.shortfall_usd)),
      h("td", {}, monthsText(r.months_to_ready)),
      h("td", {}, h("div", { class: "actions" },
        h("button", { type: "button", class: "btn small", onclick: () => open(r.id) }, "Открыть"),
        h("button", { type: "button", class: "btn small danger", "aria-label": `В архив оценку №${r.id}`, onclick: (e) => archive(r, e.currentTarget) }, "В архив"))));
    const head = h("thead", {}, h("tr", {}, h("th", {}, "Дата"), h("th", {}, "Страна"), h("th", {}, "Итог"),
      h("th", { class: "num" }, "Доход"), h("th", { class: "num" }, "Не хватает"), h("th", {}, "До готовности"), h("th", {}, "")));
    const more = hasMore
      ? h("div", { class: "actions" }, h("button", { type: "button", class: "btn", id: "more", onclick: (e) => withButton(e.currentTarget, "Загружаем…", () => load(true)) }, "Показать ещё"))
      : null;
    setChildren(list, h("div", { class: "table-wrap" }, h("table", {}, head, h("tbody", {}, shown.map(rowOf)))),
      h("p", { class: "muted" }, `Показано оценок: ${shown.length}${hasMore ? " (есть ещё)" : ""}`), more);
  }

  async function load(append = false) {
    const q = new URLSearchParams({ limit: String(PAGE + 1), offset: String(append ? shown.length : 0) });
    if (filter.value) q.set("country_id", filter.value);
    let rows;
    try { rows = await api(`/assessments?${q}`); } catch (err) {
      if (append) { toast(err.message, "error"); return; }   // уже показанное не стираем
      setChildren(list, h("div", { class: "form-error", role: "alert" }, err.message));
      return;
    }
    hasMore = rows.length > PAGE;
    shown = (append ? shown : []).concat(rows.slice(0, PAGE));
    drawList();
  }

  async function open(id) {
    try {
      const a = await api(`/assessments/${id}`);
      const p = a.profile_snapshot || {};
      const ind = a.indicators_snapshot || {};
      setChildren(detail, h("div", {},
        h("h2", {}, `Оценка №${a.id}: ${ind.country ? ind.country.name : ""}`),
        resultBlock({
          verdict: a.verdict, items: a.items,
          source: ind.collected_at ? { date: ind.collected_at, url: ind.source_url } : null, entrySource: snapEntrySource(ind),
          facts: [
            ["Сохранена", dateText(a.created_at)],
            ["Профиль на момент расчёта", p.name || "—"],
            ["Сбережения на момент расчёта", p.savings_usd !== undefined ? money(Number(p.savings_usd)) : "—"],
            ["Ожидаемый доход", money(a.expected_income_usd)],
            ["Не хватает до целевого запаса", money(a.shortfall_usd)],
            ["До готовности по деньгам", monthsText(a.months_to_ready)],
          ] })));
      detail.scrollIntoView?.({ block: "nearest" });
    } catch (err) { toast(err.message, "error"); }
  }

  async function archive(r, btn) {
    if (!confirm(`Перенести оценку №${r.id} в архив?`)) return;
    await withButton(btn, "…", async () => {
      try { await api(`/assessments/${r.id}`, { method: "DELETE" }); setChildren(detail); toast("Оценка перенесена в архив", "ok"); await load(false); }
      catch (err) { toast(err.message, "error"); }
    });
  }

  filter.addEventListener("change", () => load(false));   // не передавать событие в load: оно сошло бы за «показать ещё»
  setChildren(view, pageHead("История оценок", "Сохранённые оценки: что считали, когда и для какого профиля."),
    h("div", { class: "card" }, h("div", { class: "row" }, field({ label: "Показать оценки по стране", name: "country_filter", input: filter })), list),
    detail);
  await load(false);
}

// ---------------------------------------------------------------- сравнение

async function pageCompare() {
  setChildren(view, pageHead("Сравнение стран", "Все страны для одного профиля в таблице: можно сортировать по любому столбцу."), h("div", { class: "card" }, "Загрузка…"));
  const profiles = await api("/profiles");
  if (!profiles.length) {
    setChildren(view, pageHead("Сравнение стран", "Все страны для одного профиля в таблице: можно сортировать по любому столбцу."),
      h("div", { class: "card" }, h("p", {}, "Для сравнения нужен профиль."), h("a", { class: "btn primary", href: "#/profiles" }, "Создать профиль")));
    return;
  }
  const profileSel = selectInput(profiles.map((p) => [p.id, p.name]), profiles[0].id);
  const income = moneyInput("");
  const errorBox = h("div", { class: "form-error", role: "alert" });
  const out = h("div");
  const btn = h("button", { type: "submit", class: "btn primary" }, "Сравнить");
  const rank = { ready: 0, almost: 1, not_ready: 2 };
  let rows = []; let sort = { key: "default", dir: 1 };

  const COLS = [
    ["country_name", "Страна", (r) => r.country_name],
    ["verdict", "Итог", (r) => (r.has_data ? rank[r.verdict] : 9)],
    ["shortfall_usd", "Не хватает", (r) => (r.has_data ? r.shortfall_usd : Infinity)],
    ["months_to_ready", "Месяцев до готовности", (r) => (r.has_data ? (r.months_to_ready === null ? Infinity : r.months_to_ready) : Infinity)],
    ["free_money_usd", "Остаётся в месяц", (r) => (r.has_data ? r.free_money_usd : -Infinity)],
    ["runway_months", "Запас, мес.", (r) => (r.has_data ? (r.runway_months ?? Infinity) : -Infinity)],
  ];

  function headerCell([key, label], i) {
    const active = sort.key === key;
    const arrow = active ? (sort.dir === 1 ? " ▲" : " ▼") : "";
    const toggle = () => { sort = { key, dir: active ? -sort.dir : 1 }; draw(); };
    return h("th", { class: i >= 2 ? "num" : "", "aria-sort": active ? (sort.dir === 1 ? "ascending" : "descending") : "none" },
      h("button", { type: "button", onclick: toggle }, label + arrow));
  }

  function dataRow(r) {
    const name = `${flag(r.country_code)} ${r.country_name} (${r.country_code})`;
    if (!r.has_data) {
      return h("tr", { class: "nodata" }, h("td", {}, name), h("td", { colspan: "6" }, "Нет данных: показатели страны ещё не внесены"));
    }
    return h("tr", { class: `v-${r.verdict}` },
      h("td", {}, name),
      h("td", {}, verdictBadge(r.verdict)),
      h("td", { class: "num" }, money(r.shortfall_usd)),
      h("td", { class: "num" }, r.months_to_ready === null ? "не достигается" : String(r.months_to_ready)),
      h("td", { class: "num" }, money(r.free_money_usd)),
      h("td", { class: "num" }, r.runway_months === null ? "—" : num(r.runway_months)),
      h("td", {}, r.indicator_collected_at));
  }

  function draw() {
    const sorted = [...rows];
    const col = COLS.find((c) => c[0] === sort.key);
    if (col) {
      sorted.sort((a, b) => {
        const x = col[2](a), y = col[2](b);
        return (x < y ? -1 : x > y ? 1 : 0) * sort.dir;
      });
    }
    const head = h("thead", {}, h("tr", {}, COLS.map(headerCell), h("th", {}, "Данные на")));
    const body = h("tbody", {}, sorted.map(dataRow));
    setChildren(out,
      rows.some((r) => r.has_data) ? h("div", { class: "card" }, h("h2", {}, "Сколько остаётся в месяц, USD"), freeMoneyChart(rows)) : null,
      h("div", { class: "card" },
      h("div", { class: "table-wrap" }, h("table", {}, head, body)),
      h("p", { class: "muted" }, "Расчёт без сохранения. Доход в каждой стране принят одинаковым, как вы указали.")));
  }

  const form = h("form", { novalidate: true, class: "card", onsubmit: async (e) => {
    e.preventDefault();
    errorBox.textContent = ""; setFieldErrors(form, {});
    const m = parseMoney(income.value);
    if (m === null) { setFieldErrors(form, { expected_income_usd: "Введите сумму числом, до 2 знаков после запятой" }); errorBox.textContent = "Проверьте выделенные поля."; return; }
    await withButton(btn, "Считаем…", async () => {
      try {
        rows = await api(`/compare?profile_id=${encodeURIComponent(profileSel.value)}&expected_income_usd=${encodeURIComponent(m)}`);
        sort = { key: "default", dir: 1 };
        draw();
      } catch (err) { setChildren(out); errorBox.textContent = err.message; setFieldErrors(form, err.fields); }
    });
  } },
    h("h2", {}, "Все страны сразу"), errorBox,
    h("div", { class: "form-grid" },
      field({ label: "Профиль", name: "profile_id", input: profileSel }),
      field({ label: "Ожидаемый доход, USD в месяц (до налога)", name: "expected_income_usd", input: income, hint: "Один и тот же для всех стран" })),
    h("div", { class: "actions" }, btn));
  setChildren(view, pageHead("Сравнение стран", "Все страны для одного профиля в таблице: можно сортировать по любому столбцу."), form, out);
}

// ---------------------------------------------------------------- страны и показатели

async function pageCountries() {
  setChildren(view, pageHead("Страны и показатели", "Откуда взяты цифры: стоимость жизни, аренда, налог и условия въезда. У каждой страны есть источник и дата."), h("div", { class: "card" }, "Загрузка…"));
  const countries = await api("/countries");
  const latest = await Promise.all(countries.map(async (c) => (await api(`/countries/${c.id}/indicators`))[0] || null));
  const isAdmin = state.me.role === "admin";
  if (!state.cit) state.cit = ((await api("/profiles"))[0] || {}).citizenship || "TJ";
  const entryRules = Object.fromEntries((await api(`/countries/entry-rules?citizenship=${encodeURIComponent(state.cit)}`)).map((e) => [e.country_id, e]));
  const citSel = citizenshipSelect(state.cit);
  citSel.addEventListener("change", () => { state.cit = citSel.value; pageCountries(); });
  const factCard = (c, ind) => {
    if (!ind) {
      return h("article", { class: "fact-card nodata", "aria-label": `Показатели: ${c.name}` },
        h("div", { class: "top" }, h("span", { class: "name" }, h("span", { class: "flag" }, flag(c.code)), `${c.name} (${c.code})`)),
        h("p", { class: "muted" }, "Показатели ещё не внесены"));
    }
    const e = entryRules[c.id];
    const entryText = e && e.mode === "rule"
      ? ENTRY[e.entry_type] + (e.visa_free_days ? `, ${e.visa_free_days} дн.` : "")
      : e && e.mode === "unknown" ? "Нет данных для этого гражданства"
      : ENTRY[ind.entry_type] + (ind.visa_free_days ? `, ${ind.visa_free_days} дн.` : "");
    const entryClass = e && e.mode === "rule" ? (e.entry_type === "visa_required" ? "fail" : e.entry_type === "citizen" || (e.visa_free_days || 0) >= 365 ? "pass" : "warn")
      : e && e.mode === "unknown" ? "warn" : "none";
    return h("article", { class: "fact-card", "aria-label": `Показатели: ${c.name}` },
      h("div", { class: "top" }, h("span", { class: "name" }, h("span", { class: "flag" }, flag(c.code)), `${c.name} (${c.code})`), h("span", { class: "muted" }, ind.collected_at)),
      h("div", { class: "metric" }, "Жизнь в месяц", h("b", {}, money(ind.cost_living_usd))),
      h("div", { class: "metric" }, "Аренда 1-комн.", h("b", {}, money(ind.rent_1br_usd))),
      h("div", { class: "metric" }, "Налог", h("b", {}, `${num(ind.tax_rate_pct)} %`)),
      h("div", { class: "entry-line" }, h("span", { class: `badge ${entryClass}` }, entryText), " ",
        e && e.mode === "rule" && e.source_url ? safeLink(e.source_url, "ист.") : null),
      h("p", { class: "muted src" }, "Цифры: ", safeLink(ind.source_url, "источник")));
  };

  const blocks = [
    pageHead("Страны и показатели", "Откуда взяты цифры: стоимость жизни, аренда, налог и условия въезда. У каждой страны есть источник и дата."),
    h("div", { class: "card" },
      h("div", { class: "row" }, field({ label: "Условия въезда для гражданства", name: "citizenship_view", input: citSel,
        hint: "Данные о въезде есть для гражданств СНГ; это правила для туриста, не право жить и работать" }))),
    h("div", { class: "country-grid" }, countries.map((c, i) => factCard(c, latest[i]))),
    h("p", { class: "muted" }, "Стоимость жизни без аренды и аренда квартиры вне центра, USD в месяц. Налог: упрощённая ставка (для ряда стран середина диапазона, см. README)."),
  ];
  if (isAdmin) blocks.push(indicatorForm(countries), countryForm());
  else blocks.push(h("p", { class: "muted" }, "Вносить и менять показатели может только администратор."));
  setChildren(view, ...blocks);

  function indicatorForm(list) {
    const f = {
      country_id: selectInput(list.map((c) => [c.id, c.name]), list[0]?.id),
      collected_at: h("input", { type: "date", value: new Date().toISOString().slice(0, 10) }),
      cost_living_usd: moneyInput(""), rent_1br_usd: moneyInput(""), avg_net_salary_usd: moneyInput(""),
      tax_rate_pct: moneyInput(""),
      entry_type: selectInput(Object.entries(ENTRY), "visa_free"),
      visa_free_days: intInput(""), min_savings_usd: moneyInput(""), min_income_usd: moneyInput(""),
      note: textInput(""), source_url: textInput("", { placeholder: "https://www.numbeo.com/..." }),
    };
    const errorBox = h("div", { class: "form-error", role: "alert" });
    const submit = h("button", { type: "submit", class: "btn primary" }, "Сохранить показатели");
    const daysField = field({ label: "Срок безвиза, дней", name: "visa_free_days", input: f.visa_free_days });
    const syncDays = () => { daysField.hidden = f.entry_type.value !== "visa_free"; };
    f.entry_type.addEventListener("change", syncDays);

    const form = h("form", { novalidate: true, class: "card", onsubmit: async (e) => {
      e.preventDefault();
      errorBox.textContent = "";
      const local = {};
      const body = { collected_at: f.collected_at.value, entry_type: f.entry_type.value, note: f.note.value.trim() || null, source_url: f.source_url.value.trim() };
      for (const k of ["cost_living_usd", "rent_1br_usd", "avg_net_salary_usd", "tax_rate_pct"]) {
        const m = parseMoney(f[k].value);
        if (m === null) local[k] = "Введите число, до 2 знаков после запятой"; else body[k] = m;
      }
      if (f.min_income_usd.value.trim()) { const m = parseMoney(f.min_income_usd.value); if (m === null) local.min_income_usd = "Введите число"; else body.min_income_usd = m; }
      if (f.min_savings_usd.value.trim()) { const m = parseMoney(f.min_savings_usd.value); if (m === null) local.min_savings_usd = "Введите число"; else body.min_savings_usd = m; }
      if (body.entry_type === "visa_free") {
        const d = parseIntStrict(f.visa_free_days.value);
        if (d === null || d < 1) local.visa_free_days = "Для безвиза укажите срок в днях"; else body.visa_free_days = d;
      }
      if (!body.source_url) local.source_url = "Укажите ссылку на источник";
      setFieldErrors(form, local);
      if (Object.keys(local).length) { errorBox.textContent = "Проверьте выделенные поля."; return; }
      await withButton(submit, "Сохраняем…", async () => {
        try {
          await api(`/countries/${f.country_id.value}/indicators`, { method: "POST", body });
          toast("Показатели сохранены", "ok");
          await pageCountries();
        } catch (err) { errorBox.textContent = err.message; setFieldErrors(form, err.fields); }
      });
    } },
      h("h2", {}, "Добавить показатели страны (администратор)"),
      h("p", { class: "muted" }, "Каждая запись это версия на дату. Источник обязателен: скопируйте ссылку на страницу Numbeo."),
      errorBox,
      h("div", { class: "form-grid" },
        field({ label: "Страна", name: "country_id", input: f.country_id }),
        field({ label: "Дата снятия данных", name: "collected_at", input: f.collected_at }),
        field({ label: "Стоимость жизни одного человека без аренды, USD в месяц", name: "cost_living_usd", input: f.cost_living_usd }),
        field({ label: "Аренда 1-комнатной квартиры вне центра, USD в месяц", name: "rent_1br_usd", input: f.rent_1br_usd }),
        field({ label: "Средняя зарплата после налога, USD в месяц", name: "avg_net_salary_usd", input: f.avg_net_salary_usd }),
        field({ label: "Ставка налога, %", name: "tax_rate_pct", input: f.tax_rate_pct, hint: "Упрощённо, от 0 до 60" }),
        field({ label: "Общее правило въезда (если нет правил по гражданствам)", name: "entry_type", input: f.entry_type }),
        daysField,
        field({ label: "Минимальные сбережения для визы, USD", name: "min_savings_usd", input: f.min_savings_usd, hint: "Если требуется" }),
        field({ label: "Минимальный доход для визы, USD в месяц", name: "min_income_usd", input: f.min_income_usd, hint: "Если требуется; сравнивается с ожидаемым доходом" }),
        field({ label: "Примечание", name: "note", input: f.note }),
        field({ label: "Ссылка на источник", name: "source_url", input: f.source_url })),
      h("div", { class: "actions" }, submit));
    syncDays();
    return form;
  }

  function countryForm() {
    const f = { code: textInput("", { maxlength: 2 }), name: textInput(""), region: textInput("") };
    const errorBox = h("div", { class: "form-error", role: "alert" });
    const submit = h("button", { type: "submit", class: "btn" }, "Добавить страну");
    const form = h("form", { novalidate: true, class: "card", onsubmit: async (e) => {
      e.preventDefault();
      errorBox.textContent = "";
      const body = { code: f.code.value.trim().toUpperCase(), name: f.name.value.trim(), region: f.region.value.trim() || null };
      await withButton(submit, "Добавляем…", async () => {
        try { await api("/countries", { method: "POST", body }); toast("Страна добавлена", "ok"); await pageCountries(); }
        catch (err) { errorBox.textContent = err.message; setFieldErrors(form, err.fields); }
      });
    } },
      h("h2", {}, "Добавить страну (администратор)"), errorBox,
      h("div", { class: "form-grid" },
        field({ label: "Код страны (2 буквы)", name: "code", input: f.code, hint: "Например, AM" }),
        field({ label: "Название", name: "name", input: f.name }),
        field({ label: "Регион", name: "region", input: f.region })),
      h("div", { class: "actions" }, submit));
    return form;
  }
}

// ---------------------------------------------------------------- маршрутизация

const ROUTES = { overview: pageOverview, profiles: pageProfiles, assess: pageAssess, history: pageHistory, compare: pageCompare, countries: pageCountries };

function currentRoute() {
  const m = location.hash.match(/^#\/([a-z]+)/);
  return { page: m ? m[1] : "" };
}

async function route() {
  const { page } = currentRoute();
  if (!localStorage.getItem(TOKEN_KEY)) {
    state.me = null;
    if (page !== "login") { location.hash = "#/login"; return; } // страницу входа нарисует hashchange
    return pageLogin();
  }
  if (!state.me) {
    try { await loadMe(); } catch (err) {
      if (err.status === 401) return; // токен недействителен: уже переадресовали на вход
      // сети нет или сервер не отвечает: пользователь, возможно, всё ещё вошёл, поэтому токен не трогаем
      renderChrome();
      setChildren(view, h("h1", {}, "Не удалось загрузить данные"),
        h("div", { class: "form-error", role: "alert" }, err.message),
        h("button", { type: "button", class: "btn", onclick: route }, "Повторить"));
      return;
    }
  }
  if (page === "login" || !ROUTES[page]) { location.hash = "#/overview"; return; }
  renderChrome();
  try {
    await ROUTES[page]();
  } catch (err) {
    if (err.status === 401) return; // уже переадресовали на вход
    setChildren(view, h("h1", {}, "Не удалось загрузить страницу"), h("div", { class: "form-error", role: "alert" }, err.message),
      h("button", { type: "button", class: "btn", onclick: route }, "Повторить"));
  }
  view.focus({ preventScroll: true });
}

window.addEventListener("hashchange", route);
route();
