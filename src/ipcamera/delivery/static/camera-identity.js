// Shared camera identity helpers: the small, muted device label (e.g. "Acme Bullet-4MP")
// shown next to the user-chosen display title on every page.
(function () {
  "use strict";

  function capitalize(word) {
    const text = String(word || "").trim();
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
  }

  function cameraDisplayTitle(cam) {
    return (cam && (cam.title || cam.name || cam.id)) || "";
  }

  /** Device label for a camera, or "" when it would only repeat the title. */
  function cameraDeviceLabel(cam) {
    if (!cam) return "";
    const title = cameraDisplayTitle(cam).trim().toLowerCase();
    const vendorModel = [capitalize(cam.vendor), cam.model].filter(Boolean).join(" ").trim();
    const candidates = [cam.name, vendorModel, cam.id];
    for (const candidate of candidates) {
      const label = String(candidate || "").trim();
      if (label && label.toLowerCase() !== title) return label;
    }
    return "";
  }

  function escapeText(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /** Escaped markup for the device tag; `id` is optional for live updates. */
  function cameraDeviceTagHtml(cam, id = "") {
    const idAttr = id ? ` id="${escapeText(id)}"` : "";
    const label = escapeText(cameraDeviceLabel(cam));
    return `<span class="cam-id-tag"${idAttr} translate="no" title="${label}">${label}</span>`;
  }

  window.cameraDisplayTitle = cameraDisplayTitle;
  window.cameraDeviceTagHtml = cameraDeviceTagHtml;
  window.cameraDeviceLabel = cameraDeviceLabel;
  window.escapeHtml = escapeText;
})();
