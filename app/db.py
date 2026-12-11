"""SQLite storage: invoices read from EMS, portal check results, and sync runs."""
import json
import sqlite3
import threading
from datetime import datetime, timezone

from .config import DB_PATH, DATA_DIR

_lock = threading.Lock()

SCHEMA = """
create table if not exists invoices (
  id text primary key,          -- <EMS invoice id>-<line item id>
  doc text not null             -- JSON: invoiceNo, customer, warehouse, vendor, month, pf[], esic[] ...
);
create table if not exists checks (
  id text primary key,          -- pf-<TRRN> or esic-<employer code>
  portal text not null,
  key text not null,
  status text not null,         -- pass | fail
  message text,
  result text,                  -- JSON returned by the portal
  checked_at text not null,
  checked_by text
);
create table if not exists syncs (
  at text not null,
  invoices integer,
  note text
);
create table if not exists ecr_results (
  id text primary key,          -- kind|invoice month|customer|warehouse|vendor|wage sheet
  kind text not null,           -- pf | esic
  month text not null,          -- invoice month YYYY-MM (wage month + 1)
  wage_month text,              -- as printed on the ECR, e.g. "Sep 2026"
  customer text, warehouse text not null, vendor text not null,
  wage_name text not null,
  summary text,                 -- JSON: counts and amounts
  info text,                    -- JSON: ECR details, wage columns used
  rows text,                    -- JSON: employee-wise rows
  checked_at text not null,
  checked_by text
);
create table if not exists bulk_runs (
  id text primary key,          -- run id made by the page
  at text not null,             -- when the run finished
  checked_by text,
  title text,                   -- e.g. "Aug.zip · 42 wage sheets"
  doc text not null             -- JSON: sheets, ECR log and every sheet's PF / ESIC result, so unlinked sheets survive a reload
);
create table if not exists wage_map (
  key text primary key,         -- normalised wage sheet name or Location/Agency text
  customer text, warehouse text, vendor text,
  saved_at text
);
create table if not exists settings (
  key text primary key,         -- e.g. "billing": when vendor bills are due on EMS (used in the vendor rating)
  value text not null,          -- JSON
  saved_at text, saved_by text
);
"""

# Bills for a month of service are due on EMS by day `dueDay` of the month `dueAfter` months later
# (Aug 2026 service, dueAfter 2 → October 2026); each day late takes `latePenalty` points off 100.
DEFAULT_SETTINGS = {"billing": {"dueDay": 15, "dueAfter": 2, "latePenalty": 10}}


def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    _upgrade_esic(con)
    return con


def _upgrade_esic(con):
    """ESIC results saved when amounts were the employee share only: rescale to employee + employer, once."""
    from .compliance import upgrade_esic
    with con:
        for r in con.execute("select id, summary, rows from ecr_results where kind = 'esic'").fetchall():
            res = {"summary": json.loads(r["summary"] or "null"), "rows": json.loads(r["rows"] or "[]")}
            if upgrade_esic(res):
                con.execute("update ecr_results set summary = ?, rows = ? where id = ?",
                            (json.dumps(res["summary"], ensure_ascii=False), json.dumps(res["rows"], ensure_ascii=False), r["id"]))
        for r in con.execute("select id, doc from bulk_runs").fetchall():
            doc = json.loads(r["doc"])
            changed = False
            for key, res in (doc.get("results") or {}).items():
                if isinstance(res, dict) and (res.get("kind") or key.rsplit("-", 1)[-1]) == "esic":
                    changed = upgrade_esic(res) or changed
            if changed:
                con.execute("update bulk_runs set doc = ? where id = ?", (json.dumps(doc, ensure_ascii=False), r["id"]))


_con = None


def con():
    global _con
    if _con is None:
        _con = connect()
    return _con


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def replace_invoices(docs, months, note=""):
    """Replace the stored invoices of the synced invoice months only; every other month is kept as it was.
    Within a synced month, lines EMS no longer returns are dropped, so the month matches EMS."""
    months = sorted(set(months) | {d["month"] for d in docs})
    with _lock, con():
        con().executemany("delete from invoices where json_extract(doc, '$.month') = ?", [(m,) for m in months])
        con().executemany("insert or replace into invoices(id, doc) values (?, ?)", [(d["id"], json.dumps(d, ensure_ascii=False)) for d in docs])
        con().execute("insert into syncs(at, invoices, note) values (?, ?, ?)", (now(), len(docs), note))


def invoices():
    return [json.loads(r["doc"]) for r in con().execute("select doc from invoices")]


def last_sync():
    r = con().execute("select at, invoices, note from syncs order by at desc limit 1").fetchone()
    return dict(r) if r else None


def save_check(check_id, portal, key, status, message, result, checked_by=""):
    with _lock, con():
        con().execute(
            "insert or replace into checks(id, portal, key, status, message, result, checked_at, checked_by) values (?,?,?,?,?,?,?,?)",
            (check_id, portal, key, status, message, json.dumps(result, ensure_ascii=False), now(), checked_by))


ECR_COLS = ("id", "kind", "month", "wage_month", "customer", "warehouse", "vendor", "wage_name", "summary", "info", "checked_at", "checked_by")


def save_ecr(rec, checked_by=""):
    """Save (or replace) one wage sheet's PF or ESIC ECR result for a location + vendor."""
    rid = "|".join([rec["kind"], rec["month"], rec.get("customer") or "", rec["warehouse"], rec["vendor"], rec["wageName"]])
    with _lock, con():
        con().execute(
            "insert or replace into ecr_results(id, kind, month, wage_month, customer, warehouse, vendor, wage_name, summary, info, rows, checked_at, checked_by)"
            " values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, rec["kind"], rec["month"], rec.get("wageMonth"), rec.get("customer"), rec["warehouse"], rec["vendor"], rec["wageName"],
             json.dumps(rec.get("summary"), ensure_ascii=False), json.dumps(rec.get("info"), ensure_ascii=False),
             json.dumps(rec.get("rows"), ensure_ascii=False), now(), checked_by))
    return ecr_result(rid, rows=False)


def _ecr(r, rows):
    d = {k: r[k] for k in ECR_COLS}
    d["summary"], d["info"] = json.loads(d["summary"] or "null"), json.loads(d["info"] or "null")
    if rows:
        d["rows"] = json.loads(r["rows"] or "[]")
    return d


def ecr_results():
    """Every saved ECR result, without the employee rows (the summary page only needs the counts)."""
    return [_ecr(r, False) for r in con().execute("select %s from ecr_results order by checked_at" % ", ".join(ECR_COLS))]


def ecr_result(rid, rows=True):
    r = con().execute("select * from ecr_results where id = ?", (rid,)).fetchone()
    return _ecr(r, rows) if r else None


def delete_ecr(rid):
    with _lock, con():
        return con().execute("delete from ecr_results where id = ?", (rid,)).rowcount


BULK_KEEP = 10  # older bulk runs are dropped


def save_bulk_run(run_id, title, doc, checked_by=""):
    with _lock, con():
        con().execute("insert or replace into bulk_runs(id, at, checked_by, title, doc) values (?,?,?,?,?)",
                      (run_id, now(), checked_by, title, json.dumps(doc, ensure_ascii=False)))
        con().execute("delete from bulk_runs where id not in (select id from bulk_runs order by at desc, rowid desc limit ?)", (BULK_KEEP,))


def latest_bulk_run():
    r = con().execute("select * from bulk_runs order by at desc, rowid desc limit 1").fetchone()
    if not r:
        return None
    d = dict(r)
    d["doc"] = json.loads(d["doc"])
    return d


def delete_bulk_run(run_id):
    with _lock, con():
        return con().execute("delete from bulk_runs where id = ?", (run_id,)).rowcount


def settings():
    out = {k: dict(v) for k, v in DEFAULT_SETTINGS.items()}
    for r in con().execute("select * from settings"):
        out[r["key"]] = dict(out.get(r["key"], {}), **json.loads(r["value"]), savedAt=r["saved_at"], savedBy=r["saved_by"] or "")
    return out


def save_setting(key, value, saved_by=""):
    with _lock, con():
        con().execute("insert or replace into settings(key, value, saved_at, saved_by) values (?,?,?,?)",
                      (key, json.dumps(value, ensure_ascii=False), now(), saved_by))
    return settings()


def wage_map():
    return {r["key"]: {"customer": r["customer"], "warehouse": r["warehouse"], "vendor": r["vendor"]} for r in con().execute("select * from wage_map")}


def remember_wage_map(keys, customer, warehouse, vendor):
    with _lock, con():
        con().executemany("insert or replace into wage_map(key, customer, warehouse, vendor, saved_at) values (?,?,?,?,?)",
                          [(k, customer, warehouse, vendor, now()) for k in keys if k])


def checks():
    out = {}
    for r in con().execute("select * from checks"):
        d = dict(r)
        d["result"] = json.loads(d["result"] or "null")
        out[d["id"]] = d
    return out


def ecr_results_with_rows(month, customers=()):
    """Saved ECR results for one invoice month (optionally only some customers), with their employee rows (for exports)."""
    sql, args = "select * from ecr_results where month = ?", [month]
    if isinstance(customers, str):
        customers = [customers] if customers else []
    if customers:
        sql, args = sql + " and coalesce(customer, '') in (%s)" % ",".join("?" * len(customers)), args + list(customers)
    return [_ecr(r, True) for r in con().execute(sql + " order by vendor, warehouse, wage_name, kind", args)]
