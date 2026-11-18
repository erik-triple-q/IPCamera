"use strict";

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function modeLabel(mode, effective) {
  const effText = effective === "copy"
    ? "bron kopiëren (copy)"
    : "opschalen & resync (48 kHz AAC 128k)";
  if (mode === "auto" || !mode) {
    return `Auto → ${effText}`;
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
      const warningHtml = cam.audio_warning
        ? `<div class="setup-msg warn">${escapeHtml(cam.audio_warning)}</div>`
        : "";
      return `
        <article class="setup-item">
          <div class="setup-item-head">
            <div>
              <strong>${escapeHtml(cam.name)}</strong>
              <span class="muted">(${escapeHtml(cam.vendor)} ${escapeHtml(cam.model)})</span>
            </div>
            <span class="badge">${escapeHtml(cam.transcode_h264 ? "H.265 → H.264" : "H.264 native")}</span>
          </div>
          <div class="info-cam-meta">
            <div><span class="muted">Bron-audio:</span> <code>${escapeHtml(audioSrc)}</code></div>
            <div><span class="muted">Opname-modus:</span> <code>${escapeHtml(modeLabel(cam.audio_mode, cam.effective_audio_mode))}</code></div>
            ${cam.probe_detail ? `<div><span class="muted">Stream:</span> ${escapeHtml(cam.probe_detail)}</div>` : ""}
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
