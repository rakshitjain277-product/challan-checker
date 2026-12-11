"""Employee-wise PF and ESIC compliance: the wage sheet against the PF and ESIC ECRs.

PF:   an employee passes when the ECR's Contribution Remitted (EE + EPS + ER) is at least the
      employee PF on the wage sheet plus the matching 12% employer share (the same amount).
      "Employer PF @13%" on wage sheets also carries 1% EDLI/admin charges, which are paid on
      the challan as a whole, not per member, so it is shown but not required per member.
ESIC: an employee passes when the ESIC ECR's IP Contribution is at least the employee ESIC
      on the wage sheet.
Files are read in memory and never saved.
"""
import base64
import binascii
import io
import re

MAX_BYTES = 40 * 1024 * 1024
ROUNDING = 1  # a shortfall of up to ₹1 is shown as rounding, not as a failure
ESIC_TOTAL = 4 / 0.75  # ESIC employee 0.75% + employer 3.25%: total = employee share / 0.75 * 4


def upgrade_esic(res):
    """Rescale an ESIC result saved before amounts included the employer share (employee-only) to employee + employer.
    Works on {summary, rows} dicts; returns True when it changed something. Safe to run twice."""
    s = res.get("summary") if isinstance(res, dict) else None
    if not isinstance(s, dict) or s.get("esicBasis") == "total":
        return False
    t = lambda x: None if x is None else round(x * ESIC_TOTAL, 2)
    for k in ("required", "remitted", "shortfall"):
        if isinstance(s.get(k), (int, float)):
            s[k] = t(s[k])
    s["esicBasis"] = "total"
    for r in res.get("rows") or []:
        if "eeEsic" in r:
            continue
        ee = r.get("required") or 0
        r["eeEsic"], r["required"] = ee, t(ee)
        r["erEsic"] = round(r["required"] - ee, 2)
        r["remitted"], r["diff"] = t(r.get("remitted")), t(r.get("diff"))
    return True


class ComplianceError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def decode(data, what):
    data = re.sub(r"^data:[\w.+/-]*;base64,", "", (data or "").strip())
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ComplianceError("bad_file", "The %s couldn’t be read. Upload it again." % what)
    if not raw:
        raise ComplianceError("bad_file", "The %s is empty." % what)
    if len(raw) > MAX_BYTES:
        raise ComplianceError("too_big", "The %s is over 40 MB." % what)
    return raw


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[,\s₹]", "", str(v))
    try:
        return float(s)
    except ValueError:
        return None


def _clean(v):
    """Cell text as a person would read it: 101821519879.0 -> '101821519879'."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\.0+$", "", str(v).strip())


def _id(v, length):
    """UAN (12 digits) or ESIC IP number (10 digits) from a cell, or '' when the cell holds none."""
    t = _clean(v)
    if re.search(r"\d[.,]?\d*e\+?\d+$", t, re.I):  # 1.01822E+11: digits already lost in Excel
        return ""
    d = re.sub(r"\D", "", t)
    return d if len(d) == length else ""


def _id_note(v, what):
    """Why a UAN/IP cell couldn't be used, for the no-ID rows."""
    t = _clean(v)
    if not t or t in ("-", "--", "0", "na", "NA", "N/A", "nil", "NIL"):
        return "No %s on the wage sheet" % what
    if re.search(r"\d[.,]?\d*e\+?\d+$", t, re.I):
        return "%s is in scientific notation (%s); format the column as Number in Excel and upload again" % (what, t)
    return "%s “%s” isn’t %d digits" % (what, t, 12 if what == "UAN" else 10)


# ---------- wage sheet ----------

def _rows(raw, filename):
    name = (filename or "").lower()
    if name.endswith(".csv"):
        import csv
        text = raw.decode("utf-8-sig", errors="replace")
        return [list(r) for r in csv.reader(io.StringIO(text))]
    if raw[:4] == b"\xd0\xcf\x11\xe0":  # legacy .xls
        import xlrd
        try:
            book = xlrd.open_workbook(file_contents=raw)
        except Exception:
            raise ComplianceError("bad_file", "The wage sheet couldn’t be opened as an Excel file.")
        sheets = [[sh.row_values(i) for i in range(sh.nrows)] for sh in book.sheets()]
    else:
        import openpyxl
        try:
            book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise ComplianceError("bad_file", "The wage sheet couldn’t be opened. Use .xlsx, .xls or .csv.")
        sheets = [[list(r) for r in ws.iter_rows(values_only=True)] for ws in book.worksheets]
    # The sheet whose header names the most of the columns we need
    best, best_score = None, -1
    for rows in sheets:
        h = _find_header(rows)
        score = len(h[1]) if h else 0
        if score > best_score:
            best, best_score = rows, score
    return best or []


def preview_workbook(raw, filename="", max_rows=500, max_cols=80, max_sheets=30):
    """Every sheet of a wage sheet file as a grid of display strings, for viewing in the browser. Nothing is kept."""
    import datetime as _dt

    def show(v):
        if v is None:
            return ""
        if isinstance(v, bool):
            return "TRUE" if v else "FALSE"
        if isinstance(v, (_dt.datetime, _dt.date)):
            return v.strftime("%d-%m-%Y") if not isinstance(v, _dt.datetime) or not (v.hour or v.minute) else v.strftime("%d-%m-%Y %H:%M")
        if isinstance(v, float):
            if v.is_integer():
                return str(int(v))
            return ("%.2f" % v).rstrip("0").rstrip(".")
        return str(v).strip()

    def trim(rows, total_rows):
        grid = [[show(c) for c in r[:max_cols]] for r in rows[:max_rows]]
        while grid and not any(grid[-1]):
            grid.pop()
        width = max((max((j + 1 for j, c in enumerate(r) if c), default=0) for r in grid), default=0)
        grid = [(r + [""] * width)[:width] for r in grid]
        total_cols = max((len(r) for r in rows), default=0)
        return {"rows": grid, "totalRows": total_rows, "totalCols": total_cols,
                "truncated": total_rows > max_rows or total_cols > max_cols}

    name = (filename or "").lower()
    out = []
    if name.endswith(".csv"):
        import csv
        rows = [list(r) for r in csv.reader(io.StringIO(raw.decode("utf-8-sig", errors="replace")))]
        out.append(dict(trim(rows, len(rows)), name=filename.rsplit("/", 1)[-1] or "CSV"))
    elif raw[:4] == b"\xd0\xcf\x11\xe0":  # legacy .xls
        import xlrd
        try:
            book = xlrd.open_workbook(file_contents=raw)
        except Exception:
            raise ComplianceError("bad_file", "This file couldn’t be opened as an Excel file.")
        for sh in book.sheets()[:max_sheets]:
            rows = []
            for i in range(min(sh.nrows, max_rows)):
                row = []
                for c in sh.row(i)[:max_cols]:
                    if c.ctype == xlrd.XL_CELL_DATE:
                        try:
                            row.append(xlrd.xldate.xldate_as_datetime(c.value, book.datemode))
                            continue
                        except Exception:
                            pass
                    row.append(c.value)
                rows.append(row)
            out.append(dict(trim(rows, sh.nrows), name=sh.name, totalCols=sh.ncols, truncated=sh.nrows > max_rows or sh.ncols > max_cols))
    else:
        import openpyxl
        try:
            book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise ComplianceError("bad_file", "This file couldn’t be opened. Use .xlsx, .xls or .csv.")
        for ws in book.worksheets[:max_sheets]:
            rows = [list(r) for r in ws.iter_rows(max_row=max_rows, max_col=max_cols, values_only=True)]
            total_rows, total_cols = ws.max_row or len(rows), ws.max_column or 0
            out.append(dict(trim(rows, total_rows), name=ws.title, totalCols=total_cols,
                            truncated=(total_rows or 0) > max_rows or (total_cols or 0) > max_cols))
    return {"sheets": out}


def _norm(s):
    return re.sub(r"[^a-z0-9%@]+", " ", re.sub(r"\s+%", "%", str(s or "").lower())).strip()


def _has(h, *words):
    """Any of the words in the header, as a word of its own (digits may touch it: "pf12%")."""
    # Words: no letter on either side. Rates ("12%", "0 75%"): not part of a longer number ("3 25%" isn't "25%").
    return any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])" if w[0].isalpha()
                         else r"(?<!\d)(?<!\d )" + re.escape(w) + r"(?!\d)", h) for w in words)


_NOT_AMOUNT = ("wage", "wages", "gross", "paid", "admin", "edli", "no", "number", "uan", "code", "rate", "arrear", "basic", "earning", "earnings")
_EMPLOYER = ("employer", "er", "empr", "emplr", "company", "13%", "3 25%", "25%", "3 25", "4 75%")
_EMPLOYEE = ("employee", "ee", "emp", "empl", "deduction", "deductions", "ded", "share", "12%", "0 75%", "75%", "contribution", "contri")

COLUMNS = {
    # "UAN", "Uan No.", "UAN Number", "Universal Account Number", "PF UAN"
    "uan": lambda h: _has(h, "uan") or "universal account" in h,
    # "Esic", "ESIC. NO.", "ESI No", "IP No", "Insurance No", "ESIC IP Number"
    "ip": lambda h: bool(re.fullmatch(r"(esic|esi)( ip)?( no| number| num)?|(ip|insurance)( no| number)|esic ip( no| number)?", h)),
    # Amount columns may be split (e.g. "PF12% (1-16)" and "PF12% (17-30)"); every match is added up
    "eePf": lambda h: _has(h, "pf", "epf") and _has(h, *_EMPLOYEE) and not _has(h, *_EMPLOYER, *_NOT_AMOUNT),
    "erPf": lambda h: _has(h, "pf", "epf") and _has(h, *_EMPLOYER) and not _has(h, *_NOT_AMOUNT),
    "eeEsic": lambda h: _has(h, "esic", "esi") and _has(h, *_EMPLOYEE) and not _has(h, *_EMPLOYER, *_NOT_AMOUNT, "ip"),
    "name": lambda h: h in ("name", "full name", "employee full name") or bool(re.fullmatch(
        r"(employee|emp|associate|staff|worker|workman|labour|member)s? (full )?name|name of (the )?(employee|associate|staff|worker|workman|labour|member)s?", h)),
    "code": lambda h: h in ("emp code", "employee code", "emp id", "employee id", "id", "code", "emp no", "employee no", "ecode",
                            "e code", "staff id", "associate id", "worker id", "emp code no"),
    "gross": lambda h: h in ("gross", "gross salary", "gross earned", "earned gross", "gross wages", "gross pay", "total gross",
                             "grosssalarytotal a", "gross salary total", "total earnings", "earned total", "earnings total"),
    "location": lambda h: h in ("location", "site", "branch", "site name", "work location"),
    "agency": lambda h: h in ("agency", "agency name", "vendor", "vendor name", "contractor", "contractor name"),
}
LABELS = {"uan": "UAN", "ip": "ESIC IP number", "eePf": "Employee PF", "erPf": "Employer PF", "eeEsic": "Employee ESIC",
          "name": "Name", "code": "Employee code", "gross": "Gross", "location": "Location"}
MULTI = ("eePf", "erPf", "eeEsic", "uan", "ip")


AMOUNTS = ("eePf", "erPf", "eeEsic")


def _groups(above, row):
    """Merged headings in the row above, spread over the columns under them: "DED Employee" over "PF | ESI | PT".
    A group ends at a blank sub-heading or when a sub-heading repeats ("PF" again belongs to another group)."""
    out, label, seen = {}, "", set()
    for j in range(len(row)):
        a, h = _norm(above[j]) if j < len(above) else "", _norm(row[j])
        if a:
            label, seen = a, set()
        if not h or h in seen:
            label, seen = ("", set()) if not a else (label, seen)
        if label and h:
            out[j] = label
            seen.add(h)
    return out


def _find_header(rows):
    """The first of the top 40 rows that names a UAN or ESIC column, with the columns it names."""
    for i, row in enumerate(rows[:40]):
        cols = {}
        group = _groups(rows[i - 1], row) if i > 0 else {}
        for j, cell in enumerate(row):
            h = _norm(cell)
            if not h or len(h) > 60:
                continue
            # A bare "PF" / "ESI" takes its meaning from a merged heading above it ("DED Employee", "Employer Contribution")
            gh = (group[j] + " " + h) if j in group else None
            # …and that meaning wins: "ESI" under "DED Employee" is the employee's ESIC amount, not an ESI number column
            hit = next((k for k in AMOUNTS if COLUMNS[k](gh)), None) if gh else None
            if hit:
                cols.setdefault(hit, []).append(j)
                continue
            # "TOTAL" under "EARNED" is the month's earned gross
            if gh and COLUMNS["gross"](gh):
                cols["gross"] = j
                continue
            # A bare "PF" with no heading above says nothing about whose share it is; kept aside and used only when
            # the sheet has no other Employee PF column (the ECR then tells whether it is the employee share or the total)
            if not gh and h in ("pf", "epf"):
                cols.setdefault("pfBare", []).append(j)
                continue
            for key, test in COLUMNS.items():
                if not test(h):
                    continue
                if key in MULTI:
                    cols.setdefault(key, []).append(j)
                elif key not in cols or key == "gross":  # "gross" appears twice; the last is the month's earned gross
                    cols[key] = j
                break  # one meaning per header
        if "uan" in cols or "ip" in cols:
            return i, cols
    return None


def read_wage_sheet(raw, filename=""):
    rows = _rows(raw, filename)
    found = _find_header(rows)
    if not found:
        raise ComplianceError("no_header", "The wage sheet has no UAN or ESIC column in its first 40 rows. "
                                           "Name the columns “UAN” and “ESIC IP No” and upload again.")
    head, cols = found
    body = rows[head + 1:]
    header = rows[head]
    # A bare "ESIC" / "ESI" column without a single IP number in it holds amounts, not IP numbers
    if "ip" in cols:
        def amounts_only(j):
            cells = [r[j] for r in body if j < len(r)]
            return _norm(header[j]) in ("esic", "esi") and not any(_id(v, 10) for v in cells) and any(_num(v) is not None for v in cells)
        bare = [j for j in cols["ip"] if amounts_only(j)]
        cols["ip"] = [j for j in cols["ip"] if j not in bare]
        if bare:
            cols["esicBare"] = bare
        if not cols["ip"]:
            del cols["ip"]
    # Some sheets have two UAN or ESIC columns, one of them blank or "-": use the one with the most numbers
    for key, length in (("uan", 12), ("ip", 10)):
        if key in cols:
            cols[key] = max(cols[key], key=lambda j: sum(1 for r in body if j < len(r) and _id(r[j], length)))
    # Bare "PF" / "ESIC" amounts stand in only when the sheet has no Employee PF / ESIC column. The first one is used:
    # it sits with the deductions; a later one is usually a reconciliation column ("PF | Paid PF") and must not be added in.
    basis = {}
    for bare, key, kind in (("pfBare", "eePf", "pf"), ("esicBare", "eeEsic", "esic")):
        if bare in cols:
            if key not in cols:
                cols[key], basis[kind] = cols[bare][:1], "auto"
            del cols[bare]
    get = lambda r, k: r[cols[k]] if k in cols and cols[k] < len(r) else None

    def total(r, k):
        vals = [_num(r[j]) for j in cols.get(k, []) if j < len(r)]
        vals = [v for v in vals if v is not None]
        return sum(vals) if vals else None
    people = []
    for n, r in enumerate(body, start=head + 2):
        name = _clean(get(r, "name"))
        uan, ip = _id(get(r, "uan"), 12), _id(get(r, "ip"), 10)
        ee_pf, ee_esic = total(r, "eePf"), total(r, "eeEsic")
        if not (name or uan or ip) or re.fullmatch(r"(grand\s*|sub\s*)?total.*", name.lower()):
            continue
        if not name and not any([ee_pf, ee_esic]):
            continue  # totals row or blank row
        people.append({
            "row": n, "code": _clean(get(r, "code")), "name": name,
            "location": _clean(get(r, "location")), "agency": _clean(get(r, "agency")), "gross": _num(get(r, "gross")),
            "uan": uan, "ip": ip, "uanRaw": _clean(get(r, "uan")), "ipRaw": _clean(get(r, "ip")),
            "uanNote": "" if uan else _id_note(get(r, "uan"), "UAN"), "ipNote": "" if ip else _id_note(get(r, "ip"), "ESIC IP number"),
            "eePf": ee_pf or 0, "erPf": total(r, "erPf") or 0, "eeEsic": ee_esic or 0,
        })
    title = lambda j: _clean(header[j]) if j < len(header) else "column %d" % (j + 1)
    used = {k: (" + ".join(title(j) for j in v) if isinstance(v, list) else title(v)) for k, v in cols.items()}
    missing = [LABELS[k] for k in ("eePf", "eeEsic", "uan", "ip") if k not in cols]
    # No column is headed as the ESIC IP number: keep any column that mostly holds 10-digit numbers.
    # The ESIC check uses one only if its numbers are found in the ECR (a phone number column won't be).
    ip_candidates = []
    if "ip" not in cols and people:
        taken = {j for v in cols.values() for j in (v if isinstance(v, list) else [v])}
        width = max((len(r) for r in body), default=0)
        for j in range(width):
            if j in taken or _has(_norm(title(j)), "mobile", "phone", "contact", "account", "bank", "aadhar", "aadhaar", "ifsc", "uan", "pan"):
                continue
            ids = {p["row"]: _id(body[p["row"] - head - 2][j], 10) if j < len(body[p["row"] - head - 2]) else "" for p in people}
            if sum(1 for v in ids.values() if v) >= max(3, len(people) // 2):
                ip_candidates.append({"col": j, "title": title(j), "ids": ids})
    return {"people": people, "columns": sorted(cols), "used": {LABELS.get(k, k): v for k, v in used.items()},
            "headerRow": head + 1, "missing": missing, "basis": basis, "ipCandidates": ip_candidates}


def _resolve_ip(wage, members):
    """The sheet has no column headed as the ESIC IP number: use the unlabelled 10-digit column whose numbers the ECR knows.
    Returns (wage, note)."""
    cands = wage.get("ipCandidates") or []
    if not cands:
        return wage, ""
    best = max(cands, key=lambda c: sum(1 for v in c["ids"].values() if v in members))
    hits, n = sum(1 for v in best["ids"].values() if v in members), sum(1 for v in best["ids"].values() if v)
    if hits < max(2, n * 0.3):
        return wage, ""
    people = []
    for p in wage["people"]:
        ip = best["ids"].get(p["row"], "")
        people.append(dict(p, ip=ip, ipRaw=ip, ipNote="" if ip else "No ESIC IP number on the wage sheet"))
    used = dict(wage["used"], **{LABELS["ip"]: best["title"] or "column %d" % (best["col"] + 1)})
    wage = dict(wage, people=people, used=used, missing=[m for m in wage["missing"] if m != LABELS["ip"]], columns=sorted(set(wage["columns"]) | {"ip"}))
    return wage, ("No column is headed as the ESIC IP number, so the IP numbers were read from column “%s” (column %d): %d of its %d numbers are in the ESIC ECR."
                  % (best["title"], best["col"] + 1, hits, n))


def _resolve_basis(kind, wage, members):
    """A bare "PF" / "ESIC" amount column is either the employee's share or the employee + employer total.
    The ECR decides: the reading that matches more of the employees found in it wins.
    Returns (people with the employee share filled in, note for the result or "")."""
    if (wage.get("basis") or {}).get(kind) != "auto":
        return wage["people"], ""
    pf = kind == "pf"
    idk, amk = ("uan", "eePf") if pf else ("ip", "eeEsic")
    ee_votes = total_votes = 0
    for p in wage["people"]:
        m = members.get(p[idk]) if p[idk] else None
        amt = p[amk]
        if not m or not amt:
            continue
        ee, total = (m["ee"], m["remitted"]) if pf else (m["contribution"], m["contribution"] * 4 / 0.75)
        tol = max(2, amt * 0.01)
        ee_votes += abs(amt - ee) <= tol
        total_votes += abs(amt - total) <= tol
    col = wage["used"].get(LABELS[amk]) or ("PF" if pf else "ESIC")
    if total_votes > ee_votes:
        share = 0.5 if pf else 0.75 / 4
        people = [dict(p, **{amk: p[amk] * share}) for p in wage["people"]]
        return people, ("The sheet’s “%s” column matches the ECR’s employee + employer total for %d employee%s, so it is read as the total "
                        "and the employee share taken as %s of it." % (col, total_votes, "" if total_votes == 1 else "s", "half" if pf else "0.75 / 4"))
    if ee_votes:
        return wage["people"], ("The sheet’s “%s” column matches the ECR’s employee share for %d employee%s, so it is read as the employee share."
                                % (col, ee_votes, "" if ee_votes == 1 else "s"))
    return wage["people"], ("The sheet’s “%s” column doesn’t say whose share it is and no employee in the ECR settles it; it is read as the employee share." % col)


# ---------- ECR PDFs ----------

def _lines(page):
    """Words of a PDF page grouped into lines by their vertical centre, as the page is shown."""
    import fitz
    words = page.get_text("words")
    if page.rotation:  # landscape ECRs are rotated pages; put the words where the reader sees them
        mat = page.rotation_matrix
        words = [tuple(fitz.Rect(w[:4]) * mat) + tuple(w[4:]) for w in words]
    words = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines, cur, y = [], [], None
    for w in words:
        cy = (w[1] + w[3]) / 2
        if y is not None and abs(cy - y) > 3:
            lines.append(sorted(cur, key=lambda w: w[0]))
            cur = []
        cur.append(w)
        y = cy if len(cur) == 1 else y
    if cur:
        lines.append(sorted(cur, key=lambda w: w[0]))
    return lines


def _open_pdf(raw, what):
    import fitz
    try:
        doc = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        raise ComplianceError("bad_file", "The %s couldn’t be opened as a PDF." % what)
    if doc.page_count == 0:
        raise ComplianceError("bad_file", "The %s has no pages." % what)
    return doc


def _read_pf_return_file(doc):
    """EPFO's "Contribution Return File" layout: one block per member with the rows Due Amount / Paid Amount /
    Balance (UAN and name on this row) / Current file / Balance after, and the columns EPF (employee share),
    EPS, EPF-EPS diff (employer share less EPS) and Refund of advance. What this return remits is "Current file"."""
    info = {}
    lines = _lines(doc[0])
    # Labels and their values sit on the next line, in two columns (left labels at the margin, right ones mid-page)
    labels = {"Name of Establishment": "establishment", "Establishment Id": "establishmentId", "Wage Month": "wageMonth",
              "Contribution File Id": "returnFileId"}
    mid = doc[0].rect.width / 2
    for i, ln in enumerate(lines[:-1]):
        nxt = lines[i + 1]
        for side in (lambda w: w[0] < mid, lambda w: w[0] >= mid):
            label = " ".join(w[4] for w in ln if side(w))
            if label in labels:
                info[labels[label]] = " ".join(w[4] for w in nxt if side(w)).strip()
    num = lambda t: int(re.sub(r"[^\d]", "", t)) if re.fullmatch(r"[#*]?\d+", t) else None
    members, seen, repeated = {}, set(), 0
    block, blocks = None, []
    for page in doc:
        for ln in _lines(page):
            toks = [w[4] for w in ln]
            if info.get("establishmentId") and info["establishmentId"] in toks:
                continue  # page footer
            if "Due" in toks and "Amount" in toks:
                block = []
                blocks.append(block)
            if block is not None:
                block.append(ln)
            if "Balance" in toks and "after" in toks:
                block = None
    for b in blocks:
        uan_w = next((w for ln in b for w in ln if re.fullmatch(r"\*?1\d{11}", w[4])), None)
        cur = next((ln for ln in b if [w[4] for w in ln][:2] == ["Current", "file"]), None)
        if not uan_w or not cur:
            continue
        nums = [num(w[4]) for w in cur[2:] if num(w[4]) is not None]
        if len(nums) < 3:
            continue
        ee, eps, er = nums[:3]
        label_x = cur[0][0]
        name = " ".join(w[4] for ln in b for w in ln if uan_w[2] < w[0] < label_x - 2 and re.search(r"[A-Za-z]", w[4]))
        uan = uan_w[4].lstrip("*")
        sr = next((w[4] for ln in b for w in ln if w[2] <= uan_w[0] and re.fullmatch(r"\d+", w[4])), "")
        sig = (sr, uan, ee, eps, er)
        if sig in seen:
            repeated += 1
            continue
        seen.add(sig)
        m = members.setdefault(uan, {"uan": uan, "name": name, "gross": 0, "epfWages": 0, "ee": 0, "eps": 0, "er": 0, "lines": 0})
        m.update(ee=m["ee"] + ee, eps=m["eps"] + eps, er=m["er"] + er, lines=m["lines"] + 1)
    if not members:
        raise ComplianceError("no_members", "No member rows were found in the PF ECR.")
    for m in members.values():
        m["remitted"] = m["ee"] + m["eps"] + m["er"]
    info["pages"], info["repeatedRows"], info["members"] = doc.page_count, repeated, len(members)
    return {"info": info, "members": members}


def read_pf_ecr(raw):
    doc = _open_pdf(raw, "PF ECR")
    first = doc[0].get_text()
    if "CONTRIBUTION RETURN FILE" in first.upper():
        return _read_pf_return_file(doc)
    if "UAN" not in first or "Contribution" not in first:
        raise ComplianceError("not_pf_ecr", "That PDF doesn’t look like an EPFO ECR return statement.")
    info = {}
    text = "\n".join(" ".join(w[4] for w in line) for line in _lines(doc[0]))
    for key, pat in (("establishment", r"Name of Establishment\s+(.+)"), ("establishmentId", r"Establishment Id\s+(\S+)"),
                     ("wageMonth", r"Return\s*\)?\s*:\s*([A-Za-z]{3}\s*\d{4})"), ("returnFileId", r"Return File Id\s+(\d+)"),
                     ("totalMembers", r"Total Members\s+(\d+)")):
        m = re.search(pat, text)
        if m:
            info[key] = m.group(1).strip()
    members, seen, repeated = {}, set(), 0
    for page in doc:
        lines = _lines(page)
        ycen = lambda ln: (ln[0][1] + ln[0][3]) / 2
        is_row = lambda ln: any(re.fullmatch(r"1\d{11}", w[4]) for w in ln)
        # Name columns: "Name as per Return" | "Name as per UAN Repository" (the official name, preferred)
        # Header titles are centred, so the boundary is halfway between the end of "Return" and the start of "UAN Repository"
        repo_x = next(((ln[k - 2][2] + ln[k - 1][0]) / 2 + 2 for ln in lines for k, w in enumerate(ln)
                       if w[4] == "Repository" and k >= 2 and ln[k - 1][4] == "UAN" and ln[k - 2][4] == "Return"), None)
        for i, line in enumerate(lines):
            toks = [w[4] for w in line]
            at = next((k for k, t in enumerate(toks) if re.fullmatch(r"1\d{11}", t)), None)
            if at is None:
                continue
            nums = [w for w in line[at + 1:] if re.fullmatch(r"\d+", w[4])]
            if len(nums) < 7:
                continue
            gross, epf, eps, edli, ee, eps_c, er = (int(w[4]) for w in nums[:7])
            x_lo, x_hi = line[at][2], nums[0][0]
            # A wrapped name sits on the lines just above and below the (vertically centred) UAN line
            near = [line]
            for j in (i - 1, i + 1, i - 2, i + 2):
                if 0 <= j < len(lines) and not is_row(lines[j]):
                    others = [ycen(ln) for ln in lines if ln is not line and is_row(ln)]
                    gap = abs(ycen(lines[j]) - ycen(line))
                    if gap < 20 and all(gap < abs(ycen(lines[j]) - y) for y in others):
                        near.append(lines[j])
            near.sort(key=ycen)
            name_words = [w for ln in near for w in ln if x_lo < w[0] < x_hi and re.search(r"[A-Za-z]", w[4])]
            repo = [w[4] for w in name_words if repo_x is not None and w[0] >= repo_x - 2]
            ret = [w[4] for w in name_words if repo_x is None or w[0] < repo_x - 2]
            names = " ".join(repo or ret)
            uan = toks[at]
            # The same row printed twice (a repeated page) counts once; real repeat rows carry their own serial number
            sig = (toks[at - 1] if at else "", uan, gross, epf, ee, eps_c, er)
            if sig in seen:
                repeated += 1
                continue
            seen.add(sig)
            m = members.setdefault(uan, {"uan": uan, "name": names, "gross": 0, "epfWages": 0, "ee": 0, "eps": 0, "er": 0, "lines": 0})
            m.update(gross=m["gross"] + gross, epfWages=m["epfWages"] + epf, ee=m["ee"] + ee, eps=m["eps"] + eps_c, er=m["er"] + er, lines=m["lines"] + 1)
    if not members:
        raise ComplianceError("no_members", "No member rows were found in the PF ECR.")
    for m in members.values():
        m["remitted"] = m["ee"] + m["eps"] + m["er"]
    info["pages"], info["repeatedRows"], info["members"] = doc.page_count, repeated, len(members)
    return {"info": info, "members": members}


def read_esic_ecr(raw):
    doc = _open_pdf(raw, "ESIC ECR")
    first = doc[0].get_text()
    if "IP Number" not in first and "IP Contribution" not in first:
        raise ComplianceError("not_esic_ecr", "That PDF doesn’t look like an ESIC contribution history (ECR).")
    info = {}
    m = re.search(r"Contribution History Of\s+(\d{17})\s+for\s+(\S+)", first)
    if m:
        info["employerCode"], info["period"] = m.group(1), m.group(2)
    members, seen, repeated = {}, set(), 0
    for page in doc:
        lines = _lines(page)
        for i, line in enumerate(lines):
            at = next((k for k, w in enumerate(line) if re.fullmatch(r"\d{10}", w[4])), None)
            if at is None:
                continue
            rest = line[at + 1:]
            money = [w for w in rest if re.fullmatch(r"[\d,]+\.\d{2}", w[4])]
            if len(money) < 2:
                continue
            ip, x_ip = line[at][4], line[at][0]
            nums = [w for w in rest if re.fullmatch(r"[\d,.]+", w[4])]
            x_num = nums[0][0] if nums else money[0][0]
            ints = [w[4] for w in nums if re.fullmatch(r"\d{1,2}", w[4])]
            # Columns: IP number | IP name | days | wages | IP contribution | reason
            name = [w[4] for w in rest if x_ip < w[0] < x_num and re.search(r"[A-Za-z]", w[4])]
            reason = [w[4] for w in rest if w[0] > money[1][2] and re.search(r"[A-Za-z]", w[4])]
            if not name:  # wrapped name cell: the neighbouring line, same column
                for j in (i + 1, i - 1, i + 2):
                    if 0 <= j < len(lines) and not any(re.fullmatch(r"\d{10}", w[4]) for w in lines[j]):
                        name = [w[4] for w in lines[j] if x_ip < w[0] < x_num and re.search(r"[A-Za-z]", w[4])]
                        if name:
                            break
            # ESIC lists each IP once per employer code; the same row again is a repeated page
            sig = (ip, ints[0] if ints else "", money[0][4], money[1][4])
            if sig in seen:
                repeated += 1
                continue
            seen.add(sig)
            mm = members.setdefault(ip, {"ip": ip, "name": " ".join(name), "reason": " ".join(reason), "days": 0, "wages": 0.0, "contribution": 0.0, "lines": 0})
            mm.update(days=mm["days"] + (int(ints[0]) if ints else 0), wages=mm["wages"] + _num(money[0][4]),
                      contribution=mm["contribution"] + _num(money[1][4]), lines=mm["lines"] + 1)
    if not members:
        raise ComplianceError("no_members", "No IP rows were found in the ESIC ECR.")
    info["pages"], info["repeatedRows"], info["members"] = doc.page_count, repeated, len(members)
    return {"info": info, "members": members}


# ---------- comparison ----------

def _tone(paid, need):
    if need <= 0:
        return "na"
    if paid >= need:
        return "pass"
    return "rounding" if need - paid <= ROUNDING else "fail"


def _near(a, b):
    """True when two IDs differ by one digit or by two neighbouring digits swapped (typing slips)."""
    if len(a) != len(b) or a == b:
        return False
    diff = [i for i in range(len(a)) if a[i] != b[i]]
    return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])


def _name_key(s):
    return frozenset(t for t in re.sub(r"[^A-Z ]", " ", str(s or "").upper()).split() if len(t) > 1)


def _suggest(person_id, name, members, amount, key, name_keys):
    """ECR members that are probably this employee: a one-slip ID, or the same name with the same employee amount."""
    want = _name_key(name)
    out = []
    for mid, m in members.items():
        typo = bool(person_id) and _near(person_id, mid)
        if not typo:
            if not (want and amount > 0 and abs(m[key] - amount) <= ROUNDING):
                continue
            theirs = name_keys.get(mid)
            if not (theirs and (want <= theirs or theirs <= want)):
                continue
        out.append({"id": mid, "name": m["name"], "amount": m[key],
                    "why": "differs by one digit or a swapped pair (typo?)" if typo else "same name and amount"})
    out.sort(key=lambda s: s["why"] == "same name and amount")
    return out[:3]


def _compare(kind, wage, ecr):
    pf = kind == "pf"
    idk, rawk, notek = ("uan", "uanRaw", "uanNote") if pf else ("ip", "ipRaw", "ipNote")
    ip_note = ""
    if not pf:
        wage, ip_note = _resolve_ip(wage, ecr["members"])
    name_keys = {}
    if any(not p[idk] or p[idk] not in ecr["members"] for p in wage["people"]):
        name_keys = {mid: _name_key(m["name"]) for mid, m in ecr["members"].items()}
    rows = []
    # Without the Employee PF / ESIC column every amount reads as ₹0, which would pass everyone: mark them unverifiable instead
    no_amount = ("eePf" if pf else "eeEsic") not in wage["columns"]
    people, basis_note = _resolve_basis(kind, wage, ecr["members"])
    # ESIC amounts are shown as employee + employer (0.75% + 3.25%): the ECR lists only the IP (employee) contribution,
    # so both sides are scaled by 4 / 0.75. Pass / fail / ₹1 rounding is still judged on the employee share.
    tot = (lambda x: x) if pf else (lambda x: round(x * ESIC_TOTAL, 2))
    for p in people:
        ee_need = p["eePf"] * 2 if pf else p["eeEsic"]
        need = ee_need if pf else tot(ee_need)
        base = {"row": p["row"], "code": p["code"], "name": p["name"], idk: p[idk] or ("" if p[rawk] in ("0", "-", "--") else p[rawk]), "gross": p["gross"], "required": need}
        if pf:
            base.update(eePf=p["eePf"], erPf=p["erPf"])
        else:
            base.update(eeEsic=p["eeEsic"], erEsic=round(need - p["eeEsic"], 2))
        m = ecr["members"].get(p[idk]) if p[idk] else None
        if no_amount:
            paid = tot(m["remitted"] if pf else m["contribution"]) if m else None
            rows.append(dict(base, status="unverified", ecr=m, remitted=paid, diff=None,
                             note="No Employee %s column on the wage sheet, so the amount due is unknown%s" % ("PF" if pf else "ESIC", "" if m else "; not in ECR")))
            continue
        if ee_need <= 0:
            # Nothing deducted on the wage sheet, so nothing is due: compliant whether or not the ECR lists them
            paid = tot(m["remitted"] if pf else m["contribution"]) if m else 0
            rows.append(dict(base, status="pass", zeroDue=True, ecr=m, remitted=paid, diff=paid,
                             note="No %s deducted on the wage sheet (₹0 due)%s" % ("PF" if pf else "ESIC", "" if m else "; not in ECR")))
            continue
        if m:
            ee_paid = m["remitted"] if pf else m["contribution"]
            paid = tot(ee_paid)
            rows.append(dict(base, status=_tone(ee_paid, ee_need), ecr=m, remitted=paid, diff=round(paid - need, 2)))
            continue
        # Not found: point at the ECR row that is probably this person (employee share: EE for PF, IP contribution for ESIC)
        hints = _suggest(p[idk], p["name"], ecr["members"], p["eePf"] if pf else p["eeEsic"], "ee" if pf else "contribution", name_keys)
        if p[idk]:
            rows.append(dict(base, status="missing", ecr=None, remitted=None, diff=-need, hints=hints))
        else:
            rows.append(dict(base, status="no_id", ecr=None, remitted=None, diff=None, note=p[notek], hints=hints))
    out = _summary(kind, rows, ecr["info"], wage)
    out["ecrEstablishments"] = _establishments(kind, rows, ecr)
    if basis_note or ip_note:
        out["wageNote"] = " ".join(x for x in (ip_note, basis_note) if x)
    return out


def _establishments(kind, rows, ecr):
    """The ECR establishments (PF establishment ID / ESIC employer code) this sheet's employees were found in,
    with the establishment's whole headcount: PF "Total Members" (all India), else the members listed in the file."""
    files = ecr.get("files")
    out = {}

    def add(info, fallback, n=1):
        key = info.get("establishmentId") or info.get("employerCode") or ""
        e = out.setdefault(key or "file:" + fallback, {"id": key, "name": info.get("establishment") or "", "kind": kind,
                                                     "total": 0, "fromHeader": False, "matched": 0, "identified": bool(key)})
        tm = int(info.get("totalMembers") or 0)
        total = tm or int(info.get("members") or 0)
        if total > e["total"] or (tm and not e["fromHeader"]):
            e["total"], e["fromHeader"] = total, bool(tm) or e["fromHeader"]
        e["matched"] += n

    if files is None:  # one ECR uploaded with the sheet
        add(ecr["info"], "ECR", sum(1 for r in rows if r.get("ecr")))
    else:
        for r in rows:
            for src in (r.get("ecr") or {}).get("sources") or []:
                if src in files:
                    add(files[src], src)
    return sorted(out.values(), key=lambda e: -e["matched"])


def check_pf(wage, ecr):
    return _compare("pf", wage, ecr)


def check_esic(wage, ecr):
    return _compare("esic", wage, ecr)


def _most_common(values):
    import collections
    c = collections.Counter(v for v in values if v and v not in ("-", "0"))
    return c.most_common(1)[0][0] if c else ""


def _summary(kind, rows, info, wage):
    count = lambda s: sum(1 for r in rows if r["status"] == s)
    checked = [r for r in rows if r["status"] != "na"]
    short = [r for r in rows if r["status"] in ("fail", "missing")]
    return {
        "kind": kind, "info": info, "wageMissing": wage["missing"], "wageColumns": wage["used"], "headerRow": wage["headerRow"],
        # What the sheet says about where and for whom, used to suggest the location + vendor it belongs to
        "wageLocation": _most_common(p.get("location") for p in wage["people"]),
        "wageAgency": _most_common(p.get("agency") for p in wage["people"]),
        "summary": {
            "employees": len(rows), "checked": len(checked), "pass": count("pass"), "rounding": count("rounding"),
            "fail": count("fail"), "missing": count("missing"), "noId": count("no_id"), "notApplicable": count("na"), "unverified": count("unverified"),
            "zeroDue": sum(1 for r in rows if r.get("zeroDue")),
            "required": round(sum(r["required"] for r in checked), 2),
            "remitted": round(sum(r["remitted"] or 0 for r in checked), 2),
            "shortfall": round(sum(-(r["diff"] or 0) for r in short if (r["diff"] or 0) < 0), 2),
            **({} if kind == "pf" else {"esicBasis": "total"}),
        },
        "rows": rows,
    }


# ---------- whole-folder runs: every ECR pooled into one lookup ----------

def _sheets_of(raw, filename):
    """Every sheet of a .csv / .xls / .xlsx as lists of cells."""
    if (filename or "").lower().endswith(".csv"):
        import csv
        return [[list(r) for r in csv.reader(io.StringIO(raw.decode("utf-8-sig", errors="replace")))]]
    if raw[:4] == b"\xd0\xcf\x11\xe0":
        import xlrd
        book = xlrd.open_workbook(file_contents=raw)
        return [[sh.row_values(i) for i in range(sh.nrows)] for sh in book.sheets()]
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    return [[list(r) for r in ws.iter_rows(values_only=True)] for ws in book.worksheets]


_ESIC_TABLE_COLS = {"ip": ("ipno", "ipnumber", "insurancenumber"), "name": ("ipname", "name"), "days": ("nodayswork", "noofdays", "days"),
                    "wages": ("totalwages", "wages", "totalmonthlywages"), "contribution": ("ipcontribution",), "reason": ("reason",)}


def read_esic_ecr_table(raw, filename=""):
    """ESIC 'View Contribution History' exported as CSV / Excel: IPNo | IPName | NoDaysWork | TotalWages | IPContribution | REASON.
    Returns the same shape as read_esic_ecr, or None when the file isn't one."""
    try:
        sheets = _sheets_of(raw, filename)
    except Exception:
        return None
    for rows in sheets:
        info, cols, members, seen, repeated = {}, None, {}, set(), 0
        for row in rows:
            cells = [_clean(c) for c in row]
            line = " ".join(cells)
            m = re.search(r"Employer\s*Code\s*:?\s*(\d{17})", line, re.I)
            if m:
                info["employerCode"] = m.group(1)
            m = re.search(r"Contribution\s*Period\s*:?\s*([A-Za-z]{3,9}\s*-?\s*\d{4})", line, re.I)
            if m:
                info["period"] = re.sub(r"[\s-]", "", m.group(1))
            keys = [re.sub(r"[^a-z]", "", c.lower()) for c in cells]
            if cols is None:
                found = {f: next((i for i, k in enumerate(keys) if k in names), None) for f, names in _ESIC_TABLE_COLS.items()}
                if found["ip"] is not None and found["contribution"] is not None:
                    cols = found
                continue
            get = lambda f: cells[cols[f]] if cols[f] is not None and cols[f] < len(cells) else ""
            ip = _id(get("ip"), 10)
            if not ip:
                continue
            days, wages, contrib = _num(get("days")) or 0, _num(get("wages")) or 0.0, _num(get("contribution")) or 0.0
            sig = (ip, days, wages, contrib)
            if sig in seen:
                repeated += 1
                continue
            seen.add(sig)
            reason = get("reason")
            mm = members.setdefault(ip, {"ip": ip, "name": get("name"), "reason": "" if reason in ("-", "--") else reason,
                                         "days": 0, "wages": 0.0, "contribution": 0.0, "lines": 0})
            mm.update(days=mm["days"] + int(days), wages=mm["wages"] + wages, contribution=mm["contribution"] + contrib, lines=mm["lines"] + 1)
        if members:
            info["pages"], info["repeatedRows"], info["members"], info["format"] = 1, repeated, len(members), "table"
            return {"info": info, "members": members}
    return None


def read_ecr(raw, filename=""):
    """('pf' | 'esic', parsed ECR), or (None, reason) for a file that is neither (challans, receipts, wage sheets)."""
    import fitz
    if raw[:5] != b"%PDF-" and re.search(r"\.(csv|xlsx|xlsm|xls)$", filename or "", re.I):
        t = read_esic_ecr_table(raw, filename)
        return ("esic", t) if t else (None, "Not an ECR")
    try:
        doc = fitz.open(stream=raw, filetype="pdf")
        first = doc[0].get_text() if doc.page_count else ""
    except Exception:
        return None, "Not a readable PDF"
    if "Contribution History Of" in first or ("IP Number" in first and "IP Contribution" in first):
        return "esic", read_esic_ecr(raw)
    if "RETURN STATEMENT" in first.upper() or "CONTRIBUTION RETURN FILE" in first.upper() or ("UAN" in first and "Contribution Remitted" in first):
        return "pf", read_pf_ecr(raw)
    return None, "Not an ECR (challan or other PDF)"


PF_FIELDS = ("gross", "epfWages", "ee", "eps", "er")
ESIC_FIELDS = ("days", "wages", "contribution")


class Pool:
    """Members of every ECR uploaded in one run, keyed by UAN / IP number.

    The ECRs in a folder are often extracts of the same return, so the same member row can arrive
    in two files. A row is counted once when it comes again from the same return (PF return file
    ID, or ESIC employer code + period), or with the very same amounts from a file whose return
    isn't printed. Rows from different returns (another establishment code, a supplementary
    return) are added together.
    """

    def __init__(self):
        self.parts = {"pf": {}, "esic": {}}
        self.files = {"pf": [], "esic": []}
        self.months = {"pf": set(), "esic": set()}
        self._merged = {}

    def add(self, kind, filename, ecr):
        info = ecr["info"]
        if kind == "pf":
            src, month, fields = info.get("returnFileId") or "", info.get("wageMonth"), PF_FIELDS
        else:
            code = info.get("employerCode")
            src, month, fields = (code + "/" + (info.get("period") or "")) if code else "", info.get("period"), ESIC_FIELDS
        if month:
            self.months[kind].add(re.sub(r"\s+", " ", re.sub(r"([A-Za-z]{3})\s*(\d{4})", r"\1 \2", month)))
        added = duplicate = 0
        for mid, m in ecr["members"].items():
            parts = self.parts[kind].setdefault(mid, [])
            sig = tuple(m[f] for f in fields)
            if any((src and p["src"] == src) or (p["sig"] == sig and not (src and p["src"])) for p in parts):
                duplicate += 1
                continue
            parts.append({"src": src, "sig": sig, "file": filename, "m": m})
            added += 1
        self.files[kind].append({"name": filename, "members": len(ecr["members"]), "added": added, "duplicate": duplicate,
                                 "info": {k: v for k, v in info.items() if k != "pages"}})
        self._merged.pop(kind, None)
        return {"kind": kind, "members": len(ecr["members"]), "added": added, "duplicate": duplicate, "info": info}

    def ecr(self, kind):
        """The pooled ECR, in the shape check_pf / check_esic take."""
        if kind not in self._merged:
            fields = PF_FIELDS if kind == "pf" else ESIC_FIELDS
            members = {}
            for mid, parts in self.parts[kind].items():
                m = {"uan" if kind == "pf" else "ip": mid, "name": next((p["m"]["name"] for p in parts if p["m"]["name"]), ""),
                     "sources": sorted({p["file"] for p in parts})}
                for f in fields:
                    m[f] = sum(p["m"][f] for p in parts)
                if kind == "pf":
                    m["remitted"] = m["ee"] + m["eps"] + m["er"]
                else:
                    m["reason"] = "; ".join(sorted({p["m"].get("reason") for p in parts if p["m"].get("reason")}))
                members[mid] = m
            info = {"pooled": True, "files": len(self.files[kind]), "months": sorted(self.months[kind])}
            files = {f["name"]: f["info"] for f in self.files[kind]}
            self._merged[kind] = {"info": info, "members": members, "files": files}
        return self._merged[kind]

    def has(self, kind):
        return bool(self.files[kind])
