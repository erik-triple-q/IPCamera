const settingsSidebar = document.getElementById("settings-sidebar");
const settingsDetail = document.getElementById("settings-detail");
const cameraNavList = document.getElementById("settings-camera-nav");
const notifNavWrap = document.getElementById("notif-nav-wrap");
const navNotificationsBtn = document.getElementById("nav-notifications-btn");
const toggleAddBtn = document.getElementById("toggle-add-camera");
const cancelAddBtn = document.getElementById("cancel-add-camera");

const cameraDetailPanel = document.getElementById("camera-detail-panel");
const addCameraPanel = document.getElementById("add-camera-panel");
const notificationsPanel = document.getElementById("notifications-panel");

const addForm = document.getElementById("add-camera-form");
const addMsg = document.getElementById("add-camera-msg");

const mobileSettingsQuery = window.matchMedia("(max-width: 900px)");
const reducedMotionSettingsQuery = window.matchMedia("(prefers-reduced-motion: reduce)");

let loadedCameras = [];
let activeView = "camera"; // "camera" | "notifications" | "add" | "none"
let selectedCameraId = null;
let activeTab = "audio"; // "audio" | "vision" | "connection"
let hasAppliedInitialRoute = false;

function setBanner(el, text, type = "info") {
  if (!el) return;
  el.textContent = text;
  el.classList.remove("hidden", "ok", "error");
  if (type === "ok") el.classList.add("ok");
  if (type === "error") el.classList.add("error");
}

function summarizeAudio(trig) {
  if (trig.mode === "off") return "Uit";
  if (trig.mode === "volume") return `Volume (${trig.threshold_dbfs} dBFS)`;
  if (trig.mode === "ai_or_volume") return `AI + ${trig.threshold_dbfs} dBFS`;
  return "AI";
}

function summarizeVision(vision) {
  if (!vision || !vision.enabled) return "Uit";
  const count = (vision.classes || []).length;
  return count ? `${count} klassen` : "Alle klassen";
}

function parkSettingsPanelsInDesktop() {
  for (const panel of [cameraDetailPanel, addCameraPanel, notificationsPanel]) {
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
  syncSettingsPlacement();

  if (scrollMobile && mobileSettingsQuery.matches && view !== "none") {
    const anchorEl =
      view === "add"
        ? addCameraPanel
        : view === "notifications"
          ? notifNavWrap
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

function renderSidebarNav() {
  parkSettingsPanelsInDesktop();
  cameraNavList.innerHTML = "";
  if (loadedCameras.length === 0) {
    cameraNavList.innerHTML = `<li class="panel-sub mono" style="padding: 0.5rem;">Geen camera's</li>`;
    syncSettingsPlacement();
    return;
  }

  loadedCameras.forEach((cam, idx) => {
    const isCurrent = activeView === "camera" && cam.id === selectedCameraId;
    const li = document.createElement("li");
    li.className = `settings-nav-item settings-nav-cam${isCurrent ? " active" : ""}`;
    li.dataset.cameraId = cam.id;

    const statusClass = cam.enabled ? "state-badge active-cam" : "state-badge";
    const statusText = cam.enabled ? "Actief" : "Uit";
    const displayTitle = cam.title || cam.name;

    li.innerHTML = `
      <div class="settings-nav-cam-row">
        <button type="button" class="settings-nav-select" aria-expanded="${isCurrent && mobileSettingsQuery.matches}">
          <div class="settings-nav-item-main">
            <span class="settings-nav-title">${displayTitle}</span>
            <span class="settings-nav-sub mono">${cam.vendor} ${cam.model}</span>
          </div>
          <span class="settings-nav-cam-badges">
            <span class="${statusClass}">${statusText}</span>
            <span class="settings-inline-chevron" aria-hidden="true">▾</span>
          </span>
        </button>
        <div class="settings-nav-order">
          <button type="button" class="btn-order-sm" data-move="up" title="Omhoog" aria-label="Omhoog" ${idx === 0 ? "disabled" : ""}>↑</button>
          <button type="button" class="btn-order-sm" data-move="down" title="Omlaag" aria-label="Omlaag" ${idx === loadedCameras.length - 1 ? "disabled" : ""}>↓</button>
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
    cameraDetailPanel.innerHTML = `<p class="panel-sub mono">Selecteer een camera of voeg een nieuwe camera toe.</p>`;
    return;
  }

  const trig = cam.audio_trigger;
  const vis = cam.vision || { enabled: false, classes: [] };
  const passPlaceholder = cam.has_password ? "•••••••• (ongewijzigd laten)" : "Optioneel";
  const statusClass = cam.enabled ? "state-badge active-cam" : "state-badge";
  const statusText = cam.enabled ? "Actief" : "Uitgeschakeld";
  const displayTitle = cam.title || cam.name;

  cameraDetailPanel.innerHTML = `
    <div class="settings-detail-header">
      <div>
        <div class="settings-detail-title-row">
          <h2>${displayTitle}</h2>
          <span class="${statusClass}">${statusText}</span>
        </div>
        <p class="panel-sub mono">${cam.id} · ${cam.name} · ${cam.vendor} ${cam.model} · ${cam.host}:${cam.port}</p>
      </div>
      <a href="/#camera=${encodeURIComponent(cam.id)}" class="btn-secondary">Live openen →</a>
    </div>

    <div class="settings-tabs" role="tablist" aria-label="Camera instellingen">
      <button type="button" role="tab" class="settings-tab${activeTab === "audio" ? " active" : ""}" data-tab="audio" aria-selected="${activeTab === "audio"}">
        Geluidstrigger <span class="tab-pill mono">${summarizeAudio(trig)}</span>
      </button>
      <button type="button" role="tab" class="settings-tab${activeTab === "vision" ? " active" : ""}" data-tab="vision" aria-selected="${activeTab === "vision"}">
        Beeldherkenning <span class="tab-pill mono">${summarizeVision(vis)}</span>
      </button>
      <button type="button" role="tab" class="settings-tab${activeTab === "connection" ? " active" : ""}" data-tab="connection" aria-selected="${activeTab === "connection"}">
        Verbinding &amp; RTSP
      </button>
    </div>

    <!-- TAB: AUDIO TRIGGER -->
    <form class="settings-form-stack tab-pane${activeTab === "audio" ? "" : " hidden"}" id="trigger-form-${cam.id}" data-pane="audio" novalidate>
      <fieldset class="form-section">
        <legend>1. Modus &amp; Gevoeligheid</legend>
        <p class="form-section-help">Bepaal wanneer audio een opname start: via decibel-drempel, lokale AI (YAMNet), of beide.</p>
        <div class="setup-form">
          <div class="field wide">
            <label>Trigger-modus</label>
            <select name="mode" class="select-input">
              <option value="off" ${trig.mode === "off" ? "selected" : ""}>Uit (alleen handmatige Rec)</option>
              <option value="volume" ${trig.mode === "volume" ? "selected" : ""}>Volume (dBFS drempel)</option>
              <option value="ai" ${trig.mode === "ai" ? "selected" : ""}>AI Geluidsherkenning (YAMNet)</option>
              <option value="ai_or_volume" ${trig.mode === "ai_or_volume" ? "selected" : ""}>AI + Hard geluid (dBFS vangnet)</option>
            </select>
          </div>
          <div class="field mode-field mode-volume">
            <label>Drempelwaarde (dBFS)</label>
            <input type="number" name="threshold_dbfs" min="-90" max="0" step="1" value="${trig.threshold_dbfs}" />
          </div>
          <div class="field mode-field mode-ai">
            <label>Minimale ruisdrempel (dBFS)</label>
            <input type="number" name="ai_noise_floor_dbfs" min="-90" max="-10" step="1" value="${trig.ai_noise_floor_dbfs ?? -60}" />
          </div>
          <div class="field mode-field mode-ai">
            <label>Min. AI-zekerheid (0.05–1.0)</label>
            <input type="number" name="ai_min_confidence" min="0.05" max="1.0" step="0.05" value="${trig.ai_min_confidence ?? 0.30}" />
          </div>
          <label class="checkbox-row wide mode-field mode-active">
            <input type="checkbox" name="speech_bandpass" ${trig.speech_bandpass ? "checked" : ""} />
            Spraakfilter (300–3400 Hz, negeert lage wind en brom)
          </label>
        </div>
      </fieldset>

      <fieldset class="form-section mode-field mode-ai">
        <legend>2. AI-geluidsklassen</legend>
        <p class="form-section-help">Kies op welke geluidstypes opgenomen wordt (alles uit = op alle herkende geluiden).</p>
        <div class="ai-class-pills">
          ${[
            ["speech", "Spraak"],
            ["cat", "Kat"],
            ["dog", "Hond"],
            ["doorbell", "Deurbel"],
            ["alarm", "Alarm / Glas"],
            ["impact", "Knal / Impact"],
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
      </fieldset>

      <fieldset class="form-section mode-field mode-active">
        <legend>3. Opnameduur &amp; Afkoeltijd</legend>
        <p class="form-section-help">Hoelang een clip opneemt na een trigger en hoelang daarna gepauzeerd wordt.</p>
        <div class="setup-form">
          <div class="field">
            <label>Startduur (sec)</label>
            <input type="number" name="record_duration_seconds" min="5" max="3600" step="1" value="${trig.record_duration_seconds}" />
          </div>
          <div class="field">
            <label>Verleng-uitloop (sec)</label>
            <input type="number" name="extend_tail_seconds" min="0" max="600" step="1" value="${trig.extend_tail_seconds}" />
          </div>
          <div class="field">
            <label>Max opnameduur (sec)</label>
            <input type="number" name="max_duration_seconds" min="10" max="7200" step="5" value="${trig.max_duration_seconds}" />
          </div>
          <div class="field">
            <label>Min. geluidsduur (sec)</label>
            <input type="number" name="min_duration_seconds" min="0" max="30" step="0.1" value="${trig.min_duration_seconds}" />
          </div>
          <div class="field">
            <label>Cooldown (sec)</label>
            <input type="number" name="cooldown_seconds" min="0" max="300" step="1" value="${trig.cooldown_seconds}" />
          </div>
          <label class="checkbox-row">
            <input type="checkbox" name="extend_on_retrigger" ${trig.extend_on_retrigger ? "checked" : ""} />
            Verleng bij nieuw geluid
          </label>
        </div>
      </fieldset>

      <div class="settings-form-footer">
        <div class="setup-status-banner mono hidden" id="trigger-msg-${cam.id}"></div>
        <div class="form-actions">
          <button type="submit" class="btn-primary">Geluidstrigger opslaan</button>
        </div>
      </div>
    </form>

    <!-- TAB: VISION -->
    <form class="settings-form-stack tab-pane${activeTab === "vision" ? "" : " hidden"}" id="vision-form-${cam.id}" data-pane="vision" novalidate>
      <fieldset class="form-section">
        <legend>1. Beeldherkenning (YOLO11n)</legend>
        <p class="form-section-help">Periodieke objectdetectie op snapshots (gebruikt de substream als die is ingesteld).</p>
        <div class="setup-form">
          <label class="checkbox-row wide">
            <input type="checkbox" name="enabled" ${vis.enabled ? "checked" : ""} />
            Beeldherkenning actief (mens / kat / hond)
          </label>
          <div class="field wide vision-active-field">
            <label>Objectklassen (leeg = alle 3)</label>
            <div class="ai-class-pills">
              ${[
                ["person", "Persoon"],
                ["cat", "Kat"],
                ["dog", "Hond"],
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
          </div>
        </div>
      </fieldset>

      <fieldset class="form-section vision-active-field">
        <legend>2. Drempels &amp; Opname</legend>
        <p class="form-section-help">Stel de minimale zekerheid, controle-interval en opnameduur bij detectie in.</p>
        <div class="setup-form">
          <div class="field">
            <label>Min. zekerheid (0.10–1.0)</label>
            <input type="number" name="min_confidence" min="0.1" max="1.0" step="0.05" value="${vis.min_confidence ?? 0.6}" />
          </div>
          <div class="field">
            <label>Bewegingsdrempel (0–0.50)</label>
            <input type="number" name="motion_threshold" min="0" max="0.5" step="0.002" value="${vis.motion_threshold ?? 0.008}" />
          </div>
          <div class="field">
            <label>Interval (sec)</label>
            <input type="number" name="poll_interval_seconds" min="0.5" max="10" step="0.5" value="${vis.poll_interval_seconds ?? 1.0}" />
          </div>
          <div class="field">
            <label>Opnameduur (sec)</label>
            <input type="number" name="record_duration_seconds" min="5" max="3600" step="1" value="${vis.record_duration_seconds ?? 30}" />
          </div>
          <label class="checkbox-row">
            <input type="checkbox" name="record_on_detect" ${vis.record_on_detect !== false ? "checked" : ""} />
            Opnemen bij detectie
          </label>
        </div>
      </fieldset>

      <div class="settings-form-footer">
        <div class="setup-status-banner mono hidden" id="vision-msg-${cam.id}"></div>
        <div class="form-actions">
          <button type="submit" class="btn-primary">Beeldherkenning opslaan</button>
        </div>
      </div>
    </form>

    <!-- TAB: CONNECTION -->
    <form class="settings-form-stack tab-pane${activeTab === "connection" ? "" : " hidden"}" id="setup-form-${cam.id}" data-pane="connection">
      <fieldset class="form-section">
        <legend>1. Identiteit &amp; Status</legend>
        <p class="form-section-help">Weergavenaam, volgorde en algemene opties voor deze camera.</p>
        <div class="setup-form">
          <div class="field">
            <label>Titel / locatie (optioneel)</label>
            <input type="text" name="title" value="${cam.title || ""}" placeholder="bv. Woonkamer, Tuin voor" />
          </div>
          <div class="field">
            <label>Naam</label>
            <input type="text" name="name" required value="${cam.name}" />
          </div>
          <div class="field">
            <label>Merk</label>
            <input type="text" name="vendor" required value="${cam.vendor}" />
          </div>
          <div class="field">
            <label>Model</label>
            <input type="text" name="model" required value="${cam.model}" />
          </div>
          <div class="field">
            <label>Volgorde</label>
            <input type="number" name="sort_order" step="1" value="${cam.sort_order}" />
          </div>
          <label class="checkbox-row">
            <input type="checkbox" name="enabled" ${cam.enabled ? "checked" : ""} />
            Camera actief (tonen &amp; opnemen)
          </label>
          <label class="checkbox-row">
            <input type="checkbox" name="transcode_h264" ${cam.transcode_h264 ? "checked" : ""} />
            H.265 → H.264 browser-transcode
          </label>
          <div class="field">
            <label>Audio opname</label>
            <select name="audio_mode">
              <option value="auto" ${cam.audio_mode === "auto" || !cam.audio_mode ? "selected" : ""}>Auto (aanbevolen — kiest beste per camera)</option>
              <option value="resample" ${cam.audio_mode === "resample" ? "selected" : ""}>Altijd opschalen &amp; resync (48 kHz AAC)</option>
              <option value="copy" ${cam.audio_mode === "copy" ? "selected" : ""}>Altijd bron-audio kopiëren (alleen AAC)</option>
            </select>
          </div>
          <label class="checkbox-row wide">
            <input type="checkbox" name="notifications_enabled" ${cam.notifications_enabled !== false ? "checked" : ""} />
            Notificaties voor deze camera
          </label>
        </div>
      </fieldset>

      <fieldset class="form-section">
        <legend>2. RTSP-stream &amp; Credentials</legend>
        <p class="form-section-help">Test eerst de verbinding als je het IP-adres, pad of wachtwoord wijzigt.</p>
        <div class="setup-form">
          <div class="field">
            <label>Host / IP-adres</label>
            <input type="text" name="host" required value="${cam.host}" />
          </div>
          <div class="field">
            <label>RTSP Poort</label>
            <input type="number" name="port" required min="1" max="65535" value="${cam.port}" />
          </div>
          <div class="field">
            <label>Hoofdstream pad</label>
            <input type="text" name="path" required value="${cam.path}" />
          </div>
          <div class="field">
            <label>Substream pad (optioneel)</label>
            <input type="text" name="sub_path" value="${cam.sub_path ?? ""}" />
          </div>
          <div class="field">
            <label>Gebruikersnaam</label>
            <input type="text" name="username" value="${cam.username}" />
          </div>
          <div class="field">
            <label>Wachtwoord</label>
            <input type="password" name="password" placeholder="${passPlaceholder}" autocomplete="new-password" />
          </div>
        </div>
      </fieldset>

      <div class="settings-form-footer">
        <div class="setup-status-banner mono hidden" id="setup-msg-${cam.id}"></div>
        <div class="form-actions">
          <button type="button" class="btn-secondary" id="test-conn-${cam.id}">Test connectie</button>
          <button type="submit" class="btn-primary">Verbinding opslaan</button>
        </div>
      </div>
    </form>
  `;

  // Tab switching
  cameraDetailPanel.querySelectorAll(".settings-tab").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      activeTab = tabBtn.dataset.tab;
      cameraDetailPanel.querySelectorAll(".settings-tab").forEach((b) => {
        const isSel = b.dataset.tab === activeTab;
        b.classList.toggle("active", isSel);
        b.setAttribute("aria-selected", String(isSel));
      });
      cameraDetailPanel.querySelectorAll(".tab-pane").forEach((pane) => {
        pane.classList.toggle("hidden", pane.dataset.pane !== activeTab);
      });
    });
  });

  bindCameraForms(cam);
}

function bindCameraForms(cam) {
  // 1. Audio Trigger form
  const trigForm = document.getElementById(`trigger-form-${cam.id}`);
  const trigMsg = document.getElementById(`trigger-msg-${cam.id}`);
  const modeSelect = trigForm.querySelector('select[name="mode"]');

  const syncTriggerModeVisibility = () => {
    const mode = modeSelect.value;
    trigForm.querySelectorAll(".mode-volume").forEach((el) => {
      el.classList.toggle("hidden", mode !== "volume" && mode !== "ai_or_volume");
    });
    trigForm.querySelectorAll(".mode-ai").forEach((el) => {
      el.classList.toggle("hidden", mode !== "ai" && mode !== "ai_or_volume");
    });
    trigForm.querySelectorAll(".mode-active").forEach((el) => {
      el.classList.toggle("hidden", mode === "off");
    });
  };
  syncTriggerModeVisibility();
  modeSelect.addEventListener("change", syncTriggerModeVisibility);

  trigForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(trigMsg, "Opslaan…");
    const payload = {
      mode: modeSelect.value,
      extend_on_retrigger: trigForm.querySelector('input[name="extend_on_retrigger"]').checked,
      threshold_dbfs: Number(trigForm.querySelector('input[name="threshold_dbfs"]').value),
      ai_noise_floor_dbfs: Number(trigForm.querySelector('input[name="ai_noise_floor_dbfs"]').value),
      record_duration_seconds: Number(trigForm.querySelector('input[name="record_duration_seconds"]').value),
      extend_tail_seconds: Number(trigForm.querySelector('input[name="extend_tail_seconds"]').value),
      max_duration_seconds: Number(trigForm.querySelector('input[name="max_duration_seconds"]').value),
      min_duration_seconds: Number(trigForm.querySelector('input[name="min_duration_seconds"]').value),
      cooldown_seconds: Number(trigForm.querySelector('input[name="cooldown_seconds"]').value),
      ai_min_confidence: Number(trigForm.querySelector('input[name="ai_min_confidence"]').value || 0.3),
      ai_classes: [...trigForm.querySelectorAll('input[name="ai_class"]:checked')].map((el) => el.value),
      speech_bandpass: trigForm.querySelector('input[name="speech_bandpass"]').checked,
    };
    const res = await fetch(`/api/cameras/${cam.id}/trigger`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      const updated = await res.json();
      const idx = loadedCameras.findIndex((c) => c.id === cam.id);
      if (idx !== -1) {
        loadedCameras[idx] = { ...loadedCameras[idx], audio_trigger: updated.audio_trigger };
      }
      const pill = cameraDetailPanel.querySelector('[data-tab="audio"] .tab-pill');
      if (pill) pill.textContent = summarizeAudio(updated.audio_trigger);
      setBanner(trigMsg, "Geluidstrigger opgeslagen", "ok");
    } else {
      const err = await res.json().catch(() => ({}));
      setBanner(trigMsg, err.detail || "Fout bij opslaan van trigger", "error");
    }
  });

  // 2. Vision form
  const visionForm = document.getElementById(`vision-form-${cam.id}`);
  const visionMsg = document.getElementById(`vision-msg-${cam.id}`);
  const visionEnabledCb = visionForm.querySelector('input[name="enabled"]');

  const syncVisionVisibility = () => {
    const on = visionEnabledCb.checked;
    visionForm.querySelectorAll(".vision-active-field").forEach((el) => {
      el.classList.toggle("hidden", !on);
    });
  };
  syncVisionVisibility();
  visionEnabledCb.addEventListener("change", syncVisionVisibility);

  visionForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(visionMsg, "Opslaan…");
    const motionRaw = visionForm.querySelector('input[name="motion_threshold"]').value;
    const payload = {
      enabled: visionEnabledCb.checked,
      classes: [...visionForm.querySelectorAll('input[name="vision_class"]:checked')].map(
        (el) => el.value,
      ),
      min_confidence: Number(visionForm.querySelector('input[name="min_confidence"]').value || 0.6),
      motion_threshold: motionRaw === "" ? 0.008 : Number(motionRaw),
      poll_interval_seconds: Number(
        visionForm.querySelector('input[name="poll_interval_seconds"]').value || 1.0,
      ),
      record_duration_seconds: Number(
        visionForm.querySelector('input[name="record_duration_seconds"]').value || 30,
      ),
      record_on_detect: visionForm.querySelector('input[name="record_on_detect"]').checked,
    };
    const res = await fetch(`/api/cameras/${cam.id}/vision`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      const updated = await res.json();
      const idx = loadedCameras.findIndex((c) => c.id === cam.id);
      if (idx !== -1) {
        loadedCameras[idx] = { ...loadedCameras[idx], vision: updated.vision };
      }
      const pill = cameraDetailPanel.querySelector('[data-tab="vision"] .tab-pill');
      if (pill) pill.textContent = summarizeVision(updated.vision);
      setBanner(visionMsg, "Beeldherkenning opgeslagen", "ok");
    } else {
      const err = await res.json().catch(() => ({}));
      setBanner(visionMsg, err.detail || "Fout bij opslaan van beeldherkenning", "error");
    }
  });

  // 3. Connection form
  const form = document.getElementById(`setup-form-${cam.id}`);
  const msgEl = document.getElementById(`setup-msg-${cam.id}`);
  const testBtn = document.getElementById(`test-conn-${cam.id}`);
  const enabledCheckbox = form.querySelector('input[name="enabled"]');

  testBtn.addEventListener("click", async () => {
    setBanner(msgEl, "Connectie testen…");
    const payload = {
      host: form.querySelector('input[name="host"]').value.trim(),
      port: Number(form.querySelector('input[name="port"]').value),
      path: form.querySelector('input[name="path"]').value.trim(),
      username: form.querySelector('input[name="username"]').value.trim(),
      password: form.querySelector('input[name="password"]').value || null,
    };
    const res = await fetch(`/api/setup/cameras/${cam.id}/test`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      enabledCheckbox.checked = false;
      enabledCheckbox.disabled = true;
      setBanner(msgEl, "Fout bij testen van de verbinding", "error");
      return;
    }
    const result = await res.json();
    if (result.ok) {
      enabledCheckbox.disabled = false;
      if (result.is_hevc) {
        form.querySelector('input[name="transcode_h264"]').checked = true;
      }
      const autoHint = result.recommended_audio_mode === "copy"
        ? "Auto kiest: bron kopiëren (schone AAC)"
        : "Auto kiest: opschalen & resync (48 kHz AAC)";
      const audioMsg = result.audio_warning
        ? `${result.detail} — ${autoHint}. Let op: ${result.audio_warning}`
        : `${result.detail} — ${autoHint}`;
      setBanner(msgEl, audioMsg, "ok");
    } else {
      enabledCheckbox.checked = false;
      enabledCheckbox.disabled = true;
      setBanner(msgEl, result.detail, "error");
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(msgEl, "Opslaan…");
    const subPathRaw = form.querySelector('input[name="sub_path"]').value.trim();
    const passRaw = form.querySelector('input[name="password"]').value;
    const payload = {
      name: form.querySelector('input[name="name"]').value.trim(),
      title: form.querySelector('input[name="title"]').value.trim(),
      vendor: form.querySelector('input[name="vendor"]').value.trim(),
      model: form.querySelector('input[name="model"]').value.trim(),
      enabled: enabledCheckbox.checked,
      transcode_h264: form.querySelector('input[name="transcode_h264"]').checked,
      audio_mode: form.querySelector('select[name="audio_mode"]').value,
      notifications_enabled: form.querySelector('input[name="notifications_enabled"]').checked,
      sort_order: Number(form.querySelector('input[name="sort_order"]').value || 0),
      host: form.querySelector('input[name="host"]').value.trim(),
      port: Number(form.querySelector('input[name="port"]').value),
      path: form.querySelector('input[name="path"]').value.trim(),
      sub_path: subPathRaw || null,
      username: form.querySelector('input[name="username"]').value.trim(),
      password: passRaw || null,
    };
    const res = await fetch(`/api/setup/cameras/${cam.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      await loadSetupCameras();
      const updatedMsg = document.getElementById(`setup-msg-${cam.id}`);
      if (updatedMsg) {
        setBanner(updatedMsg, "Verbinding opgeslagen & gesynchroniseerd", "ok");
      }
    } else {
      const err = await res.json().catch(() => ({}));
      setBanner(msgEl, err.detail || "Fout bij opslaan", "error");
    }
  });
}

async function loadSetupCameras() {
  const res = await fetch("/api/setup/cameras");
  loadedCameras = await res.json();

  let scrollInitialMobile = false;
  if (!hasAppliedInitialRoute) {
    hasAppliedInitialRoute = true;
    const targetCamId = new URLSearchParams(location.search).get("camera_id");
    const explicitTarget = targetCamId
      ? loadedCameras.find((c) => c.id === targetCamId)
      : null;
    const target = explicitTarget || (!mobileSettingsQuery.matches ? loadedCameras[0] : null);
    if (target) {
      selectedCameraId = target.id;
      if (
        location.hash === "#triggers" &&
        target.audio_trigger.mode === "off" &&
        target.vision &&
        target.vision.enabled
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
  } else if (selectedCameraId && !loadedCameras.some((c) => c.id === selectedCameraId)) {
    selectedCameraId = loadedCameras[0]?.id ?? null;
    if (!selectedCameraId && activeView === "camera") {
      activeView = mobileSettingsQuery.matches ? "none" : "notifications";
    }
  }

  renderSidebarNav();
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
    vendor: String(fd.get("vendor") || "").trim(),
    model: String(fd.get("model") || "").trim(),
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
    addForm.reset();
    addMsg.textContent = "";
    selectedCameraId = camId;
    activeTab = "connection";
    activeView = "camera";
    await loadSetupCameras();
  } else {
    const err = await res.json().catch(() => ({}));
    addMsg.textContent = err.detail || "Fout bij toevoegen";
  }
});

const notifForm = document.getElementById("notifications-form");
const notifSummary = document.getElementById("notif-summary");
const notifBadge = document.getElementById("notif-badge");
const notifMsg = document.getElementById("notifications-msg");
const testNotifBtn = document.getElementById("test-notifications-btn");

function updateNotifSummary(s) {
  const active = [];
  if (s.ntfy_enabled) active.push("ntfy");
  if (s.telegram_enabled) active.push("Telegram");
  if (s.email_enabled) active.push("E-mail");
  if (s.webhook_enabled) active.push("Webhook");
  notifSummary.textContent = s.enabled
    ? active.length
      ? `${active.join(", ")} · ${s.cooldown_seconds}s`
      : "Geen kanalen"
    : "Uitgeschakeld";
  notifBadge.textContent = s.enabled ? "Actief" : "Uit";
  notifBadge.className = s.enabled ? "state-badge active-cam" : "state-badge";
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
  notifForm.querySelector('input[name="ntfy_enabled"]').checked = s.ntfy_enabled;
  notifForm.querySelector('input[name="ntfy_url"]').value = s.ntfy_url || "https://ntfy.sh";
  notifForm.querySelector('input[name="ntfy_topic"]').value = s.ntfy_topic || "";
  notifForm.querySelector('input[name="ntfy_token"]').placeholder = s.has_ntfy_token ? "••••••••" : "Token";
  notifForm.querySelector('input[name="telegram_enabled"]').checked = s.telegram_enabled;
  const tgTokLbl = document.getElementById("lbl-telegram-token");
  if (tgTokLbl) {
    tgTokLbl.textContent = s.has_telegram_bot_token ? "Bot Token (opgeslagen)" : "Bot Token";
  }
  notifForm.querySelector('input[name="telegram_bot_token"]').placeholder = s.has_telegram_bot_token
    ? "•••••••• (opgeslagen)"
    : "123456:ABC...";
  notifForm.querySelector('input[name="telegram_chat_id"]').value = s.telegram_chat_id || "";
  notifForm.querySelector('input[name="email_enabled"]').checked = s.email_enabled;
  notifForm.querySelector('input[name="smtp_host"]').value = s.smtp_host || "";
  notifForm.querySelector('input[name="smtp_port"]').value = s.smtp_port;
  notifForm.querySelector('input[name="smtp_username"]').value = s.smtp_username || "";
  notifForm.querySelector('input[name="smtp_password"]').placeholder = s.has_smtp_password
    ? "••••••••"
    : "Wachtwoord";
  notifForm.querySelector('input[name="smtp_from"]').value = s.smtp_from || "";
  notifForm.querySelector('input[name="smtp_to"]').value = s.smtp_to || "";
  notifForm.querySelector('input[name="smtp_use_tls"]').checked = s.smtp_use_tls;
  notifForm.querySelector('input[name="webhook_enabled"]').checked = s.webhook_enabled;
  notifForm.querySelector('input[name="webhook_url"]').value = s.webhook_url || "";
  notifForm.querySelector('input[name="webhook_secret"]').placeholder = s.has_webhook_secret
    ? "••••••••"
    : "Secret";
  updateNotifSummary(s);
}

async function saveNotificationSettings() {
  const payload = {
    enabled: notifForm.querySelector('input[name="enabled"]').checked,
    include_snapshot: notifForm.querySelector('input[name="include_snapshot"]').checked,
    public_base_url: notifForm.querySelector('input[name="public_base_url"]').value.trim(),
    cooldown_seconds: Number(notifForm.querySelector('input[name="cooldown_seconds"]').value || 60),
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
    throw new Error(err.detail || "Fout bij opslaan van notificaties");
  }
  const saved = await res.json();
  updateNotifSummary(saved);
  return saved;
}

if (notifForm) {
  notifForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(notifMsg, "Opslaan…");
    try {
      await saveNotificationSettings();
      setBanner(notifMsg, "Notificaties opgeslagen", "ok");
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
        setBanner(notifMsg, summary || "Klaar", hasErr ? "error" : "ok");
      } else {
        const err = await res.json().catch(() => ({}));
        setBanner(notifMsg, err.detail || "Testmelding mislukt", "error");
      }
    } catch (err) {
      setBanner(notifMsg, err.message || "Testmelding mislukt", "error");
    }
  });
}

loadSetupCameras();
loadNotificationSettings();
