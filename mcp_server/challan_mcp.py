"""Challan Check MCP server (read-only).

Lets Claude Desktop / Claude Code answer questions about PF and ESIC compliance from a running
Challan Check app, e.g. http://172.16.1.232:8000. It only reads; it never saves, links or deletes.

Settings (environment variables):
  CC_URL         base URL of the Challan Check app   (default http://127.0.0.1:8000)
  CC_ACCESS_KEY  the app's ACCESS_KEY, if one is set

Months: the app stores invoice months; wages for a month of service are billed the month after.
Every tool here takes and shows the MONTH OF SERVICE (e.g. "Aug 2026" = wages for August, billed in September).
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from datetime import date

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

CC_URL = os.environ.get("CC_URL", "http://127.0.0.1:8000").rstrip("/")
CC_ACCESS_KEY = os.environ.get("CC_ACCESS_KEY", "")

mcp = MCPServer(
    name="challan-check",
    title="Challan Check",
    instructions=(
        "Read-only PF and ESIC compliance data for manpower vendors, from the Challan Check tool. "
        "A 'line item' is one vendor at one location (warehouse) for one customer in a month, from the EMS invoices. "
        "Each wage sheet linked to a line item is checked against the PF and ESIC ECRs employee by employee. "
        "Months are months of SERVICE (wages for that month). ESIC amounts are employee 0.75% + employer 3.25%; "
        "PF amounts are employee share + 12% employer share. Line items with no wage sheet linked are NOT checked: "
        "always say how many line items a figure covers. Start with compliance_overview."
    ),
)
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
STATUS = {"pass": "Compliant", "rounding": "₹1 rounding", "fail": "Short paid in ECR", "missing": "Not in ECR",
          "no_id": "No UAN / IP number on wage sheet", "unverified": "Can't verify (no deduction column)"}
PROBLEMS = ("fail", "missing", "no_id", "unverified")


# ---------- talking to the app ----------

def _get(path: str, **params):
    headers = {"x-access-key": CC_ACCESS_KEY} if CC_ACCESS_KEY else {}
    try:
        r = httpx.get(CC_URL + path, params=params, headers=headers, timeout=60)
    except httpx.HTTPError as e:
        raise RuntimeError(f"Can't reach Challan Check at {CC_URL} ({e.__class__.__name__}). Is the app running and on this network?")
    if r.status_code == 401:
        raise RuntimeError("Challan Check asked for an access key. Set CC_ACCESS_KEY in the MCP server settings.")
    r.raise_for_status()
    return r.json()


def _active_invoices(invoices):
    """Same rule as the page: Manpower invoices, not rejected, not credit notes."""
    out = []
    for i in invoices:
        try:
            amount = float(str(i.get("amount") or "0").replace(",", "").replace("₹", "").strip() or 0)
        except ValueError:
            amount = 0
        if str(i.get("approval") or "").strip().lower() == "rejected" or amount < 0:
            continue
        if str(i.get("category") or "").strip().lower() != "manpower":
            continue
        out.append(i)
    return out


# ---------- months ----------

def _ym_add(ym: str, n: int) -> str:
    y, m = map(int, ym.split("-"))
    m += n
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return f"{y:04d}-{m:02d}"


def _svc_label(invoice_ym: str) -> str:
    y, m = map(int, _ym_add(invoice_ym, -1).split("-"))
    return f"{MON[m - 1]} {y}"


def _parse_service_month(text: str | None) -> str | None:
    """'2026-08', 'Aug 2026', 'August-26', 'aug26' -> invoice month '2026-09' (service month + 1)."""
    if not text:
        return None
    t = text.strip().lower()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", t)
    if m:
        return _ym_add(f"{int(m[1]):04d}-{int(m[2]):02d}", 1)
    m = re.search(r"([a-z]{3,9})[\s\-_'’.,]*(\d{4}|\d{2})", t)
    if m and m[1][:3].capitalize() in MON:
        y = int(m[2]) + (2000 if len(m[2]) == 2 else 0)
        return _ym_add(f"{y:04d}-{MON.index(m[1][:3].capitalize()) + 1:02d}", 1)
    raise ValueError(f"Couldn't read the month {text!r}. Use e.g. 'Aug 2026' or '2026-08' (month of service).")


# ---------- building the picture ----------

def _norm(s):
    return str(s or "").strip().lower()


def _match(value, wanted):
    return not wanted or _norm(wanted) in _norm(value)


def _cust_ok(c, customers):
    return not customers or any(_match(c, w) for w in customers)


def _load(service_month, customers):
    data = _get("/api/data")
    ecr = data.get("ecr") or []
    inv = _active_invoices(data.get("invoices") or [])
    months = sorted({e["month"] for e in ecr} | {i["month"] for i in inv if i.get("month")}, reverse=True)
    month = _parse_service_month(service_month)
    if not month:
        with_ecr = sorted({e["month"] for e in ecr}, reverse=True)
        month = with_ecr[0] if with_ecr else (months[0] if months else None)
    if not month:
        raise RuntimeError("Challan Check has no invoices or ECR results yet.")
    if month not in months:
        raise ValueError(f"No data for {_svc_label(month)} service. Months available: {', '.join(_svc_label(m) for m in months)}.")
    # Line items: vendor x location x customer, from invoices plus any ECR result linked without an invoice
    items = {}
    for i in inv:
        if i["month"] == month and _cust_ok(i.get("customer"), customers):
            items.setdefault((i.get("warehouse") or "", i.get("customer") or "", i.get("vendor") or ""), {"invoices": 0, "ecr": []})["invoices"] += 1
    for e in ecr:
        if e["month"] == month and _cust_ok(e.get("customer"), customers):
            items.setdefault((e.get("warehouse") or "", e.get("customer") or "", e.get("vendor") or ""), {"invoices": 0, "ecr": []})["ecr"].append(e)
    return month, items


def _zero():
    return {"employees": 0, "pass": 0, "rounding": 0, "fail": 0, "missing": 0, "noId": 0, "unverified": 0, "shortfall": 0.0, "sheets": 0}


def _add(acc, s):
    for k in ("employees", "pass", "rounding", "fail", "missing", "noId", "unverified"):
        acc[k] += int(s.get(k) or 0)
    acc["shortfall"] += float(s.get("shortfall") or 0)
    acc["sheets"] += 1


def _fmt(acc):
    n = acc["employees"]
    ok = acc["pass"] + acc["rounding"]
    return {
        "employees_checked": n,
        "compliant_incl_rounding": ok,
        "compliant_pct": round(ok / n * 100, 1) if n else None,
        "short_paid": acc["fail"], "not_in_ecr": acc["missing"], "no_id_on_sheet": acc["noId"], "cant_verify": acc["unverified"],
        "rounding_only": acc["rounding"],
        "shortfall_rupees": round(acc["shortfall"], 2),
        "wage_sheets": acc["sheets"],
    }


def _roll(items, key):
    """Group line items by key(location, customer, vendor) and add up PF / ESIC results."""
    out = defaultdict(lambda: {"line_items": 0, "with_wage_sheet": 0, "pf": _zero(), "esic": _zero()})
    for (wh, cu, ve), it in items.items():
        g = out[key(wh, cu, ve)]
        g["line_items"] += 1
        if it["ecr"]:
            g["with_wage_sheet"] += 1
        for e in it["ecr"]:
            _add(g[e["kind"]], e.get("summary") or {})
    return out


def _mask(v, full):
    v = str(v or "")
    return v if full or len(v) <= 4 else "X" * (len(v) - 4) + v[-4:]


# ---------- tools ----------

@mcp.tool(annotations=READ_ONLY)
def list_months() -> dict:
    """Months of service that have data in Challan Check, newest first, with how many line items and checked wage sheets each has."""
    data = _get("/api/data")
    inv = _active_invoices(data.get("invoices") or [])
    by = defaultdict(lambda: {"line_items": set(), "ecr_results": 0})
    for i in inv:
        by[i["month"]]["line_items"].add((i.get("warehouse"), i.get("customer"), i.get("vendor")))
    for e in data.get("ecr") or []:
        by[e["month"]]["ecr_results"] += 1
    return {"months": [{"service_month": _svc_label(m), "billed_in": f"{MON[int(m[5:]) - 1]} {m[:4]}",
                        "line_items": len(v["line_items"]), "pf_esic_results_saved": v["ecr_results"]}
                       for m, v in sorted(by.items(), reverse=True)],
            "last_ems_sync": data.get("lastSync")}


@mcp.tool(annotations=READ_ONLY)
def compliance_overview(service_month: str | None = None, customers: list[str] | None = None) -> dict:
    """Headline PF and ESIC ECR compliance for one month of service: employees checked, % compliant, shortfall,
    how many vendor line items have a wage sheet checked, and the worst locations and vendors.

    service_month: e.g. "Aug 2026" or "2026-08"; default the latest month with results.
    customers: optional customer names (part of the name is enough); default all customers.
    """
    month, items = _load(service_month, customers)
    total = _roll(items, lambda wh, cu, ve: "all")["all"]
    locs = _roll(items, lambda wh, cu, ve: wh)
    vends = _roll(items, lambda wh, cu, ve: ve)

    def worst(groups, n=5):
        rows = []
        for name, g in groups.items():
            bad = sum(g[k]["fail"] + g[k]["missing"] + g[k]["noId"] + g[k]["unverified"] for k in ("pf", "esic"))
            short = g["pf"]["shortfall"] + g["esic"]["shortfall"]
            if bad:
                rows.append({"name": name, "employee_issues": bad, "shortfall_rupees": round(short, 2)})
        return sorted(rows, key=lambda r: (-r["shortfall_rupees"], -r["employee_issues"]))[:n]

    return {
        "service_month": _svc_label(month), "billed_in_invoice_month": month,
        "customers": sorted({cu for (_, cu, _) in items}) if customers else "all",
        "coverage": {"vendor_line_items": total["line_items"], "with_wage_sheet_checked": total["with_wage_sheet"],
                     "not_checked": total["line_items"] - total["with_wage_sheet"],
                     "note": "Employees of line items without a wage sheet are not in any count below."},
        "pf": _fmt(total["pf"]), "esic": _fmt(total["esic"]),
        "worst_locations": worst(locs), "worst_vendors": worst(vends),
    }


@mcp.tool(annotations=READ_ONLY)
def vendor_compliance(service_month: str | None = None, customers: list[str] | None = None, vendor: str | None = None) -> dict:
    """PF and ESIC ECR compliance per vendor for one month of service, worst first.
    vendor: optional part of a vendor name to show only matching vendors."""
    month, items = _load(service_month, customers)
    items = {k: v for k, v in items.items() if _match(k[2], vendor)}
    groups = _roll(items, lambda wh, cu, ve: ve)
    locs = defaultdict(set)
    for (wh, _, ve) in items:
        locs[ve].add(wh)
    rows = [{"vendor": ve, "locations": sorted(locs[ve]), "line_items": g["line_items"], "with_wage_sheet": g["with_wage_sheet"],
             "pf": _fmt(g["pf"]), "esic": _fmt(g["esic"])} for ve, g in groups.items()]
    rows.sort(key=lambda r: -(r["pf"]["shortfall_rupees"] + r["esic"]["shortfall_rupees"]))
    return {"service_month": _svc_label(month), "vendors": rows}


@mcp.tool(annotations=READ_ONLY)
def location_compliance(service_month: str | None = None, customers: list[str] | None = None, location: str | None = None) -> dict:
    """PF and ESIC ECR compliance per location (warehouse), with each vendor line item under it,
    for one month of service. location: optional part of a location name, e.g. "Ahmedabad"."""
    month, items = _load(service_month, customers)
    by_loc = defaultdict(list)
    for (wh, cu, ve), it in sorted(items.items()):
        if not _match(wh, location):
            continue
        pf, es = _zero(), _zero()
        for e in it["ecr"]:
            _add(pf if e["kind"] == "pf" else es, e.get("summary") or {})
        by_loc[wh].append({"vendor": ve, "customer": cu, "wage_sheets": sorted({e["wage_name"] for e in it["ecr"]}),
                           "status": "checked" if it["ecr"] else "no wage sheet linked",
                           "pf": _fmt(pf) if pf["sheets"] else None, "esic": _fmt(es) if es["sheets"] else None})
    return {"service_month": _svc_label(month),
            "locations": [{"location": wh, "line_items": v} for wh, v in sorted(by_loc.items())]}


@mcp.tool(annotations=READ_ONLY)
def employee_issues(service_month: str | None = None, location: str | None = None, vendor: str | None = None,
                    customers: list[str] | None = None, scheme: str = "both", status: str = "problems",
                    limit: int = 50, show_full_ids: bool = False) -> dict:
    """Employee-wise PF / ESIC problems from the checked wage sheets: short paid, not in ECR, no UAN / IP number, can't verify.

    Narrow it with location and/or vendor (part of the name is enough) and service_month.
    scheme: "pf", "esic" or "both". status: "problems" (default), "all", or one of
    "fail" (short paid), "missing" (not in ECR), "no_id", "unverified", "rounding", "pass".
    UAN / ESIC IP numbers are masked to the last 4 digits unless show_full_ids is true.
    """
    month, items = _load(service_month, customers)
    kinds = ("pf", "esic") if scheme == "both" else (scheme,)
    want = set(PROBLEMS) if status == "problems" else None if status == "all" else {status}
    picked = [e for (wh, cu, ve), it in items.items() if _match(wh, location) and _match(ve, vendor)
              for e in it["ecr"] if e["kind"] in kinds]
    if not picked:
        return {"service_month": _svc_label(month), "employees": [], "note": "No checked wage sheet matches these filters."}
    out, counts = [], defaultdict(int)
    for e in picked:
        res = _get("/api/ecr-results/" + e["id"])
        pf = e["kind"] == "pf"
        for r in res.get("rows") or []:
            st = r.get("status")
            if want is not None and st not in want:
                continue
            counts[st] += 1
            if len(out) >= limit:
                continue
            hints = [f"{_mask(h.get('id'), show_full_ids)} {h.get('name')} ({h.get('why')})" for h in r.get("hints") or []]
            out.append({
                "scheme": "PF" if pf else "ESIC", "status": STATUS.get(st, st),
                "location": e["warehouse"], "vendor": e["vendor"], "customer": e.get("customer") or "",
                "wage_sheet": e["wage_name"], "sheet_row": r.get("row"), "emp_code": r.get("code") or "", "name": r.get("name") or "",
                "uan" if pf else "esic_ip": _mask(r.get("uan" if pf else "ip"), show_full_ids),
                "gross": r.get("gross"), "required": r.get("required"), "remitted": r.get("remitted"), "difference": r.get("diff"),
                **({"note": r["note"]} if r.get("note") else {}), **({"possible_ecr_match": hints} if hints else {}),
            })
    total = sum(counts.values())
    return {"service_month": _svc_label(month), "matching_employees": total,
            "by_status": {STATUS.get(k, k): v for k, v in counts.items()},
            "shown": len(out), **({"truncated": f"Showing {len(out)} of {total}; raise limit or narrow the filters."} if total > len(out) else {}),
            "amounts": "PF = employee + 12% employer share; ESIC = employee 0.75% + employer 3.25%. Negative difference = short.",
            "employees": out}


if __name__ == "__main__":
    mcp.run()
