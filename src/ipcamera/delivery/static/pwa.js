/* Registers the IPCamera Service Worker and surfaces an optional Install button. */
(() => {
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    });
  }

  let deferredPrompt = null;
  let installBtn = null;

  function ensureInstallButton() {
    if (installBtn) return installBtn;
    const topbarRight = document.querySelector(".topbar-right");
    if (!topbarRight) return null;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-secondary btn-install-pwa";
    btn.textContent = "Installeer app";
    btn.title = "Voeg IPCamera toe als app";
    btn.addEventListener("click", async () => {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      await deferredPrompt.userChoice.catch(() => {});
      deferredPrompt = null;
      btn.remove();
      installBtn = null;
    });
    topbarRight.prepend(btn);
    installBtn = btn;
    return btn;
  }

  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    deferredPrompt = event;
    ensureInstallButton();
  });

  window.addEventListener("appinstalled", () => {
    deferredPrompt = null;
    if (installBtn) {
      installBtn.remove();
      installBtn = null;
    }
  });
})();
