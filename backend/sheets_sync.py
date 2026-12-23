"""Optional Google Sheets mirror for business records only; never sends print document bytes."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from urllib.parse import urlparse
from urllib.request import Request, HTTPRedirectHandler, build_opener

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from main import app, db, owner, P

with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS integration_settings(
      key TEXT PRIMARY KEY, value TEXT NOT NULL
    )""")

def _get(key: str, default: str = "") -> str:
    with db() as c:
        row = c.execute("SELECT value FROM integration_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def _set(key: str, value: str) -> None:
    with db() as c:
        c.execute("INSERT OR REPLACE INTO integration_settings(key,value) VALUES(?,?)", (key, value))

class SheetsConfig(BaseModel):
    webhook_url: str = Field(min_length=20, max_length=500)
    shared_secret: str = Field(min_length=32, max_length=256)

def _records():
    with db() as c:
        orders = [dict(r) for r in c.execute(
            "SELECT id,session,created,status,config,price FROM orders ORDER BY created DESC LIMIT 5000")]
        files = [dict(r) for r in c.execute(
            "SELECT id,session,name,size,created FROM files ORDER BY created DESC LIMIT 10000")]
        payments = [dict(r) for r in c.execute(
            "SELECT id,order_id,method,amount_paise,status,reference,created FROM payments ORDER BY created DESC LIMIT 10000")]
        refunds = [dict(r) for r in c.execute(
            "SELECT id,order_id,payment_id,amount_paise,reference,status,created FROM refunds ORDER BY created DESC LIMIT 10000")]
        repayments = [dict(r) for r in c.execute(
            "SELECT id,order_id,amount_paise,reference,created FROM repayments ORDER BY created DESC LIMIT 10000")]
        expenses = [dict(r) for r in c.execute(
            "SELECT id,description,amount_paise,created FROM expenses ORDER BY created DESC LIMIT 10000")]
        history = [dict(r) for r in c.execute(
            "SELECT order_id,status,created FROM history ORDER BY created DESC LIMIT 10000")]
        sessions = [dict(r) for r in c.execute(
            "SELECT id,created FROM sessions ORDER BY created DESC LIMIT 10000")]

    session_created = {item["id"]: item["created"] for item in sessions}
    customers = {}
    order_rows = []
    for item in orders:
        config = json.loads(item["config"])
        name = str(config.get("customer_name", ""))[:100]
        phone = str(config.get("customer_phone", ""))[:24]
        sid = item["session"]
        # A supplied mobile number groups repeat customers; anonymous visitors stay session-scoped.
        customer_key = "phone:" + phone if phone else "session:" + sid
        entry = customers.setdefault(customer_key, {
            "customer_ref": customer_key, "session_ids": set(),
            "first_seen": session_created.get(sid, item["created"]),
            "customer_name": "", "customer_phone": phone,
            "order_count": 0, "last_order": 0
        })
        entry["session_ids"].add(sid)
        entry["first_seen"] = min(entry["first_seen"], session_created.get(sid, item["created"]))
        entry["customer_name"] = name or entry["customer_name"]
        entry["customer_phone"] = phone or entry["customer_phone"]
        entry["order_count"] += 1
        entry["last_order"] = max(entry["last_order"], item["created"])
        price = json.loads(item["price"])
        order_rows.append([
            item["id"], item["created"], item["status"], sid, name, phone,
            ", ".join(str(fid) for fid in config.get("file_ids", [])),
            int(price.get("total_paise", round(float(price.get("total", 0)) * 100))),
            int(config.get("pages", 0)), int(config.get("copies", 1)),
            str(config.get("payment", ""))
        ])
    datasets = {
        "Orders": (["Order ID","Created Unix","Status","Session ID","Customer Name","Customer Phone","File IDs","Total (paise)","Pages","Copies","Payment Method"], order_rows),
        "Customers": (["Customer Ref","Session IDs","First Seen Unix","Customer Name","Customer Phone","Order Count","Last Order Unix"], [
            [v["customer_ref"],", ".join(sorted(v["session_ids"])),v["first_seen"],v["customer_name"],v["customer_phone"],v["order_count"],v["last_order"]]
            for v in customers.values()
        ]),
        "Files": (["File ID","Session ID","File Name","Size (bytes)","Uploaded Unix"], [
            [x["id"],x["session"],x["name"],x["size"],x["created"]] for x in files
        ]),
        "Payments": (["Payment ID","Order ID","Method","Amount (paise)","Status","Reference","Created Unix"], [
            [x["id"],x["order_id"],x["method"],x["amount_paise"],x["status"],x["reference"],x["created"]] for x in payments
        ]),
        "Udhar": (["Entry Type","Entry ID","Order ID","Method / Note","Amount (paise)","Reference","Created Unix"],
            [["Credit",x["id"],x["order_id"],x["method"],x["amount_paise"],x["reference"],x["created"]]
             for x in payments if x["method"]=="Udhar"]
            + [["Repayment",x["id"],x["order_id"],"Repayment",x["amount_paise"],x["reference"],x["created"]]
               for x in repayments]),
        "Refunds": (["Refund ID","Order ID","Payment ID","Amount (paise)","Reference","Status","Created Unix"], [
            [x["id"],x["order_id"],x["payment_id"],x["amount_paise"],x["reference"],x["status"],x["created"]] for x in refunds
        ]),
        "Expenses": (["Expense ID","Description","Amount (paise)","Created Unix"], [
            [x["id"],x["description"],x["amount_paise"],x["created"]] for x in expenses
        ]),
        "Order History": (["Order ID","Status","Created Unix"], [
            [x["order_id"],x["status"],x["created"]] for x in history
        ])
    }
    overview = [
        ["Metric","Value"],
        ["Orders",len(orders)],
        ["Verified receipts net of refunds (paise)",sum(x["amount_paise"] for x in payments if x["status"]=="verified" and x["method"]!="Udhar")-sum(x["amount_paise"] for x in refunds if x["status"]=="recorded")],
        ["Refunds recorded (paise)",sum(x["amount_paise"] for x in refunds if x["status"]=="recorded")],
        ["Udhar issued (paise)",sum(x["amount_paise"] for x in payments if x["status"]=="verified" and x["method"]=="Udhar")],
        ["Udhar repaid (paise)",sum(x["amount_paise"] for x in repayments)],
        ["Expenses (paise)",sum(x["amount_paise"] for x in expenses)],
        ["Last synced",time.strftime("%Y-%m-%d %H:%M:%S")]
    ]
    datasets["Overview"] = (overview[0], overview[1:])
    return {name: {"headers": headers, "rows": rows} for name,(headers,rows) in datasets.items()}

def sync_now(force: bool = False):
    url = _get("webhook_url")
    secret = _get("shared_secret")
    if not url or not secret:
        raise HTTPException(409, "Google Sheets is not configured. Deploy the Apps Script and save its URL and secret first.")
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "script.google.com" or not parsed.path.startswith("/macros/s/") or not parsed.path.endswith("/exec"):
        raise HTTPException(422, "Use the HTTPS Google Apps Script Web App /exec URL.")
    records = _records()
    canonical = json.dumps({k:v for k,v in records.items() if k != "Overview"}, ensure_ascii=False, separators=(",",":"), sort_keys=True)
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if not force and fingerprint == _get("last_fingerprint"):
        return {"synced": False, "unchanged": True, "last_sync": _get("last_sync"), "spreadsheet_url": _get("spreadsheet_url")}
    body = json.dumps({"secret":secret,"synced_at":time.strftime("%Y-%m-%d %H:%M:%S"),
                       "sheets":records}, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers={"Content-Type":"application/json","User-Agent":"PMT-PRINT-Sheets-Sync/1.0"}, method="POST")
    class PreserveAppsScriptPost(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            target = urlparse(newurl)
            if target.scheme != "https" or target.hostname not in {"script.google.com", "script.googleusercontent.com"}:
                raise RuntimeError("Google Apps Script redirected to an unexpected host")
            return Request(newurl, data=req.data, headers=dict(req.header_items()),
                           origin_req_host=req.origin_req_host, unverifiable=True, method="POST")
    try:
        with build_opener(PreserveAppsScriptPost).open(request, timeout=45) as response:
            result = json.loads(response.read(2_000_000).decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError(result.get("error","Google Apps Script returned an unsuccessful response"))
    except Exception as exc:
        _set("last_error", str(exc)[:600])
        raise HTTPException(502, "Google Sheets sync failed: " + str(exc)[:350])
    synced = time.strftime("%Y-%m-%d %H:%M:%S")
    _set("last_sync", synced)
    _set("last_fingerprint", fingerprint)
    _set("last_error", "")
    _set("spreadsheet_url", str(result.get("spreadsheet_url",""))[:500])
    return {"synced": True, "last_sync": synced, "spreadsheet_url": _get("spreadsheet_url")}

@app.get(P + "/owner/sheets", dependencies=[Depends(owner)])
def sheets_status():
    return {"configured":bool(_get("webhook_url") and _get("shared_secret")),
            "webhook_url":_get("webhook_url"),"secret_set":bool(_get("shared_secret")),
            "last_sync":_get("last_sync"),"last_error":_get("last_error"),
            "spreadsheet_url":_get("spreadsheet_url")}

@app.put(P + "/owner/sheets", dependencies=[Depends(owner)])
def save_sheets_config(body: SheetsConfig):
    parsed = urlparse(body.webhook_url)
    if parsed.scheme != "https" or parsed.hostname != "script.google.com" or not parsed.path.startswith("/macros/s/") or not parsed.path.endswith("/exec"):
        raise HTTPException(422, "Use the HTTPS Google Apps Script Web App /exec URL.")
    if len(body.shared_secret) < 32:
        raise HTTPException(422, "Use a random secret with at least 32 characters.")
    _set("webhook_url", body.webhook_url)
    _set("shared_secret", body.shared_secret)
    _set("last_fingerprint", "")
    _set("last_error", "")
    return {"saved":True,"secret_set":True}

@app.post(P + "/owner/sheets/sync", dependencies=[Depends(owner)])
def owner_sync_sheets():
    return sync_now(force=True)

@app.on_event("startup")
async def start_sheets_sync():
    async def loop():
        while True:
            await asyncio.sleep(300)
            try:
                await asyncio.to_thread(sync_now, False)
            except Exception:
                # Status endpoint exposes the last sync error to the owner.
                pass
    app.state.sheets_sync_task = asyncio.create_task(loop())

@app.on_event("shutdown")
async def stop_sheets_sync():
    task = getattr(app.state, "sheets_sync_task", None)
    if task:
        task.cancel()
