"use strict";

const CHAINS = {
  silpo: "Сільпо", atb: "АТБ", novus: "Novus", metro: "METRO", auchan: "Auchan",
  tavriav: "Таврія В", megamarket: "MegaMarket", ekomarket: "ЕКО маркет", ultramarket: "Ultramarket",
  zaraz: "Zaraz", torba: "Torba", cosmos: "Космос", vostorg: "Восторг", kharkiv: "Харків",
  chudomarket: "Чудо Маркет", epicentr: "Епіцентр", ideal: "Ideal", onde: "Onde", grono: "Grono",
  winetime: "WineTime", okwine: "OKWINE", alcohub: "AlcoHub",
};

// City centres used when the user picks a city instead of sharing their location.
const CITIES = {
  "Київ": [50.4501, 30.5234], "Львів": [49.8397, 24.0297], "Одеса": [46.4825, 30.7233],
  "Дніпро": [48.4647, 35.0462], "Харків": [49.9935, 36.2304], "Запоріжжя": [47.8388, 35.1396],
  "Вінниця": [49.2331, 28.4682], "Житомир": [50.2547, 28.6587], "Полтава": [49.5883, 34.5514],
  "Чернігів": [51.4982, 31.2893], "Черкаси": [49.4444, 32.0598], "Суми": [50.9077, 34.7981],
  "Рівне": [50.6199, 26.2516], "Луцьк": [50.7472, 25.3254], "Тернопіль": [49.5535, 25.5948],
  "Івано-Франківськ": [48.9226, 24.7111], "Чернівці": [48.2915, 25.9403], "Ужгород": [48.6208, 22.2879],
  "Хмельницький": [49.4229, 26.9871], "Кропивницький": [48.5079, 32.2623], "Миколаїв": [46.9750, 31.9946],
  "Херсон": [46.6354, 32.6169], "Кривий Ріг": [47.9105, 33.3918], "Біла Церква": [49.7968, 30.1311],
  "Бровари": [50.5110, 30.7909], "Ірпінь": [50.5218, 30.2506], "Бориспіль": [50.3527, 30.9550],
};

const FLAG_TEXT = {
  suspicious_discount: "Дуже велика знижка: перевірте ціну на сайті перед поїздкою",
  inflated_old_price: "Сумнівна знижка: «стара» ціна вища за звичайну ціну цього товару в інших мережах",
  cheaper_than_market: "Дешевше за звичайну ціну в інших мережах, хоча акцію не заявлено: перевірте перед поїздкою",
  bad_promo_date: "Не вдалося прочитати дату закінчення акції",
};
const UNIT = { kg: "кг", l: "л" };

const PAGE = 40;
const $ = (id) => document.getElementById(id);
const state = {
  products: [], product: null, data: null, cache: {}, here: null, hereLabel: "", shown: PAGE,
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const money = (v) => v.toFixed(2).replace(".", ",") + " грн";

function ago(iso) {
  if (!iso) return "невідомо";
  const min = Math.round((Date.now() - new Date(iso)) / 60000);
  if (min < 2) return "щойно";
  if (min < 60) return `${min} хв тому`;
  const h = Math.round(min / 60);
  if (h < 48) return `${h} год тому`;
  return `${Math.round(h / 24)} дн тому`;
}
const dateUa = (iso) => new Date(iso).toLocaleDateString("uk-UA", { day: "2-digit", month: "2-digit" });

function km(a, b) {
  const R = 6371, rad = Math.PI / 180;
  const dLat = (b[0] - a[0]) * rad, dLng = (b[1] - a[1]) * rad;
  const x = Math.sin(dLat / 2) ** 2 + Math.cos(a[0] * rad) * Math.cos(b[0] * rad) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(x));
}

// The data file stores item fields once ("items") and store ids once ("store_ids").
function unpack(doc) {
  if (!doc.items) return doc;
  doc.offers = doc.offers.map((p) => ({
    price: 0, old_price: null, promo_until: null, in_stock: false, stock: null, discount: 0,
    flags: [], stale: false, checked_at: doc.generated_at, unit_price: null,
    ...doc.items[p.i], store: doc.store_ids[p.s], ...p,
  }));
  return doc;
}

function setHere(coords, label) {
  state.here = coords;
  state.hereLabel = label;
  state.shown = PAGE;
  localStorage.setItem("here", JSON.stringify({ coords, label }));
  render();
}

function renderFreshness() {
  const d = state.data;
  if (!d) return;
  const names = { silpo: "Сільпо", zakaz: "zakaz.ua", atb: "АТБ" };
  const parts = Object.entries(d.sources).map(([k, s]) =>
    `${names[k] || k}: ${!s.ok ? "не відповів, дані від " + ago(s.checked_at)
      : s.stores_not_answered ? `оновлено, крім ${s.stores_not_answered} магазинів` : "оновлено"}`);
  $("fresh").textContent = `Перевірка: ${ago(d.generated_at)}. ${parts.join(" · ")}`;
  const hours = (Date.now() - new Date(d.generated_at)) / 3.6e6;
  const warn = [];
  if (hours > 8) warn.push(`Дані не оновлювалися ${Math.round(hours)} год. Ціни могли змінитися.`);
  if (Object.values(d.sources).some((s) => !s.ok)) warn.push("Частина джерел не відповіла: їхні ціни показано з позначкою «не підтверджено».");
  $("warn").hidden = !warn.length;
  $("warn").textContent = warn.join(" ");
}

function filtered() {
  const { data, here } = state;
  const kind = $("kind").value;
  const onlyDeals = $("onlyDeals").checked, showOut = $("showOut").checked;
  const radius = Number($("radius").value);
  const byStore = new Map();
  for (const o of data.offers) {
    if (o.status === "invalid") continue;
    if (kind && o.kind !== kind) continue;
    if (o.status === "out_of_stock" && !showOut) continue;
    if (onlyDeals && !(o.discount > 0 || o.flags.includes("cheaper_than_market"))) continue;
    const st = data.stores[o.store];
    if (!st) continue;
    let dist = null;
    if (here && st.lat != null) {
      dist = km(here, [st.lat, st.lng]);
      if (radius && dist > radius) continue;
    }
    // Online-only prices (no address) are shown only without a radius.
    if (here && st.lat == null && radius) continue;
    if (!byStore.has(o.store)) byStore.set(o.store, { id: o.store, st, dist, items: [] });
    byStore.get(o.store).items.push(o);
  }
  const cost = (o) => o.unit_price ?? o.price;
  const groups = [...byStore.values()];
  for (const g of groups) {
    g.items.sort((a, b) => (a.status === "out_of_stock") - (b.status === "out_of_stock") || cost(a) - cost(b));
    const live = g.items.filter((o) => o.status !== "out_of_stock");
    g.best = Math.min(...(live.length ? live : g.items).map(cost));
    g.disc = Math.max(...g.items.map((o) => o.discount));
  }
  const sort = $("sort").value;
  const cmp = {
    near: (a, b) => (a.dist ?? 1e9) - (b.dist ?? 1e9) || b.disc - a.disc,
    cheap: (a, b) => a.best - b.best || (a.dist ?? 1e9) - (b.dist ?? 1e9),
    disc: (a, b) => b.disc - a.disc || a.best - b.best,
  }[sort === "near" && !here ? "disc" : sort];
  return groups.sort(cmp);
}

function itemHtml(o, st) {
  const cls = ["item", o.discount > 0 ? "deal" : "", o.status === "out_of_stock" ? "out" : ""].join(" ");
  const meta = [];
  // Stock is per physical store: on the shelf and for pickup, not for parcel delivery.
  const where = st.lat != null ? " у цьому магазині" : " на сайті мережі";
  if (o.status === "out_of_stock") meta.push(`<span class="no">немає в наявності${where}</span>`);
  else if (o.stock != null) meta.push(`<span class="ok">в наявності${where}: ${esc(o.stock)} шт</span>`);
  else meta.push(`<span class="ok">в наявності${where}</span>`);
  if (o.unit_price && state.data.unit) meta.push(`${money(o.unit_price)}/${UNIT[state.data.unit]}`);
  if (o.promo_until) meta.push(`акція до ${dateUa(o.promo_until)}`);
  if (!o.old_price && o.market_price && o.price < o.market_price) meta.push(`звичайна ціна в мережах ≈ ${money(o.market_price)}`);
  meta.push(o.stale ? `<span class="no">не підтверджено, дані від ${ago(o.checked_at)}</span>` : `перевірено ${ago(o.checked_at)}`);
  if (o.price_since && o.price_since !== o.first_seen) meta.push(`ціна діє з ${dateUa(o.price_since)}`);
  const flags = o.flags.filter((f) => FLAG_TEXT[f]).map((f) => `<div class="flag">${FLAG_TEXT[f]}</div>`).join("");
  return `<div class="${cls}">
    <div class="item-top">
      <div class="title">${o.url ? `<a href="${esc(o.url)}" target="_blank" rel="noopener">${esc(o.title)}</a>` : esc(o.title)}</div>
      <div class="price"><span class="now">${money(o.price)}</span>${o.old_price ? `<span><span class="old">${money(o.old_price)}</span><span class="pct">−${o.discount}%</span></span>` : ""}</div>
    </div>
    <div class="meta">${meta.join("<span>·</span>")}</div>${flags}
  </div>`;
}

function render() {
  if (!state.data) return;
  const groups = filtered();
  const items = groups.reduce((n, g) => n + g.items.length, 0);
  $("loc").textContent = state.here ? `Шукаємо біля: ${state.hereLabel}` : "Місце не вибрано: показано всю Україну.";
  $("summary").textContent = groups.length ? `Знайдено ${items} пропозицій у ${groups.length} магазинах.` : "";
  const html = groups.slice(0, state.shown).map((g) => {
    const st = g.st;
    const route = st.lat != null ? `<a href="https://www.google.com/maps/search/?api=1&query=${st.lat},${st.lng}" target="_blank" rel="noopener">на карті</a>` : "";
    return `<article class="store">
      <div class="store-head">
        <div><span class="chain">${esc(CHAINS[st.chain] || st.name)}</span>
          <div class="addr">${esc([st.city, st.address].filter(Boolean).join(", ") || st.name)}</div></div>
        <div>${g.dist != null ? `<span class="dist">${g.dist < 1 ? Math.round(g.dist * 1000) + " м" : g.dist.toFixed(1).replace(".", ",") + " км"}</span> ` : ""}${route}</div>
      </div>
      ${g.items.map((o) => itemHtml(o, st)).join("")}
    </article>`;
  }).join("");
  $("list").innerHTML = html || `<p class="empty">Нічого не знайдено. Спробуйте збільшити радіус, вибрати інший вид товару або вимкнути «тільки знижки».</p>`;
  $("more").hidden = groups.length <= state.shown;
}

function fillKinds() {
  const kinds = new Map();
  for (const o of state.data.offers) {
    if (o.status === "invalid") continue;
    const k = kinds.get(o.kind) || { label: o.kind_label, deals: 0 };
    if (o.status === "deal") k.deals++;
    kinds.set(o.kind, k);
  }
  const opts = [...kinds].sort((a, b) => a[1].label.localeCompare(b[1].label, "uk"));
  $("kind").innerHTML = `<option value="">усі види та фасовки</option>` + opts.map(([k, v]) =>
    `<option value="${esc(k)}">${esc(v.label)}${v.deals ? ` — зі знижкою: ${v.deals}` : ""}</option>`).join("");
}

async function selectProduct(id) {
  state.product = id;
  state.shown = PAGE;
  localStorage.setItem("product", id);
  const url = new URL(location.href);
  url.searchParams.set("p", id);
  history.replaceState(null, "", url);
  document.querySelectorAll(".tab").forEach((b) => b.setAttribute("aria-pressed", b.dataset.id === id));
  $("list").innerHTML = `<p class="empty">Завантаження…</p>`;
  try {
    if (!state.cache[id]) {
      const r = await fetch(`data/${id}.json`, { cache: "no-cache" });
      if (!r.ok) throw new Error(r.status);
      state.cache[id] = unpack(await r.json());
    }
  } catch (e) {
    $("list").innerHTML = `<p class="empty">Не вдалося завантажити дані. Спробуйте оновити сторінку пізніше.</p>`;
    return;
  }
  if (state.product !== id) return;  // another tab was clicked meanwhile
  state.data = state.cache[id];
  fillKinds();
  renderFreshness();
  render();
}

function initControls() {
  $("city").innerHTML += Object.keys(CITIES).map((c) => `<option>${c}</option>`).join("");
  $("city").addEventListener("change", (e) => {
    const c = e.target.value;
    if (!c) { state.here = null; localStorage.removeItem("here"); state.shown = PAGE; render(); return; }
    if ($("radius").value === "2") $("radius").value = "10";
    setHere(CITIES[c], c);
  });
  $("geo").addEventListener("click", () => {
    if (!navigator.geolocation) { $("loc").textContent = "Браузер не підтримує визначення місця. Виберіть місто."; return; }
    $("loc").textContent = "Визначаємо місце…";
    navigator.geolocation.getCurrentPosition(
      (p) => { $("city").value = ""; setHere([p.coords.latitude, p.coords.longitude], "вашим місцем"); },
      () => { $("loc").textContent = "Не вдалося визначити місце. Дозвольте доступ до геолокації або виберіть місто."; },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 600000 });
  });
  for (const id of ["radius", "onlyDeals", "showOut", "sort", "kind"]) {
    $(id).addEventListener("change", () => { state.shown = PAGE; render(); });
  }
  $("more").addEventListener("click", () => { state.shown += PAGE; render(); });
  $("tabs").addEventListener("click", (e) => {
    const b = e.target.closest(".tab");
    if (b && b.dataset.id !== state.product) selectProduct(b.dataset.id);
  });

  const urlCity = new URLSearchParams(location.search).get("city");
  const saved = CITIES[urlCity] ? { coords: CITIES[urlCity], label: urlCity }
    : JSON.parse(localStorage.getItem("here") || "null");
  if (saved) {
    state.here = saved.coords;
    state.hereLabel = saved.label;
    if (CITIES[saved.label]) $("city").value = saved.label;
  }
}

async function load() {
  initControls();
  try {
    const r = await fetch("data/index.json", { cache: "no-cache" });
    if (!r.ok) throw new Error(r.status);
    state.products = (await r.json()).products;
  } catch (e) {
    $("fresh").textContent = "Не вдалося завантажити дані. Спробуйте оновити сторінку пізніше.";
    return;
  }
  $("tabs").innerHTML = state.products.map((p) =>
    `<button type="button" class="tab" data-id="${esc(p.id)}" aria-pressed="false">${esc(p.name)}</button>`).join("");
  const ids = state.products.map((p) => p.id);
  const want = new URLSearchParams(location.search).get("p") || localStorage.getItem("product");
  await selectProduct(ids.includes(want) ? want : ids[0]);
  setInterval(renderFreshness, 60000);
}

load();
