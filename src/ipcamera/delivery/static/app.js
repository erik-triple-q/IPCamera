const cameraGrid = document.getElementById("camera-grid");
const cameraCount = document.getElementById("camera-count");
const storageChip = document.getElementById("storage-chip");
const wsDot = document.getElementById("ws-dot");
const wsLabel = document.getElementById("ws-label");

const expandBackdrop = document.createElement("div");
expandBackdrop.className = "expand-backdrop hidden";
document.body.appendChild(expandBackdrop);

function collapseExpandedCard() {
  document.querySelectorAll(".camera-card.expanded").forEach((el) => el.classList.remove("expanded"));
  expandBackdrop.classList.add("hidden");
}

expandBackdrop.addEventListener("click", collapseExpandedCard);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") collapseExpandedCard();
});

const dbfsToPercent = (dbfs) => Math.max(0, Math.min(100, ((dbfs + 90) / 90) * 100));

function formatMmSs(totalSeconds) {
  const s = Math.max(0, Math.floor(totalSeconds));
  const mins = String(Math.floor(s / 60)).padStart(2, "0");
  const secs = String(s % 60).padStart(2, "0");
  return `${mins}:${secs}`;
}

const MSE_CODECS = [
  "avc1.640029",
  "avc1.64002A",
  "avc1.4D001F",
  "avc1.42E01E",
  "hvc1.1.6.L153.B0",
  "hev1.1.6.L153.B0",
  "mp4a.40.2",
  "mp4a.40.5",
  "opus",
];

function muteVideoElement(videoEl) {
  videoEl.defaultMuted = true;
  videoEl.muted = true;
}

function supportedMseCodecs() {
  if (typeof MediaSource === "undefined") return [];
  return MSE_CODECS.filter(
    (c) =>
      MediaSource.isTypeSupported(`video/mp4; codecs="${c}"`) ||
      MediaSource.isTypeSupported(`audio/mp4; codecs="${c}"`),
  );
}

function startHlsStream(cameraId, videoEl, statusEl) {
  statusEl.textContent = "Live (HLS)";
  muteVideoElement(videoEl);
  videoEl.srcObject = null;
  videoEl.src = `/api/hls/stream.m3u8?src=${encodeURIComponent(cameraId)}`;
  videoEl.play().catch(() => {});
}

function startMseStream(cameraId, videoEl, statusEl) {
  const codecs = supportedMseCodecs();
  if (codecs.length === 0) {
    startHlsStream(cameraId, videoEl, statusEl);
    return;
  }

  statusEl.textContent = "Verbinden (MSE)…";
  muteVideoElement(videoEl);

  const ms = new MediaSource();
  const objectUrl = URL.createObjectURL(ms);
  videoEl.srcObject = null;
  videoEl.src = objectUrl;

  let ws = null;
  let sb = null;
  let queue = [];
  let closed = false;

  const cleanup = () => {
    closed = true;
    if (ws && ws.readyState < WebSocket.CLOSING) {
      ws.close();
    }
    URL.revokeObjectURL(objectUrl);
  };

  const flushQueue = () => {
    if (!sb || sb.updating || queue.length === 0 || ms.readyState !== "open") return;
    const chunk = queue.shift();
    try {
      sb.appendBuffer(chunk);
    } catch {
      queue = [];
    }
  };

  ms.addEventListener("sourceopen", () => {
    if (closed) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws/stream/${encodeURIComponent(cameraId)}`);
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "mse", value: codecs.join(",") }));
    };

    ws.onmessage = (event) => {
      if (typeof event.data === "string") {
        let msg;
        try {
          msg = JSON.parse(event.data);
        } catch {
          return;
        }
        if (msg.type === "mse" && !sb && ms.readyState === "open") {
          try {
            sb = ms.addSourceBuffer(msg.value);
            sb.mode = "segments";
            sb.addEventListener("updateend", () => {
              if (!sb || sb.updating || ms.readyState !== "open") return;
              if (sb.buffered.length > 0) {
                const start = sb.buffered.start(0);
                const end = sb.buffered.end(sb.buffered.length - 1);
                if (end - videoEl.currentTime > 1.5) {
                  videoEl.currentTime = end - 0.15;
                }
                if (end - start > 8) {
                  try {
                    sb.remove(start, end - 3);
                    return;
                  } catch {
                    // Ignore if SourceBuffer is busy
                  }
                }
              }
              flushQueue();
            });
            statusEl.textContent = "Live (MSE)";
            videoEl.play().catch(() => {});
          } catch {
            cleanup();
            startHlsStream(cameraId, videoEl, statusEl);
          }
        }
        return;
      }

      if (queue.length > 30) {
        queue = queue.slice(-10);
      }
      queue.push(new Uint8Array(event.data));
      flushQueue();
    };

    ws.onclose = () => {
      if (closed) return;
      cleanup();
      statusEl.textContent = "Herverbinden…";
      setTimeout(() => startMseStream(cameraId, videoEl, statusEl), 2000);
    };
  });
}

const AI_CLASS_LABELS = {
  speech: "Spraak",
  cat: "Kat",
  dog: "Hond",
  doorbell: "Deurbel",
  alarm: "Alarm",
  impact: "Knal",
};

const VISION_CLASS_LABELS = {
  person: "Persoon",
  cat: "Kat",
  dog: "Hond",
};

function formatAudioSummary(trig) {
  if (trig.mode === "off" || !trig.enabled) return "Audio: Uit";
  if (trig.mode === "volume") return `Volume: ${trig.threshold_dbfs} dBFS`;
  const classes = (trig.ai_classes || []).map((c) => AI_CLASS_LABELS[c] || c);
  const label = classes.length ? classes.join(", ") : "Alle";
  if (trig.mode === "ai_or_volume") {
    return `Audio: ${label} · Vangnet ${trig.threshold_dbfs} dBFS`;
  }
  return `Audio: ${label} (≥ ${trig.ai_noise_floor_dbfs ?? -60} dBFS)`;
}

function formatVisionSummary(vision) {
  if (!vision || !vision.enabled) return "Beeld: Uit";
  const classes = (vision.classes || []).map((c) => VISION_CLASS_LABELS[c] || c);
  return `Beeld: ${classes.length ? classes.join(", ") : "Persoon, Kat, Hond"}`;
}

function renderTriggerSummary(cam, trig) {
  const canAdjustThreshold = trig.mode === "volume" || trig.mode === "ai_or_volume";
  const sliderLabel = trig.mode === "ai_or_volume" ? "Vangnet (dBFS)" : "Drempelwaarde (dBFS)";
  const toggleBtn = canAdjustThreshold
    ? `<button type="button" class="btn-thresh-toggle mono" id="thresh-toggle-${cam.id}" aria-expanded="false">Drempel ▾</button>`
    : "";
  const drawer = canAdjustThreshold
    ? `
      <div class="threshold-drawer hidden" id="thresh-drawer-${cam.id}">
        <label class="threshold-label" for="thresh-range-${cam.id}">${sliderLabel}</label>
        <input
          id="thresh-range-${cam.id}"
          class="threshold-range"
          type="range"
          min="-80"
          max="-5"
          step="1"
          value="${trig.threshold_dbfs}"
        />
        <span class="mono threshold-status" id="thresh-save-${cam.id}">${trig.threshold_dbfs} dBFS</span>
      </div>
    `
    : "";

  const clipsBtn = `<button type="button" class="btn-clips-toggle mono" id="clips-toggle-${cam.id}" aria-expanded="false">0 opnames ▾</button>`;
  const clipsDrawer = `
    <div class="clips-drawer hidden" id="clips-drawer-${cam.id}">
      <div class="clips-drawer-body mono" id="clips-body-${cam.id}">Laden…</div>
    </div>
  `;

  return `
    <div class="trigger-summary-bar" id="thresh-bar-${cam.id}">
      <div class="trigger-summary-items mono">
        <span class="summary-chip" id="audio-summary-${cam.id}">${formatAudioSummary(trig)}</span>
        <span class="summary-chip">${formatVisionSummary(cam.vision)}</span>
      </div>
      <div class="summary-actions">
        ${clipsBtn}
        ${toggleBtn}
      </div>
    </div>
    ${drawer}
    ${clipsDrawer}
  `;
}

function renderCameraCard(cam) {
  const card = document.createElement("article");
  card.className = "camera-card";
  card.dataset.cameraId = cam.id;

  const trig = cam.audio_trigger;
  const activeThresh = trig.mode === "ai" ? (trig.ai_noise_floor_dbfs ?? -60) : trig.threshold_dbfs;
  const threshTitle =
    trig.mode === "ai" ? "Ruisvloer" : trig.mode === "ai_or_volume" ? "Vangnet" : "Drempel";
  const threshPct = dbfsToPercent(activeThresh);
  const noiseFloorMarker =
    trig.mode === "ai_or_volume"
      ? `<div class="meter-noise-floor" style="left: ${dbfsToPercent(trig.ai_noise_floor_dbfs ?? -60)}%" title="AI-ruisvloer: ${trig.ai_noise_floor_dbfs ?? -60} dBFS"></div>`
      : "";
  const badgeText = trig.mode === "off" || !trig.enabled ? "trigger uit" : "idle";
  const badgeClass = trig.mode === "off" || !trig.enabled ? "state-badge disabled" : "state-badge";

  card.innerHTML = `
    <div class="camera-header">
      <div class="camera-header-left">
        <span class="camera-sub mono">${cam.name}</span>
      </div>
      <div class="camera-header-right">
        <button
          class="btn-rec"
          type="button"
          id="rec-${cam.id}"
          aria-pressed="false"
          title="Handmatige opname starten/stoppen"
        >
          <span class="rec-dot" aria-hidden="true"></span>
          <span class="rec-label">Rec</span>
        </button>
        <span class="${badgeClass}" id="state-${cam.id}">${badgeText}</span>
        <button
          class="btn-close-expand"
          type="button"
          id="close-expand-${cam.id}"
          aria-label="Vergroting sluiten"
          title="Sluiten (Esc)"
        >✕</button>
      </div>
    </div>
    <div class="detection-strip mono" id="det-strip-${cam.id}">
      <span class="det-idle" id="det-idle-${cam.id}">Geen actieve detectie</span>
      <span class="ai-tag hidden" id="ai-${cam.id}"></span>
      <span class="ai-tag vision-tag hidden" id="vision-${cam.id}"></span>
    </div>
    <div class="video-wrap" id="wrap-${cam.id}">
      <video id="video-${cam.id}" autoplay muted playsinline></video>
      <div class="video-controls-bar">
        <button class="vc-btn" type="button" id="mute-${cam.id}" title="Geluid aan/uit">Geluid uit</button>
        <div class="vc-right">
          <button class="vc-btn hidden" type="button" id="pip-${cam.id}" title="Picture-in-Picture">PiP</button>
          <button class="vc-btn" type="button" id="fs-${cam.id}" title="Volledig scherm">Volledig scherm</button>
        </div>
      </div>
      <div class="video-status mono" id="vstatus-${cam.id}">Verbinden…</div>
    </div>
    <div class="meter-bar">
      <div class="meter-info mono">
        <span>Audio: <strong id="rms-${cam.id}">-90.0</strong> dBFS</span>
        <span>${threshTitle}: <strong id="thresh-label-${cam.id}">${activeThresh.toFixed(1)}</strong> dBFS</span>
      </div>
      <div class="meter-track">
        <div class="meter-fill" id="fill-${cam.id}"></div>
        ${noiseFloorMarker}
        <div class="meter-threshold" id="thresh-line-${cam.id}" style="left: ${threshPct}%"></div>
      </div>
    </div>
    ${renderTriggerSummary(cam, trig)}
  `;

  cameraGrid.appendChild(card);

  const threshToggle = card.querySelector(`#thresh-toggle-${cam.id}`);
  const threshDrawer = card.querySelector(`#thresh-drawer-${cam.id}`);
  if (threshToggle && threshDrawer) {
    threshToggle.addEventListener("click", () => {
      const open = threshDrawer.classList.toggle("hidden") === false;
      threshToggle.setAttribute("aria-expanded", String(open));
      threshToggle.textContent = open ? "Drempel ▴" : "Drempel ▾";
    });
  }

  const clipsToggle = card.querySelector(`#clips-toggle-${cam.id}`);
  const clipsDrawer = card.querySelector(`#clips-drawer-${cam.id}`);
  const clipsBody = card.querySelector(`#clips-body-${cam.id}`);
  if (clipsToggle && clipsDrawer && clipsBody) {
    clipsToggle.addEventListener("click", async () => {
      const open = clipsDrawer.classList.toggle("hidden") === false;
      clipsToggle.setAttribute("aria-expanded", String(open));
      const count = clipsToggle.dataset.count || "0";
      const noun = count === "1" ? "opname" : "opnames";
      clipsToggle.textContent = open ? `${count} ${noun} ▴` : `${count} ${noun} ▾`;
      if (open) {
        await loadCameraClipsTable(cam.id, clipsBody);
      }
    });
  }

  const rangeInput = card.querySelector(`#thresh-range-${cam.id}`);
  const recBtn = card.querySelector(`#rec-${cam.id}`);
  recBtn.addEventListener("click", async () => {
    const isActive = recBtn.classList.contains("active");
    const action = isActive ? "stop" : "start";
    recBtn.disabled = true;
    try {
      const res = await fetch(`/api/cameras/${cam.id}/record/${action}`, { method: "POST" });
      if (res.ok) {
        recBtn.classList.toggle("active", !isActive);
        recBtn.setAttribute("aria-pressed", String(!isActive));
        recBtn.querySelector(".rec-label").textContent = !isActive ? "Stop" : "Rec";
      }
    } finally {
      recBtn.disabled = false;
    }
  });
  const threshLine = card.querySelector(`#thresh-line-${cam.id}`);
  const threshLabel = card.querySelector(`#thresh-label-${cam.id}`);
  const threshSave = card.querySelector(`#thresh-save-${cam.id}`);

  if (rangeInput) {
    rangeInput.addEventListener("input", () => {
      const val = Number(rangeInput.value);
      threshLabel.textContent = val.toFixed(1);
      threshLine.style.left = `${dbfsToPercent(val)}%`;
      threshSave.textContent = `${val} dBFS`;
      threshSave.style.color = "";
    });

    rangeInput.addEventListener("change", async () => {
      const val = Number(rangeInput.value);
      threshSave.textContent = "Opslaan…";
      const res = await fetch(`/api/cameras/${cam.id}/trigger`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ threshold_dbfs: val }),
      });
      if (res.ok) {
        threshSave.textContent = `${val} dBFS · Opgeslagen`;
        threshSave.style.color = "var(--ok)";
      } else {
        threshSave.textContent = "Fout bij opslaan";
        threshSave.style.color = "var(--danger)";
      }
      setTimeout(() => {
        threshSave.textContent = `${val} dBFS`;
        threshSave.style.color = "";
      }, 2000);
    });
  }

  const videoWrap = card.querySelector(`#wrap-${cam.id}`);
  const videoEl = card.querySelector(`#video-${cam.id}`);
  const muteBtn = card.querySelector(`#mute-${cam.id}`);
  const pipBtn = card.querySelector(`#pip-${cam.id}`);
  const fsBtn = card.querySelector(`#fs-${cam.id}`);

  const syncMuteLabel = () => {
    if (videoEl.dataset.recording === "true") {
      muteBtn.textContent = "Geluid uit (opname)";
      muteBtn.disabled = true;
    } else {
      muteBtn.disabled = false;
      muteBtn.textContent = videoEl.muted ? "Geluid uit" : "Geluid aan";
    }
  };

  muteVideoElement(videoEl);
  syncMuteLabel();
  muteBtn.addEventListener("click", () => {
    if (videoEl.dataset.recording === "true") return;
    videoEl.muted = !videoEl.muted;
    syncMuteLabel();
  });
  videoEl.addEventListener("volumechange", () => {
    if (videoEl.dataset.recording === "true" && !videoEl.muted) {
      videoEl.muted = true;
    }
    syncMuteLabel();
  });

  const supportsStandardPip =
    "pictureInPictureEnabled" in document && document.pictureInPictureEnabled;
  const supportsWebkitPip = typeof videoEl.webkitSetPresentationMode === "function";
  if (supportsStandardPip || supportsWebkitPip) {
    pipBtn.classList.remove("hidden");
    pipBtn.addEventListener("click", async () => {
      try {
        if (supportsStandardPip) {
          if (document.pictureInPictureElement === videoEl) {
            await document.exitPictureInPicture();
          } else {
            await videoEl.requestPictureInPicture();
          }
        } else {
          const nextMode =
            videoEl.webkitPresentationMode === "picture-in-picture"
              ? "inline"
              : "picture-in-picture";
          videoEl.webkitSetPresentationMode(nextMode);
        }
      } catch {
        // Ignore if stream has no video frames yet
      }
    });
  }

  fsBtn.addEventListener("click", () => {
    if (document.fullscreenElement) {
      document.exitFullscreen();
    } else {
      videoWrap.requestFullscreen();
    }
  });

  card.querySelector(`#close-expand-${cam.id}`).addEventListener("click", collapseExpandedCard);

  videoWrap.addEventListener("click", (e) => {
    if (e.target.closest(".video-controls-bar")) return;
    const willExpand = !card.classList.contains("expanded");
    collapseExpandedCard();
    if (willExpand) {
      card.classList.add("expanded");
      expandBackdrop.classList.remove("hidden");
      if (location.hash !== "#expanded") {
        history.pushState({ expanded: true }, "", "#expanded");
      }
    }
  });

  const statusEl = card.querySelector(`#vstatus-${cam.id}`);
  startMseStream(cam.id, videoEl, statusEl);
}

async function loadCameras() {
  const res = await fetch("/api/cameras");
  const cameras = await res.json();
  cameraGrid.innerHTML = "";
  cameraGrid.classList.toggle("single-camera", cameras.length === 1);
  cameras.forEach(renderCameraCard);
  cameraCount.textContent = `${cameras.length} ${cameras.length === 1 ? "camera" : "camera's"}`;

  if (location.hash.startsWith("#camera=")) {
    const targetId = decodeURIComponent(location.hash.slice("#camera=".length));
    const targetCard = cameraGrid.querySelector(`.camera-card[data-camera-id="${CSS.escape(targetId)}"]`);
    if (targetCard) {
      collapseExpandedCard();
      targetCard.classList.add("expanded");
      expandBackdrop.classList.remove("hidden");
    }
  }
}

function syncDetectionIdle(cameraId) {
  const aiEl = document.getElementById(`ai-${cameraId}`);
  const visEl = document.getElementById(`vision-${cameraId}`);
  const idleEl = document.getElementById(`det-idle-${cameraId}`);
  if (!idleEl) return;
  const hasAny =
    (aiEl && !aiEl.classList.contains("hidden")) ||
    (visEl && !visEl.classList.contains("hidden"));
  idleEl.classList.toggle("hidden", Boolean(hasAny));
}

const TRIGGER_REASON_LABELS = {
  person: "persoon",
  cat: "kat",
  dog: "hond",
  speech: "spraak",
  doorbell: "deurbel",
  alarm: "alarm",
  impact: "knal",
  audio: "volume",
  manual: "handmatig",
};

function formatReasonTag(reason) {
  return TRIGGER_REASON_LABELS[reason] || reason || "";
}

function connectAudioWs() {
  const uiThrottle = new Map();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/audio-levels`);
  ws.onopen = () => {
    wsDot.classList.add("connected");
    wsLabel.textContent = "Live audio";
  };
  ws.onclose = () => {
    wsDot.classList.remove("connected");
    wsLabel.textContent = "Herverbinden…";
    setTimeout(connectAudioWs, 2000);
  };
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    const nowMs = performance.now();
    let camUi = uiThrottle.get(msg.camera_id);
    if (!camUi) {
      camUi = {
        lastFillAt: 0,
        lastRmsAt: 0,
        lastAiAt: 0,
        aiHoldUntil: 0,
        visionHoldUntil: 0,
        visionRecording: false,
        visionRemaining: null,
        visionReason: null,
        smoothedRms: msg.rms_dbfs ?? -90.0,
      };
      uiThrottle.set(msg.camera_id, camUi);
    }
    if (msg.type === "vision") {
      camUi.visionRecording = Boolean(msg.recording);
      camUi.visionRemaining = msg.remaining_seconds ?? null;
      camUi.visionReason = msg.trigger_reason || null;
      const visEl = document.getElementById(`vision-${msg.camera_id}`);
      if (visEl) {
        const labels = { person: "Persoon", cat: "Kat", dog: "Hond" };
        if (msg.label) {
          camUi.visionHoldUntil = nowMs + 2500;
          const pct = Math.round((msg.confidence || 0) * 100);
          const nextText = `Beeld: ${labels[msg.label] || msg.label} (${pct}%)`;
          if (visEl.textContent !== nextText) visEl.textContent = nextText;
          if (visEl.classList.contains("hidden")) visEl.classList.remove("hidden");
        } else if (nowMs >= camUi.visionHoldUntil && !visEl.classList.contains("hidden")) {
          visEl.classList.add("hidden");
        }
        syncDetectionIdle(msg.camera_id);
      }
      const stateEl = document.getElementById(`state-${msg.camera_id}`);
      if (stateEl && camUi.visionRecording) {
        const rem = camUi.visionRemaining != null ? ` · ${Math.ceil(camUi.visionRemaining)}s` : "";
        const why = formatReasonTag(camUi.visionReason) || "beeld";
        const nextText = `recording · ${why}${rem}`;
        if (stateEl.textContent !== nextText) stateEl.textContent = nextText;
        if (stateEl.className !== "state-badge recording") stateEl.className = "state-badge recording";
      }
      return;
    }
    camUi.smoothedRms = camUi.smoothedRms * 0.55 + msg.rms_dbfs * 0.45;

    const rmsEl = document.getElementById(`rms-${msg.camera_id}`);
    const fillEl = document.getElementById(`fill-${msg.camera_id}`);
    const stateEl = document.getElementById(`state-${msg.camera_id}`);
    const videoEl = document.getElementById(`video-${msg.camera_id}`);
    const recBtn = document.getElementById(`rec-${msg.camera_id}`);
    const aiEl = document.getElementById(`ai-${msg.camera_id}`);
    if (rmsEl && nowMs - camUi.lastRmsAt >= 300) {
      camUi.lastRmsAt = nowMs;
      rmsEl.textContent = camUi.smoothedRms.toFixed(1);
    }
    if (fillEl && nowMs - camUi.lastFillAt >= 120) {
      camUi.lastFillAt = nowMs;
      fillEl.style.width = `${dbfsToPercent(camUi.smoothedRms)}%`;
    }
    if (aiEl) {
      if (msg.ai_label) {
        camUi.aiHoldUntil = nowMs + 2000;
        if (nowMs - camUi.lastAiAt >= 800 || aiEl.classList.contains("hidden")) {
          camUi.lastAiAt = nowMs;
          const pct = Math.round((msg.ai_confidence || 0) * 100);
          const nextText = `Geluid: ${msg.ai_label} (${pct}%)`;
          if (aiEl.textContent !== nextText) aiEl.textContent = nextText;
          if (aiEl.classList.contains("hidden")) aiEl.classList.remove("hidden");
        }
      } else if (nowMs >= camUi.aiHoldUntil && !aiEl.classList.contains("hidden")) {
        aiEl.classList.add("hidden");
      }
      syncDetectionIdle(msg.camera_id);
    }
    if (recBtn && typeof msg.manual_recording === "boolean") {
      const wasActive = recBtn.classList.contains("active");
      if (wasActive !== msg.manual_recording) {
        recBtn.classList.toggle("active", msg.manual_recording);
        recBtn.setAttribute("aria-pressed", String(msg.manual_recording));
        recBtn.querySelector(".rec-label").textContent = msg.manual_recording ? "Stop" : "Rec";
      }
    }
    if (videoEl) {
      const isRec = msg.state === "recording";
      const nextRec = isRec ? "true" : "false";
      if (videoEl.dataset.recording !== nextRec) {
        videoEl.dataset.recording = nextRec;
      }
      if (isRec && !videoEl.muted) {
        videoEl.muted = true;
      }
    }
    if (stateEl) {
      let nextText;
      let nextClass;
      if (msg.manual_recording) {
        const elapsed =
          msg.manual_elapsed_seconds != null ? ` ${formatMmSs(msg.manual_elapsed_seconds)}` : "";
        nextText = `recording · handmatig${elapsed}`;
        nextClass = "state-badge recording";
      } else if (camUi.visionRecording && msg.state !== "recording") {
        const rem = camUi.visionRemaining != null ? ` · ${Math.ceil(camUi.visionRemaining)}s` : "";
        const why = formatReasonTag(camUi.visionReason) || "beeld";
        nextText = `recording · ${why}${rem}`;
        nextClass = "state-badge recording";
      } else if (msg.trigger_enabled === false) {
        nextText = "trigger uit";
        nextClass = "state-badge disabled";
      } else if (msg.state === "recording" && msg.remaining_seconds !== null && msg.remaining_seconds !== undefined) {
        const rem = Math.ceil(msg.remaining_seconds);
        const maxRem = msg.max_remaining_seconds != null ? Math.ceil(msg.max_remaining_seconds) : rem;
        const why = formatReasonTag(msg.trigger_reason);
        const whyPart = why ? ` · ${why}` : "";
        nextText =
          maxRem > rem
            ? `recording${whyPart} · ${rem}s (max ${maxRem}s)`
            : `recording${whyPart} · ${rem}s`;
        nextClass = `state-badge ${msg.state}`;
      } else if (msg.state === "cooldown" && msg.remaining_seconds != null) {
        nextText = `cooldown · ${Math.ceil(msg.remaining_seconds)}s`;
        nextClass = "state-badge cooldown";
      } else if (msg.state === "confirming" && msg.remaining_seconds != null) {
        nextText = `confirming · ${msg.remaining_seconds.toFixed(1)}s`;
        nextClass = "state-badge confirming";
      } else {
        nextText = msg.state;
        nextClass = `state-badge ${msg.state}`;
      }
      if (stateEl.textContent !== nextText) stateEl.textContent = nextText;
      if (stateEl.className !== nextClass) stateEl.className = nextClass;
    }
  };
}

async function loadCameraClipsTable(cameraId, container) {
  container.textContent = "Laden…";
  const res = await fetch(`/api/clips?camera_id=${encodeURIComponent(cameraId)}&limit=5`);
  if (!res.ok) {
    container.textContent = "Fout bij laden van opnames.";
    return;
  }
  const clips = await res.json();
  if (!clips.length) {
    container.innerHTML = `<div class="mini-clips-empty">Nog geen opnames voor deze camera.</div>`;
    return;
  }
  const rows = clips
    .map((c) => {
      const dt = new Date(c.started_at);
      const timeStr = dt.toLocaleString("nl-NL", {
        day: "2-digit",
        month: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
      const reason = formatReasonTag(c.trigger_reason) || "volume";
      const kind =
        c.trigger_reason === "person"
          ? "vision"
          : c.trigger_reason === "alarm" || c.trigger_reason === "impact"
            ? "alarm"
            : c.trigger_reason === "manual"
              ? "manual"
              : c.trigger_reason === "audio"
                ? "audio"
                : "ai";
      return `
        <tr>
          <td>${timeStr}</td>
          <td>${c.duration_seconds.toFixed(1)}s</td>
          <td><span class="clip-trigger-pill clip-trigger-${kind}">${reason}</span></td>
        </tr>
      `;
    })
    .join("");
  container.innerHTML = `
    <table class="mini-clips-table">
      <thead>
        <tr>
          <th>Tijdstip</th>
          <th>Duur</th>
          <th>Classificatie</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
    <div class="clips-drawer-footer">
      <a href="/recordings?camera_id=${encodeURIComponent(cameraId)}" class="mini-clips-link">Alle opnames bekijken →</a>
    </div>
  `;
}

async function loadStorageSummary() {
  try {
    const res = await fetch("/api/storage");
    if (!res.ok) return;
    const data = await res.json();
    if (storageChip) {
      const cap = data.max_recordings_gb > 0 ? `/${data.max_recordings_gb} GB` : " GB";
      storageChip.textContent = `${data.recordings_gb.toFixed(1)}${cap} · ${data.disk_free_gb.toFixed(0)} GB vrij`;
      storageChip.classList.remove("warn", "danger");
      const quotaRatio =
        data.max_recordings_gb > 0 ? data.recordings_gb / data.max_recordings_gb : 0;
      if (data.disk_used_pct >= 95 || quotaRatio >= 0.95) {
        storageChip.classList.add("danger");
      } else if (data.disk_used_pct >= 80 || quotaRatio >= 0.8) {
        storageChip.classList.add("warn");
      }
    }
    const counts = data.clips_per_camera || {};
    document.querySelectorAll(".btn-clips-toggle").forEach((btn) => {
      const camId = btn.id.replace("clips-toggle-", "");
      const count = counts[camId] || 0;
      btn.dataset.count = String(count);
      const open = btn.getAttribute("aria-expanded") === "true";
      const noun = count === 1 ? "opname" : "opnames";
      btn.textContent = open ? `${count} ${noun} ▴` : `${count} ${noun} ▾`;
    });
  } catch {
    // Ignore transient network errors during poll
  }
}

loadCameras().then(loadStorageSummary);
connectAudioWs();
setInterval(loadStorageSummary, 30000);
window.addEventListener("popstate", () => {
  collapseExpandedCard();
});
