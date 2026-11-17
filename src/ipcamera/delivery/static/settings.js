const setupGrid = document.getElementById("setup-grid");
const toggleAddBtn = document.getElementById("toggle-add-camera");
const cancelAddBtn = document.getElementById("cancel-add-camera");
const addCard = document.getElementById("add-camera-card");
const addForm = document.getElementById("add-camera-form");
const addMsg = document.getElementById("add-camera-msg");

let draggedCard = null;

async function persistCameraOrder() {
  const cards = [...setupGrid.querySelectorAll(".setup-accordion")];
  const cameraIds = cards.map((el) => el.dataset.cameraId);
  cards.forEach((el, idx) => {
    const orderInput = el.querySelector('input[name="sort_order"]');
    if (orderInput) orderInput.value = String(idx + 1);
  });
  await fetch("/api/setup/order", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ camera_ids: cameraIds }),
  });
}

function renderSetupCard(cam) {
  const details = document.createElement("details");
  details.className = "card setup-accordion";
  details.dataset.cameraId = cam.id;
  details.draggable = true;

  const passPlaceholder = cam.has_password ? "••••••••" : "Wachtwoord";
  const trig = cam.audio_trigger;

  details.innerHTML = `
    <summary class="setup-accordion-summary">
      <div class="setup-summary-left">
        <span class="drag-handle" title="Sleep om volgorde te wijzigen" aria-hidden="true">⋮⋮</span>
        <span class="accordion-chevron" aria-hidden="true">▸</span>
        <div>
          <h2>${cam.name}</h2>
          <p class="panel-sub mono">${cam.id} · ${cam.vendor} ${cam.model}</p>
        </div>
      </div>
      <div class="setup-summary-right">
        <button type="button" class="btn-order" data-move="up" aria-label="Omhoog" title="Omhoog">↑</button>
        <button type="button" class="btn-order" data-move="down" aria-label="Omlaag" title="Omlaag">↓</button>
        <span class="meta-pill mono">${trig.threshold_dbfs} dBFS · ${trig.record_duration_seconds}s</span>
        <span class="state-badge ${cam.enabled ? "active-cam" : ""}">
          ${cam.enabled ? "Actief" : "Uitgeschakeld"}
        </span>
      </div>
    </summary>

    <div class="setup-accordion-body">
      <details class="setup-sub-accordion">
        <summary class="setup-sub-summary">
          <span class="accordion-chevron" aria-hidden="true">▸</span>
          <span class="setup-section-title">Verbinding (RTSP)</span>
          <span class="panel-sub mono">${cam.host}:${cam.port}</span>
        </summary>
        <form class="setup-form setup-sub-body" id="setup-form-${cam.id}">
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
          <div class="form-actions">
            <button type="button" class="btn-secondary" id="test-conn-${cam.id}">Test connectie</button>
            <button type="submit" class="btn-primary">Verbinding opslaan</button>
          </div>
          <div class="setup-status-banner mono hidden" id="setup-msg-${cam.id}"></div>
        </form>
      </details>

      <details class="setup-sub-accordion">
        <summary class="setup-sub-summary">
          <span class="accordion-chevron" aria-hidden="true">▸</span>
          <span class="setup-section-title">Geluidstrigger</span>
          <span class="panel-sub mono">${
            trig.mode === "off"
              ? "Uitgeschakeld"
              : trig.mode === "ai"
                ? `AI · ${(trig.ai_classes && trig.ai_classes.length ? trig.ai_classes.join(", ") : "Alle")} · ${trig.record_duration_seconds}s`
                : trig.mode === "ai_or_volume"
                  ? `AI + Vangnet ${trig.threshold_dbfs} dBFS · ${(trig.ai_classes && trig.ai_classes.length ? trig.ai_classes.join(", ") : "Alle")}`
                  : `Volume · ${trig.threshold_dbfs} dBFS · ${trig.record_duration_seconds}s`
          }</span>
        </summary>
        <form class="setup-form setup-sub-body" id="trigger-form-${cam.id}" novalidate>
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
          <div class="field wide mode-field mode-ai">
            <label>AI-klassen (leeg = alle geluiden)</label>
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
          </div>
          <div class="field mode-field mode-active">
            <label>Startduur (sec)</label>
            <input type="number" name="record_duration_seconds" min="5" max="3600" step="1" value="${trig.record_duration_seconds}" />
          </div>
          <div class="field mode-field mode-active">
            <label>Verleng-uitloop (sec)</label>
            <input type="number" name="extend_tail_seconds" min="0" max="600" step="1" value="${trig.extend_tail_seconds}" />
          </div>
          <div class="field mode-field mode-active">
            <label>Max opnameduur (sec)</label>
            <input type="number" name="max_duration_seconds" min="10" max="7200" step="5" value="${trig.max_duration_seconds}" />
          </div>
          <div class="field mode-field mode-active">
            <label>Min. geluidsduur (sec)</label>
            <input type="number" name="min_duration_seconds" min="0" max="30" step="0.1" value="${trig.min_duration_seconds}" />
          </div>
          <div class="field mode-field mode-active">
            <label>Cooldown (sec)</label>
            <input type="number" name="cooldown_seconds" min="0" max="300" step="1" value="${trig.cooldown_seconds}" />
          </div>
          <label class="checkbox-row mode-field mode-active">
            <input type="checkbox" name="extend_on_retrigger" ${trig.extend_on_retrigger ? "checked" : ""} />
            Verleng bij nieuw geluid
          </label>
          <div class="form-actions">
            <button type="submit" class="btn-primary">Trigger opslaan</button>
          </div>
          <div class="setup-status-banner mono hidden" id="trigger-msg-${cam.id}"></div>
        </form>
      </details>

      <details class="setup-sub-accordion">
        <summary class="setup-sub-summary">
          <span class="accordion-chevron" aria-hidden="true">▸</span>
          <span class="setup-section-title">Beeldherkenning (YOLO11n)</span>
          <span class="panel-sub mono">${
            (cam.vision && cam.vision.enabled)
              ? `Actief · ${(cam.vision.classes && cam.vision.classes.length ? cam.vision.classes.join(", ") : "Alle")} · ${cam.vision.poll_interval_seconds ?? 1}s`
              : "Uitgeschakeld"
          }</span>
        </summary>
        <form class="setup-form setup-sub-body" id="vision-form-${cam.id}" novalidate>
          <label class="checkbox-row">
            <input type="checkbox" name="enabled" ${cam.vision && cam.vision.enabled ? "checked" : ""} />
            Beeldherkenning actief (mens / kat / hond)
          </label>
          <div class="field wide">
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
                  <input type="checkbox" name="vision_class" value="${val}" ${((cam.vision && cam.vision.classes) || []).includes(val) ? "checked" : ""} />
                  <span>${label}</span>
                </label>`,
                )
                .join("")}
            </div>
          </div>
          <div class="field">
            <label>Min. zekerheid (0.10–1.0)</label>
            <input type="number" name="min_confidence" min="0.1" max="1.0" step="0.05" value="${(cam.vision && cam.vision.min_confidence) ?? 0.45}" />
          </div>
          <div class="field">
            <label>Interval (sec)</label>
            <input type="number" name="poll_interval_seconds" min="0.5" max="10" step="0.5" value="${(cam.vision && cam.vision.poll_interval_seconds) ?? 1.0}" />
          </div>
          <div class="field">
            <label>Opnameduur (sec)</label>
            <input type="number" name="record_duration_seconds" min="5" max="3600" step="1" value="${(cam.vision && cam.vision.record_duration_seconds) ?? 30}" />
          </div>
          <label class="checkbox-row">
            <input type="checkbox" name="record_on_detect" ${!cam.vision || cam.vision.record_on_detect !== false ? "checked" : ""} />
            Opnemen bij detectie
          </label>
          <div class="form-actions">
            <button type="submit" class="btn-primary">Beeldherkenning opslaan</button>
          </div>
          <div class="setup-status-banner mono hidden" id="vision-msg-${cam.id}"></div>
        </form>
      </details>
    </div>
  `;

  setupGrid.appendChild(details);

  details.querySelectorAll(".btn-order").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.preventDefault();
      e.stopPropagation();
      const dir = btn.dataset.move;
      if (dir === "up" && details.previousElementSibling) {
        setupGrid.insertBefore(details, details.previousElementSibling);
        await persistCameraOrder();
      } else if (dir === "down" && details.nextElementSibling) {
        setupGrid.insertBefore(details.nextElementSibling, details);
        await persistCameraOrder();
      }
    });
  });

  details.addEventListener("dragstart", (e) => {
    if (e.target.closest("input, textarea, select, button")) {
      e.preventDefault();
      return;
    }
    draggedCard = details;
    details.classList.add("dragging");
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", cam.id);
  });

  details.addEventListener("dragend", () => {
    details.classList.remove("dragging");
    setupGrid.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
    draggedCard = null;
  });

  details.addEventListener("dragover", (e) => {
    if (!draggedCard || draggedCard === details) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    details.classList.add("drag-over");
  });

  details.addEventListener("dragleave", () => {
    details.classList.remove("drag-over");
  });

  details.addEventListener("drop", async (e) => {
    e.preventDefault();
    details.classList.remove("drag-over");
    if (!draggedCard || draggedCard === details) return;

    const cards = [...setupGrid.querySelectorAll(".setup-accordion")];
    const fromIdx = cards.indexOf(draggedCard);
    const toIdx = cards.indexOf(details);
    if (fromIdx < toIdx) {
      details.after(draggedCard);
    } else {
      details.before(draggedCard);
    }
    await persistCameraOrder();
  });

  const form = details.querySelector(`#setup-form-${cam.id}`);
  const msgEl = details.querySelector(`#setup-msg-${cam.id}`);
  const testBtn = details.querySelector(`#test-conn-${cam.id}`);
  const enabledCheckbox = form.querySelector('input[name="enabled"]');

  const setBanner = (el, text, statusClass = "") => {
    if (!text) {
      el.className = "setup-status-banner mono hidden";
      el.textContent = "";
      return;
    }
    el.className = `setup-status-banner mono ${statusClass}`.trim();
    el.textContent = text;
  };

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
      setBanner(msgEl, result.detail, "ok");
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
      vendor: form.querySelector('input[name="vendor"]').value.trim(),
      model: form.querySelector('input[name="model"]').value.trim(),
      enabled: enabledCheckbox.checked,
      transcode_h264: form.querySelector('input[name="transcode_h264"]').checked,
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

  const trigForm = details.querySelector(`#trigger-form-${cam.id}`);
  const trigMsg = details.querySelector(`#trigger-msg-${cam.id}`);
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
    };
    const res = await fetch(`/api/cameras/${cam.id}/trigger`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      setBanner(trigMsg, "Geluidstrigger opgeslagen", "ok");
    } else {
      const err = await res.json().catch(() => ({}));
      setBanner(trigMsg, err.detail || "Fout bij opslaan van trigger", "error");
    }
  });

  const visionForm = details.querySelector(`#vision-form-${cam.id}`);
  const visionMsg = details.querySelector(`#vision-msg-${cam.id}`);
  visionForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    setBanner(visionMsg, "Opslaan…");
    const payload = {
      enabled: visionForm.querySelector('input[name="enabled"]').checked,
      classes: [...visionForm.querySelectorAll('input[name="vision_class"]:checked')].map(
        (el) => el.value,
      ),
      min_confidence: Number(visionForm.querySelector('input[name="min_confidence"]').value || 0.45),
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
      setBanner(visionMsg, "Beeldherkenning opgeslagen", "ok");
    } else {
      const err = await res.json().catch(() => ({}));
      setBanner(visionMsg, err.detail || "Fout bij opslaan van beeldherkenning", "error");
    }
  });
}

async function loadSetupCameras() {
  const res = await fetch("/api/setup/cameras");
  const cameras = await res.json();
  setupGrid.innerHTML = "";
  cameras.forEach((cam) => renderSetupCard(cam));
}

toggleAddBtn.addEventListener("click", () => {
  addCard.classList.toggle("hidden");
});

cancelAddBtn.addEventListener("click", () => {
  addCard.classList.add("hidden");
});

addForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  addMsg.textContent = "Toevoegen…";
  const fd = new FormData(addForm);
  const subPathRaw = String(fd.get("sub_path") || "").trim();
  const payload = {
    id: String(fd.get("id") || "").trim(),
    name: String(fd.get("name") || "").trim(),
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
    addCard.classList.add("hidden");
    addMsg.textContent = "";
    await loadSetupCameras();
  } else {
    const err = await res.json().catch(() => ({}));
    addMsg.textContent = err.detail || "Fout bij toevoegen";
  }
});

loadSetupCameras();
