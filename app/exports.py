"""Excel exports for HR, built from the saved employee-wise ECR results of one invoice month."""
import io
import re
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import db

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
HEAD_FILL, HEAD_FONT = PatternFill("solid", fgColor="1F2937"), Font(bold=True, color="FFFFFF")
PF_FILL, ESIC_FILL = PatternFill("solid", fgColor="D3E4FC"), PatternFill("solid", fgColor="FFDCC2")
THIN = Border(bottom=Side(style="thin", color="E5E7EB"))
MONEY = "₹#,##0.00"


def month_label(ym):
    y, m = ym.split("-")
    return "%s %s" % (MONTHS[int(m) - 1], y)


def service_label(ym):
    """The month of service (wages month) for an invoice month: one month earlier (Sep 2026 invoices bill Aug 2026 wages)."""
    y, m = (int(x) for x in ym.split("-"))
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return "%s %d" % (MONTHS[m - 1], y)


def _when(iso):
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%d %b %Y %H:%M")
    except Exception:
        return iso or ""


def _hints(row):
    return "; ".join("%s %s (₹%s, %s)" % (h.get("id"), h.get("name") or "", h.get("amount"), h.get("why"))
                     for h in (row or {}).get("hints") or [])


def _sheets(results):
    """Results grouped per wage sheet: {(customer, warehouse, vendor, wage sheet): {"pf": result, "esic": result}}."""
    out = {}
    for r in results:
        out.setdefault((r["customer"] or "", r["warehouse"], r["vendor"], r["wage_name"]), {})[r["kind"]] = r
    return out


def pending_ids(month, customer=()):
    """Employees whose UAN or ESIC IP number is blank or not valid on the wage sheet while PF / ESIC was deducted."""
    cols = [("Vendor", 30), ("Customer", 26), ("Location (warehouse)", 22), ("Month of service", 13), ("Invoice month", 12), ("Wage sheet", 34),
            ("Sheet row", 9), ("Employee code", 14), ("Employee name", 26), ("Gross wages", 13), ("What is missing", 18),
            ("UAN on sheet", 16), ("UAN issue", 30), ("Employee PF", 12), ("ESIC IP on sheet", 16), ("ESIC IP issue", 30),
            ("Employee ESIC", 13), ("Possible match in ECR", 44), ("Checked on", 17), ("Checked by", 14)]
    money = {"Gross wages", "Employee PF", "Employee ESIC"}
    rows = []
    for (cu, wh, ve, wn), kinds in _sheets(db.ecr_results_with_rows(month, customer)).items():
        pf, es = kinds.get("pf"), kinds.get("esic")
        by_row = {}
        for kind, res in (("pf", pf), ("esic", es)):
            for r in (res or {}).get("rows") or []:
                by_row.setdefault(r.get("row"), {})[kind] = r
        for n, k in sorted(by_row.items(), key=lambda x: x[0] or 0):
            p, e = k.get("pf"), k.get("esic")
            bad_pf, bad_es = bool(p and p.get("status") == "no_id"), bool(e and e.get("status") == "no_id")
            if not (bad_pf or bad_es):
                continue
            any_, res = p or e, pf if bad_pf else es
            rows.append([ve, cu, wh, service_label(month), month_label(month), wn, n, any_.get("code") or "", any_.get("name") or "",
                         any_.get("gross"), "UAN and ESIC IP" if bad_pf and bad_es else "UAN" if bad_pf else "ESIC IP",
                         (p or {}).get("uan") or "", ((p or {}).get("note") or "Not on the sheet") if bad_pf else "",
                         p.get("eePf") if p else None,
                         (e or {}).get("ip") or "", ((e or {}).get("note") or "Not on the sheet") if bad_es else "",
                         e.get("eeEsic", e.get("required")) if e else None,
                         "; ".join(x for x in (_hints(p) if bad_pf else "", _hints(e) if bad_es else "") if x),
                         _when(res.get("checked_at")), res.get("checked_by") or ""])
    title = "Employees with UAN / ESIC IP pending"
    note = ("PF or ESIC was deducted on the wage sheet, but the employee's UAN or ESIC IP number is blank or not valid, "
            "so the payment can't be traced in the ECR. Ask the vendor for the missing numbers.")
    return _book(title, note, month, customer, cols, rows, money, "What is missing", None)


def missing_in_ecr(month, customer=()):
    """Employees with PF / ESIC deducted and a valid UAN / IP number who are not in the PF / ESIC ECR."""
    cols = [("Vendor", 30), ("Customer", 26), ("Location (warehouse)", 22), ("Month of service", 13), ("Invoice month", 12), ("Wage sheet", 34),
            ("Sheet row", 9), ("Employee code", 14), ("Employee name", 26), ("Scheme", 8), ("UAN / ESIC IP number", 18), ("Gross wages", 13),
            ("Employee share deducted", 14), ("Amount due in ECR", 14), ("What the ECR should show", 34), ("Possible match in ECR", 44),
            ("Checked on", 17), ("Checked by", 14)]
    money = {"Gross wages", "Employee share deducted", "Amount due in ECR"}
    rows = []
    for (cu, wh, ve, wn), kinds in _sheets(db.ecr_results_with_rows(month, customer)).items():
        for kind in ("pf", "esic"):
            res = kinds.get(kind)
            pf = kind == "pf"
            for r in (res or {}).get("rows") or []:
                if r.get("status") != "missing":
                    continue
                rows.append([ve, cu, wh, service_label(month), month_label(month), wn, r.get("row"), r.get("code") or "", r.get("name") or "",
                             "PF" if pf else "ESIC", r.get("uan" if pf else "ip") or "", r.get("gross"),
                             r.get("eePf") if pf else r.get("eeEsic", r.get("required")), r.get("required"),
                             "Contribution remitted (EE + EPS + ER) on this UAN" if pf else "IP contribution on this IP number (amount due = employee 0.75% + employer 3.25%)",
                             _hints(r), _when(res.get("checked_at")), res.get("checked_by") or ""])
    title = "Employees missing in PF / ESIC ECR"
    note = ("PF or ESIC was deducted on the wage sheet and the UAN / IP number is valid, but the employee is not in the "
            "PF or ESIC ECR. Ask the vendor to deposit the contribution, or to confirm the possible match shown.")
    return _book(title, note, month, customer, cols, rows, money, "Scheme", "Scheme")


def _safe_title(name, used):
    base = re.sub(r"[\[\]:*?/\\]", " ", name).strip()[:28] or "Vendor"
    t, i = base, 2
    while t.lower() in used:
        t, i = "%s %d" % (base[:26], i), i + 1
    used.add(t.lower())
    return t


def _table(ws, cols, rows, money, tint_col, start=1, freeze=True):
    for c, (name, width) in enumerate(cols, 1):
        cell = ws.cell(start, c, name)
        cell.fill, cell.font, cell.alignment = HEAD_FILL, HEAD_FONT, Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(c)].width = width
    ws.row_dimensions[start].height = 32
    names = [name for name, _ in cols]
    for r, row in enumerate(rows, start + 1):
        for c, v in enumerate(row, 1):
            cell = ws.cell(r, c, v)
            cell.border = THIN
            if names[c - 1] in money and isinstance(v, (int, float)):
                cell.number_format = MONEY
        if tint_col:
            i = names.index(tint_col)
            ws.cell(r, i + 1).fill = PF_FILL if row[i] == "PF" else ESIC_FILL
    if freeze:
        ws.freeze_panes = ws.cell(start + 1, 4)
    ws.auto_filter.ref = "A%d:%s%d" % (start, get_column_letter(len(cols)), start + max(len(rows), 1))


def _book(title, note, month, customer, cols, rows, money, count_col, tint_col):
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    scope = ", ".join([customer] if isinstance(customer, str) else customer) or "All customers"
    ws["A1"], ws["A2"], ws["A3"] = title, "%s service (billed in %s invoices) · %s" % (service_label(month), month_label(month), scope), note
    ws["A1"].font, ws["A2"].font = Font(bold=True, size=14), Font(bold=True, color="4B5563")
    ws["A3"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells("A3:F3")
    ws.row_dimensions[3].height = 48
    ws["A4"] = "Generated %s from the ECR results saved on the Compliance summary." % datetime.now().strftime("%d %b %Y %H:%M")
    ws["A4"].font = Font(italic=True, color="6B7280")
    # One line per vendor: how many employees, at which locations
    ci = [name for name, _ in cols].index(count_col)
    per = {}
    for row in rows:
        v = per.setdefault(row[0], {"n": 0, "locs": set(), "custs": set(), "kinds": {}})
        v["n"] += 1
        v["locs"].add(row[2])
        v["custs"].add(row[1])
        v["kinds"][row[ci]] = v["kinds"].get(row[ci], 0) + 1
    kinds = sorted({k for v in per.values() for k in v["kinds"]})
    scols = [("Vendor", 34), ("Employees", 11)] + [(k, 16) for k in kinds] + [("Locations", 11), ("Location names", 50), ("Customers", 40)]
    srows = [[ve, v["n"]] + [v["kinds"].get(k, 0) for k in kinds] + [len(v["locs"]), ", ".join(sorted(v["locs"])), ", ".join(sorted(v["custs"]))]
             for ve, v in sorted(per.items(), key=lambda x: (-x[1]["n"], x[0]))]
    vendors = [r[0] for r in srows]
    if srows:
        srows.append(["Total", len(rows)] + [sum(r[2 + i] for r in srows) for i in range(len(kinds))] + [len({row[2] for row in rows}), "", ""])
    _table(ws, scols, srows, set(), None, start=6, freeze=False)
    if srows:
        for c in range(1, len(scols) + 1):
            ws.cell(6 + len(srows), c).font = Font(bold=True)
    else:
        ws["A7"] = "No employees found: every saved result is clean, or no ECR results are saved for this month yet."
    # Every employee on one sheet, then one sheet per vendor to send on
    used = {"summary", "all employees"}
    _table(wb.create_sheet("All employees"), cols, rows, money, tint_col)
    for ve in vendors:
        _table(wb.create_sheet(_safe_title(ve, used)), cols, [r for r in rows if r[0] == ve], money, tint_col)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), len(rows)
