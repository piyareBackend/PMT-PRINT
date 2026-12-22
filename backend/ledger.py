"""Additional owner ledger and invoice endpoints."""
from main import app, db, owner, P, HTTPException, Depends, uid
from pydantic import BaseModel, Field
import time, json
from fastapi.responses import HTMLResponse
from html import escape

class Repayment(BaseModel):
    order_id:str
    amount_paise:int=Field(gt=0)
    reference:str=Field(default='',max_length=100)
with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS repayments(id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), amount_paise INTEGER NOT NULL, reference TEXT NOT NULL, created REAL NOT NULL)""")
@app.get(P+'/owner/ledger',dependencies=[Depends(owner)])
def ledger():
    with db() as c:
        rows=c.execute("""SELECT p.order_id, SUM(p.amount_paise) AS credit,
        COALESCE((SELECT SUM(r.amount_paise) FROM repayments r WHERE r.order_id=p.order_id),0) AS repaid
        FROM payments p WHERE p.method='Udhar' AND p.status='verified' GROUP BY p.order_id""").fetchall()
        return [dict(r, outstanding_paise=r['credit']-r['repaid']) for r in rows]
@app.post(P+'/owner/ledger/repay',dependencies=[Depends(owner)])
def repay(b:Repayment):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        credit=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND method='Udhar' AND status='verified'",(b.order_id,)).fetchone()[0]
        paid=c.execute('SELECT COALESCE(SUM(amount_paise),0) FROM repayments WHERE order_id=?',(b.order_id,)).fetchone()[0]
        if b.amount_paise>credit-paid: raise HTTPException(409,'Exceeds outstanding balance')
        rid=uid()
        c.execute('INSERT INTO repayments VALUES(?,?,?,?,?)',(rid,b.order_id,b.amount_paise,b.reference,time.time()))
    return {'id':rid}
@app.get(P+'/owner/ledger/history',dependencies=[Depends(owner)])
def ledger_history():
    with db() as c: return [dict(r) for r in c.execute('SELECT * FROM repayments ORDER BY created DESC')]
@app.get(P+'/owner/invoices/{oid}',response_class=HTMLResponse,dependencies=[Depends(owner)])
def invoice(oid:str):
    with db() as c:
        o=c.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()
        if not o: raise HTTPException(404)
        c.execute('INSERT OR IGNORE INTO invoices VALUES(?,?,?)',(uid(),oid,time.time()))
        inv=c.execute('SELECT id FROM invoices WHERE order_id=?',(oid,)).fetchone()[0]
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified' AND method!='Udhar'",(oid,)).fetchone()[0]
        from main import settings
        shop=settings(c)['shop']; price=json.loads(o['price'])
    return '<!doctype html><html><head><meta charset="utf-8"><title>Invoice</title></head><body><h1>'+escape(shop)+'</h1><h2>Invoice</h2><p>Invoice: '+escape(inv)+'</p><p>Order: '+escape(oid)+'</p><p>Pages: '+str(price['pages'])+' × '+str(price['copies'])+'</p><p>Rate: ₹'+str(price['rate'])+'</p><p>Total: ₹'+str(price['total'])+'</p><p>Cash/UPI received: ₹'+str(paid/100)+'</p><p>Use browser print to save as PDF.</p></body></html>'
