"""Relay the EPFO TRRN search and the ESIC e-Challan search for a person who solves the captcha.

The server opens the government page in its own session, hands the captcha image to the
user unchanged, and submits the user's answer in that same session. It never reads or
guesses a captcha itself.
"""
import base64
import html
import json
import re
import secrets
import threading
import time
import urllib.parse

import httpx

from .config import CAPTCHA_TTL_SECONDS, DATA_DIR

# The server identifies itself honestly; it does not pose as a browser
UA = {"User-Agent": "ChallanCheck/1.0 (Apollo Supply Chain statutory compliance check)", "Accept-Language": "en-GB,en;q=0.9"}
PAGE_HEADERS = {"Accept": "text/html"}
IMG_HEADERS = {"Accept": "image/*"}

EPFO_BASE = "https://unifiedportal-emp.epfindia.gov.in"
EPFO_HOME = EPFO_BASE + "/publicPortal/no-auth/misReport/home/loadSearchTrrnHome"
ESIC_PAGE = "https://portal.esic.gov.in/ESICInsurance1/RevenueOne/MonthlyContribution/eChallan.aspx"
ESIC_CAPTCHA = "https://portal.esic.gov.in/ESICInsurance1/ChallanHandler.ashx"


class PortalError(Exception):
    """A failure the user can act on; `code` drives the message in the UI."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


_sessions = {}
_lock = threading.Lock()


def _gc():
    cutoff = time.time()
    with _lock:
        for sid in [s for s, v in _sessions.items() if v["expires"] < cutoff]:
            _sessions.pop(sid)["client"].close()


def _text(fragment):
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", fragment, flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    # html.unescape turns &nbsp; into \xa0, which \s-style trimming below must also catch
    return re.sub(r"[ \t\r\f\v\xa0]+", " ", html.unescape(t)).strip()


def _norm(label):
    # "Total Amount (Rs.) :" -> "totalamountrs"
    return re.sub(r"[^a-z0-9]", "", label.lower())


def _save_reply(portal, page):
    # Keep a reply we couldn't read so the parser can be fixed against the real thing
    try:
        d = DATA_DIR / "portal-replies"
        d.mkdir(parents=True, exist_ok=True)
        (d / ("%s-%d.html" % (portal, int(time.time())))).write_text(page, encoding="utf-8")
    except OSError:
        pass


def _cells(page):
    return [_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", page, flags=re.S | re.I)]


def start(portal, key):
    """Open the portal, return (session id, captcha image as a data URL)."""
    _gc()
    client = httpx.Client(headers=UA, timeout=30, follow_redirects=True)
    try:
        if portal == "epfo":
            page = client.get(EPFO_HOME, headers=PAGE_HEADERS).text
            cap = re.search(r'src="([^"]*createCaptcha[^"]*)"', page)
            srch = re.search(r"fnSearchTrrnDetails\('([^']+)'", page)
            if not cap or not srch:
                raise PortalError("portal_changed", "The EPFO search page has changed; the captcha or search address was not found.")
            img = client.get(EPFO_BASE + html.unescape(cap.group(1)), headers=dict(IMG_HEADERS, Referer=EPFO_HOME))
            extra = {"search": EPFO_BASE + html.unescape(srch.group(1))}
        elif portal == "esic":
            page = client.get(ESIC_PAGE, headers=PAGE_HEADERS).text
            hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]+" value="([^"]*)"', page))
            if "__VIEWSTATE" not in hidden:
                raise PortalError("portal_changed", "The ESIC e-Challan page has changed; its form was not found.")
            img = client.get(ESIC_CAPTCHA, headers=dict(IMG_HEADERS, Referer=ESIC_PAGE))
            extra = {"hidden": hidden}
        else:
            raise PortalError("bad_portal", "Unknown portal.")
        img.raise_for_status()
    except httpx.HTTPError as e:
        client.close()
        raise PortalError("portal_unreachable", "Couldn’t reach the %s website (%s). Try again in a minute." % (portal.upper(), type(e).__name__))
    except PortalError:
        client.close()
        raise
    sid = secrets.token_urlsafe(16)
    with _lock:
        _sessions[sid] = {"portal": portal, "key": key, "client": client, "extra": extra, "expires": time.time() + CAPTCHA_TTL_SECONDS}
    ctype = img.headers.get("content-type", "image/png").split(";")[0]
    return sid, "data:%s;base64,%s" % (ctype, base64.b64encode(img.content).decode())


def submit(sid, answer):
    """Send the user's captcha answer. Returns the parsed portal result (dict)."""
    with _lock:
        s = _sessions.pop(sid, None)
    if not s:
        raise PortalError("captcha_expired", "This captcha has expired. Load a new one.")
    client = s["client"]
    try:
        if s["portal"] == "epfo":
            body = json.dumps({"trrnNumber": s["key"], "captcha": answer})
            r = client.post(s["extra"]["search"], content=body,
                            headers={"Content-Type": "application/json; charset=utf-8", "Referer": EPFO_HOME})
            return _parse_epfo(r.text)
        data = dict(s["extra"]["hidden"], CtrlTxtBxEmprCdOrIPNo=s["key"], txtChallanCaptcha=answer, CtrlBtnView="Search")
        r = client.post(ESIC_PAGE, content=urllib.parse.urlencode(data),
                        headers={"Content-Type": "application/x-www-form-urlencoded", "Referer": ESIC_PAGE})
        return _parse_esic(r.text)
    except httpx.HTTPError as e:
        raise PortalError("portal_unreachable", "The %s website didn’t answer (%s). Load a new captcha and try again." % (s["portal"].upper(), type(e).__name__))
    finally:
        client.close()


EPFO_FIELDS = {"TRRN Number": "trrn", "Challan Status": "challanStatus", "Establishment ID": "estId", "Establishment Name": "establishment",
               "Wage Month": "wageMonth", "Total Amount(Rs.)": "total", "Account-1 Amount(Rs.)": "ac1", "Account-2 Amount(Rs.)": "ac2",
               "Account-10 Amount(Rs.)": "ac10", "Account-21 Amount(Rs.)": "ac21", "Account-22 Amount(Rs.)": "ac22",
               "Payment Confirmation Bank": "bank", "CRN": "crn", "Date of Credit": "credited"}


EPFO_NORM = {_norm(k): v for k, v in EPFO_FIELDS.items()}


def epfo_from_pairs(pairs):
    """Label → value pairs read off the EPFO result table (by the browser extension)."""
    out = {}
    for label, value in (pairs or {}).items():
        f = EPFO_NORM.get(_norm(str(label)))
        if f and f not in out:
            out[f] = str(value).strip()[:200]
    if "challanStatus" not in out:
        raise PortalError("unexpected_reply", "The EPFO result didn’t include a challan status.")
    return out


def _parse_epfo(page):
    flat = _text(page)
    if re.search(r"valid captcha", flat, re.I):
        raise PortalError("captcha_wrong", "EPFO says the captcha was wrong. Load a new captcha and try again.")
    if re.search(r"Unexpected error occurred", flat, re.I):
        _save_reply("epfo", page)
        raise PortalError("portal_refused", "EPFO accepted the captcha but refused the search from this server (“Unexpected error occurred”). Check this TRRN on the EPFO website directly.")
    out = {}
    # Label/value pairs in table cells, matched loosely (spacing, colons, &nbsp;)
    cells = _cells(page)
    for i, c in enumerate(cells[:-1]):
        f = EPFO_NORM.get(_norm(c))
        if f and f not in out:
            out[f] = cells[i + 1]
    # Fallback: the same pairs in plain text, one "Label  value" per line
    if "challanStatus" not in out:
        lines = [l.strip() for l in re.sub(r"<(/?(tr|div|p|li))[^>]*>", "\n", page, flags=re.I).split("\n")]
        for line in (_text(l) for l in lines):
            for label, f in EPFO_FIELDS.items():
                m = re.match(re.escape(label).replace(r"\ ", r"\s*") + r"\s*:?\s*(.+)$", line, re.I)
                if m and f not in out:
                    out[f] = m.group(1).strip()
    if "challanStatus" not in out:
        if re.search(r"no details found|no record|not found|invalid trrn|does not exist", flat, re.I):
            raise PortalError("not_found", "EPFO has no challan with this TRRN.")
        _save_reply("epfo", page)
        raise PortalError("unexpected_reply", "EPFO returned something unexpected. Load a new captcha and try again.")
    return out


def _parse_esic(page):
    msg = re.search(r'id="lblChallanMessage"[^>]*>(.*?)</span>', page, re.S)
    msg = _text(msg.group(1)) if msg else ""
    if re.search(r"captcha", msg, re.I):
        raise PortalError("captcha_wrong", "ESIC says the captcha was wrong. Load a new captcha and try again.")
    flat = _text(page)
    employer = None
    cells = _cells(page)
    for i, c in enumerate(cells[:-1]):
        if _norm(c).startswith("factoryname"):
            employer = cells[i + 1] or None
    if not employer:
        m = re.search(r"Factory Name\s*:?\s*(.+?)\s+Employer Address", flat, re.I)
        employer = m.group(1).strip() if m else None
    if re.search(r"No online Challan pending", flat, re.I):
        return {"none": True, "employer": employer, "message": msg or "No online Challan pending for the employer!"}
    if employer:
        body = flat.split("Employer Address", 1)[-1].split("IP Address", 1)[0].strip()
        return {"none": False, "employer": employer, "pendingText": body[:1500], "message": msg}
    _save_reply("esic", page)
    raise PortalError("unexpected_reply", "ESIC returned something unexpected. Load a new captcha and try again.")
