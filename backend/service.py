"""Extended local kiosk API. Run uvicorn service:app from backend/."""
from main import app, db, owner, customer, uid, settings, P, HTTPException, Depends
from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse
from pathlib import Path
from pydantic import BaseModel, Field
import time, json, sqlite3, os, zipfile, shutil, tempfile, csv, io
from fastapi.responses import Response

WEB=Path(__file__).parent/'web'
ROOT=Path(os.environ.get('PMT_DATA','./private-data')).resolve()
with db() as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS payments(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES orders(id),method TEXT NOT NULL,amount_paise INTEGER NOT NULL,status TEXT NOT NULL,reference TEXT NOT NULL,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS payment_idempotency(idempotency_key TEXT PRIMARY KEY,payment_id TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS refunds(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES orders(id),payment_id TEXT NOT NULL REFERENCES payments(id),amount_paise INTEGER NOT NULL,reference TEXT NOT NULL,status TEXT NOT NULL,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS refund_idempotency(idempotency_key TEXT PRIMARY KEY,refund_id TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS expenses(id TEXT PRIMARY KEY,description TEXT NOT NULL,amount_paise INTEGER NOT NULL,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS printers(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,enabled INTEGER NOT NULL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS backups(id TEXT PRIMARY KEY,path TEXT NOT NULL,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS invoices(id TEXT PRIMARY KEY,order_id TEXT UNIQUE NOT NULL REFERENCES orders(id),created REAL NOT NULL);
    """)
@app.get('/',response_class=HTMLResponse)
def portal(): return (WEB/'customer.html').read_text()
@app.get('/owner',response_class=HTMLResponse)
def owner_page(): return (WEB/'owner.html').read_text()

@app.get('/staff',response_class=HTMLResponse)
def staff_page(): return (WEB/'staff.html').read_text()

@app.get('/healthz')
def healthz():
    with db() as c:
        c.execute('SELECT 1').fetchone()
    return {'ok': True, 'service': 'pmt-print-api'}
@app.get('/assets/{name}')
def asset(name:str):
    if name not in {'ui.js','style.css','staff.js'}: raise HTTPException(404)
    return FileResponse(WEB/name)
@app.get(P+'/uploads/{fid}/content')
def content(fid:str,sid=Depends(customer)):
    with db() as c: r=c.execute('SELECT path,name FROM files WHERE id=? AND session=?',(fid,sid)).fetchone()
    if not r: raise HTTPException(404)
    return FileResponse(r['path'],filename=r['name'],media_type='application/octet-stream')
@app.get(P+'/owner/files',dependencies=[Depends(owner)])
def files():
    with db() as c: return [dict(r) for r in c.execute('SELECT id,name,size,created FROM files ORDER BY created DESC')]
@app.get(P+'/owner/files/{fid}',dependencies=[Depends(owner)])
def download(fid:str):
    with db() as c: r=c.execute('SELECT path,name FROM files WHERE id=?',(fid,)).fetchone()
    if not r: raise HTTPException(404)
    return FileResponse(r['path'],filename=r['name'],media_type='application/octet-stream')
@app.delete(P+'/owner/files/{fid}',dependencies=[Depends(owner)])
def remove(fid:str):
    with db() as c:
        r=c.execute('SELECT path FROM files WHERE id=?',(fid,)).fetchone()
        if not r: raise HTTPException(404)
        for order in c.execute('SELECT status,config FROM orders'):
            if order['status'] not in {'Completed','Collected','Cancelled','Failed','Refunded'} and fid in json.loads(order['config']).get('file_ids',[]):
                raise HTTPException(409,'File is attached to an active order or print job')
        preview=c.execute('SELECT path FROM previews WHERE file_id=?',(fid,)).fetchone()
        if preview: Path(preview[0]).unlink(missing_ok=True)
        c.execute('DELETE FROM previews WHERE file_id=?',(fid,))
        c.execute('DELETE FROM files WHERE id=?',(fid,))
    Path(r[0]).unlink(missing_ok=True)
    return {'deleted':True}
class Payment(BaseModel):
    order_id: str
    method: str = Field(pattern=r'^(Cash|UPI|Udhar|Other)$')
    amount_paise: int = Field(gt=0, le=100000000)
    reference: str = Field(default='', max_length=120)
    idempotency_key: str = Field(default='', max_length=100)

@app.post(P+'/owner/payments', dependencies=[Depends(owner)])
def payment(b: Payment):
    if b.method == 'UPI' and not b.reference.strip():
        raise HTTPException(422, 'Enter the bank transaction reference after verifying payment in the banking app')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if b.idempotency_key:
            prior = c.execute('SELECT payment_id FROM payment_idempotency WHERE idempotency_key=?', (b.idempotency_key,)).fetchone()
            if prior: return {'id': prior['payment_id'], 'duplicate': True}
        row = c.execute('SELECT price FROM orders WHERE id=?', (b.order_id,)).fetchone()
        if not row: raise HTTPException(404, 'Order not found')
        price = json.loads(row['price'])
        total = int(price.get('total_paise', round(price['total']*100)))
        paid = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'", (b.order_id,)).fetchone()[0]
        refunded = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'", (b.order_id,)).fetchone()[0]
        if paid - refunded + b.amount_paise > total: raise HTTPException(409, 'Amount exceeds remaining balance')
        pid = uid()
        c.execute('INSERT INTO payments VALUES(?,?,?,?,?,?,?)', (pid,b.order_id,b.method,b.amount_paise,'verified',b.reference,time.time()))
        if b.idempotency_key: c.execute('INSERT INTO payment_idempotency VALUES(?,?)', (b.idempotency_key,pid))
    return {'id': pid, 'verified_by_owner': True}

@app.get(P+'/owner/payments', dependencies=[Depends(owner)])
def payments():
    with db() as c: return [dict(r) for r in c.execute('SELECT * FROM payments ORDER BY created DESC')]

class Refund(BaseModel):
    payment_id: str
    amount_paise: int = Field(gt=0, le=100000000)
    reference: str = Field(min_length=3, max_length=120)
    idempotency_key: str = Field(default='', max_length=100)

@app.post(P+'/owner/refunds', dependencies=[Depends(owner)])
def record_refund(b: Refund):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if b.idempotency_key:
            prior = c.execute('SELECT refund_id FROM refund_idempotency WHERE idempotency_key=?', (b.idempotency_key,)).fetchone()
            if prior: return {'id': prior['refund_id'], 'duplicate': True}
        payment_row = c.execute("SELECT * FROM payments WHERE id=? AND status='verified'", (b.payment_id,)).fetchone()
        if not payment_row: raise HTTPException(404, 'Verified payment not found')
        if payment_row['method'] == 'Udhar': raise HTTPException(409, 'Adjust customer credit using the ledger, not a cash refund')
        already = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE payment_id=? AND status='recorded'", (b.payment_id,)).fetchone()[0]
        if already + b.amount_paise > payment_row['amount_paise']: raise HTTPException(409, 'Refund exceeds the unrefunded payment balance')
        rid = uid()
        c.execute('INSERT INTO refunds VALUES(?,?,?,?,?,?,?)', (rid,payment_row['order_id'],b.payment_id,b.amount_paise,b.reference,'recorded',time.time()))
        if b.idempotency_key: c.execute('INSERT INTO refund_idempotency VALUES(?,?)', (b.idempotency_key,rid))
    return {'id': rid, 'status': 'recorded', 'manually_confirmed_by_owner': True}

@app.get(P+'/owner/refunds', dependencies=[Depends(owner)])
def refunds():
    with db() as c: return [dict(r) for r in c.execute('SELECT * FROM refunds ORDER BY created DESC')]

class Expense(BaseModel):
    description:str=Field(min_length=1,max_length=200)
    amount_paise:int=Field(gt=0)
@app.get(P+'/owner/expenses',dependencies=[Depends(owner)])
def expenses():
    with db() as c:
        return [dict(r) for r in c.execute('SELECT * FROM expenses ORDER BY created DESC LIMIT 500')]

@app.post(P+'/owner/expenses',dependencies=[Depends(owner)])
def expense(b:Expense):
    with db() as c: c.execute('INSERT INTO expenses VALUES(?,?,?,?)',(uid(),b.description,b.amount_paise,time.time()))
    return {'ok':True}
@app.get(P+'/owner/reports', dependencies=[Depends(owner)])
def reports():
    with db() as c:
        gross = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE method!='Udhar' AND status='verified'").fetchone()[0]
        refunds_total = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE status='recorded'").fetchone()[0]
        udhar = c.execute("SELECT (SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE method='Udhar' AND status='verified')-(SELECT COALESCE(SUM(amount_paise),0) FROM repayments)").fetchone()[0]
        return {'orders': c.execute('SELECT COUNT(*) FROM orders').fetchone()[0],
                'verified_receipts_paise': max(0,gross-refunds_total),
                'refunds_paise': refunds_total, 'udhar_paise': max(0,udhar),
                'expenses_paise': c.execute('SELECT COALESCE(SUM(amount_paise),0) FROM expenses').fetchone()[0]}
@app.get(P+'/owner/export',dependencies=[Depends(owner)])
def export():
    with db() as c:
        rows=c.execute('SELECT id,created,status,price FROM orders ORDER BY created').fetchall()
    out=io.StringIO(); w=csv.writer(out); w.writerow(['order_id','created','status','total'])
    for r in rows: w.writerow([r['id'],r['created'],r['status'],json.loads(r['price'])['total']])
    return Response(out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=orders.csv'})
@app.get(P+'/owner/jobs',dependencies=[Depends(owner)])
def jobs():
    with db() as c: return [dict(r) for r in c.execute('SELECT * FROM jobs ORDER BY created DESC')]
@app.post(P+'/owner/backups',dependencies=[Depends(owner)])
def backup():
    dest=ROOT/'backups'; dest.mkdir(exist_ok=True)
    bid=uid(); path=dest/(bid+'.sqlite3')
    src=sqlite3.connect(ROOT/'pmt.sqlite3'); dst=sqlite3.connect(path)
    try: src.backup(dst)
    finally: dst.close(); src.close()
    with db() as c: c.execute('INSERT INTO backups VALUES(?,?,?)',(bid,str(path),time.time()))
    return {'id':bid,'type':'database-only'}
@app.get(P+'/owner/backups',dependencies=[Depends(owner)])
def backups():
    with db() as c: return [dict(r) for r in c.execute('SELECT id,created FROM backups ORDER BY created DESC')]

import printers

import ledger

import retention

import transfers

import checkout


# Register role-based staff and shop print-agent API routes.
import staff
import agent_api


@app.get(P+"/owner/qr/config",dependencies=[Depends(owner)])
def qr_config():
    return {"public_url":os.environ.get("PMT_PUBLIC_URL","").strip(),
            "lan_url":os.environ.get("PMT_LAN_URL","").strip()}

@app.get(P+"/owner/qr",dependencies=[Depends(owner)])
def owner_qr(mode:str="public"):
    from fastapi.responses import Response
    import qrcode, io
    if mode not in {"public","lan"}: raise HTTPException(422,"QR mode must be public or lan")
    target=os.environ.get("PMT_PUBLIC_URL" if mode=="public" else "PMT_LAN_URL","").strip()
    if not target: raise HTTPException(409,"Configure PMT_PUBLIC_URL or PMT_LAN_URL before generating this QR")
    target=target.rstrip("/")+"/"
    image=qrcode.make(target)
    stream=io.BytesIO(); image.save(stream,format="PNG")
    return Response(stream.getvalue(),media_type="image/png",
                    headers={"Cache-Control":"no-store, private","Content-Disposition":'attachment; filename="pmt-print-'+mode+'.png"'})


@app.get(P+"/orders/{oid}/receipt",response_class=HTMLResponse)
def customer_receipt(oid:str,sid=Depends(customer)):
    from html import escape
    with db() as c:
        o=c.execute("SELECT * FROM orders WHERE id=? AND session=?",(oid,sid)).fetchone()
        if not o: raise HTTPException(404,"Receipt not found")
        price=json.loads(o["price"])
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(oid,)).fetchone()[0]
        refunded=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(oid,)).fetchone()[0]
        paid=max(0,paid-refunded)
        shop=escape(settings(c).get("shop","Piyare Mobile Telecom"))
    due=max(0,int(price.get("total_paise",round(price["total"]*100)))-paid)
    html=f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PMT-PRINT receipt</title>
    <style>body{{font:15px/1.5 system-ui;max-width:560px;margin:30px auto;padding:18px;color:#18212b}}h1{{font-size:24px}}.line{{display:flex;justify-content:space-between;border-bottom:1px solid #ddd;padding:9px 0}}button{{padding:10px 18px;margin-top:18px}}@media print{{button{{display:none}}}}</style></head>
    <body><h1>{shop}</h1><p>Print order receipt</p><p>Order: {escape(oid)}</p><p>Status: {escape(o['status'])}</p>
    <div class="line"><span>Pages</span><b>{int(price.get('pages',0))}</b></div><div class="line"><span>Copies</span><b>{int(price.get('copies',0))}</b></div>
    <div class="line"><span>Subtotal</span><b>₹{int(price.get('subtotal_paise',0))/100:.2f}</b></div>
    <div class="line"><span>Total</span><b>₹{float(price['total']):.2f}</b></div>
    <div class="line"><span>Received</span><b>₹{paid/100:.2f}</b></div><div class="line"><span>Balance</span><b>₹{due/100:.2f}</b></div>
    <p>Payment confirmation is manual. Keep your bank receipt for UPI payments.</p><button onclick="window.print()">Print / Save PDF</button></body></html>"""
    return HTMLResponse(html,headers={"Cache-Control":"no-store, private"})
class Payment(BaseModel):
    order_id:str
    method:str=Field(pattern='^(Cash|UPI|Udhar|Other),dependencies=[Depends(owner)])
def payment(b:Payment):
    if b.method=='UPI' and not b.reference.strip():
        raise HTTPException(422,'Enter the bank transaction reference after verifying the payment in the banking app')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if b.idempotency_key:
            prior=c.execute('SELECT payment_id FROM payment_idempotency WHERE idempotency_key=?',(b.idempotency_key,)).fetchone()
            if prior:return {'id':prior['payment_id'],'duplicate':True}
        r=c.execute('SELECT price FROM orders WHERE id=?',(b.order_id,)).fetchone()
        if not r:raise HTTPException(404,'Order not found')
        price=json.loads(r[0]);total=int(price.get('total_paise',round(price['total']*100)))
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(b.order_id,)).fetchone()[0]
        refunded=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(b.order_id,)).fetchone()[0]
        if paid-refunded+b.amount_paise>total:raise HTTPException(409,'Amount exceeds remaining balance')
        pid=uid()
        c.execute('INSERT INTO payments VALUES(?,?,?,?,?,?,?)',(pid,b.order_id,b.method,b.amount_paise,'verified',b.reference,time.time()))
        if b.idempotency_key:c.execute('INSERT INTO payment_idempotency VALUES(?,?)',(b.idempotency_key,pid))
    return {'id':pid,'verified_by_owner':True}

@app.get(P+'/owner/payments',dependencies=[Depends(owner)])
def payments():
    with db() as c:return [dict(r) for r in c.execute('SELECT * FROM payments ORDER BY created DESC')]

class Refund(BaseModel):
    payment_id:str
    amount_paise:int=Field(gt=0,le=100000000)
    reference:str=Field(min_length=3,max_length=120)
    idempotency_key:str=Field(default='',max_length=100)

@app.post(P+'/owner/refunds',dependencies=[Depends(owner)])
def record_refund(b:Refund):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if b.idempotency_key:
            prior=c.execute('SELECT refund_id FROM refund_idempotency WHERE idempotency_key=?',(b.idempotency_key,)).fetchone()
            if prior:return {'id':prior['refund_id'],'duplicate':True}
        payment=c.execute('SELECT * FROM payments WHERE id=? AND status=\'verified\'',(b.payment_id,)).fetchone()
        if not payment:raise HTTPException(404,'Verified payment not found')
        if payment['method']=='Udhar':raise HTTPException(409,'Credit balances are adjusted through the credit ledger, not cash refunds')
        already=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE payment_id=? AND status='recorded'",(b.payment_id,)).fetchone()[0]
        if already+b.amount_paise>payment['amount_paise']:raise HTTPException(409,'Refund exceeds the unrefunded payment balance')
        rid=uid()
        c.execute('INSERT INTO refunds VALUES(?,?,?,?,?,?,?)',(rid,payment['order_id'],b.payment_id,b.amount_paise,b.reference,'recorded',time.time()))
        if b.idempotency_key:c.execute('INSERT INTO refund_idempotency VALUES(?,?)',(b.idempotency_key,rid))
    return {'id':rid,'status':'recorded','manually_confirmed_by_owner':True}

@app.get(P+'/owner/refunds',dependencies=[Depends(owner)])
def refunds():
    with db() as c:return [dict(r) for r in c.execute('SELECT * FROM refunds ORDER BY created DESC')]
class Expense(BaseModel):
    description:str=Field(min_length=1,max_length=200)
    amount_paise:int=Field(gt=0)
@app.post(P+'/owner/expenses',dependencies=[Depends(owner)])
def expense(b:Expense):
    with db() as c: c.execute('INSERT INTO expenses VALUES(?,?,?,?)',(uid(),b.description,b.amount_paise,time.time()))
    return {'ok':True}
@app.get(P+'/owner/reports',dependencies=[Depends(owner)])
def reports():
    with db() as c:
        return {'orders':c.execute('SELECT COUNT(*) FROM orders').fetchone()[0],
        'verified_receipts_paise':c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE method!='Udhar' AND status='verified'").fetchone()[0],
        'udhar_paise':c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE method='Udhar' AND status='verified'").fetchone()[0],
        'expenses_paise':c.execute('SELECT COALESCE(SUM(amount_paise),0) FROM expenses').fetchone()[0]}
@app.get(P+'/owner/export',dependencies=[Depends(owner)])
def export():
    with db() as c:
        rows=c.execute('SELECT id,created,status,price FROM orders ORDER BY created').fetchall()
    out=io.StringIO(); w=csv.writer(out); w.writerow(['order_id','created','status','total'])
    for r in rows: w.writerow([r['id'],r['created'],r['status'],json.loads(r['price'])['total']])
    return Response(out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=orders.csv'})
@app.get(P+'/owner/jobs',dependencies=[Depends(owner)])
def jobs():
    with db() as c: return [dict(r) for r in c.execute('SELECT * FROM jobs ORDER BY created DESC')]
@app.post(P+'/owner/backups',dependencies=[Depends(owner)])
def backup():
    dest=ROOT/'backups'; dest.mkdir(exist_ok=True)
    bid=uid(); path=dest/(bid+'.sqlite3')
    src=sqlite3.connect(ROOT/'pmt.sqlite3'); dst=sqlite3.connect(path)
    try: src.backup(dst)
    finally: dst.close(); src.close()
    with db() as c: c.execute('INSERT INTO backups VALUES(?,?,?)',(bid,str(path),time.time()))
    return {'id':bid,'type':'database-only'}
@app.get(P+'/owner/backups',dependencies=[Depends(owner)])
def backups():
    with db() as c: return [dict(r) for r in c.execute('SELECT id,created FROM backups ORDER BY created DESC')]

import printers

import ledger

import retention

import transfers

import checkout


# Register role-based staff and shop print-agent API routes.
import staff
import agent_api


@app.get(P+"/owner/qr/config",dependencies=[Depends(owner)])
def qr_config():
    return {"public_url":os.environ.get("PMT_PUBLIC_URL","").strip(),
            "lan_url":os.environ.get("PMT_LAN_URL","").strip()}

@app.get(P+"/owner/qr",dependencies=[Depends(owner)])
def owner_qr(mode:str="public"):
    from fastapi.responses import Response
    import qrcode, io
    if mode not in {"public","lan"}: raise HTTPException(422,"QR mode must be public or lan")
    target=os.environ.get("PMT_PUBLIC_URL" if mode=="public" else "PMT_LAN_URL","").strip()
    if not target: raise HTTPException(409,"Configure PMT_PUBLIC_URL or PMT_LAN_URL before generating this QR")
    target=target.rstrip("/")+"/"
    image=qrcode.make(target)
    stream=io.BytesIO(); image.save(stream,format="PNG")
    return Response(stream.getvalue(),media_type="image/png",
                    headers={"Cache-Control":"no-store, private","Content-Disposition":'attachment; filename="pmt-print-'+mode+'.png"'})


@app.get(P+"/orders/{oid}/receipt",response_class=HTMLResponse)
def customer_receipt(oid:str,sid=Depends(customer)):
    from html import escape
    with db() as c:
        o=c.execute("SELECT * FROM orders WHERE id=? AND session=?",(oid,sid)).fetchone()
        if not o: raise HTTPException(404,"Receipt not found")
        price=json.loads(o["price"])
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(oid,)).fetchone()[0]
        refunded=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(oid,)).fetchone()[0]
        paid=max(0,paid-refunded)
        shop=escape(settings(c).get("shop","Piyare Mobile Telecom"))
    due=max(0,int(price.get("total_paise",round(price["total"]*100)))-paid)
    html=f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PMT-PRINT receipt</title>
    <style>body{{font:15px/1.5 system-ui;max-width:560px;margin:30px auto;padding:18px;color:#18212b}}h1{{font-size:24px}}.line{{display:flex;justify-content:space-between;border-bottom:1px solid #ddd;padding:9px 0}}button{{padding:10px 18px;margin-top:18px}}@media print{{button{{display:none}}}}</style></head>
    <body><h1>{shop}</h1><p>Print order receipt</p><p>Order: {escape(oid)}</p><p>Status: {escape(o['status'])}</p>
    <div class="line"><span>Pages</span><b>{int(price.get('pages',0))}</b></div><div class="line"><span>Copies</span><b>{int(price.get('copies',0))}</b></div>
    <div class="line"><span>Subtotal</span><b>₹{int(price.get('subtotal_paise',0))/100:.2f}</b></div>
    <div class="line"><span>Total</span><b>₹{float(price['total']):.2f}</b></div>
    <div class="line"><span>Received</span><b>₹{paid/100:.2f}</b></div><div class="line"><span>Balance</span><b>₹{due/100:.2f}</b></div>
    <p>Payment confirmation is manual. Keep your bank receipt for UPI payments.</p><button onclick="window.print()">Print / Save PDF</button></body></html>"""
    return HTMLResponse(html,headers={"Cache-Control":"no-store, private"})
)
    amount_paise:int=Field(gt=0,le=100000000)
    reference:str=Field(default='',max_length=120)
    idempotency_key:str=Field(default='',max_length=100)

@app.post(P+'/owner/payments',dependencies=[Depends(owner)])
def payment(b:Payment):
    if b.method=='UPI' and not b.reference.strip():
        raise HTTPException(422,'Enter the bank transaction reference after verifying the payment in the banking app')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if b.idempotency_key:
            prior=c.execute('SELECT payment_id FROM payment_idempotency WHERE idempotency_key=?',(b.idempotency_key,)).fetchone()
            if prior:return {'id':prior['payment_id'],'duplicate':True}
        r=c.execute('SELECT price FROM orders WHERE id=?',(b.order_id,)).fetchone()
        if not r:raise HTTPException(404,'Order not found')
        price=json.loads(r[0]);total=int(price.get('total_paise',round(price['total']*100)))
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(b.order_id,)).fetchone()[0]
        refunded=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(b.order_id,)).fetchone()[0]
        if paid-refunded+b.amount_paise>total:raise HTTPException(409,'Amount exceeds remaining balance')
        pid=uid()
        c.execute('INSERT INTO payments VALUES(?,?,?,?,?,?,?)',(pid,b.order_id,b.method,b.amount_paise,'verified',b.reference,time.time()))
        if b.idempotency_key:c.execute('INSERT INTO payment_idempotency VALUES(?,?)',(b.idempotency_key,pid))
    return {'id':pid,'verified_by_owner':True}

@app.get(P+'/owner/payments',dependencies=[Depends(owner)])
def payments():
    with db() as c:return [dict(r) for r in c.execute('SELECT * FROM payments ORDER BY created DESC')]

class Refund(BaseModel):
    payment_id:str
    amount_paise:int=Field(gt=0,le=100000000)
    reference:str=Field(min_length=3,max_length=120)
    idempotency_key:str=Field(default='',max_length=100)

@app.post(P+'/owner/refunds',dependencies=[Depends(owner)])
def record_refund(b:Refund):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if b.idempotency_key:
            prior=c.execute('SELECT refund_id FROM refund_idempotency WHERE idempotency_key=?',(b.idempotency_key,)).fetchone()
            if prior:return {'id':prior['refund_id'],'duplicate':True}
        payment=c.execute('SELECT * FROM payments WHERE id=? AND status=\'verified\'',(b.payment_id,)).fetchone()
        if not payment:raise HTTPException(404,'Verified payment not found')
        if payment['method']=='Udhar':raise HTTPException(409,'Credit balances are adjusted through the credit ledger, not cash refunds')
        already=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE payment_id=? AND status='recorded'",(b.payment_id,)).fetchone()[0]
        if already+b.amount_paise>payment['amount_paise']:raise HTTPException(409,'Refund exceeds the unrefunded payment balance')
        rid=uid()
        c.execute('INSERT INTO refunds VALUES(?,?,?,?,?,?,?)',(rid,payment['order_id'],b.payment_id,b.amount_paise,b.reference,'recorded',time.time()))
        if b.idempotency_key:c.execute('INSERT INTO refund_idempotency VALUES(?,?)',(b.idempotency_key,rid))
    return {'id':rid,'status':'recorded','manually_confirmed_by_owner':True}

@app.get(P+'/owner/refunds',dependencies=[Depends(owner)])
def refunds():
    with db() as c:return [dict(r) for r in c.execute('SELECT * FROM refunds ORDER BY created DESC')]
class Expense(BaseModel):
    description:str=Field(min_length=1,max_length=200)
    amount_paise:int=Field(gt=0)
@app.post(P+'/owner/expenses',dependencies=[Depends(owner)])
def expense(b:Expense):
    with db() as c: c.execute('INSERT INTO expenses VALUES(?,?,?,?)',(uid(),b.description,b.amount_paise,time.time()))
    return {'ok':True}
@app.get(P+'/owner/reports',dependencies=[Depends(owner)])
def reports():
    with db() as c:
        return {'orders':c.execute('SELECT COUNT(*) FROM orders').fetchone()[0],
        'verified_receipts_paise':c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE method!='Udhar' AND status='verified'").fetchone()[0],
        'udhar_paise':c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE method='Udhar' AND status='verified'").fetchone()[0],
        'expenses_paise':c.execute('SELECT COALESCE(SUM(amount_paise),0) FROM expenses').fetchone()[0]}
@app.get(P+'/owner/export',dependencies=[Depends(owner)])
def export():
    with db() as c:
        rows=c.execute('SELECT id,created,status,price FROM orders ORDER BY created').fetchall()
    out=io.StringIO(); w=csv.writer(out); w.writerow(['order_id','created','status','total'])
    for r in rows: w.writerow([r['id'],r['created'],r['status'],json.loads(r['price'])['total']])
    return Response(out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename=orders.csv'})
@app.get(P+'/owner/jobs',dependencies=[Depends(owner)])
def jobs():
    with db() as c: return [dict(r) for r in c.execute('SELECT * FROM jobs ORDER BY created DESC')]
@app.post(P+'/owner/backups',dependencies=[Depends(owner)])
def backup():
    dest=ROOT/'backups'; dest.mkdir(exist_ok=True)
    bid=uid(); path=dest/(bid+'.sqlite3')
    src=sqlite3.connect(ROOT/'pmt.sqlite3'); dst=sqlite3.connect(path)
    try: src.backup(dst)
    finally: dst.close(); src.close()
    with db() as c: c.execute('INSERT INTO backups VALUES(?,?,?)',(bid,str(path),time.time()))
    return {'id':bid,'type':'database-only'}
@app.get(P+'/owner/backups',dependencies=[Depends(owner)])
def backups():
    with db() as c: return [dict(r) for r in c.execute('SELECT id,created FROM backups ORDER BY created DESC')]

import printers

import ledger

import retention

import transfers

import checkout


# Register role-based staff and shop print-agent API routes.
import staff
import agent_api


@app.get(P+"/owner/qr/config",dependencies=[Depends(owner)])
def qr_config():
    return {"public_url":os.environ.get("PMT_PUBLIC_URL","").strip(),
            "lan_url":os.environ.get("PMT_LAN_URL","").strip()}

@app.get(P+"/owner/qr",dependencies=[Depends(owner)])
def owner_qr(mode:str="public"):
    from fastapi.responses import Response
    import qrcode, io
    if mode not in {"public","lan"}: raise HTTPException(422,"QR mode must be public or lan")
    target=os.environ.get("PMT_PUBLIC_URL" if mode=="public" else "PMT_LAN_URL","").strip()
    if not target: raise HTTPException(409,"Configure PMT_PUBLIC_URL or PMT_LAN_URL before generating this QR")
    target=target.rstrip("/")+"/"
    image=qrcode.make(target)
    stream=io.BytesIO(); image.save(stream,format="PNG")
    return Response(stream.getvalue(),media_type="image/png",
                    headers={"Cache-Control":"no-store, private","Content-Disposition":'attachment; filename="pmt-print-'+mode+'.png"'})


@app.get(P+"/orders/{oid}/receipt",response_class=HTMLResponse)
def customer_receipt(oid:str,sid=Depends(customer)):
    from html import escape
    with db() as c:
        o=c.execute("SELECT * FROM orders WHERE id=? AND session=?",(oid,sid)).fetchone()
        if not o: raise HTTPException(404,"Receipt not found")
        price=json.loads(o["price"])
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(oid,)).fetchone()[0]
        refunded=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(oid,)).fetchone()[0]
        paid=max(0,paid-refunded)
        shop=escape(settings(c).get("shop","Piyare Mobile Telecom"))
    due=max(0,int(price.get("total_paise",round(price["total"]*100)))-paid)
    html=f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PMT-PRINT receipt</title>
    <style>body{{font:15px/1.5 system-ui;max-width:560px;margin:30px auto;padding:18px;color:#18212b}}h1{{font-size:24px}}.line{{display:flex;justify-content:space-between;border-bottom:1px solid #ddd;padding:9px 0}}button{{padding:10px 18px;margin-top:18px}}@media print{{button{{display:none}}}}</style></head>
    <body><h1>{shop}</h1><p>Print order receipt</p><p>Order: {escape(oid)}</p><p>Status: {escape(o['status'])}</p>
    <div class="line"><span>Pages</span><b>{int(price.get('pages',0))}</b></div><div class="line"><span>Copies</span><b>{int(price.get('copies',0))}</b></div>
    <div class="line"><span>Subtotal</span><b>₹{int(price.get('subtotal_paise',0))/100:.2f}</b></div>
    <div class="line"><span>Total</span><b>₹{float(price['total']):.2f}</b></div>
    <div class="line"><span>Received</span><b>₹{paid/100:.2f}</b></div><div class="line"><span>Balance</span><b>₹{due/100:.2f}</b></div>
    <p>Payment confirmation is manual. Keep your bank receipt for UPI payments.</p><button onclick="window.print()">Print / Save PDF</button></body></html>"""
    return HTMLResponse(html,headers={"Cache-Control":"no-store, private"})
