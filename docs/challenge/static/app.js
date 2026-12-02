(() => {
  "use strict";

  const NAME_KEY = "tsb-challenge-name";
  const SCENARIO_KEY = "tsb-challenge-scenario";
  const OPENED_KEY = "tsb-opened-tickets-by-name";
  const OPENED_KEY_LEGACY = "tsb-opened-tickets";
  const FALLBACK_MODES = [
    {
      id: "yield",
      code: "2.4",
      title: "Уступите дорогу",
      blurb: "Перекрёсток: уступите дорогу на главной.",
      icon: "static/img/2.4.png",
      meaning: "Нужно пропустить машины, которые едут по главной дороге.",
      ticket: 1,
      fine_rub: 1000,
      live_hud: true,
    },
    {
      id: "crosswalk",
      code: "5.19",
      title: "Пешеходный переход",
      blurb: "Зебра: уступите пешеходам на переходе.",
      icon: "static/img/5.19.png",
      meaning: "Нужно пропустить пешеходов, которые переходят или вступили на переход.",
      ticket: 2,
      fine_rub: 2000,
      live_hud: true,
    },
    {
      id: "min_speed",
      code: "4.6",
      title: "Ограничение минимальной скорости",
      blurb: "Держите скорость не ниже 50 км/ч.",
      icon: "static/img/min_speed_50.png",
      meaning: "В зоне действия знака нельзя ехать медленнее 50 км/ч (если условия позволяют).",
      ticket: 3,
      fine_rub: 500,
      live_hud: true,
    },
    {
      id: "right_turn",
      code: "5.15.1",
      title: "Поворот направо из крайнего правого ряда",
      blurb: "Сначала в правый ряд, потом направо.",
      icon: "static/img/5.15.1.jpg",
      meaning: "Перед поворотом направо займите крайнее правое положение на проезжей части (п. 8.5, 8.6 ПДД РФ).",
      ticket: 4,
      fine_rub: 500,
      live_hud: true,
    },
  ];
  const GARLAND_ICONS = [
    "yield", "stop", "crosswalk", "roundabout", "main_road", "no_entry",
    "speed_limit_30", "no_left_turn", "direction_straight", "one_way",
    "detour_right", "min_speed",
  ].map((name) => `static/img/garland/${name}.png`);
  const ROUTE_HINT_HTML = 'Следуйте по <span class="route">зелёному маршруту</span>';
  const BRIEF_TITLE_HTML =
    'Следуйте по <span class="route">зелёному маршруту</span> до финиша';
  const BRIEF_TEXT = "Соблюдайте ПДД и знаки на пути.";
  const START_MONEY = 2000;

  const $ = (selector) => document.querySelector(selector);
  const viewName = $("#view-name");
  const viewMode = $("#view-mode");
  const viewDrive = $("#view-drive");
  const modeGrid = $("#mode-grid");
  const nameForm = $("#name-form");
  const nameInput = $("#name-input");
  const nameWarn = $("#name-warn");
  const nameSubmit = $("#name-submit");
  const nameConfirm = $("#name-confirm");
  const hudName = $("#hud-name");
  const hudStatus = $("#hud-status");
  const boot = $("#boot");
  const bootRing = $("#boot-ring");
  const bootPct = $("#boot-pct");
  const hudSpeed = $("#hud-speed");
  const hudTime = $("#hud-time");
  const terminateBtn = $("#terminate-btn");
  const canvas = $("#sim-canvas");
  const ctx = canvas.getContext("2d");
  const brief = $("#brief");
  const briefSign = $("#brief-sign");
  const briefCode = $("#brief-code");
  const briefTitle = $("#brief-title");
  const briefText = $("#brief-text");
  const startBtn = $("#start-btn");
  const result = $("#result");
  const bust = $("#bust");
  const bustActor = $("#bust-actor");
  const bustBubble = $("#bust-bubble");
  const bustPanel = $("#bust-panel");
  const pedals = $("#pedals");
  const gtaHud = $("#gta-hud");
  const gtaMoney = $("#gta-money");
  const gtaFine = $("#gta-fine");
  const gtaStars = $("#gta-stars");
  const wasted = $("#wasted");
  const raid = $("#raid");
  const stage = document.querySelector(".stage");
  const violationList = $("#violation-list");
  const controlButtons = [...document.querySelectorAll("[data-control]")];

  const controls = {left: false, right: false, up: false, down: false};
  const pointers = new Map();
  let playerName = "";
  let nameOverride = false;
  let scenarioId = localStorage.getItem(SCENARIO_KEY) || "yield";
  let modes = FALLBACK_MODES;
  let openedTickets = [];
  let socket = null;
  let episodeFinished = false;
  let pendingFrame = null;
  let drawing = false;
  let freezeFrames = false;
  let money = START_MONEY;
  let stars = 0;
  let firstViolationSoundPlayed = false;
  let liveHudActive = false;
  let pendingResult = null;
  let wastedShown = false;
  let crashSceneStarted = false;
  let crashSceneDone = false;
  let raidTimer = 0;
  let wastedTimer = 0;
  let bootTimer = 0;
  let bootFloor = 0;
  const bustTimers = [];
  const audio = {
    theme: new Audio(),
    crash: new Audio(),
    wasted: new Audio(),
  };
  audio.theme.loop = true;
  audio.theme.volume = 0.45;
  audio.theme.preload = "none";
  audio.crash.volume = 0.7;
  audio.crash.preload = "none";
  audio.wasted.volume = 0.85;
  audio.wasted.preload = "none";

  function ensureAudio(clip, src) {
    if (clip.getAttribute("src")) return;
    clip.preload = "none";
    clip.src = src;
  }

  function activateArt(root) {
    (root || document).querySelectorAll("img[data-src]").forEach((img) => {
      if (!img.getAttribute("src")) img.src = img.dataset.src;
    });
  }

  function nameStorageKey(name) {
    return String(name || "").trim().toLocaleLowerCase("ru-RU");
  }

  function readOpenedStore() {
    try {
      const raw = JSON.parse(localStorage.getItem(OPENED_KEY) || "{}");
      if (raw && typeof raw === "object" && !Array.isArray(raw)) return raw;
    } catch (_) {
      /* fall through */
    }
    return {};
  }

  function loadOpenedTickets(name) {
    const key = nameStorageKey(name);
    if (!key) return [];
    const store = readOpenedStore();
    const list = store[key];
    return Array.isArray(list) ? list.filter((id) => typeof id === "string") : [];
  }

  function markTicketOpened(id) {
    if (!playerName || openedTickets.includes(id)) return;
    openedTickets.push(id);
    const store = readOpenedStore();
    store[nameStorageKey(playerName)] = openedTickets;
    localStorage.setItem(OPENED_KEY, JSON.stringify(store));
    // Drop the old global list so it can't leak across surnames.
    localStorage.removeItem(OPENED_KEY_LEGACY);
  }

  function bindOpenedTicketsForName(name) {
    openedTickets = loadOpenedTickets(name);
    renderModes();
  }

  function currentMode() {
    return modes.find((mode) => mode.id === scenarioId) || modes[0] || FALLBACK_MODES[0];
  }

  function formatMoney(value) {
    const sign = value < 0 ? "−" : "";
    return `${sign}${Math.abs(value).toLocaleString("ru-RU")} р`;
  }

  function paintMoney() {
    gtaMoney.textContent = formatMoney(money);
    gtaMoney.classList.toggle("is-negative", money < 0);
  }

  function resetGtaHud() {
    money = START_MONEY;
    stars = 0;
    firstViolationSoundPlayed = false;
    wastedShown = false;
    crashSceneStarted = false;
    crashSceneDone = false;
    pendingResult = null;
    clearTimeout(raidTimer);
    clearTimeout(wastedTimer);
    paintMoney();
    gtaFine.hidden = true;
    gtaStars.src = "static/img/gta/0-stars.png";
    gtaStars.classList.remove("is-bump");
    wasted.hidden = true;
    raid.hidden = true;
    raid.classList.remove("is-play");
    stage.classList.remove("is-wasted", "is-raid");
  }

  function setGtaHudVisible(visible) {
    gtaHud.hidden = !visible;
    if (!visible) {
      wasted.hidden = true;
      raid.hidden = true;
      raid.classList.remove("is-play");
      stage.classList.remove("is-wasted", "is-raid");
    }
  }

  function stopMusic() {
    audio.theme.pause();
    audio.theme.currentTime = 0;
  }

  function playTheme() {
    // The full theme is 5.7MB and was freezing the phone while frames arrived.
    ensureAudio(audio.theme, "static/audio/gta-theme-loop.mp3");
    if (!audio.theme.paused) return;
    const play = audio.theme.play();
    if (play?.catch) play.catch(() => {});
  }

  function playOnce(clip) {
    if (clip === audio.crash) ensureAudio(clip, "static/audio/crash.mp3");
    if (clip === audio.wasted) ensureAudio(clip, "static/audio/wasted.mp3");
    try {
      clip.pause();
      clip.currentTime = 0;
      const play = clip.play();
      if (play?.catch) play.catch(() => {});
    } catch (_) {
      /* autoplay may be blocked until a gesture; start already is a gesture */
    }
  }

  function bumpStars(next) {
    const capped = Math.max(0, Math.min(5, next));
    if (capped === stars) return;
    stars = capped;
    gtaStars.classList.remove("is-bump");
    void gtaStars.offsetWidth;
    gtaStars.src = `static/img/gta/${stars}-stars.png`;
    gtaStars.classList.add("is-bump");
    setTimeout(() => gtaStars.classList.remove("is-bump"), 720);
  }

  function deductFine(amount) {
    if (!amount) return;
    money -= amount;
    paintMoney();
    gtaFine.textContent = `−${amount.toLocaleString("ru-RU")} р`;
    gtaFine.hidden = true;
    void gtaFine.offsetWidth;
    gtaFine.hidden = false;
    clearTimeout(deductFine.timer);
    deductFine.timer = setTimeout(() => {
      gtaFine.hidden = true;
    }, 2600);
  }

  function applySignChrome() {
    const mode = currentMode();
    scenarioId = mode.id;
    const wide = mode.code === "5.15.1" || /\.jpe?g$/i.test(mode.icon || "");
    briefSign.src = mode.icon;
    briefSign.classList.toggle("is-wide", wide);
    briefCode.textContent = `Знак ${mode.code}`;
    const revealImg = $("#reveal-img");
    revealImg.src = mode.icon;
    revealImg.classList.toggle("is-wide", wide);
  }

  let garlandReady = false;

  function showView(view) {
    viewName.hidden = view !== "name";
    viewMode.hidden = view !== "mode";
    viewDrive.hidden = view !== "drive";
    if (view === "mode" && !garlandReady) {
      garlandReady = true;
      renderGarland();
    }
    if (view !== "drive") {
      setDrivingControls(false);
      terminateBtn.hidden = true;
      setGtaHudVisible(false);
      stopMusic();
    }
  }

  function setDrivingControls(visible) {
    pedals.hidden = !visible;
    viewDrive.classList.toggle("is-driving", visible);
    terminateBtn.hidden = !visible;
  }

  function renderGarland() {
    const host = $("#garland");
    if (!host) return;
    const tilts = [-14, -8, 6, -11, 10, -6, 12, -9, 7, -13, 5, -7];
    host.replaceChildren(
      ...GARLAND_ICONS.map((src, index) => {
        const img = document.createElement("img");
        img.className = "garland__bulb";
        img.src = src;
        img.alt = "";
        img.style.setProperty("--tilt", `${tilts[index % tilts.length]}deg`);
        img.style.animationDelay = `${(index % 5) * 0.18}s`;
        return img;
      }),
    );
  }

  function renderModes() {
    const ordered = [...modes].sort(
      (a, b) => (a.ticket || 99) - (b.ticket || 99),
    );
    modeGrid.replaceChildren(
      ...ordered.map((mode, index) => {
        const ticketNo = mode.ticket || index + 1;
        const opened = openedTickets.includes(mode.id);
        const button = document.createElement("button");
        button.type = "button";
        button.className = `ticket-card${opened ? " is-opened" : ""}`;
        button.dataset.scenario = mode.id;
        button.setAttribute("aria-label", `Билет ${ticketNo}`);
        button.innerHTML = `
          <span class="ticket-card__seal">${opened ? "✓" : "№"}</span>
          <span class="ticket-card__label">Билет ${ticketNo}</span>
          <span class="ticket-card__hint">${opened ? "уже тянули" : "закрыт"}</span>
        `;
        button.addEventListener("click", () => selectMode(mode.id));
        return button;
      }),
    );
  }

  function normalizeMode(mode, index) {
    const fallback =
      FALLBACK_MODES.find((item) => item.id === mode.id) ||
      FALLBACK_MODES[index] ||
      {};
    return {
      ...fallback,
      ...mode,
      ticket: mode.ticket ?? fallback.ticket ?? index + 1,
      fine_rub: mode.fine_rub ?? fallback.fine_rub ?? 0,
      // Every ticket uses the GTA live HUD.
      live_hud: true,
    };
  }

  async function loadModes() {
    try {
      await window.TSB.ready;
      const response = await window.TSB.fetch("api/scenarios");
      if (response.ok) {
        const data = await response.json();
        if (Array.isArray(data.scenarios) && data.scenarios.length) {
          modes = data.scenarios.map(normalizeMode);
        }
      }
    } catch (_) {
      /* keep fallbacks when the simulator is down */
    }
    if (!modes.some((mode) => mode.id === scenarioId)) {
      scenarioId = modes[0].id;
    }
    renderModes();
  }

  function selectMode(id) {
    scenarioId = id;
    localStorage.setItem(SCENARIO_KEY, id);
    markTicketOpened(id);
    renderModes();
    activateArt(viewDrive);
    applySignChrome();
    hudName.textContent = playerName;
    liveHudActive = Boolean(currentMode().live_hud);
    resetGtaHud();
    showView("drive");
    showBrief();
    // Music starts on the drive button, not while the ticket is still opening.
    setGtaHudVisible(liveHudActive);
    paintPlaceholder();
    if (socket) {
      socket.close();
      socket = null;
    }
  }

  function backToModes() {
    resetBust();
    releaseControls();
    episodeFinished = false;
    stopMusic();
    setGtaHudVisible(false);
    terminateBtn.hidden = true;
    if (socket) {
      socket.close();
      socket = null;
    }
    showView("mode");
  }

  function clearNameWarn() {
    nameOverride = false;
    nameWarn.hidden = true;
    nameConfirm.hidden = true;
    nameSubmit.hidden = false;
    nameInput.classList.remove("is-taken");
  }

  async function enterWithName(name, {force = false} = {}) {
    if (!force) {
      try {
        await window.TSB.ready;
        const response = await window.TSB.fetch(
          `api/name-check?name=${encodeURIComponent(name)}`,
        );
        if (response.ok) {
          const data = await response.json();
          if (data.taken && !nameOverride) {
            nameWarn.hidden = false;
            nameConfirm.hidden = false;
            nameSubmit.hidden = true;
            nameInput.classList.add("is-taken");
            return;
          }
        }
      } catch (_) {
        /* offline / first boot: allow through */
      }
    }
    playerName = name;
    localStorage.setItem(NAME_KEY, name);
    clearNameWarn();
    bindOpenedTicketsForName(name);
    showView("mode");
  }

  nameInput.value = localStorage.getItem(NAME_KEY) || "";
  nameInput.addEventListener("input", () => {
    if (!nameWarn.hidden) clearNameWarn();
  });
  nameForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const name = nameInput.value.replace(/\s+/g, " ").trim().slice(0, 32);
    if (!name) return;
    enterWithName(name, {force: nameOverride});
  });
  nameConfirm.addEventListener("click", () => {
    nameOverride = true;
    const name = nameInput.value.replace(/\s+/g, " ").trim().slice(0, 32);
    if (!name) return;
    enterWithName(name, {force: true});
  });
  $("#mode-back").addEventListener("click", () => showView("name"));
  $("#change-mode").addEventListener("click", backToModes);
  $("#result-change-mode").addEventListener("click", backToModes);

  function clearBustTimers() {
    while (bustTimers.length) clearTimeout(bustTimers.pop());
  }

  function resetBust() {
    clearBustTimers();
    freezeFrames = false;
    bust.hidden = true;
    bust.classList.remove("is-banner", "is-walking", "is-arrived", "is-settle");
    bustBubble.hidden = true;
    bustPanel.hidden = true;
    viewDrive.classList.remove("is-bust");
  }

  function stopBoot(done = false) {
    clearTimeout(bootTimer);
    bootTimer = 0;
    if (!done) {
      boot.hidden = true;
      bootFloor = 0;
      return;
    }
    bootFloor = 100;
    paintBoot(100);
    bootTimer = setTimeout(() => {
      boot.hidden = true;
      bootFloor = 0;
      bootTimer = 0;
    }, 320);
  }

  function paintBoot(pct) {
    const shown = Math.max(bootFloor, Math.min(100, Math.round(pct)));
    boot.hidden = false;
    bootRing.style.setProperty("--p", String(shown));
    bootPct.textContent = `${shown}%`;
    hudStatus.textContent = `Запуск симулятора · ${shown}%`;
  }

  function startBoot() {
    clearTimeout(bootTimer);
    const started = Date.now();
    bootFloor = 6;
    const tick = () => {
      const elapsed = Date.now() - started;
      const eased = 8 + Math.round(78 * (1 - Math.exp(-elapsed / 22000)));
      paintBoot(Math.min(88, eased));
      bootTimer = setTimeout(tick, 200);
    };
    tick();
  }

  function showBrief(titleHtml = null, text = null, button = "Начать") {
    const taskMode = titleHtml == null;
    stopBoot(false);
    resetBust();
    applySignChrome();
    setDrivingControls(false);
    // Keep theme + HUD for the ticket brief; stop only on errors / disconnect.
    if (!taskMode) {
      stopMusic();
      setGtaHudVisible(false);
    } else {
      setGtaHudVisible(liveHudActive);
    }
    briefSign.hidden = !taskMode;
    briefCode.hidden = !taskMode;
    briefTitle.innerHTML = titleHtml ?? BRIEF_TITLE_HTML;
    briefText.textContent = text ?? BRIEF_TEXT;
    startBtn.textContent = button;
    brief.hidden = false;
    result.hidden = true;
    wasted.hidden = true;
    clearTimeout(raidTimer);
    clearTimeout(wastedTimer);
    raid.hidden = true;
    raid.classList.remove("is-play");
    stage.classList.remove("is-wasted", "is-raid");
  }

  function orderViolations(items) {
    return [...items].sort((a, b) => {
      const rank = (item) => (item.kind === "off_road" ? 1 : 0);
      return rank(a) - rank(b);
    });
  }

  function groupViolations(items) {
    const ordered = orderViolations(items);
    const signs = ordered.filter((item) => item.kind !== "off_road");
    const offs = ordered.filter((item) => item.kind === "off_road");
    const groups = [];
    if (signs.length) {
      const sample = signs[0];
      const fine = signs.reduce((sum, item) => sum + (Number(item.fine_rub) || 0), 0);
      groups.push({
        title: signs.length > 1 ? `${sample.title || "Нарушение знака"} × ${signs.length}` : (sample.title || "Нарушение знака"),
        detail: sample.detail || "",
        law: sample.law || "",
        fine: fine
          ? (signs.length > 1
            ? `${Number(sample.fine_rub || 0).toLocaleString("ru-RU")} ₽ × ${signs.length}`
            : `${fine.toLocaleString("ru-RU")} ₽`)
          : (sample.penalty || ""),
      });
    }
    if (offs.length) {
      const sample = offs[0];
      const each = Number(sample.fine_rub) || 0;
      groups.push({
        title: offs.length > 1 ? `Съезд с дороги × ${offs.length}` : (sample.title || "Съезд с дороги"),
        detail: sample.detail || "",
        law: sample.law || "",
        fine: each
          ? (offs.length > 1
            ? `${each.toLocaleString("ru-RU")} ₽ × ${offs.length}`
            : `${each.toLocaleString("ru-RU")} ₽`)
          : (sample.penalty || ""),
      });
    }
    return groups;
  }

  function renderViolationList(items) {
    const groups = groupViolations(Array.isArray(items) ? items : []);
    if (!groups.length) {
      violationList.hidden = true;
      violationList.replaceChildren();
      return;
    }
    violationList.hidden = false;
    violationList.replaceChildren(
      ...groups.map((item) => {
        const li = document.createElement("li");
        const title = document.createElement("b");
        title.textContent = item.title;
        li.append(title);
        if (item.detail) {
          const detail = document.createElement("span");
          detail.textContent = item.detail;
          li.append(detail);
        }
        if (item.fine) {
          const fine = document.createElement("span");
          fine.className = "fine";
          fine.textContent = item.fine;
          li.append(fine);
        }
        if (item.law) {
          const law = document.createElement("span");
          law.textContent = item.law;
          li.append(law);
        }
        return li;
      }),
    );
  }

  function showResult({record, outcome, sign}) {
    setDrivingControls(false);
    stopMusic();
    const violations = orderViolations(outcome.violations || []);
    const failed = Boolean(record && (record.scd === false || !record.compliant || record.crashed))
      || outcome.kind === "crash"
      || outcome.kind === "pedestrian"
      || outcome.kind === "sign"
      || outcome.kind === "off_road"
      || outcome.kind === "timeout"
      || (outcome.kind === "terminate" && violations.length > 0);
    const showSign = Boolean((record && (record.scd || !record.compliant)) || failed);
    result.dataset.result = failed ? "failed" : "passed";
    $("#result-title").textContent = outcome.title;
    if (record?.scd) {
      $("#result-detail").textContent = `Время: ${record.time_s} с. ${outcome.detail}`;
    } else if (liveHudActive && !violations.length && outcome.kind !== "crash" && outcome.kind !== "pedestrian") {
      $("#result-detail").textContent = outcome.detail || "Всё ок — нарушений не зафиксировано.";
    } else {
      $("#result-detail").textContent = String(outcome.detail || "").replace(
        /Зафиксировано нарушений: (\d+)\./,
        "Зафиксировано нарушений: $1",
      );
    }
    const showList = liveHudActive && violations.length > 0;
    renderViolationList(showList ? violations : []);
    const sharedPenalty = Boolean(outcome.penalty) && !showList;
    $("#penalty").hidden = !sharedPenalty;
    $("#fineprint").hidden = !sharedPenalty;
    $("#penalty-text").textContent = outcome.penalty || "";
    $("#penalty-law").textContent = outcome.law || "";
    $("#reveal").hidden = !showSign;
    if (showSign) {
      const mode = currentMode();
      $("#reveal-img").src = mode.icon;
      $("#reveal-title").textContent = `Знак ${sign.code} «${sign.title}»`;
      $("#reveal-meaning").textContent = sign.meaning;
    }
    result.hidden = false;
    navigator.vibrate?.(failed ? 250 : [60, 40, 60]);
  }

  function playOffRoadBust({outcome}) {
    resetBust();
    freezeFrames = true;
    setDrivingControls(false);
    stopMusic();
    setGtaHudVisible(false);
    brief.hidden = true;
    result.hidden = true;
    viewDrive.classList.add("is-bust");
    $("#bust-banner-title").textContent = outcome.title || "Съезд с дороги";
    $("#bust-penalty-text").textContent = outcome.penalty || "";
    $("#bust-penalty-law").textContent = outcome.law || "";
    bust.hidden = false;
    hudStatus.textContent = "Нарушение";
    navigator.vibrate?.([40, 60, 120]);

    void bust.offsetWidth;
    bustTimers.push(setTimeout(() => bust.classList.add("is-banner"), 40));
    bustTimers.push(setTimeout(() => bust.classList.add("is-walking"), 480));

    let arrived = false;
    const finishWalk = () => {
      if (arrived) return;
      arrived = true;
      bustActor.removeEventListener("transitionend", onWalkEnd);
      bust.classList.add("is-arrived");
      bustBubble.hidden = false;
      bustTimers.push(setTimeout(() => {
        bustPanel.hidden = false;
        bust.classList.add("is-settle");
      }, 900));
    };

    const onWalkEnd = (event) => {
      if (event.target !== bustActor || event.propertyName !== "transform") return;
      finishWalk();
    };
    bustActor.addEventListener("transitionend", onWalkEnd);
    bustTimers.push(setTimeout(finishWalk, 2700));
  }

  function presentPendingResult() {
    if (!pendingResult) return;
    const next = pendingResult;
    pendingResult = null;
    wasted.hidden = true;
    showResult(next);
  }

  function finishRaidWithWasted() {
    raid.hidden = true;
    raid.classList.remove("is-play");
    stage.classList.remove("is-raid");
    playOnce(audio.wasted);
    wasted.hidden = false;
    stage.classList.add("is-wasted");
    hudStatus.textContent = "Wasted";
    clearTimeout(wastedTimer);
    wastedTimer = setTimeout(() => {
      wasted.hidden = true;
      crashSceneDone = true;
      presentPendingResult();
    }, 2600);
  }

  function startCrashScene(payload) {
    if (payload) pendingResult = payload;
    freezeFrames = true;
    setDrivingControls(false);
    stopMusic();
    brief.hidden = true;
    result.hidden = true;
    if (crashSceneStarted) {
      if (crashSceneDone) presentPendingResult();
      return;
    }
    wasted.hidden = true;
    crashSceneStarted = true;
    crashSceneDone = false;
    wastedShown = true;
    activateArt(raid);
    if (!firstViolationSoundPlayed) {
      firstViolationSoundPlayed = true;
      playOnce(audio.crash);
    }
    bumpStars(5);
    stage.classList.add("is-raid");
    raid.hidden = false;
    raid.classList.remove("is-play");
    void raid.offsetWidth;
    raid.classList.add("is-play");
    hudStatus.textContent = "ДТП";
    clearTimeout(raidTimer);
    raidTimer = setTimeout(finishRaidWithWasted, 11800);
  }

  function handleResult(payload) {
    const kind = payload.outcome && payload.outcome.kind;
    // Off-road no longer hard-stops the live ticket; if a non-live scenario
    // still ends that way, show the normal result sheet (no policeman skit).
    if (kind === "crash" || kind === "pedestrian" || (payload.outcome && payload.outcome.wasted)) {
      startCrashScene(payload);
      return;
    }
    resetBust();
    showResult(payload);
  }

  function onViolationEvent(event) {
    if (!liveHudActive || !event) return;
    if (!firstViolationSoundPlayed) {
      firstViolationSoundPlayed = true;
      playOnce(audio.crash);
    }
    if (event.adds_star) bumpStars(stars + 1);
    if (event.fine_rub) deductFine(Number(event.fine_rub) || 0);
    hudStatus.textContent = event.detail || "Нарушение зафиксировано";
  }

  function paintPlaceholder(text = "") {
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (!text) return;
    ctx.fillStyle = "#71717a";
    ctx.font = "500 28px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(text, canvas.width / 2, canvas.height / 2);
  }

  function wsUrl() {
    const url = new URL(window.TSB.ws("api/play"));
    url.searchParams.set("name", playerName);
    url.searchParams.set("scenario", scenarioId);
    return url.toString();
  }

  function send(payload) {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload));
  }

  function sendControls() {
    send({type: "control", ...controls});
  }

  async function start() {
    resetBust();
    brief.hidden = true;
    result.hidden = true;
    episodeFinished = false;
    releaseControls();
    liveHudActive = Boolean(currentMode().live_hud);
    resetGtaHud();
    setGtaHudVisible(liveHudActive);
    setDrivingControls(true);
    if (liveHudActive && audio.theme.paused) playTheme();
    if (socket && socket.readyState === WebSocket.OPEN) {
      send({type: "restart"});
      hudStatus.innerHTML = ROUTE_HINT_HTML;
      return;
    }
    await window.TSB.ready;
    if (!window.TSB.origin) {
      showBrief(
        "Симулятор недоступен",
        "Сервер симуляции сейчас не отвечает. Откройте свежую ссылку со страницы организатора.",
        "Повторить",
      );
      return;
    }
    connect();
  }

  function connect() {
    paintPlaceholder();
    startBoot();
    const ws = new WebSocket(wsUrl());
    ws.binaryType = "blob";
    socket = ws;
    let sawFrame = false;
    let stallTimer = 0;
    let quietTimer = 0;
    const bootDeadline = Date.now() + 130000;
    const armStall = () => {
      clearTimeout(stallTimer);
      clearTimeout(quietTimer);
      if (!sawFrame) {
        stallTimer = setTimeout(() => {
          if (socket !== ws || crashSceneStarted || episodeFinished) return;
          ws.serverError = true;
          ws.close();
          showBrief(
            "Симулятор не отвечает",
            "Запуск занял слишком много времени. Подождите минуту и попробуйте снова.",
            "Повторить",
          );
        }, Math.max(0, bootDeadline - Date.now()));
        return;
      }
      // A short gap is a slow tunnel, not a dead simulator. Closing here used
      // to kill a live drive and show "кадры перестали приходить".
      quietTimer = setTimeout(() => {
        if (socket !== ws || crashSceneStarted || episodeFinished) return;
        hudStatus.textContent = "Кадры задерживаются, симулятор на связи…";
      }, 8000);
      stallTimer = setTimeout(() => {
        if (socket !== ws || crashSceneStarted || episodeFinished) return;
        ws.serverError = true;
        ws.close();
        showBrief(
          "Симулятор не отвечает",
          "Кадры долго не приходят. Подождите минуту и попробуйте снова.",
          "Повторить",
        );
      }, 90000);
    };
    armStall();

    ws.addEventListener("open", sendControls);
    ws.addEventListener("message", (event) => {
      if (event.data instanceof Blob) {
        if (!sawFrame) stopBoot(true);
        sawFrame = true;
        armStall();
        if (!freezeFrames) drawFrame(event.data);
        return;
      }
      armStall();
      let data;
      try {
        data = JSON.parse(event.data);
      } catch (_) {
        return;
      }
      if (data.type === "tick" || (data.type === "booting" && sawFrame)) {
        return;
      } else if (data.type === "booting") {
        bootFloor = Math.max(bootFloor, 18);
        return;
      } else if (data.type === "ready") {
        bootFloor = Math.max(bootFloor, 92);
        paintBoot(92);
      } else if (data.type === "telemetry") {
        onTelemetry(data);
      } else if (data.type === "result") {
        handleResult(data);
      } else if (data.type === "error") {
        ws.serverError = true;
        stopMusic();
        if (!result.hidden || !bust.hidden || !wasted.hidden || !raid.hidden || crashSceneStarted) return;
        showBrief("Не получилось", data.message || "Ошибка симулятора", "Повторить");
      }
    });
    ws.addEventListener("close", () => {
      clearTimeout(stallTimer);
      clearTimeout(quietTimer);
      if (!sawFrame) stopBoot(false);
      if (socket !== ws) return;
      socket = null;
      releaseControls();
      stopMusic();
      if (!ws.serverError && result.hidden && bust.hidden && wasted.hidden && raid.hidden && !crashSceneStarted && !viewDrive.hidden) {
        showBrief(
          "Связь потеряна",
          "Проверьте интернет и попробуйте снова.",
          "Повторить",
        );
      }
    });
  }

  function onTelemetry(data) {
    hudSpeed.textContent = Math.round((Number(data.speed_mps) || 0) * 3.6);
    hudTime.textContent = (Number(data.elapsed_s) || 0).toFixed(1);
    if (data.live_hud) liveHudActive = true;
    if (data.new_violation) onViolationEvent(data.new_violation);
    if (typeof data.stars === "number" && data.stars > stars) bumpStars(data.stars);

    if (data.wasted && liveHudActive) {
      startCrashScene(pendingResult);
    }

    viewDrive.dataset.state = data.finished ? data.state : "ready";
    if (data.finished) {
      episodeFinished = true;
      releaseControls();
      setDrivingControls(false);
      if (!freezeFrames && !wastedShown && !crashSceneStarted) {
        hudStatus.textContent = data.result === "passed" ? "Финиш" : "Заезд окончен";
      }
    } else if (!crashSceneStarted && !controls.up && !controls.down && data.cruise_kmh > 0) {
      hudStatus.textContent = `Скорость удерживается · ${data.cruise_kmh} км/ч`;
    } else if (!crashSceneStarted && !data.new_violation) {
      hudStatus.innerHTML = ROUTE_HINT_HTML;
    }
  }

  async function drawFrame(blob) {
    if (drawing) {
      pendingFrame = blob;
      return;
    }
    drawing = true;
    try {
      const bitmap = await createImageBitmap(blob);
      if (!pendingFrame) ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close();
    } finally {
      drawing = false;
      if (pendingFrame && !freezeFrames) {
        const next = pendingFrame;
        pendingFrame = null;
        drawFrame(next);
      } else {
        pendingFrame = null;
      }
    }
  }

  function setControl(control, pressed) {
    if (episodeFinished) pressed = false;
    if (controls[control] === pressed) return;
    controls[control] = pressed;
    controlButtons
      .filter((button) => button.dataset.control === control)
      .forEach((button) => button.classList.toggle("is-pressed", pressed));
    sendControls();
  }

  function releaseControls() {
    pointers.clear();
    Object.keys(controls).forEach((control) => setControl(control, false));
  }

  controlButtons.forEach((button) => {
    button.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      button.setPointerCapture(event.pointerId);
      pointers.set(event.pointerId, button.dataset.control);
      setControl(button.dataset.control, true);
    });
    const release = (event) => {
      const control = pointers.get(event.pointerId);
      if (!control) return;
      pointers.delete(event.pointerId);
      setControl(control, [...pointers.values()].includes(control));
    };
    button.addEventListener("pointerup", release);
    button.addEventListener("pointercancel", release);
    button.addEventListener("lostpointercapture", release);
  });

  const keyControls = {ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down"};
  window.addEventListener("keydown", (event) => {
    const control = keyControls[event.key];
    if (!control || viewDrive.hidden) return;
    event.preventDefault();
    setControl(control, true);
  });
  window.addEventListener("keyup", (event) => {
    const control = keyControls[event.key];
    if (control) setControl(control, false);
  });

  setInterval(() => {
    if (Object.values(controls).some(Boolean)) sendControls();
  }, 100);

  window.addEventListener("blur", releaseControls);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) releaseControls();
  });
  viewDrive.addEventListener("contextmenu", (event) => event.preventDefault());
  document.addEventListener("gesturestart", (event) => event.preventDefault());

  startBtn.addEventListener("click", start);
  $("#retry-btn").addEventListener("click", start);
  $("#bust-retry").addEventListener("click", start);
  terminateBtn.addEventListener("click", () => {
    if (episodeFinished) return;
    send({type: "terminate"});
    hudStatus.textContent = "Завершение…";
  });

  loadModes();
})();
