"""Read manpower invoices from EMS and pull PF / ESIC challan details out of their PDFs."""
import calendar
import re
import urllib.parse
from datetime import date
from concurrent.futures import ThreadPoolExecutor

import httpx
import pymupdf

from . import config, db

LIST_PATH = "/ems-service/invoice/getInvoiceInfo"
ACCOUNTS = {"ac1": "Account-1", "ac2": "Account-2", "ac10": "Account-10", "ac21": "Account-21", "ac22": "Account-22", "total": "Total Amount"}


def _headers():
    if not config.EMS_TOKEN:
        raise RuntimeError("EMS_TOKEN is not set. Put a read-only EMS token in .env (see README).")
    h = {"Accept": "application/json, text/plain, */*", "Authorization": "Bearer " + config.EMS_TOKEN,
         "Content-Type": "application/json", "DEVICE-TYPE": "Web", "VER": "1",
         "Origin": config.EMS_BASE, "Referer": config.EMS_BASE + "/invoices/all-invoice"}
    if config.EMS_SESSION_ID:
        h["Cookie"] = "X-Session-Id=" + config.EMS_SESSION_ID
    return h


def fetch_invoices(date_from, date_to):
    """All invoice headers (with line items) whose invoice month falls in [date_from, date_to]."""
    body = [{"key": "EXPENSE_IN", "value": config.EMS_EXPENSE_IDS},
            {"key": "FROM_DATE", "dateTimeValue": date_from + " 00:00:00 +0530"},
            {"key": "TO_DATE", "dateTimeValue": date_to + " 00:00:00 +0530"}]
    out, page = [], 0
    with httpx.Client(timeout=60) as c:
        while True:
            r = c.post(config.EMS_BASE + LIST_PATH, params={"pageNumber": page, "pageSize": 100, "sortingColumn": "id", "direction": "DESC"},
                       json=body, headers=_headers())
            if r.status_code in (401, 403):
                raise RuntimeError("EMS refused the token (HTTP %d). It has probably expired; put a fresh one in .env." % r.status_code)
            r.raise_for_status()
            j = r.json()["responseObject"]
            out += j["content"]
            page += 1
            if page >= (j.get("totalPages") or 1):
                return out


def _before_label(lines, label):
    # Receipt PDFs put each value on the line before its label
    for i, l in enumerate(lines):
        if l.startswith(label) and i > 0 and re.fullmatch(r"[\d,]+", lines[i - 1]):
            return lines[i - 1]
    return None


def _pf_from_page(t):
    trrns = set(re.findall(r"\b(\d{13})\b", t))
    m = re.search(r"TRRN\s*:?\s*\n?\s*(\d{13})", t)
    trrn = m.group(1) if m else (next(iter(trrns)) if len(trrns) == 1 else None)
    if not trrn:
        return None
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    month = re.search(r"([A-Z]{3}-\d{4})\s*\n\s*Wage Month", t) or re.search(r"WAGE MONTH\s*:\s*([A-Z]{3}[ -]\d{4})", t)
    rec = {"trrn": trrn, "wageMonth": month.group(1).replace(" ", "-") if month else None}
    if "Payment Confirmation Receipt" in t:
        rec["source"] = "receipt"
        for k, lab in ACCOUNTS.items():
            rec[k] = _before_label(lines, lab)
    else:
        rec["source"] = "challan"
        gt = re.search(r"([\d,]{3,})\s*\n\s*Grand Total", t) or re.search(r"Grand Total\s*:?\s*\n?\s*([\d,]{3,})", t)
        rec["total"] = gt.group(1) if gt else None
    return rec


def _esic_from_page(t):
    m = re.search(r"Employer'?s? Code No\.?:?\s*\n?\s*(\d{17})", t) or re.search(r"User Login:\s*(\d{17})", t)
    if not m:
        return None
    g = lambda p: (re.search(p, t) or [None, None])[1]
    return {"code": m.group(1), "period": g(r"Challan Period:\s*(\S+)"), "challan": g(r"Challan Number\s*:\s*(\d+)"),
            "amount": g(r"Amount Paid:\s*([\d.,]+)")}


def read_pdf(path):
    """PF and ESIC challans found in one invoice PDF, plus how many pages are scans."""
    pf, esic, scanned = [], [], 0
    doc = pymupdf.open(path)
    for page in doc:
        t = page.get_text()
        if len(t.strip()) < 30 and page.get_images():
            scanned += 1
        if "TRRN" in t or "CHALLAN FOR WAGE MONTH" in t.upper():
            p = _pf_from_page(t)
            if p:
                same = [x for x in pf if x["trrn"] == p["trrn"]]
                # A payment receipt carries every account; prefer it over a bare challan
                if not same or (p["source"] == "receipt" and same[0]["source"] != "receipt"):
                    pf = [x for x in pf if x["trrn"] != p["trrn"]] + [p]
        if "Employer" in t and ("Challan Period" in t or "User Login" in t):
            e = _esic_from_page(t)
            if e and not any(x["code"] == e["code"] and x["challan"] == e["challan"] for x in esic):
                esic.append(e)
    return pf, esic, scanned


def _download(url, path):
    if path.exists() and path.stat().st_size > 0:
        return
    tail = url.split(config.EMS_BASE, 1)[-1]
    with httpx.Client(timeout=120, follow_redirects=True) as c:
        r = c.get(config.EMS_BASE + urllib.parse.quote(tail))
        r.raise_for_status()
        path.write_bytes(r.content)


def _iso(v):
    m = re.match(r"(\d{2})-(\d{2})-(\d{4})(?:\s+(\d{2}:\d{2}))?", str(v or ""))
    return "%s-%s-%s%s" % (m.group(3), m.group(2), m.group(1), "T" + m.group(4) if m.group(4) else "") if m else None


def _line_doc(inv, li):
    lid = "%d-%d" % (inv["id"], li["id"])
    d = {"id": lid, "emsId": inv["id"], "invoiceNo": li.get("invoiceNumber"), "customer": inv.get("accountName"),
         "warehouse": inv.get("warehouseName"), "mappingId": inv.get("mappingId"),
         "vendor": " ".join((inv.get("vendorName") or "").split()), "vendorId": inv.get("vendorId"),
         "month": inv["invoiceMonth"][6:10] + "-" + inv["invoiceMonth"][3:5], "category": li.get("expenseSubCategory") or "",
         "amount": li.get("amount"), "approval": inv.get("approvalStatus"), "invoiceUrl": li.get("invoiceUrl"),
         # When the vendor uploaded the bill on EMS ("10-11-2026 23:57:00 +0530"), kept as an ISO date for the deadline check
         "uploadedAt": _iso(inv.get("createdAt") or li.get("createdAt")),
         "pf": [], "esic": []}
    try:
        path = config.PDF_DIR / (lid + ".pdf")
        _download(li["invoiceUrl"], path)
        d["pf"], d["esic"], scanned = read_pdf(path)
    except Exception as e:  # keep the invoice; mark it unreadable
        d["error"] = str(e)[:200]
        scanned = 0
    d["eligible"] = bool(d["pf"] or d["esic"])
    if not d["eligible"]:
        d["reason"] = "Could not read the PDF" if d.get("error") else "Scanned pages, challan not readable" if scanned else "No challan attached"
    return d


def _months_between(date_from, date_to):
    """Invoice months (YYYY-MM) from one dd-mm-yyyy date to another, both included."""
    y, m = int(date_from[6:10]), int(date_from[3:5])
    end = (int(date_to[6:10]), int(date_to[3:5]))
    out = []
    while (y, m) <= end:
        out.append("%04d-%02d" % (y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def month_range(ym):
    """dd-mm-yyyy first and last day of an invoice month given as YYYY-MM."""
    y, m = int(ym[:4]), int(ym[5:7])
    return "01-%02d-%04d" % (m, y), "%02d-%02d-%04d" % (calendar.monthrange(y, m)[1], m, y)


def sync(date_from=None, date_to=None):
    """Re-read EMS for the invoice months in [date_from, date_to] and replace only those months;
    invoices of earlier syncs for other months are kept. Returns the number of invoice lines read."""
    date_from = date_from or config.SYNC_FROM
    if not date_to:
        t = date.today()
        date_to = "%02d-%02d-%04d" % (calendar.monthrange(t.year, t.month)[1], t.month, t.year)
    rows = fetch_invoices(date_from, date_to)
    config.PDF_DIR.mkdir(parents=True, exist_ok=True)
    items = [(inv, li) for inv in rows for li in inv.get("invoiceLineItems") or [] if li.get("invoiceUrl")]
    with ThreadPoolExecutor(6) as ex:
        docs = list(ex.map(lambda a: _line_doc(*a), items))
    db.replace_invoices(docs, _months_between(date_from, date_to), note="%s to %s" % (date_from, date_to))
    return len(docs)
