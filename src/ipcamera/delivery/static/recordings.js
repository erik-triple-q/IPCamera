const clipsList = document.getElementById("clips-list");
const esc = (v) =>
  typeof window.escapeHtml === "function"
    ? window.escapeHtml(v)
    : String(v ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
const clipsSummary = document.getElementById("clips-summary");
const cameraFilter = document.getElementById("camera-filter");
const refreshClipsBtn = document.getElementById("refresh-clips");
const toggleAllBtn = document.getElementById("toggle-all-groups");
const clipEmpty = document.getElementById("clip-empty");
const playerPanel = document.getElementById("player-panel");
const clipPlayerWrap = document.getElementById("clip-player-wrap");
const clipPlayer = document.getElementById("clip-player");
const clipPlayerLoading = document.getElementById("clip-player-loading");
const clipPlayerTitle = document.getElementById("clip-player-title");
const clipPlayerMeta = document.getElementById("clip-player-meta");
const downloadActiveBtn = document.getElementById("download-active-clip");
const shareActiveBtn = document.getElementById("share-active-clip");
const deleteActiveBtn = document.getElementById("delete-active-clip");

const mobilePlayerQuery = window.matchMedia("(max-width: 960px)");
const reducedMotionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
const isMobileClient = PlaybackCompat.isMobileDevice({
  ua: navigator.userAgent,
  platform: navigator.platform,
  maxTouchPoints: navigator.maxTouchPoints,
  userAgentDataMobile: navigator.userAgentData?.mobile === true,
  coarsePointer: window.matchMedia("(hover: none) and (pointer: coarse)").matches,
});

if (isMobileClient && clipPlayer) {
  clipPlayer.disablePictureInPicture = true;
  clipPlayer.setAttribute("disablepictureinpicture", "");
}

if (shareActiveBtn && typeof navigator.share === "function") {
  shareActiveBtn.classList.remove("hidden");
}

clipPlayerWrap.addEventListener("click", (e) => {
  e.stopPropagation();
});

// HEVC clips play natively in Safari and in Chrome/Edge with hardware decoding; other
// browsers request ?compat=1, which the server transcodes to H.264 only for HEVC clips.
const canPlayHevc = Boolean(
  clipPlayer?.canPlayType('video/mp4; codecs="hvc1.1.6.L153.B0"') ||
    window.MediaSource?.isTypeSupported?.('video/mp4; codecs="hvc1.1.6.L153.B0"'),
);
// Chrome 142+ reports native HLS support via canPlayType(), but its native demuxer
// stalls on growing MPEG-TS EVENT playlists (206 Partial Content). Restrict native
// HLS to Safari/iOS WebKit; Chrome/Edge/Firefox stream fragmented H.264 MP4 directly.
const isAppleWebKit = PlaybackCompat.isAppleWebKit(
  navigator.userAgent,
  navigator.platform,
  navigator.maxTouchPoints,
);
const useNativeHls =
  isAppleWebKit && Boolean(clipPlayer?.canPlayType("application/vnd.apple.mpegurl"));
const LONG_CLIP_STREAM_SECONDS = PlaybackCompat.LONG_CLIP_STREAM_SECONDS;

const cameraForcesH264 = new Map();

function directVideoUrl(clip) {
  return canPlayHevc ? clip.video_url : `${clip.video_url}?compat=1`;
}

function playbackUrl(clip) {
  const needsCompat = !canPlayHevc || Boolean(cameraForcesH264.get(clip.camera_id));
  if (needsCompat && useNativeHls && Number(clip.duration_seconds || 0) > LONG_CLIP_STREAM_SECONDS) {
    return `/api/clips/${encodeURIComponent(clip.id)}/hls/index.m3u8`;
  }
  return directVideoUrl(clip);
}

let activeClipId = null;
let retriedCompatForClipId = null;
let loadedClips = [];
let hasInitializedSelection = false;
let autoScrollGuardUntil = 0;
const cameraNames = new Map();
const cameraTags = new Map();
const expandedCameras = new Set();
const expandedDays = new Set();

function isVideoInFullscreen() {
  return Boolean(document.fullscreenElement || clipPlayer?.webkitDisplayingFullscreen);
}

if (clipPlayer && "IntersectionObserver" in window) {
  let wasMostlyVisible = false;
  const visibilityObserver = new IntersectionObserver(
    (entries) => {
      const entry = entries[entries.length - 1];
      if (!entry || clipPlayerWrap.classList.contains("hidden")) {
        wasMostlyVisible = false;
        return;
      }
      if (entry.isIntersecting && entry.intersectionRatio >= 0.15) {
        wasMostlyVisible = true;
        return;
      }
      const completelyOut = !entry.isIntersecting || entry.intersectionRatio === 0;
      if (
        (wasMostlyVisible || completelyOut) &&
        performance.now() > autoScrollGuardUntil &&
        !clipPlayer.paused &&
        !isVideoInFullscreen()
      ) {
        clipPlayer.pause();
      }
      if (completelyOut) {
        wasMostlyVisible = false;
      }
    },
    { threshold: [0, 0.15] },
  );
  visibilityObserver.observe(clipPlayer);
}

function cameraDayId(cameraId, dateKey) {
  return `${cameraId}|${dateKey}`;
}

function dayKey(isoString) {
  const d = new Date(isoString);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function formatDayHeading(isoString) {
  const d = new Date(isoString);
  const now = new Date();
  const todayKey = dayKey(now.toISOString());
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  const yesterdayKey = dayKey(yesterday.toISOString());
  const targetKey = dayKey(isoString);

  if (targetKey === todayKey) return "Vandaag";
  if (targetKey === yesterdayKey) return "Gisteren";
  return d.toLocaleDateString("nl-NL", {
    weekday: "long",
    day: "numeric",
    month: "long",
  });
}

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n >= 1024 * 1024 * 1024) return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

function proxyMetaPill(clip) {
  if (clip.proxy_status === "ready") {
    const size = clip.proxy_size_bytes ? ` · ${esc(formatBytes(clip.proxy_size_bytes))}` : "";
    return `<span class="meta-pill meta-pill-proxy mono" title="H.264 proxy gereed voor direct spoelen">H.264 proxy${size}</span>`;
  }
  if (clip.proxy_status === "building") {
    return `<span class="meta-pill meta-pill-proxy-building mono">Proxy wordt aangemaakt…</span>`;
  }
  return "";
}

function formatDuration(seconds) {
  const total = Math.max(0, Number(seconds || 0));
  if (total < 60) return `${total.toFixed(1)}s`;
  const rounded = Math.round(total);
  const h = Math.floor(rounded / 3600);
  const m = Math.floor((rounded % 3600) / 60);
  const s = rounded % 60;
  if (h > 0) return `${h}u ${String(m).padStart(2, "0")}m`;
  return `${m}m ${String(s).padStart(2, "0")}s`;
}

function formatShortTimestamp(isoString) {
  const d = new Date(isoString);
  const now = new Date();
  const time = d.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
  if (dayKey(isoString) === dayKey(now.toISOString())) {
    return time;
  }
  const date = d.toLocaleDateString("nl-NL", { day: "2-digit", month: "2-digit" });
  return `${date} ${time}`;
}

function sortClipsNewestFirst(clips) {
  return [...clips].sort(
    (a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime(),
  );
}

function groupClipsByDay(clips) {
  const days = new Map();
  for (const clip of clips) {
    const key = dayKey(clip.started_at);
    if (!days.has(key)) {
      days.set(key, {
        dayKey: key,
        label: formatDayHeading(clip.started_at),
        items: [],
      });
    }
    days.get(key).items.push(clip);
  }
  return Array.from(days.values());
}

function groupClipsByCamera(clips) {
  const sorted = sortClipsNewestFirst(clips);
  const groups = new Map();

  for (const clip of sorted) {
    if (!groups.has(clip.camera_id)) {
      groups.set(clip.camera_id, {
        cameraId: clip.camera_id,
        label: cameraNames.get(clip.camera_id) || clip.camera_id,
        items: [],
        days: [],
      });
    }
    groups.get(clip.camera_id).items.push(clip);
  }
  for (const group of groups.values()) {
    group.days = groupClipsByDay(group.items);
  }
  return Array.from(groups.values());
}

function updateToggleAllButton(groups) {
  if (!toggleAllBtn) return;
  const totalDayGroups = groups.reduce((acc, g) => acc + g.days.length, 0);
  if (groups.length === 0 || (groups.length === 1 && totalDayGroups <= 1)) {
    toggleAllBtn.classList.add("hidden");
    return;
  }
  toggleAllBtn.classList.remove("hidden");
  const allExpanded = groups.every(
    (g) =>
      expandedCameras.has(g.cameraId) &&
      g.days.every((d) => expandedDays.has(cameraDayId(g.cameraId, d.dayKey))),
  );
  toggleAllBtn.textContent = allExpanded ? "Alles inklappen" : "Alles uitklappen";
}

async function loadCameraFilter() {
  const res = await fetch("/api/setup/cameras");
  const cameras = await res.json();
  for (const cam of cameras) {
    const label = cam.title || cam.name;
    const deviceLabel = cameraDeviceLabel(cam);
    cameraNames.set(cam.id, label);
    cameraTags.set(cam.id, cameraDeviceTagHtml(cam));
    cameraForcesH264.set(cam.id, Boolean(cam.transcode_h264));
    const opt = document.createElement("option");
    opt.value = cam.id;
    opt.textContent = deviceLabel ? `${label} · ${deviceLabel}` : label;
    cameraFilter.appendChild(opt);
  }
  const initialCam = new URLSearchParams(location.search).get("camera_id");
  if (initialCam && cameraNames.has(initialCam)) {
    cameraFilter.value = initialCam;
  }
}

function parkPlayerInDesktopPanel() {
  clipPlayerWrap.classList.remove("is-inline");
  if (playerPanel && clipPlayerWrap.parentElement !== playerPanel) {
    playerPanel.appendChild(clipPlayerWrap);
  }
}

function syncPlayerPlacement() {
  document.querySelectorAll(".clip-item").forEach((el) => {
    const isCurrent = Boolean(activeClipId) && el.dataset.clipId === activeClipId;
    el.classList.toggle("active", isCurrent);
    el.setAttribute("aria-expanded", String(isCurrent && mobilePlayerQuery.matches));
  });

  if (!mobilePlayerQuery.matches) {
    parkPlayerInDesktopPanel();
    return;
  }

  const activeLi = activeClipId
    ? clipsList.querySelector(`.clip-item[data-clip-id="${CSS.escape(activeClipId)}"]`)
    : null;
  if (activeLi && !clipPlayerWrap.classList.contains("hidden")) {
    clipPlayerWrap.classList.add("is-inline");
    if (clipPlayerWrap.parentElement !== activeLi) {
      activeLi.appendChild(clipPlayerWrap);
    }
  } else {
    parkPlayerInDesktopPanel();
  }
}

function setPlayerLoading(isLoading, label = "Opname laden…") {
  if (clipPlayerLoading) {
    const textEl = clipPlayerLoading.querySelector(".mono");
    if (textEl && isLoading) textEl.textContent = label;
    clipPlayerLoading.classList.toggle("hidden", !isLoading);
  }
}

if (clipPlayer) {
  clipPlayer.addEventListener("waiting", () => setPlayerLoading(true));
  clipPlayer.addEventListener("canplay", () => setPlayerLoading(false));
  clipPlayer.addEventListener("playing", () => setPlayerLoading(false));
  clipPlayer.addEventListener("error", () => {
    const currentSrc = clipPlayer.getAttribute("src") || "";
    const clip = activeClipId ? loadedClips.find((c) => c.id === activeClipId) : null;
    const next = PlaybackCompat.nextRecordingFallback({
      currentUrl: currentSrc,
      clip,
      canPlayHevc,
      forceH264: clip ? Boolean(cameraForcesH264.get(clip.camera_id)) : false,
      isAppleWebKit,
      retriedCompat: Boolean(clip && retriedCompatForClipId === clip.id),
    });
    if (next && clip) {
      if (next.retriedCompat) retriedCompatForClipId = clip.id;
      setPlayerLoading(true, next.label);
      clipPlayer.src = next.url;
      clipPlayer.play().catch(() => setPlayerLoading(false));
      return;
    }
    setPlayerLoading(false);
  });
}

function clearPlayer() {
  activeClipId = null;
  retriedCompatForClipId = null;
  setPlayerLoading(false);
  clipPlayer.pause();
  clipPlayer.removeAttribute("src");
  clipPlayer.load();
  clipPlayerWrap.classList.add("hidden");
  clipEmpty.classList.remove("hidden");
  syncPlayerPlacement();
}

function selectClip(clip, { autoplay = true } = {}) {
  if (!clip) {
    clearPlayer();
    return;
  }
  if (activeClipId !== clip.id) {
    retriedCompatForClipId = null;
  }
  activeClipId = clip.id;
  expandedCameras.add(clip.camera_id);
  expandedDays.add(cameraDayId(clip.camera_id, dayKey(clip.started_at)));

  clipEmpty.classList.add("hidden");
  clipPlayerWrap.classList.remove("hidden");
  syncPlayerPlacement();

  const src = playbackUrl(clip);
  const needsCompat = !canPlayHevc || Boolean(cameraForcesH264.get(clip.camera_id));
  const loadingLabel = needsCompat ? "Opname omzetten voor weergave…" : "Opname laden…";
  clipPlayer.preload = "metadata";
  if (clipPlayer.getAttribute("src") !== src) {
    // Abort any pending HTTP request from the previously selected clip immediately.
    clipPlayer.pause();
    clipPlayer.removeAttribute("src");
    clipPlayer.load();
    if (autoplay) {
      setPlayerLoading(true, loadingLabel);
    }
    clipPlayer.src = src;
  } else if (clipPlayer.ended) {
    clipPlayer.currentTime = 0;
  }
  if (autoplay) {
    if (mobilePlayerQuery.matches) {
      autoScrollGuardUntil = performance.now() + 650;
    }
    if (clipPlayer.readyState < 3) {
      setPlayerLoading(true, loadingLabel);
    }
    clipPlayer.play().catch(() => setPlayerLoading(false));
  } else {
    setPlayerLoading(false);
    clipPlayer.pause();
  }

  const camLabel = cameraNames.get(clip.camera_id) || clip.camera_id;
  const localTime = new Date(clip.started_at).toLocaleString("nl-NL", {
    weekday: "short",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const triggerInfo = formatTriggerReason(clip.trigger_reason);

  clipPlayerTitle.innerHTML = `
    <span class="player-cam-name">${esc(camLabel)}</span>
    ${cameraTags.get(clip.camera_id) || ""}
    <span class="clip-trigger-pill clip-trigger-${esc(triggerInfo.kind)} mono">${esc(triggerInfo.label)}</span>
  `;

  if (downloadActiveBtn) {
    downloadActiveBtn.href = clip.video_url;
    downloadActiveBtn.setAttribute("download", `${clip.camera_id}_${clip.id}.mp4`);
  }

  const peakPill =
    clip.peak_dbfs > -89.9
      ? `<span class="meta-pill mono">piek ${clip.peak_dbfs.toFixed(1)} dBFS</span>`
      : "";
  const proxyPill = proxyMetaPill(clip);
  clipPlayerMeta.innerHTML = `
    <span class="meta-pill mono">${esc(localTime)}</span>
    <span class="meta-pill mono">${esc(formatDuration(clip.duration_seconds))}</span>
    ${peakPill}
    ${proxyPill}
  `;
}

function pickNextClipAfterDelete(previousSorted, targetId) {
  const idx = previousSorted.findIndex((c) => c.id === targetId);
  if (idx === -1) return previousSorted[0] || null;
  if (idx + 1 < previousSorted.length) return previousSorted[idx + 1];
  if (idx - 1 >= 0) return previousSorted[idx - 1];
  return null;
}

async function deleteClipById(targetId) {
  const previousClips = [...loadedClips];
  const previousActiveId = activeClipId;
  const wasActive = activeClipId === targetId;
  const previousSorted = sortClipsNewestFirst(previousClips);
  const nextClip = wasActive ? pickNextClipAfterDelete(previousSorted, targetId) : null;

  // Optimistic removal
  loadedClips = loadedClips.filter((c) => c.id !== targetId);
  if (wasActive) {
    if (nextClip && !mobilePlayerQuery.matches) {
      expandedCameras.add(nextClip.camera_id);
      selectClip(nextClip, { autoplay: false });
    } else {
      clearPlayer();
    }
  }
  renderClips(loadedClips);

  try {
    const res = await fetch(`/api/clips/${encodeURIComponent(targetId)}`, {
      method: "DELETE",
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
  } catch {
    loadedClips = previousClips;
    const restored = previousClips.find((c) => c.id === previousActiveId) || null;
    if (restored) {
      selectClip(restored, { autoplay: false });
    }
    renderClips(loadedClips);
    clipsSummary.textContent = "Verwijderen mislukt — hersteld";
  }
}

function formatTriggerReason(reason) {
  const map = {
    person: { label: "Persoon", kind: "vision" },
    cat: { label: "Kat", kind: "ai" },
    dog: { label: "Hond", kind: "ai" },
    pet: { label: "Dier", kind: "ai" },
    vehicle: { label: "Voertuig", kind: "vision" },
    motion: { label: "Beweging", kind: "onvif" },
    speech: { label: "Spraak", kind: "ai" },
    doorbell: { label: "Deurbel", kind: "ai" },
    alarm: { label: "Alarm", kind: "alarm" },
    impact: { label: "Knal", kind: "alarm" },
    manual: { label: "Handmatig", kind: "manual" },
    audio: { label: "Volume (dBFS)", kind: "audio" },
  };
  return map[reason] || { label: reason || "Volume (dBFS)", kind: "audio" };
}

function buildClipRow(clip, showDateInTime) {
  const li = document.createElement("li");
  li.className = `clip-item${clip.id === activeClipId ? " active" : ""}`;
  li.dataset.clipId = clip.id;

  const localTime = new Date(clip.started_at).toLocaleString(
    "nl-NL",
    showDateInTime
      ? {
          day: "2-digit",
          month: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        }
      : {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        },
  );

  const triggerInfo = formatTriggerReason(clip.trigger_reason);
  const subParts = [];
  if (clip.peak_dbfs > -89.9) subParts.push(`piek · ${clip.peak_dbfs.toFixed(1)} dBFS`);
  if (clip.proxy_status === "ready") subParts.push("H.264 proxy");
  else if (clip.proxy_status === "building") subParts.push("proxy bezig…");
  const subLine = subParts.length
    ? `<div class="clip-item-sub mono">${subParts.map(esc).join(" · ")}</div>`
    : "";
  li.innerHTML = `
    <div class="clip-item-row">
      <div class="clip-item-main">
        <div class="clip-item-top">
          <span class="clip-time mono">${esc(localTime)}</span>
          <div class="clip-item-badges">
            <span class="clip-trigger-pill clip-trigger-${esc(triggerInfo.kind)} mono">${esc(triggerInfo.label)}</span>
            <span class="clip-duration-pill mono">${esc(formatDuration(clip.duration_seconds))}</span>
          </div>
        </div>
        ${subLine}
      </div>
      <button
        type="button"
        class="btn-icon-danger"
        aria-label="Verwijder opname"
        title="Verwijder opname"
      >
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="3 6 5 6 21 6"/>
          <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>
          <path d="M10 11v6"/>
          <path d="M14 11v6"/>
        </svg>
      </button>
      <span class="clip-inline-close mono" aria-hidden="true">
        Sluiten
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>
      </span>
    </div>
  `;

  li.addEventListener("click", () => {
    if (
      mobilePlayerQuery.matches &&
      clip.id === activeClipId &&
      !clipPlayerWrap.classList.contains("hidden")
    ) {
      clearPlayer();
      return;
    }
    selectClip(clip, { autoplay: true });
    if (mobilePlayerQuery.matches) {
      requestAnimationFrame(() => {
        li.scrollIntoView({
          behavior: reducedMotionQuery.matches ? "auto" : "smooth",
          block: "nearest",
        });
      });
    }
  });
  li.querySelector(".btn-icon-danger").addEventListener("click", (e) => {
    e.stopPropagation();
    deleteClipById(clip.id);
  });
  return li;
}

function renderClips(clips) {
  const wasPlaying = Boolean(clipPlayer && !clipPlayer.paused && !clipPlayer.ended);
  parkPlayerInDesktopPanel();
  clipsList.innerHTML = "";
  const groups = groupClipsByCamera(clips);
  const camWord = groups.length === 1 ? "camera" : "camera's";
  const clipWord = clips.length === 1 ? "opname" : "opnames";
  clipsSummary.textContent =
    clips.length > 0 ? `${clips.length} ${clipWord} · ${groups.length} ${camWord}` : "0 opnames";
  updateToggleAllButton(groups);

  if (clips.length === 0) {
    clipsList.innerHTML = `<li class="camera-sub mono">Geen opnames gevonden.</li>`;
    return;
  }

  for (const group of groups) {
    const isOpen = expandedCameras.has(group.cameraId);
    const groupLi = document.createElement("li");
    groupLi.className = `cam-group${isOpen ? " is-open" : ""}`;
    groupLi.dataset.cameraId = group.cameraId;

    const latestAt = formatShortTimestamp(group.items[0].started_at);
    const headerBtn = document.createElement("button");
    headerBtn.type = "button";
    headerBtn.className = "cam-group-toggle";
    headerBtn.setAttribute("aria-expanded", String(isOpen));
    headerBtn.innerHTML = `
      <span class="cam-group-left">
        <svg class="cam-group-chevron" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="9 18 15 12 9 6"/>
        </svg>
        <span class="cam-group-name">${esc(group.label)}</span>
        ${cameraTags.get(group.cameraId) || ""}
      </span>
      <span class="cam-group-right">
        <span class="cam-group-latest mono">${esc(latestAt)}</span>
        <span class="cam-group-count mono">${esc(group.items.length)}</span>
      </span>
    `;

    const bodyWrap = document.createElement("div");
    bodyWrap.className = "cam-group-body";
    const daysUl = document.createElement("ul");
    daysUl.className = "cam-group-items";

    for (const day of group.days) {
      const cdId = cameraDayId(group.cameraId, day.dayKey);
      const dayOpen = expandedDays.has(cdId);
      const dayLi = document.createElement("li");
      dayLi.className = `day-group${dayOpen ? " is-open" : ""}`;
      dayLi.dataset.dayKey = day.dayKey;

      const dayBtn = document.createElement("button");
      dayBtn.type = "button";
      dayBtn.className = "day-group-toggle";
      dayBtn.setAttribute("aria-expanded", String(dayOpen));
      dayBtn.innerHTML = `
        <span class="day-group-left">
          <svg class="day-group-chevron" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <polyline points="9 18 15 12 9 6"/>
          </svg>
          <span class="day-group-name mono">${esc(day.label)}</span>
        </span>
        <span class="day-group-count mono">${esc(day.items.length)}</span>
      `;

      const dayBody = document.createElement("div");
      dayBody.className = "day-group-body";
      const itemsUl = document.createElement("ul");
      itemsUl.className = "day-group-items";

      for (const clip of day.items) {
        itemsUl.appendChild(buildClipRow(clip, false));
      }

      dayBody.appendChild(itemsUl);
      dayLi.appendChild(dayBtn);
      dayLi.appendChild(dayBody);

      dayBtn.addEventListener("click", () => {
        const nowOpen = !expandedDays.has(cdId);
        if (nowOpen) {
          expandedDays.add(cdId);
        } else {
          expandedDays.delete(cdId);
          if (day.items.some((c) => c.id === activeClipId) && !clipPlayer.paused) {
            clipPlayer.pause();
          }
        }
        dayLi.classList.toggle("is-open", nowOpen);
        dayBtn.setAttribute("aria-expanded", String(nowOpen));
        updateToggleAllButton(groups);
      });

      daysUl.appendChild(dayLi);
    }

    bodyWrap.appendChild(daysUl);
    groupLi.appendChild(headerBtn);
    groupLi.appendChild(bodyWrap);

    headerBtn.addEventListener("click", () => {
      const nowOpen = !expandedCameras.has(group.cameraId);
      if (nowOpen) {
        expandedCameras.add(group.cameraId);
        const hasOpenDay = group.days.some((d) =>
          expandedDays.has(cameraDayId(group.cameraId, d.dayKey)),
        );
        if (!hasOpenDay && group.days.length > 0) {
          expandedDays.add(cameraDayId(group.cameraId, group.days[0].dayKey));
          renderClips(loadedClips);
          return;
        }
      } else {
        expandedCameras.delete(group.cameraId);
        if (group.items.some((c) => c.id === activeClipId) && !clipPlayer.paused) {
          clipPlayer.pause();
        }
      }
      groupLi.classList.toggle("is-open", nowOpen);
      headerBtn.setAttribute("aria-expanded", String(nowOpen));
      updateToggleAllButton(groups);
    });

    clipsList.appendChild(groupLi);
  }
  syncPlayerPlacement();
  if (wasPlaying && clipPlayer && clipPlayer.paused && !clipPlayerWrap.classList.contains("hidden")) {
    clipPlayer.play().catch(() => {});
  }
}

let clipsRequestSeq = 0;

async function loadClips() {
  // Refresh, filter changes and WebSocket pushes overlap; only the newest response may render.
  const seq = ++clipsRequestSeq;
  const camId = cameraFilter.value;
  const query = camId ? `?camera_id=${encodeURIComponent(camId)}` : "";
  const res = await fetch(`/api/clips${query}`);
  if (!res.ok) {
    if (seq === clipsRequestSeq) {
      clipsSummary.textContent = "Opnames laden mislukt";
    }
    return;
  }
  const clips = await res.json();
  if (seq !== clipsRequestSeq) return;
  loadedClips = clips;
  const sorted = sortClipsNewestFirst(loadedClips);

  if (sorted.length === 0) {
    clearPlayer();
    renderClips(loadedClips);
    return;
  }

  const activeStillExists = activeClipId && sorted.some((c) => c.id === activeClipId);
  let scrollToRequested = false;
  if (!hasInitializedSelection || (!activeStillExists && activeClipId !== null)) {
    const requestedClipId = !hasInitializedSelection
      ? new URLSearchParams(location.search).get("clip_id")
      : null;
    hasInitializedSelection = true;
    const requestedClip = requestedClipId
      ? sorted.find((c) => c.id === requestedClipId)
      : null;
    const initialGroupClip = requestedClip || sorted[0];
    expandedCameras.clear();
    expandedDays.clear();
    expandedCameras.add(initialGroupClip.camera_id);
    expandedDays.add(
      cameraDayId(initialGroupClip.camera_id, dayKey(initialGroupClip.started_at)),
    );
    if (requestedClip) {
      selectClip(requestedClip, { autoplay: true });
      scrollToRequested = mobilePlayerQuery.matches;
    } else if (!mobilePlayerQuery.matches) {
      selectClip(sorted[0], { autoplay: false });
    } else {
      clearPlayer();
    }
  }

  renderClips(loadedClips);
  if (scrollToRequested && activeClipId) {
    const targetLi = clipsList.querySelector(
      `.clip-item[data-clip-id="${CSS.escape(activeClipId)}"]`,
    );
    if (targetLi) {
      requestAnimationFrame(() => {
        targetLi.scrollIntoView({
          behavior: reducedMotionQuery.matches ? "auto" : "smooth",
          block: "center",
        });
      });
    }
  }
}

mobilePlayerQuery.addEventListener("change", () => {
  if (!mobilePlayerQuery.matches && !activeClipId && loadedClips.length > 0) {
    selectClip(sortClipsNewestFirst(loadedClips)[0], { autoplay: false });
  } else {
    syncPlayerPlacement();
  }
});

if (toggleAllBtn) {
  toggleAllBtn.addEventListener("click", () => {
    const groups = groupClipsByCamera(loadedClips);
    const allExpanded = groups.every(
      (g) =>
        expandedCameras.has(g.cameraId) &&
        g.days.every((d) => expandedDays.has(cameraDayId(g.cameraId, d.dayKey))),
    );
    if (allExpanded) {
      expandedCameras.clear();
      expandedDays.clear();
      if (!clipPlayer.paused) {
        clipPlayer.pause();
      }
    } else {
      for (const g of groups) {
        expandedCameras.add(g.cameraId);
        for (const d of g.days) {
          expandedDays.add(cameraDayId(g.cameraId, d.dayKey));
        }
      }
    }
    renderClips(loadedClips);
  });
}

if (shareActiveBtn) {
  shareActiveBtn.addEventListener("click", async () => {
    const clip = loadedClips.find((c) => c.id === activeClipId);
    if (!clip || typeof navigator.share !== "function") return;
    const camLabel = cameraNames.get(clip.camera_id) || clip.camera_id;
    const filename = `${clip.camera_id}_${clip.id}.mp4`;
    const shareUrl = `${location.origin}/recordings?camera_id=${encodeURIComponent(clip.camera_id)}&clip_id=${encodeURIComponent(clip.id)}`;
    shareActiveBtn.disabled = true;
    try {
      if (
        PlaybackCompat.canShareClipFile(clip.file_size_bytes) &&
        typeof navigator.canShare === "function"
      ) {
        const res = await fetch(clip.video_url);
        if (res.ok) {
          const blob = await res.blob();
          const file = new File([blob], filename, { type: "video/mp4" });
          if (navigator.canShare({ files: [file] })) {
            await navigator.share({ title: `${camLabel} opname`, files: [file] });
            return;
          }
        }
      }
      await navigator.share({ title: `${camLabel} opname`, url: shareUrl });
    } catch {
      // User cancelled share sheet or share failed
    } finally {
      shareActiveBtn.disabled = false;
    }
  });
}

deleteActiveBtn.addEventListener("click", async () => {
  if (!activeClipId) return;
  if (typeof navigator.vibrate === "function") {
    try {
      navigator.vibrate(15);
    } catch {
      // Ignore
    }
  }
  await deleteClipById(activeClipId);
});

window.addEventListener("pageshow", (e) => {
  if (e.persisted) {
    loadClips().catch(() => {});
  }
});

cameraFilter.addEventListener("change", () => {
  hasInitializedSelection = false;
  loadClips();
});
refreshClipsBtn.addEventListener("click", loadClips);

let clipsRefreshTimer = null;
let clipsWs = null;
let clipsWsReconnectTimer = null;
let clipsWsRetryDelayMs = 3000;
const CLIPS_WS_MAX_RETRY_MS = 30000;

function closeClipsWs() {
  clearTimeout(clipsWsReconnectTimer);
  clipsWsReconnectTimer = null;
  if (clipsWs) {
    const socket = clipsWs;
    clipsWs = null;
    socket.onclose = null;
    socket.onmessage = null;
    if (socket.readyState < WebSocket.CLOSING) {
      socket.close();
    }
  }
}

function connectClipsWs() {
  if (document.hidden) return;
  closeClipsWs();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${proto}://${location.host}/ws/audio-levels`);
  clipsWs = socket;
  socket.onopen = () => {
    clipsWsRetryDelayMs = 3000;
  };
  socket.onmessage = (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (msg.type === "clips_changed") {
      clearTimeout(clipsRefreshTimer);
      clipsRefreshTimer = setTimeout(() => {
        loadClips().catch(() => {});
      }, 250);
    }
  };
  socket.onclose = () => {
    if (clipsWs === socket) clipsWs = null;
    if (document.hidden) return;
    const delay = clipsWsRetryDelayMs;
    clipsWsRetryDelayMs = Math.min(CLIPS_WS_MAX_RETRY_MS, clipsWsRetryDelayMs * 2);
    clipsWsReconnectTimer = setTimeout(connectClipsWs, delay);
  };
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    closeClipsWs();
  } else {
    clipsWsRetryDelayMs = 3000;
    connectClipsWs();
    loadClips().catch(() => {});
  }
});

loadCameraFilter().then(loadClips);
connectClipsWs();
