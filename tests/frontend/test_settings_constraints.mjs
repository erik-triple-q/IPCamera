import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const {
  resolveVideoTriggerMode,
  computeAudioFieldStates,
  computeVisionFieldStates,
  computeOnvifFieldStates,
} = require("../../src/ipcamera/delivery/static/settings-constraints.js");

test("resolveVideoTriggerMode covers off, vision, onvif, and legacy both", () => {
  assert.equal(resolveVideoTriggerMode({ visionEnabled: false, onvifEnabled: false }), "off");
  assert.equal(resolveVideoTriggerMode({ visionEnabled: true, onvifEnabled: false }), "vision");
  assert.equal(resolveVideoTriggerMode({ visionEnabled: false, onvifEnabled: true }), "onvif");
  assert.equal(resolveVideoTriggerMode({ visionEnabled: true, onvifEnabled: true }), "both");
});

test("computeAudioFieldStates disables everything when camera audio_mode is off", () => {
  const s = computeAudioFieldStates({
    audioMode: "off",
    triggerMode: "ai_or_volume",
    autoThreshold: false,
    aiClasses: ["speech"],
    vadEnabled: true,
    extendOnRetrigger: true,
  });

  assert.equal(s.allDisabled, true);
  assert.ok(typeof s.cameraAudioOffReason === "string" && s.cameraAudioOffReason.length > 0);
  for (const key of [
    "thresholdDbfs",
    "aiNoiseFloorDbfs",
    "aiMinConfidence",
    "vadEnabled",
    "vadThreshold",
    "extendTailSeconds",
    "maxDurationSeconds",
  ]) {
    assert.equal(s[key].disabled, true, `${key} should be disabled when audioMode is off`);
    assert.equal(s[key].reason, s.cameraAudioOffReason);
  }
});

test("computeAudioFieldStates switches between auto presets and manual slider", () => {
  const auto = computeAudioFieldStates({
    audioMode: "auto",
    triggerMode: "ai_or_volume",
    autoThreshold: true,
    aiClasses: [],
    vadEnabled: false,
    extendOnRetrigger: true,
  });
  assert.equal(auto.allDisabled, false);
  assert.equal(auto.cameraAudioOffReason, null);
  assert.equal(auto.showAutoPresets, true);
  assert.equal(auto.showManualSlider, false);
  assert.equal(auto.thresholdDbfs.disabled, true);
  assert.ok(auto.thresholdDbfs.reason);
  assert.equal(auto.aiNoiseFloorDbfs.disabled, true);
  assert.ok(auto.aiNoiseFloorDbfs.reason);
  assert.equal(auto.aiMinConfidence.disabled, false);

  const manualBoth = computeAudioFieldStates({
    audioMode: "auto",
    triggerMode: "ai_or_volume",
    autoThreshold: false,
    aiClasses: [],
    vadEnabled: false,
    extendOnRetrigger: true,
  });
  assert.equal(manualBoth.showAutoPresets, false);
  assert.equal(manualBoth.showManualSlider, true);
  assert.equal(manualBoth.thresholdDbfs.disabled, false);
  assert.equal(manualBoth.aiNoiseFloorDbfs.disabled, false);
  assert.equal(manualBoth.aiMinConfidence.disabled, false);
});

test("computeAudioFieldStates respects volume vs ai trigger modes in manual mode", () => {
  const volume = computeAudioFieldStates({
    audioMode: "auto",
    triggerMode: "volume",
    autoThreshold: false,
    aiClasses: [],
    vadEnabled: true,
    extendOnRetrigger: true,
  });
  assert.equal(volume.thresholdDbfs.disabled, false);
  assert.equal(volume.aiNoiseFloorDbfs.disabled, true);
  assert.ok(volume.aiNoiseFloorDbfs.reason);
  assert.equal(volume.aiMinConfidence.disabled, true);
  assert.ok(volume.aiMinConfidence.reason);
  assert.equal(volume.vadEnabled.disabled, false);
  assert.equal(volume.vadThreshold.disabled, false);

  const ai = computeAudioFieldStates({
    audioMode: "auto",
    triggerMode: "ai",
    autoThreshold: false,
    aiClasses: ["dog"],
    vadEnabled: true,
    extendOnRetrigger: true,
  });
  assert.equal(ai.thresholdDbfs.disabled, true);
  assert.ok(ai.thresholdDbfs.reason);
  assert.equal(ai.aiNoiseFloorDbfs.disabled, false);
  assert.equal(ai.aiMinConfidence.disabled, false);
  assert.equal(ai.vadEnabled.disabled, true);
  assert.ok(ai.vadEnabled.reason);
  assert.equal(ai.vadThreshold.disabled, true);
  assert.ok(ai.vadThreshold.reason);
});

test("computeAudioFieldStates allows VAD when aiClasses is empty or contains speech", () => {
  const emptyClasses = computeAudioFieldStates({
    audioMode: "auto",
    triggerMode: "ai",
    autoThreshold: true,
    aiClasses: [],
    vadEnabled: false,
    extendOnRetrigger: false,
  });
  assert.equal(emptyClasses.vadEnabled.disabled, false);
  assert.equal(emptyClasses.vadThreshold.disabled, true);
  assert.ok(emptyClasses.vadThreshold.reason);
  assert.equal(emptyClasses.extendTailSeconds.disabled, true);
  assert.equal(emptyClasses.maxDurationSeconds.disabled, true);

  const withSpeech = computeAudioFieldStates({
    audioMode: "auto",
    triggerMode: "ai",
    autoThreshold: true,
    aiClasses: ["dog", "speech"],
    vadEnabled: true,
    extendOnRetrigger: true,
  });
  assert.equal(withSpeech.vadEnabled.disabled, false);
  assert.equal(withSpeech.vadThreshold.disabled, false);
  assert.equal(withSpeech.extendTailSeconds.disabled, false);
  assert.equal(withSpeech.maxDurationSeconds.disabled, false);
});

test("computeVisionFieldStates enforces recordOnDetect and extendOnRetrigger dependencies", () => {
  const noRecord = computeVisionFieldStates({
    enabled: true,
    recordOnDetect: false,
    extendOnRetrigger: true,
  });
  for (const key of [
    "durationPresets",
    "extendOnRetrigger",
    "recordDurationSeconds",
    "extendTailSeconds",
    "maxDurationSeconds",
  ]) {
    assert.equal(noRecord[key].disabled, true, `${key} should be disabled without recordOnDetect`);
    assert.ok(noRecord[key].reason);
  }

  const noExtend = computeVisionFieldStates({
    enabled: true,
    recordOnDetect: true,
    extendOnRetrigger: false,
  });
  assert.equal(noExtend.durationPresets.disabled, false);
  assert.equal(noExtend.extendOnRetrigger.disabled, false);
  assert.equal(noExtend.recordDurationSeconds.disabled, false);
  assert.equal(noExtend.extendTailSeconds.disabled, true);
  assert.ok(noExtend.extendTailSeconds.reason);
  assert.equal(noExtend.maxDurationSeconds.disabled, true);
  assert.ok(noExtend.maxDurationSeconds.reason);

  const full = computeVisionFieldStates({
    enabled: true,
    recordOnDetect: true,
    extendOnRetrigger: true,
  });
  for (const key of [
    "durationPresets",
    "extendOnRetrigger",
    "recordDurationSeconds",
    "extendTailSeconds",
    "maxDurationSeconds",
  ]) {
    assert.equal(full[key].disabled, false);
    assert.equal(full[key].reason, null);
  }
});

test("computeOnvifFieldStates disables tail and max duration when extendOnRetrigger is off", () => {
  const noExtend = computeOnvifFieldStates({ enabled: true, extendOnRetrigger: false });
  assert.equal(noExtend.extendTailSeconds.disabled, true);
  assert.ok(noExtend.extendTailSeconds.reason);
  assert.equal(noExtend.maxDurationSeconds.disabled, true);
  assert.ok(noExtend.maxDurationSeconds.reason);

  const full = computeOnvifFieldStates({ enabled: true, extendOnRetrigger: true });
  assert.equal(full.extendTailSeconds.disabled, false);
  assert.equal(full.extendTailSeconds.reason, null);
  assert.equal(full.maxDurationSeconds.disabled, false);
  assert.equal(full.maxDurationSeconds.reason, null);
});
