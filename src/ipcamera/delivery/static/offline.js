(function () {
  "use strict";
  const retryBtn = document.getElementById("retry-btn");
  if (retryBtn) {
    retryBtn.addEventListener("click", () => location.reload());
  }
  window.addEventListener("online", () => location.reload());
})();
