const settingsSidebar = document.getElementById("settings-sidebar");
const settingsDetail = document.getElementById("settings-detail");
const cameraNavList = document.getElementById("settings-camera-nav");
const notifNavWrap = document.getElementById("notif-nav-wrap");
const navNotificationsBtn = document.getElementById("nav-notifications-btn");
const recAudioNavWrap = document.getElementById("recording-audio-nav-wrap");
const navRecAudioBtn = document.getElementById("nav-recording-audio-btn");
const storageNavWrap = document.getElementById("storage-nav-wrap");
const navStorageBtn = document.getElementById("nav-storage-btn");
const displayNavWrap = document.getElementById("display-nav-wrap");
const navDisplayBtn = document.getElementById("nav-display-btn");
const toggleAddBtn = document.getElementById("toggle-add-camera");
const cancelAddBtn = document.getElementById("cancel-add-camera");

const cameraDetailPanel = document.getElementById("camera-detail-panel");
const addCameraPanel = document.getElementById("add-camera-panel");
const notificationsPanel = document.getElementById("notifications-panel");
const recAudioPanel = document.getElementById("recording-audio-panel");
const storagePanel = document.getElementById("storage-panel");
const displayPanel = document.getElementById("display-panel");

const addForm = document.getElementById("add-camera-form");
const addMsg = document.getElementById("add-camera-msg");

const mobileSettingsQuery = window.matchMedia("(max-width: 900px)");
const reducedMotionSettingsQuery = window.matchMedia("(prefers-reduced-motion: reduce)");

let loadedCameras = [];
let activeView = "camera"; // "camera" | "notifications" | "display" | "add" | "none"
let selectedCameraId = null;
let activeTab = "audio"; // "audio" | "vision" | "connection"
let hasAppliedInitialRoute = false;

const liveAudioTelemetry = new Map(); // camId -> { rms, threshold, ambient, auto }
const audioHistory = window.AudioSparkline
  ? window.AudioSparkline.createAudioHistoryBuffer()
  : null;
let saveDebounceTimers = new Map();

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

const dbfsToPct = (dbfs) => Math.max(0, Math.min(100, ((Number(dbfs) + 90) / 90) * 100));

const {
  describeSensitivity,
  shortSensitivity,
  sliderToSensitivity,
  sensitivityToSlider,
  describeRoomLevel,
  dbfsToManualSensitivity,
  manualSensitivityToDbfs,
  autoAiConfidence,
  manualNoiseFloorDbfs,
  previewThresholdDbfs,
} = window.AudioSensitivity;
const thresholdPreview = window.AudioSensitivity.createPreviewHold();

const {
  resolveVideoTriggerMode,
  computeAudioFieldStates,
  computeVisionFieldStates,
  computeOnvifFieldStates,
} = window.SettingsConstraints;

const AUDIO_AUTO_PRESETS = [
  { pct: 80, label: "Hoog" },
  { pct: 60, label: "Normaal" },
  { pct: 35, label: "Rustig" },
  { pct: 15, label: "Alleen hard" },
];

const formatDbfs = (dbfs) => `${Number(dbfs).toFixed(1)} dBFS`;

function applyDisabledState(containerEl, controlEls, fieldState, hintHost = containerEl) {
  const disabled = Boolean(fieldState?.disabled);
  const reason = disabled ? fieldState?.reason || "" : "";
  const controls = controlEls
    ? typeof controlEls.length === "number" && !controlEls.tagName
      ? [...controlEls]
      : [controlEls]
    : [];
  for (const el of controls) {
    if (el) el.disabled = disabled;
  }
  if (containerEl) {
    containerEl.classList.toggle("is-disabled", disabled);
  }
  if (!hintHost) return;
  let hintEl = hintHost.querySelector(":scope > .field-disabled-hint");
  if (reason) {
    if (!hintEl) {
      hintEl = document.createElement("span");
      hintEl.className = "field-disabled-hint";
      hintHost.appendChild(hintEl);
    }
    hintEl.textContent = reason;
  } else if (hintEl) {
    hintEl.remove();
  }
}

/** Friendly name for a vision sensitivity percentage (same bands as the audio slider). */
function describeVisionSensitivity(pct) {
  if (pct < 25) return "Laag (alleen dichtbij en zeker)";
  if (pct < 50) return "Rustig (minder snel aanslaan)";
  if (pct <= 70) return "Normaal (gebalanceerd)";
  if (pct <= 85) return "Hoog (ook verder weg)";
  return "Maximaal (ook kleine of verre beweging)";
}

// Vision sensitivity 0..100% <-> (min_confidence 0.80..0.30, motion_threshold 0.020..0.003)
function visionConfigToSensitivity(vis) {
  const conf = Number(vis?.min_confidence ?? 0.6);
  return Math.max(0, Math.min(100, Math.round(((0.8 - conf) / 0.5) * 100)));
}

/** Badge text for the vision slider; rises as the slider moves towards "Streng". */
function formatVisionConfidence(minConfidence) {
  return `≥ ${Math.round(Number(minConfidence) * 100)}% zeker`;
}

function sensitivityToVisionParams(pct) {
  const clamped = Math.max(0, Math.min(100, Number(pct)));
  const min_confidence = Number((0.8 - (clamped / 100) * 0.5).toFixed(2));
  const motion_threshold = Number((0.02 - (clamped / 100) * 0.017).toFixed(3));
  return { min_confidence, motion_threshold };
}

function setBanner(el, text, type = "info") {
  if (!el) return;
  el.textContent = text;
  el.classList.remove("hidden", "ok", "error");
  if (type === "ok") el.classList.add("ok");
  if (type === "error") el.classList.add("error");
}

function setAutosaveState(camId, state, customText = "") {
  const pill = document.getElementById(`autosave-${camId}`);
  if (!pill) return;
  pill.classList.remove("saving", "saved", "error");
  if (state === "saving") {
    pill.textContent = "Opslaan…";
    pill.classList.add("saving");
  } else if (state === "saved") {
    pill.textContent = customText || "Opgeslagen ✓";
    pill.classList.add("saved");
  } else if (state === "error") {
    pill.textContent = customText || "Opslaan mislukt";
    pill.classList.add("error");
  } else {
    pill.textContent = "Automatisch opslaan";
  }
}

function scheduleDebounced(key, delayMs, fn) {
  const existing = saveDebounceTimers.get(key);
  if (existing) clearTimeout(existing);
  saveDebounceTimers.set(
    key,
    setTimeout(() => {
      saveDebounceTimers.delete(key);
      fn();
    }, delayMs),
  );
}

function summarizeAudioShort(trig) {
  if (!trig || trig.mode === "off") return "Uit";
  if (trig.auto_threshold) return `Auto · ${shortSensitivity(trig.sensitivity_pct ?? 60)}`;
  if (trig.mode === "ai") return "Slim";
  if (trig.mode === "ai_or_volume") return "Slim+";
  return `${trig.threshold_dbfs} dBFS`;
}

function summarizeVideoShort(vision, onvif) {
  const mode = resolveVideoTriggerMode({
    visionEnabled: Boolean(vision && vision.enabled),
    onvifEnabled: Boolean(onvif && onvif.enabled),
  });
  if (mode === "both") return "YOLO + ONVIF";
  if (mode === "onvif") return `ONVIF · ${(onvif && onvif.port) || 8000}`;
  if (mode === "vision") return "YOLO";
  return "Uit";
}

function summarizeCameraSubline(cam) {
  if (!cam.enabled) return "Camera uitgeschakeld";
  const parts = [];
  if (cam.audio_trigger && cam.audio_trigger.mode !== "off") {
    parts.push(`Geluid: ${cam.audio_trigger.auto_threshold ? "Auto" : "Aan"}`);
  } else {
    parts.push("Geluid: Uit");
  }
  parts.push(`Beeld: ${summarizeVideoShort(cam.vision, cam.onvif)}`);
  return parts.join(" · ");
}

function syncUrlState() {
  const params = new URLSearchParams(location.search);
  if (activeView === "camera" && selectedCameraId) {
    params.set("camera_id", selectedCameraId);
    params.set("tab", activeTab);
  } else if (
    activeView === "notifications" ||
    activeView === "recording-audio" ||
    activeView === "storage" ||
    activeView === "display"
  ) {
    params.delete("camera_id");
    params.set("tab", activeView);
  }
  const qs = params.toString();
  const nextUrl = `${location.pathname}${qs ? `?${qs}` : ""}`;
  history.replaceState(null, "", nextUrl);
}

function parkSettingsPanelsInDesktop() {
  for (const panel of [
    cameraDetailPanel,
    addCameraPanel,
    notificationsPanel,
    recAudioPanel,
    storagePanel,
    displayPanel,
  ]) {
    if (!panel) continue;
    panel.classList.remove("is-inline");
    if (settingsDetail && panel.parentElement !== settingsDetail) {
      settingsDetail.appendChild(panel);
    }
  }
}

function syncSettingsPlacement() {
  const isMobile = mobileSettingsQuery.matches;
  document.querySelectorAll(".settings-nav-cam").forEach((el) => {
    const isCurrent = activeView === "camera" && el.dataset.cameraId === selectedCameraId;
    el.classList.toggle("active", isCurrent);
    const selectBtn = el.querySelector(".settings-nav-select");
    if (selectBtn) {
      selectBtn.setAttribute("aria-expanded", String(isCurrent && isMobile));
    }
  });
  const notifActive = activeView === "notifications";
  navNotificationsBtn.classList.toggle("active", notifActive);
  navNotificationsBtn.setAttribute("aria-expanded", String(notifActive && isMobile));
  if (notifNavWrap) {
    notifNavWrap.classList.toggle("active", notifActive && isMobile);
  }
  const recAudioActive = activeView === "recording-audio";
  if (navRecAudioBtn) {
    navRecAudioBtn.classList.toggle("active", recAudioActive);
    navRecAudioBtn.setAttribute("aria-expanded", String(recAudioActive && isMobile));
  }
  if (recAudioNavWrap) {
    recAudioNavWrap.classList.toggle("active", recAudioActive && isMobile);
  }
  const storageActive = activeView === "storage";
  if (navStorageBtn) {
    navStorageBtn.classList.toggle("active", storageActive);
    navStorageBtn.setAttribute("aria-expanded", String(storageActive && isMobile));
  }
  if (storageNavWrap) {
    storageNavWrap.classList.toggle("active", storageActive && isMobile);
  }
  const displayActive = activeView === "display";
  navDisplayBtn.classList.toggle("active", displayActive);
  navDisplayBtn.setAttribute("aria-expanded", String(displayActive && isMobile));
  displayNavWrap.classList.toggle("active", displayActive && isMobile);

  if (!isMobile) {
    parkSettingsPanelsInDesktop();
    return;
  }

  parkSettingsPanelsInDesktop();
  if (activeView === "camera" && selectedCameraId) {
    const targetLi = cameraNavList.querySelector(
      `.settings-nav-cam[data-camera-id="${CSS.escape(selectedCameraId)}"]`,
    );
    if (targetLi) {
      cameraDetailPanel.classList.add("is-inline");
      targetLi.appendChild(cameraDetailPanel);
    }
  } else if (activeView === "notifications" && notifNavWrap) {
    notificationsPanel.classList.add("is-inline");
    notifNavWrap.appendChild(notificationsPanel);
  } else if (activeView === "recording-audio" && recAudioNavWrap && recAudioPanel) {
    recAudioPanel.classList.add("is-inline");
    recAudioNavWrap.appendChild(recAudioPanel);
  } else if (activeView === "storage" && storageNavWrap && storagePanel) {
    storagePanel.classList.add("is-inline");
    storageNavWrap.appendChild(storagePanel);
  } else if (activeView === "display") {
    displayPanel.classList.add("is-inline");
    displayNavWrap.appendChild(displayPanel);
  } else if (activeView === "add" && settingsSidebar) {
    addCameraPanel.classList.add("is-inline");
    settingsSidebar.prepend(addCameraPanel);
  }
}

function showPanel(view, { scrollMobile = false } = {}) {
  activeView = view;
  cameraDetailPanel.classList.toggle("hidden", view !== "camera");
  addCameraPanel.classList.toggle("hidden", view !== "add");
  notificationsPanel.classList.toggle("hidden", view !== "notifications");
  if (recAudioPanel) recAudioPanel.classList.toggle("hidden", view !== "recording-audio");
  if (view === "recording-audio") refreshRecordingAudioInfo();
  if (storagePanel) storagePanel.classList.toggle("hidden", view !== "storage");
  displayPanel.classList.toggle("hidden", view !== "display");
  syncSettingsPlacement();
  syncUrlState();

  if (scrollMobile && mobileSettingsQuery.matches && view !== "none") {
    const anchorEl =
      view === "add"
        ? addCameraPanel
        : view === "notifications"
          ? notifNavWrap
          : view === "recording-audio"
            ? recAudioNavWrap
            : view === "storage"
              ? storageNavWrap
              : view === "display"
              ? displayNavWrap
              : cameraNavList.querySelector(
                `.settings-nav-cam[data-camera-id="${CSS.escape(selectedCameraId || "")}"]`,
              );
    if (anchorEl) {
      requestAnimationFrame(() => {
        anchorEl.scrollIntoView({
          behavior: reducedMotionSettingsQuery.matches ? "auto" : "smooth",
          block: "nearest",
        });
      });
    }
  }
}

async function persistCameraOrder(orderedIds) {
  await fetch("/api/setup/order", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ camera_ids: orderedIds }),
  });
}

function updateSidebarCameraRow(cam) {
  const li = cameraNavList.querySelector(`.settings-nav-cam[data-camera-id="${CSS.escape(cam.id)}"]`);
  if (!li) return;
  const titleEl = li.querySelector(".settings-nav-title");
  const subEl = li.querySelector(".settings-nav-sub");
  const dotEl = li.querySelector(".cam-status-dot");
  if (titleEl) titleEl.textContent = cam.title || cam.name;
  const tagEl = li.querySelector(".cam-id-tag");
  if (tagEl) tagEl.textContent = tagEl.title = cameraDeviceLabel(cam);
  if (subEl) subEl.textContent = summarizeCameraSubline(cam);
  if (dotEl) {
    dotEl.classList.toggle("on", Boolean(cam.enabled));
    dotEl.title = cam.enabled ? "Actief" : "Uitgeschakeld";
  }
}

function renderSidebarNav() {
  parkSettingsPanelsInDesktop();
  cameraNavList.innerHTML = "";
  if (loadedCameras.length === 0) {
    cameraNavList.innerHTML = `<li class="panel-sub" style="padding: 0.5rem;">Nog geen camera's gekoppeld.</li>`;
    syncSettingsPlacement();
    return;
  }

  loadedCameras.forEach((cam, idx) => {
    const isCurrent = activeView === "camera" && cam.id === selectedCameraId;
    const li = document.createElement("li");
    li.className = `settings-nav-item settings-nav-cam${isCurrent ? " active" : ""}`;
    li.dataset.cameraId = cam.id;

    const displayTitle = cam.title || cam.name;

    li.innerHTML = `
      <div class="settings-nav-cam-row">
        <button type="button" class="settings-nav-select" aria-expanded="${isCurrent && mobileSettingsQuery.matches}">
          <div class="settings-nav-item-main">
            <span class="settings-nav-title-row">
              <span class="settings-nav-title">${escapeHtml(displayTitle)}</span>
              ${cameraDeviceTagHtml(cam)}
            </span>
            <span class="settings-nav-sub">${escapeHtml(summarizeCameraSubline(cam))}</span>
          </div>
          <span class="settings-nav-cam-badges">
            <span class="cam-status-dot${cam.enabled ? " on" : ""}" title="${cam.enabled ? "Actief" : "Uitgeschakeld"}" aria-hidden="true"></span>
            <svg class="settings-inline-chevron" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="6 9 12 15 18 9" />
            </svg>
          </span>
        </button>
        <div class="settings-nav-order">
          <button type="button" class="btn-order-sm" data-move="up" title="Camera hoger zetten" aria-label="Zet ${escapeHtml(displayTitle)} hoger" ${idx === 0 ? "disabled" : ""}>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>
          </button>
          <button type="button" class="btn-order-sm" data-move="down" title="Camera lager zetten" aria-label="Zet ${escapeHtml(displayTitle)} lager" ${idx === loadedCameras.length - 1 ? "disabled" : ""}>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>
          </button>
        </div>
      </div>
    `;

    li.querySelector(".settings-nav-select").addEventListener("click", () => {
      if (mobileSettingsQuery.matches && activeView === "camera" && selectedCameraId === cam.id) {
        showPanel("none");
        return;
      }
      selectedCameraId = cam.id;
      renderCameraDetail();
      showPanel("camera", { scrollMobile: true });
    });

    li.querySelectorAll(".btn-order-sm").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const dir = btn.dataset.move;
        const swapIdx = dir === "up" ? idx - 1 : idx + 1;
        if (swapIdx < 0 || swapIdx >= loadedCameras.length) return;
        const next = [...loadedCameras];
        [next[idx], next[swapIdx]] = [next[swapIdx], next[idx]];
        loadedCameras = next;
        renderSidebarNav();
        await persistCameraOrder(loadedCameras.map((c) => c.id));
      });
    });

    cameraNavList.appendChild(li);
  });
  syncSettingsPlacement();
}

function renderCameraDetail() {
  const cam = loadedCameras.find((c) => c.id === selectedCameraId);
  if (!cam) {
    cameraDetailPanel.innerHTML = `<p class="panel-sub">Kies links een camera om de instellingen aan te passen.</p>`;
    return;
  }

  const trig = cam.audio_trigger;
  const vis = cam.vision || { enabled: false, classes: [] };
  const onvif = cam.onvif || {
    enabled: false,
    port: 8000,
    events: ["motion"],
    record_duration_seconds: 30,
    extend_tail_seconds: 15,
    max_duration_seconds: 120,
    cooldown_seconds: 5,
    extend_on_retrigger: true,
  };
  const passPlaceholder = cam.has_password ? "•••••••• (ongewijzigd laten)" : "Optioneel…";
  const displayTitle = cam.title || cam.name;

  const isAutoAudio = Boolean(trig.auto_threshold);
  const currentAutoPct = Number(trig.sensitivity_pct ?? 60);
  const currentManualSens = dbfsToManualSensitivity(trig.threshold_dbfs);
  const isCustomAutoPct = !AUDIO_AUTO_PRESETS.some((p) => p.pct === currentAutoPct);
  const currentVisionSens = visionConfigToSensitivity(vis);
  const recSec = Number(trig.record_duration_seconds || 30);
  const visRecSec = Number(vis.record_duration_seconds || 30);
  const visPoll = Number(vis.poll_interval_seconds || 1.0);
  const onvifRecSec = Number(onvif.record_duration_seconds || 30);
  const onvifPort = Number(onvif.port || 8000);
  const onvifEvents = Array.isArray(onvif.events) ? onvif.events : ["motion"];
  const videoMode = resolveVideoTriggerMode({
    visionEnabled: Boolean(vis.enabled),
    onvifEnabled: Boolean(onvif.enabled),
  });
  const showVisionBlock = videoMode === "vision" || videoMode === "both";
  const showOnvifBlock = videoMode === "onvif" || videoMode === "both";
  const isCameraAudioOff = cam.audio_mode === "off";

  cameraDetailPanel.innerHTML = `
    <div class="settings-detail-header">
      <div class="settings-detail-meta">
        <div class="settings-detail-title-row">
          <h2 id="detail-heading-${escapeHtml(cam.id)}">${escapeHtml(displayTitle)}</h2>
          ${cameraDeviceTagHtml(cam, `detail-tag-${cam.id}`)}
        </div>
        <p class="panel-sub">Wijzigingen in schakelaars en schuifregelaars worden direct opgeslagen.</p>
      </div>
      <div class="settings-header-actions">
        <span class="autosave-pill mono" id="autosave-${escapeHtml(cam.id)}" role="status" aria-live="polite">Automatisch opslaan</span>
        <a href="/#camera=${encodeURIComponent(cam.id)}" class="btn-secondary btn-live-jump">Live beeld →</a>
      </div>
    </div>

    <!-- Top Quick Bar: Alias + Active + Notifications -->
    <section class="camera-quick-bar" aria-label="Basisinstellingen">
      <div class="field camera-alias-field">
        <label for="quick-title-${escapeHtml(cam.id)}">Naam of plek in huis</label>
        <input
          id="quick-title-${escapeHtml(cam.id)}"
          type="text"
          class="text-input-clean"
          value="${escapeHtml(cam.title || cam.name)}"
          placeholder="Bijv. Woonkamer, bureau…"
          autocomplete="off"
        />
      </div>
      <div class="camera-quick-toggles">
        <label class="checkbox-row">
          <input type="checkbox" id="quick-enabled-${escapeHtml(cam.id)}" ${cam.enabled ? "checked" : ""} />
          <span>Camera actief</span>
        </label>
        <label class="checkbox-row${!cam.enabled ? " is-disabled" : ""}">
          <input type="checkbox" id="quick-notif-${escapeHtml(cam.id)}" ${cam.notifications_enabled !== false ? "checked" : ""} ${!cam.enabled ? "disabled" : ""} />
          <span>Meldingen sturen</span>
        </label>
      </div>
    </section>

    <div class="settings-banner-warn${cam.enabled ? " hidden" : ""}" id="camera-disabled-banner-${escapeHtml(cam.id)}" role="note">
      Camera is uitgeschakeld — opnames en meldingen zijn gepauzeerd. Je kunt instellingen wel alvast voorbereiden.
    </div>

    <!-- 3 Calm Section Tabs -->
    <div class="settings-tabs" role="tablist" aria-label="Onderdelen voor ${escapeHtml(displayTitle)}">
      <button type="button" role="tab" class="settings-tab${activeTab === "audio" ? " active" : ""}" data-tab="audio" aria-selected="${activeTab === "audio"}">
        <span class="settings-tab-label">Geluid</span>
        <span class="tab-pill mono" data-pill="audio">${escapeHtml(summarizeAudioShort(trig))}</span>
      </button>
      <button type="button" role="tab" class="settings-tab${activeTab === "vision" ? " active" : ""}" data-tab="vision" aria-selected="${activeTab === "vision"}">
        <span class="settings-tab-label">Beeld</span>
        <span class="tab-pill mono" data-pill="vision">${escapeHtml(summarizeVideoShort(vis, onvif))}</span>
      </button>
      <button type="button" role="tab" class="settings-tab${activeTab === "connection" ? " active" : ""}" data-tab="connection" aria-selected="${activeTab === "connection"}">
        <span class="settings-tab-label">Verbinding</span>
        <span class="tab-pill mono">${escapeHtml(cam.host)}</span>
      </button>
    </div>

    <!-- PANE 1: GELUID -->
    <div class="settings-form-stack tab-pane${activeTab === "audio" ? "" : " hidden"}" id="audio-pane-${escapeHtml(cam.id)}" data-pane="audio">
      <div class="settings-banner-warn${isCameraAudioOff ? "" : " hidden"}" id="audio-off-banner-${escapeHtml(cam.id)}" role="note">
        <span>Opname-audio staat uit op het tabblad Verbinding. Geluidsdetectie werkt pas weer als je audio inschakelt.</span>
        <button type="button" class="btn-secondary btn-xs" id="goto-connection-${escapeHtml(cam.id)}">Open Verbinding</button>
      </div>

      <fieldset id="audio-fieldset-${escapeHtml(cam.id)}" class="settings-fieldset${isCameraAudioOff ? " is-disabled" : ""}" ${isCameraAudioOff ? "disabled" : ""}>
      <section class="settings-group">
        <div class="settings-group-head">
          <h3 class="settings-group-title">Wanneer opnemen op geluid?</h3>
          <p class="form-section-help">Kies hoe de microfoon van deze camera een opname mag starten.</p>
        </div>
        <div class="mode-cards-grid" role="radiogroup" aria-label="Geluidsmodus">
          ${[
            ["off", "Uit", "Geen automatische opname op geluid"],
            ["ai", "Slimme herkenning", "Alleen bij spraak, huisdier, bel of alarm"],
            ["ai_or_volume", "Slim + hard geluid", "Herkende geluiden én onverwacht hard lawaai"],
            ["volume", "Elk duidelijk geluid", "Neem op zodra het geluid boven de grens komt"],
          ]
            .map(
              ([val, title, desc]) => `
            <label class="mode-choice-card${trig.mode === val ? " is-selected" : ""}">
              <input type="radio" name="audio_mode_choice_${escapeHtml(cam.id)}" value="${val}" ${trig.mode === val ? "checked" : ""} />
              <span class="mode-choice-title">${title}</span>
              <span class="mode-choice-desc">${desc}</span>
            </label>`,
            )
            .join("")}
        </div>
      </section>

      <section class="settings-group audio-ai-only${trig.mode === "ai" || trig.mode === "ai_or_volume" ? "" : " hidden"}">
        <div class="settings-group-head">
          <h3 class="settings-group-title">Op welke geluiden letten?</h3>
          <p class="form-section-help">Vink aan wat belangrijk is. Laat alles open om op elk herkend geluid te reageren.</p>
        </div>
        <div class="ai-class-pills">
          ${[
            ["speech", "Spraak"],
            ["dog", "Hond"],
            ["cat", "Kat"],
            ["doorbell", "Deurbel"],
            ["alarm", "Alarm"],
            ["impact", "Harde klap"],
          ]
            .map(
              ([val, label]) => `
            <label class="ai-class-pill">
              <input type="checkbox" name="ai_class" value="${val}" ${(trig.ai_classes || []).includes(val) ? "checked" : ""} />
              <span>${label}</span>
            </label>`,
            )
            .join("")}
        </div>
      </section>

      <section class="settings-group audio-active-only${trig.mode === "off" ? " hidden" : ""}">
        <div class="settings-group-head">
          <div class="settings-group-title-split">
            <h3 class="settings-group-title">Gevoeligheid</h3>
            <div class="segmented-mini" role="group" aria-label="Drempelmethode">
              <button type="button" class="seg-mini-btn${isAutoAudio ? " active" : ""}" data-auto="true">Automatisch</button>
              <button type="button" class="seg-mini-btn${!isAutoAudio ? " active" : ""}" data-auto="false">Handmatig</button>
            </div>
          </div>
          <p class="form-section-help" id="audio-auto-help-${escapeHtml(cam.id)}">
            ${
              isAutoAudio
                ? "Past zich continu aan op het rustige achtergrondgeluid in deze ruimte, zodat airco, regen of verkeer geen valse opnames geeft."
                : "Vaste opnamegrens. Schuif terwijl je naar de live geluidsbalk hieronder kijkt."
            }
          </p>
        </div>

        <div class="friendly-slider-card">
          <div id="audio-auto-controls-${escapeHtml(cam.id)}" class="${isAutoAudio ? "" : "hidden"}">
            <div class="slider-top-row">
              <span class="slider-main-label">Gevoeligheid (automatisch)</span>
              <span class="slider-pct-badge mono" id="audio-sens-auto-val-${escapeHtml(cam.id)}" title="Berekende opnamegrens op basis van achtergrondgeluid">Auto</span>
            </div>
            <div class="preset-pills" id="audio-auto-presets-${escapeHtml(cam.id)}" role="group" aria-label="Automatische gevoeligheid">
              ${AUDIO_AUTO_PRESETS.map(
                ({ pct, label }) =>
                  `<button type="button" class="preset-pill${currentAutoPct === pct ? " active" : ""}" data-pct="${pct}">${label}</button>`,
              ).join("")}
              ${
                isCustomAutoPct
                  ? `<button type="button" class="preset-pill active" data-pct="${currentAutoPct}" data-custom="true">Aangepast (${currentAutoPct}%)</button>`
                  : ""
              }
            </div>
          </div>

          <div id="audio-manual-controls-${escapeHtml(cam.id)}" class="${isAutoAudio ? "hidden" : ""}">
            <div class="slider-top-row">
              <label for="audio-sens-${escapeHtml(cam.id)}" class="slider-main-label" id="audio-sens-desc-${escapeHtml(cam.id)}">
                Vaste opnamegrens — ${describeSensitivity(currentManualSens)}
              </label>
              <span class="slider-pct-badge mono" id="audio-sens-manual-val-${escapeHtml(cam.id)}" title="Vaste drempel waarboven een opname start">${formatDbfs(trig.threshold_dbfs)}</span>
            </div>
            <input
              id="audio-sens-${escapeHtml(cam.id)}"
              type="range"
              class="friendly-range"
              min="0"
              max="100"
              step="5"
              value="${sensitivityToSlider(currentManualSens)}"
              aria-valuetext="${escapeHtml(`Vaste opnamegrens — ${describeSensitivity(currentManualSens)}`)}"
            />
            <div class="slider-scale-labels">
              <span>-60 dBFS (gevoelig)</span>
              <span>-38 dBFS</span>
              <span>-15 dBFS (streng)</span>
            </div>
          </div>

          <!-- Live Room Sound Meter -->
          <div class="settings-live-meter">
            <div class="settings-live-meter-head">
              <span id="live-room-desc-${escapeHtml(cam.id)}">Wachten op live microfoonsignaal…</span>
              <span class="mono" id="live-room-meta-${escapeHtml(cam.id)}"></span>
            </div>
            <div class="meter-track settings-meter-track">
              <div class="meter-fill" id="settings-meter-fill-${escapeHtml(cam.id)}"></div>
              <div class="meter-noise-floor hidden" id="settings-meter-ambient-${escapeHtml(cam.id)}" title="Gemeten achtergrondgeluid"></div>
              <div class="meter-threshold" id="settings-meter-thresh-${escapeHtml(cam.id)}" style="left: ${dbfsToPct(trig.threshold_dbfs)}%" title="Actieve opnamegrens"></div>
            </div>
            <div class="audio-sparkline-wrap">
              <div class="audio-sparkline-head">
                <span class="audio-sparkline-title">30s verloop</span>
                <span class="audio-sparkline-stats mono" id="spark-stats-${escapeHtml(cam.id)}">Wachten op samples…</span>
                <button type="button" class="btn-ghost-xs" id="spark-reset-${escapeHtml(cam.id)}" title="Wis 30s verloop en piek">Reset</button>
              </div>
              <svg class="audio-sparkline-svg" id="spark-svg-${escapeHtml(cam.id)}" viewBox="0 0 360 76" preserveAspectRatio="none" role="img" aria-label="30 seconden geluidsverloop in dBFS">
                <defs>
                  <clipPath id="spark-clip-${escapeHtml(cam.id)}">
                    <rect id="spark-clip-rect-${escapeHtml(cam.id)}" x="28" y="6" width="328" height="0" />
                  </clipPath>
                </defs>
                <line class="spark-grid" x1="28" y1="20.22" x2="356" y2="20.22" />
                <text class="spark-grid-label" x="24" y="23.22">-20</text>
                <line class="spark-grid" x1="28" y1="34.44" x2="356" y2="34.44" />
                <text class="spark-grid-label" x="24" y="37.44">-40</text>
                <line class="spark-grid" x1="28" y1="48.67" x2="356" y2="48.67" />
                <text class="spark-grid-label" x="24" y="51.67">-60</text>
                <path class="spark-area" id="spark-area-${escapeHtml(cam.id)}" d="" />
                <line class="spark-ambient hidden" id="spark-ambient-${escapeHtml(cam.id)}" x1="28" y1="0" x2="356" y2="0" />
                <polyline class="spark-line" id="spark-line-${escapeHtml(cam.id)}" points="" />
                <polyline class="spark-line-above" id="spark-line-above-${escapeHtml(cam.id)}" points="" clip-path="url(#spark-clip-${escapeHtml(cam.id)})" />
                <line class="spark-threshold hidden" id="spark-thresh-${escapeHtml(cam.id)}" x1="28" y1="0" x2="356" y2="0" />
              </svg>
              <div class="audio-sparkline-legend">
                <span><i class="spark-swatch is-signal"></i>Signaal</span>
                <span><i class="spark-swatch is-above"></i>Boven grens</span>
                <span><i class="spark-swatch is-thresh"></i>Drempel</span>
                <span><i class="spark-swatch is-ambient"></i>Ruisvloer</span>
                <span class="audio-sparkline-axis mono">30s → nu</span>
              </div>
            </div>
          </div>
        </div>

        <div class="setup-form" style="margin-top: 0.35rem;">
          <div class="field wide">
            <label>Lengte van een opname</label>
            <div class="preset-pills" id="audio-dur-presets-${escapeHtml(cam.id)}">
              <button type="button" class="preset-pill${recSec === 15 ? " active" : ""}" data-rec="15" data-tail="10" data-max="60">Kort (15s)</button>
              <button type="button" class="preset-pill${recSec === 30 ? " active" : ""}" data-rec="30" data-tail="15" data-max="120">Standaard (30s)</button>
              <button type="button" class="preset-pill${recSec === 60 ? " active" : ""}" data-rec="60" data-tail="30" data-max="300">Lang (1 min)</button>
              ${![15, 30, 60].includes(recSec) ? `<button type="button" class="preset-pill active" data-custom="true">Aangepast (${recSec}s)</button>` : ""}
            </div>
          </div>
          <label class="checkbox-row">
            <input type="checkbox" name="extend_on_retrigger" ${trig.extend_on_retrigger ? "checked" : ""} />
            <span>Blijf doorfilmen zolang het geluid aanhoudt</span>
          </label>
          <label class="checkbox-row">
            <input type="checkbox" name="speech_bandpass" ${trig.speech_bandpass ? "checked" : ""} />
            <span>Wind- &amp; bromfilter (focust op stemgeluid)</span>
          </label>
          <label class="checkbox-row" id="audio-vad-row-${escapeHtml(cam.id)}">
            <input type="checkbox" name="vad_enabled" ${trig.vad_enabled ? "checked" : ""} />
            <span>Alleen menselijke spraak bevestigen (Silero VAD)</span>
          </label>
        </div>

        <details class="advanced-details">
          <summary>Geavanceerde audio-details (exacte dBFS &amp; seconden)</summary>
          <div class="advanced-details-body setup-form">
            <div class="field" id="field-adv-thresh-${escapeHtml(cam.id)}">
              <label for="adv-thresh-${escapeHtml(cam.id)}">Handmatige drempel (dBFS)</label>
              <input id="adv-thresh-${escapeHtml(cam.id)}" type="number" name="threshold_dbfs" min="-90" max="0" step="1" value="${trig.threshold_dbfs}" />
            </div>
            <div class="field" id="field-adv-floor-${escapeHtml(cam.id)}">
              <label for="adv-floor-${escapeHtml(cam.id)}">Handmatige AI-ruisvloer (dBFS)</label>
              <input id="adv-floor-${escapeHtml(cam.id)}" type="number" name="ai_noise_floor_dbfs" min="-90" max="-10" step="1" value="${trig.ai_noise_floor_dbfs ?? -60}" />
            </div>
            <div class="field" id="field-adv-aiconf-${escapeHtml(cam.id)}">
              <label for="adv-aiconf-${escapeHtml(cam.id)}">Minimale AI-zekerheid (0.05–1.0)</label>
              <input id="adv-aiconf-${escapeHtml(cam.id)}" type="number" name="ai_min_confidence" min="0.05" max="1.0" step="0.05" value="${trig.ai_min_confidence ?? 0.4}" />
            </div>
            <div class="field" id="field-adv-vadthresh-${escapeHtml(cam.id)}">
              <label for="adv-vadthresh-${escapeHtml(cam.id)}">VAD spraakdrempel (0.1–0.95)</label>
              <input id="adv-vadthresh-${escapeHtml(cam.id)}" type="number" name="vad_threshold" min="0.1" max="0.95" step="0.05" value="${trig.vad_threshold ?? 0.5}" />
            </div>
            <div class="field">
              <label for="adv-mindur-${escapeHtml(cam.id)}">Minimale geluidsduur (sec)</label>
              <input id="adv-mindur-${escapeHtml(cam.id)}" type="number" name="min_duration_seconds" min="0" max="30" step="0.1" value="${trig.min_duration_seconds}" />
            </div>
            <div class="field">
              <label for="adv-recdur-${escapeHtml(cam.id)}">Startduur opname (sec)</label>
              <input id="adv-recdur-${escapeHtml(cam.id)}" type="number" name="record_duration_seconds" min="5" max="3600" step="1" value="${trig.record_duration_seconds}" />
            </div>
            <div class="field" id="field-adv-tail-${escapeHtml(cam.id)}">
              <label for="adv-tail-${escapeHtml(cam.id)}">Uitloop bij verlenging (sec)</label>
              <input id="adv-tail-${escapeHtml(cam.id)}" type="number" name="extend_tail_seconds" min="0" max="600" step="1" value="${trig.extend_tail_seconds}" />
            </div>
            <div class="field" id="field-adv-maxdur-${escapeHtml(cam.id)}">
              <label for="adv-maxdur-${escapeHtml(cam.id)}">Maximale opnameduur (sec)</label>
              <input id="adv-maxdur-${escapeHtml(cam.id)}" type="number" name="max_duration_seconds" min="10" max="7200" step="5" value="${trig.max_duration_seconds}" />
            </div>
            <div class="field">
              <label for="adv-cool-${escapeHtml(cam.id)}">Rusttijd na opname (sec)</label>
              <input id="adv-cool-${escapeHtml(cam.id)}" type="number" name="cooldown_seconds" min="0" max="300" step="1" value="${trig.cooldown_seconds}" />
            </div>
          </div>
        </details>
      </section>
      </fieldset>
    </div>

    <!-- PANE 2: BEELD (YOLO OF ONVIF) -->
    <div class="settings-form-stack tab-pane${activeTab === "vision" ? "" : " hidden"}" id="vision-pane-${escapeHtml(cam.id)}" data-pane="vision">
      <section class="settings-group">
        <div class="settings-group-head">
          <h3 class="settings-group-title">Hoe wil je beeldtriggers detecteren?</h3>
          <p class="form-section-help">Kies één methode om dubbel opnemen en onnodige CPU-belasting te voorkomen.</p>
        </div>
        <div class="mode-cards-grid mode-cards-3" role="radiogroup" aria-label="Beelddetectiemodus">
          ${[
            ["off", "Uit", "Geen automatische beeldopname"],
            ["vision", "Slimme beeldherkenning (YOLO)", "Lokale AI op persoon, hond en kat"],
            ["onvif", "Camera-events (ONVIF)", "Laag CPU-gebruik — camera meldt events zelf"],
          ]
            .map(
              ([val, title, desc]) => `
            <label class="mode-choice-card${videoMode === val ? " is-selected" : ""}">
              <input type="radio" name="video_mode_choice_${escapeHtml(cam.id)}" value="${val}" ${videoMode === val ? "checked" : ""} />
              <span class="mode-choice-title">${title}</span>
              <span class="mode-choice-desc">${desc}</span>
            </label>`,
            )
            .join("")}
        </div>
        <div class="settings-banner-warn${videoMode === "both" ? "" : " hidden"}" id="video-both-banner-${escapeHtml(cam.id)}" role="alert">
          Beide modi (YOLO en ONVIF) stonden tegelijk aan in een oude configuratie. Kies hierboven één modus om dubbel opnemen te voorkomen.
        </div>
      </section>

      <section class="settings-group vision-mode-only${showVisionBlock ? "" : " hidden"}">
        <div class="settings-group-head">
          <h3 class="settings-group-title">Waarop moet de camera letten?</h3>
          <p class="form-section-help">Geen selectie betekent automatisch letten op persoon, kat én hond.</p>
        </div>
        <div class="setup-form">
          <label class="checkbox-row wide">
            <input type="checkbox" name="record_on_detect" ${vis.record_on_detect !== false ? "checked" : ""} />
            <span>Start opname zodra iets in beeld komt</span>
          </label>
        </div>
        <div class="ai-class-pills">
          ${[
            ["person", "Persoon"],
            ["dog", "Hond"],
            ["cat", "Kat"],
          ]
            .map(
              ([val, label]) => `
            <label class="ai-class-pill">
              <input type="checkbox" name="vision_class" value="${val}" ${(vis.classes || []).includes(val) ? "checked" : ""} />
              <span>${label}</span>
            </label>`,
            )
            .join("")}
        </div>

        <div class="friendly-slider-card">
          <div class="slider-top-row">
            <label for="vision-sens-${escapeHtml(cam.id)}" class="slider-main-label" id="vision-sens-desc-${escapeHtml(cam.id)}">
              ${describeVisionSensitivity(currentVisionSens)}
            </label>
            <span class="slider-pct-badge mono" id="vision-sens-val-${escapeHtml(cam.id)}" title="Minimale zekerheid van de herkenning">${formatVisionConfidence(vis.min_confidence ?? 0.6)}</span>
          </div>
          <input
            id="vision-sens-${escapeHtml(cam.id)}"
            type="range"
            class="friendly-range"
            min="0"
            max="100"
            step="5"
            value="${sensitivityToSlider(currentVisionSens)}"
            aria-valuetext="${escapeHtml(describeVisionSensitivity(currentVisionSens))}"
          />
          <div class="slider-scale-labels">
            <span>Gevoelig (ook ver weg)</span>
            <span>Normaal</span>
            <span>Streng (dichtbij &amp; zeker)</span>
          </div>
        </div>

        <div class="setup-form">
          <div class="field">
            <label>Kijksnelheid</label>
            <div class="preset-pills" id="vision-poll-presets-${escapeHtml(cam.id)}">
              <button type="button" class="preset-pill${visPoll >= 2.0 ? " active" : ""}" data-poll="2.0">Rustig (2s)</button>
              <button type="button" class="preset-pill${visPoll > 0.6 && visPoll < 2.0 ? " active" : ""}" data-poll="1.0">Normaal (1s)</button>
              <button type="button" class="preset-pill${visPoll <= 0.6 ? " active" : ""}" data-poll="0.5">Snel (0,5s)</button>
            </div>
          </div>
          <div class="field" id="field-vision-dur-presets-${escapeHtml(cam.id)}">
            <label>Opnameduur bij detectie</label>
            <div class="preset-pills" id="vision-dur-presets-${escapeHtml(cam.id)}">
              <button type="button" class="preset-pill${visRecSec === 15 ? " active" : ""}" data-vrec="15" data-vtail="10" data-vmax="60">Kort (15s)</button>
              <button type="button" class="preset-pill${visRecSec === 30 ? " active" : ""}" data-vrec="30" data-vtail="15" data-vmax="120">Standaard (30s)</button>
              <button type="button" class="preset-pill${visRecSec === 60 ? " active" : ""}" data-vrec="60" data-vtail="30" data-vmax="300">Lang (1 min)</button>
              ${![15, 30, 60].includes(visRecSec) ? `<button type="button" class="preset-pill active" data-custom="true">Aangepast (${visRecSec}s)</button>` : ""}
            </div>
          </div>
          <label class="checkbox-row wide" id="vision-extend-row-${escapeHtml(cam.id)}">
            <input type="checkbox" name="vision_extend_on_retrigger" ${vis.extend_on_retrigger !== false ? "checked" : ""} />
            <span>Blijf doorfilmen zolang het object in beeld blijft</span>
          </label>
        </div>

        <details class="advanced-details">
          <summary>Geavanceerde beeldparameters</summary>
          <div class="advanced-details-body setup-form">
            <div class="field">
              <label for="vis-conf-${escapeHtml(cam.id)}">Minimale zekerheid (0.10–1.0)</label>
              <input id="vis-conf-${escapeHtml(cam.id)}" type="number" name="min_confidence" min="0.1" max="1.0" step="0.05" value="${vis.min_confidence ?? 0.6}" />
            </div>
            <div class="field">
              <label for="vis-mot-${escapeHtml(cam.id)}">Bewegingsdrempel (0–0.50)</label>
              <input id="vis-mot-${escapeHtml(cam.id)}" type="number" name="motion_threshold" min="0" max="0.5" step="0.002" value="${vis.motion_threshold ?? 0.008}" />
            </div>
            <div class="field">
              <label for="vis-poll-${escapeHtml(cam.id)}">Controle-interval (sec)</label>
              <input id="vis-poll-${escapeHtml(cam.id)}" type="number" name="poll_interval_seconds" min="0.5" max="10" step="0.5" value="${vis.poll_interval_seconds ?? 1.0}" />
            </div>
            <div class="field" id="field-vis-dur-${escapeHtml(cam.id)}">
              <label for="vis-dur-${escapeHtml(cam.id)}">Startduur opname (sec)</label>
              <input id="vis-dur-${escapeHtml(cam.id)}" type="number" name="record_duration_seconds" min="5" max="3600" step="1" value="${vis.record_duration_seconds ?? 30}" />
            </div>
            <div class="field" id="field-vis-tail-${escapeHtml(cam.id)}">
              <label for="vis-tail-${escapeHtml(cam.id)}">Uitloop bij verlenging (sec)</label>
              <input id="vis-tail-${escapeHtml(cam.id)}" type="number" name="extend_tail_seconds" min="0" max="600" step="1" value="${vis.extend_tail_seconds ?? 15}" />
            </div>
            <div class="field" id="field-vis-maxdur-${escapeHtml(cam.id)}">
              <label for="vis-maxdur-${escapeHtml(cam.id)}">Maximale opnameduur (sec)</label>
              <input id="vis-maxdur-${escapeHtml(cam.id)}" type="number" name="max_duration_seconds" min="10" max="7200" step="5" value="${vis.max_duration_seconds ?? 120}" />
            </div>
          </div>
        </details>
      </section>

      <section class="settings-group onvif-mode-only${showOnvifBlock ? "" : " hidden"}">
        <div class="settings-group-head">
          <h3 class="settings-group-title">ONVIF camera-events (PullPoint)</h3>
          <p class="form-section-help">Laat de camera zelf beweging of slimme herkenning melden via het lokale netwerk. Gebruikt hetzelfde adres en login als RTSP.</p>
        </div>
        <div class="setup-form">
          <div class="field">
            <label for="onvif-port-${escapeHtml(cam.id)}">ONVIF poort</label>
            <input id="onvif-port-${escapeHtml(cam.id)}" type="number" name="onvif_port" min="1" max="65535" value="${onvifPort}" inputmode="numeric" />
          </div>
          <div class="field">
            <label>Snelle merk-preset</label>
            <div class="preset-pills" id="onvif-port-presets-${escapeHtml(cam.id)}">
              <button type="button" class="preset-pill${onvifPort === 8000 ? " active" : ""}" data-port="8000">Reolink (8000)</button>
              <button type="button" class="preset-pill${onvifPort === 888 ? " active" : ""}" data-port="888">Foscam (888)</button>
              <button type="button" class="preset-pill${onvifPort === 80 ? " active" : ""}" data-port="80">Hikvision (80)</button>
              <button type="button" class="preset-pill${onvifPort === 2020 ? " active" : ""}" data-port="2020">Tapo (2020)</button>
            </div>
          </div>
        </div>
        <div class="settings-form-footer" style="margin-top: 0.5rem;">
          <div class="setup-status-banner mono hidden" id="onvif-test-msg-${escapeHtml(cam.id)}" role="status" aria-live="polite"></div>
          <div class="form-actions">
            <button type="button" class="btn-secondary" id="test-onvif-${escapeHtml(cam.id)}">Test ONVIF</button>
          </div>
        </div>
        <div id="onvif-probe-details-${escapeHtml(cam.id)}" class="hidden"></div>

        <div class="settings-group-head" style="margin-top: 0.35rem;">
          <h3 class="settings-group-title">Op welke camera-events opnemen?</h3>
          <p class="form-section-help">Laat alles leeg om op elk herkend ONVIF-event te reageren. Niet elke camera meldt alle vier de types.</p>
        </div>
        <div class="ai-class-pills">
          ${[
            ["motion", "Beweging"],
            ["person", "Persoon"],
            ["pet", "Dier"],
            ["vehicle", "Voertuig"],
          ]
            .map(
              ([val, label]) => `
            <label class="ai-class-pill">
              <input type="checkbox" name="onvif_event" value="${val}" ${onvifEvents.includes(val) ? "checked" : ""} />
              <span>${label}</span>
            </label>`,
            )
            .join("")}
        </div>

        <div class="setup-form" style="margin-top: 0.5rem;">
          <div class="field wide">
            <label>Opnameduur bij ONVIF-event</label>
            <div class="preset-pills" id="onvif-dur-presets-${escapeHtml(cam.id)}">
              <button type="button" class="preset-pill${onvifRecSec === 15 ? " active" : ""}" data-orec="15" data-otail="10" data-omax="60">Kort (15s)</button>
              <button type="button" class="preset-pill${onvifRecSec === 30 ? " active" : ""}" data-orec="30" data-otail="15" data-omax="120">Standaard (30s)</button>
              <button type="button" class="preset-pill${onvifRecSec === 60 ? " active" : ""}" data-orec="60" data-otail="30" data-omax="300">Lang (1 min)</button>
              ${![15, 30, 60].includes(onvifRecSec) ? `<button type="button" class="preset-pill active" data-custom="true">Aangepast (${onvifRecSec}s)</button>` : ""}
            </div>
          </div>
          <label class="checkbox-row wide">
            <input type="checkbox" name="onvif_extend_on_retrigger" ${onvif.extend_on_retrigger !== false ? "checked" : ""} />
            <span>Blijf doorfilmen zolang nieuwe events binnenkomen</span>
          </label>
        </div>

        <details class="advanced-details">
          <summary>Geavanceerde ONVIF-duur &amp; cooldown</summary>
          <div class="advanced-details-body setup-form">
            <div class="field">
              <label for="onvif-dur-${escapeHtml(cam.id)}">Startduur opname (sec)</label>
              <input id="onvif-dur-${escapeHtml(cam.id)}" type="number" name="onvif_record_duration_seconds" min="5" max="3600" step="1" value="${onvif.record_duration_seconds ?? 30}" />
            </div>
            <div class="field" id="field-onvif-tail-${escapeHtml(cam.id)}">
              <label for="onvif-tail-${escapeHtml(cam.id)}">Uitloop bij verlenging (sec)</label>
              <input id="onvif-tail-${escapeHtml(cam.id)}" type="number" name="onvif_extend_tail_seconds" min="0" max="600" step="1" value="${onvif.extend_tail_seconds ?? 15}" />
            </div>
            <div class="field" id="field-onvif-maxdur-${escapeHtml(cam.id)}">
              <label for="onvif-maxdur-${escapeHtml(cam.id)}">Maximale opnameduur (sec)</label>
              <input id="onvif-maxdur-${escapeHtml(cam.id)}" type="number" name="onvif_max_duration_seconds" min="10" max="7200" step="5" value="${onvif.max_duration_seconds ?? 120}" />
            </div>
            <div class="field">
              <label for="onvif-cool-${escapeHtml(cam.id)}">Rusttijd na opname (sec)</label>
              <input id="onvif-cool-${escapeHtml(cam.id)}" type="number" name="onvif_cooldown_seconds" min="0" max="300" step="1" value="${onvif.cooldown_seconds ?? 5}" />
            </div>
          </div>
        </details>
      </section>
    </div>

    <!-- PANE 3: VERBINDING (Explicit Test & Save) -->
    <form class="settings-form-stack tab-pane${activeTab === "connection" ? "" : " hidden"}" id="setup-form-${escapeHtml(cam.id)}" data-pane="connection" autocomplete="off">
      <section class="settings-group">
        <div class="settings-group-head">
          <h3 class="settings-group-title">Netwerk &amp; RTSP-verbinding</h3>
          <p class="form-section-help">Pas alleen aan als het IP-adres of wachtwoord van de camera op je netwerk is gewijzigd.</p>
        </div>
        <div class="setup-form">
          <div class="field">
            <label for="conn-host-${escapeHtml(cam.id)}">IP-adres of hostnaam</label>
            <input id="conn-host-${escapeHtml(cam.id)}" type="text" name="host" required value="${escapeHtml(cam.host)}" autocomplete="off" spellcheck="false" />
          </div>
          <div class="field">
            <label for="conn-path-${escapeHtml(cam.id)}">Hoofdstream pad</label>
            <input id="conn-path-${escapeHtml(cam.id)}" type="text" name="path" required value="${escapeHtml(cam.path)}" autocomplete="off" spellcheck="false" />
          </div>
          <div class="field">
            <label for="conn-user-${escapeHtml(cam.id)}">Gebruikersnaam</label>
            <input id="conn-user-${escapeHtml(cam.id)}" type="text" name="username" value="${escapeHtml(cam.username)}" autocomplete="off" spellcheck="false" />
          </div>
          <div class="field">
            <label for="conn-pass-${escapeHtml(cam.id)}">Camera-wachtwoord</label>
            <input id="conn-pass-${escapeHtml(cam.id)}" type="password" name="password" placeholder="${passPlaceholder}" autocomplete="new-password" />
          </div>
        </div>

        <details class="advanced-details">
          <summary>Geavanceerde stream- &amp; codec-instellingen</summary>
          <div class="advanced-details-body setup-form">
            <div class="field">
              <label for="conn-sub-${escapeHtml(cam.id)}">Substream pad (voor lichtere beeldherkenning)</label>
              <input id="conn-sub-${escapeHtml(cam.id)}" type="text" name="sub_path" value="${escapeHtml(cam.sub_path ?? "")}" placeholder="/h264Preview_01_sub…" autocomplete="off" spellcheck="false" />
            </div>
            <div class="field">
              <label for="conn-port-${escapeHtml(cam.id)}">RTSP poort</label>
              <input id="conn-port-${escapeHtml(cam.id)}" type="number" name="port" required min="1" max="65535" value="${cam.port}" inputmode="numeric" />
            </div>
            <div class="field">
              <label for="conn-name-${escapeHtml(cam.id)}">Interne mapnaam</label>
              <input id="conn-name-${escapeHtml(cam.id)}" type="text" name="name" required value="${escapeHtml(cam.name)}" autocomplete="off" />
            </div>
            <div class="field">
              <label for="conn-audio-${escapeHtml(cam.id)}">Audio-verwerking bij opname</label>
              <select id="conn-audio-${escapeHtml(cam.id)}" name="audio_mode" class="select-input">
                <option value="auto" ${cam.audio_mode === "auto" || !cam.audio_mode ? "selected" : ""}>Automatisch (aanbevolen)</option>
                <option value="resample" ${cam.audio_mode === "resample" ? "selected" : ""}>Altijd AAC hercoderen</option>
                <option value="copy" ${cam.audio_mode === "copy" ? "selected" : ""}>Origineel audiospoor kopiëren</option>
                <option value="off" ${cam.audio_mode === "off" ? "selected" : ""}>Geen geluid (uit)</option>
              </select>
            </div>
            <div class="field">
              <label for="conn-vendor-${escapeHtml(cam.id)}">Merk</label>
              <input id="conn-vendor-${escapeHtml(cam.id)}" type="text" name="vendor" required value="${escapeHtml(cam.vendor)}" autocomplete="off" />
            </div>
            <div class="field">
              <label for="conn-model-${escapeHtml(cam.id)}">Model</label>
              <input id="conn-model-${escapeHtml(cam.id)}" type="text" name="model" required value="${escapeHtml(cam.model)}" autocomplete="off" />
            </div>
          </div>
        </details>
      </section>

      <div class="settings-form-footer">
        <div class="setup-status-banner mono hidden" id="setup-msg-${escapeHtml(cam.id)}" role="status" aria-live="polite"></div>
        <div class="form-actions">
          <button type="button" class="btn-secondary" id="test-conn-${escapeHtml(cam.id)}">Test verbinding</button>
          <button type="submit" class="btn-primary">Verbinding opslaan</button>
        </div>
      </div>
    </form>
  `;

  // Tab switching
  const selectTab = (nextTab) => {
    activeTab = nextTab;
    cameraDetailPanel.querySelectorAll(".settings-tab").forEach((b) => {
      const isSel = b.dataset.tab === activeTab;
      b.classList.toggle("active", isSel);
      b.setAttribute("aria-selected", String(isSel));
    });
    cameraDetailPanel.querySelectorAll(".tab-pane").forEach((pane) => {
      pane.classList.toggle("hidden", pane.dataset.pane !== activeTab);
    });
    syncUrlState();
  };

  cameraDetailPanel.querySelectorAll(".settings-tab").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => selectTab(tabBtn.dataset.tab));
  });

  bindCameraInteractiveControls(cam, selectTab);
  paintLiveTelemetryIntoSettings(cam.id);
}

function bindCameraInteractiveControls(cam, selectTab) {
  const camId = cam.id;
  const getCam = () => loadedCameras.find((c) => c.id === camId) || cam;

  // --- 0. Quick Bar (Title, Active, Notifications) ---
  const quickTitle = document.getElementById(`quick-title-${camId}`);
  const quickEnabled = document.getElementById(`quick-enabled-${camId}`);
  const quickNotif = document.getElementById(`quick-notif-${camId}`);
  const quickNotifRow = quickNotif?.closest(".checkbox-row");
  const cameraDisabledBanner = document.getElementById(`camera-disabled-banner-${camId}`);
  const detailHeading = document.getElementById(`detail-heading-${camId}`);
  const sparkResetBtn = document.getElementById(`spark-reset-${camId}`);
  if (sparkResetBtn) {
    sparkResetBtn.addEventListener("click", () => {
      audioHistory?.clear(camId);
      paintAudioSparkline(camId);
    });
  }

  const syncCameraEnabledBanner = (enabled) => {
    if (cameraDisabledBanner) cameraDisabledBanner.classList.toggle("hidden", enabled);
    if (quickNotif) quickNotif.disabled = !enabled;
    if (quickNotifRow) quickNotifRow.classList.toggle("is-disabled", !enabled);
  };

  const saveQuickMetadata = async (patch) => {
    setAutosaveState(camId, "saving");
    try {
      const res = await fetch(`/api/setup/cameras/${encodeURIComponent(camId)}/quick`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!res.ok) throw new Error("Opslaan mislukt");
      const updated = await res.json();
      const idx = loadedCameras.findIndex((c) => c.id === camId);
      if (idx !== -1) loadedCameras[idx] = updated;
      syncCameraEnabledBanner(Boolean(updated.enabled));
      if (detailHeading) detailHeading.textContent = updated.title || updated.name;
      const detailTag = document.getElementById(`detail-tag-${camId}`);
      if (detailTag) detailTag.textContent = detailTag.title = cameraDeviceLabel(updated);
      updateSidebarCameraRow(updated);
      setAutosaveState(camId, "saved");
    } catch {
      syncCameraEnabledBanner(Boolean(getCam().enabled));
      setAutosaveState(camId, "error");
    }
  };

  quickTitle.addEventListener("input", () => {
    const val = quickTitle.value;
    if (detailHeading) detailHeading.textContent = val.trim() || getCam().name;
    scheduleDebounced(`quick-title-${camId}`, 500, () => {
      saveQuickMetadata({ title: val });
    });
  });

  quickEnabled.addEventListener("change", () => {
    syncCameraEnabledBanner(quickEnabled.checked);
    saveQuickMetadata({ enabled: quickEnabled.checked });
  });

  quickNotif.addEventListener("change", () => {
    saveQuickMetadata({ notifications_enabled: quickNotif.checked });
  });

  // --- 1. Audio Pane (Instant / Debounced Auto-Save) ---
  const audioPane = document.getElementById(`audio-pane-${camId}`);
  const audioOffBanner = document.getElementById(`audio-off-banner-${camId}`);
  const audioFieldset = document.getElementById(`audio-fieldset-${camId}`);
  const gotoConnBtn = document.getElementById(`goto-connection-${camId}`);
  if (gotoConnBtn) {
    gotoConnBtn.addEventListener("click", () => selectTab("connection"));
  }
  const audioAutoControls = document.getElementById(`audio-auto-controls-${camId}`);
  const audioManualControls = document.getElementById(`audio-manual-controls-${camId}`);
  const audioAutoPresets = document.getElementById(`audio-auto-presets-${camId}`);
  const audioSensSlider = document.getElementById(`audio-sens-${camId}`);
  const audioSensDesc = document.getElementById(`audio-sens-desc-${camId}`);
  const audioSensManualVal = document.getElementById(`audio-sens-manual-val-${camId}`);
  const audioAutoHelp = document.getElementById(`audio-auto-help-${camId}`);
  const audioVadRow = document.getElementById(`audio-vad-row-${camId}`);
  const audioVadCb = audioPane.querySelector('input[name="vad_enabled"]');
  const audioExtendCb = audioPane.querySelector('input[name="extend_on_retrigger"]');
  const advThreshInput = document.getElementById(`adv-thresh-${camId}`);
  const advFloorInput = document.getElementById(`adv-floor-${camId}`);
  const advAiConfInput = document.getElementById(`adv-aiconf-${camId}`);
  const advVadThreshInput = document.getElementById(`adv-vadthresh-${camId}`);
  const advMinDurInput = document.getElementById(`adv-mindur-${camId}`);
  const advRecDurInput = document.getElementById(`adv-recdur-${camId}`);
  const advTailInput = document.getElementById(`adv-tail-${camId}`);
  const advMaxDurInput = document.getElementById(`adv-maxdur-${camId}`);
  const advCoolInput = document.getElementById(`adv-cool-${camId}`);

  /** Puts the manual slider, its label, and its badge on a manual sensitivity percentage. */
  const showManualAudioSensitivity = (pct, thresholdDbfs = manualSensitivityToDbfs(pct)) => {
    const labelText = `Vaste opnamegrens — ${describeSensitivity(pct)}`;
    audioSensSlider.value = String(sensitivityToSlider(pct));
    audioSensDesc.textContent = labelText;
    audioSensSlider.setAttribute("aria-valuetext", labelText);
    if (audioSensManualVal) audioSensManualVal.textContent = formatDbfs(thresholdDbfs);
  };

  let isAutoMode = Boolean(getCam().audio_trigger.auto_threshold);
  let currentAutoPct = Number(getCam().audio_trigger.sensitivity_pct ?? 60);

  const getSelectedAudioMode = () => {
    const radio = audioPane.querySelector(
      `input[name="audio_mode_choice_${CSS.escape(camId)}"]:checked`,
    );
    return radio ? radio.value : getCam().audio_trigger.mode;
  };

  const syncAudioFieldConstraints = () => {
    const aiClasses = [...audioPane.querySelectorAll('input[name="ai_class"]:checked')].map(
      (el) => el.value,
    );
    const states = computeAudioFieldStates({
      audioMode: getCam().audio_mode || "auto",
      triggerMode: getSelectedAudioMode(),
      autoThreshold: isAutoMode,
      aiClasses,
      vadEnabled: Boolean(audioVadCb?.checked),
      extendOnRetrigger: Boolean(audioExtendCb?.checked),
    });

    if (audioOffBanner) audioOffBanner.classList.toggle("hidden", !states.allDisabled);
    if (audioFieldset) {
      audioFieldset.disabled = states.allDisabled;
      audioFieldset.classList.toggle("is-disabled", states.allDisabled);
    }
    if (audioAutoControls) audioAutoControls.classList.toggle("hidden", !states.showAutoPresets);
    if (audioManualControls) {
      audioManualControls.classList.toggle("hidden", !states.showManualSlider);
    }

    if (states.allDisabled) return;

    applyDisabledState(
      document.getElementById(`field-adv-thresh-${camId}`),
      advThreshInput,
      states.thresholdDbfs,
    );
    applyDisabledState(
      document.getElementById(`field-adv-floor-${camId}`),
      advFloorInput,
      states.aiNoiseFloorDbfs,
    );
    applyDisabledState(
      document.getElementById(`field-adv-aiconf-${camId}`),
      advAiConfInput,
      states.aiMinConfidence,
    );
    applyDisabledState(audioVadRow, audioVadCb, states.vadEnabled);
    applyDisabledState(
      document.getElementById(`field-adv-vadthresh-${camId}`),
      advVadThreshInput,
      states.vadThreshold,
    );
    applyDisabledState(
      document.getElementById(`field-adv-tail-${camId}`),
      advTailInput,
      states.extendTailSeconds,
    );
    applyDisabledState(
      document.getElementById(`field-adv-maxdur-${camId}`),
      advMaxDurInput,
      states.maxDurationSeconds,
    );
  };

  const collectAndSaveAudio = async () => {
    setAutosaveState(camId, "saving");
    const mode = getSelectedAudioMode();
    const recDur = Math.max(5, Number(advRecDurInput.value || 30));
    const maxDur = Math.max(recDur, Number(advMaxDurInput.value || 120));
    advMaxDurInput.value = String(maxDur);

    const payload = {
      mode,
      auto_threshold: isAutoMode,
      sensitivity_pct: currentAutoPct,
      threshold_dbfs: Number(advThreshInput.value),
      ai_noise_floor_dbfs: Number(advFloorInput.value),
      ai_min_confidence: Number(advAiConfInput.value || 0.4),
      min_duration_seconds: Number(advMinDurInput.value || 0.5),
      record_duration_seconds: recDur,
      extend_tail_seconds: Number(advTailInput.value || 15),
      max_duration_seconds: maxDur,
      cooldown_seconds: Number(advCoolInput.value || 10),
      extend_on_retrigger: Boolean(audioExtendCb?.checked),
      speech_bandpass: audioPane.querySelector('input[name="speech_bandpass"]').checked,
      vad_enabled: Boolean(audioVadCb?.checked),
      vad_threshold: Number(advVadThreshInput?.value || 0.5),
      ai_classes: [...audioPane.querySelectorAll('input[name="ai_class"]:checked')].map(
        (el) => el.value,
      ),
    };

    try {
      const res = await fetch(`/api/cameras/${encodeURIComponent(camId)}/trigger`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error("Fout bij opslaan");
      const updatedCam = await res.json();
      const idx = loadedCameras.findIndex((c) => c.id === camId);
      if (idx !== -1) {
        loadedCameras[idx] = { ...loadedCameras[idx], audio_trigger: updatedCam.audio_trigger };
        updateSidebarCameraRow(loadedCameras[idx]);
      }
      const pill = cameraDetailPanel.querySelector('[data-pill="audio"]');
      if (pill) pill.textContent = summarizeAudioShort(updatedCam.audio_trigger);
      setAutosaveState(camId, "saved");
    } catch {
      setAutosaveState(camId, "error");
    }
  };

  // Mode radio cards
  audioPane
    .querySelectorAll(`input[name="audio_mode_choice_${CSS.escape(camId)}"]`)
    .forEach((radio) => {
      radio.addEventListener("change", () => {
        const mode = radio.value;
        audioPane.querySelectorAll(".mode-choice-card").forEach((card) => {
          card.classList.toggle("is-selected", card.contains(radio) && radio.checked);
        });
        audioPane.querySelectorAll(".audio-active-only").forEach((el) => {
          el.classList.toggle("hidden", mode === "off");
        });
        audioPane.querySelectorAll(".audio-ai-only").forEach((el) => {
          el.classList.toggle("hidden", mode !== "ai" && mode !== "ai_or_volume");
        });
        syncAudioFieldConstraints();
        collectAndSaveAudio();
      });
    });

  // Auto vs Manual segmented buttons
  audioPane.querySelectorAll(".seg-mini-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      isAutoMode = btn.dataset.auto === "true";
      audioPane.querySelectorAll(".seg-mini-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      const previewPct = isAutoMode
        ? currentAutoPct
        : dbfsToManualSensitivity(advThreshInput.value);
      if (!isAutoMode) {
        showManualAudioSensitivity(previewPct, Number(advThreshInput.value));
      }
      thresholdPreview.set(camId, isAutoMode, previewPct);
      paintThresholdPreview(camId, isAutoMode, previewPct);
      audioAutoHelp.textContent = isAutoMode
        ? "Past zich continu aan op het rustige achtergrondgeluid in deze ruimte, zodat airco, regen of verkeer geen valse opnames geeft."
        : "Vaste opnamegrens. Schuif terwijl je naar de live geluidsbalk hieronder kijkt.";
      syncAudioFieldConstraints();
      collectAndSaveAudio();
    });
  });

  // Auto sensitivity preset pills
  if (audioAutoPresets) {
    audioAutoPresets.querySelectorAll(".preset-pill").forEach((btn) => {
      if (btn.dataset.custom) return;
      btn.addEventListener("click", () => {
        currentAutoPct = Number(btn.dataset.pct);
        advAiConfInput.value = String(autoAiConfidence(currentAutoPct));
        audioAutoPresets.querySelectorAll(".preset-pill").forEach((b) => {
          if (b.dataset.custom) b.remove();
          else b.classList.toggle("active", b === btn);
        });
        thresholdPreview.set(camId, true, currentAutoPct);
        paintThresholdPreview(camId, true, currentAutoPct);
        collectAndSaveAudio();
      });
    });
  }

  // Manual audio sensitivity slider
  audioSensSlider.addEventListener("input", () => {
    const pct = sliderToSensitivity(audioSensSlider.value);
    const nextDbfs = manualSensitivityToDbfs(pct);
    showManualAudioSensitivity(pct, nextDbfs);
    advThreshInput.value = String(nextDbfs);
    advFloorInput.value = String(manualNoiseFloorDbfs(nextDbfs));
    thresholdPreview.set(camId, false, pct);
    paintThresholdPreview(camId, false, pct);
    scheduleDebounced(`audio-sens-${camId}`, 350, collectAndSaveAudio);
  });

  // Audio duration presets
  audioPane.querySelectorAll(`#audio-dur-presets-${CSS.escape(camId)} .preset-pill`).forEach((btn) => {
    if (btn.dataset.custom) return;
    btn.addEventListener("click", () => {
      advRecDurInput.value = btn.dataset.rec;
      advTailInput.value = btn.dataset.tail;
      advMaxDurInput.value = btn.dataset.max;
      audioPane
        .querySelectorAll(`#audio-dur-presets-${CSS.escape(camId)} .preset-pill`)
        .forEach((b) => b.classList.toggle("active", b === btn));
      collectAndSaveAudio();
    });
  });

  // Checkboxes & AI classes
  audioPane
    .querySelectorAll('input[name="ai_class"], input[name="extend_on_retrigger"], input[name="speech_bandpass"], input[name="vad_enabled"]')
    .forEach((cb) => {
      cb.addEventListener("change", () => {
        syncAudioFieldConstraints();
        collectAndSaveAudio();
      });
    });

  // Advanced numeric audio inputs
  audioPane.querySelectorAll(".advanced-details input").forEach((inp) => {
    inp.addEventListener("change", () => {
      if (inp.name === "threshold_dbfs" && !isAutoMode) {
        const pct = dbfsToManualSensitivity(inp.value);
        showManualAudioSensitivity(pct, Number(inp.value));
        thresholdPreview.set(camId, false, pct);
        paintThresholdPreview(camId, false, pct);
      }
      collectAndSaveAudio();
    });
  });

  syncAudioFieldConstraints();

  // --- 2. Merged Beeld Pane (Off / YOLO / ONVIF mutually exclusive) ---
  const visionPane = document.getElementById(`vision-pane-${camId}`);
  const videoBothBanner = document.getElementById(`video-both-banner-${camId}`);
  const visionRecordCb = visionPane.querySelector('input[name="record_on_detect"]');
  const visionExtendCb = visionPane.querySelector('input[name="vision_extend_on_retrigger"]');
  const visionDurPresets = document.getElementById(`vision-dur-presets-${camId}`);
  const visionSensSlider = document.getElementById(`vision-sens-${camId}`);
  const visionSensVal = document.getElementById(`vision-sens-val-${camId}`);
  /** Puts the vision slider, its name and badge on a sensitivity and its confidence. */
  const showVisionSensitivity = (pct, minConfidence) => {
    visionSensSlider.value = String(sensitivityToSlider(pct));
    visionSensVal.textContent = formatVisionConfidence(minConfidence);
    visionSensDesc.textContent = describeVisionSensitivity(pct);
    visionSensSlider.setAttribute("aria-valuetext", describeVisionSensitivity(pct));
  };
  const visionSensDesc = document.getElementById(`vision-sens-desc-${camId}`);
  const visConfInput = document.getElementById(`vis-conf-${camId}`);
  const visMotInput = document.getElementById(`vis-mot-${camId}`);
  const visPollInput = document.getElementById(`vis-poll-${camId}`);
  const visDurInput = document.getElementById(`vis-dur-${camId}`);
  const visTailInput = document.getElementById(`vis-tail-${camId}`);
  const visMaxDurInput = document.getElementById(`vis-maxdur-${camId}`);

  const onvifExtendCb = visionPane.querySelector('input[name="onvif_extend_on_retrigger"]');
  const onvifPortInput = document.getElementById(`onvif-port-${camId}`);
  const onvifDurInput = document.getElementById(`onvif-dur-${camId}`);
  const onvifTailInput = document.getElementById(`onvif-tail-${camId}`);
  const onvifMaxDurInput = document.getElementById(`onvif-maxdur-${camId}`);
  const onvifCoolInput = document.getElementById(`onvif-cool-${camId}`);
  const onvifTestBtn = document.getElementById(`test-onvif-${camId}`);
  const onvifTestMsg = document.getElementById(`onvif-test-msg-${camId}`);
  const onvifProbeDetails = document.getElementById(`onvif-probe-details-${camId}`);

  const syncVisionFieldConstraints = () => {
    const states = computeVisionFieldStates({
      enabled: Boolean(getCam().vision?.enabled),
      recordOnDetect: Boolean(visionRecordCb?.checked),
      extendOnRetrigger: Boolean(visionExtendCb?.checked),
    });
    applyDisabledState(
      visionDurPresets,
      visionDurPresets ? visionDurPresets.querySelectorAll("button") : [],
      states.durationPresets,
      document.getElementById(`field-vision-dur-presets-${camId}`),
    );
    applyDisabledState(
      document.getElementById(`vision-extend-row-${camId}`),
      visionExtendCb,
      states.extendOnRetrigger,
    );
    applyDisabledState(
      document.getElementById(`field-vis-dur-${camId}`),
      visDurInput,
      states.recordDurationSeconds,
    );
    applyDisabledState(
      document.getElementById(`field-vis-tail-${camId}`),
      visTailInput,
      states.extendTailSeconds,
    );
    applyDisabledState(
      document.getElementById(`field-vis-maxdur-${camId}`),
      visMaxDurInput,
      states.maxDurationSeconds,
    );
  };

  const syncOnvifFieldConstraints = () => {
    const states = computeOnvifFieldStates({
      enabled: Boolean(getCam().onvif?.enabled),
      extendOnRetrigger: Boolean(onvifExtendCb?.checked),
    });
    applyDisabledState(
      document.getElementById(`field-onvif-tail-${camId}`),
      onvifTailInput,
      states.extendTailSeconds,
    );
    applyDisabledState(
      document.getElementById(`field-onvif-maxdur-${camId}`),
      onvifMaxDurInput,
      states.maxDurationSeconds,
    );
  };

  const applyVideoModeUI = (mode) => {
    if (videoBothBanner) videoBothBanner.classList.toggle("hidden", mode !== "both");
    visionPane.querySelectorAll(".vision-mode-only").forEach((el) => {
      el.classList.toggle("hidden", mode !== "vision" && mode !== "both");
    });
    visionPane.querySelectorAll(".onvif-mode-only").forEach((el) => {
      el.classList.toggle("hidden", mode !== "onvif" && mode !== "both");
    });
    visionPane
      .querySelectorAll(`input[name="video_mode_choice_${CSS.escape(camId)}"]`)
      .forEach((r) => {
        const isSel = r.value === mode;
        r.checked = isSel;
        const card = r.closest(".mode-choice-card");
        if (card) card.classList.toggle("is-selected", isSel);
      });
  };

  const refreshVideoSummary = (camObj) => {
    updateSidebarCameraRow(camObj);
    const pill = cameraDetailPanel.querySelector('[data-pill="vision"]');
    if (pill) pill.textContent = summarizeVideoShort(camObj.vision, camObj.onvif);
  };

  const collectAndSaveVision = async (enabledOverride = null) => {
    setAutosaveState(camId, "saving");
    const visRecDur = Math.max(5, Number(visDurInput.value || 30));
    const visMaxDur = Math.max(visRecDur, Number(visMaxDurInput.value || 120));
    visMaxDurInput.value = String(visMaxDur);
    const payload = {
      enabled: enabledOverride !== null ? Boolean(enabledOverride) : Boolean(getCam().vision?.enabled),
      record_on_detect: Boolean(visionRecordCb?.checked),
      classes: [...visionPane.querySelectorAll('input[name="vision_class"]:checked')].map(
        (el) => el.value,
      ),
      min_confidence: Number(visConfInput.value || 0.6),
      motion_threshold: Number(visMotInput.value || 0.008),
      poll_interval_seconds: Number(visPollInput.value || 1.0),
      record_duration_seconds: visRecDur,
      extend_tail_seconds: Number(visTailInput.value || 15),
      max_duration_seconds: visMaxDur,
      extend_on_retrigger: Boolean(visionExtendCb?.checked),
    };
    try {
      const res = await fetch(`/api/cameras/${encodeURIComponent(camId)}/vision`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error("Fout bij opslaan");
      const updatedCam = await res.json();
      const idx = loadedCameras.findIndex((c) => c.id === camId);
      if (idx !== -1) {
        loadedCameras[idx] = {
          ...loadedCameras[idx],
          vision: updatedCam.vision,
          onvif: updatedCam.onvif ?? loadedCameras[idx].onvif,
        };
        refreshVideoSummary(loadedCameras[idx]);
      }
      setAutosaveState(camId, "saved");
      return true;
    } catch {
      setAutosaveState(camId, "error");
      return false;
    }
  };

  const syncOnvifPortPresets = (portVal) => {
    visionPane
      .querySelectorAll(`#onvif-port-presets-${CSS.escape(camId)} .preset-pill`)
      .forEach((b) => b.classList.toggle("active", Number(b.dataset.port) === Number(portVal)));
  };

  const collectAndSaveOnvif = async (enabledOverride = null) => {
    setAutosaveState(camId, "saving");
    const recDur = Math.max(5, Number(onvifDurInput.value || 30));
    const maxDur = Math.max(recDur, Number(onvifMaxDurInput.value || 120));
    onvifMaxDurInput.value = String(maxDur);
    const portVal = Math.min(65535, Math.max(1, Number(onvifPortInput.value || 8000)));
    onvifPortInput.value = String(portVal);
    syncOnvifPortPresets(portVal);
    const payload = {
      enabled: enabledOverride !== null ? Boolean(enabledOverride) : Boolean(getCam().onvif?.enabled),
      port: portVal,
      events: [...visionPane.querySelectorAll('input[name="onvif_event"]:checked')].map(
        (el) => el.value,
      ),
      record_duration_seconds: recDur,
      extend_tail_seconds: Number(onvifTailInput.value || 15),
      max_duration_seconds: maxDur,
      cooldown_seconds: Number(onvifCoolInput.value || 5),
      extend_on_retrigger: Boolean(onvifExtendCb?.checked),
    };
    try {
      const res = await fetch(`/api/cameras/${encodeURIComponent(camId)}/onvif`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error("Fout bij opslaan");
      const updatedCam = await res.json();
      const idx = loadedCameras.findIndex((c) => c.id === camId);
      if (idx !== -1) {
        loadedCameras[idx] = {
          ...loadedCameras[idx],
          vision: updatedCam.vision ?? loadedCameras[idx].vision,
          onvif: updatedCam.onvif,
        };
        refreshVideoSummary(loadedCameras[idx]);
      }
      setAutosaveState(camId, "saved");
      return true;
    } catch {
      setAutosaveState(camId, "error");
      return false;
    }
  };

  visionPane
    .querySelectorAll(`input[name="video_mode_choice_${CSS.escape(camId)}"]`)
    .forEach((radio) => {
      radio.addEventListener("change", async () => {
        const nextMode = radio.value;
        applyVideoModeUI(nextMode);
        if (nextMode === "vision") {
          await collectAndSaveVision(true);
        } else if (nextMode === "onvif") {
          await collectAndSaveOnvif(true);
        } else {
          if (getCam().vision?.enabled) await collectAndSaveVision(false);
          if (getCam().onvif?.enabled) await collectAndSaveOnvif(false);
        }
        const cur = getCam();
        applyVideoModeUI(
          resolveVideoTriggerMode({
            visionEnabled: Boolean(cur.vision?.enabled),
            onvifEnabled: Boolean(cur.onvif?.enabled),
          }),
        );
        syncVisionFieldConstraints();
        syncOnvifFieldConstraints();
      });
    });

  visionSensSlider.addEventListener("input", () => {
    const pct = sliderToSensitivity(visionSensSlider.value);
    const mapped = sensitivityToVisionParams(pct);
    showVisionSensitivity(pct, mapped.min_confidence);
    visConfInput.value = String(mapped.min_confidence);
    visMotInput.value = String(mapped.motion_threshold);
    scheduleDebounced(`vision-sens-${camId}`, 350, () => collectAndSaveVision());
  });

  visionPane.querySelectorAll(`#vision-poll-presets-${CSS.escape(camId)} .preset-pill`).forEach((btn) => {
    btn.addEventListener("click", () => {
      visPollInput.value = btn.dataset.poll;
      visionPane
        .querySelectorAll(`#vision-poll-presets-${CSS.escape(camId)} .preset-pill`)
        .forEach((b) => b.classList.toggle("active", b === btn));
      collectAndSaveVision();
    });
  });

  visionPane.querySelectorAll(`#vision-dur-presets-${CSS.escape(camId)} .preset-pill`).forEach((btn) => {
    if (btn.dataset.custom) return;
    btn.addEventListener("click", () => {
      visDurInput.value = btn.dataset.vrec;
      visTailInput.value = btn.dataset.vtail;
      visMaxDurInput.value = btn.dataset.vmax;
      visionPane
        .querySelectorAll(`#vision-dur-presets-${CSS.escape(camId)} .preset-pill`)
        .forEach((b) => b.classList.toggle("active", b === btn));
      collectAndSaveVision();
    });
  });

  visionPane
    .querySelectorAll(
      'input[name="vision_class"], input[name="record_on_detect"], input[name="vision_extend_on_retrigger"]',
    )
    .forEach((cb) =>
      cb.addEventListener("change", () => {
        syncVisionFieldConstraints();
        collectAndSaveVision();
      }),
    );

  visionPane.querySelectorAll(".vision-mode-only .advanced-details input").forEach((inp) => {
    inp.addEventListener("change", () => {
      if (inp.name === "min_confidence") {
        const pct = visionConfigToSensitivity({ min_confidence: inp.value });
        showVisionSensitivity(pct, inp.value);
      }
      collectAndSaveVision();
    });
  });

  onvifPortInput.addEventListener("change", () => collectAndSaveOnvif());

  visionPane
    .querySelectorAll(`#onvif-port-presets-${CSS.escape(camId)} .preset-pill`)
    .forEach((btn) => {
      btn.addEventListener("click", () => {
        onvifPortInput.value = btn.dataset.port;
        syncOnvifPortPresets(btn.dataset.port);
        collectAndSaveOnvif();
      });
    });

  visionPane
    .querySelectorAll(`#onvif-dur-presets-${CSS.escape(camId)} .preset-pill`)
    .forEach((btn) => {
      if (btn.dataset.custom) return;
      btn.addEventListener("click", () => {
        onvifDurInput.value = btn.dataset.orec;
        onvifTailInput.value = btn.dataset.otail;
        onvifMaxDurInput.value = btn.dataset.omax;
        visionPane
          .querySelectorAll(`#onvif-dur-presets-${CSS.escape(camId)} .preset-pill`)
          .forEach((b) => b.classList.toggle("active", b === btn));
        collectAndSaveOnvif();
      });
    });

  visionPane
    .querySelectorAll('input[name="onvif_event"], input[name="onvif_extend_on_retrigger"]')
    .forEach((cb) =>
      cb.addEventListener("change", () => {
        syncOnvifFieldConstraints();
        collectAndSaveOnvif();
      }),
    );

  visionPane.querySelectorAll(".onvif-mode-only .advanced-details input").forEach((inp) => {
    inp.addEventListener("change", () => {
      scheduleDebounced(`onvif-adv-${camId}`, 250, () => collectAndSaveOnvif());
    });
  });

  syncVisionFieldConstraints();
  syncOnvifFieldConstraints();

  onvifTestBtn.addEventListener("click", async () => {
    const portVal = Math.min(65535, Math.max(1, Number(onvifPortInput.value || 8000)));
    setBanner(onvifTestMsg, `ONVIF PullPoint testen op poort ${portVal}…`);
    onvifProbeDetails.classList.add("hidden");
    onvifProbeDetails.innerHTML = "";
    try {
      const res = await fetch(`/api/setup/cameras/${encodeURIComponent(camId)}/onvif/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ port: portVal }),
      });
      if (!res.ok) {
        setBanner(onvifTestMsg, "ONVIF-test geblokkeerd of ongeldige camera-instelling.", "error");
        return;
      }
      const result = await res.json();
      setBanner(onvifTestMsg, result.detail || "ONVIF-test voltooid", result.ok ? "ok" : "error");
      if (result.ok && Array.isArray(result.topics) && result.topics.length > 0) {
        const typeLabels = {
          motion: "Beweging",
          person: "Persoon",
          pet: "Dier",
          vehicle: "Voertuig",
        };
        const typesHtml = (result.supported_types || [])
          .map((t) => `<span class="meta-pill mono">${escapeHtml(typeLabels[t] || t)}</span>`)
          .join("");
        const topicsHtml = result.topics
          .map((t) => `<span class="onvif-topic-pill">${escapeHtml(t)}</span>`)
          .join("");
        onvifProbeDetails.innerHTML = `
          ${typesHtml ? `<div class="onvif-topics-list">${typesHtml}</div>` : ""}
          <details class="advanced-details" style="margin-top: 0.5rem;">
            <summary>Alle ondersteunde topics (${result.topics.length})</summary>
            <div class="advanced-details-body onvif-topics-list">${topicsHtml}</div>
          </details>
        `;
        onvifProbeDetails.classList.remove("hidden");
      }
    } catch {
      setBanner(onvifTestMsg, "Geen antwoord van server tijdens ONVIF-test.", "error");
    }
  });

  // --- 4. Connection Form (Explicit Test & Save) ---
  const connForm = document.getElementById(`setup-form-${camId}`);
  const connMsg = document.getElementById(`setup-msg-${camId}`);
  const testBtn = document.getElementById(`test-conn-${camId}`);

  testBtn.addEventListener("click", async () => {
    setBanner(connMsg, "Verbinding testen…");
    const payload = {
      host: connForm.querySelector('input[name="host"]').value.trim(),
      port: Number(connForm.querySelector('input[name="port"]').value || 554),
      path: connForm.querySelector('input[name="path"]').value.trim(),
      username: connForm.querySelector('input[name="username"]').value.trim(),
      password: connForm.querySelector('input[name="password"]').value || null,
    };
    const res = await fetch(`/api/setup/cameras/${encodeURIComponent(camId)}/test`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      setBanner(connMsg, "Verbinding kon niet worden getest — controleer IP en wachtwoord.", "error");
      return;
    }
    const result = await res.json();
    if (result.ok) {
      const advice = result.keyframe_warning ? ` — ${result.keyframe_warning}` : "";
      setBanner(connMsg, `Verbinding geslaagd (${result.detail})${advice}`, "ok");
    } else {
      setBanner(connMsg, result.detail || "Geen verbinding met camera", "error");
    }
  });

  connForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(connMsg, "Verbinding opslaan…");
    const cur = getCam();
    const subPathRaw = connForm.querySelector('input[name="sub_path"]').value.trim();
    const passRaw = connForm.querySelector('input[name="password"]').value;
    const payload = {
      name: connForm.querySelector('input[name="name"]').value.trim(),
      title: quickTitle.value.trim(),
      vendor: connForm.querySelector('input[name="vendor"]').value.trim(),
      model: connForm.querySelector('input[name="model"]').value.trim(),
      enabled: quickEnabled.checked,
      audio_mode: connForm.querySelector('select[name="audio_mode"]').value,
      notifications_enabled: quickNotif.checked,
      sort_order: cur.sort_order,
      host: connForm.querySelector('input[name="host"]').value.trim(),
      port: Number(connForm.querySelector('input[name="port"]').value || 554),
      path: connForm.querySelector('input[name="path"]').value.trim(),
      sub_path: subPathRaw || null,
      username: connForm.querySelector('input[name="username"]').value.trim(),
      password: passRaw || null,
    };
    const res = await fetch(`/api/setup/cameras/${encodeURIComponent(camId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      await loadSetupCameras();
      const refreshedMsg = document.getElementById(`setup-msg-${camId}`);
      setBanner(refreshedMsg, "Verbinding opgeslagen & gesynchroniseerd ✓", "ok");
    } else {
      const err = await res.json().catch(() => ({}));
      setBanner(connMsg, err.detail || "Opslaan mislukt", "error");
    }
  });
}

// --- Live Audio Telemetry in Settings ---
function paintLiveTelemetryIntoSettings(camId) {
  const data = liveAudioTelemetry.get(camId);
  if (!data) return;
  const fillEl = document.getElementById(`settings-meter-fill-${camId}`);
  const threshEl = document.getElementById(`settings-meter-thresh-${camId}`);
  const ambEl = document.getElementById(`settings-meter-ambient-${camId}`);
  const descEl = document.getElementById(`live-room-desc-${camId}`);
  const metaEl = document.getElementById(`live-room-meta-${camId}`);
  if (!fillEl) return;

  fillEl.style.width = `${dbfsToPct(data.rms)}%`;
  const threshold = thresholdPreview.resolve(camId, data.threshold, data.ambient);
  if (threshEl && threshold != null) {
    threshEl.style.left = `${dbfsToPct(threshold)}%`;
  }
  if (ambEl) {
    if (data.ambient != null && data.ambient > -89) {
      ambEl.classList.remove("hidden");
      ambEl.style.left = `${dbfsToPct(data.ambient)}%`;
    } else {
      ambEl.classList.add("hidden");
    }
  }
  if (descEl) {
    descEl.textContent = `Nu in de ruimte: ${describeRoomLevel(data.rms)} · ${formatDbfs(data.rms)}`;
  }
  if (metaEl) metaEl.textContent = data.auto ? "Auto-drempel" : "Vaste drempel";
  paintThresholdBadge(camId, threshold);
  paintAudioSparkline(camId, threshold);
}

function paintAudioSparkline(camId, thresholdOverride = null) {
  const spark = window.AudioSparkline;
  if (!spark || !audioHistory) return;
  const lineEl = document.getElementById(`spark-line-${camId}`);
  const lineAboveEl = document.getElementById(`spark-line-above-${camId}`);
  const areaEl = document.getElementById(`spark-area-${camId}`);
  const threshLineEl = document.getElementById(`spark-thresh-${camId}`);
  const ambLineEl = document.getElementById(`spark-ambient-${camId}`);
  const clipRectEl = document.getElementById(`spark-clip-rect-${camId}`);
  const statsEl = document.getElementById(`spark-stats-${camId}`);
  if (!lineEl) return;

  const live = liveAudioTelemetry.get(camId);
  const cam = loadedCameras.find((c) => c.id === camId);
  const fallbackThresh = cam?.audio_trigger?.threshold_dbfs ?? null;
  const threshold =
    thresholdOverride != null
      ? thresholdOverride
      : thresholdPreview.resolve(camId, live?.threshold ?? fallbackThresh, live?.ambient ?? null);
  const samples = audioHistory.getSamples(camId, Date.now());
  const geo = spark.buildSparklineGeometry(samples, {
    width: 360,
    height: 76,
    padTop: 6,
    padBottom: 6,
    padLeft: 28,
    padRight: 4,
    nowMs: Date.now(),
    thresholdDbfs: threshold,
    ambientDbfs: live?.ambient ?? null,
  });

  lineEl.setAttribute("points", geo.rmsPoints);
  if (lineAboveEl) lineAboveEl.setAttribute("points", geo.rmsPoints);
  if (areaEl) areaEl.setAttribute("d", geo.areaPath);
  if (clipRectEl) clipRectEl.setAttribute("height", String(geo.clipHeight));
  if (threshLineEl) {
    if (geo.thresholdY != null) {
      threshLineEl.classList.remove("hidden");
      threshLineEl.setAttribute("y1", String(geo.thresholdY));
      threshLineEl.setAttribute("y2", String(geo.thresholdY));
    } else {
      threshLineEl.classList.add("hidden");
    }
  }
  if (ambLineEl) {
    if (geo.ambientY != null) {
      ambLineEl.classList.remove("hidden");
      ambLineEl.setAttribute("y1", String(geo.ambientY));
      ambLineEl.setAttribute("y2", String(geo.ambientY));
    } else {
      ambLineEl.classList.add("hidden");
    }
  }
  if (statsEl) {
    const summary = spark.summarizeSamples(samples, threshold);
    if (summary.count === 0) {
      statsEl.textContent = "Wachten op samples…";
    } else {
      statsEl.textContent = `Gem. ${summary.avgDbfs.toFixed(1)} · Piek ${summary.peakDbfs.toFixed(1)} dBFS · ${summary.aboveCount}× boven grens`;
    }
  }
}

function paintThresholdBadge(camId, threshold) {
  const autoBadgeEl = document.getElementById(`audio-sens-auto-val-${camId}`);
  const manualBadgeEl = document.getElementById(`audio-sens-manual-val-${camId}`);
  const audioPane = document.getElementById(`audio-pane-${camId}`);
  const isAutoActive = audioPane
    ? Boolean(audioPane.querySelector('.seg-mini-btn[data-auto="true"].active'))
    : Boolean(loadedCameras.find((c) => c.id === camId)?.audio_trigger?.auto_threshold);
  if (autoBadgeEl && isAutoActive) {
    autoBadgeEl.textContent = threshold != null ? `Auto · ${formatDbfs(threshold)}` : "Auto";
  }
  if (manualBadgeEl && !isAutoActive && threshold != null) {
    manualBadgeEl.textContent = formatDbfs(threshold);
  }
}

/** Moves the threshold marker and label to a slider position before the server confirms it. */
function paintThresholdPreview(camId, isAuto, pct) {
  const live = liveAudioTelemetry.get(camId);
  const threshold = previewThresholdDbfs(isAuto, pct, live?.ambient ?? null);
  if (threshold == null) return;
  const threshEl = document.getElementById(`settings-meter-thresh-${camId}`);
  if (threshEl) threshEl.style.left = `${dbfsToPct(threshold)}%`;
  paintThresholdBadge(camId, threshold);
  paintAudioSparkline(camId, threshold);
}

function connectSettingsTelemetryWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/audio-levels`);
  let lastPaintAt = 0;
  ws.onmessage = (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (msg.type !== "audio" || !msg.camera_id) return;
    const prev = liveAudioTelemetry.get(msg.camera_id);
    const smoothed = prev ? prev.rms * 0.55 + msg.rms_dbfs * 0.45 : msg.rms_dbfs;
    liveAudioTelemetry.set(msg.camera_id, {
      rms: smoothed,
      threshold: msg.threshold_dbfs,
      ambient: msg.ambient_dbfs,
      auto: Boolean(msg.auto_threshold),
    });
    audioHistory?.push(msg.camera_id, {
      tsMs: Date.now(),
      rms: smoothed,
      peak: msg.peak_dbfs ?? smoothed,
      threshold: msg.threshold_dbfs,
      ambient: msg.ambient_dbfs,
    });
    const now = performance.now();
    if (!document.hidden && msg.camera_id === selectedCameraId && now - lastPaintAt >= 120) {
      lastPaintAt = now;
      paintLiveTelemetryIntoSettings(msg.camera_id);
    }
  };
  ws.onclose = () => {
    setTimeout(connectSettingsTelemetryWs, 3000);
  };
}

async function loadSetupCameras() {
  const res = await fetch("/api/setup/cameras");
  if (res.status === 401) {
    location.replace("/login");
    return;
  }
  loadedCameras = await res.json();

  let scrollInitialMobile = false;
  if (!hasAppliedInitialRoute) {
    hasAppliedInitialRoute = true;
    const params = new URLSearchParams(location.search);
    const targetCamId = params.get("camera_id");
    const requestedTab = params.get("tab");
    if (
      requestedTab === "notifications" ||
      requestedTab === "recording-audio" ||
      requestedTab === "storage" ||
      requestedTab === "display"
    ) {
      activeView = requestedTab;
      selectedCameraId = loadedCameras[0]?.id ?? null;
    } else {
      const explicitTarget = targetCamId
        ? loadedCameras.find((c) => c.id === targetCamId)
        : null;
      const target = explicitTarget || (!mobileSettingsQuery.matches ? loadedCameras[0] : null);
      if (target) {
        selectedCameraId = target.id;
        if (requestedTab === "onvif") {
          activeTab = "vision";
        } else if (
          requestedTab === "vision" ||
          requestedTab === "connection" ||
          requestedTab === "audio"
        ) {
          activeTab = requestedTab;
        } else if (
          location.hash === "#triggers" &&
          target.audio_trigger.mode === "off" &&
          ((target.vision && target.vision.enabled) || (target.onvif && target.onvif.enabled))
        ) {
          activeTab = "vision";
        } else {
          activeTab = "audio";
        }
        activeView = "camera";
        scrollInitialMobile = Boolean(explicitTarget) && mobileSettingsQuery.matches;
      } else if (mobileSettingsQuery.matches) {
        selectedCameraId = loadedCameras[0]?.id ?? null;
        activeView = "none";
      } else {
        activeView = "notifications";
      }
    }
  } else if (selectedCameraId && !loadedCameras.some((c) => c.id === selectedCameraId)) {
    selectedCameraId = loadedCameras[0]?.id ?? null;
    if (!selectedCameraId && activeView === "camera") {
      activeView = mobileSettingsQuery.matches ? "none" : "notifications";
    }
  }

  renderSidebarNav();
  renderRecordingAudioCameras();
  if (activeView === "camera") {
    renderCameraDetail();
  }
  showPanel(activeView, { scrollMobile: scrollInitialMobile });
}

mobileSettingsQuery.addEventListener("change", () => {
  if (!mobileSettingsQuery.matches && activeView === "none") {
    if (loadedCameras.length > 0) {
      selectedCameraId = selectedCameraId || loadedCameras[0].id;
      renderCameraDetail();
      showPanel("camera");
    } else {
      showPanel("notifications");
    }
  } else {
    syncSettingsPlacement();
  }
});

toggleAddBtn.addEventListener("click", () => {
  if (mobileSettingsQuery.matches && activeView === "add") {
    showPanel("none");
    return;
  }
  showPanel("add", { scrollMobile: true });
});

cancelAddBtn.addEventListener("click", () => {
  if (mobileSettingsQuery.matches) {
    showPanel("none");
    return;
  }
  showPanel(selectedCameraId ? "camera" : "notifications");
});

navNotificationsBtn.addEventListener("click", () => {
  if (mobileSettingsQuery.matches && activeView === "notifications") {
    showPanel("none");
    return;
  }
  showPanel("notifications", { scrollMobile: true });
});

if (navRecAudioBtn) {
  navRecAudioBtn.addEventListener("click", () => {
    if (mobileSettingsQuery.matches && activeView === "recording-audio") {
      showPanel("none");
      return;
    }
    showPanel("recording-audio", { scrollMobile: true });
  });
}

if (navStorageBtn) {
  navStorageBtn.addEventListener("click", () => {
    if (mobileSettingsQuery.matches && activeView === "storage") {
      showPanel("none");
      return;
    }
    showPanel("storage", { scrollMobile: true });
    loadStorageOverview();
  });
}

navDisplayBtn.addEventListener("click", () => {
  if (mobileSettingsQuery.matches && activeView === "display") {
    showPanel("none");
    return;
  }
  showPanel("display", { scrollMobile: true });
});

// Display preferences live in browser storage, so they apply per device.
const equalTilesInput = document.getElementById("display-equal-tiles");
const displaySummary = document.getElementById("display-summary");
const displayMsg = document.getElementById("display-msg");

function renderDisplaySummary(equalTiles) {
  displaySummary.textContent = equalTiles ? "Gelijke tegels (16:9)" : "Beeld volgt camera";
}

equalTilesInput.checked = window.DisplayPreferences.readEqualTiles();
renderDisplaySummary(equalTilesInput.checked);
equalTilesInput.addEventListener("change", () => {
  const saved = window.DisplayPreferences.writeEqualTiles(equalTilesInput.checked);
  displayMsg.classList.toggle("hidden", saved);
  displayMsg.classList.toggle("error", !saved);
  displayMsg.textContent = saved ? "" : "Deze browser kan de keuze niet onthouden.";
  renderDisplaySummary(saved && equalTilesInput.checked);
  if (!saved) equalTilesInput.checked = false;
});

// Auto-fill ID slug from title/name on Add Camera form
const addTitleInput = document.getElementById("add-cam-title");
const addNameInput = document.getElementById("add-cam-name");
const addIdInput = document.getElementById("add-cam-id");
if (addTitleInput && addNameInput && addIdInput) {
  addTitleInput.addEventListener("input", () => {
    const val = addTitleInput.value.trim();
    if (!addNameInput.dataset.touched) {
      addNameInput.value = val;
    }
    if (!addIdInput.dataset.touched) {
      addIdInput.value = val
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "_")
        .replace(/^_+|_+$/g, "");
    }
  });
  addNameInput.addEventListener("input", () => {
    addNameInput.dataset.touched = "1";
  });
  addIdInput.addEventListener("input", () => {
    addIdInput.dataset.touched = "1";
  });
}

addForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  addMsg.textContent = "Toevoegen…";
  const fd = new FormData(addForm);
  const subPathRaw = String(fd.get("sub_path") || "").trim();
  const camId = String(fd.get("id") || "").trim();
  const payload = {
    id: camId,
    name: String(fd.get("name") || "").trim(),
    title: String(fd.get("title") || "").trim(),
    vendor: String(fd.get("vendor") || "reolink").trim(),
    model: String(fd.get("model") || "IP-Cam").trim(),
    enabled: addForm.querySelector('input[name="enabled"]').checked,
    host: String(fd.get("host") || "").trim(),
    port: Number(fd.get("port") || 554),
    path: String(fd.get("path") || "").trim(),
    sub_path: subPathRaw || null,
    username: String(fd.get("username") || "").trim(),
    password: String(fd.get("password") || "") || null,
  };
  const res = await fetch("/api/setup/cameras", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (res.ok) {
    // Enable smart auto-threshold by default on newly added cameras
    await fetch(`/api/cameras/${encodeURIComponent(camId)}/trigger`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auto_threshold: true, sensitivity_pct: 60 }),
    }).catch(() => {});
    addForm.reset();
    delete addNameInput?.dataset.touched;
    delete addIdInput?.dataset.touched;
    addMsg.textContent = "";
    selectedCameraId = camId;
    activeTab = "audio";
    activeView = "camera";
    await loadSetupCameras();
  } else {
    const err = await res.json().catch(() => ({}));
    addMsg.textContent = err.detail || "Fout bij toevoegen";
  }
});

// --- Global Notifications Panel ---
const notifForm = document.getElementById("notifications-form");
const notifSummary = document.getElementById("notif-summary");
const notifDot = document.getElementById("notif-dot");
const notifMsg = document.getElementById("notifications-msg");
const notifAutosavePill = document.getElementById("notif-autosave-pill");
const testNotifBtn = document.getElementById("test-notifications-btn");

function updateNotifSummary(s) {
  const active = [];
  if (s.ntfy_enabled) active.push("ntfy");
  if (s.telegram_enabled) active.push("Telegram");
  if (s.email_enabled) active.push("E-mail");
  if (s.webhook_enabled) active.push("Webhook");
  notifSummary.textContent = s.enabled
    ? active.length
      ? active.join(", ")
      : "Geen kanaal gekozen"
    : "Uitgeschakeld";
  if (notifDot) {
    notifDot.classList.toggle("on", Boolean(s.enabled));
    notifDot.title = s.enabled ? "Actief" : "Uit";
  }
}

function syncNotifCooldownPresets(sec) {
  const num = Number(sec || 60);
  document.querySelectorAll("#notif-cooldown-presets .preset-pill").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.sec) === num);
  });
}

function syncNotifOfflineGracePresets(sec) {
  const num = Number(sec || 90);
  document.querySelectorAll("#notif-offline-grace-presets .preset-pill").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.sec) === num);
  });
}

async function loadNotificationSettings() {
  if (!notifForm) return;
  const res = await fetch("/api/setup/notifications");
  if (!res.ok) return;
  const s = await res.json();
  notifForm.querySelector('input[name="enabled"]').checked = s.enabled;
  notifForm.querySelector('input[name="include_snapshot"]').checked = s.include_snapshot;
  notifForm.querySelector('input[name="public_base_url"]').value = s.public_base_url || "";
  notifForm.querySelector('input[name="cooldown_seconds"]').value = s.cooldown_seconds;
  syncNotifCooldownPresets(s.cooldown_seconds);
  const offlineCb = notifForm.querySelector('input[name="notify_on_camera_offline"]');
  if (offlineCb) offlineCb.checked = s.notify_on_camera_offline !== false;
  const offlineGraceInput = notifForm.querySelector('input[name="camera_offline_grace_seconds"]');
  if (offlineGraceInput) offlineGraceInput.value = s.camera_offline_grace_seconds ?? 90;
  syncNotifOfflineGracePresets(s.camera_offline_grace_seconds ?? 90);
  notifForm.querySelector('input[name="ntfy_enabled"]').checked = s.ntfy_enabled;
  notifForm.querySelector('input[name="ntfy_url"]').value = s.ntfy_url || "https://ntfy.sh";
  notifForm.querySelector('input[name="ntfy_topic"]').value = s.ntfy_topic || "";
  notifForm.querySelector('input[name="ntfy_token"]').placeholder = s.has_ntfy_token
    ? "•••••••• (opgeslagen)"
    : "Optioneel…";
  notifForm.querySelector('input[name="telegram_enabled"]').checked = s.telegram_enabled;
  const tgTokLbl = document.getElementById("lbl-telegram-token");
  if (tgTokLbl) {
    tgTokLbl.textContent = s.has_telegram_bot_token ? "Bot Token (opgeslagen)" : "Bot Token";
  }
  notifForm.querySelector('input[name="telegram_bot_token"]').placeholder = s.has_telegram_bot_token
    ? "•••••••• (opgeslagen)"
    : "123456:ABC…";
  notifForm.querySelector('input[name="telegram_chat_id"]').value = s.telegram_chat_id || "";
  notifForm.querySelector('input[name="email_enabled"]').checked = s.email_enabled;
  notifForm.querySelector('input[name="smtp_host"]').value = s.smtp_host || "";
  notifForm.querySelector('input[name="smtp_port"]').value = s.smtp_port;
  notifForm.querySelector('input[name="smtp_username"]').value = s.smtp_username || "";
  notifForm.querySelector('input[name="smtp_password"]').placeholder = s.has_smtp_password
    ? "•••••••• (opgeslagen)"
    : "Wachtwoord…";
  notifForm.querySelector('input[name="smtp_from"]').value = s.smtp_from || "";
  notifForm.querySelector('input[name="smtp_to"]').value = s.smtp_to || "";
  notifForm.querySelector('input[name="smtp_use_tls"]').checked = s.smtp_use_tls;
  notifForm.querySelector('input[name="webhook_enabled"]').checked = s.webhook_enabled;
  notifForm.querySelector('input[name="webhook_url"]').value = s.webhook_url || "";
  notifForm.querySelector('input[name="webhook_secret"]').placeholder = s.has_webhook_secret
    ? "•••••••• (opgeslagen)"
    : "Optioneel…";
  updateNotifSummary(s);
}

async function saveNotificationSettings() {
  const payload = {
    enabled: notifForm.querySelector('input[name="enabled"]').checked,
    include_snapshot: notifForm.querySelector('input[name="include_snapshot"]').checked,
    public_base_url: notifForm.querySelector('input[name="public_base_url"]').value.trim(),
    cooldown_seconds: Number(notifForm.querySelector('input[name="cooldown_seconds"]').value || 60),
    notify_on_camera_offline: Boolean(
      notifForm.querySelector('input[name="notify_on_camera_offline"]')?.checked,
    ),
    camera_offline_grace_seconds: Number(
      notifForm.querySelector('input[name="camera_offline_grace_seconds"]')?.value || 90,
    ),
    ntfy_enabled: notifForm.querySelector('input[name="ntfy_enabled"]').checked,
    ntfy_url: notifForm.querySelector('input[name="ntfy_url"]').value.trim(),
    ntfy_topic: notifForm.querySelector('input[name="ntfy_topic"]').value.trim(),
    ntfy_token: notifForm.querySelector('input[name="ntfy_token"]').value || null,
    telegram_enabled: notifForm.querySelector('input[name="telegram_enabled"]').checked,
    telegram_bot_token: notifForm.querySelector('input[name="telegram_bot_token"]').value || null,
    telegram_chat_id: notifForm.querySelector('input[name="telegram_chat_id"]').value.trim(),
    email_enabled: notifForm.querySelector('input[name="email_enabled"]').checked,
    smtp_host: notifForm.querySelector('input[name="smtp_host"]').value.trim(),
    smtp_port: Number(notifForm.querySelector('input[name="smtp_port"]').value || 587),
    smtp_username: notifForm.querySelector('input[name="smtp_username"]').value.trim(),
    smtp_password: notifForm.querySelector('input[name="smtp_password"]').value || null,
    smtp_from: notifForm.querySelector('input[name="smtp_from"]').value.trim(),
    smtp_to: notifForm.querySelector('input[name="smtp_to"]').value.trim(),
    smtp_use_tls: notifForm.querySelector('input[name="smtp_use_tls"]').checked,
    webhook_enabled: notifForm.querySelector('input[name="webhook_enabled"]').checked,
    webhook_url: notifForm.querySelector('input[name="webhook_url"]').value.trim(),
    webhook_secret: notifForm.querySelector('input[name="webhook_secret"]').value || null,
  };
  const res = await fetch("/api/setup/notifications", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Fout bij opslaan van meldingen");
  }
  const saved = await res.json();
  updateNotifSummary(saved);
  return saved;
}

if (notifForm) {
  document.querySelectorAll("#notif-cooldown-presets .preset-pill").forEach((btn) => {
    btn.addEventListener("click", async () => {
      notifForm.querySelector('input[name="cooldown_seconds"]').value = btn.dataset.sec;
      syncNotifCooldownPresets(btn.dataset.sec);
      if (notifAutosavePill) notifAutosavePill.textContent = "Opslaan…";
      try {
        await saveNotificationSettings();
        if (notifAutosavePill) notifAutosavePill.textContent = "Opgeslagen ✓";
      } catch {
        if (notifAutosavePill) notifAutosavePill.textContent = "Fout";
      }
    });
  });

  document.querySelectorAll("#notif-offline-grace-presets .preset-pill").forEach((btn) => {
    btn.addEventListener("click", async () => {
      notifForm.querySelector('input[name="camera_offline_grace_seconds"]').value = btn.dataset.sec;
      syncNotifOfflineGracePresets(btn.dataset.sec);
      if (notifAutosavePill) notifAutosavePill.textContent = "Opslaan…";
      try {
        await saveNotificationSettings();
        if (notifAutosavePill) notifAutosavePill.textContent = "Opgeslagen ✓";
      } catch {
        if (notifAutosavePill) notifAutosavePill.textContent = "Fout";
      }
    });
  });

  notifForm
    .querySelectorAll(
      'input[name="enabled"], input[name="include_snapshot"], input[name="notify_on_camera_offline"], input[name="ntfy_enabled"], input[name="telegram_enabled"], input[name="email_enabled"], input[name="webhook_enabled"]',
    )
    .forEach((cb) => {
      cb.addEventListener("change", async () => {
        if (notifAutosavePill) notifAutosavePill.textContent = "Opslaan…";
        try {
          await saveNotificationSettings();
          if (notifAutosavePill) notifAutosavePill.textContent = "Opgeslagen ✓";
        } catch {
          if (notifAutosavePill) notifAutosavePill.textContent = "Fout";
        }
      });
    });

  notifForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(notifMsg, "Opslaan…");
    try {
      await saveNotificationSettings();
      if (notifAutosavePill) notifAutosavePill.textContent = "Opgeslagen ✓";
      setBanner(notifMsg, "Meldingen opgeslagen ✓", "ok");
    } catch (err) {
      setBanner(notifMsg, err.message, "error");
    }
  });

  testNotifBtn.addEventListener("click", async () => {
    setBanner(notifMsg, "Opslaan & testmelding versturen…");
    try {
      await saveNotificationSettings();
      const res = await fetch("/api/setup/notifications/test", { method: "POST" });
      if (res.ok) {
        const data = await res.json();
        const summary = (data.results || []).join(" · ");
        const hasErr = summary.includes("fout") || summary.includes("Geen actief");
        setBanner(notifMsg, summary || "Testmelding verzonden ✓", hasErr ? "error" : "ok");
      } else {
        const err = await res.json().catch(() => ({}));
        setBanner(notifMsg, err.detail || "Testmelding mislukt", "error");
      }
    } catch (err) {
      setBanner(notifMsg, err.message || "Testmelding mislukt", "error");
    }
  });
}

// --- Global Recording Audio Panel ---
const recAudioForm = document.getElementById("recording-audio-form");
const recAudioSummary = document.getElementById("rec-audio-summary");
const recAudioMsg = document.getElementById("rec-audio-msg");
const recAudioAutosavePill = document.getElementById("rec-audio-autosave-pill");
const recAudioCamerasList = document.getElementById("rec-audio-cameras-list");
const recAudioInfoByCam = new Map();
let recAudioResampleProfile = "AAC 16 kHz mono 64k";

function updateRecAudioSummary(s) {
  if (!recAudioSummary) return;
  if (s.mode === "off") {
    recAudioSummary.textContent = "Uit (geen geluid)";
  } else if (s.mode === "copy") {
    recAudioSummary.textContent = "Origineel kopiëren";
  } else {
    const khz = Math.round(Number(s.sample_rate || 16000) / 1000);
    recAudioSummary.textContent = `Auto / AAC · ${khz} kHz · ${s.bitrate}`;
  }
}

function syncRecAudioFieldVisibility() {
  if (!recAudioForm) return;
  const isOff = recAudioForm.querySelector('select[name="mode"]').value === "off";
  for (const id of ["rec-audio-rate-wrap", "rec-audio-bitrate-wrap"]) {
    const el = document.getElementById(id);
    if (el) el.classList.toggle("hidden", isOff);
  }
}

function effectiveAudioLabel(effective, profile) {
  if (effective === "off") return "geen geluid (uit)";
  if (effective === "copy") return "bron kopiëren (copy)";
  return profile || recAudioResampleProfile;
}

function renderRecordingAudioCameras() {
  if (!recAudioCamerasList) return;
  if (!loadedCameras.length) {
    recAudioCamerasList.innerHTML = `<p class="empty-note">Geen camera's geconfigureerd.</p>`;
    return;
  }
  recAudioCamerasList.innerHTML = loadedCameras
    .map((cam) => {
      const info = recAudioInfoByCam.get(cam.id);
      const mode = cam.audio_mode || "auto";
      const srcAudio = info?.audio_codec
        ? `${info.audio_codec}${info.audio_sample_rate ? ` (${info.audio_sample_rate} Hz)` : ""}`
        : cam.enabled
          ? "Nog niet doorgemeten"
          : "Camera uitgeschakeld";
      const activeText = info?.effective_audio_mode
        ? effectiveAudioLabel(info.effective_audio_mode, recAudioResampleProfile)
        : mode === "off"
          ? "geen geluid (uit)"
          : mode === "copy"
            ? "bron kopiëren (copy)"
            : recAudioResampleProfile;
      const warnHtml =
        info?.audio_warning && mode !== "off"
          ? `<div class="setup-msg warn">${escapeHtml(info.audio_warning)}</div>`
          : "";
      return `
        <article class="info-cam-item">
          <div class="info-cam-head">
            <div class="info-cam-title-group">
              <strong class="info-cam-title">${escapeHtml(cameraDisplayTitle(cam))}</strong>
              ${cameraDeviceTagHtml(cam)}
              ${!cam.enabled ? `<span class="state-badge">Uit</span>` : ""}
            </div>
            <select
              class="select-input rec-audio-cam-select"
              data-camera-audio-mode="${escapeHtml(cam.id)}"
              aria-label="Opname-audio voor ${escapeHtml(cameraDisplayTitle(cam))}"
            >
              <option value="auto" ${mode === "auto" ? "selected" : ""}>Automatisch (aanbevolen)</option>
              <option value="resample" ${mode === "resample" ? "selected" : ""}>Altijd AAC hercoderen</option>
              <option value="copy" ${mode === "copy" ? "selected" : ""}>Origineel kopiëren (copy)</option>
              <option value="off" ${mode === "off" ? "selected" : ""}>Geen geluid (uit)</option>
            </select>
          </div>
          <div class="info-cam-meta">
            <div class="info-meta-kv"><span class="info-meta-k">Bron-audio</span><code>${escapeHtml(srcAudio)}</code></div>
            <div class="info-meta-kv"><span class="info-meta-k">Actief</span><code>${escapeHtml(activeText)}</code></div>
          </div>
          ${warnHtml}
        </article>
      `;
    })
    .join("");
}

async function refreshRecordingAudioInfo() {
  try {
    const res = await fetch("/api/info");
    if (!res.ok) return;
    const data = await res.json();
    recAudioInfoByCam.clear();
    if (data.audio_resample_profile) {
      recAudioResampleProfile = data.audio_resample_profile;
    }
    for (const row of data.cameras || []) {
      recAudioInfoByCam.set(row.id, row);
    }
    renderRecordingAudioCameras();
  } catch {
    // Non-fatal: per-camera selectors still work without probe details
  }
}

async function loadRecordingAudioSettings() {
  if (!recAudioForm) return;
  const res = await fetch("/api/setup/recording-audio");
  if (!res.ok) return;
  const s = await res.json();
  recAudioForm.querySelector('select[name="mode"]').value = s.mode || "aac";
  recAudioForm.querySelector('select[name="sample_rate"]').value = String(s.sample_rate || 16000);
  recAudioForm.querySelector('select[name="bitrate"]').value = s.bitrate || "64k";
  syncRecAudioFieldVisibility();
  updateRecAudioSummary(s);
  await refreshRecordingAudioInfo();
}

async function saveRecordingAudioSettings() {
  const payload = {
    mode: recAudioForm.querySelector('select[name="mode"]').value,
    sample_rate: Number(recAudioForm.querySelector('select[name="sample_rate"]').value || 16000),
    bitrate: recAudioForm.querySelector('select[name="bitrate"]').value || "64k",
  };
  const res = await fetch("/api/setup/recording-audio", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Fout bij opslaan van opname-audio");
  }
  const saved = await res.json();
  updateRecAudioSummary(saved);
  await refreshRecordingAudioInfo();
  return saved;
}

if (recAudioCamerasList) {
  recAudioCamerasList.addEventListener("change", async (e) => {
    const select = e.target.closest("select[data-camera-audio-mode]");
    if (!select) return;
    const camId = select.dataset.cameraAudioMode;
    const audioMode = select.value;
    select.disabled = true;
    if (recAudioAutosavePill) recAudioAutosavePill.textContent = "Opslaan…";
    try {
      const res = await fetch(`/api/setup/cameras/${encodeURIComponent(camId)}/quick`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ audio_mode: audioMode }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "Fout bij opslaan van camera-audio");
      }
      const updated = await res.json();
      const idx = loadedCameras.findIndex((c) => c.id === camId);
      if (idx >= 0) loadedCameras[idx] = updated;
      const connSelect = document.getElementById(`conn-audio-${camId}`);
      if (connSelect) connSelect.value = updated.audio_mode;
      await refreshRecordingAudioInfo();
      if (recAudioAutosavePill) recAudioAutosavePill.textContent = "Opgeslagen ✓";
    } catch (err) {
      if (recAudioAutosavePill) recAudioAutosavePill.textContent = "Fout";
      setBanner(recAudioMsg, err.message, "error");
    } finally {
      select.disabled = false;
    }
  });
}

if (recAudioForm) {
  const autoSaveRecAudio = async () => {
    syncRecAudioFieldVisibility();
    if (recAudioAutosavePill) recAudioAutosavePill.textContent = "Opslaan…";
    try {
      await saveRecordingAudioSettings();
      if (recAudioAutosavePill) recAudioAutosavePill.textContent = "Opgeslagen ✓";
    } catch (err) {
      if (recAudioAutosavePill) recAudioAutosavePill.textContent = "Fout";
      setBanner(recAudioMsg, err.message, "error");
    }
  };
  recAudioForm
    .querySelectorAll('#rec-audio-mode, #rec-audio-rate, #rec-audio-bitrate')
    .forEach((el) => {
      el.addEventListener("change", autoSaveRecAudio);
    });
  recAudioForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(recAudioMsg, "Opslaan…");
    try {
      await saveRecordingAudioSettings();
      if (recAudioAutosavePill) recAudioAutosavePill.textContent = "Opgeslagen ✓";
      setBanner(recAudioMsg, "Opname-audio opgeslagen ✓", "ok");
    } catch (err) {
      setBanner(recAudioMsg, err.message, "error");
    }
  });
}

// --- Global Storage & Cleanup Panel ---
const storageForm = document.getElementById("storage-form");
const storageSummaryEl = document.getElementById("storage-summary");
const storageMsg = document.getElementById("storage-msg");
const storageAutosavePill = document.getElementById("storage-autosave-pill");
const storageHysteresisHelp = document.getElementById("storage-hysteresis-help");
const storageDiskDesc = document.getElementById("storage-disk-desc");
const storageDiskMeta = document.getElementById("storage-disk-meta");
const storageDiskFill = document.getElementById("storage-disk-fill");
const storageDiskThresh = document.getElementById("storage-disk-thresh");
const runCleanupBtn = document.getElementById("run-storage-cleanup-btn");

function updateStorageSummaryText(s) {
  if (storageSummaryEl) {
    const parts = [];
    if (Number(s.min_free_disk_pct) > 0) {
      parts.push(`Min. ${s.min_free_disk_pct}% vrij (+${s.free_disk_buffer_pct}%)`);
    } else {
      parts.push("Schijflimiet uit");
    }
    if (Number(s.retention_days) > 0) parts.push(`${s.retention_days}d`);
    if (Number(s.max_recordings_gb) > 0) parts.push(`${s.max_recordings_gb} GB`);
    storageSummaryEl.textContent = parts.join(" · ");
  }
  if (storageHysteresisHelp) {
    const minFree = Number(s.min_free_disk_pct || 0);
    const buf = Number(s.free_disk_buffer_pct || 0);
    if (minFree <= 0) {
      storageHysteresisHelp.textContent =
        "Automatisch opschonen op basis van vrije schijfruimte staat uit (0%).";
    } else {
      const target = Math.min(90, Math.round((minFree + buf) * 10) / 10);
      storageHysteresisHelp.textContent = `Wanneer de vrije schijfruimte onder ${minFree}% zakt, wordt eerst de HEVC-cache geleegd en worden daarna de oudste opnames verwijderd tot ${target}% vrij is.`;
    }
  }
  if (storageDiskThresh) {
    const minFree = Number(s.min_free_disk_pct || 0);
    storageDiskThresh.classList.toggle("hidden", minFree <= 0);
    storageDiskThresh.style.left = `${Math.max(0, Math.min(100, 100 - minFree))}%`;
    storageDiskThresh.title = `Opschoongrens: ${100 - minFree}% gebruikt (${minFree}% vrij)`;
  }
}

function paintStorageDiskOverview(data) {
  if (!data) return;
  const freePct = Math.max(0, Math.round((100 - Number(data.disk_used_pct || 0)) * 10) / 10);
  if (storageDiskDesc) {
    storageDiskDesc.textContent = `${freePct}% vrij (${Number(data.disk_free_gb).toFixed(1)} GB van ${Number(data.disk_total_gb).toFixed(1)} GB)`;
  }
  if (storageDiskMeta) {
    storageDiskMeta.textContent = `Opnames: ${Number(data.recordings_gb).toFixed(2)} GB (${data.total_clips} clips)`;
  }
  if (storageDiskFill) {
    storageDiskFill.style.width = `${Math.max(0, Math.min(100, Number(data.disk_used_pct || 0)))}%`;
  }
}

async function loadStorageOverview() {
  if (!storageForm) return;
  const res = await fetch("/api/storage").catch(() => null);
  if (res && res.ok) paintStorageDiskOverview(await res.json());
}

async function loadStorageSettings() {
  if (!storageForm) return;
  const res = await fetch("/api/setup/storage");
  if (!res.ok) return;
  const s = await res.json();
  storageForm.querySelector('input[name="min_free_disk_pct"]').value = String(s.min_free_disk_pct);
  storageForm.querySelector('input[name="free_disk_buffer_pct"]').value = String(
    s.free_disk_buffer_pct,
  );
  storageForm.querySelector('input[name="retention_days"]').value = String(s.retention_days);
  storageForm.querySelector('input[name="max_recordings_gb"]').value = String(s.max_recordings_gb);
  storageForm.querySelector('input[name="notify_on_cleanup"]').checked =
    s.notify_on_cleanup !== false;
  storageForm.querySelector('input[name="protect_manual_recordings"]').checked = Boolean(
    s.protect_manual_recordings,
  );
  storageForm.querySelector('input[name="auto_warm_proxies"]').checked =
    s.auto_warm_proxies !== false;
  updateStorageSummaryText(s);
  loadStorageOverview();
}

async function saveStorageSettings() {
  const payload = {
    min_free_disk_pct: Number(storageForm.querySelector('input[name="min_free_disk_pct"]').value || 0),
    free_disk_buffer_pct: Number(
      storageForm.querySelector('input[name="free_disk_buffer_pct"]').value || 0,
    ),
    retention_days: Number(storageForm.querySelector('input[name="retention_days"]').value || 0),
    max_recordings_gb: Number(
      storageForm.querySelector('input[name="max_recordings_gb"]').value || 0,
    ),
    notify_on_cleanup: storageForm.querySelector('input[name="notify_on_cleanup"]').checked,
    protect_manual_recordings: storageForm.querySelector(
      'input[name="protect_manual_recordings"]',
    ).checked,
    auto_warm_proxies: storageForm.querySelector('input[name="auto_warm_proxies"]').checked,
  };
  const res = await fetch("/api/setup/storage", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Fout bij opslaan van opslaginstellingen");
  }
  const saved = await res.json();
  updateStorageSummaryText(saved);
  return saved;
}

if (storageForm) {
  const previewStorageHelp = () => {
    updateStorageSummaryText({
      min_free_disk_pct: Number(storageForm.querySelector('input[name="min_free_disk_pct"]').value || 0),
      free_disk_buffer_pct: Number(
        storageForm.querySelector('input[name="free_disk_buffer_pct"]').value || 0,
      ),
      retention_days: Number(storageForm.querySelector('input[name="retention_days"]').value || 0),
      max_recordings_gb: Number(
        storageForm.querySelector('input[name="max_recordings_gb"]').value || 0,
      ),
    });
  };
  storageForm.querySelectorAll("input").forEach((inp) => {
    inp.addEventListener("input", previewStorageHelp);
    inp.addEventListener("change", async () => {
      if (storageAutosavePill) storageAutosavePill.textContent = "Opslaan…";
      try {
        await saveStorageSettings();
        if (storageAutosavePill) storageAutosavePill.textContent = "Opgeslagen ✓";
        if (storageMsg) storageMsg.classList.add("hidden");
      } catch (err) {
        if (storageAutosavePill) storageAutosavePill.textContent = "Fout";
        setBanner(storageMsg, err.message, "error");
      }
    });
  });

  storageForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(storageMsg, "Opslaan…");
    try {
      await saveStorageSettings();
      if (storageAutosavePill) storageAutosavePill.textContent = "Opgeslagen ✓";
      setBanner(storageMsg, "Opslaginstellingen opgeslagen ✓", "ok");
    } catch (err) {
      setBanner(storageMsg, err.message, "error");
    }
  });

  if (runCleanupBtn) {
    runCleanupBtn.addEventListener("click", async () => {
      runCleanupBtn.disabled = true;
      setBanner(storageMsg, "Opslaan & opschonen…");
      try {
        await saveStorageSettings();
        const res = await fetch("/api/setup/storage/cleanup", { method: "POST" });
        if (!res.ok) throw new Error("Opschonen mislukt");
        const data = await res.json();
        paintStorageDiskOverview(data);
        const removedClips =
          Number(data.expired_removed || 0) + Number(data.disk_space_removed || 0);
        const parts = [];
        if (removedClips > 0) parts.push(`${removedClips} opname(s) verwijderd`);
        if (data.compat_cache_removed > 0) {
          parts.push(`${data.compat_cache_removed} cachebestand(en) geleegd`);
        }
        if (data.missing_removed > 0) parts.push(`${data.missing_removed} ontbrekende opgeruimd`);
        if (data.temp_files_removed > 0) parts.push(`${data.temp_files_removed} tijdelijk(e) bestand(en)`);
        const summary = parts.length ? parts.join(" · ") : "Niets om op te schonen";
        setBanner(storageMsg, `Klaar: ${summary} (${Number(data.disk_free_gb).toFixed(1)} GB vrij)`, "ok");
      } catch (err) {
        setBanner(storageMsg, err.message || "Opschonen mislukt", "error");
      } finally {
        runCleanupBtn.disabled = false;
      }
    });
  }
}

loadSetupCameras();
loadNotificationSettings();
loadRecordingAudioSettings();
loadStorageSettings();
connectSettingsTelemetryWs();
