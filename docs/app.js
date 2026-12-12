const WEEK = "日一二三四五六";
const fmtPrice = (n) => "NT$" + Number(n).toLocaleString("zh-TW");
const fmtDate = (iso) => {
  const d = new Date(iso + "T00:00:00");
  return `${d.getMonth() + 1}/${d.getDate()}（${WEEK[d.getDay()]}）`;
};
const AVIASALES = "https://www.aviasales.com";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let latest = null;
let history = {};
let chart = null;
let activeRoute = null;

async function loadJSON(path) {
  const res = await fetch(path + "?t=" + Date.now());
  if (!res.ok) throw new Error(path + " " + res.status);
  return res.json();
}

function bookingUrl(o) {
  if (!o.link) return null;
  const url = o.link.startsWith("/") ? AVIASALES + o.link : o.link;
  return url.startsWith("https://www.aviasales.com/") ? url : null;
}

function googleUrl(o) {
  const q = `Flights to ${o.destination} from ${o.origin} on ${o.depart_date} through ${o.return_date}`;
  return "https://www.google.com/travel/flights?" + new URLSearchParams({ q, curr: "TWD", hl: "zh-TW" });
}

function isDeal(r) {
  const best = r.cheapest[0];
  if (!best) return false;
  if (r.cap && best.price < r.cap) return true;
  return !!(r.average_30d && best.price <= r.average_30d * 0.8);
}

function render() {
  const country = document.getElementById("country").value;
  const origin = document.getElementById("origin").value;
  const dealsOnly = document.getElementById("dealsOnly").checked;
  const list = document.getElementById("list");
  list.innerHTML = "";
  const routes = latest.routes.filter((r) =>
    (!country || r.country === country) &&
    (!origin || r.origin === origin) &&
    (!dealsOnly || isDeal(r)));
  if (!routes.length) {
    list.innerHTML = '<p class="empty-msg">沒有符合條件的航線。</p>';
    return;
  }
  for (const r of routes) {
    const best = r.cheapest[0];
    const el = document.createElement("div");
    el.className = "card" + (best ? "" : " empty") + (isDeal(r) ? " deal" : "") + (r.route === activeRoute ? " active" : "");
    const badge = isDeal(r) ? '<span class="badge">便宜</span>' : "";
    el.innerHTML = `
      <div class="route">${esc(r.origin_name)} → ${esc(r.destination_name)}${badge}</div>
      <div class="country">${esc(r.country)}｜${esc(r.origin)}-${esc(r.destination)}</div>
      <div class="price">${best ? fmtPrice(best.price) : "目前沒有快取資料"}</div>
      <div class="dates">${best ? `${fmtDate(best.depart_date)}去，${fmtDate(best.return_date)}回` : ""}</div>`;
    el.addEventListener("click", () => showDetail(r));
    list.appendChild(el);
  }
}

function showDetail(r) {
  activeRoute = r.route;
  document.querySelector("main").classList.add("open");
  document.getElementById("detail").classList.remove("hidden");
  document.getElementById("detailTitle").textContent = `${r.origin_name} ${r.origin} → ${r.destination_name} ${r.destination}`;
  const meta = [];
  if (r.cap) meta.push(`${r.country}門檻 ${fmtPrice(r.cap)}`);
  meta.push(r.average_30d ? `近30天均價 ${fmtPrice(r.average_30d)}` : "近30天均價：紀錄還不滿30天");
  document.getElementById("detailMeta").textContent = meta.join("｜");

  const tbody = document.getElementById("offers");
  tbody.innerHTML = "";
  if (!r.cheapest.length) {
    tbody.innerHTML = '<tr><td colspan="6">目前沒有快取資料</td></tr>';
  }
  for (const o of r.cheapest) {
    const tr = document.createElement("tr");
    const link = bookingUrl(o);
    tr.innerHTML = `
      <td>${fmtDate(o.depart_date)}</td><td>${fmtDate(o.return_date)}</td>
      <td>${o.trip_days}天</td><td>${esc(o.airline) || "-"}</td>
      <td class="p">${fmtPrice(o.price)}</td>
      <td>${link ? `<a href="${esc(link)}" target="_blank" rel="noopener">Aviasales</a> ` : ""}<a href="${esc(googleUrl(o))}" target="_blank" rel="noopener">Google</a></td>`;
    tbody.appendChild(tr);
  }
  drawChart(r);
  render();
  if (window.innerWidth < 900) document.getElementById("detail").scrollIntoView({ behavior: "smooth" });
}

function drawChart(r) {
  const days = history[r.route] || {};
  const labels = Object.keys(days).sort();
  const values = labels.map((d) => days[d]);
  const datasets = [{ label: "每日最低價", data: values, borderColor: "#0a6cff", backgroundColor: "#0a6cff", tension: 0.2, pointRadius: 2 }];
  if (r.cap) datasets.push({ label: "門檻", data: labels.map(() => r.cap), borderColor: "#0a8f4f", borderDash: [6, 4], pointRadius: 0 });
  if (chart) chart.destroy();
  const ctx = document.getElementById("chart");
  if (typeof Chart === "undefined") return;
  chart = new Chart(ctx, {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true, maintainAspectRatio: false,
      scales: { y: { ticks: { callback: (v) => "NT$" + v.toLocaleString("zh-TW") } } },
      plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}：${fmtPrice(c.parsed.y)}` } } },
    },
  });
}

async function init() {
  try {
    [latest, history] = await Promise.all([loadJSON("data/latest.json"), loadJSON("data/history.json")]);
  } catch (e) {
    document.getElementById("updated").textContent = "讀不到資料：" + e.message;
    return;
  }
  if (!latest.routes || !latest.routes.length) {
    document.getElementById("updated").textContent = "還沒有資料，第一次自動查價跑完後就會出現。";
    return;
  }
  const t = new Date(latest.updated_at);
  document.getElementById("updated").textContent =
    `最後更新：${t.toLocaleString("zh-TW", { timeZone: "Asia/Taipei", hour12: false })}（每天8點、20點更新）`;
  const countries = [...new Set(latest.routes.map((r) => r.country).filter(Boolean))];
  const sel = document.getElementById("country");
  for (const c of countries) sel.insertAdjacentHTML("beforeend", `<option>${esc(c)}</option>`);
  for (const id of ["country", "origin", "dealsOnly"]) document.getElementById(id).addEventListener("change", render);
  document.getElementById("close").addEventListener("click", () => {
    activeRoute = null;
    document.getElementById("detail").classList.add("hidden");
    document.querySelector("main").classList.remove("open");
    render();
  });
  render();
}

init();
