"""Role-based staff API. All permissions are enforced server-side."""
from __future__ import annotations
import hashlib, hmac, json, secrets, time
from typing import Literal
from fastapi import Depends, Header, HTTPException
from pydantic import BaseModel, Field
from main import app, db, owner, P, uid, digest

PERMISSIONS = {
    "orders.read", "orders.queue", "payments.confirm", "payments.credit",
    "documents.view", "jobs.read", "jobs.cancel", "jobs.retry", "orders.complete", "ledger.read", "ledger.repay"
}
TOKEN_TTL = 12 * 60 * 60

with db() as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS staff_users(
      id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL,
      password_hash TEXT NOT NULL, permissions TEXT NOT NULL,
      enabled INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS staff_tokens(
      token_hash TEXT PRIMARY KEY, staff_id TEXT NOT NULL REFERENCES staff_users(id) ON DELETE CASCADE,
      expires REAL NOT NULL, created REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS staff_activity(
      id INTEGER PRIMARY KEY AUTOINCREMENT, staff_id TEXT NOT NULL,
      action TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', created REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS staff_payment_keys(
      idempotency_key TEXT PRIMARY KEY, payment_id TEXT NOT NULL
    );
    """)

def password_hash(password: str) -> str:
    if len(password) < 10:
        raise HTTPException(422, "Staff password must contain at least 10 characters")
    salt = secrets.token_bytes(16)
    value = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310000)
    return salt.hex() + "$" + value.hex()

def password_ok(password: str, encoded: str) -> bool:
    try:
        salt, expected = encoded.split("$", 1)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 310000).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False

def staff_user(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Staff authentication required")
    token_hash = digest(authorization[7:])
    with db() as c:
        row = c.execute("""SELECT u.id,u.username,u.display_name,u.permissions,u.enabled,t.expires
          FROM staff_tokens t JOIN staff_users u ON u.id=t.staff_id
          WHERE t.token_hash=?""", (token_hash,)).fetchone()
        if not row or not row["enabled"] or row["expires"] <= time.time():
            raise HTTPException(401, "Staff session expired or disabled")
    return {"id": row["id"], "username": row["username"], "name": row["display_name"],
            "permissions": set(json.loads(row["permissions"]))}

def require(permission: str):
    def dependency(user=Depends(staff_user)):
        if permission not in user["permissions"]:
            raise HTTPException(403, "Permission denied")
        return user
    return dependency

def audit(c, user, action, target=""):
    c.execute("INSERT INTO staff_activity(staff_id,action,target,created) VALUES(?,?,?,?)",
              (user["id"], action, target[:160], time.time()))

class StaffCreate(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[a-zA-Z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=10, max_length=200)
    permissions: list[str] = Field(default_factory=list)

class StaffPatch(BaseModel):
    enabled: bool | None = None
    permissions: list[str] | None = None
    display_name: str | None = Field(default=None, min_length=1, max_length=80)

class StaffLogin(BaseModel):
    username: str
    password: str

@app.post(P + "/owner/staff", dependencies=[Depends(owner)])
def create_staff(body: StaffCreate):
    unknown = set(body.permissions) - PERMISSIONS
    if unknown:
        raise HTTPException(422, "Unknown permissions: " + ", ".join(sorted(unknown)))
    with db() as c:
        sid = uid()
        try:
            c.execute("INSERT INTO staff_users VALUES(?,?,?,?,?,?,?)",
                      (sid, body.username.lower(), body.display_name, password_hash(body.password),
                       json.dumps(sorted(set(body.permissions))), 1, time.time()))
        except Exception as exc:
            if "UNIQUE" in str(exc).upper():
                raise HTTPException(409, "Username already exists")
            raise
    return {"id": sid, "username": body.username.lower(), "enabled": True,
            "permissions": sorted(set(body.permissions))}

@app.get(P + "/owner/staff", dependencies=[Depends(owner)])
def list_staff():
    with db() as c:
        rows = c.execute("SELECT id,username,display_name,permissions,enabled,created FROM staff_users ORDER BY created DESC").fetchall()
        activity = c.execute("SELECT staff_id,action,target,created FROM staff_activity ORDER BY created DESC LIMIT 100").fetchall()
    return {"staff": [dict(r, permissions=json.loads(r["permissions"])) for r in rows],
            "activity": [dict(r) for r in activity], "available_permissions": sorted(PERMISSIONS)}

@app.patch(P + "/owner/staff/{sid}", dependencies=[Depends(owner)])
def update_staff(sid: str, body: StaffPatch):
    if body.permissions is not None and set(body.permissions) - PERMISSIONS:
        raise HTTPException(422, "Unknown permission")
    updates, values = [], []
    if body.enabled is not None:
        updates.append("enabled=?"); values.append(int(body.enabled))
    if body.permissions is not None:
        updates.append("permissions=?"); values.append(json.dumps(sorted(set(body.permissions))))
    if body.display_name is not None:
        updates.append("display_name=?"); values.append(body.display_name)
    if not updates:
        raise HTTPException(422, "No settings supplied")
    with db() as c:
        cur = c.execute("UPDATE staff_users SET " + ",".join(updates) + " WHERE id=?", (*values, sid))
        if not cur.rowcount:
            raise HTTPException(404, "Staff account not found")
        if body.enabled is False:
            c.execute("DELETE FROM staff_tokens WHERE staff_id=?", (sid,))
    return {"updated": True}

@app.post(P + "/staff/login")
def staff_login(body: StaffLogin):
    with db() as c:
        row = c.execute("SELECT * FROM staff_users WHERE username=?", (body.username.lower(),)).fetchone()
        if not row or not row["enabled"] or not password_ok(body.password, row["password_hash"]):
            raise HTTPException(401, "Invalid staff credentials")
        token = secrets.token_urlsafe(40)
        c.execute("INSERT INTO staff_tokens VALUES(?,?,?,?)",
                  (digest(token), row["id"], time.time() + TOKEN_TTL, time.time()))
        audit(c, {"id": row["id"]}, "login")
    return {"token": token, "expires_in": TOKEN_TTL,
            "user": {"username": row["username"], "name": row["display_name"],
                     "permissions": json.loads(row["permissions"])}}

@app.get(P + "/staff/me")
def staff_me(user=Depends(staff_user)):
    return {"username": user["username"], "name": user["name"],
            "permissions": sorted(user["permissions"])}

@app.post(P + "/staff/logout")
def staff_logout(authorization: str = Header(None), user=Depends(staff_user)):
    with db() as c:
        c.execute("DELETE FROM staff_tokens WHERE token_hash=?", (digest(authorization[7:]),))
        audit(c, user, "logout")
    return {"logged_out": True}

@app.get(P + "/staff/orders")
def staff_orders(user=Depends(require("orders.read"))):
    with db() as c:
        rows = c.execute("SELECT * FROM orders ORDER BY created DESC LIMIT 250").fetchall()
        result = []
        for r in rows:
            o = dict(r)
            cfg = json.loads(o["config"])
            o.pop("session", None)
            o["config"] = cfg
            o["price"] = json.loads(o["price"])
            received = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'", (o["id"],)).fetchone()[0]
            refunded = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'", (o["id"],)).fetchone()[0]
            o["payments_total_paise"] = max(0,received-refunded)
            o["files"] = [dict(f) for f in c.execute(
                "SELECT id,name,size FROM files WHERE id IN (" + ",".join("?" for _ in cfg.get("file_ids", [])) + ")",
                cfg.get("file_ids", []))] if cfg.get("file_ids") else []
            result.append(o)
    return result

@app.get(P + "/staff/jobs")
def staff_jobs(user=Depends(require("jobs.read"))):
    with db() as c:
        return [dict(r) for r in c.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 200")]

class PaymentInput(BaseModel):
    order_id: str
    method: Literal["Cash", "UPI", "Other", "Udhar"]
    amount_paise: int = Field(gt=0, le=100000000)
    reference: str = Field(default="", max_length=120)
    idempotency_key: str = Field(min_length=12, max_length=100)

@app.post(P + "/staff/payments")
def staff_payment(body: PaymentInput, user=Depends(require("payments.confirm"))):
    if body.method == "Udhar" and "payments.credit" not in user["permissions"]:
        raise HTTPException(403, "Credit permission required")
    if body.method == "UPI" and not body.reference.strip():
        raise HTTPException(422, "Enter the bank transaction reference after verifying payment in the banking app")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        prior = c.execute("SELECT payment_id FROM staff_payment_keys WHERE idempotency_key=?",
                          (body.idempotency_key,)).fetchone()
        if prior:
            return {"id": prior["payment_id"], "duplicate": True}
        order = c.execute("SELECT price FROM orders WHERE id=?", (body.order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "Order not found")
        price = json.loads(order["price"])
        total = int(price.get("total_paise", round(price["total"] * 100)))
        paid = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",
                         (body.order_id,)).fetchone()[0]
        refunded = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",
                             (body.order_id,)).fetchone()[0]
        if paid - refunded + body.amount_paise > total:
            raise HTTPException(409, "Payment exceeds remaining balance")
        pid = uid()
        c.execute("INSERT INTO payments VALUES(?,?,?,?,?,?,?)",
                  (pid, body.order_id, body.method, body.amount_paise, "verified", body.reference, time.time()))
        c.execute("INSERT INTO staff_payment_keys VALUES(?,?)", (body.idempotency_key, pid))
        audit(c, user, "payment.confirmed:" + body.method, body.order_id)
    return {"id": pid, "verified_by_staff": True}

@app.post(P + "/staff/orders/{oid}/queue")
def staff_queue(oid: str, user=Depends(require("orders.queue"))):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        order = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        if not order:
            raise HTTPException(404, "Order not found")
        if order["status"] != "Approved":
            raise HTTPException(409, "Owner approval is required before queueing this order")
        price = json.loads(order["price"])
        total = int(price.get("total_paise", round(price["total"] * 100)))
        paid = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",
                         (oid,)).fetchone()[0]
        refunded = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",
                             (oid,)).fetchone()[0]
        if paid - refunded < total:
            raise HTTPException(409, "Record verified payment or authorized credit before printing")
        existing = c.execute("SELECT id FROM jobs WHERE order_id=? AND status NOT IN ('Cancelled','Failed')", (oid,)).fetchone()
        if existing:
            raise HTTPException(409, "An active print job already exists")
        c.execute("UPDATE orders SET status='Queued' WHERE id=?", (oid,))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)", (oid, "Queued", time.time()))
        jid = uid()
        c.execute("INSERT INTO jobs VALUES(?,?,?,?)", (jid, oid, "Queued", time.time()))
        audit(c, user, "order.queued", oid)
    return {"job_id": jid, "status": "Queued"}

@app.post(P + "/staff/jobs/{jid}/cancel")
def staff_cancel_job(jid: str, user=Depends(require("jobs.cancel"))):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        job = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found")
        if job["status"] not in {"Queued"}:
            raise HTTPException(409, "A dispatched job needs agent/operator reconciliation")
        c.execute("UPDATE jobs SET status='Cancelled' WHERE id=?", (jid,))
        c.execute("UPDATE orders SET status='Cancelled' WHERE id=?", (job["order_id"],))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",
                  (job["order_id"], "Cancelled", time.time()))
        audit(c, user, "job.cancelled", jid)
    return {"status": "Cancelled"}

@app.get(P + "/staff/files/{fid}")
def staff_file(fid: str, user=Depends(require("documents.view"))):
    from fastapi.responses import FileResponse
    with db() as c:
        row = c.execute("SELECT path,name FROM files WHERE id=?", (fid,)).fetchone()
        if not row:
            raise HTTPException(404, "File not found")
        from pathlib import Path
        if not Path(row["path"]).is_file():
            raise HTTPException(410, "File expired")
        audit(c, user, "document.accessed", fid)
    return FileResponse(row["path"], filename=row["name"], media_type="application/octet-stream")

@app.post(P + "/staff/orders/{oid}/complete")
def staff_complete_order(oid: str, user=Depends(require("orders.complete"))):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        order=c.execute("SELECT status FROM orders WHERE id=?",(oid,)).fetchone()
        if not order: raise HTTPException(404,"Order not found")
        job=c.execute("SELECT id,status FROM jobs WHERE order_id=? ORDER BY created DESC LIMIT 1",(oid,)).fetchone()
        if not job or job["status"] not in {"Submitted","Printing","Unknown","Needs review"}:
            raise HTTPException(409,"No dispatched job awaiting physical confirmation")
        now=time.time()
        c.execute("UPDATE jobs SET status='Completed' WHERE id=?",(job["id"],))
        c.execute("UPDATE orders SET status='Completed' WHERE id=?",(oid,))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",(oid,"Completed",now))
        c.execute("INSERT INTO job_events(job_id,agent_id,event,detail,created) VALUES(?,?,?,?,?)",(job["id"],"staff:"+user["id"],"operator_completed","Staff physically verified printed output",now))
        audit(c,user,"order.physical_completion_confirmed",oid)
    return {"status":"Completed","confirmed_by":"staff operator"}

@app.post(P + "/staff/jobs/{jid}/requeue")
def staff_requeue_job(jid: str, body: dict, user=Depends(require("jobs.retry"))):
    if not isinstance(body.get("confirmation"),str) or len(body["confirmation"].strip())<10:
        raise HTTPException(422,"Explicit reprint confirmation (at least 10 characters) is required")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        old=c.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
        if not old: raise HTTPException(404,"Job not found")
        if old["status"] not in {"Failed","Unknown","Needs review","Submitted","Printing","Completed"}:
            raise HTTPException(409,"Only failed or uncertain jobs can be explicitly reprinted")
        now=time.time(); new_id=uid()
        c.execute("UPDATE jobs SET status='Superseded' WHERE id=?",(jid,))
        c.execute("INSERT INTO jobs VALUES(?,?,?,?)",(new_id,old["order_id"],"Queued",now))
        c.execute("UPDATE orders SET status='Queued' WHERE id=?",(old["order_id"],))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",(old["order_id"],"Reprint queued with operator confirmation: "+body["confirmation"].strip()[:80],now))
        audit(c,user,"job.explicit_reprint",jid+" -> "+new_id)
    return {"job_id":new_id,"status":"Queued","operator_confirmed":True}


class CreditRepayment(BaseModel):
    order_id: str
    amount_paise: int = Field(gt=0, le=100000000)
    reference: str = Field(default="", max_length=120)

@app.get(P + "/staff/ledger")
def staff_credit_ledger(user=Depends(require("ledger.read"))):
    with db() as c:
        rows=c.execute("""SELECT p.order_id,
          SUM(p.amount_paise) AS credit_paise,
          COALESCE((SELECT SUM(r.amount_paise) FROM repayments r WHERE r.order_id=p.order_id),0) AS repaid_paise
          FROM payments p WHERE p.method='Udhar' AND p.status='verified'
          GROUP BY p.order_id ORDER BY p.order_id""").fetchall()
    return [dict(r, outstanding_paise=max(0,r["credit_paise"]-r["repaid_paise"])) for r in rows]

@app.post(P + "/staff/ledger/repay")
def staff_credit_repayment(body: CreditRepayment,user=Depends(require("ledger.repay"))):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        credit=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND method='Udhar' AND status='verified'",(body.order_id,)).fetchone()[0]
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM repayments WHERE order_id=?",(body.order_id,)).fetchone()[0]
        if body.amount_paise>credit-paid:
            raise HTTPException(409,"Repayment exceeds outstanding credit")
        rid=uid()
        c.execute("INSERT INTO repayments VALUES(?,?,?,?,?)",(rid,body.order_id,body.amount_paise,body.reference,time.time()))
        audit(c,user,"credit.repayment",body.order_id)
    return {"id":rid,"recorded":True}


@app.get(P + "/staff/orders/{oid}/receipt")
def staff_receipt(oid: str, user=Depends(require("orders.read"))):
    from fastapi.responses import HTMLResponse
    from html import escape
    from main import settings
    with db() as c:
        order=c.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone()
        if not order: raise HTTPException(404,"Order not found")
        price=json.loads(order["price"])
        received=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(oid,)).fetchone()[0]
        refunded=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(oid,)).fetchone()[0]
        received=max(0,received-refunded)
        shop=escape(settings(c).get("shop","Piyare Mobile Telecom"))
    total=int(price.get("total_paise",round(price["total"]*100)))
    due=max(0,total-received)
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PMT-PRINT receipt</title>
    <style>body{{font:15px/1.5 system-ui;max-width:560px;margin:30px auto;padding:18px;color:#18212b}}.line{{display:flex;justify-content:space-between;border-bottom:1px solid #ddd;padding:9px 0}}button{{padding:10px 18px;margin-top:18px}}@media print{{button{{display:none}}}}</style></head>
    <body><h1>{shop}</h1><p>Order receipt</p><p>Order: {escape(oid)}</p><p>Status: {escape(order['status'])}</p>
    <div class="line"><span>Pages × copies</span><b>{int(price.get('pages',0))} × {int(price.get('copies',0))}</b></div>
    <div class="line"><span>Total</span><b>₹{total/100:.2f}</b></div><div class="line"><span>Received</span><b>₹{received/100:.2f}</b></div>
    <div class="line"><span>Balance</span><b>₹{due/100:.2f}</b></div><button onclick="window.print()">Print / Save PDF</button></body></html>""")
