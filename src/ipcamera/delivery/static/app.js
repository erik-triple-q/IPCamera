const cameraGrid = document.getElementById("camera-grid");
const cameraCount = document.getElementById("camera-count");
const storageChip = document.getElementById("storage-chip");
const multiPipBtn = document.getElementById("multi-pip-btn");
const multiPipLabel = document.getElementById("multi-pip-label");
const wsStatus = document.getElementById("ws-status");
const wsDot = document.getElementById("ws-dot");
const wsLabel = document.getElementById("ws-label");

const isMobileClient =
  navigator.userAgentData?.mobile === true ||
  /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent || "") ||
  (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1) ||
  window.matchMedia("(hover: none) and (pointer: coarse)").matches;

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
    const blob = new Blob(
      ["const id = setInterval(() => postMessage(0), 66); onmessage = () => clearInterval(id);"],
      { type: "application/javascript" },
    );
    const url = URL.createObjectURL(blob);
    pipWorker = new Worker(url);
    URL.revokeObjectURL(url);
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
  orderedCameraIds.forEach((camId) => {
    const btn = document.getElementById(`pip-${camId}`);
    if (!btn) return;
    const active = inPip && pipActiveIds.has(camId);
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
    btn.textContent = active ? "PiP aan" : "PiP";
  });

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

async function toggleCameraInPip(cameraId) {
  if (!supportsCompositePip) return;
  const currentlyOpen = isSinkInPip();
  if (currentlyOpen && pipActiveIds.has(cameraId)) {
    if (pipActiveIds.size <= 1) {
      await exitCompositePip();
      return;
    }
    pipActiveIds.delete(cameraId);
    drawPipComposite();
    syncPipButtons();
    return;
  }
  if (!currentlyOpen) {
    pipActiveIds.clear();
  }
  pipActiveIds.add(cameraId);
  try {
    await enterCompositePip();
  } catch {
    handleCompositePipClosed();
  }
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

function setStreamQuality(cameraId, wantMain) {
  const target = streamTargets.get(cameraId);
  if (!target || !target.hasSub) return;
  const quality = wantMain ? "main" : "sub";
  if (target.quality === quality) return;
  target.quality = quality;
  startMseStream(cameraId, target.videoEl, target.statusEl);
}

function isShownLarge(cameraId) {
  const card = document.querySelector(`.camera-card[data-camera-id="${CSS.escape(cameraId)}"]`);
  const fsEl = document.fullscreenElement;
  return Boolean(
    card && (card.classList.contains("expanded") || (fsEl && card.contains(fsEl))),
  );
}

function syncStreamQualities() {
  for (const cameraId of streamTargets.keys()) {
    setStreamQuality(cameraId, isShownLarge(cameraId));
  }
}

function collapseExpandedCard() {
  document.querySelectorAll(".camera-card.expanded").forEach((el) => el.classList.remove("expanded"));
  expandBackdrop.classList.add("hidden");
  syncStreamQualities();
}

document.addEventListener("fullscreenchange", syncStreamQualities);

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

function supportedMseCodecs() {
  const MS = mediaSourceImpl();
  if (!MS) return [];
  return MSE_CODECS.filter(
    (c) =>
      MS.isTypeSupported(`video/mp4; codecs="${c}"`) ||
      MS.isTypeSupported(`audio/mp4; codecs="${c}"`),
  );
}

const STREAM_RETRY_DELAYS_MS = [3000, 5000, 8000, 12000, 20000];
const STREAM_STARTUP_TIMEOUT_MS = 18000;
const STREAM_STALL_TIMEOUT_MS = 25000;
const activeStreams = new Map();

function nextRetryDelay(attempt) {
  const base = STREAM_RETRY_DELAYS_MS[Math.min(attempt, STREAM_RETRY_DELAYS_MS.length - 1)];
  return base + Math.floor(Math.random() * 500);
}

function startHlsStream(cameraId, videoEl, statusEl, attempt = 0) {
  const prev = activeStreams.get(cameraId);
  if (prev) prev.stop();

  let closed = false;
  let retryTimer = null;
  let startupTimer = null;

  const stop = () => {
    closed = true;
    clearTimeout(retryTimer);
    clearTimeout(startupTimer);
    videoEl.removeEventListener("playing", onPlaying);
    videoEl.removeEventListener("loadeddata", onPlaying);
    videoEl.removeEventListener("error", onError);
  };

  const scheduleRetry = (reason) => {
    if (closed) return;
    stop();
    const delay = nextRetryDelay(attempt);
    statusEl.textContent = `${reason} (${attempt + 1})…`;
    retryTimer = setTimeout(() => {
      startHlsStream(cameraId, videoEl, statusEl, attempt + 1);
    }, delay);
  };

  const onPlaying = () => {
    clearTimeout(startupTimer);
    attempt = 0;
    statusEl.textContent = "Live (HLS)";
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

  statusEl.textContent = attempt > 0 ? `Verbinden (HLS, poging ${attempt + 1})…` : "Verbinden (HLS)…";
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

function startMseStream(cameraId, videoEl, statusEl, attempt = 0) {
  const codecs = supportedMseCodecs();
  if (codecs.length === 0) {
    startHlsStream(cameraId, videoEl, statusEl, attempt);
    return;
  }

  const prev = activeStreams.get(cameraId);
  if (prev) prev.stop();

  statusEl.textContent = attempt > 0 ? `Herverbinden (poging ${attempt + 1})…` : "Verbinden (MSE)…";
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
  let retryTimer = null;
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
      clearTimeout(startupTimer);
    }
    lastFrameTime = Date.now();
    statusEl.textContent = "Live (MSE)";
  };

  const stop = () => {
    closed = true;
    clearTimeout(retryTimer);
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
    const delay = nextRetryDelay(nextAttempt);
    statusEl.textContent = `${reason}${nextAttempt > 0 ? ` (poging ${nextAttempt})` : ""}…`;
    retryTimer = setTimeout(() => {
      startMseStream(cameraId, videoEl, statusEl, nextAttempt);
    }, delay);
  };

  const onVideoError = () => {
    if (videoEl.error) {
      scheduleRetry("Decoder fout, herverbinden");
    }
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
            stop();
            startHlsStream(cameraId, videoEl, statusEl, 0);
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

function formatAudioSummary(trig) {
  if (trig.mode === "off" || !trig.enabled) return "Geluid: Uit";
  const sensPart = trig.auto_threshold
    ? `Auto (${trig.sensitivity_pct ?? 60}%)`
    : `${trig.threshold_dbfs} dBFS`;
  if (trig.mode === "volume") return `Geluid: ${sensPart}`;
  const classes = (trig.ai_classes || []).map((c) => AI_CLASS_LABELS[c] || c);
  const label = classes.length ? classes.join(", ") : "Alle";
  if (trig.mode === "ai_or_volume") {
    return `Geluid: ${label} · ${sensPart}`;
  }
  return `Geluid: ${label} (${trig.auto_threshold ? `Auto ${trig.sensitivity_pct ?? 60}%` : `≥ ${trig.ai_noise_floor_dbfs ?? -60} dBFS`})`;
}

function formatVisionSummary(vision) {
  if (!vision || !vision.enabled) return "Beeld: Uit";
  const classes = (vision.classes || []).map((c) => VISION_CLASS_LABELS[c] || c);
  return `Beeld: ${classes.length ? classes.join(", ") : "Persoon, Kat, Hond"}`;
}

function syncCameraTriggerUi(cam) {
  cameraStateMap.set(cam.id, cam);
  const triggersOn = cam.triggers_enabled !== false;
  const audioActive = triggersOn && cam.audio_trigger.mode !== "off" && cam.audio_trigger.enabled;
  const visionActive = triggersOn && Boolean(cam.vision && cam.vision.enabled);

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

  const stateEl = document.getElementById(`state-${cam.id}`);
  const recBtn = document.getElementById(`rec-${cam.id}`);
  const isManual = recBtn && recBtn.classList.contains("active");
  if (stateEl && !isManual) {
    if (!triggersOn || (!audioActive && !visionActive)) {
      stateEl.textContent = "triggers uit";
      stateEl.className = "state-badge disabled";
    } else if (stateEl.classList.contains("disabled")) {
      stateEl.textContent = "idle";
      stateEl.className = "state-badge idle";
    }
  }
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
  const anyTriggerActive = audioActive || visionActive;
  const canAdjustThreshold =
    audioActive && (trig.mode === "volume" || trig.mode === "ai_or_volume");

  const activeThresh = trig.mode === "ai" ? (trig.ai_noise_floor_dbfs ?? -60) : trig.threshold_dbfs;
  const threshTitle =
    trig.mode === "ai" ? "Ruisvloer" : trig.mode === "ai_or_volume" ? "Vangnet" : "Drempel";
  const threshPct = dbfsToPercent(activeThresh);
  const noiseFloorMarker =
    trig.mode === "ai_or_volume"
      ? `<div class="meter-noise-floor" style="left: ${dbfsToPercent(trig.ai_noise_floor_dbfs ?? -60)}%" title="AI-ruisvloer: ${trig.ai_noise_floor_dbfs ?? -60} dBFS"></div>`
      : "";
  const badgeText = anyTriggerActive ? "idle" : "triggers uit";
  const badgeClass = anyTriggerActive ? "state-badge" : "state-badge disabled";
  const sliderLabel = trig.mode === "ai_or_volume" ? "Vangnet (dBFS)" : "Drempelwaarde (dBFS)";
  const settingsUrl = `/settings?camera_id=${encodeURIComponent(cam.id)}#triggers`;

  const displayTitle = cam.title || cam.name;

  const chevronSvg = `<svg class="drawer-chevron" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>`;

  card.innerHTML = `
    <div class="camera-header">
      <div class="camera-header-left">
        <h2 class="camera-title">${displayTitle}</h2>
        ${cameraDeviceTagHtml(cam)}
      </div>
      <div class="camera-header-right">
        <label class="trigger-switch">
          <input type="checkbox" id="trig-switch-${cam.id}" ${triggersOn ? "checked" : ""} aria-label="Triggers voor ${displayTitle}" />
          <span class="trigger-switch-track" aria-hidden="true"></span>
          <span class="trigger-switch-label">Triggers</span>
        </label>
        <button
          class="btn-rec"
          type="button"
          id="rec-${cam.id}"
          aria-pressed="false"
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
        >
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>
          </svg>
        </button>
      </div>
    </div>
    <div class="video-wrap" id="wrap-${cam.id}">
      <video id="video-${cam.id}" autoplay muted playsinline${isMobileClient ? " disablepictureinpicture" : ""}></video>
      <div class="detection-overlay mono" id="det-strip-${cam.id}">
        <span class="ai-tag hidden" id="ai-${cam.id}"></span>
        <span class="ai-tag vision-tag hidden" id="vision-${cam.id}"></span>
      </div>
      <div class="video-controls-bar">
        <button class="vc-btn" type="button" id="mute-${cam.id}">Geluid uit</button>
        <div class="vc-right">
          ${isMobileClient ? "" : `<button class="vc-btn vc-btn-pip hidden" type="button" id="pip-${cam.id}">PiP</button>`}
          <button class="vc-btn" type="button" id="fs-${cam.id}">Volledig scherm</button>
        </div>
      </div>
      <div class="video-status mono" id="vstatus-${cam.id}">Verbinden…</div>
    </div>
    <div class="card-footer-bar">
      <button type="button" class="btn-tools-toggle${triggersOn ? "" : " is-paused"}" id="tools-toggle-${cam.id}" aria-expanded="false">
        <span class="tools-toggle-full">Triggers voor opname</span>
        <span class="tools-toggle-short">Triggers</span>
        ${chevronSvg}
      </button>
      <div class="footer-right-actions">
        <button type="button" class="btn-clips-toggle mono" id="clips-toggle-${cam.id}" aria-expanded="false">
          <span class="clips-count-label">0 opnames</span>
          ${chevronSvg}
        </button>
        <a href="${settingsUrl}" class="btn-icon-settings" title="Trigger-instellingen" aria-label="Trigger-instellingen voor ${cam.name}">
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
        <span class="summary-chip" id="audio-summary-${cam.id}">${formatAudioSummary(trig)}</span>
        <span class="summary-chip">${formatVisionSummary(cam.vision)}</span>
      </div>
      <div class="meter-bar${audioActive ? "" : " hidden"}" id="meter-bar-${cam.id}">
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
      <div class="threshold-drawer${canAdjustThreshold ? "" : " hidden"}" id="thresh-drawer-${cam.id}">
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
            stateEl.textContent = "recording · handmatig 00:00";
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

  if (isMobileClient) {
    videoEl.disablePictureInPicture = true;
  }

  if (!isMobileClient && pipBtn && supportsCompositePip) {
    pipBtn.classList.remove("hidden");
    pipBtn.title = "Voeg toe aan of verwijder uit zwevend PiP-venster";
    pipBtn.addEventListener("click", () => {
      toggleCameraInPip(cam.id);
    });
  }

  fsBtn.addEventListener("click", () => {
    if (document.fullscreenElement) {
      document.exitFullscreen();
    } else if (typeof videoWrap.requestFullscreen === "function") {
      videoWrap.requestFullscreen().catch(() => {});
    } else if (typeof videoEl.webkitEnterFullscreen === "function") {
      try {
        videoEl.webkitEnterFullscreen();
      } catch {
        // Ignore if iOS video frame is not ready yet
      }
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
    syncStreamQualities();
  });

  videoEl.addEventListener("webkitbeginfullscreen", () => setStreamQuality(cam.id, true));
  videoEl.addEventListener("webkitendfullscreen", () => setStreamQuality(cam.id, isShownLarge(cam.id)));

  const statusEl = card.querySelector(`#vstatus-${cam.id}`);
  streamTargets.set(cam.id, {
    videoEl,
    statusEl,
    hasSub: Boolean(cam.has_sub_stream),
    quality: cam.has_sub_stream ? "sub" : "main",
  });
  startMseStream(cam.id, videoEl, statusEl);
}

async function loadCameras() {
  const res = await fetch("/api/cameras");
  const cameras = await res.json();
  orderedCameraIds = cameras.map((c) => c.id);
  for (const [cameraId, stream] of activeStreams) {
    if (!orderedCameraIds.includes(cameraId)) {
      stream.stop();
      activeStreams.delete(cameraId);
      streamTargets.delete(cameraId);
    }
  }
  cameraGrid.innerHTML = "";
  cameraGrid.classList.toggle("single-camera", cameras.length === 1);
  cameras.forEach(renderCameraCard);
  cameraCount.textContent = `${cameras.length} ${cameras.length === 1 ? "camera" : "camera's"}`;
  if (supportsCompositePip && cameras.length > 0) {
    ensurePipCompositorReady();
  }
  syncPipButtons();

  if (location.hash.startsWith("#camera=")) {
    const targetId = decodeURIComponent(location.hash.slice("#camera=".length));
    const targetCard = cameraGrid.querySelector(`.camera-card[data-camera-id="${CSS.escape(targetId)}"]`);
    if (targetCard) {
      collapseExpandedCard();
      targetCard.classList.add("expanded");
      expandBackdrop.classList.remove("hidden");
      syncStreamQualities();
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

let wsOfflineTimer = null;

function connectAudioWs() {
  const uiThrottle = new Map();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/audio-levels`);
  ws.onopen = () => {
    if (wsOfflineTimer) {
      clearTimeout(wsOfflineTimer);
      wsOfflineTimer = null;
    }
    wsDot?.classList.add("connected");
    wsStatus?.classList.add("hidden");
  };
  ws.onclose = () => {
    wsDot?.classList.remove("connected");
    if (wsLabel) wsLabel.textContent = "Offline · herverbinden…";
    if (!wsOfflineTimer) {
      wsOfflineTimer = setTimeout(() => {
        wsStatus?.classList.remove("hidden");
      }, 1500);
    }
    setTimeout(connectAudioWs, 2000);
  };
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.type === "clips_changed") {
      loadStorageSummary();
      if (msg.camera_id) {
        const toggle = document.getElementById(`clips-toggle-${msg.camera_id}`);
        const body = document.getElementById(`clips-body-${msg.camera_id}`);
        if (toggle && body && toggle.getAttribute("aria-expanded") === "true") {
          loadCameraClipsTable(msg.camera_id, body);
        }
      }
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
        visionReason: null,
        smoothedRms: msg.rms_dbfs ?? -90.0,
      };
      uiThrottle.set(msg.camera_id, camUi);
    }
    if (msg.type === "vision") {
      const cam = cameraStateMap.get(msg.camera_id);
      const visionAllowed = !cam || (cam.triggers_enabled !== false && cam.vision && cam.vision.enabled);
      camUi.visionRecording = visionAllowed && Boolean(msg.recording);
      camUi.visionRemaining = visionAllowed ? (msg.remaining_seconds ?? null) : null;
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
    const cam = cameraStateMap.get(msg.camera_id);
    if (rmsEl && nowMs - camUi.lastRmsAt >= 300) {
      camUi.lastRmsAt = nowMs;
      rmsEl.textContent = camUi.smoothedRms.toFixed(1);
    }
    if (fillEl && nowMs - camUi.lastFillAt >= 120) {
      camUi.lastFillAt = nowMs;
      fillEl.style.width = `${dbfsToPercent(camUi.smoothedRms)}%`;
      if (msg.threshold_dbfs != null) {
        const threshLineEl = document.getElementById(`thresh-line-${msg.camera_id}`);
        const threshLblEl = document.getElementById(`thresh-label-${msg.camera_id}`);
        if (threshLineEl) threshLineEl.style.left = `${dbfsToPercent(msg.threshold_dbfs)}%`;
        if (threshLblEl) threshLblEl.textContent = Number(msg.threshold_dbfs).toFixed(1);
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
      } else if (
        msg.trigger_enabled === false &&
        (!cam || cam.triggers_enabled === false || !cam.vision || !cam.vision.enabled)
      ) {
        nextText = "triggers uit";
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
        <tr class="mini-clip-row" data-href="${clipHref}">
          <td><a href="${clipHref}" class="mini-clip-link">${timeStr}</a></td>
          <td>${c.duration_seconds >= 60 ? `${Math.floor(Math.round(c.duration_seconds) / 60)}m ${String(Math.round(c.duration_seconds) % 60).padStart(2, "0")}s` : `${c.duration_seconds.toFixed(1)}s`}</td>
          <td><span class="clip-trigger-pill clip-trigger-${kind}">${reason}</span></td>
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
      const noun = count === 1 ? "opname" : "opnames";
      const labelEl = btn.querySelector(".clips-count-label");
      if (labelEl) {
        labelEl.textContent = `${count} ${noun}`;
      } else {
        btn.textContent = `${count} ${noun}`;
      }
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
