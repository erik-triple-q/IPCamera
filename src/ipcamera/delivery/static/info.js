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
    return `Standaard → ${effText}`;
  }
  return effText;
}

async function loadInfo() {
  const container = document.getElementById("info-cameras");
  try {
    const res = await fetch("/api/info");
    if (!res.ok) {
      container.innerHTML = `<p class="empty-note">Kon systeeminformatie niet laden (${res.status}).</p>`;
      return;
    }
    const data = await res.json();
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
            <span class="state-badge active-cam">${escapeHtml(codecLabel)}</span>
          </div>
          <div class="info-cam-meta">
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
