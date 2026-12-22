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
    CREATE TABLE IF NOT EXISTS expenses(id TEXT PRIMARY KEY,description TEXT NOT NULL,amount_paise INTEGER NOT NULL,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS printers(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,enabled INTEGER NOT NULL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS backups(id TEXT PRIMARY KEY,path TEXT NOT NULL,created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS invoices(id TEXT PRIMARY KEY,order_id TEXT UNIQUE NOT NULL REFERENCES orders(id),created REAL NOT NULL);
    """)
@app.get('/',response_class=HTMLResponse)
def portal(): return (WEB/'customer.html').read_text()
@app.get('/owner',response_class=HTMLResponse)
def owner_page(): return (WEB/'owner.html').read_text()
@app.get('/assets/{name}')
def asset(name:str):
    if name not in {'ui.js','style.css'}: raise HTTPException(404)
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
        c.execute('DELETE FROM files WHERE id=?',(fid,))
    Path(r[0]).unlink(missing_ok=True)
    return {'deleted':True}
class Payment(BaseModel):
    order_id:str
    method:str=Field(pattern='^(Cash|UPI|Udhar|Other)$')
    amount_paise:int=Field(gt=0,le=100000000)
    reference:str=Field(default='',max_length=100)
@app.post(P+'/owner/payments',dependencies=[Depends(owner)])
def payment(b:Payment):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute('SELECT price FROM orders WHERE id=?',(b.order_id,)).fetchone()
        if not r: raise HTTPException(404)
        total=round(json.loads(r[0])['total']*100)
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(b.order_id,)).fetchone()[0]
        if paid+b.amount_paise>total: raise HTTPException(409,'Amount exceeds balance')
        pid=uid()
        c.execute('INSERT INTO payments VALUES(?,?,?,?,?,?,?)',(pid,b.order_id,b.method,b.amount_paise,'verified',b.reference,time.time()))
    return {'id':pid}
@app.get(P+'/owner/payments',dependencies=[Depends(owner)])
def payments():
    with db() as c: return [dict(r) for r in c.execute('SELECT * FROM payments ORDER BY created DESC')]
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
