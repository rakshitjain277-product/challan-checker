// Runs on the Challan Check page. Passes requests between the page and the extension.
(function () {
  const VERSION = chrome.runtime.getManifest().version;
  // A page opened as a file has no origin postMessage can target ("null" or "file://"); the page itself checks ev.source
  const ORIGIN = /^https?:/.test(window.location.origin) ? window.location.origin : "*";

  window.addEventListener("message", (ev) => {
    if (ev.source !== window || !ev.data || ev.data.cc !== "req") return;
    const { id, type, payload } = ev.data;
    if (type === "ping") {
      window.postMessage({ cc: "res", id, ok: true, data: { version: VERSION } }, ORIGIN);
      return;
    }
    chrome.runtime.sendMessage({ type, payload }, (res) => {
      const err = chrome.runtime.lastError;
      const reply = err ? { ok: false, error: { code: "extension_error", message: err.message } } : res;
      window.postMessage(Object.assign({ cc: "res", id }, reply), ORIGIN);
    });
  });

  // Let the page know the helper is installed without waiting for a ping
  window.postMessage({ cc: "hello", version: VERSION }, ORIGIN);
})();
