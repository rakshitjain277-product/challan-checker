"""Challan Check web app: API + single-page UI."""
import re
import threading
import time
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import compliance, config, db, ems, exports, ocr, portals

app = FastAPI(title="Challan Check", docs_url=None, redoc_url=None)
STATIC = config.BASE_DIR / "app" / "static"
ACCOUNTS = ["ac1", "ac2", "ac10", "ac21", "ac22", "total"]


@app.middleware("http")
async def access_key(request: Request, call_next):
    # Optional shared key for the whole app; the page sends it as a header after asking once
    if config.ACCESS_KEY and request.url.path.startswith("/api/") and request.url.path not in ("/api/health",):
        if request.headers.get("x-access-key") != config.ACCESS_KEY:
            return JSONResponse({"code": "access_key", "message": "Enter the access key to use Challan Check."}, status_code=401)
    return await call_next(request)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, "accessKey": bool(config.ACCESS_KEY)}


@app.get("/api/data")
def data():
    return {"invoices": db.invoices(), "checks": db.checks(), "lastSync": db.last_sync(),
            "ecr": db.ecr_results(), "wageMap": db.wage_map(), "settings": db.settings()}


class BillingRule(BaseModel):
    """When vendor bills are due on EMS, used for the bill-upload part of the vendor rating."""
    dueDay: int = Field(ge=1, le=31)            # day of the month (past the month's end means its last day)
    dueAfter: int = Field(ge=0, le=3)           # months after the month of service
    latePenalty: float = Field(ge=0, le=100)    # points off 100 per day late
    savedBy: str = Field(default="", max_length=80)


@app.put("/api/settings/billing")
def save_billing_rule(body: BillingRule):
    rule = body.model_dump(exclude={"savedBy"})
    return db.save_setting("billing", rule, body.savedBy)


class EcrResultBody(BaseModel):
    kind: Literal["pf", "esic"]
    month: str = Field(pattern=r"^\d{4}-\d{2}$")      # invoice month
    wageMonth: str = Field(default="", max_length=40)
    customer: str = Field(default="", max_length=200)
    warehouse: str = Field(min_length=1, max_length=200)
    vendor: str = Field(min_length=1, max_length=200)
    wageName: str = Field(min_length=1, max_length=255)
    mapKeys: list[str] = Field(default=[], max_length=4)
    summary: dict
    info: dict = {}
    rows: list = Field(default=[], max_length=20000)
    checkedBy: str = Field(default="", max_length=80)


@app.post("/api/ecr-results")
def save_ecr_result(body: EcrResultBody):
    """Link one wage sheet's ECR check to a location + vendor so the compliance summary shows it."""
    rec = body.model_dump()
    saved = db.save_ecr(rec, body.checkedBy)
    db.remember_wage_map([k[:200] for k in body.mapKeys], body.customer, body.warehouse, body.vendor)
    return saved


@app.get("/api/ecr-results/{rid:path}")
def get_ecr_result(rid: str):
    r = db.ecr_result(rid)
    if not r:
        raise HTTPException(404, {"code": "not_found", "message": "That ECR result is no longer saved."})
    return r


@app.get("/api/export/{what}")
def export_excel(what: Literal["pending-ids", "missing-in-ecr"], month: str, customer: list[str] = Query(default=[])):
    """Excel for HR from the saved ECR results of one invoice month: a summary, every employee, and a sheet per vendor."""
    from fastapi.responses import Response
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise HTTPException(400, {"code": "bad_month", "message": "Pick an invoice month."})
    customers = sorted({c[:200] for c in customer if c})   # none: all customers
    data, n = (exports.pending_ids if what == "pending-ids" else exports.missing_in_ecr)(month, customers)
    scope = customers[0] if len(customers) == 1 else "%d customers" % len(customers) if customers else ""
    name = "%s - %s%s.xlsx" % ("UAN-ESIC IP pending" if what == "pending-ids" else "Missing in PF-ESIC ECR",
                               exports.service_label(month), " - " + re.sub(r"[^A-Za-z0-9 .-]", "", scope)[:40] if scope else "")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % name, "X-Rows": str(n), "Access-Control-Expose-Headers": "X-Rows"})


@app.delete("/api/ecr-results/{rid:path}")
def delete_ecr_result(rid: str):
    if not db.delete_ecr(rid):
        raise HTTPException(404, {"code": "not_found", "message": "That ECR result is no longer saved."})
    return {"ok": True}


class StartBody(BaseModel):
    portal: Literal["epfo", "esic"]
    key: str = Field(min_length=10, max_length=20)


class SubmitBody(BaseModel):
    session: str = Field(min_length=10, max_length=64)
    captcha: str = Field(min_length=1, max_length=12)
    checkedBy: str = Field(default="", max_length=80)


def _key_ok(portal, key):
    return re.fullmatch(r"\d{13}", key) if portal == "epfo" else re.fullmatch(r"\d{17}", key)


def _fail(e: portals.PortalError, status=400):
    raise HTTPException(status_code=status, detail={"code": e.code, "message": e.message})


@app.post("/api/captcha/start")
def captcha_start(body: StartBody):
    if not _key_ok(body.portal, body.key):
        raise HTTPException(400, {"code": "bad_key", "message": "That isn’t a valid %s." % ("TRRN" if body.portal == "epfo" else "ESIC employer code")})
    try:
        sid, image = portals.start(body.portal, body.key)
    except portals.PortalError as e:
        _fail(e, 502 if e.code == "portal_unreachable" else 400)
    return {"session": sid, "image": image, "expiresIn": config.CAPTCHA_TTL_SECONDS}


def _ems_pf(trrn):
    # Amounts on the EMS document for this TRRN (prefer a full payment receipt)
    best = None
    for inv in db.invoices():
        for p in inv.get("pf") or []:
            if p.get("trrn") == trrn and (best is None or p.get("source") == "receipt"):
                best = p
    return best or {}


@app.post("/api/captcha/submit")
def captcha_submit(body: SubmitBody):
    s = portals._sessions.get(body.session)
    portal, key = (s["portal"], s["key"]) if s else (None, None)
    try:
        result = portals.submit(body.session, body.captcha.strip())
    except portals.PortalError as e:
        if not (e.code == "not_found" and portal == "epfo"):
            _fail(e, 502 if e.code == "portal_unreachable" else 400)
        result = {"notFound": True, "message": e.message}
    return _record(portal, key, result, body.checkedBy)


class RecordBody(BaseModel):
    portal: Literal["epfo", "esic"]
    key: str = Field(min_length=10, max_length=20)
    result: dict
    checkedBy: str = Field(default="", max_length=80)


@app.post("/api/checks/record")
def record_from_browser(body: RecordBody):
    """Result of a search the user ran in their own browser through the Challan Check extension."""
    if not _key_ok(body.portal, body.key):
        raise HTTPException(400, {"code": "bad_key", "message": "That isn’t a valid TRRN or employer code."})
    if body.portal == "epfo" and body.result.get("notFound"):
        result = {"notFound": True, "message": str(body.result.get("message") or "")[:300]}
    elif body.portal == "epfo":
        try:
            result = portals.epfo_from_pairs(body.result.get("pairs"))
        except portals.PortalError as e:
            _fail(e)
    else:
        r = body.result
        result = {"none": bool(r.get("none")), "employer": str(r.get("employer") or "")[:200] or None,
                  "message": str(r.get("message") or "")[:300], "pendingText": str(r.get("pendingText") or "")[:1500]}
    return _record(body.portal, body.key, result, body.checkedBy, via="browser")


def _record(portal, key, result, checked_by, via="server"):
    if portal == "epfo" and result.get("notFound"):
        # EPFO has no challan for this TRRN: the PF payment isn't confirmed, so it is a non-compliance (shown as "Pending")
        status = "fail"
        msg = "Challan pending: EPFO has no challan with this TRRN%s, so the PF payment isn’t confirmed. Non-compliance for this vendor and location." % (
            " (EPFO said: “%s”)" % result["message"] if result.get("message") else "")
    elif portal == "epfo":
        ems_doc = _ems_pf(key)
        keys = [k for k in ACCOUNTS if ems_doc.get(k) is not None]
        digits = lambda v: re.sub(r"\D", "", str(v or ""))
        same = bool(keys) and all(digits(ems_doc[k]) == digits(result.get(k)) for k in keys)
        ok = same and "payment confirmed" in (result.get("challanStatus") or "").lower()
        msg = "%s on EPFO · %s · wage month %s · credited %s. %s" % (
            result.get("challanStatus") or "Status unknown", result.get("establishment") or "", result.get("wageMonth") or "—",
            result.get("credited") or "—", "Every account on the EMS document equals EPFO’s." if same else "At least one amount differs from the EMS document.")
        status = "pass" if ok else "fail"
    else:
        status = "pass" if result.get("none") else "fail"
        msg = ("No online challan pending for %s." if result.get("none") else "ESIC lists a pending challan for %s.") % (result.get("employer") or "this employer")
    check_id = ("pf-" if portal == "epfo" else "esic-") + key
    db.save_check(check_id, portal, key, status, msg, dict(result, via=via), checked_by)
    return db.checks()[check_id]


class OcrBody(BaseModel):
    image: str = Field(min_length=20, max_length=12_000_000)  # base64 or data: URL, up to ~8 MB of image


@app.post("/api/ocr")
def read_image(body: OcrBody):
    """Text in an image the user uploaded or pasted, read on this server with RapidOCR."""
    try:
        return ocr.read(ocr.decode(body.image))
    except ocr.OcrError as e:
        raise HTTPException(400, {"code": e.code, "message": e.message})


class UploadedFile(BaseModel):
    name: str = Field(default="", max_length=255)
    data: str = Field(min_length=20, max_length=56_000_000)  # base64 or data: URL, up to 40 MB of file


class ComplianceBody(BaseModel):
    wage: UploadedFile
    ecr: UploadedFile


@app.post("/api/sheet/preview")
def sheet_preview(body: UploadedFile):
    """A wage sheet's cells, sheet by sheet, so it can be looked at in the browser without Excel. Nothing is stored."""
    try:
        return compliance.preview_workbook(compliance.decode(body.data, "file"), body.name)
    except compliance.ComplianceError as e:
        raise HTTPException(400, {"code": e.code, "message": e.message})


@app.post("/api/compliance/{kind}")
def employee_compliance(kind: Literal["pf", "esic"], body: ComplianceBody):
    """Employee-wise comparison of the wage sheet with the PF or ESIC ECR. Nothing is stored."""
    label = "PF ECR" if kind == "pf" else "ESIC ECR"
    try:
        wage = compliance.read_wage_sheet(compliance.decode(body.wage.data, "wage sheet"), body.wage.name)
        raw = compliance.decode(body.ecr.data, label)
        if kind == "pf":
            return compliance.check_pf(wage, compliance.read_pf_ecr(raw))
        table = compliance.read_esic_ecr_table(raw, body.ecr.name) if raw[:5] != b"%PDF-" else None
        if raw[:5] != b"%PDF-" and not table:
            raise compliance.ComplianceError("not_esic_ecr", "That file doesn’t look like an ESIC contribution history (ECR).")
        return compliance.check_esic(wage, table or compliance.read_esic_ecr(raw))
    except compliance.ComplianceError as e:
        raise HTTPException(400, {"code": e.code, "message": e.message})


# Whole-folder runs: ECRs are parsed into an in-memory pool per run (never written to disk),
# then each wage sheet is checked against every ECR at once. Runs expire after an hour.
_batches: dict = {}
_batch_lock = threading.Lock()
BATCH_TTL = 3600


class BatchFile(UploadedFile):
    batch: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")


def _batch(batch_id, create=False):
    now = time.time()
    with _batch_lock:
        for k in [k for k, v in _batches.items() if now - v["at"] > BATCH_TTL]:
            del _batches[k]
        b = _batches.get(batch_id)
        if b is None and create:
            if len(_batches) >= 50:
                oldest = min(_batches, key=lambda k: _batches[k]["at"])
                del _batches[oldest]
            b = _batches[batch_id] = {"pool": compliance.Pool(), "at": now, "lock": threading.Lock()}
        if b is None:
            raise HTTPException(404, {"code": "batch_expired", "message": "This folder check expired. Run it again."})
        b["at"] = now
        return b


@app.post("/api/batch/ecr")
def batch_ecr(body: BatchFile):
    """Add one PDF from the ECR folder to the run's pool. Challans and other PDFs are skipped."""
    b = _batch(body.batch, create=True)
    try:
        raw = compliance.decode(body.data, "ECR file")
        kind, parsed = compliance.read_ecr(raw, body.name)
    except compliance.ComplianceError as e:
        return {"name": body.name, "kind": None, "skipped": e.message}
    if not kind:
        return {"name": body.name, "kind": None, "skipped": parsed}
    with b["lock"]:
        r = b["pool"].add(kind, body.name, parsed)
    return dict(r, name=body.name)


@app.post("/api/batch/wage")
def batch_wage(body: BatchFile):
    """Check one wage sheet against every ECR pooled in this run."""
    b = _batch(body.batch)
    try:
        wage = compliance.read_wage_sheet(compliance.decode(body.data, "wage sheet"), body.name)
    except compliance.ComplianceError as e:
        return {"name": body.name, "error": e.message}
    pool = b["pool"]
    with b["lock"]:
        pf = compliance.check_pf(wage, pool.ecr("pf")) if pool.has("pf") else None
        esic = compliance.check_esic(wage, pool.ecr("esic")) if pool.has("esic") else None
    return {"name": body.name, "pf": pf, "esic": esic}


# The last bulk run is kept on the server, so wage sheets not yet linked to a location survive a page reload
@app.post("/api/bulk-runs")
async def save_bulk_run(request: Request):
    body = await request.json()
    run_id, doc = str(body.get("id") or ""), body.get("doc")
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", run_id) or not isinstance(doc, dict) or not isinstance(doc.get("sheets"), list):
        raise HTTPException(400, {"code": "bad_run", "message": "That bulk run couldn’t be saved."})
    db.save_bulk_run(run_id, str(body.get("title") or "")[:200], doc, str(body.get("checkedBy") or "")[:80])
    return {"ok": True}


@app.get("/api/bulk-runs/latest")
def latest_bulk_run():
    return db.latest_bulk_run() or {}


@app.delete("/api/bulk-runs/{run_id}")
def delete_bulk_run(run_id: str):
    db.delete_bulk_run(run_id)
    return {"ok": True}


@app.get("/extension.zip")
def extension_zip(request: Request):
    # The browser helper, zipped for "Load unpacked" after extracting. The manifest is set up
    # for the address it was downloaded from, so it works wherever this app is hosted.
    import io
    import json
    import zipfile
    from fastapi.responses import Response
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in (config.BASE_DIR / "extension").iterdir():
            if not f.is_file():
                continue
            if f.name == "manifest.json":
                m = json.loads(f.read_text(encoding="utf-8"))
                here = "%s://%s/*" % (request.url.scheme, request.url.hostname)
                matches = m["content_scripts"][0]["matches"]
                if here not in matches:
                    matches.append(here)
                z.writestr("challan-check-helper/manifest.json", json.dumps(m, indent=2))
            else:
                z.write(f, "challan-check-helper/" + f.name)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="challan-check-helper.zip"'})


@app.post("/api/admin/sync")
def admin_sync(month: str = "", x_admin_key: str = Header(default="")):
    """Re-read EMS. With month=YYYY-MM only that invoice month is fetched; other months stay as stored."""
    if not config.ADMIN_KEY or x_admin_key != config.ADMIN_KEY:
        raise HTTPException(403, {"code": "admin_key", "message": "Only an admin can refresh invoices from EMS."})
    if month and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(400, {"code": "bad_month", "message": "Pick a valid invoice month."})
    try:
        n = ems.sync(*ems.month_range(month)) if month else ems.sync()
    except Exception as e:
        raise HTTPException(502, {"code": "sync_failed", "message": str(e)})
    return {"invoices": n, "lastSync": db.last_sync()}


def _scheduler():
    while True:
        time.sleep(config.SYNC_EVERY_HOURS * 3600)
        try:
            ems.sync()
        except Exception as e:  # keep the last good data; the error shows in the server log
            print("Scheduled EMS sync failed:", e, flush=True)


@app.on_event("startup")
def startup():
    db.con()
    if config.SYNC_EVERY_HOURS > 0:
        threading.Thread(target=_scheduler, daemon=True).start()
