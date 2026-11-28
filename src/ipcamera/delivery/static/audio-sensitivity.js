// Shared mapping between the friendly 0..100% audio sensitivity slider and dBFS values, so the
// live dashboard and the settings page show and save exactly the same thing.
(function () {
  "use strict";

  // Hold a locally previewed threshold this long after the last slider move, so live telemetry
  // (which still reports the previously saved value) does not yank the marker back mid-drag.
  const PREVIEW_HOLD_MS = 2500;
  const AUTO_MIN_MARGIN_DB = 4;
  const AUTO_LOUD_THRESHOLD_DBFS = -15;

  /** Friendly name for a sensitivity percentage. */
  function describeSensitivity(pct) {
    if (pct < 25) return "Laag (alleen harde geluiden)";
    if (pct < 50) return "Rustig (minder snel aanslaan)";
    if (pct <= 70) return "Normaal (gebalanceerd)";
    if (pct <= 85) return "Hoog (ook zachte geluiden)";
    return "Maximaal (ook heel zacht geluid)";
  }

  /** First word of the friendly name, for compact readouts ("Normaal"). */
  function shortSensitivity(pct) {
    return describeSensitivity(pct).split(" ")[0];
  }

  // The slider runs like the level meter below it: left = soft sounds count, right = only loud
  // sounds. Its position is therefore the inverse of the stored sensitivity percentage.
  /** Slider position (0 = soft .. 100 = loud only) -> stored sensitivity percentage. */
  function sliderToSensitivity(position) {
    return 100 - Number(position);
  }

  /** Stored sensitivity percentage -> slider position. */
  function sensitivityToSlider(pct) {
    return 100 - Number(pct);
  }

  /** Friendly name for a measured room level. */
  function describeRoomLevel(dbfs) {
    if (dbfs <= -65) return "Erg stil";
    if (dbfs <= -50) return "Rustig achtergrondgeluid";
    if (dbfs <= -36) return "Normaal kamergeluid";
    if (dbfs <= -22) return "Duidelijk geluid / spraak";
    return "Hard geluid";
  }

  /** Manual threshold (-60 dBFS very sensitive .. -15 dBFS strict) -> 0..100%. */
  function dbfsToManualSensitivity(dbfs) {
    return Math.max(0, Math.min(100, Math.round(((Number(dbfs) + 15) / -45) * 100)));
  }

  /** 0..100% -> manual threshold in dBFS. */
  function manualSensitivityToDbfs(pct) {
    return Math.round(-15 - (Number(pct) / 100) * 45);
  }

  /** AI noise floor that accompanies a manual threshold. */
  function manualNoiseFloorDbfs(thresholdDbfs) {
    return Math.max(-80, Math.min(-20, thresholdDbfs - 15));
  }

  /** AI confidence that accompanies an auto-mode sensitivity. */
  function autoAiConfidence(pct) {
    return Number((0.65 - (Number(pct) / 100) * 0.4).toFixed(2));
  }

  /** Mirrors domain/trigger.py: from just above the room (100%) to only loud sound (0%). */
  function autoThresholdDbfs(ambientDbfs, pct) {
    if (ambientDbfs == null) return null;
    const mostSensitive = ambientDbfs + AUTO_MIN_MARGIN_DB;
    const strictness = (1 - Number(pct) / 100) ** 2;
    const span = Math.max(0, AUTO_LOUD_THRESHOLD_DBFS - mostSensitive);
    return Math.round((mostSensitive + strictness * span) * 10) / 10;
  }

  /** Sensitivity percentage the slider should show for a trigger config. */
  function sensitivityForTrigger(trig) {
    return trig.auto_threshold
      ? Number(trig.sensitivity_pct ?? 60)
      : dbfsToManualSensitivity(trig.threshold_dbfs);
  }

  /** Threshold that a slider position produces, or null when auto mode has no ambient yet. */
  function previewThresholdDbfs(isAuto, pct, ambientDbfs) {
    return isAuto ? autoThresholdDbfs(ambientDbfs, pct) : manualSensitivityToDbfs(pct);
  }

  /** PATCH body fields for a slider position, identical on every page. */
  function triggerPatchForSensitivity(isAuto, pct) {
    if (isAuto) return { sensitivity_pct: pct, ai_min_confidence: autoAiConfidence(pct) };
    const threshold = manualSensitivityToDbfs(pct);
    return { threshold_dbfs: threshold, ai_noise_floor_dbfs: manualNoiseFloorDbfs(threshold) };
  }

  /** Tracks per-camera slider previews that temporarily win over live telemetry. */
  function createPreviewHold(now = () => performance.now()) {
    const holds = new Map();
    return {
      set(cameraId, isAuto, pct) {
        holds.set(cameraId, { isAuto, pct, until: now() + PREVIEW_HOLD_MS });
      },
      /** Previewed threshold while the hold is active; otherwise the reported one. */
      resolve(cameraId, reportedDbfs, ambientDbfs) {
        const hold = holds.get(cameraId);
        if (!hold) return reportedDbfs;
        if (now() > hold.until) {
          holds.delete(cameraId);
          return reportedDbfs;
        }
        return previewThresholdDbfs(hold.isAuto, hold.pct, ambientDbfs) ?? reportedDbfs;
      },
    };
  }

  window.AudioSensitivity = {
    describeSensitivity,
    shortSensitivity,
    sliderToSensitivity,
    sensitivityToSlider,
    describeRoomLevel,
    dbfsToManualSensitivity,
    manualSensitivityToDbfs,
    autoAiConfidence,
    manualNoiseFloorDbfs,
    sensitivityForTrigger,
    previewThresholdDbfs,
    triggerPatchForSensitivity,
    createPreviewHold,
  };
})();
