/* Дашборд мини-аппа. Ходит в /api/stats, подписывая запросы initData из Telegram. */

const tg = window.Telegram?.WebApp;
const initData = tg?.initData || "";
let cfg = { refresh_seconds: 15, messages: [], title: "Воронка регистраций" };
let timer = null;

if (tg) {
  tg.ready();
  tg.expand();
}

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(initData ? { "X-Telegram-Init-Data": initData } : {}),
      ...(options.headers || {}),
    },
  });
  if (!res.ok) throw new Error(`${path} → ${res.status} ${await res.text()}`);
  return res.json();
}

const plural = (n, one, few, many) => {
  const m10 = n % 10, m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
  return many;
};

function humanDuration(seconds) {
  if (!seconds) return "нет данных";
  if (seconds < 60) return `${seconds} с`;
  const m = Math.floor(seconds / 60);
  if (m < 60) return `${m} ${plural(m, "минута", "минуты", "минут")}`;
  return `${Math.floor(m / 60)} ч ${m % 60} м`;
}

function ago(ts) {
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts);
  if (diff < 60) return "только что";
  if (diff < 3600) return `${Math.floor(diff / 60)} мин назад`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} ч назад`;
  return new Date(ts * 1000).toLocaleDateString("ru-RU", { day: "2-digit", month: "short" });
}

const clock = (ts) =>
  new Date(ts * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });

const escapeHtml = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function userLabel(row) {
  const name = escapeHtml(row.first_name || "без имени");
  return row.username ? `${name} <span class="muted">@${escapeHtml(row.username)}</span>` : name;
}

/* ------------------------------------------------------------------ рендер */

function renderCards(t) {
  const queued = Object.values(window.__msgs || {}).reduce((a, m) => a + m.pending, 0);
  const cards = [
    { v: t.starts, k: "стартов", d: `+${t.starts_24h} за сутки` },
    { v: t.phones, k: "телефонов", d: `+${t.phones_24h} за сутки` },
    { v: `${t.conversion}%`, k: "конверсия в телефон", d: `отказов: ${t.declined}` },
    { v: queued, k: "сообщений в очереди", d: `среднее до телефона: ${humanDuration(t.avg_seconds_to_phone)}` },
  ];
  $("cards").innerHTML = cards
    .map((c) => `<div class="card"><div class="v">${c.v}</div><div class="k">${c.k}</div><div class="d">${c.d}</div></div>`)
    .join("");
}

function renderFunnel(data) {
  const t = data.totals;
  const steps = [
    { label: "Запустили бота", n: t.starts },
    { label: "Оставили телефон", n: t.phones },
  ];
  for (const m of cfg.messages) {
    const stat = data.messages[m.key] || {};
    // именно уникальные получатели: повторный проход воронки шлёт сообщение
    // заново, и шаг воронки перестал бы сходиться с числом регистраций
    steps.push({ label: `Получили «${m.key}»`, n: stat.users ?? 0, drop: true });
  }
  const base = Math.max(1, steps[0].n);
  $("funnel").innerHTML = steps
    .map((s) => {
      const pct = Math.round((s.n / base) * 100);
      return `<div class="step${s.drop ? " drop" : ""}">
        <div class="row"><b>${escapeHtml(s.label)}</b><span>${s.n} · ${pct}%</span></div>
        <div class="bar"><i style="width:${Math.max(pct, s.n ? 3 : 0)}%"></i></div>
      </div>`;
    })
    .join("");
}

function renderChart(byDay) {
  const days = [];
  const today = new Date();
  for (let i = 13; i >= 0; i--) {
    const d = new Date(today.getTime() - i * 86400000);
    days.push(d.toISOString().slice(0, 10));
  }
  const starts = days.map((d) => byDay.starts[d] || 0);
  const phones = days.map((d) => byDay.phones[d] || 0);
  const max = Math.max(1, ...starts, ...phones);

  const W = 320, H = 120, pad = 14;
  const slot = (W - pad * 2) / days.length;
  const bw = Math.max(3, slot / 2 - 2);

  const bars = days
    .map((d, i) => {
      const x = pad + i * slot;
      const hs = (starts[i] / max) * (H - 26);
      const hp = (phones[i] / max) * (H - 26);
      return `
        <rect x="${x}" y="${H - 18 - hs}" width="${bw}" height="${hs}" rx="2" fill="var(--accent)" opacity="${starts[i] ? 1 : 0.15}"><title>${d}: ${starts[i]} стартов</title></rect>
        <rect x="${x + bw + 2}" y="${H - 18 - hp}" width="${bw}" height="${hp}" rx="2" fill="var(--ok)" opacity="${phones[i] ? 1 : 0.15}"><title>${d}: ${phones[i]} телефонов</title></rect>
        ${i % 3 === 0 ? `<text x="${x}" y="${H - 4}" font-size="8" fill="var(--muted)">${d.slice(8)}.${d.slice(5, 7)}</text>` : ""}`;
    })
    .join("");

  $("chart").innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
    <line x1="${pad}" y1="${H - 18}" x2="${W - pad}" y2="${H - 18}" stroke="var(--line)" stroke-width="1"/>
    ${bars}
  </svg>`;
}

function renderMessages(messages) {
  const rows = cfg.messages.map((m) => {
    const s = messages[m.key] || { sent: 0, pending: 0, failed: 0 };
    return `<tr>
      <td><b>${escapeHtml(m.key)}</b><div class="muted">${escapeHtml(m.preview)}</div></td>
      <td class="num">${humanDuration(m.delay_seconds)}</td>
      <td class="num"><span class="pill ok">${s.sent}</span></td>
      <td class="num">${s.pending}</td>
      <td class="num">${s.failed ? `<span class="pill err">${s.failed}</span>` : "0"}</td>
    </tr>`;
  });
  $("messages").querySelector("tbody").innerHTML =
    rows.join("") || `<tr><td colspan="5" class="empty">В конфиге нет сообщений</td></tr>`;
}

function renderUsers(users) {
  const rows = users.map((u) => `<tr>
      <td>${userLabel(u)}</td>
      <td>${u.phone ? escapeHtml(u.phone) : '<span class="muted">нет</span>'}</td>
      <td class="muted num">${ago(u.started_at)}</td>
    </tr>`);
  $("users").querySelector("tbody").innerHTML =
    rows.join("") || `<tr><td colspan="3" class="empty">Пока никто не запускал бота</td></tr>`;
}

// Формулировки без рода: в ленте рядом стоит имя, и «получил» на женском
// имени читается некрасиво
const EVENT_LABELS = {
  start: "запуск бота",
  phone_shared: "телефон получен",
  phone_declined: "телефон пропущен",
  message_sent: "сообщение доставлено",
  message_failed: "сообщение не ушло",
  webapp_open: "дашборд открыт",
  dashboard_command: "запрос дашборда",
};

function renderFeed(events) {
  $("feed").innerHTML =
    events
      .map((e) => {
        let extra = "";
        try {
          const p = e.payload ? JSON.parse(e.payload) : null;
          if (p?.key) extra = ` <span class="pill">${escapeHtml(p.key)}</span>`;
        } catch (_) {}
        const who = e.first_name || e.username || e.tg_id;
        return `<li><span class="t">${clock(e.created_at)}</span>
          <span class="e">${escapeHtml(who)} · ${EVENT_LABELS[e.type] || escapeHtml(e.type)}${extra}</span></li>`;
      })
      .join("") || `<li class="empty">Событий пока нет</li>`;
}

/* ------------------------------------------------------------------- цикл */

function showError(text) {
  let box = document.querySelector(".error");
  if (!box) {
    box = document.createElement("div");
    box.className = "error";
    document.body.insertBefore(box, $("cards"));
  }
  box.textContent = text;
}

async function refresh() {
  try {
    const data = await api("/api/stats");
    document.querySelector(".error")?.remove();
    window.__msgs = data.messages;

    renderCards(data.totals);
    renderFunnel(data);
    renderChart(data.by_day);
    renderMessages(data.messages);
    renderUsers(data.recent_users);
    renderFeed(data.recent_events);

    const t = data.totals;
    $("subtitle").textContent =
      `${t.starts} ${plural(t.starts, "пользователь", "пользователя", "пользователей")}, ` +
      `конверсия в телефон ${t.conversion}%`;
    $("stamp").textContent = `обновлено в ${clock(data.generated_at)}`;
    $("mode").textContent = data.viewer
      ? `@${data.viewer.username || data.viewer.id}`
      : cfg.dev_mode ? "dev" : "гость";
  } catch (err) {
    showError(`Не удалось получить статистику: ${err.message}`);
  }
}

async function boot() {
  try {
    cfg = await api("/api/config");
    $("title").textContent = cfg.title;
    document.title = cfg.title;
  } catch (_) {
    /* дефолты уже есть */
  }
  api("/api/track/open", { method: "POST" }).catch(() => {});
  await refresh();
  timer = setInterval(refresh, Math.max(5, cfg.refresh_seconds) * 1000);
}

$("refresh").addEventListener("click", () => {
  tg?.HapticFeedback?.impactOccurred?.("light");
  refresh();
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearInterval(timer);
  } else {
    refresh();
    timer = setInterval(refresh, Math.max(5, cfg.refresh_seconds) * 1000);
  }
});

boot();
