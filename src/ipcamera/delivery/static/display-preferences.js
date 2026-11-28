// Per-device display preferences, kept in browser storage. When storage is
// unavailable (private window, blocked site data) the defaults apply.
(function () {
  "use strict";

  const EQUAL_TILES_KEY = "ipcamera.display.equalTiles";

  /** True when live tiles should use a uniform 16:9 box instead of the stream's own ratio. */
  function readEqualTiles() {
    try {
      return localStorage.getItem(EQUAL_TILES_KEY) === "1";
    } catch {
      return false;
    }
  }

  /** Store the preference; returns false when the browser refuses to persist it. */
  function writeEqualTiles(enabled) {
    try {
      if (enabled) {
        localStorage.setItem(EQUAL_TILES_KEY, "1");
      } else {
        localStorage.removeItem(EQUAL_TILES_KEY);
      }
      return true;
    } catch {
      return false;
    }
  }

  window.DisplayPreferences = { readEqualTiles, writeEqualTiles };
})();
