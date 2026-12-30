import assert from "node:assert/strict";
import test from "node:test";
import compat from "../../src/ipcamera/delivery/static/playback-compat.js";

const UA_IOS_SAFARI =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1";
const UA_MAC_SAFARI =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";
const UA_MAC_CHROME =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const UA_LINUX_FIREFOX =
  "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0";
const UA_ANDROID_CHROME =
  "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";
const UA_IOS_CHROME =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.0.0 Mobile/15E148 Safari/604.1";

test("isAppleWebKit distinguishes Safari/iOS WebKit from Chromium/Firefox", () => {
  assert.equal(compat.isAppleWebKit(UA_IOS_SAFARI, "iPhone", 5), true);
  assert.equal(compat.isAppleWebKit(UA_MAC_CHROME, "MacIntel", 5), true); // iPadOS desktop UA
  assert.equal(compat.isAppleWebKit(UA_MAC_SAFARI, "MacIntel", 0), true);
  assert.equal(compat.isAppleWebKit(UA_MAC_CHROME, "MacIntel", 0), false);
  assert.equal(compat.isAppleWebKit(UA_IOS_CHROME, "iPhone", 5), true); // iOS WebKit engine
  assert.equal(compat.isAppleWebKit(UA_LINUX_FIREFOX, "Linux x86_64", 0), false);
  assert.equal(compat.isAppleWebKit(UA_ANDROID_CHROME, "Linux armv8l", 5), false);
});

test("isMobileDevice detects phones, iPadOS touch, and coarse pointers", () => {
  assert.equal(compat.isMobileDevice({ ua: UA_ANDROID_CHROME }), true);
  assert.equal(
    compat.isMobileDevice({ ua: UA_MAC_CHROME, platform: "MacIntel", maxTouchPoints: 5 }),
    true,
  );
  assert.equal(compat.isMobileDevice({ ua: UA_LINUX_FIREFOX, coarsePointer: true }), true);
  assert.equal(compat.isMobileDevice({ ua: UA_LINUX_FIREFOX, userAgentDataMobile: true }), true);
  assert.equal(
    compat.isMobileDevice({ ua: UA_MAC_SAFARI, platform: "MacIntel", maxTouchPoints: 0 }),
    false,
  );
});

test("filterMseCodecs strips HEVC codecs only when allowHevc is false", () => {
  const all = ["avc1.640029", "hvc1.1.6.L153.B0", "hev1.1.6.L153.B0", "mp4a.40.2", "opus"];
  assert.deepEqual(compat.filterMseCodecs(all, { allowHevc: true }), all);
  assert.deepEqual(compat.filterMseCodecs(all, { allowHevc: false }), [
    "avc1.640029",
    "mp4a.40.2",
    "opus",
  ]);
});

test("nextLiveFallback downgrades HEVC MSE -> H.264 MSE -> HLS (WebKit) or fMP4 (non-WebKit)", () => {
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: true,
      hasH264Mse: true,
      isAppleWebKit: false,
    }),
    { transport: "mse", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: false,
      hasH264Mse: true,
      isAppleWebKit: false,
    }),
    { transport: "fmp4", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: false,
      hasH264Mse: true,
      isAppleWebKit: true,
    }),
    { transport: "hls", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: true,
      hasH264Mse: false,
      isAppleWebKit: true,
    }),
    { transport: "hls", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: true,
      hasH264Mse: false,
      isAppleWebKit: false,
    }),
    { transport: "fmp4", allowHevc: false },
  );
  assert.equal(
    compat.nextLiveFallback({
      transport: "fmp4",
      allowHevc: false,
      hasH264Mse: false,
      isAppleWebKit: false,
    }),
    null,
  );
});

test("nextRecordingFallback retries once with compat or HLS and never loops", () => {
  const shortClip = { id: "c1", video_url: "/api/clips/c1/video", duration_seconds: 30 };
  const longClip = { id: "c2", video_url: "/api/clips/c2/video", duration_seconds: 240 };

  assert.deepEqual(
    compat.nextRecordingFallback({
      currentUrl: shortClip.video_url,
      clip: shortClip,
      canPlayHevc: true,
      forceH264: false,
      isAppleWebKit: false,
      retriedCompat: false,
    }),
    {
      url: "/api/clips/c1/video?compat=1",
      retriedCompat: true,
      label: "Opname omzetten naar H.264…",
    },
  );
  assert.deepEqual(
    compat.nextRecordingFallback({
      currentUrl: longClip.video_url,
      clip: longClip,
      canPlayHevc: true,
      forceH264: false,
      isAppleWebKit: true,
      retriedCompat: false,
    }),
    {
      url: "/api/clips/c2/hls/index.m3u8",
      retriedCompat: true,
      label: "Opname omzetten naar H.264…",
    },
  );
  assert.deepEqual(
    compat.nextRecordingFallback({
      currentUrl: "/api/clips/c2/hls/index.m3u8",
      clip: longClip,
      canPlayHevc: true,
      forceH264: false,
      isAppleWebKit: true,
      retriedCompat: true,
    }),
    {
      url: "/api/clips/c2/video?compat=1",
      retriedCompat: true,
      label: "Opname omzetten naar H.264…",
    },
  );
  assert.equal(
    compat.nextRecordingFallback({
      currentUrl: "/api/clips/c1/video?compat=1",
      clip: shortClip,
      canPlayHevc: false,
      forceH264: false,
      isAppleWebKit: false,
      retriedCompat: true,
    }),
    null,
  );
});

test("canShareClipFile enforces 35 MiB cap and positive finite sizes", () => {
  const cap = 35 * 1024 * 1024;
  assert.equal(compat.MAX_SHARE_FILE_BYTES, cap);
  assert.equal(compat.canShareClipFile(0), false);
  assert.equal(compat.canShareClipFile(-10), false);
  assert.equal(compat.canShareClipFile(Number.NaN), false);
  assert.equal(compat.canShareClipFile(10 * 1024 * 1024), true);
  assert.equal(compat.canShareClipFile(cap), true);
  assert.equal(compat.canShareClipFile(cap + 1), false);
});
