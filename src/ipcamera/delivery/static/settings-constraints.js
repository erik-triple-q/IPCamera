// Pure dependency and mutual-exclusivity rules for the per-camera settings UI.
(function (root) {
  "use strict";

  const CAMERA_AUDIO_OFF_REASON =
    "Opname-audio staat uit op het tabblad Verbinding.";
  const AUTO_THRESHOLD_REASON =
    "Automatische gevoeligheid staat aan — kies Handmatig voor een vaste grens.";
  const VOLUME_MODE_REASON =
    "Alleen actief in modus Slimme herkenning of Slim + hard geluid.";
  const AI_MODE_REASON =
    "In modus Slimme herkenning worden alleen AI-drempels gebruikt.";
  const NO_SPEECH_CLASS_REASON =
    "Voeg Spraak toe aan de geselecteerde geluiden (of laat alles open) om VAD te gebruiken.";
  const VAD_OFF_REASON = "Zet Silero VAD eerst aan.";
  const EXTEND_OFF_REASON = "Zet 'Blijf doorfilmen' eerst aan.";
  const RECORD_OFF_REASON = "Zet 'Start opname zodra iets in beeld komt' eerst aan.";

  function state(disabled, reason = null) {
    return { disabled: Boolean(disabled), reason: disabled ? reason : null };
  }

  /**
   * Maps the server's vision/onvif booleans to the 3-card radio selector
   * (or "both" when a legacy config still has both active).
   */
  function resolveVideoTriggerMode({ visionEnabled = false, onvifEnabled = false } = {}) {
    if (visionEnabled && onvifEnabled) return "both";
    if (visionEnabled) return "vision";
    if (onvifEnabled) return "onvif";
    return "off";
  }

  /** Computes enabled/disabled states and visibility flags for the Geluid tab. */
  function computeAudioFieldStates({
    audioMode = "auto",
    triggerMode = "ai_or_volume",
    autoThreshold = true,
    aiClasses = [],
    vadEnabled = false,
    extendOnRetrigger = true,
  } = {}) {
    const isCameraAudioOff = audioMode === "off";
    const isAuto = Boolean(autoThreshold);
    const showAutoPresets = isAuto;
    const showManualSlider = !isAuto;

    if (isCameraAudioOff) {
      const off = () => state(true, CAMERA_AUDIO_OFF_REASON);
      return {
        allDisabled: true,
        cameraAudioOffReason: CAMERA_AUDIO_OFF_REASON,
        showAutoPresets,
        showManualSlider,
        thresholdDbfs: off(),
        aiNoiseFloorDbfs: off(),
        aiMinConfidence: off(),
        vadEnabled: off(),
        vadThreshold: off(),
        extendTailSeconds: off(),
        maxDurationSeconds: off(),
      };
    }

    const thresholdDbfs = isAuto
      ? state(true, AUTO_THRESHOLD_REASON)
      : triggerMode === "ai"
        ? state(true, AI_MODE_REASON)
        : state(false);

    const aiNoiseFloorDbfs = isAuto
      ? state(true, AUTO_THRESHOLD_REASON)
      : triggerMode === "volume"
        ? state(true, VOLUME_MODE_REASON)
        : state(false);

    const aiMinConfidence =
      triggerMode === "volume" ? state(true, VOLUME_MODE_REASON) : state(false);

    const classes = Array.isArray(aiClasses) ? aiClasses : [];
    const vadBlockedByClasses =
      triggerMode === "ai" && classes.length > 0 && !classes.includes("speech");
    const vadEnabledState = vadBlockedByClasses
      ? state(true, NO_SPEECH_CLASS_REASON)
      : state(false);

    const vadThreshold = vadEnabledState.disabled
      ? state(true, vadEnabledState.reason)
      : !vadEnabled
        ? state(true, VAD_OFF_REASON)
        : state(false);

    const extendTailSeconds = !extendOnRetrigger
      ? state(true, EXTEND_OFF_REASON)
      : state(false);
    const maxDurationSeconds = !extendOnRetrigger
      ? state(true, EXTEND_OFF_REASON)
      : state(false);

    return {
      allDisabled: false,
      cameraAudioOffReason: null,
      showAutoPresets,
      showManualSlider,
      thresholdDbfs,
      aiNoiseFloorDbfs,
      aiMinConfidence,
      vadEnabled: vadEnabledState,
      vadThreshold,
      extendTailSeconds,
      maxDurationSeconds,
    };
  }

  /** Computes enabled/disabled states for YOLO vision controls. */
  function computeVisionFieldStates({
    enabled = false,
    recordOnDetect = true,
    extendOnRetrigger = true,
  } = {}) {
    const canRecord = Boolean(recordOnDetect);
    const canExtend = canRecord && Boolean(extendOnRetrigger);
    return {
      enabled: Boolean(enabled),
      durationPresets: canRecord ? state(false) : state(true, RECORD_OFF_REASON),
      extendOnRetrigger: canRecord ? state(false) : state(true, RECORD_OFF_REASON),
      recordDurationSeconds: canRecord ? state(false) : state(true, RECORD_OFF_REASON),
      extendTailSeconds: !canRecord
        ? state(true, RECORD_OFF_REASON)
        : !canExtend
          ? state(true, EXTEND_OFF_REASON)
          : state(false),
      maxDurationSeconds: !canRecord
        ? state(true, RECORD_OFF_REASON)
        : !canExtend
          ? state(true, EXTEND_OFF_REASON)
          : state(false),
    };
  }

  /** Computes enabled/disabled states for ONVIF event controls. */
  function computeOnvifFieldStates({ enabled = false, extendOnRetrigger = true } = {}) {
    const canExtend = Boolean(extendOnRetrigger);
    return {
      enabled: Boolean(enabled),
      extendTailSeconds: canExtend ? state(false) : state(true, EXTEND_OFF_REASON),
      maxDurationSeconds: canExtend ? state(false) : state(true, EXTEND_OFF_REASON),
    };
  }

  const api = {
    resolveVideoTriggerMode,
    computeAudioFieldStates,
    computeVisionFieldStates,
    computeOnvifFieldStates,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.SettingsConstraints = api;
  }
})(typeof window !== "undefined" ? window : null);
