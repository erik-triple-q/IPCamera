const clipsList = document.getElementById("clips-list");
const clipsSummary = document.getElementById("clips-summary");
const cameraFilter = document.getElementById("camera-filter");
const groupBySelect = document.getElementById("group-by");
const refreshClipsBtn = document.getElementById("refresh-clips");
const clipEmpty = document.getElementById("clip-empty");
const clipPlayerWrap = document.getElementById("clip-player-wrap");
const clipPlayer = document.getElementById("clip-player");
const clipPlayerMeta = document.getElementById("clip-player-meta");
const deleteActiveBtn = document.getElementById("delete-active-clip");

let activeClipId = null;
let loadedClips = [];
const cameraNames = new Map();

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

async function loadCameraFilter() {
  const res = await fetch("/api/setup/cameras");
  const cameras = await res.json();
  for (const cam of cameras) {
    cameraNames.set(cam.id, cam.name);
    const opt = document.createElement("option");
    opt.value = cam.id;
    opt.textContent = cam.name;
    cameraFilter.appendChild(opt);
  }
  const initialCam = new URLSearchParams(location.search).get("camera_id");
  if (initialCam && cameraNames.has(initialCam)) {
    cameraFilter.value = initialCam;
  }
}

async function deleteClipById(targetId) {
  const previousClips = [...loadedClips];
  const wasActive = activeClipId === targetId;

  // Optimistic removal
  loadedClips = loadedClips.filter((c) => c.id !== targetId);
  if (wasActive) {
    activeClipId = null;
    clipPlayer.pause();
    clipPlayer.removeAttribute("src");
    clipPlayer.load();
    clipPlayerWrap.classList.add("hidden");
    clipEmpty.classList.remove("hidden");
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
    renderClips(loadedClips);
    clipsSummary.textContent = "Verwijderen mislukt — hersteld";
  }
}

function formatTriggerReason(reason) {
  const map = {
    person: { label: "Persoon", kind: "vision" },
    cat: { label: "Kat", kind: "ai" },
    dog: { label: "Hond", kind: "ai" },
    speech: { label: "Spraak", kind: "ai" },
    doorbell: { label: "Deurbel", kind: "ai" },
    alarm: { label: "Alarm", kind: "alarm" },
    impact: { label: "Knal", kind: "alarm" },
    manual: { label: "Handmatig", kind: "manual" },
    audio: { label: "Volume (dBFS)", kind: "audio" },
  };
  return map[reason] || { label: reason || "Volume (dBFS)", kind: "audio" };
}

function renderClips(clips) {
  clipsList.innerHTML = "";
  clipsSummary.textContent = `${clips.length} ${clips.length === 1 ? "opname" : "opnames"}`;

  if (clips.length === 0) {
    clipsList.innerHTML = `<li class="camera-sub mono">Geen opnames gevonden.</li>`;
    return;
  }

  // Always sort newest first (date + time descending)
  const sorted = [...clips].sort(
    (a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime(),
  );

  const groupMode = groupBySelect ? groupBySelect.value : "camera";
  const groups = new Map();
  if (groupMode === "camera") {
    for (const camId of cameraNames.keys()) {
      const items = sorted.filter((c) => c.camera_id === camId);
      if (items.length > 0) {
        groups.set(camId, { label: cameraNames.get(camId) || camId, items });
      }
    }
    for (const clip of sorted) {
      if (!groups.has(clip.camera_id)) {
        groups.set(clip.camera_id, {
          label: cameraNames.get(clip.camera_id) || clip.camera_id,
          items: [clip],
        });
      } else if (!cameraNames.has(clip.camera_id)) {
        groups.get(clip.camera_id).items.push(clip);
      }
    }
  } else {
    for (const clip of sorted) {
      const key = dayKey(clip.started_at);
      if (!groups.has(key)) {
        groups.set(key, { label: formatDayHeading(clip.started_at), items: [] });
      }
      groups.get(key).items.push(clip);
    }
  }

  for (const group of groups.values()) {
    const headerLi = document.createElement("li");
    headerLi.className = "clip-day-header";
    headerLi.innerHTML = `
      <span>${group.label}</span>
      <span class="mono">${group.items.length}</span>
    `;
    clipsList.appendChild(headerLi);

    for (const clip of group.items) {
      const li = document.createElement("li");
      li.className = `clip-item${clip.id === activeClipId ? " active" : ""}`;
      li.dataset.clipId = clip.id;

      const camLabel = cameraNames.get(clip.camera_id) || clip.camera_id;
      const localTime = new Date(clip.started_at).toLocaleString("nl-NL", {
        day: "2-digit",
        month: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });

      const triggerInfo = formatTriggerReason(clip.trigger_reason);
      const peakText = clip.peak_dbfs > -89.9 ? ` · piek ${clip.peak_dbfs.toFixed(1)} dBFS` : "";
      li.innerHTML = `
        <div class="clip-item-row">
          <div class="clip-item-main">
            <div class="clip-item-top">
              <span>${camLabel}</span>
              <span class="clip-trigger-pill clip-trigger-${triggerInfo.kind} mono">${triggerInfo.label}</span>
              <span class="clip-duration-pill mono">${clip.duration_seconds.toFixed(1)}s</span>
            </div>
            <div class="clip-item-sub mono">${localTime}${peakText}</div>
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
        </div>
      `;

      li.addEventListener("click", () => selectClip(clip, li));
      li.querySelector(".btn-icon-danger").addEventListener("click", (e) => {
        e.stopPropagation();
        deleteClipById(clip.id);
      });
      clipsList.appendChild(li);
    }
  }
}

function selectClip(clip, li) {
  activeClipId = clip.id;
  document.querySelectorAll(".clip-item").forEach((el) => el.classList.remove("active"));
  li.classList.add("active");
  clipEmpty.classList.add("hidden");
  clipPlayerWrap.classList.remove("hidden");
  clipPlayer.src = clip.video_url;
  clipPlayer.play().catch(() => {});

  const camLabel = cameraNames.get(clip.camera_id) || clip.camera_id;
  const localTime = new Date(clip.started_at).toLocaleString("nl-NL");
  const triggerInfo = formatTriggerReason(clip.trigger_reason);
  const peakPill =
    clip.peak_dbfs > -89.9
      ? `<span class="meta-pill mono">piek ${clip.peak_dbfs.toFixed(1)} dBFS</span>`
      : "";
  clipPlayerMeta.innerHTML = `
    <span class="meta-pill mono">${camLabel}</span>
    <span class="clip-trigger-pill clip-trigger-${triggerInfo.kind} mono">${triggerInfo.label}</span>
    <span class="meta-pill mono">${localTime}</span>
    <span class="meta-pill mono">${clip.duration_seconds.toFixed(1)}s</span>
    ${peakPill}
  `;
}

async function loadClips() {
  const camId = cameraFilter.value;
  const query = camId ? `?camera_id=${encodeURIComponent(camId)}` : "";
  const res = await fetch(`/api/clips${query}`);
  loadedClips = await res.json();
  renderClips(loadedClips);
}

deleteActiveBtn.addEventListener("click", async () => {
  if (!activeClipId) return;
  await deleteClipById(activeClipId);
});

cameraFilter.addEventListener("change", loadClips);
if (groupBySelect) {
  groupBySelect.addEventListener("change", () => renderClips(loadedClips));
}
refreshClipsBtn.addEventListener("click", loadClips);

loadCameraFilter().then(loadClips);
