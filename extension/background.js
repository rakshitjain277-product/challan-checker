// Opens EPFO / ESIC in a background tab of the user's own browser, hands the captcha image to
// Challan Check, and types the user's answer into the real page. It never solves a captcha.

const PORTALS = {
  epfo: "https://unifiedportal-emp.epfindia.gov.in/publicPortal/no-auth/misReport/home/loadSearchTrrnHome",
  esic: "https://portal.esic.gov.in/ESICInsurance1/RevenueOne/MonthlyContribution/eChallan.aspx"
};
const sessions = new Map(); // session id -> { portal, key, tabId }

function fail(code, message) { const e = new Error(message); e.code = code; return e; }

function waitForLoad(tabId, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { chrome.tabs.onUpdated.removeListener(onUpd); reject(fail("portal_unreachable", "The government website took too long to load.")); }, timeoutMs);
    function onUpd(id, info) {
      if (id === tabId && info.status === "complete") { clearTimeout(timer); chrome.tabs.onUpdated.removeListener(onUpd); resolve(); }
    }
    chrome.tabs.onUpdated.addListener(onUpd);
  });
}

async function run(tabId, func, args = [], world = "ISOLATED") {
  const [res] = await chrome.scripting.executeScript({ target: { tabId }, func, args, world });
  return res ? res.result : undefined;
}

/* ---------- functions injected into the government page ---------- */

// Fill the TRRN / employer code and return the captcha image as a data URL
function pageStart(portal, key) {
  const ids = portal === "epfo" ? { key: "txtTrrn", img: "capImg" } : { key: "CtrlTxtBxEmprCdOrIPNo", img: "img1" };
  const input = document.getElementById(ids.key), img = document.getElementById(ids.img);
  if (!input || !img) return { error: { code: "portal_changed", message: "The " + portal.toUpperCase() + " page has changed; its search form was not found." } };
  input.value = key;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  return new Promise((resolve) => {
    const grab = () => {
      try {
        const c = document.createElement("canvas");
        c.width = img.naturalWidth; c.height = img.naturalHeight;
        c.getContext("2d").drawImage(img, 0, 0);
        resolve({ image: c.toDataURL("image/png") });
      } catch (e) { resolve({ error: { code: "captcha_unreadable", message: "Couldn’t copy the captcha image: " + e.message } }); }
    };
    if (img.complete && img.naturalWidth) grab();
    else { img.addEventListener("load", grab, { once: true }); setTimeout(grab, 5000); }
  });
}

// EPFO: type the captcha, press Search (the page's own script runs the search), read the result
function epfoSubmit(answer) {
  return new Promise((resolve) => {
    let alerted = null;
    window.alert = (m) => { alerted = String(m); };
    const box = document.getElementById("tablecontainer");
    const before = box ? box.innerHTML : "";
    document.getElementById("txtCaptcha").value = answer;
    document.getElementById("btnFilter").click();
    const started = Date.now();
    const tick = () => {
      const now = box ? box.innerHTML : "";
      const text = box ? box.innerText : "";
      if (alerted) return resolve({ error: { code: "portal_refused", message: "EPFO said: " + alerted } });
      if (/valid captcha/i.test(text)) return resolve({ error: { code: "captcha_wrong", message: "EPFO says the captcha was wrong. Load a new captcha and try again." } });
      if (now !== before && /Challan Status/i.test(text)) {
        const pairs = {};
        box.querySelectorAll("tr").forEach((tr) => {
          const cells = tr.querySelectorAll("td,th");
          if (cells.length >= 2) pairs[cells[0].innerText.trim()] = cells[1].innerText.trim();
        });
        return resolve({ result: { pairs } });
      }
      // No challan behind this TRRN: a real answer (the challan is pending), not an error
      if (now !== before && /no details found|no record|invalid trrn|does not exist/i.test(text)) return resolve({ result: { notFound: true, message: text.trim().slice(0, 200) } });
      if (now !== before && text.trim() && Date.now() - started > 3000) return resolve({ error: { code: "unexpected_reply", message: "EPFO answered: " + text.trim().slice(0, 200) } });
      if (Date.now() - started > 25000) return resolve({ error: { code: "portal_unreachable", message: "EPFO didn’t answer in time. Load a new captcha and try again." } });
      setTimeout(tick, 300);
    };
    tick();
  });
}

// ESIC: type the captcha and press Search (the page reloads with the answer)
function esicPress(answer) {
  document.getElementById("txtChallanCaptcha").value = answer;
  document.getElementById("CtrlBtnView").click();
  return true;
}

// ESIC: read the reloaded page
function esicRead() {
  const msg = (document.getElementById("lblChallanMessage") || {}).innerText || "";
  if (/captcha/i.test(msg)) return { error: { code: "captcha_wrong", message: "ESIC says the captcha was wrong. Load a new captcha and try again." } };
  const flat = document.body.innerText;
  const fm = /Factory Name\s*:?\s*(.+)/.exec(flat);
  const employer = fm ? fm[1].trim() : null;
  if (/No online Challan pending/i.test(flat)) return { result: { none: true, employer, message: msg.trim() || "No online Challan pending for the employer!" } };
  if (employer) {
    const body = flat.split("Employer Address").slice(1).join(" ").split("IP Address")[0].trim();
    return { result: { none: false, employer, pendingText: body.slice(0, 1500), message: msg.trim() } };
  }
  return { error: { code: "unexpected_reply", message: "ESIC answered: " + (msg || flat).trim().slice(0, 200) } };
}

/* ---------- requests from the Challan Check page ---------- */

async function start({ portal, key }) {
  if (!PORTALS[portal]) throw fail("bad_portal", "Unknown portal.");
  const tab = await chrome.tabs.create({ url: PORTALS[portal], active: false });
  try {
    await waitForLoad(tab.id);
    const r = await run(tab.id, pageStart, [portal, key]);
    if (!r || r.error) throw fail((r && r.error.code) || "portal_changed", (r && r.error.message) || "The page didn’t load as expected.");
    const session = crypto.randomUUID();
    sessions.set(session, { portal, key, tabId: tab.id });
    setTimeout(() => close(session), 4 * 60 * 1000); // captchas expire after a few minutes
    return { session, image: r.image };
  } catch (e) { chrome.tabs.remove(tab.id).catch(() => {}); throw e; }
}

async function submit({ session, captcha }) {
  const s = sessions.get(session);
  if (!s) throw fail("captcha_expired", "This captcha has expired. Load a new one.");
  sessions.delete(session);
  try {
    let r;
    if (s.portal === "epfo") {
      r = await run(s.tabId, epfoSubmit, [captcha], "MAIN");
    } else {
      const loaded = waitForLoad(s.tabId);
      await run(s.tabId, esicPress, [captcha]);
      await loaded;
      r = await run(s.tabId, esicRead);
    }
    if (!r || r.error) throw fail((r && r.error.code) || "unexpected_reply", (r && r.error.message) || "No answer from the website.");
    return { portal: s.portal, key: s.key, result: r.result };
  } finally {
    chrome.tabs.remove(s.tabId).catch(() => {});
  }
}

function close(session) {
  const s = sessions.get(session);
  if (s) { sessions.delete(session); chrome.tabs.remove(s.tabId).catch(() => {}); }
}

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  const handler = { start, submit, cancel: async (p) => close(p.session) }[msg.type];
  if (!handler) { reply({ ok: false, error: { code: "bad_request", message: "Unknown request." } }); return; }
  handler(msg.payload || {})
    .then((data) => reply({ ok: true, data }))
    .catch((e) => reply({ ok: false, error: { code: e.code || "extension_error", message: e.message } }));
  return true; // keep the channel open for the async reply
});
