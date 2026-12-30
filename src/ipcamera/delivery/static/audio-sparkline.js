// Zero-build rolling 30s dBFS audio history buffer and SVG sparkline geometry helper.
(function (root) {
  "use strict";

  const WINDOW_MS = 30000;
  const MAX_SAMPLES = 360;
  const MIN_DBFS = -90;
  const MAX_DBFS = 0;
  const GRID_DBFS = [-20, -40, -60];

  function round1(value) {
    return Math.round(value * 10) / 10;
  }

  function round2(value) {
    return Math.round(value * 100) / 100;
  }

  function clampDbfs(dbfs) {
    const n = Number(dbfs);
    if (!Number.isFinite(n)) return MIN_DBFS;
    return Math.max(MIN_DBFS, Math.min(MAX_DBFS, n));
  }

  function dbfsToY(dbfs, height, padTop = 6, padBottom = 6) {
    const h = Number(height);
    const usable = Math.max(1, h - padTop - padBottom);
    const clamped = clampDbfs(dbfs);
    const ratio = (MAX_DBFS - clamped) / (MAX_DBFS - MIN_DBFS);
    return round2(padTop + ratio * usable);
  }

  function createAudioHistoryBuffer({ windowMs = WINDOW_MS, maxSamples = MAX_SAMPLES } = {}) {
    const store = new Map();

    function pruneList(list, nowMs) {
      const cutoff = nowMs - windowMs;
      while (list.length > 0 && list[0].tsMs < cutoff) {
        list.shift();
      }
      if (list.length > maxSamples) {
        list.splice(0, list.length - maxSamples);
      }
    }

    return {
      push(cameraId, sample) {
        if (!cameraId || !sample || !Number.isFinite(Number(sample.tsMs))) return;
        let list = store.get(cameraId);
        if (!list) {
          list = [];
          store.set(cameraId, list);
        }
        const tsMs = Number(sample.tsMs);
        const rms = clampDbfs(sample.rms);
        const peak = sample.peak != null ? clampDbfs(sample.peak) : rms;
        const threshold =
          sample.threshold != null && Number.isFinite(Number(sample.threshold))
            ? clampDbfs(sample.threshold)
            : null;
        const ambient =
          sample.ambient != null && Number.isFinite(Number(sample.ambient))
            ? clampDbfs(sample.ambient)
            : null;
        list.push({ tsMs, rms, peak, threshold, ambient });
        pruneList(list, tsMs);
      },
      getSamples(cameraId, nowMs) {
        const list = store.get(cameraId);
        if (!list || list.length === 0) return [];
        const refNow = Number.isFinite(Number(nowMs)) ? Number(nowMs) : list[list.length - 1].tsMs;
        pruneList(list, refNow);
        return list.slice();
      },
      clear(cameraId) {
        if (cameraId) {
          store.delete(cameraId);
        } else {
          store.clear();
        }
      },
    };
  }

  function summarizeSamples(samples, thresholdDbfs = null) {
    if (!Array.isArray(samples) || samples.length === 0) {
      return { count: 0, avgDbfs: null, peakDbfs: null, aboveCount: 0 };
    }
    let sum = 0;
    let peak = MIN_DBFS;
    let aboveCount = 0;
    const hasThreshold = thresholdDbfs != null && Number.isFinite(Number(thresholdDbfs));
    const thresh = hasThreshold ? Number(thresholdDbfs) : null;

    for (const s of samples) {
      const rms = clampDbfs(s.rms);
      const samplePeak = s.peak != null ? clampDbfs(s.peak) : rms;
      sum += rms;
      if (samplePeak > peak) peak = samplePeak;
      if (thresh != null && rms >= thresh) aboveCount += 1;
    }

    return {
      count: samples.length,
      avgDbfs: round1(sum / samples.length),
      peakDbfs: round1(peak),
      aboveCount,
    };
  }

  function buildSparklineGeometry(
    samples,
    {
      width = 360,
      height = 76,
      padTop = 6,
      padBottom = 6,
      padLeft = 28,
      padRight = 4,
      nowMs = Date.now(),
      windowMs = WINDOW_MS,
      thresholdDbfs = null,
      ambientDbfs = null,
    } = {},
  ) {
    const plotRight = Math.max(padLeft + 1, width - padRight);
    const plotWidth = plotRight - padLeft;
    const baseY = round2(height - padBottom);
    const startMs = nowMs - windowMs;

    const coords = [];
    if (Array.isArray(samples)) {
      for (const s of samples) {
        const ts = Number(s.tsMs);
        if (!Number.isFinite(ts)) continue;
        const tRatio = Math.max(0, Math.min(1, (ts - startMs) / Math.max(1, windowMs)));
        const x = round2(padLeft + tRatio * plotWidth);
        const y = dbfsToY(s.rms, height, padTop, padBottom);
        coords.push({ x, y });
      }
    }

    const rmsPoints = coords.map((p) => `${p.x},${p.y}`).join(" ");
    let areaPath = "";
    if (coords.length >= 2) {
      const first = coords[0];
      const last = coords[coords.length - 1];
      const segments = coords.map((p) => `L ${p.x},${p.y}`).join(" ");
      areaPath = `M ${first.x},${baseY} ${segments} L ${last.x},${baseY} Z`;
    }

    const thresholdY =
      thresholdDbfs != null && Number.isFinite(Number(thresholdDbfs))
        ? dbfsToY(thresholdDbfs, height, padTop, padBottom)
        : null;
    const ambientY =
      ambientDbfs != null && Number.isFinite(Number(ambientDbfs)) && Number(ambientDbfs) > -89
        ? dbfsToY(ambientDbfs, height, padTop, padBottom)
        : null;
    const clipHeight = thresholdY != null ? round2(Math.max(0, thresholdY - padTop)) : 0;

    const gridLines = GRID_DBFS.map((dbfs) => ({
      dbfs,
      y: dbfsToY(dbfs, height, padTop, padBottom),
      label: String(dbfs),
    }));

    return {
      rmsPoints,
      areaPath,
      latestPoint: coords.length > 0 ? coords[coords.length - 1] : null,
      thresholdY,
      ambientY,
      clipHeight,
      gridLines,
    };
  }

  const api = {
    WINDOW_MS,
    MAX_SAMPLES,
    MIN_DBFS,
    MAX_DBFS,
    GRID_DBFS,
    clampDbfs,
    dbfsToY,
    createAudioHistoryBuffer,
    summarizeSamples,
    buildSparklineGeometry,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.AudioSparkline = api;
  }
})(typeof window !== "undefined" ? window : null);
