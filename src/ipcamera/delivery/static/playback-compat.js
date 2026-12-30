// Pure cross-browser codec, live fallback, recording retry, and share-size helpers.
(function (root) {
  "use strict";

  const MAX_SHARE_FILE_BYTES = 35 * 1024 * 1024;
  const LONG_CLIP_STREAM_SECONDS = 120;

  function isAppleWebKit(ua, platform, maxTouchPoints) {
    const agent = String(ua || "");
    if (/iPhone|iPad|iPod/i.test(agent)) return true;
    if (platform === "MacIntel" && Number(maxTouchPoints || 0) > 1) return true;
    return /^((?!chrome|android|crios|fxios|edgios|edg).)*safari/i.test(agent);
  }

  function isMobileDevice({
    ua = "",
    platform = "",
    maxTouchPoints = 0,
    userAgentDataMobile = false,
    coarsePointer = false,
  } = {}) {
    if (userAgentDataMobile === true) return true;
    if (/Android|iPhone|iPad|iPod|Mobile/i.test(String(ua || ""))) return true;
    if (platform === "MacIntel" && Number(maxTouchPoints || 0) > 1) return true;
    return Boolean(coarsePointer);
  }

  function filterMseCodecs(supportedCodecs, { allowHevc = true } = {}) {
    const list = Array.isArray(supportedCodecs) ? supportedCodecs : [];
    if (allowHevc) return [...list];
    return list.filter((codec) => {
      const lower = String(codec || "").toLowerCase();
      return !lower.startsWith("hvc1.") && !lower.startsWith("hev1.");
    });
  }

  function nextLiveFallback({
    transport = "mse",
    allowHevc = true,
    hasH264Mse = false,
    isAppleWebKit: appleWebKit = false,
  } = {}) {
    if (transport === "mse") {
      if (allowHevc && hasH264Mse) {
        return { transport: "mse", allowHevc: false };
      }
      return { transport: appleWebKit ? "hls" : "fmp4", allowHevc: false };
    }
    return null;
  }

  function nextRecordingFallback({
    currentUrl = "",
    clip = null,
    canPlayHevc = true,
    forceH264 = false,
    isAppleWebKit: appleWebKit = false,
    retriedCompat = false,
  } = {}) {
    if (!clip || !clip.video_url) return null;
    const url = String(currentUrl || "");
    const compatUrl = `${clip.video_url}?compat=1`;
    const compatLabel = "Opname omzetten naar H.264…";

    if (url.includes("/hls/index.m3u8")) {
      const fallbackUrl = !canPlayHevc || forceH264 || retriedCompat ? compatUrl : clip.video_url;
      return { url: fallbackUrl, retriedCompat: true, label: compatLabel };
    }

    if (retriedCompat || url.includes("compat=1")) {
      return null;
    }

    if (appleWebKit && Number(clip.duration_seconds || 0) > LONG_CLIP_STREAM_SECONDS) {
      return {
        url: `/api/clips/${encodeURIComponent(clip.id)}/hls/index.m3u8`,
        retriedCompat: true,
        label: compatLabel,
      };
    }

    return { url: compatUrl, retriedCompat: true, label: compatLabel };
  }

  function canShareClipFile(fileSizeBytes, maxBytes = MAX_SHARE_FILE_BYTES) {
    const size = Number(fileSizeBytes);
    const limit = Number(maxBytes);
    return Number.isFinite(size) && Number.isFinite(limit) && size > 0 && size <= limit;
  }

  const api = {
    MAX_SHARE_FILE_BYTES,
    LONG_CLIP_STREAM_SECONDS,
    isAppleWebKit,
    isMobileDevice,
    filterMseCodecs,
    nextLiveFallback,
    nextRecordingFallback,
    canShareClipFile,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.PlaybackCompat = api;
  }
})(typeof window !== "undefined" ? window : null);
