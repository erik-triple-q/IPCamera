"use strict";

let proxyPollTimer = null;
let latestProxyState = null;
let cameraNameById = {};

function formatDurationSeconds(seconds) {
  const s = Math.round(Number(seconds || 0));
  if (!Number.isFinite(s) || s <= 0) return "";
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  if (mins >= 60) {
    const hrs = Math.floor(mins / 60);
    return `${hrs}u ${mins % 60}m`;
  }
  return mins > 0 ? `${mins}m ${rem}s` : `${rem}s`;
}

function proxyPhaseLabel(proxy) {
  const phase = proxy.backfill_phase || "idle";
  if (phase === "waiting") return "Wachten na opstarten…";
  if (phase === "probing") return "Controleren op codec…";
  if (phase === "transcoding") return "Omzetten naar H.264…";
  if (proxy.active_clip_id) return "Omzetten naar H.264…";
  if (proxy.backfill_running) return "Controleren en voorbereiden…";
  return "Afgerond";
}

function renderProxyDialog(proxy) {
  const bodyEl = document.getElementById("proxy-dialog-body");
  const badgeEl = document.getElementById("proxy-dialog-badge");
  if (!bodyEl || !proxy) return;

  const active = proxy.active_clip_id;
  const backfillRunning = Boolean(proxy.backfill_running);
  const isBusy = Boolean(active) || backfillRunning || Number(proxy.queued_count || 0) > 0;
  const missing = Number(proxy.missing_count || 0);
  const hevcEligible = Number(proxy.hevc_eligible_count || 0);
  const hevcCached = Number(proxy.hevc_cached_count || 0);
  const pct = hevcEligible > 0 ? Math.min(100, Math.round((hevcCached / hevcEligible) * 100)) : 0;
  const checked = Number(proxy.checked_count || 0);
  const totalToCheck = Number(proxy.total_to_check || 0);
  const completedInRun = Number(proxy.completed_in_run || 0);
  const recentFiles = Array.isArray(proxy.recent_files) ? proxy.recent_files : [];
  const currentFile = proxy.current_file || proxy.current_clip_id || active || null;
  const camLabel = proxy.current_camera_id
    ? cameraNameById[proxy.current_camera_id] || proxy.current_camera_id
    : null;
  const durLabel = formatDurationSeconds(proxy.current_duration_seconds);

  if (badgeEl) {
    if (isBusy) {
      badgeEl.textContent = "Bezig";
      badgeEl.className = "state-badge confirming";
    } else if (missing > 0) {
      badgeEl.textContent = "Onvolledig";
      badgeEl.className = "state-badge confirming";
    } else {
      badgeEl.textContent = "Gereed";
      badgeEl.className = "state-badge active-cam";
    }
  }

  const fileParts = [camLabel, durLabel].filter(Boolean);
  const currentFileHtml = currentFile
    ? `<div class="info-meta-kv"><span class="info-meta-k">Bestand</span><code>${escapeHtml(currentFile)}</code></div>${
        fileParts.length
          ? `<div class="info-meta-kv"><span class="info-meta-k">Details</span><span class="mono">${escapeHtml(fileParts.join(" · "))}</span></div>`
          : ""
      }`
    : `<div class="info-meta-kv"><span class="info-meta-k">Bestand</span><span class="mono">Geen actief bestand</span></div>`;

  const scannedHtml =
    totalToCheck > 0
      ? `<div class="info-meta-kv"><span class="info-meta-k">Gecontroleerd</span><code>${escapeHtml(String(checked))} / ${escapeHtml(String(totalToCheck))} opnames</code></div>`
      : "";

  const recentHtml = recentFiles.length
    ? `<div class="proxy-dialog-recent">
        <span class="info-meta-k">Recent afgerond</span>
        <ul class="proxy-recent-list">
          ${recentFiles.map((name) => `<li><code>${escapeHtml(name)}</code></li>`).join("")}
        </ul>
      </div>`
    : "";

  bodyEl.innerHTML = `
    <div class="info-cam-meta">
      <div class="info-meta-kv"><span class="info-meta-k">Fase</span><span class="mono">${escapeHtml(proxyPhaseLabel(proxy))}</span></div>
      ${currentFileHtml}
      ${scannedHtml}
      <div class="info-meta-kv"><span class="info-meta-k">Deze sessie</span><code>${escapeHtml(String(completedInRun))} aangemaakt</code></div>
      <div class="info-meta-kv"><span class="info-meta-k">Cache-grootte</span><code>${escapeHtml(formatBytes(proxy.cache_size_bytes))}</code></div>
    </div>
    ${
      hevcEligible > 0
        ? `<div class="proxy-dialog-progress">
            <div class="proxy-dialog-progress-meta">
              <span>${escapeHtml(`${hevcCached} / ${hevcEligible} HEVC-opnames gecachet`)}</span>
              <span class="mono">${escapeHtml(`${pct}%`)}</span>
            </div>
            <div class="meter-track"><div class="meter-fill" style="width: ${pct}%"></div></div>
          </div>`
        : ""
    }
    ${recentHtml}
  `;
}

function openProxyDialog() {
  const dialog = document.getElementById("proxy-progress-dialog");
  if (!dialog) return;
  if (latestProxyState) renderProxyDialog(latestProxyState);
  if (!dialog.open && typeof dialog.showModal === "function") {
    dialog.showModal();
  }
}

function initProxyDialog() {
  const dialog = document.getElementById("proxy-progress-dialog");
  if (!dialog) return;
  const close = () => {
    if (dialog.open) dialog.close();
  };
  document.getElementById("proxy-dialog-close-x")?.addEventListener("click", close);
  document.getElementById("proxy-dialog-close-btn")?.addEventListener("click", close);
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog) close();
  });
}

function stopProxyPolling() {
  if (proxyPollTimer !== null) {
    window.clearTimeout(proxyPollTimer);
    proxyPollTimer = null;
  }
}

function shouldRetryProxyPoll() {
  const dialog = document.getElementById("proxy-progress-dialog");
  if (dialog && dialog.open) return true;
  if (!latestProxyState) return false;
  return (
    Boolean(latestProxyState.active_clip_id) ||
    Boolean(latestProxyState.backfill_running) ||
    Number(latestProxyState.queued_count || 0) > 0
  );
}

async function refreshProxyCache() {
  proxyPollTimer = null;
  try {
    const res = await fetch("/api/info");
    if (!res.ok) {
      if (shouldRetryProxyPoll()) {
        proxyPollTimer = window.setTimeout(refreshProxyCache, 5000);
      }
      return;
    }
    const data = await res.json();
    renderProxyCache(data.proxy_cache);
  } catch {
    if (shouldRetryProxyPoll()) {
      proxyPollTimer = window.setTimeout(refreshProxyCache, 5000);
    }
  }
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function modeLabel(mode, effective, aacProfile) {
  let effText;
  if (effective === "off") {
    effText = "geen geluid (uit)";
  } else if (effective === "copy") {
    effText = "bron kopiëren (copy)";
  } else {
    effText = aacProfile || "AAC 16 kHz mono 64k";
  }
  if (mode === "auto" || !mode) {
    return `Automatisch → ${effText}`;
  }
  return effText;
}

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n >= 1024 * 1024 * 1024) return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

function formatOfflineSince(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  return dt.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
}

function healthBadgeHtml(cam) {
  if (cam.health_status === "online") {
    return `<span class="state-badge active-cam">Online</span>`;
  }
  if (cam.health_status === "offline") {
    return `<span class="state-badge offline-cam">Offline</span>`;
  }
  return `<span class="state-badge confirming">Controleren…</span>`;
}

function renderProxyCache(proxy) {
  stopProxyPolling();
  latestProxyState = proxy;
  const el = document.getElementById("info-proxy-cache");
  if (!el) return;
  if (!proxy) {
    el.innerHTML = `<p class="empty-note">Geen proxy-informatie beschikbaar.</p>`;
    return;
  }
  const active = proxy.active_clip_id;
  const currentFile = proxy.current_file || null;
  const queued = Number(proxy.queued_count || 0);
  const hevcEligible = Number(proxy.hevc_eligible_count || 0);
  const hevcCached = Number(proxy.hevc_cached_count || 0);
  const cachedCount = Number(proxy.cached_count || 0);
  const missing = Number(proxy.missing_count || 0);
  const unknown = Number(proxy.unknown_codec_count || 0);
  const maxClips = Number(proxy.max_cached_clips || 100);
  const autoWarm = proxy.auto_warm_enabled !== false;
  const backfillRunning = Boolean(proxy.backfill_running);
  const isBusy = Boolean(active) || backfillRunning || queued > 0;

  const titleText = hevcEligible > 0
    ? `${hevcCached} / ${hevcEligible} HEVC-opnames gecachet`
    : cachedCount > 0
      ? `${cachedCount} / ${maxClips} opnames gecachet`
      : "0 HEVC-opnames gecachet";

  let badgeText = "Gereed";
  let badgeClass = "active-cam";
  if (isBusy) {
    badgeText = "Bezig";
    badgeClass = "confirming";
  } else if (missing > 0) {
    badgeText = "Onvolledig";
    badgeClass = "confirming";
  }

  let statusText;
  if (active) {
    const label = currentFile || active;
    statusText = `Omzetten: ${label}${queued > 1 ? ` (+${queued - 1} in wachtrij)` : ""}`;
  } else if (backfillRunning) {
    statusText = currentFile
      ? `${proxyPhaseLabel(proxy)} ${currentFile}`
      : proxyPhaseLabel(proxy);
  } else if (queued > 0) {
    statusText = `${queued} opname(s) in achtergrond-wachtrij`;
  } else if (missing > 0) {
    statusText = `${missing} recente HEVC-opname(s) nog zonder proxy`;
  } else if (unknown > 0) {
    statusText = `${unknown} opname(s) nog niet op codec gecontroleerd`;
  } else if (!autoWarm) {
    statusText = "Automatisch vooraf omzetten staat uit";
  } else {
    statusText = "Inactief (alle recente HEVC-opnames gecachet)";
  }

  const missingParts = [];
  if (missing > 0) missingParts.push(`${missing} opname(s)`);
  if (unknown > 0) missingParts.push(`${unknown} nog te controleren`);
  const missingText = missingParts.length ? missingParts.join(" · ") : "Geen";
  const autoWarmText = autoWarm
    ? "Aan (nieuwe & recente HEVC-opnames)"
    : "Uit (Instellingen → Opslag)";
  const btnBusy = Boolean(backfillRunning || active);
  const btnDisabled = !btnBusy && missing === 0 && unknown === 0;
  const btnLabel = btnBusy
    ? "Bezig met aanmaken…"
    : "Ontbrekende proxies aanmaken";

  el.innerHTML = `
    <article class="info-cam-item">
      <div class="info-cam-head">
        <div class="info-cam-title-group">
          <strong class="info-cam-title">${escapeHtml(titleText)}</strong>
        </div>
        <span class="state-badge ${escapeHtml(badgeClass)}">${escapeHtml(badgeText)}</span>
      </div>
      <div class="info-cam-meta">
        <div class="info-meta-kv"><span class="info-meta-k">Auto-warm</span><span class="mono">${escapeHtml(autoWarmText)}</span></div>
        <div class="info-meta-kv"><span class="info-meta-k">Ontbrekend</span><code>${escapeHtml(missingText)}</code></div>
        <div class="info-meta-kv"><span class="info-meta-k">Cache-grootte</span><code>${escapeHtml(formatBytes(proxy.cache_size_bytes))} (max ${escapeHtml(String(maxClips))} HEVC-opnames)</code></div>
        <div class="info-meta-kv"><span class="info-meta-k">Status</span><span class="mono">${escapeHtml(statusText)}</span></div>
        <div class="info-meta-kv"><span class="info-meta-k">Profiel</span><code>Kort ≤ 3m: max 1280px · Lang &gt; 3m: max 854px (nice +10)</code></div>
      </div>
      <div class="form-actions">
        <button type="button" id="proxy-backfill-btn" class="btn-secondary"${btnDisabled ? " disabled" : ""}${btnBusy ? ' aria-busy="true"' : ""}>${escapeHtml(btnLabel)}</button>
      </div>
      <div id="proxy-backfill-msg" class="setup-msg hidden" role="status" aria-live="polite"></div>
    </article>
  `;

  const dialog = document.getElementById("proxy-progress-dialog");
  if (dialog && dialog.open) {
    renderProxyDialog(proxy);
  }

  if (isBusy) {
    proxyPollTimer = window.setTimeout(refreshProxyCache, 2500);
  }

  const backfillBtn = document.getElementById("proxy-backfill-btn");
  if (backfillBtn) {
    backfillBtn.addEventListener("click", async () => {
      if (btnBusy) {
        openProxyDialog();
        return;
      }
      backfillBtn.disabled = true;
      const msgEl = document.getElementById("proxy-backfill-msg");
      try {
        const res = await fetch("/api/proxy-cache/backfill", { method: "POST" });
        if (!res.ok) {
          throw new Error(`Starten mislukt (${res.status})`);
        }
        const data = await res.json();
        renderProxyCache(data.proxy_cache);
        openProxyDialog();
      } catch (err) {
        backfillBtn.disabled = false;
        if (msgEl) {
          msgEl.textContent = `Fout: ${err.message}`;
          msgEl.classList.remove("hidden");
          msgEl.classList.add("warn");
        }
      }
    });
  }
}

async function loadInfo() {
  const container = document.getElementById("info-cameras");
  try {
    const res = await fetch("/api/info");
    if (!res.ok) {
      container.innerHTML = `<p class="empty-note">Kon systeeminformatie niet laden (${res.status}).</p>`;
      renderProxyCache(null);
      return;
    }
    const data = await res.json();
    const cams = data.cameras || [];
    cameraNameById = {};
    cams.forEach((cam) => {
      cameraNameById[cam.id] = cameraDisplayTitle(cam);
    });
    renderProxyCache(data.proxy_cache);
    if (!cams.length) {
      container.innerHTML = `<p class="empty-note">Geen actieve camera's gevonden.</p>`;
      return;
    }

    container.innerHTML = cams.map((cam) => {
      const audioSrc = cam.audio_codec
        ? `${cam.audio_codec}${cam.audio_sample_rate ? ` (${cam.audio_sample_rate} Hz)` : ""}`
        : "Nog niet doorgemeten (klik Test bij Instellingen)";
      const warnings = [cam.audio_warning, cam.keyframe_warning].filter(Boolean);
      const warningHtml = warnings
        .map((w) => `<div class="setup-msg warn">${escapeHtml(w)}</div>`)
        .join("");
      const codecLabel = cam.video_codec
        ? cam.video_codec === "hevc"
          ? "H.265 (HEVC)"
          : cam.video_codec.toUpperCase()
        : "Codec onbekend";
      const videoParts = [
        cam.resolution,
        cam.fps ? `${cam.fps} fps` : null,
        cam.keyframe_interval_seconds ? `keyframe elke ${cam.keyframe_interval_seconds}s` : null,
        cam.has_sub_stream ? "sub-stream voor overzicht" : "geen sub-stream",
      ].filter(Boolean);
      return `
        <article class="info-cam-item">
          <div class="info-cam-head">
            <div class="info-cam-title-group">
              <strong class="info-cam-title">${escapeHtml(cameraDisplayTitle(cam))}</strong>
              ${cameraDeviceTagHtml(cam)}
            </div>
            <div class="info-cam-badges">
              ${healthBadgeHtml(cam)}
              <span class="state-badge active-cam">${escapeHtml(codecLabel)}</span>
            </div>
          </div>
          <div class="info-cam-meta">
            ${cam.health_status === "offline" && formatOfflineSince(cam.offline_since) ? `<div class="info-meta-kv"><span class="info-meta-k">Status</span><span class="mono">Onbereikbaar sinds ${escapeHtml(formatOfflineSince(cam.offline_since))}</span></div>` : ""}
            ${videoParts.length ? `<div class="info-meta-kv"><span class="info-meta-k">Video</span><code>${escapeHtml(videoParts.join(" · "))}</code></div>` : ""}
            <div class="info-meta-kv"><span class="info-meta-k">Bron-audio</span><code>${escapeHtml(audioSrc)}</code></div>
            <div class="info-meta-kv"><span class="info-meta-k">Opname-modus</span><code>${escapeHtml(modeLabel(cam.audio_mode, cam.effective_audio_mode, data.audio_resample_profile))}</code></div>
            ${cam.probe_detail ? `<div class="info-meta-kv"><span class="info-meta-k">Stream</span><span class="mono">${escapeHtml(cam.probe_detail)}</span></div>` : ""}
          </div>
          ${warningHtml}
        </article>
      `;
    }).join("");
  } catch (err) {
    container.innerHTML = `<p class="empty-note">Fout bij laden: ${escapeHtml(err.message)}</p>`;
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initProxyDialog();
  loadInfo();
});
window.addEventListener("pagehide", stopProxyPolling);
