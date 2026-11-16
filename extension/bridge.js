// Runs on the Challan Check page. Passes requests between the page and the extension.
(function () {
  const VERSION = chrome.runtime.getManifest().version;

  window.addEventListener("message", (ev) => {
    if (ev.source !== window || !ev.data || ev.data.cc !== "req") return;
    const { id, type, payload } = ev.data;
    if (type === "ping") {
      window.postMessage({ cc: "res", id, ok: true, data: { version: VERSION } }, window.location.origin);
      return;
    }
    chrome.runtime.sendMessage({ type, payload }, (res) => {
      const err = chrome.runtime.lastError;
      const reply = err ? { ok: false, error: { code: "extension_error", message: err.message } } : res;
      window.postMessage(Object.assign({ cc: "res", id }, reply), window.location.origin);
    });
  });

  // Let the page know the helper is installed without waiting for a ping
  window.postMessage({ cc: "hello", version: VERSION }, window.location.origin);
})();
