(() => {
  "use strict";

  const MEDALS = ["🥇", "🥈", "🥉"];
  const SIGN_ICONS = {
    "2.4": "static/img/2.4.png",
    "5.19": "static/img/5.19.png",
    "4.6": "static/img/min_speed_50.png",
    "5.15.1": "static/img/5.15.1.jpg",
    "8.5": "static/img/5.15.1.jpg",
  };
  const SCENARIO_ORDER = ["yield", "crosswalk", "min_speed", "right_turn"];
  const TICKET_LABELS = {
    yield: "Билет 1",
    crosswalk: "Билет 2",
    min_speed: "Билет 3",
    right_turn: "Билет 4",
  };
  const SCENARIO_CODES = {
    yield: "2.4",
    crosswalk: "5.19",
    min_speed: "4.6",
    right_turn: "5.15.1",
  };

  const $ = (selector) => document.querySelector(selector);
  const body = $("#board-body");
  const combinedBody = $("#combined-body");
  const feed = $("#feed");
  const seen = new Set();
  let firstLoad = true;
  let activeTab = "combined";
  let latest = null;

  const qrImg = $("#qr-img");
  qrImg.addEventListener("load", () => ($("#qr").hidden = false));

  async function wireShare() {
    await window.TSB.ready;
    const play = new URL("./", location.href);
    if (window.TSB.origin && location.origin !== window.TSB.origin) {
      play.searchParams.set("api", window.TSB.origin);
    }
    const back = document.querySelector(".board__play");
    if (back) back.href = `${play.pathname}${play.search}`;
    if (!window.TSB.origin) return;
    qrImg.src = window.TSB.api(`api/qr.svg?url=${encodeURIComponent(play.toString())}`);
  }

  function cell(text, className) {
    const td = document.createElement("td");
    td.textContent = text;
    if (className) td.className = className;
    return td;
  }

  function mark(ok) {
    return cell(ok ? "✓" : "✕", ok ? "ok" : "bad");
  }

  function rankCell(row, index, medalOk) {
    const td = cell("", "rank");
    if (medalOk && index < MEDALS.length) {
      td.textContent = MEDALS[index];
    } else {
      const small = document.createElement("small");
      small.textContent = String(index + 1);
      td.append(small);
    }
    return td;
  }

  function nameCell(row, index, crownOk, gangstaOk) {
    const td = cell("", "name");
    if (crownOk && index === 0) {
      const crown = document.createElement("span");
      crown.className = "crown";
      crown.textContent = "👑";
      td.append(crown);
    }
    td.append(row.name);
    if (gangstaOk) {
      const badge = document.createElement("sup");
      badge.className = "gangsta";
      badge.textContent = "GANSTA";
      td.append(badge);
    }
    return td;
  }

  function openedTicketsForViewer() {
    const name = (localStorage.getItem("tsb-challenge-name") || "")
      .trim()
      .toLocaleLowerCase("ru-RU");
    if (!name) return new Set();
    try {
      const store = JSON.parse(localStorage.getItem("tsb-opened-tickets-by-name") || "{}");
      const list = store[name];
      return new Set(Array.isArray(list) ? list : []);
    } catch (_) {
      return new Set();
    }
  }

  function fillTicketHint(host, scenarioId, opened) {
    const hint = host.querySelector(".ticket-hint");
    if (!hint) return;
    hint.replaceChildren();
    if (!opened.has(scenarioId)) {
      hint.hidden = true;
      return;
    }
    const code = SCENARIO_CODES[scenarioId] || "";
    const src = SIGN_ICONS[code];
    hint.hidden = false;
    hint.append("(");
    if (src) {
      const img = document.createElement("img");
      img.src = src;
      img.alt = "";
      if (code === "5.15.1" || /\.jpe?g$/i.test(src)) img.className = "sign-wide";
      hint.append(img);
    }
    if (code) hint.append(document.createTextNode(src ? ` ${code}` : code));
    hint.append(")");
  }

  function paintOpenedTicketHints() {
    const opened = openedTicketsForViewer();
    document.querySelectorAll(".board-tab[data-tab], th.ticket-col[data-scenario]").forEach((host) => {
      const scenarioId = host.dataset.tab || host.dataset.scenario;
      if (!SCENARIO_CODES[scenarioId]) return;
      fillTicketHint(host, scenarioId, opened);
    });
  }

  function signCell(row) {
    const td = cell("", "sign-cell");
    const src = SIGN_ICONS[row.sign_code];
    if (src) {
      const img = document.createElement("img");
      img.src = src;
      img.alt = row.sign_code || "";
      if (row.sign_code === "5.15.1" || row.sign_code === "8.5" || /\.jpe?g$/i.test(src)) {
        img.className = "sign-wide";
      }
      td.append(img);
    } else if (row.sign_code) {
      td.textContent = row.sign_code;
    }
    return td;
  }

  function outcomeLabel(record) {
    if (record.scd) return "проехал без нарушений";
    if (!record.compliant) return "нарушил знак";
    if (record.crashed) return "ДТП или съезд с маршрута";
    return "не успел доехать";
  }

  function timeAgo(iso) {
    const seconds = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
    if (seconds < 60) return "только что";
    if (seconds < 3600) return `${Math.floor(seconds / 60)} мин назад`;
    return new Date(iso).toLocaleTimeString("ru-RU", {hour: "2-digit", minute: "2-digit"});
  }

  function emptyRow(cols, text) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = cols;
    td.className = "muted";
    td.textContent = text;
    tr.append(td);
    return tr;
  }

  function sortCombined(rows) {
    return [...rows].sort((a, b) => {
      const aRanked = (a.scd_count || 0) > 0;
      const bRanked = (b.scd_count || 0) > 0;
      if (aRanked !== bRanked) return aRanked ? -1 : 1;
      if ((a.scd_count || 0) !== (b.scd_count || 0)) return (b.scd_count || 0) - (a.scd_count || 0);
      const aTime = a.total_best_time_s != null ? a.total_best_time_s : 1e9;
      const bTime = b.total_best_time_s != null ? b.total_best_time_s : 1e9;
      if (aTime !== bTime) return aTime - bTime;
      return String(a.name).localeCompare(String(b.name), "ru");
    });
  }

  function renderScenarioTable(scenarioId, payload) {
    const block = payload.by_scenario?.[scenarioId] || {
      summary: payload.summary,
      leaderboard: (payload.leaderboard || []).filter((row) => row.scenario === scenarioId),
    };
    const {summary, leaderboard} = block;
    $("#s-players").textContent = summary.players;
    $("#s-attempts").textContent = summary.attempts;
    $("#s-rate").textContent = summary.scd_rate == null ? "—" : `${summary.scd_rate}%`;

    if (!leaderboard.length) {
      body.replaceChildren(emptyRow(8, "Пока никто не проехал. Будьте первым!"));
      return;
    }

    body.replaceChildren(
      ...leaderboard.map((row, index) => {
        const tr = document.createElement("tr");
        const key = `${row.name}|${row.scenario}|${row.attempts}`;
        if (!firstLoad && !seen.has(key)) tr.classList.add("is-new");
        if (row.scd && index === 0) tr.classList.add("is-first");
        seen.add(key);
        tr.append(
          rankCell(row, index, row.scd),
          nameCell(row, index, row.scd),
          signCell(row),
          mark(row.reached),
          mark(row.compliant),
          mark(row.scd),
          cell(row.best_time_s == null ? "—" : `${row.best_time_s} с`),
          cell(String(row.attempts)),
        );
        return tr;
      }),
    );
  }

  function renderCombined(payload) {
    const block = payload.combined || {summary: {}, leaderboard: []};
    const summary = block.summary || {};
    const leaderboard = sortCombined(block.leaderboard || []);
    const attempts = leaderboard.reduce((sum, row) => sum + (Number(row.attempts) || 0), 0);
    $("#c-players").textContent = summary.players || 0;
    $("#c-both").textContent = attempts;
    $("#c-rate").textContent = summary.both_rate == null ? "—" : `${summary.both_rate}%`;

    const cols = 5 + SCENARIO_ORDER.length;
    if (!leaderboard.length) {
      combinedBody.replaceChildren(emptyRow(cols, "Пока никто не проехал. Будьте первым!"));
      return;
    }

    combinedBody.replaceChildren(
      ...leaderboard.map((row, index) => {
        const tr = document.createElement("tr");
        const ranked = (row.scd_count || 0) > 0;
        const key = `combined|${row.name}|${row.attempts}|${row.scd_count}`;
        if (!firstLoad && !seen.has(key)) tr.classList.add("is-new");
        if (ranked && index === 0) tr.classList.add("is-first");
        if (!ranked) tr.classList.add("is-out");
        seen.add(key);
        tr.append(
          rankCell(row, index, false),
          nameCell(row, index, false, ranked && index === 0),
          ...SCENARIO_ORDER.map((scenarioId) =>
            mark(Boolean(row.by_scenario?.[scenarioId]?.scd)),
          ),
          mark(Boolean(row.both_scd)),
          cell(row.total_best_time_s == null ? "—" : `${row.total_best_time_s} с`),
          cell(String(row.attempts)),
        );
        return tr;
      }),
    );
  }

  function renderFeed(recent) {
    feed.replaceChildren(
      ...(recent || []).map((record) => {
        const li = document.createElement("li");
        const what = document.createElement("span");
        const label = TICKET_LABELS[record.scenario]
          ? `${TICKET_LABELS[record.scenario]} · `
          : "";
        what.textContent = `${record.scd ? "✅" : "❌"} ${record.name} — ${label}${outcomeLabel(record)}`;
        const when = document.createElement("span");
        when.className = "when";
        when.textContent = timeAgo(record.at);
        li.append(what, when);
        return li;
      }),
    );
  }

  function applyTab() {
    const combined = activeTab === "combined";
    $("#stats-scenario").hidden = combined;
    $("#stats-combined").hidden = !combined;
    $("#table-scenario").hidden = combined;
    $("#table-combined").hidden = !combined;
    document.querySelectorAll(".board-tab").forEach((button) => {
      button.classList.toggle("is-active", button.dataset.tab === activeTab);
    });
    paintOpenedTicketHints();
    if (!latest) return;
    if (combined) renderCombined(latest);
    else renderScenarioTable(activeTab, latest);
  }

  function render(data) {
    latest = data;
    renderFeed(data.recent);
    applyTab();
    firstLoad = false;
  }

  document.querySelectorAll(".board-tab").forEach((button) => {
    button.addEventListener("click", () => {
      activeTab = button.dataset.tab;
      applyTab();
    });
  });

  async function refresh() {
    try {
      await window.TSB.ready;
      if (!window.TSB.origin) return;
      const response = await window.TSB.fetch("api/results");
      if (response.ok) render(await response.json());
    } catch (_) {
      /* keep the last table on transient network errors */
    }
  }

  paintOpenedTicketHints();
  wireShare();
  refresh();
  setInterval(refresh, 3000);
})();
