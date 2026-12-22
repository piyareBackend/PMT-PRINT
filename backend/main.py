from pathlib import Path
import os, sqlite3, secrets, hashlib, hmac, time, json, uuid
from contextlib import contextmanager
from fastapi import FastAPI, HTTPException, Header, Depends, UploadFile, File
from pydantic import BaseModel, Field

ROOT = Path(os.environ.get("PMT_DATA", "./private-data")).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
FILES = ROOT / "uploads"
FILES.mkdir(exist_ok=True)
app = FastAPI(title="Shop PMT API", version="1.0")
P = "/api/v1"
def uid(): return uuid.uuid4().hex
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
@contextmanager
def db():
    c=sqlite3.connect(ROOT/"pmt.sqlite3", timeout=20)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally: c.close()

def migrate():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS migrations(version INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS owner_tokens(token TEXT PRIMARY KEY, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id), name TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id), created REAL NOT NULL, status TEXT NOT NULL, config TEXT NOT NULL, price TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), status TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), status TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS payments(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES orders(id),method TEXT NOT NULL,amount_paise INTEGER NOT NULL,status TEXT NOT NULL,reference TEXT NOT NULL,created REAL NOT NULL);
        INSERT OR IGNORE INTO migrations VALUES(1);
        """)
        c.execute("INSERT OR IGNORE INTO settings VALUES('config',?)",(json.dumps({"shop":"Shop PMT","bw":2,"color":10,"open":True,"retention_hours":24,"max_bytes":20971520}),))
migrate()
def settings(c): return json.loads(c.execute("SELECT value FROM settings WHERE key='config'").fetchone()[0])
def bearer(authorization):
    if not authorization or not authorization.startswith("Bearer "): raise HTTPException(401,"Authentication required")
    return digest(authorization[7:])
def customer(authorization: str = Header(None)):
    token=bearer(authorization)
    with db() as c: r=c.execute("SELECT id FROM sessions WHERE token=?",(token,)).fetchone()
    if not r: raise HTTPException(401,"Invalid session")
    return r[0]
def owner(authorization: str = Header(None)):
    token=bearer(authorization)
    with db() as c: r=c.execute("SELECT 1 FROM owner_tokens WHERE token=? AND expires>?",(token,time.time())).fetchone()
    if not r: raise HTTPException(401,"Owner login required")
def view(row):
    d=dict(row)
    for k in ("config","price"): d[k]=json.loads(d[k])
    d.pop("session",None)
    return d
@app.post(P+"/customer/session")
def session():
    token=secrets.token_urlsafe(32)
    with db() as c: c.execute("INSERT INTO sessions VALUES(?,?,?)",(uid(),digest(token),time.time()))
    return {"token":token}
class Login(BaseModel):
    password: str
@app.post(P+"/owner/login")
def login(body:Login):
    password=os.environ.get("PMT_OWNER_PASSWORD","")
    if not password or not hmac.compare_digest(body.password.encode(),password.encode()): raise HTTPException(401,"Invalid credentials")
    token=secrets.token_urlsafe(32)
    with db() as c:
        c.execute("DELETE FROM owner_tokens WHERE expires<?",(time.time(),))
        c.execute("INSERT INTO owner_tokens VALUES(?,?)",(digest(token),time.time()+3600))
    return {"token":token,"expires_in":3600}
@app.get(P+"/customer/config")
def public_config():
    with db() as c: return settings(c)
@app.get(P+"/settings",dependencies=[Depends(owner)])
def get_settings():
    with db() as c: return settings(c)
class Config(BaseModel):
    shop: str=Field(min_length=1,max_length=100)
    bw: float=Field(ge=0,le=10000)
    color: float=Field(ge=0,le=10000)
    open: bool=True
    retention_hours: int=Field(default=24,ge=1,le=8760)
    max_bytes: int=Field(default=20971520,ge=1024,le=104857600)
@app.put(P+"/settings",dependencies=[Depends(owner)])
def update_settings(body:Config):
    with db() as c: c.execute("UPDATE settings SET value=? WHERE key='config'",(body.model_dump_json(),))
    return body
@app.post(P+"/uploads")
def upload(file:UploadFile=File(...), sid=Depends(customer)):
    ext=Path(file.filename or "").suffix.lower()
    if ext not in {".pdf",".png",".jpg",".jpeg",".webp",".doc",".docx",".txt",".ppt",".pptx",".xls",".xlsx",".svg",".snote"}: raise HTTPException(415,"Unsupported format")
    with db() as c: limit=settings(c)["max_bytes"]
    fid=uid(); path=FILES/fid; size=0
    try:
        with path.open("xb") as out:
            while chunk:=file.file.read(1024*1024):
                size+=len(chunk)
                if size>limit: raise HTTPException(413,"File too large")
                out.write(chunk)
        with db() as c: c.execute("INSERT INTO files VALUES(?,?,?,?,?,?)",(fid,sid,Path(file.filename).name,str(path),size,time.time()))
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"id":fid,"name":Path(file.filename).name,"size":size}
@app.get(P+"/uploads")
def list_files(sid=Depends(customer)):
    with db() as c: return [dict(r) for r in c.execute("SELECT id,name,size,created FROM files WHERE session=?",(sid,))]
@app.delete(P+"/uploads/{fid}")
def delete_file(fid:str,sid=Depends(customer)):
    with db() as c:
        r=c.execute("SELECT path FROM files WHERE id=? AND session=?",(fid,sid)).fetchone()
        if not r: raise HTTPException(404)
        for o in c.execute("SELECT config FROM orders WHERE session=?",(sid,)):
            if fid in json.loads(o[0]).get("file_ids",[]): raise HTTPException(409,"File belongs to an order")
        c.execute("DELETE FROM files WHERE id=?",(fid,))
    Path(r[0]).unlink(missing_ok=True)
    return {"deleted":True}
class Order(BaseModel):
    file_ids: list[str]=Field(min_length=1,max_length=50)
    pages: int=Field(ge=1,le=10000)
    copies: int=Field(default=1,ge=1,le=1000)
    color: bool=False
    duplex: bool=False
    payment: str=Field(default="Cash",pattern="^(Cash|UPI|Udhar|Split)$")
def quote(c,b):
    from checkout import calculate
    return calculate(c,b)
@app.post(P+"/checkout/quote")
def price(body:Order,sid=Depends(customer)):
    with db() as c: return quote(c,body)
@app.post(P+"/orders")
def create_order(body:Order,sid=Depends(customer)):
    with db() as c:
        if not settings(c)["open"]: raise HTTPException(409,"Orders closed")
        for fid in body.file_ids:
            if not c.execute("SELECT 1 FROM files WHERE id=? AND session=?",(fid,sid)).fetchone(): raise HTTPException(404,"File not found")
        oid=uid(); now=time.time(); p=quote(c,body)
        c.execute("INSERT INTO orders VALUES(?,?,?,?,?,?)",(oid,sid,now,"Awaiting owner approval",body.model_dump_json(),json.dumps(p)))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",(oid,"Awaiting owner approval",now))
        return view(c.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone())
@app.get(P+"/orders")
def my_orders(sid=Depends(customer)):
    with db() as c: return [view(r) for r in c.execute("SELECT * FROM orders WHERE session=? ORDER BY created DESC",(sid,))]
@app.get(P+"/orders/{oid}")
def my_order(oid:str,sid=Depends(customer)):
    with db() as c: r=c.execute("SELECT * FROM orders WHERE id=? AND session=?",(oid,sid)).fetchone()
    if not r: raise HTTPException(404)
    return view(r)
@app.get(P+"/owner/orders",dependencies=[Depends(owner)])
def all_orders():
    with db() as c: return [view(r) for r in c.execute("SELECT * FROM orders ORDER BY created DESC")]
class Transition(BaseModel):
    status:str
@app.post(P+"/owner/orders/{oid}/status",dependencies=[Depends(owner)])
def transition(oid:str,body:Transition):
    allowed={"Awaiting owner approval":{"Approved","Cancelled"},"Approved":{"Queued","Cancelled"},"Queued":{"Cancelled"}}
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        r=c.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone()
        if not r: raise HTTPException(404)
        if body.status not in allowed.get(r["status"],set()): raise HTTPException(409,"Invalid transition")
        if body.status=="Queued":
            # Only owner-recorded, verified receipts or approved credit cover an order.
            total=round(json.loads(r["price"])["total"]*100)
            covered=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(oid,)).fetchone()[0]
            if covered<total:
                raise HTTPException(409,"Record verified payment or approved credit before queuing")
        c.execute("UPDATE orders SET status=? WHERE id=?",(body.status,oid))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",(oid,body.status,time.time()))
        if body.status=="Queued": c.execute("INSERT INTO jobs VALUES(?,?,?,?)",(uid(),oid,"Queued",time.time()))
        if body.status=="Cancelled": c.execute("UPDATE jobs SET status='Cancelled' WHERE order_id=? AND status='Queued'",(oid,))
    return {"status":body.status}
