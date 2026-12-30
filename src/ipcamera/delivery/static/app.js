const cameraGrid = document.getElementById("camera-grid");
const esc = (v) =>
  typeof window.escapeHtml === "function"
    ? window.escapeHtml(v)
    : String(v ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
const cameraCount = document.getElementById("camera-count");
const storageChip = document.getElementById("storage-chip");
const storageValue = document.getElementById("storage-value");
const storageMeterFill = document.getElementById("storage-meter-fill");
const multiPipBtn = document.getElementById("multi-pip-btn");
const multiPipLabel = document.getElementById("multi-pip-label");
const wsStatus = document.getElementById("ws-status");
const wsDot = document.getElementById("ws-dot");
const wsLabel = document.getElementById("ws-label");
const dashboardAlerts = document.getElementById("dashboard-alerts");
const latestEventSlot = document.getElementById("latest-event-slot");
const todayClipsChip = document.getElementById("today-clips-chip");
const toggleAllTriggersBtn = document.getElementById("toggle-all-triggers");

const streamHealthMap = new Map();
const serverHealthMap = new Map();
let lastStorageSummary = null;
let recentClips = [];

const isAppleWebKit = PlaybackCompat.isAppleWebKit(
  navigator.userAgent,
  navigator.platform,
  navigator.maxTouchPoints,
);
const isMobileClient = PlaybackCompat.isMobileDevice({
  ua: navigator.userAgent,
  platform: navigator.platform,
  maxTouchPoints: navigator.maxTouchPoints,
  userAgentDataMobile: navigator.userAgentData?.mobile === true,
  coarsePointer: window.matchMedia("(hover: none) and (pointer: coarse)").matches,
});
const cameraCompatState = new Map();

function getCompatState(cameraId) {
  let state = cameraCompatState.get(cameraId);
  if (!state) {
    state = { allowHevc: true, transport: "mse", consecutiveTimeouts: 0 };
    cameraCompatState.set(cameraId, state);
  }
  return state;
}

function resetCompatState(cameraId) {
  cameraCompatState.set(cameraId, { allowHevc: true, transport: "mse", consecutiveTimeouts: 0 });
}

const expandBackdrop = document.createElement("div");
expandBackdrop.className = "expand-backdrop hidden";
document.body.appendChild(expandBackdrop);

// --- Parallel Multi-Camera Picture-in-Picture Compositor ---
let orderedCameraIds = [];
const pipActiveIds = new Set();
let pipCanvas = null;
let pipCtx = null;
let pipSinkVideo = null;
let pipWorker = null;
let pipFallbackTimer = null;

function isSinkInPip() {
  if (!pipSinkVideo) return false;
  return (
    document.pictureInPictureElement === pipSinkVideo ||
    pipSinkVideo.webkitPresentationMode === "picture-in-picture"
  );
}

function canUseCompositePip() {
  if (isMobileClient) return false;
  const testCanvas = document.createElement("canvas");
  if (typeof testCanvas.captureStream !== "function") return false;
  const testVideo = document.createElement("video");
  const stdPip = "pictureInPictureEnabled" in document && document.pictureInPictureEnabled;
  const wkPip = typeof testVideo.webkitSetPresentationMode === "function";
  return Boolean(stdPip || wkPip);
}

const supportsCompositePip = canUseCompositePip();

function computePipLayout(count) {
  if (count <= 1) {
    return { width: 1280, height: 720, tiles: [{ x: 0, y: 0, w: 1280, h: 720 }] };
  }
  if (count === 2) {
    return {
      width: 1280,
      height: 360,
      tiles: [
        { x: 0, y: 0, w: 640, h: 360 },
        { x: 640, y: 0, w: 640, h: 360 },
      ],
    };
  }
  if (count === 3) {
    return {
      width: 1280,
      height: 720,
      tiles: [
        { x: 0, y: 0, w: 640, h: 360 },
        { x: 640, y: 0, w: 640, h: 360 },
        { x: 320, y: 360, w: 640, h: 360 },
      ],
    };
  }
  if (count === 4) {
    return {
      width: 1280,
      height: 720,
      tiles: [
        { x: 0, y: 0, w: 640, h: 360 },
        { x: 640, y: 0, w: 640, h: 360 },
        { x: 0, y: 360, w: 640, h: 360 },
        { x: 640, y: 360, w: 640, h: 360 },
      ],
    };
  }
  const cols = 3;
  const rows = Math.ceil(count / cols);
  const tileW = 426;
  const tileH = 240;
  const width = cols * tileW;
  const height = rows * tileH;
  const tiles = [];
  for (let i = 0; i < count; i++) {
    const r = Math.floor(i / cols);
    const itemsInRow = r === rows - 1 ? count - r * cols : cols;
    const rowOffset = Math.floor(((cols - itemsInRow) * tileW) / 2);
    const c = i % cols;
    tiles.push({ x: rowOffset + c * tileW, y: r * tileH, w: tileW, h: tileH });
  }
  return { width, height, tiles };
}

function drawPipComposite() {
  if (!pipCanvas || !pipCtx) return;
  const activeOrdered = orderedCameraIds.filter((id) => pipActiveIds.has(id));
  if (activeOrdered.length === 0) {
    pipCtx.fillStyle = "#07131f";
    pipCtx.fillRect(0, 0, pipCanvas.width, pipCanvas.height);
    return;
  }

  const layout = computePipLayout(activeOrdered.length);
  if (pipCanvas.width !== layout.width || pipCanvas.height !== layout.height) {
    pipCanvas.width = layout.width;
    pipCanvas.height = layout.height;
  }

  pipCtx.fillStyle = "#07131f";
  pipCtx.fillRect(0, 0, layout.width, layout.height);

  activeOrdered.forEach((camId, idx) => {
    const tile = layout.tiles[idx];
    const videoEl = document.getElementById(`video-${camId}`);
    const cam = cameraStateMap.get(camId);
    const title = cam ? cam.title || cam.name : camId;

    if (videoEl && videoEl.readyState >= 2 && videoEl.videoWidth > 0 && videoEl.videoHeight > 0) {
      const scale = Math.min(tile.w / videoEl.videoWidth, tile.h / videoEl.videoHeight);
      const dw = Math.round(videoEl.videoWidth * scale);
      const dh = Math.round(videoEl.videoHeight * scale);
      const dx = tile.x + Math.round((tile.w - dw) / 2);
      const dy = tile.y + Math.round((tile.h - dh) / 2);
      pipCtx.drawImage(videoEl, dx, dy, dw, dh);
    } else {
      pipCtx.fillStyle = "#94a3b8";
      pipCtx.font = "600 15px system-ui, -apple-system, sans-serif";
      pipCtx.textAlign = "center";
      pipCtx.textBaseline = "middle";
      pipCtx.fillText("Verbinden…", tile.x + tile.w / 2, tile.y + tile.h / 2);
    }

    if (activeOrdered.length > 1) {
      pipCtx.strokeStyle = "rgba(217, 226, 236, 0.22)";
      pipCtx.lineWidth = 1;
      pipCtx.strokeRect(tile.x + 0.5, tile.y + 0.5, tile.w - 1, tile.h - 1);
    }

    const isRec = videoEl?.dataset.recording === "true";
    const visTag = document.getElementById(`vision-${camId}`);
    const aiTag = document.getElementById(`ai-${camId}`);
    const detText =
      visTag && !visTag.classList.contains("hidden")
        ? visTag.textContent
        : aiTag && !aiTag.classList.contains("hidden")
          ? aiTag.textContent
          : "";
    const labelText = detText ? `${title} · ${detText}` : title;

    pipCtx.font = "600 14px system-ui, -apple-system, sans-serif";
    pipCtx.textAlign = "left";
    pipCtx.textBaseline = "middle";
    const textWidth = Math.min(tile.w - 44, Math.ceil(pipCtx.measureText(labelText).width));
    const pillW = textWidth + 30;
    const pillH = 26;
    const px = tile.x + 8;
    const py = tile.y + 8;

    pipCtx.fillStyle = "rgba(6, 51, 90, 0.82)";
    pipCtx.fillRect(px, py, pillW, pillH);

    pipCtx.fillStyle = isRec ? "#ef4444" : "#10b981";
    pipCtx.fillRect(px + 9, py + 9, 8, 8);

    pipCtx.fillStyle = "#ffffff";
    pipCtx.save();
    pipCtx.beginPath();
    pipCtx.rect(px + 22, py, pillW - 28, pillH);
    pipCtx.clip();
    pipCtx.fillText(labelText, px + 23, py + pillH / 2 + 0.5);
    pipCtx.restore();
  });
}

function startPipTicker() {
  if (pipWorker || pipFallbackTimer) return;
  try {
    pipWorker = new Worker("/static/pip-worker.js?v=1");
    pipWorker.onmessage = drawPipComposite;
  } catch {
    pipFallbackTimer = window.setInterval(drawPipComposite, 66);
  }
}

function stopPipTicker() {
  if (pipWorker) {
    try {
      pipWorker.postMessage("stop");
      pipWorker.terminate();
    } catch {
      // Ignore worker cleanup errors
    }
    pipWorker = null;
  }
  if (pipFallbackTimer) {
    clearInterval(pipFallbackTimer);
    pipFallbackTimer = null;
  }
}

function syncPipButtons() {
  const inPip = isSinkInPip() && pipActiveIds.size > 0;
  if (multiPipBtn && multiPipLabel) {
    multiPipBtn.classList.toggle("hidden", !supportsCompositePip || orderedCameraIds.length === 0);
    const allInPip = inPip && pipActiveIds.size === orderedCameraIds.length;
    multiPipBtn.classList.toggle("active", inPip);
    multiPipBtn.setAttribute("aria-pressed", String(inPip));
    if (allInPip) {
      multiPipLabel.textContent = `Sluit PiP (${pipActiveIds.size})`;
    } else if (inPip) {
      multiPipLabel.textContent = `PiP alle (${pipActiveIds.size}/${orderedCameraIds.length})`;
    } else {
      multiPipLabel.textContent = "PiP alle";
    }
  }
}

function handleCompositePipClosed() {
  stopPipTicker();
  pipActiveIds.clear();
  syncPipButtons();
}

function ensurePipCompositorReady() {
  if (!supportsCompositePip || pipSinkVideo) return;
  pipCanvas = document.createElement("canvas");
  pipCanvas.width = 1280;
  pipCanvas.height = 720;
  pipCtx = pipCanvas.getContext("2d", { alpha: false });
  pipCtx.fillStyle = "#07131f";
  pipCtx.fillRect(0, 0, 1280, 720);

  pipSinkVideo = document.createElement("video");
  pipSinkVideo.className = "multipip-video-sink";
  pipSinkVideo.muted = true;
  pipSinkVideo.autoplay = true;
  pipSinkVideo.playsInline = true;
  document.body.appendChild(pipSinkVideo);

  const stream = pipCanvas.captureStream(15);
  pipSinkVideo.srcObject = stream;
  pipSinkVideo.play().catch(() => {});

  pipSinkVideo.addEventListener("leavepictureinpicture", handleCompositePipClosed);
  pipSinkVideo.addEventListener("webkitpresentationmodechanged", () => {
    if (pipSinkVideo.webkitPresentationMode !== "picture-in-picture") {
      handleCompositePipClosed();
    } else {
      syncPipButtons();
    }
  });
}

async function enterCompositePip() {
  ensurePipCompositorReady();
  if (!pipSinkVideo) return;
  drawPipComposite();
  startPipTicker();
  if (pipSinkVideo.paused) {
    pipSinkVideo.play().catch(() => {});
  }
  if (!isSinkInPip()) {
    if ("pictureInPictureEnabled" in document && document.pictureInPictureEnabled) {
      await pipSinkVideo.requestPictureInPicture();
    } else if (typeof pipSinkVideo.webkitSetPresentationMode === "function") {
      pipSinkVideo.webkitSetPresentationMode("picture-in-picture");
    }
  }
  syncPipButtons();
}

async function exitCompositePip() {
  stopPipTicker();
  pipActiveIds.clear();
  try {
    if (document.pictureInPictureElement === pipSinkVideo) {
      await document.exitPictureInPicture();
    } else if (
      pipSinkVideo &&
      typeof pipSinkVideo.webkitSetPresentationMode === "function" &&
      pipSinkVideo.webkitPresentationMode === "picture-in-picture"
    ) {
      pipSinkVideo.webkitSetPresentationMode("inline");
    }
  } catch {
    // Ignore exit errors
  }
  syncPipButtons();
}

if (multiPipBtn) {
  multiPipBtn.addEventListener("click", async () => {
    if (!supportsCompositePip || orderedCameraIds.length === 0) return;
    if (isSinkInPip() && pipActiveIds.size === orderedCameraIds.length) {
      await exitCompositePip();
      return;
    }
    orderedCameraIds.forEach((id) => pipActiveIds.add(id));
    try {
      await enterCompositePip();
    } catch {
      handleCompositePipClosed();
    }
  });
}

// Grid tiles use the light sub stream; an expanded or fullscreen camera switches to main.
const streamTargets = new Map();

function qualityFor(cameraId) {
  return streamTargets.get(cameraId)?.quality || "main";
}

function syncQualityButton(cameraId) {
  const target = streamTargets.get(cameraId);
  const btn = document.getElementById(`quality-${cameraId}`);
  if (!target || !btn) return;
  const isHd = target.quality === "main";
  const resText =
    target.videoEl && target.videoEl.videoWidth > 0 && target.videoEl.videoHeight > 0
      ? ` · ${target.videoEl.videoWidth}×${target.videoEl.videoHeight}`
      : "";
  btn.textContent = isHd ? "HD" : "SD";
  btn.classList.toggle("is-hd", isHd);
  btn.setAttribute("aria-pressed", String(isHd));
  btn.title = isHd
    ? `Hoofdstream (HD${resText}) — klik voor SD`
    : `Substream (SD${resText}) — klik voor HD`;
}

// Size the tile to the stream's native aspect ratio (many cameras are 4:3),
// so a fixed 16:9 box doesn't pillarbox the picture with black bars. The
// "equal tiles" display preference opts out and keeps the CSS 16:9 default.
function syncVideoAspect(videoEl) {
  const wrap = videoEl.closest(".video-wrap");
  if (!wrap || videoEl.videoWidth <= 0 || videoEl.videoHeight <= 0) return;
  if (window.DisplayPreferences?.readEqualTiles()) {
    wrap.style.removeProperty("--video-aspect");
    return;
  }
  wrap.style.setProperty("--video-aspect", `${videoEl.videoWidth} / ${videoEl.videoHeight}`);
}

function updateLiveStatusBadge(cameraId, proto, videoEl, statusEl) {
  const hasRes = videoEl && videoEl.videoWidth > 0 && videoEl.videoHeight > 0;
  const resText = hasRes ? `${videoEl.videoWidth}×${videoEl.videoHeight}` : "";
  statusEl.textContent = hasRes ? `Live · ${resText}` : `Live (${proto})`;
  statusEl.title = hasRes ? `Live (${proto}) · ${resText}` : `Live (${proto})`;
  syncQualityButton(cameraId);
}

function setStreamQuality(cameraId, wantMain, { manual = false } = {}) {
  const target = streamTargets.get(cameraId);
  if (!target || !target.hasSub) return;
  const quality = wantMain ? "main" : "sub";
  if (manual) {
    target.manualQuality = quality;
  }
  if (target.quality === quality) {
    syncQualityButton(cameraId);
    return;
  }
  target.quality = quality;
  syncQualityButton(cameraId);
  startMseStream(cameraId, target.videoEl, target.statusEl);
}

function isShownLarge(cameraId) {
  const card = document.querySelector(`.camera-card[data-camera-id="${CSS.escape(cameraId)}"]`);
  const videoEl = document.getElementById(`video-${cameraId}`);
  const fsEl = document.fullscreenElement;
  return Boolean(
    card &&
      (card.classList.contains("expanded") ||
        (fsEl && card.contains(fsEl)) ||
        videoEl?.webkitDisplayingFullscreen),
  );
}

function syncStreamQualities() {
  for (const [cameraId, target] of streamTargets.entries()) {
    if (target.manualQuality) {
      syncQualityButton(cameraId);
      continue;
    }
    setStreamQuality(cameraId, isShownLarge(cameraId));
  }
}

function syncExpandButtons() {
  document.querySelectorAll(".camera-card").forEach((card) => {
    const expanded = card.classList.contains("expanded");
    const btn = card.querySelector(".vt-btn-expand");
    if (!btn) return;
    btn.classList.toggle("active", expanded);
    btn.setAttribute("aria-pressed", String(expanded));
    btn.setAttribute("aria-label", expanded ? "Vergroting sluiten" : "Vergroot weergave");
    btn.title = expanded ? "Vergroting sluiten (Esc)" : "Vergroot weergave";
  });
}

function collapseExpandedCard() {
  document.querySelectorAll(".camera-card.expanded").forEach((el) => el.classList.remove("expanded"));
  expandBackdrop.classList.add("hidden");
  syncExpandButtons();
  syncStreamQualities();
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 15000);
}

async function captureSnapshot(cameraId, videoEl, title) {
  if (!videoEl || videoEl.readyState < 2 || videoEl.videoWidth === 0 || videoEl.videoHeight === 0) {
    return false;
  }
  const canvas = document.createElement("canvas");
  canvas.width = videoEl.videoWidth;
  canvas.height = videoEl.videoHeight;
  const ctx = canvas.getContext("2d");
  if (!ctx) return false;
  ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height);

  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const slug =
    String(title || cameraId)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || cameraId;
  const filename = `${slug}-${stamp}.jpg`;

  if (typeof canvas.toBlob !== "function") {
    const link = document.createElement("a");
    link.href = canvas.toDataURL("image/jpeg", 0.92);
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    return true;
  }

  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
  if (!blob) return false;
  if (
    isMobileClient &&
    typeof navigator.canShare === "function" &&
    typeof navigator.share === "function"
  ) {
    const file = new File([blob], filename, { type: "image/jpeg" });
    if (navigator.canShare({ files: [file] })) {
      try {
        await navigator.share({ title: `${title || cameraId} snapshot`, files: [file] });
        return true;
      } catch (err) {
        if (err?.name === "AbortError") return false;
      }
    }
  }
  downloadBlob(blob, filename);
  return true;
}

document.addEventListener("fullscreenchange", syncStreamQualities);
document.addEventListener("webkitfullscreenchange", syncStreamQualities);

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

function triggerHaptic(ms = 12) {
  if (typeof navigator.vibrate === "function") {
    try {
      navigator.vibrate(ms);
    } catch {
      // Ignore if blocked by browser policy
    }
  }
}

let wakeLockSentinel = null;

async function acquireWakeLock() {
  if (document.hidden || !("wakeLock" in navigator) || wakeLockSentinel) return;
  try {
    wakeLockSentinel = await navigator.wakeLock.request("screen");
    wakeLockSentinel.addEventListener("release", () => {
      wakeLockSentinel = null;
    });
  } catch {
    wakeLockSentinel = null;
  }
}

function muteVideoElement(videoEl) {
  videoEl.defaultMuted = true;
  videoEl.muted = true;
}

// iOS Safari 17.1+ only offers ManagedMediaSource; desktop browsers keep classic MSE.
function mediaSourceImpl() {
  return window.MediaSource || window.ManagedMediaSource || null;
}

function supportedMseCodecs(allowHevc = true) {
  const MS = mediaSourceImpl();
  if (!MS) return [];
  const supported = MSE_CODECS.filter(
    (c) =>
      MS.isTypeSupported(`video/mp4; codecs="${c}"`) ||
      MS.isTypeSupported(`audio/mp4; codecs="${c}"`),
  );
  return PlaybackCompat.filterMseCodecs(supported, { allowHevc });
}

const STREAM_RETRY_DELAYS_MS = [3000, 5000, 8000];
// After this many failed attempts in a row we stop hammering an unreachable camera and fall back to
// one quiet probe per minute (plus immediate probes on "online"/tab focus or a manual retry).
const STREAM_MAX_ATTEMPTS = 3;
const STREAM_OFFLINE_PROBE_MS = 60000;
const STREAM_STARTUP_TIMEOUT_MS = 18000;
const STREAM_STALL_TIMEOUT_MS = 25000;
const activeStreams = new Map();

function nextRetryDelay(attempt) {
  const base = STREAM_RETRY_DELAYS_MS[Math.min(attempt, STREAM_RETRY_DELAYS_MS.length - 1)];
  return base + Math.floor(Math.random() * 500);
}

function isStreamProbe(cameraId, attempt) {
  return attempt >= STREAM_MAX_ATTEMPTS - 1 && streamHealthMap.get(cameraId) === "unreachable";
}

/** Marks the stream offline and schedules the next start; gives up fast retries after the cap. */
function scheduleStreamRestart(cameraId, statusEl, reason, nextAttempt, restart) {
  let timer = null;
  const unreachable = nextAttempt >= STREAM_MAX_ATTEMPTS;
  const restartNow = () => {
    clearTimeout(timer);
    restart(unreachable ? STREAM_MAX_ATTEMPTS - 1 : nextAttempt);
  };
  if (unreachable) {
    streamHealthMap.set(cameraId, "unreachable");
    statusEl.textContent = "Niet bereikbaar";
    statusEl.title = `Gestopt na ${STREAM_MAX_ATTEMPTS} pogingen; controleert elke minuut opnieuw`;
    timer = setTimeout(restartNow, STREAM_OFFLINE_PROBE_MS);
  } else {
    streamHealthMap.set(cameraId, "offline");
    statusEl.textContent = `Herverbinden ${nextAttempt + 1}/${STREAM_MAX_ATTEMPTS}…`;
    statusEl.title = reason;
    timer = setTimeout(restartNow, nextRetryDelay(nextAttempt));
  }
  activeStreams.set(cameraId, {
    stop: () => clearTimeout(timer),
    checkHealth: unreachable ? restartNow : () => {},
  });
  renderDashboardAlerts();
}

function startHlsStream(cameraId, videoEl, statusEl, attempt = 0) {
  const prev = activeStreams.get(cameraId);
  if (prev) prev.stop();

  let closed = false;
  let startupTimer = null;

  const stop = () => {
    closed = true;
    clearTimeout(startupTimer);
    videoEl.removeEventListener("playing", onPlaying);
    videoEl.removeEventListener("loadeddata", onPlaying);
    videoEl.removeEventListener("error", onError);
  };

  const scheduleRetry = (reason) => {
    if (closed) return;
    stop();
    scheduleStreamRestart(cameraId, statusEl, reason, attempt + 1, (next) =>
      startHlsStream(cameraId, videoEl, statusEl, next),
    );
  };

  const onPlaying = () => {
    clearTimeout(startupTimer);
    attempt = 0;
    streamHealthMap.set(cameraId, "live");
    const target = streamTargets.get(cameraId);
    if (target) target.proto = "HLS";
    updateLiveStatusBadge(cameraId, "HLS", videoEl, statusEl);
    renderDashboardAlerts();
  };

  const onError = () => scheduleRetry("Herverbinden");

  activeStreams.set(cameraId, {
    stop,
    checkHealth: () => {
      if (closed) return;
      if (videoEl.error || videoEl.ended) {
        scheduleRetry("Herverbinden");
      } else if (videoEl.paused) {
        videoEl.play().catch(() => scheduleRetry("Herverbinden"));
      }
    },
  });

  if (!isStreamProbe(cameraId, attempt)) {
    statusEl.textContent = "Verbinden (HLS)…";
  }
  muteVideoElement(videoEl);
  videoEl.addEventListener("playing", onPlaying);
  videoEl.addEventListener("loadeddata", onPlaying);
  videoEl.addEventListener("error", onError);
  videoEl.srcObject = null;
  videoEl.src = `/api/hls/stream.m3u8?src=${encodeURIComponent(cameraId)}&quality=${qualityFor(cameraId)}&_t=${Date.now()}`;
  videoEl.play().catch(() => {});

  startupTimer = setTimeout(() => {
    if (!closed && videoEl.readyState < 2 && videoEl.videoWidth === 0) {
      scheduleRetry("Geen beeld, opnieuw");
    }
  }, STREAM_STARTUP_TIMEOUT_MS);
}

function startFmp4Stream(cameraId, videoEl, statusEl, attempt = 0) {
  const prev = activeStreams.get(cameraId);
  if (prev) prev.stop();

  let closed = false;
  let startupTimer = null;

  const stop = () => {
    closed = true;
    clearTimeout(startupTimer);
    videoEl.removeEventListener("playing", onPlaying);
    videoEl.removeEventListener("loadeddata", onPlaying);
    videoEl.removeEventListener("error", onError);
  };

  const scheduleRetry = (reason) => {
    if (closed) return;
    stop();
    scheduleStreamRestart(cameraId, statusEl, reason, attempt + 1, (next) =>
      startFmp4Stream(cameraId, videoEl, statusEl, next),
    );
  };

  const onPlaying = () => {
    clearTimeout(startupTimer);
    attempt = 0;
    streamHealthMap.set(cameraId, "live");
    const target = streamTargets.get(cameraId);
    if (target) target.proto = "MP4";
    updateLiveStatusBadge(cameraId, "MP4", videoEl, statusEl);
    renderDashboardAlerts();
  };

  const onError = () => scheduleRetry("Herverbinden");

  activeStreams.set(cameraId, {
    stop,
    checkHealth: () => {
      if (closed) return;
      if (videoEl.error || videoEl.ended) {
        scheduleRetry("Herverbinden");
      } else if (videoEl.paused) {
        videoEl.play().catch(() => scheduleRetry("Herverbinden"));
      }
    },
  });

  if (!isStreamProbe(cameraId, attempt)) {
    statusEl.textContent = "Verbinden (MP4)…";
  }
  muteVideoElement(videoEl);
  videoEl.addEventListener("playing", onPlaying);
  videoEl.addEventListener("loadeddata", onPlaying);
  videoEl.addEventListener("error", onError);
  videoEl.srcObject = null;
  videoEl.src = `/api/stream/${encodeURIComponent(cameraId)}?quality=${qualityFor(cameraId)}&_t=${Date.now()}`;
  videoEl.play().catch(() => {});

  startupTimer = setTimeout(() => {
    if (!closed && videoEl.readyState < 2 && videoEl.videoWidth === 0) {
      scheduleRetry("Geen beeld, opnieuw");
    }
  }, STREAM_STARTUP_TIMEOUT_MS);
}

function startFallbackTransport(cameraId, videoEl, statusEl, nextState, attempt = 0) {
  cameraCompatState.set(cameraId, { ...nextState, consecutiveTimeouts: 0 });
  if (nextState.transport === "mse") {
    startMseStream(cameraId, videoEl, statusEl, attempt);
  } else if (nextState.transport === "hls") {
    startHlsStream(cameraId, videoEl, statusEl, attempt);
  } else {
    startFmp4Stream(cameraId, videoEl, statusEl, attempt);
  }
}

function startMseStream(cameraId, videoEl, statusEl, attempt = 0) {
  const compat = getCompatState(cameraId);
  if (compat.transport === "hls") {
    startHlsStream(cameraId, videoEl, statusEl, attempt);
    return;
  }
  if (compat.transport === "fmp4") {
    startFmp4Stream(cameraId, videoEl, statusEl, attempt);
    return;
  }

  const codecs = supportedMseCodecs(compat.allowHevc);
  const hasH264Mse = supportedMseCodecs(false).some((c) => c.startsWith("avc1."));
  if (codecs.length === 0) {
    const next = PlaybackCompat.nextLiveFallback({
      transport: "mse",
      allowHevc: compat.allowHevc,
      hasH264Mse,
      isAppleWebKit,
    });
    if (next) {
      startFallbackTransport(cameraId, videoEl, statusEl, next, attempt);
    } else {
      startFmp4Stream(cameraId, videoEl, statusEl, attempt);
    }
    return;
  }

  const prev = activeStreams.get(cameraId);
  if (prev) prev.stop();

  if (!isStreamProbe(cameraId, attempt)) {
    statusEl.textContent =
      attempt > 0 ? `Herverbinden ${attempt + 1}/${STREAM_MAX_ATTEMPTS}…` : "Verbinden (MSE)…";
  }
  muteVideoElement(videoEl);

  const MS = mediaSourceImpl();
  const ms = new MS();
  let objectUrl = null;
  if (MS === window.ManagedMediaSource) {
    // ManagedMediaSource must be attached via srcObject and without AirPlay fallback.
    videoEl.disableRemotePlayback = true;
    videoEl.removeAttribute("src");
    videoEl.srcObject = ms;
  } else {
    objectUrl = URL.createObjectURL(ms);
    videoEl.srcObject = null;
    videoEl.src = objectUrl;
  }

  let ws = null;
  let sb = null;
  let queue = [];
  let closed = false;
  let startupTimer = null;
  let stallInterval = null;
  let lastFrameTime = Date.now();
  let lastVideoTime = -1;
  let hasPlayed = false;

  const markLive = () => {
    if (closed) return;
    if (!hasPlayed) {
      hasPlayed = true;
      attempt = 0;
      compat.consecutiveTimeouts = 0;
      clearTimeout(startupTimer);
    }
    lastFrameTime = Date.now();
    streamHealthMap.set(cameraId, "live");
    const target = streamTargets.get(cameraId);
    if (target) target.proto = "MSE";
    updateLiveStatusBadge(cameraId, "MSE", videoEl, statusEl);
    renderDashboardAlerts();
  };

  const stop = () => {
    closed = true;
    clearTimeout(startupTimer);
    clearInterval(stallInterval);
    videoEl.removeEventListener("playing", markLive);
    videoEl.removeEventListener("loadeddata", markLive);
    videoEl.removeEventListener("canplay", markLive);
    videoEl.removeEventListener("error", onVideoError);
    if (ws && ws.readyState < WebSocket.CLOSING) {
      ws.onclose = null;
      ws.onerror = null;
      ws.close();
    }
    if (objectUrl) URL.revokeObjectURL(objectUrl);
  };

  const scheduleRetry = (reason) => {
    if (closed) return;
    stop();
    const nextAttempt = hasPlayed ? 0 : attempt + 1;
    scheduleStreamRestart(cameraId, statusEl, reason, nextAttempt, (next) =>
      startMseStream(cameraId, videoEl, statusEl, next),
    );
  };

  const onVideoError = () => {
    if (!videoEl.error) return;
    const decodeErrCode = window.MediaError?.MEDIA_ERR_DECODE ?? 3;
    if (videoEl.error.code === decodeErrCode) {
      const next = PlaybackCompat.nextLiveFallback({
        transport: "mse",
        allowHevc: compat.allowHevc,
        hasH264Mse,
        isAppleWebKit,
      });
      if (next) {
        stop();
        startFallbackTransport(cameraId, videoEl, statusEl, next, 0);
        return;
      }
    }
    scheduleRetry("Decoder fout, herverbinden");
  };

  videoEl.addEventListener("playing", markLive);
  videoEl.addEventListener("loadeddata", markLive);
  videoEl.addEventListener("canplay", markLive);
  videoEl.addEventListener("error", onVideoError);

  activeStreams.set(cameraId, {
    stop,
    checkHealth: () => {
      // A stream that is still starting is not broken: its MediaSource/WebSocket are simply not
      // open yet. Failed startups are handled by startupTimer; restarting here only adds delay.
      if (closed || !hasPlayed) return;
      if (
        videoEl.error ||
        ms.readyState !== "open" ||
        (ws && ws.readyState !== WebSocket.OPEN)
      ) {
        scheduleRetry("Herverbinden");
      } else if (videoEl.paused && videoEl.readyState >= 2) {
        videoEl.play().catch(() => {});
      }
    },
  });

  const flushQueue = () => {
    if (closed || !sb || sb.updating || queue.length === 0) return;
    if (ms.readyState === "closed" || videoEl.error) {
      scheduleRetry("Stream herstarten");
      return;
    }
    if (ms.readyState !== "open") return;
    const chunk = queue.shift();
    try {
      sb.appendBuffer(chunk);
    } catch {
      queue = [];
      if (ms.readyState === "closed" || videoEl.error) {
        scheduleRetry("Buffer fout, herverbinden");
      }
    }
  };

  startupTimer = setTimeout(() => {
    if (!closed && !hasPlayed && videoEl.readyState < 2 && videoEl.videoWidth === 0) {
      compat.consecutiveTimeouts += 1;
      if (compat.consecutiveTimeouts >= 2) {
        const next = PlaybackCompat.nextLiveFallback({
          transport: "mse",
          allowHevc: compat.allowHevc,
          hasH264Mse,
          isAppleWebKit,
        });
        if (next) {
          stop();
          startFallbackTransport(cameraId, videoEl, statusEl, next, 0);
          return;
        }
      }
      scheduleRetry("Geen beeld, opnieuw");
    }
  }, STREAM_STARTUP_TIMEOUT_MS);

  stallInterval = setInterval(() => {
    if (closed || document.hidden || !hasPlayed) return;
    const now = Date.now();
    if (videoEl.currentTime !== lastVideoTime && !videoEl.paused) {
      lastVideoTime = videoEl.currentTime;
      lastFrameTime = now;
    } else if (now - lastFrameTime > STREAM_STALL_TIMEOUT_MS) {
      scheduleRetry("Stream bevroren, herverbinden");
    }
  }, 5000);

  ms.addEventListener("sourceopen", () => {
    if (closed) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(
      `${proto}://${location.host}/ws/stream/${encodeURIComponent(cameraId)}?quality=${qualityFor(cameraId)}`,
    );
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      if (closed) return;
      ws.send(JSON.stringify({ type: "mse", value: codecs.join(",") }));
    };

    ws.onmessage = (event) => {
      if (closed) return;
      if (typeof event.data === "string") {
        let msg;
        try {
          msg = JSON.parse(event.data);
        } catch {
          return;
        }
        if (msg.type === "error") {
          scheduleRetry("Stream fout, herverbinden");
          return;
        }
        if (msg.type === "mse" && !sb && ms.readyState === "open") {
          try {
            sb = ms.addSourceBuffer(msg.value);
            sb.mode = "segments";
            sb.addEventListener("error", () => scheduleRetry("Buffer fout, herverbinden"));
            sb.addEventListener("updateend", () => {
              if (closed || !sb || sb.updating || ms.readyState !== "open") return;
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
              if (videoEl.readyState >= 2 || videoEl.videoWidth > 0) {
                markLive();
              }
              if (videoEl.paused && videoEl.readyState >= 2) {
                videoEl.play().catch(() => {});
              }
              flushQueue();
            });
            statusEl.textContent = "Bufferen…";
            videoEl.play().catch(() => {});
          } catch {
            const next = PlaybackCompat.nextLiveFallback({
              transport: "mse",
              allowHevc: compat.allowHevc,
              hasH264Mse,
              isAppleWebKit,
            });
            stop();
            if (next) {
              startFallbackTransport(cameraId, videoEl, statusEl, next, 0);
            } else {
              startFmp4Stream(cameraId, videoEl, statusEl, 0);
            }
          }
        }
        return;
      }

      lastFrameTime = Date.now();
      // Dropping fMP4 fragments corrupts decoding until the next keyframe (freeze/artefacts);
      // a long backlog means we cannot keep up, so start over from a fresh keyframe instead.
      if (queue.length > 60) {
        scheduleRetry("Achterstand, herverbinden");
        return;
      }
      queue.push(new Uint8Array(event.data));
      flushQueue();
    };

    ws.onclose = () => scheduleRetry("Herverbinden");
  });
}

function checkAllStreamsAndWakeLock() {
  if (document.hidden) return;
  acquireWakeLock();
  for (const stream of activeStreams.values()) {
    stream.checkHealth();
  }
  loadStorageSummary();
  loadRecentActivity();
}

document.addEventListener("visibilitychange", checkAllStreamsAndWakeLock);
window.addEventListener("pageshow", (e) => {
  if (e.persisted) {
    loadCameras();
  } else {
    checkAllStreamsAndWakeLock();
  }
});
window.addEventListener("online", checkAllStreamsAndWakeLock);
acquireWakeLock();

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

const cameraStateMap = new Map();
const audioThresholdPreview = AudioSensitivity.createPreviewHold();
const latestAmbientDbfs = new Map(); // camId -> measured room floor, for auto-threshold previews

/** Slider readout in loudness terms, e.g. "Gebalanceerd" or "Alleen harde geluiden". */
function formatSensitivity(pct) {
  const detail = AudioSensitivity.describeSensitivity(pct).match(/\((.+)\)/)?.[1] ?? "";
  return detail.charAt(0).toUpperCase() + detail.slice(1);
}

function formatAudioSummary(trig) {
  if (trig.mode === "off" || !trig.enabled) return "Geluid: Uit";
  const sensPart = trig.auto_threshold
    ? `Auto · ${AudioSensitivity.shortSensitivity(trig.sensitivity_pct ?? 60)}`
    : `${trig.threshold_dbfs} dBFS`;
  if (trig.mode === "volume") return `Geluid: ${sensPart}`;
  const classes = (trig.ai_classes || []).map((c) => AI_CLASS_LABELS[c] || c);
  const label = classes.length ? classes.join(", ") : "Alle";
  if (trig.mode === "ai_or_volume") {
    return `Geluid: ${label} · ${sensPart}`;
  }
  return `Geluid: ${label} (${trig.auto_threshold ? `Auto · ${AudioSensitivity.shortSensitivity(trig.sensitivity_pct ?? 60)}` : `≥ ${trig.ai_noise_floor_dbfs ?? -60} dBFS`})`;
}

function formatVisionSummary(vision) {
  if (!vision || !vision.enabled) return "Beeld: Uit";
  const classes = (vision.classes || []).map((c) => VISION_CLASS_LABELS[c] || c);
  return `Beeld: ${classes.length ? classes.join(", ") : "Persoon, Kat, Hond"}`;
}

const ONVIF_EVENT_LABELS = {
  motion: "Beweging",
  person: "Persoon",
  pet: "Dier",
  vehicle: "Voertuig",
};

function formatOnvifSummary(onvif) {
  if (!onvif || !onvif.enabled) return "ONVIF: Uit";
  const events = (onvif.events || []).map((e) => ONVIF_EVENT_LABELS[e] || e);
  return `ONVIF: ${events.length ? events.join(", ") : "Alle events"}`;
}

function syncCameraTriggerUi(cam) {
  cameraStateMap.set(cam.id, cam);
  const triggersOn = cam.triggers_enabled !== false;
  const audioActive = triggersOn && cam.audio_trigger.mode !== "off" && cam.audio_trigger.enabled;
  const visionActive = triggersOn && Boolean(cam.vision && cam.vision.enabled);
  const onvifActive = triggersOn && Boolean(cam.onvif && cam.onvif.enabled);

  const toggleBtn = document.getElementById(`tools-toggle-${cam.id}`);
  if (toggleBtn) {
    toggleBtn.classList.toggle("is-paused", !triggersOn);
  }

  const pausedNote = document.getElementById(`triggers-paused-note-${cam.id}`);
  if (pausedNote) {
    pausedNote.classList.toggle("hidden", triggersOn);
  }

  const summaryWrap = document.getElementById(`trigger-chips-${cam.id}`);
  if (summaryWrap) {
    summaryWrap.classList.toggle("hidden", !triggersOn);
  }

  const meterBar = document.getElementById(`meter-bar-${cam.id}`);
  if (meterBar) {
    meterBar.classList.toggle("hidden", !audioActive);
  }

  const threshDrawer = document.getElementById(`thresh-drawer-${cam.id}`);
  if (threshDrawer) {
    const canAdjust =
      audioActive &&
      (cam.audio_trigger.mode === "volume" || cam.audio_trigger.mode === "ai_or_volume");
    threshDrawer.classList.toggle("hidden", !canAdjust);
  }

  if (!audioActive) {
    const aiEl = document.getElementById(`ai-${cam.id}`);
    if (aiEl) aiEl.classList.add("hidden");
  }
  if (!visionActive) {
    const visEl = document.getElementById(`vision-${cam.id}`);
    if (visEl) visEl.classList.add("hidden");
  }
  if (!onvifActive) {
    const onvifEl = document.getElementById(`onvif-${cam.id}`);
    if (onvifEl) onvifEl.classList.add("hidden");
  }

  const audioIcon = document.getElementById(`detect-audio-${cam.id}`);
  if (audioIcon) {
    audioIcon.classList.toggle("active", audioActive);
    audioIcon.title = audioActive ? formatAudioSummary(cam.audio_trigger) : "Audiodetectie uit";
  }

  const visionIcon = document.getElementById(`detect-vision-${cam.id}`);
  if (visionIcon) {
    visionIcon.classList.toggle("active", visionActive);
    visionIcon.title = visionActive ? formatVisionSummary(cam.vision) : "Beelddetectie uit";
  }

  const onvifIcon = document.getElementById(`detect-onvif-${cam.id}`);
  if (onvifIcon) {
    onvifIcon.classList.toggle("active", onvifActive);
    onvifIcon.title = onvifActive ? formatOnvifSummary(cam.onvif) : "ONVIF-events uit";
  }

  const stateEl = document.getElementById(`state-${cam.id}`);
  const recBtn = document.getElementById(`rec-${cam.id}`);
  const isManual = recBtn && recBtn.classList.contains("active");
  if (stateEl && !isManual) {
    if (!triggersOn || (!audioActive && !visionActive && !onvifActive)) {
      stateEl.textContent = "triggers uit";
      stateEl.className = "state-badge disabled";
    } else if (stateEl.classList.contains("disabled")) {
      stateEl.textContent = "idle";
      stateEl.className = "state-badge idle";
    }
  }
  syncGlobalTriggersButton();
  renderDashboardAlerts();
}

function renderCameraCard(cam) {
  cameraStateMap.set(cam.id, cam);
  const card = document.createElement("article");
  card.className = "camera-card";
  card.dataset.cameraId = cam.id;

  const trig = cam.audio_trigger;
  const triggersOn = cam.triggers_enabled !== false;
  const audioActive = triggersOn && trig.mode !== "off" && trig.enabled;
  const visionActive = triggersOn && Boolean(cam.vision && cam.vision.enabled);
  const onvifActive = triggersOn && Boolean(cam.onvif && cam.onvif.enabled);
  const anyTriggerActive = audioActive || visionActive || onvifActive;
  const canAdjustThreshold =
    audioActive && (trig.mode === "volume" || trig.mode === "ai_or_volume");

  const activeThresh = trig.mode === "ai" ? (trig.ai_noise_floor_dbfs ?? -60) : trig.threshold_dbfs;
  const threshTitle =
    trig.mode === "ai"
      ? "Ruisvloer"
      : `${trig.mode === "ai_or_volume" ? "Vangnet" : "Drempel"}${trig.auto_threshold ? " (auto)" : ""}`;
  const audioSens = AudioSensitivity.sensitivityForTrigger(trig);
  const threshPct = dbfsToPercent(activeThresh);
  const noiseFloorMarker =
    trig.mode === "ai_or_volume"
      ? `<div class="meter-noise-floor" style="left: ${dbfsToPercent(trig.ai_noise_floor_dbfs ?? -60)}%" title="AI-ruisvloer: ${trig.ai_noise_floor_dbfs ?? -60} dBFS"></div>`
      : "";
  const badgeText = anyTriggerActive ? "idle" : "triggers uit";
  const badgeClass = anyTriggerActive ? "state-badge" : "state-badge disabled";
  const sliderLabel = trig.mode === "ai_or_volume" ? "Vangnet" : "Drempel";
  const settingsUrl = `/settings?camera_id=${encodeURIComponent(cam.id)}#triggers`;

  const displayTitle = cam.title || cam.name;

  const chevronSvg = `<svg class="drawer-chevron" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>`;

  card.innerHTML = `
    <div class="camera-header">
      <div class="camera-header-left">
        <h2 class="camera-title">${esc(displayTitle)}</h2>
        ${cameraDeviceTagHtml(cam)}
      </div>
      <div class="camera-header-right">
        <span class="detect-icons" aria-label="Actieve detecties">
          <span
            class="detect-icon${audioActive ? " active" : ""}"
            id="detect-audio-${esc(cam.id)}"
            title="${esc(audioActive ? formatAudioSummary(trig) : "Audiodetectie uit")}"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/>
              <path d="M19 10v2a7 7 0 0 1-14 0v-2"/>
              <line x1="12" y1="19" x2="12" y2="23"/>
            </svg>
          </span>
          <span
            class="detect-icon${visionActive ? " active" : ""}"
            id="detect-vision-${esc(cam.id)}"
            title="${esc(visionActive ? formatVisionSummary(cam.vision) : "Beelddetectie uit")}"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>
              <circle cx="12" cy="12" r="3"/>
            </svg>
          </span>
          <span
            class="detect-icon${onvifActive ? " active" : ""}"
            id="detect-onvif-${esc(cam.id)}"
            title="${esc(onvifActive ? formatOnvifSummary(cam.onvif) : "ONVIF-events uit")}"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="2"/>
              <path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48-.01a6 6 0 0 1 0-8.49"/>
            </svg>
          </span>
        </span>
        <label class="trigger-switch">
          <input type="checkbox" id="trig-switch-${esc(cam.id)}" ${triggersOn ? "checked" : ""} aria-label="Triggers voor ${esc(displayTitle)}" />
          <span class="trigger-switch-track" aria-hidden="true"></span>
          <span class="trigger-switch-label">Triggers</span>
        </label>
        <button
          class="btn-rec"
          type="button"
          id="rec-${esc(cam.id)}"
          aria-pressed="false"
        >
          <span class="rec-dot" aria-hidden="true"></span>
          <span class="rec-label">Rec</span>
        </button>
        <span class="${badgeClass}" id="state-${esc(cam.id)}">${esc(badgeText)}</span>
        <button
          class="btn-close-expand"
          type="button"
          id="close-expand-${cam.id}"
          aria-label="Vergroting sluiten"
          title="Sluiten (Esc)"
        >
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>
          </svg>
        </button>
      </div>
    </div>
    <div class="video-wrap" id="wrap-${cam.id}">
      <video id="video-${cam.id}" autoplay muted playsinline controls controlsList="nodownload noplaybackrate"${isMobileClient ? " disablepictureinpicture" : ""}></video>
      <div class="detection-overlay mono" id="det-strip-${cam.id}">
        <span class="ai-tag hidden" id="ai-${cam.id}"></span>
        <span class="ai-tag vision-tag hidden" id="vision-${cam.id}"></span>
        <span class="ai-tag onvif-tag hidden" id="onvif-${cam.id}"></span>
      </div>
      <div class="video-top-right">
        <div class="video-status mono" id="vstatus-${cam.id}">Verbinden…</div>
        <div class="video-toolbar" role="toolbar" aria-label="Speleracties voor ${esc(displayTitle)}">
          ${
            cam.has_sub_stream
              ? `<button class="vt-btn vt-btn-quality mono" type="button" id="quality-${cam.id}" aria-pressed="false" title="Substream (SD) — klik voor HD">SD</button>`
              : ""
          }
          <button class="vt-btn" type="button" id="snap-${cam.id}" aria-label="Snapshot opslaan" title="Snapshot opslaan">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2.5-3z"/>
              <circle cx="12" cy="13" r="3"/>
            </svg>
          </button>
          <button class="vt-btn" type="button" id="reload-${cam.id}" aria-label="Stream herverbinden" title="Stream herverbinden">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 12a9 9 0 1 1-2.64-6.36"/>
              <polyline points="21 3 21 9 15 9"/>
            </svg>
          </button>
          <button class="vt-btn vt-btn-expand" type="button" id="expand-${cam.id}" aria-pressed="false" aria-label="Vergroot weergave" title="Vergroot weergave">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="15 3 21 3 21 9"/>
              <polyline points="9 21 3 21 3 15"/>
              <line x1="21" y1="3" x2="14" y2="10"/>
              <line x1="3" y1="21" x2="10" y2="14"/>
            </svg>
          </button>
        </div>
      </div>
    </div>
    <div class="card-footer-bar">
      <button type="button" class="btn-tools-toggle${triggersOn ? "" : " is-paused"}" id="tools-toggle-${cam.id}" aria-expanded="false">
        <span class="tools-toggle-full">Triggers voor opname</span>
        <span class="tools-toggle-short">Triggers</span>
        ${chevronSvg}
      </button>
      <div class="footer-right-actions">
        <a href="/recordings?camera_id=${encodeURIComponent(cam.id)}" class="last-clip-meta mono hidden" id="last-clip-${cam.id}"></a>
        <button type="button" class="btn-clips-toggle mono" id="clips-toggle-${cam.id}" aria-expanded="false">
          <span class="clips-count-label">0 opnames</span>
          ${chevronSvg}
        </button>
        <a href="${settingsUrl}" class="btn-icon-settings" title="Trigger-instellingen" aria-label="Trigger-instellingen voor ${esc(cam.name)}">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <circle cx="12" cy="12" r="3"/>
            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>
          </svg>
        </a>
      </div>
    </div>
    <div class="tools-drawer hidden" id="tools-drawer-${cam.id}">
      <div class="triggers-paused-note${triggersOn ? " hidden" : ""}" id="triggers-paused-note-${cam.id}">
        <span>Triggers staan uit voor deze camera.</span>
        <a href="${settingsUrl}" class="mini-clips-link">Trigger-instellingen →</a>
      </div>
      <div class="trigger-summary-items mono${triggersOn ? "" : " hidden"}" id="trigger-chips-${cam.id}">
        <span class="summary-chip" id="audio-summary-${esc(cam.id)}">${esc(formatAudioSummary(trig))}</span>
        <span class="summary-chip">${esc(formatVisionSummary(cam.vision))}</span>
      </div>
      <div class="meter-bar${audioActive ? "" : " hidden"}" id="meter-bar-${cam.id}">
        <div class="meter-info mono">
          <span>Audio: <strong id="rms-${cam.id}">-90.0</strong> dBFS <span class="meter-room" id="room-${cam.id}"></span></span>
          <span>${threshTitle}: <strong id="thresh-label-${cam.id}">${activeThresh.toFixed(1)}</strong> dBFS</span>
        </div>
        <div class="meter-track">
          <div class="meter-fill" id="fill-${cam.id}"></div>
          ${noiseFloorMarker}
          <div class="meter-threshold" id="thresh-line-${cam.id}" style="left: ${threshPct}%"></div>
        </div>
      </div>
      <div class="threshold-drawer${canAdjustThreshold ? "" : " hidden"}" id="thresh-drawer-${cam.id}">
        <label class="threshold-label" for="thresh-range-${cam.id}">${sliderLabel}</label>
        <input
          id="thresh-range-${cam.id}"
          class="threshold-range"
          type="range"
          min="0"
          max="100"
          step="5"
          value="${AudioSensitivity.sensitivityToSlider(audioSens)}"
          aria-valuetext="${formatSensitivity(audioSens)}"
        />
        <span class="threshold-status" id="thresh-save-${cam.id}">${formatSensitivity(audioSens)}</span>
      </div>
    </div>
    <div class="clips-drawer hidden" id="clips-drawer-${cam.id}">
      <div class="clips-drawer-body mono" id="clips-body-${cam.id}">Laden…</div>
    </div>
  `;

  cameraGrid.appendChild(card);

  const trigSwitch = card.querySelector(`#trig-switch-${cam.id}`);
  if (trigSwitch) {
    trigSwitch.addEventListener("change", async () => {
      triggerHaptic(12);
      const nextEnabled = trigSwitch.checked;
      const current = cameraStateMap.get(cam.id) || cam;
      syncCameraTriggerUi({ ...current, triggers_enabled: nextEnabled });
      trigSwitch.disabled = true;
      try {
        const res = await fetch(`/api/cameras/${cam.id}/triggers`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ triggers_enabled: nextEnabled }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const updated = await res.json();
        syncCameraTriggerUi(updated);
      } catch {
        trigSwitch.checked = !nextEnabled;
        syncCameraTriggerUi(current);
      } finally {
        trigSwitch.disabled = false;
      }
    });
  }

  const toolsToggle = card.querySelector(`#tools-toggle-${cam.id}`);
  const toolsDrawer = card.querySelector(`#tools-drawer-${cam.id}`);
  if (toolsToggle && toolsDrawer) {
    toolsToggle.addEventListener("click", () => {
      const open = toolsDrawer.classList.toggle("hidden") === false;
      toolsToggle.setAttribute("aria-expanded", String(open));
    });
  }

  const clipsToggle = card.querySelector(`#clips-toggle-${cam.id}`);
  const clipsDrawer = card.querySelector(`#clips-drawer-${cam.id}`);
  const clipsBody = card.querySelector(`#clips-body-${cam.id}`);
  if (clipsToggle && clipsDrawer && clipsBody) {
    clipsToggle.addEventListener("click", async () => {
      const open = clipsDrawer.classList.toggle("hidden") === false;
      clipsToggle.setAttribute("aria-expanded", String(open));
      if (open) {
        await loadCameraClipsTable(cam.id, clipsBody);
      }
    });
  }

  const rangeInput = card.querySelector(`#thresh-range-${cam.id}`);
  const recBtn = card.querySelector(`#rec-${cam.id}`);
  recBtn.addEventListener("click", async () => {
    triggerHaptic(18);
    const isActive = recBtn.classList.contains("active");
    const action = isActive ? "stop" : "start";
    const recLabel = recBtn.querySelector(".rec-label");
    const stateEl = card.querySelector(`#state-${cam.id}`);
    recBtn.disabled = true;
    recBtn.dataset.pending = "true";
    recLabel.textContent = isActive ? "Stoppen…" : "Starten…";
    try {
      const res = await fetch(`/api/cameras/${cam.id}/record/${action}`, { method: "POST" });
      if (res.ok) {
        const nowActive = !isActive;
        recBtn.classList.toggle("active", nowActive);
        recBtn.setAttribute("aria-pressed", String(nowActive));
        recLabel.textContent = nowActive ? "Stop" : "Rec";
        if (stateEl) {
          if (nowActive) {
            stateEl.textContent = "rec · handmatig 00:00";
            stateEl.className = "state-badge recording";
          } else {
            const cur = cameraStateMap.get(cam.id);
            const trigOn = cur && cur.triggers_enabled !== false;
            stateEl.textContent = trigOn ? "idle" : "triggers uit";
            stateEl.className = trigOn ? "state-badge" : "state-badge disabled";
          }
        }
        const vid = card.querySelector(`#video-${cam.id}`);
        if (vid) {
          vid.dataset.recording = nowActive ? "true" : "false";
        }
      } else {
        recLabel.textContent = isActive ? "Stop" : "Rec";
      }
    } catch {
      recLabel.textContent = isActive ? "Stop" : "Rec";
    } finally {
      delete recBtn.dataset.pending;
      recBtn.disabled = false;
    }
  });
  const threshLine = card.querySelector(`#thresh-line-${cam.id}`);
  const threshLabel = card.querySelector(`#thresh-label-${cam.id}`);
  const threshSave = card.querySelector(`#thresh-save-${cam.id}`);

  if (rangeInput) {
    let savedResetTimer = null;
    const isAutoNow = () => Boolean(cameraStateMap.get(cam.id)?.audio_trigger.auto_threshold);
    const showSensitivity = (pct) => {
      const text = formatSensitivity(pct);
      threshSave.textContent = text;
      rangeInput.setAttribute("aria-valuetext", text);
    };

    rangeInput.addEventListener("input", () => {
      const pct = AudioSensitivity.sliderToSensitivity(rangeInput.value);
      const isAuto = isAutoNow();
      clearTimeout(savedResetTimer);
      showSensitivity(pct);
      threshSave.style.color = "";
      audioThresholdPreview.set(cam.id, isAuto, pct);
      const preview = AudioSensitivity.previewThresholdDbfs(
        isAuto,
        pct,
        latestAmbientDbfs.get(cam.id) ?? null,
      );
      if (preview != null) {
        threshLabel.textContent = preview.toFixed(1);
        threshLine.style.left = `${dbfsToPercent(preview)}%`;
      }
    });

    rangeInput.addEventListener("change", async () => {
      const pct = AudioSensitivity.sliderToSensitivity(rangeInput.value);
      const isAuto = isAutoNow();
      audioThresholdPreview.set(cam.id, isAuto, pct);
      threshSave.textContent = "Opslaan…";
      const res = await fetch(`/api/cameras/${cam.id}/trigger`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(AudioSensitivity.triggerPatchForSensitivity(isAuto, pct)),
      });
      if (res.ok) {
        const updated = await res.json();
        const current = cameraStateMap.get(cam.id);
        if (current && updated.audio_trigger) {
          cameraStateMap.set(cam.id, { ...current, audio_trigger: updated.audio_trigger });
          const chip = document.getElementById(`audio-summary-${cam.id}`);
          if (chip) chip.textContent = formatAudioSummary(updated.audio_trigger);
        }
        threshSave.textContent = "Opgeslagen";
        threshSave.style.color = "var(--ok)";
      } else {
        threshSave.textContent = "Fout bij opslaan";
        threshSave.style.color = "var(--danger)";
      }
      savedResetTimer = setTimeout(() => {
        showSensitivity(AudioSensitivity.sliderToSensitivity(rangeInput.value));
        threshSave.style.color = "";
      }, 2000);
    });
  }

  const videoEl = card.querySelector(`#video-${cam.id}`);
  const statusEl = card.querySelector(`#vstatus-${cam.id}`);
  const qualityBtn = card.querySelector(`#quality-${cam.id}`);
  const snapBtn = card.querySelector(`#snap-${cam.id}`);
  const reloadBtn = card.querySelector(`#reload-${cam.id}`);
  const expandBtn = card.querySelector(`#expand-${cam.id}`);

  muteVideoElement(videoEl);
  videoEl.addEventListener("volumechange", () => {
    if (videoEl.dataset.recording === "true" && !videoEl.muted) {
      videoEl.muted = true;
    }
  });

  if (isMobileClient) {
    videoEl.disablePictureInPicture = true;
  }

  if (qualityBtn) {
    qualityBtn.addEventListener("click", () => {
      triggerHaptic(10);
      const wantMain = qualityFor(cam.id) !== "main";
      setStreamQuality(cam.id, wantMain, { manual: true });
    });
  }

  if (snapBtn) {
    snapBtn.addEventListener("click", async () => {
      triggerHaptic(12);
      snapBtn.disabled = true;
      try {
        if (await captureSnapshot(cam.id, videoEl, displayTitle)) {
          snapBtn.classList.add("is-done");
          setTimeout(() => snapBtn.classList.remove("is-done"), 700);
        }
      } finally {
        snapBtn.disabled = false;
      }
    });
  }

  if (reloadBtn) {
    reloadBtn.addEventListener("click", () => {
      triggerHaptic(10);
      reloadBtn.classList.add("is-spinning");
      setTimeout(() => reloadBtn.classList.remove("is-spinning"), 550);
      resetCompatState(cam.id);
      startMseStream(cam.id, videoEl, statusEl, 0);
    });
  }

  const toggleExpandCard = () => {
    const willExpand = !card.classList.contains("expanded");
    collapseExpandedCard();
    if (willExpand) {
      card.classList.add("expanded");
      expandBackdrop.classList.remove("hidden");
      if (location.hash !== "#expanded") {
        history.pushState({ expanded: true }, "", "#expanded");
      }
      syncExpandButtons();
      syncStreamQualities();
    }
  };

  if (expandBtn) {
    expandBtn.addEventListener("click", toggleExpandCard);
  }

  card.querySelector(`#close-expand-${cam.id}`).addEventListener("click", collapseExpandedCard);

  videoEl.addEventListener("webkitbeginfullscreen", () => {
    if (!streamTargets.get(cam.id)?.manualQuality) {
      setStreamQuality(cam.id, true);
    }
  });
  videoEl.addEventListener("webkitendfullscreen", () => {
    if (!streamTargets.get(cam.id)?.manualQuality) {
      setStreamQuality(cam.id, isShownLarge(cam.id));
    }
    videoEl.play().catch(() => {});
  });

  const refreshVideoResolution = () => {
    syncVideoAspect(videoEl);
    const target = streamTargets.get(cam.id);
    if (streamHealthMap.get(cam.id) === "live") {
      updateLiveStatusBadge(cam.id, target?.proto || "MSE", videoEl, statusEl);
    } else {
      syncQualityButton(cam.id);
    }
  };
  videoEl.addEventListener("loadedmetadata", refreshVideoResolution);
  videoEl.addEventListener("resize", refreshVideoResolution);

  streamHealthMap.set(cam.id, "connecting");
  streamTargets.set(cam.id, {
    videoEl,
    statusEl,
    hasSub: Boolean(cam.has_sub_stream),
    quality: cam.has_sub_stream ? "sub" : "main",
    manualQuality: null,
    proto: "MSE",
  });
  syncQualityButton(cam.id);
  startMseStream(cam.id, videoEl, statusEl);
}

async function loadCameras() {
  const res = await fetch("/api/cameras");
  if (redirectToLoginIfUnauthorized(res)) return;
  if (!res.ok) return;
  const cameras = await res.json();
  orderedCameraIds = cameras.map((c) => c.id);
  for (const [cameraId, stream] of activeStreams) {
    if (!orderedCameraIds.includes(cameraId)) {
      stream.stop();
      activeStreams.delete(cameraId);
      streamTargets.delete(cameraId);
      streamHealthMap.delete(cameraId);
      serverHealthMap.delete(cameraId);
      cameraCompatState.delete(cameraId);
    }
  }
  cameras.forEach((cam) => {
    serverHealthMap.set(cam.id, {
      status: cam.health_status || "checking",
      offlineSince: cam.offline_since || null,
    });
  });
  cameraGrid.innerHTML = "";
  cameraGrid.classList.toggle("single-camera", cameras.length === 1);
  cameras.forEach(renderCameraCard);
  cameraCount.textContent = `${cameras.length} ${cameras.length === 1 ? "camera" : "camera's"}`;
  if (supportsCompositePip && cameras.length > 0) {
    ensurePipCompositorReady();
  }
  syncPipButtons();
  syncGlobalTriggersButton();
  renderDashboardAlerts();

  if (location.hash.startsWith("#camera=")) {
    const targetId = decodeURIComponent(location.hash.slice("#camera=".length));
    const targetCard = cameraGrid.querySelector(`.camera-card[data-camera-id="${CSS.escape(targetId)}"]`);
    if (targetCard) {
      collapseExpandedCard();
      targetCard.classList.add("expanded");
      expandBackdrop.classList.remove("hidden");
      syncExpandButtons();
      syncStreamQualities();
    }
  }
}

function syncDetectionIdle(cameraId) {
  const aiEl = document.getElementById(`ai-${cameraId}`);
  const visEl = document.getElementById(`vision-${cameraId}`);
  const onvifEl = document.getElementById(`onvif-${cameraId}`);
  const idleEl = document.getElementById(`det-idle-${cameraId}`);
  if (!idleEl) return;
  const hasAny =
    (aiEl && !aiEl.classList.contains("hidden")) ||
    (visEl && !visEl.classList.contains("hidden")) ||
    (onvifEl && !onvifEl.classList.contains("hidden"));
  idleEl.classList.toggle("hidden", Boolean(hasAny));
}

const TRIGGER_REASON_LABELS = {
  person: "persoon",
  cat: "kat",
  dog: "hond",
  pet: "dier",
  vehicle: "voertuig",
  motion: "beweging",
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

let wsOfflineTimer = null;
let wsReconnectDelayMs = 2000;
let authRedirecting = false;

function redirectToLoginIfUnauthorized(res) {
  if (res && res.status === 401 && !authRedirecting) {
    authRedirecting = true;
    location.replace("/login");
    return true;
  }
  return false;
}

function connectAudioWs() {
  if (authRedirecting) return;
  const uiThrottle = new Map();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/audio-levels`);
  let opened = false;
  const scheduleReconnect = () => {
    if (authRedirecting) return;
    const delay = wsReconnectDelayMs;
    wsReconnectDelayMs = Math.min(wsReconnectDelayMs * 2, 30000);
    setTimeout(connectAudioWs, delay);
  };
  ws.onopen = () => {
    opened = true;
    wsReconnectDelayMs = 2000;
    if (wsOfflineTimer) {
      clearTimeout(wsOfflineTimer);
      wsOfflineTimer = null;
    }
    wsDot?.classList.add("connected");
    wsStatus?.classList.remove("is-offline");
    if (wsLabel) wsLabel.textContent = "Verbonden";
  };
  ws.onclose = () => {
    if (authRedirecting) return;
    if (!wsOfflineTimer) {
      // Short reconnects should not flash the offline state.
      wsOfflineTimer = setTimeout(() => {
        wsDot?.classList.remove("connected");
        wsStatus?.classList.add("is-offline");
        if (wsLabel) wsLabel.textContent = "Offline · herverbinden…";
      }, 1500);
    }
    if (!opened) {
      fetch("/api/storage")
        .then((res) => {
          if (!redirectToLoginIfUnauthorized(res) && !authRedirecting) {
            scheduleReconnect();
          }
        })
        .catch(() => {
          if (!authRedirecting) scheduleReconnect();
        });
      return;
    }
    scheduleReconnect();
  };
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.type === "clips_changed") {
      loadStorageSummary();
      loadRecentActivity();
      if (msg.camera_id) {
        const toggle = document.getElementById(`clips-toggle-${msg.camera_id}`);
        const body = document.getElementById(`clips-body-${msg.camera_id}`);
        if (toggle && body && toggle.getAttribute("aria-expanded") === "true") {
          loadCameraClipsTable(msg.camera_id, body);
        }
      }
      return;
    }
    if (msg.type === "camera_health" && msg.camera_id) {
      serverHealthMap.set(msg.camera_id, {
        status: msg.status || "checking",
        offlineSince: msg.offline_since || null,
      });
      renderDashboardAlerts();
      return;
    }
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
        visionMaxRemaining: null,
        visionReason: null,
        onvifHoldUntil: 0,
        onvifRecording: false,
        onvifRemaining: null,
        onvifMaxRemaining: null,
        onvifReason: null,
        smoothedRms: msg.rms_dbfs ?? -90.0,
      };
      uiThrottle.set(msg.camera_id, camUi);
    }
    if (msg.type === "vision") {
      const cam = cameraStateMap.get(msg.camera_id);
      const visionAllowed = !cam || (cam.triggers_enabled !== false && cam.vision && cam.vision.enabled);
      camUi.visionRecording = visionAllowed && Boolean(msg.recording);
      camUi.visionRemaining = visionAllowed ? (msg.remaining_seconds ?? null) : null;
      camUi.visionMaxRemaining = visionAllowed ? (msg.max_remaining_seconds ?? null) : null;
      camUi.visionReason = visionAllowed ? (msg.trigger_reason || null) : null;
      const visEl = document.getElementById(`vision-${msg.camera_id}`);
      if (visEl) {
        const labels = { person: "Persoon", cat: "Kat", dog: "Hond" };
        if (visionAllowed && msg.label) {
          camUi.visionHoldUntil = nowMs + 2500;
          const pct = Math.round((msg.confidence || 0) * 100);
          const nextText = `Beeld: ${labels[msg.label] || msg.label} (${pct}%)`;
          if (visEl.textContent !== nextText) visEl.textContent = nextText;
          if (visEl.classList.contains("hidden")) visEl.classList.remove("hidden");
        } else if ((!visionAllowed || nowMs >= camUi.visionHoldUntil) && !visEl.classList.contains("hidden")) {
          visEl.classList.add("hidden");
        }
        syncDetectionIdle(msg.camera_id);
      }
      const stateEl = document.getElementById(`state-${msg.camera_id}`);
      if (stateEl && camUi.visionRecording) {
        const rem = camUi.visionRemaining != null ? Math.ceil(camUi.visionRemaining) : null;
        const maxRem = camUi.visionMaxRemaining != null ? Math.ceil(camUi.visionMaxRemaining) : rem;
        const remPart = rem != null ? ` · ${rem}s` : "";
        const why = formatReasonTag(camUi.visionReason) || "beeld";
        const nextText = `rec · ${why}${remPart}`;
        const nextTitle =
          rem != null && maxRem != null && maxRem > rem
            ? `Opname · ${why} · nog ${rem}s (max ${maxRem}s)`
            : nextText;
        if (stateEl.textContent !== nextText) stateEl.textContent = nextText;
        if (stateEl.className !== "state-badge recording") stateEl.className = "state-badge recording";
        if (stateEl.title !== nextTitle) stateEl.title = nextTitle;
      }
      return;
    }
    if (msg.type === "onvif") {
      const cam = cameraStateMap.get(msg.camera_id);
      const onvifAllowed = !cam || (cam.triggers_enabled !== false && cam.onvif && cam.onvif.enabled);
      camUi.onvifRecording = onvifAllowed && Boolean(msg.recording);
      camUi.onvifRemaining = onvifAllowed ? (msg.remaining_seconds ?? null) : null;
      camUi.onvifMaxRemaining = onvifAllowed ? (msg.max_remaining_seconds ?? null) : null;
      camUi.onvifReason = onvifAllowed ? (msg.trigger_reason || null) : null;
      const onvifEl = document.getElementById(`onvif-${msg.camera_id}`);
      if (onvifEl) {
        if (onvifAllowed && msg.event_type) {
          camUi.onvifHoldUntil = nowMs + 2500;
          const label = ONVIF_EVENT_LABELS[msg.event_type] || msg.event_type;
          const nextText = `Camera: ${label}`;
          if (onvifEl.textContent !== nextText) onvifEl.textContent = nextText;
          if (onvifEl.classList.contains("hidden")) onvifEl.classList.remove("hidden");
        } else if ((!onvifAllowed || nowMs >= camUi.onvifHoldUntil) && !onvifEl.classList.contains("hidden")) {
          onvifEl.classList.add("hidden");
        }
        syncDetectionIdle(msg.camera_id);
      }
      const videoEl = document.getElementById(`video-${msg.camera_id}`);
      if (videoEl && camUi.onvifRecording) {
        videoEl.dataset.recording = "true";
        if (!videoEl.muted) videoEl.muted = true;
      }
      const stateEl = document.getElementById(`state-${msg.camera_id}`);
      if (stateEl && camUi.onvifRecording) {
        const rem = camUi.onvifRemaining != null ? Math.ceil(camUi.onvifRemaining) : null;
        const maxRem = camUi.onvifMaxRemaining != null ? Math.ceil(camUi.onvifMaxRemaining) : rem;
        const remPart = rem != null ? ` · ${rem}s` : "";
        const why = formatReasonTag(camUi.onvifReason) || "beweging";
        const nextText = `rec · ${why}${remPart}`;
        const nextTitle =
          rem != null && maxRem != null && maxRem > rem
            ? `Opname · ${why} · nog ${rem}s (max ${maxRem}s)`
            : nextText;
        if (stateEl.textContent !== nextText) stateEl.textContent = nextText;
        if (stateEl.className !== "state-badge recording") stateEl.className = "state-badge recording";
        if (stateEl.title !== nextTitle) stateEl.title = nextTitle;
      }
      return;
    }
    camUi.smoothedRms = camUi.smoothedRms * 0.55 + msg.rms_dbfs * 0.45;
    if (msg.ambient_dbfs != null) latestAmbientDbfs.set(msg.camera_id, msg.ambient_dbfs);

    const rmsEl = document.getElementById(`rms-${msg.camera_id}`);
    const fillEl = document.getElementById(`fill-${msg.camera_id}`);
    const stateEl = document.getElementById(`state-${msg.camera_id}`);
    const videoEl = document.getElementById(`video-${msg.camera_id}`);
    const recBtn = document.getElementById(`rec-${msg.camera_id}`);
    const aiEl = document.getElementById(`ai-${msg.camera_id}`);
    const cam = cameraStateMap.get(msg.camera_id);
    if (rmsEl && nowMs - camUi.lastRmsAt >= 300) {
      camUi.lastRmsAt = nowMs;
      rmsEl.textContent = camUi.smoothedRms.toFixed(1);
      const roomEl = document.getElementById(`room-${msg.camera_id}`);
      if (roomEl) roomEl.textContent = `· ${AudioSensitivity.describeRoomLevel(camUi.smoothedRms)}`;
    }
    if (fillEl && nowMs - camUi.lastFillAt >= 120) {
      camUi.lastFillAt = nowMs;
      fillEl.style.width = `${dbfsToPercent(camUi.smoothedRms)}%`;
      const threshold = audioThresholdPreview.resolve(
        msg.camera_id,
        msg.threshold_dbfs,
        msg.ambient_dbfs ?? null,
      );
      if (threshold != null) {
        const threshLineEl = document.getElementById(`thresh-line-${msg.camera_id}`);
        const threshLblEl = document.getElementById(`thresh-label-${msg.camera_id}`);
        if (threshLineEl) threshLineEl.style.left = `${dbfsToPercent(threshold)}%`;
        if (threshLblEl) threshLblEl.textContent = Number(threshold).toFixed(1);
      }
    }
    if (aiEl) {
      const audioAllowed =
        msg.trigger_enabled !== false && (!cam || cam.triggers_enabled !== false);
      if (audioAllowed && msg.ai_label) {
        camUi.aiHoldUntil = nowMs + 2000;
        if (nowMs - camUi.lastAiAt >= 800 || aiEl.classList.contains("hidden")) {
          camUi.lastAiAt = nowMs;
          const pct = Math.round((msg.ai_confidence || 0) * 100);
          const nextText = `Geluid: ${msg.ai_label} (${pct}%)`;
          if (aiEl.textContent !== nextText) aiEl.textContent = nextText;
          if (aiEl.classList.contains("hidden")) aiEl.classList.remove("hidden");
        }
      } else if ((!audioAllowed || nowMs >= camUi.aiHoldUntil) && !aiEl.classList.contains("hidden")) {
        aiEl.classList.add("hidden");
      }
      syncDetectionIdle(msg.camera_id);
    }
    if (recBtn && !recBtn.dataset.pending && typeof msg.manual_recording === "boolean") {
      const wasActive = recBtn.classList.contains("active");
      if (wasActive !== msg.manual_recording) {
        recBtn.classList.toggle("active", msg.manual_recording);
        recBtn.setAttribute("aria-pressed", String(msg.manual_recording));
        recBtn.querySelector(".rec-label").textContent = msg.manual_recording ? "Stop" : "Rec";
      }
    }
    if (videoEl) {
      const isRec = msg.state === "recording" || camUi.visionRecording || camUi.onvifRecording;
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
      let nextTitle = "";
      if (msg.manual_recording) {
        const elapsed =
          msg.manual_elapsed_seconds != null ? ` ${formatMmSs(msg.manual_elapsed_seconds)}` : "";
        nextText = `rec · handmatig${elapsed}`;
        nextClass = "state-badge recording";
      } else if (camUi.visionRecording && msg.state !== "recording") {
        const rem = camUi.visionRemaining != null ? Math.ceil(camUi.visionRemaining) : null;
        const maxRem = camUi.visionMaxRemaining != null ? Math.ceil(camUi.visionMaxRemaining) : rem;
        const remPart = rem != null ? ` · ${rem}s` : "";
        const why = formatReasonTag(camUi.visionReason) || "beeld";
        nextText = `rec · ${why}${remPart}`;
        nextTitle =
          rem != null && maxRem != null && maxRem > rem
            ? `Opname · ${why} · nog ${rem}s (max ${maxRem}s)`
            : "";
        nextClass = "state-badge recording";
      } else if (camUi.onvifRecording && msg.state !== "recording") {
        const rem = camUi.onvifRemaining != null ? Math.ceil(camUi.onvifRemaining) : null;
        const maxRem = camUi.onvifMaxRemaining != null ? Math.ceil(camUi.onvifMaxRemaining) : rem;
        const remPart = rem != null ? ` · ${rem}s` : "";
        const why = formatReasonTag(camUi.onvifReason) || "beweging";
        nextText = `rec · ${why}${remPart}`;
        nextTitle =
          rem != null && maxRem != null && maxRem > rem
            ? `Opname · ${why} · nog ${rem}s (max ${maxRem}s)`
            : "";
        nextClass = "state-badge recording";
      } else if (
        msg.trigger_enabled === false &&
        (!cam ||
          cam.triggers_enabled === false ||
          ((!cam.vision || !cam.vision.enabled) && (!cam.onvif || !cam.onvif.enabled)))
      ) {
        nextText = "triggers uit";
        nextClass = "state-badge disabled";
      } else if (msg.state === "recording" && msg.remaining_seconds !== null && msg.remaining_seconds !== undefined) {
        const rem = Math.ceil(msg.remaining_seconds);
        const maxRem = msg.max_remaining_seconds != null ? Math.ceil(msg.max_remaining_seconds) : rem;
        const why = formatReasonTag(msg.trigger_reason);
        const whyPart = why ? ` · ${why}` : "";
        nextText = `rec${whyPart} · ${rem}s`;
        nextTitle = maxRem > rem ? `Opname${whyPart} · nog ${rem}s (max ${maxRem}s)` : "";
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
      const title = nextTitle || nextText;
      if (stateEl.title !== title) stateEl.title = title;
    }
  };
}

async function loadCameraClipsTable(cameraId, container) {
  container.textContent = "Laden…";
  const res = await fetch(`/api/clips?camera_id=${encodeURIComponent(cameraId)}`);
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
      const clipHref = `/recordings?camera_id=${encodeURIComponent(cameraId)}&clip_id=${encodeURIComponent(c.id)}`;
      return `
        <tr class="mini-clip-row" data-href="${esc(clipHref)}">
          <td><a href="${esc(clipHref)}" class="mini-clip-link">${esc(timeStr)}</a></td>
          <td>${esc(c.duration_seconds >= 60 ? `${Math.floor(Math.round(c.duration_seconds) / 60)}m ${String(Math.round(c.duration_seconds) % 60).padStart(2, "0")}s` : `${c.duration_seconds.toFixed(1)}s`)}</td>
          <td><span class="clip-trigger-pill clip-trigger-${esc(kind)}">${esc(reason)}</span></td>
        </tr>
      `;
    })
    .join("");
  container.innerHTML = `
    <div class="mini-clips-scroll">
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
    </div>
    <div class="clips-drawer-footer">
      <a href="/recordings?camera_id=${encodeURIComponent(cameraId)}" class="mini-clips-link">Alle opnames bekijken →</a>
    </div>
  `;
  container.querySelectorAll(".mini-clip-row").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("a")) return;
      location.href = row.dataset.href;
    });
  });
}

function formatRelativeTime(isoString) {
  const dt = new Date(isoString);
  const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
  if (diffSec < 60) return "zojuist";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m geleden`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}u geleden`;
  const days = Math.floor(hours / 24);
  if (days === 1) return "gisteren";
  return dt.toLocaleDateString("nl-NL", { day: "2-digit", month: "2-digit" });
}

function formatClipDuration(seconds) {
  if (seconds >= 60) {
    const mins = Math.floor(Math.round(seconds) / 60);
    const secs = String(Math.round(seconds) % 60).padStart(2, "0");
    return `${mins}m ${secs}s`;
  }
  return `${Math.max(1, Math.round(seconds))}s`;
}

function areAllTriggersPaused() {
  if (orderedCameraIds.length === 0) return false;
  return orderedCameraIds.every((id) => {
    const cam = cameraStateMap.get(id);
    return cam && cam.triggers_enabled === false;
  });
}

function syncGlobalTriggersButton() {
  if (!toggleAllTriggersBtn) return;
  if (orderedCameraIds.length === 0) {
    toggleAllTriggersBtn.classList.add("hidden");
    return;
  }
  toggleAllTriggersBtn.classList.remove("hidden");
  const allPaused = areAllTriggersPaused();
  toggleAllTriggersBtn.classList.toggle("is-paused", allPaused);
  toggleAllTriggersBtn.textContent = allPaused ? "Triggers hervatten" : "Triggers pauzeren";
}

async function setAllTriggersEnabled(nextEnabled) {
  if (orderedCameraIds.length === 0) return;
  triggerHaptic(14);
  if (toggleAllTriggersBtn) toggleAllTriggersBtn.disabled = true;
  try {
    await Promise.all(
      orderedCameraIds.map(async (id) => {
        const cam = cameraStateMap.get(id);
        if (!cam || (cam.triggers_enabled !== false) === nextEnabled) return;
        const sw = document.getElementById(`trig-switch-${id}`);
        if (sw) {
          sw.checked = nextEnabled;
          sw.disabled = true;
        }
        try {
          const res = await fetch(`/api/cameras/${encodeURIComponent(id)}/triggers`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ triggers_enabled: nextEnabled }),
          });
          if (res.ok) {
            const updated = await res.json();
            syncCameraTriggerUi(updated);
          } else if (sw) {
            sw.checked = !nextEnabled;
          }
        } catch {
          if (sw) sw.checked = !nextEnabled;
        } finally {
          if (sw) sw.disabled = false;
        }
      }),
    );
  } finally {
    if (toggleAllTriggersBtn) toggleAllTriggersBtn.disabled = false;
    syncGlobalTriggersButton();
    renderDashboardAlerts();
  }
}

if (toggleAllTriggersBtn) {
  toggleAllTriggersBtn.addEventListener("click", () => {
    setAllTriggersEnabled(areAllTriggersPaused());
  });
}

function renderDashboardAlerts() {
  if (!dashboardAlerts) return;
  const alerts = [];

  const offlineIds = orderedCameraIds.filter((id) => {
    const health = streamHealthMap.get(id);
    const server = serverHealthMap.get(id);
    return health === "offline" || health === "unreachable" || server?.status === "offline";
  });
  if (offlineIds.length > 0) {
    const allUnreachable = offlineIds.every((id) => {
      const health = streamHealthMap.get(id);
      const server = serverHealthMap.get(id);
      return health === "unreachable" || server?.status === "offline";
    });
    const names = offlineIds.map((id) => {
      const cam = cameraStateMap.get(id);
      return cam ? cam.title || cam.name : id;
    });
    let label;
    if (offlineIds.length === 1) {
      const onlyId = offlineIds[0];
      const server = serverHealthMap.get(onlyId);
      const sinceDt = server?.offlineSince ? new Date(server.offlineSince) : null;
      const sinceText =
        server?.status === "offline" && sinceDt && !Number.isNaN(sinceDt.getTime())
          ? ` (sinds ${sinceDt.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" })})`
          : allUnreachable
            ? " (controleert elke minuut)"
            : " (herverbinden…)";
      label = allUnreachable
        ? `${names[0]} niet bereikbaar${sinceText}`
        : `Stream verbroken: ${names[0]}${sinceText}`;
    } else {
      label = `${offlineIds.length} camera's offline: ${names.join(", ")}`;
    }
    alerts.push({
      severity: "danger",
      text: label,
      actionType: "reconnect-offline",
      actionLabel: allUnreachable ? "Opnieuw proberen" : "Herverbinden",
    });
  }

  if (lastStorageSummary) {
    const { recordings_gb, max_recordings_gb, disk_free_gb, disk_used_pct } = lastStorageSummary;
    const quotaRatio = max_recordings_gb > 0 ? recordings_gb / max_recordings_gb : 0;
    if (disk_used_pct >= 95 || quotaRatio >= 0.95) {
      const cap = max_recordings_gb > 0 ? ` / ${max_recordings_gb} GB` : " GB";
      alerts.push({
        severity: "danger",
        text: `Opslag kritiek vol: ${recordings_gb.toFixed(1)}${cap} gebruikt (${disk_free_gb.toFixed(0)} GB vrij)`,
        href: "/recordings",
        actionLabel: "Opnames beheren →",
      });
    } else if (disk_used_pct >= 85 || quotaRatio >= 0.85) {
      const cap = max_recordings_gb > 0 ? ` / ${max_recordings_gb} GB` : " GB";
      alerts.push({
        severity: "warn",
        text: `Opslag bijna vol: ${recordings_gb.toFixed(1)}${cap} gebruikt (${disk_free_gb.toFixed(0)} GB vrij)`,
        href: "/recordings",
        actionLabel: "Opnames bekijken →",
      });
    }
  }

  if (areAllTriggersPaused()) {
    alerts.push({
      severity: "info",
      text: "Alle opnametriggers staan uit — er wordt niets automatisch opgenomen.",
      actionType: "resume-triggers",
      actionLabel: "Triggers hervatten",
    });
  }

  if (alerts.length === 0) {
    dashboardAlerts.classList.add("hidden");
    dashboardAlerts.innerHTML = "";
    return;
  }

  dashboardAlerts.classList.remove("hidden");
  dashboardAlerts.innerHTML = alerts
    .map((a) => {
      const actionHtml = a.href
        ? `<a class="alert-action" href="${esc(a.href)}">${esc(a.actionLabel)}</a>`
        : `<button class="alert-action" type="button" data-alert-action="${esc(a.actionType)}">${esc(a.actionLabel)}</button>`;
      return `
        <div class="alert-banner alert-${esc(a.severity)}" role="status">
          <span class="alert-dot" aria-hidden="true"></span>
          <span class="alert-text">${esc(a.text)}</span>
          ${actionHtml}
        </div>
      `;
    })
    .join("");

  dashboardAlerts.querySelectorAll("[data-alert-action]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const action = btn.dataset.alertAction;
      if (action === "resume-triggers") {
        setAllTriggersEnabled(true);
      } else if (action === "reconnect-offline") {
        offlineIds.forEach((id) => {
          const target = streamTargets.get(id);
          if (target) startMseStream(id, target.videoEl, target.statusEl, 0);
        });
      }
    });
  });
}

function renderRecentActivity() {
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  let todayCount = 0;
  const latestByCam = new Map();

  for (const clip of recentClips) {
    const ts = new Date(clip.started_at).getTime();
    if (ts >= startOfToday) todayCount += 1;
    if (!latestByCam.has(clip.camera_id)) {
      latestByCam.set(clip.camera_id, clip);
    }
  }

  if (todayClipsChip) {
    todayClipsChip.textContent = `Vandaag: ${todayCount}`;
  }

  if (latestEventSlot) {
    if (recentClips.length === 0) {
      latestEventSlot.textContent = "Nog geen opnames geregistreerd";
    } else {
      const latest = recentClips[0];
      const cam = cameraStateMap.get(latest.camera_id);
      const camLabel = cam ? cam.title || cam.name : latest.camera_id;
      const dt = new Date(latest.started_at);
      const timeStr = dt.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
      const reason = formatReasonTag(latest.trigger_reason) || "volume";
      const dur = formatClipDuration(latest.duration_seconds);
      const href = `/recordings?camera_id=${encodeURIComponent(latest.camera_id)}&clip_id=${encodeURIComponent(latest.id)}`;
      latestEventSlot.innerHTML = `<span class="activity-label">Laatste opname:</span> <a class="latest-event-link" href="${esc(href)}">${esc(timeStr)} · ${esc(camLabel)} · ${esc(reason)} (${esc(dur)}) →</a>`;
    }
  }

  orderedCameraIds.forEach((camId) => {
    const el = document.getElementById(`last-clip-${camId}`);
    if (!el) return;
    const clip = latestByCam.get(camId);
    if (!clip) {
      el.classList.add("hidden");
      return;
    }
    const reason = formatReasonTag(clip.trigger_reason) || "volume";
    const rel = formatRelativeTime(clip.started_at);
    el.textContent = `${rel} · ${reason}`;
    el.href = `/recordings?camera_id=${encodeURIComponent(camId)}&clip_id=${encodeURIComponent(clip.id)}`;
    el.title = `Laatste opname: ${new Date(clip.started_at).toLocaleString("nl-NL")} (${reason})`;
    el.classList.remove("hidden");
  });
}

async function loadRecentActivity() {
  try {
    const res = await fetch("/api/clips?limit=100");
    if (redirectToLoginIfUnauthorized(res)) return;
    if (!res.ok) return;
    recentClips = await res.json();
    renderRecentActivity();
  } catch {
    // Ignore transient network errors
  }
}

async function loadStorageSummary() {
  try {
    const res = await fetch("/api/storage");
    if (redirectToLoginIfUnauthorized(res)) return;
    if (!res.ok) return;
    const data = await res.json();
    lastStorageSummary = data;
    if (storageChip) {
      const cap = data.max_recordings_gb > 0 ? `/${data.max_recordings_gb} GB` : " GB";
      const summary = `${data.recordings_gb.toFixed(1)}${cap} · ${data.disk_free_gb.toFixed(0)} GB vrij`;
      if (storageValue) storageValue.textContent = `${data.recordings_gb.toFixed(1)}${cap}`;
      storageChip.title = `Opnames ${summary}`;
      storageChip.setAttribute("aria-label", `Opslag: ${summary}`);
      storageChip.classList.remove("warn", "danger");
      const quotaRatio =
        data.max_recordings_gb > 0 ? data.recordings_gb / data.max_recordings_gb : 0;
      // The meter shows whichever limit is closest: the quota or the disk itself.
      const fillRatio = Math.min(1, Math.max(quotaRatio, data.disk_used_pct / 100));
      if (storageMeterFill) storageMeterFill.style.width = `${(fillRatio * 100).toFixed(1)}%`;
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
      const noun = count === 1 ? "opname" : "opnames";
      const labelEl = btn.querySelector(".clips-count-label");
      if (labelEl) {
        labelEl.textContent = `${count} ${noun}`;
      } else {
        btn.textContent = `${count} ${noun}`;
      }
    });
    renderDashboardAlerts();
  } catch {
    // Ignore transient network errors during poll
  }
}

loadCameras().then(() => {
  loadStorageSummary();
  loadRecentActivity();
});
connectAudioWs();
setInterval(() => {
  if (document.hidden) return;
  loadStorageSummary();
  loadRecentActivity();
}, 30000);
window.addEventListener("popstate", () => {
  collapseExpandedCard();
});
