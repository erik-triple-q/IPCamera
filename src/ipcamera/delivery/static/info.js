"use strict";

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
  const el = document.getElementById("info-proxy-cache");
  if (!el) return;
  if (!proxy) {
    el.innerHTML = `<p class="empty-note">Geen proxy-informatie beschikbaar.</p>`;
    return;
  }
  const active = proxy.active_clip_id;
  const queued = Number(proxy.queued_count || 0);
  const badgeText = active ? "Bezig" : queued > 0 ? "Wachtrij" : "Gereed";
  const statusText = active
    ? `Omzetten: ${active}${queued > 1 ? ` (+${queued - 1} in wachtrij)` : ""}`
    : queued > 0
      ? `${queued} opname(s) in achtergrond-wachtrij`
      : "Inactief (alle recente HEVC-opnames gecachet)";
  el.innerHTML = `
    <article class="info-cam-item">
      <div class="info-cam-head">
        <div class="info-cam-title-group">
          <strong class="info-cam-title">${Number(proxy.cached_count || 0)} / ${Number(proxy.max_cached_clips || 100)} opnames gecachet</strong>
        </div>
        <span class="state-badge active-cam">${escapeHtml(badgeText)}</span>
      </div>
      <div class="info-cam-meta">
        <div class="info-meta-kv"><span class="info-meta-k">Cache-grootte</span><code>${escapeHtml(formatBytes(proxy.cache_size_bytes))}</code></div>
        <div class="info-meta-kv"><span class="info-meta-k">Status</span><span class="mono">${escapeHtml(statusText)}</span></div>
        <div class="info-meta-kv"><span class="info-meta-k">Profiel</span><code>Kort ≤ 3m: max 1280px · Lang &gt; 3m: max 854px (nice +10)</code></div>
      </div>
    </article>
  `;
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
    renderProxyCache(data.proxy_cache);
    const cams = data.cameras || [];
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

document.addEventListener("DOMContentLoaded", loadInfo);
