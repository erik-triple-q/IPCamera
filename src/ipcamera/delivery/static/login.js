(function () {
  "use strict";
  if (new URLSearchParams(location.search).get("error") === "1") {
    const el = document.getElementById("login-error");
    if (el) el.classList.remove("hidden");
  }
})();
