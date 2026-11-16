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
"""


def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


_con = None


def con():
    global _con
    if _con is None:
        _con = connect()
    return _con


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def replace_invoices(docs, note=""):
    with _lock, con():
        con().execute("delete from invoices")
        con().executemany("insert into invoices(id, doc) values (?, ?)", [(d["id"], json.dumps(d, ensure_ascii=False)) for d in docs])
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


def checks():
    out = {}
    for r in con().execute("select * from checks"):
        d = dict(r)
        d["result"] = json.loads(d["result"] or "null")
        out[d["id"]] = d
    return out
