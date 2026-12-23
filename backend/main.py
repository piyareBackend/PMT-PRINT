from pathlib import Path
import os, sqlite3, secrets, hashlib, hmac, time, json, uuid
from contextlib import contextmanager
from fastapi import FastAPI, HTTPException, Header, Depends, UploadFile, File
from pydantic import BaseModel, Field
from documents import ALLOWED, InvalidDocument, inspect_document, selected_page_count

ROOT = Path(os.environ.get("PMT_DATA", "./private-data")).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
FILES = ROOT / "uploads"
FILES.mkdir(exist_ok=True)
PRODUCTION = os.environ.get("PMT_ENV", "development").lower() == "production"
SERVER_UPLOADS_ENABLED = os.environ.get("PMT_ALLOW_SERVER_UPLOADS", "0").lower() in {"1", "true", "yes"}
app = FastAPI(title="PMT-PRINT API", version="1.1",
              docs_url=None if PRODUCTION else "/docs",
              redoc_url=None if PRODUCTION else "/redoc",
              openapi_url=None if PRODUCTION else "/openapi.json")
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
        CREATE TABLE IF NOT EXISTS document_metadata(file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,mime TEXT NOT NULL,page_count INTEGER,sha256 TEXT NOT NULL,verified INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id), created REAL NOT NULL, status TEXT NOT NULL, config TEXT NOT NULL, price TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), status TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), status TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS payments(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES orders(id),method TEXT NOT NULL,amount_paise INTEGER NOT NULL,status TEXT NOT NULL,reference TEXT NOT NULL,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS order_idempotency(idempotency_key TEXT PRIMARY KEY,session_id TEXT NOT NULL,order_id TEXT NOT NULL);
        INSERT OR IGNORE INTO migrations VALUES(1);
        """)
        c.execute("INSERT OR IGNORE INTO settings VALUES('config',?)",(json.dumps({"shop":"Shop PMT","bw":2,"color":10,"open":True,"retention_hours":24,"retention_minutes":None,"max_bytes":524288000}),))
        # Upgrade only the untouched historical 20 MiB default. Preserve any owner-selected limit.
        existing=c.execute("SELECT value FROM settings WHERE key='config'").fetchone()
        if existing:
            current=json.loads(existing["value"])
            if current.get("max_bytes")==20971520:
                current["max_bytes"]=524288000
                c.execute("UPDATE settings SET value=? WHERE key='config'",(json.dumps(current),))
migrate()
def settings(c): return json.loads(c.execute("SELECT value FROM settings WHERE key='config'").fetchone()[0])
def bearer(authorization):
    if not authorization or not authorization.startswith("Bearer "): raise HTTPException(401,"Authentication required")
    return digest(authorization[7:])
CUSTOMER_SESSION_TTL = 30 * 24 * 60 * 60

def customer(authorization: str = Header(None)):
    token=bearer(authorization)
    with db() as c:
        r=c.execute("SELECT id,created FROM sessions WHERE token=?",(token,)).fetchone()
    if not r: raise HTTPException(401,"Invalid customer session")
    if time.time() - r["created"] > CUSTOMER_SESSION_TTL:
        raise HTTPException(401,"Customer session expired. Start a new customer session.")
    return r["id"]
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
    return {"token":token,"expires_in":CUSTOMER_SESSION_TTL}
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
    retention_minutes: int | None=Field(default=None,ge=15,le=525600)
    max_bytes: int=Field(default=524288000,ge=1024,le=524288000)
@app.put(P+"/settings",dependencies=[Depends(owner)])
def update_settings(body:Config):
    with db() as c: c.execute("UPDATE settings SET value=? WHERE key='config'",(body.model_dump_json(),))
    return body
@app.post(P+"/uploads")
def upload(file:UploadFile=File(...), sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED:
        raise HTTPException(410, "Server-side file storage is disabled. Use the direct shop-PC transfer.")
    safe_name=Path(file.filename or "document").name
    ext=Path(safe_name).suffix.lower()
    if ext not in ALLOWED: raise HTTPException(415,"Unsupported format")
    with db() as c: limit=settings(c)["max_bytes"]
    fid=uid(); path=FILES/fid; size=0
    try:
        with path.open("xb") as out:
            while chunk:=file.file.read(1024*1024):
                size+=len(chunk)
                if size>limit: raise HTTPException(413,"File too large")
                out.write(chunk)
        try:
            metadata=inspect_document(path,safe_name)
        except InvalidDocument as exc:
            raise HTTPException(422,str(exc))
        with db() as c:
            c.execute("INSERT INTO files VALUES(?,?,?,?,?,?)",(fid,sid,safe_name,str(path),size,time.time()))
            c.execute("INSERT INTO document_metadata VALUES(?,?,?,?,?)",(fid,metadata["mime"],metadata["page_count"],metadata["sha256"],1))
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"id":fid,"name":Path(file.filename).name,"size":size}
@app.get(P+"/uploads")
def list_files(sid=Depends(customer)):
    with db() as c:
        return [dict(r) for r in c.execute("""SELECT f.id,f.name,f.size,f.created,m.page_count,m.mime,m.verified
          FROM files f LEFT JOIN document_metadata m ON m.file_id=f.id WHERE f.session=?""",(sid,))]

class RenameFile(BaseModel):
    name: str=Field(min_length=1,max_length=200)

@app.patch(P+"/uploads/{fid}")
def rename_upload(fid:str,body:RenameFile,sid=Depends(customer)):
    name=Path(body.name).name
    if not name or Path(name).suffix.lower() not in ALLOWED:
        raise HTTPException(422,"Use a supported document extension and filename")
    with db() as c:
        row=c.execute("SELECT name FROM files WHERE id=? AND session=?",(fid,sid)).fetchone()
        if not row: raise HTTPException(404,"File not found")
        if Path(name).suffix.lower()!=Path(row["name"]).suffix.lower():
            raise HTTPException(422,"Renaming cannot change the file type")
        c.execute("UPDATE files SET name=? WHERE id=?",(name,fid))
    return {"id":fid,"name":name}

@app.delete(P+"/uploads/{fid}")
def delete_file(fid:str,sid=Depends(customer)):
    with db() as c:
        r=c.execute("SELECT path FROM files WHERE id=? AND session=?",(fid,sid)).fetchone()
        if not r: raise HTTPException(404)
        for o in c.execute("SELECT config FROM orders WHERE session=?",(sid,)):
            if fid in json.loads(o[0]).get("file_ids",[]): raise HTTPException(409,"File belongs to an order")
        preview=c.execute("SELECT path FROM previews WHERE file_id=?",(fid,)).fetchone()
        if preview: Path(preview[0]).unlink(missing_ok=True)
        c.execute("DELETE FROM previews WHERE file_id=?",(fid,))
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
    paper_size: str=Field(default="A4",pattern="^(A4|A3|A5|Letter|Legal)$")
    pages_per_sheet: int=Field(default=1,ge=1,le=16)
    special_paper: bool=False
    coupon_code: str=Field(default="",max_length=40)
    page_range: str=Field(default="",max_length=200)
    idempotency_key: str=Field(default="",max_length=100)
    customer_name: str=Field(default="",max_length=100)
    customer_phone: str=Field(default="",max_length=24,pattern=r"^$|^\+?[0-9][0-9 -]{6,19}$")
def quote(c,b):
    from checkout import calculate
    return calculate(c,b)

def trusted_order(c,sid,body):
    counts=[]
    for fid in body.file_ids:
        row=c.execute("""SELECT m.page_count FROM files f LEFT JOIN document_metadata m ON m.file_id=f.id
          WHERE f.id=? AND f.session=?""",(fid,sid)).fetchone()
        if not row: raise HTTPException(404,"File not found")
        counts.append(row["page_count"])
    if counts and all(v is not None for v in counts):
        pages=sum(selected_page_count(int(v),body.page_range) for v in counts)
        if pages<1: raise HTTPException(422,"Page range selects no pages")
        return body.model_copy(update={"pages":pages})
    # Plain text files have no deterministic page count until formatted by a host printer.
    # Their page quantity remains an explicit customer input and is visible in the quote.
    return body

@app.post(P+"/checkout/quote")
def price(body:Order,sid=Depends(customer)):
    with db() as c: return quote(c,trusted_order(c,sid,body))
@app.post(P+"/orders")
def create_order(body:Order,sid=Depends(customer)):
    with db() as c:
        if not settings(c)["open"]: raise HTTPException(409,"Orders are currently closed")
        c.execute("BEGIN IMMEDIATE")
        if body.idempotency_key:
            prior=c.execute("SELECT session_id,order_id FROM order_idempotency WHERE idempotency_key=?",(body.idempotency_key,)).fetchone()
            if prior:
                if prior["session_id"]!=sid: raise HTTPException(409,"Idempotency key already used by another session")
                existing=c.execute("SELECT * FROM orders WHERE id=?",(prior["order_id"],)).fetchone()
                if existing: return view(existing)
        for fid in body.file_ids:
            if not c.execute("SELECT 1 FROM files WHERE id=? AND session=?",(fid,sid)).fetchone():
                raise HTTPException(404,"File not found in this customer session")
        body=trusted_order(c,sid,body)
        oid=uid(); now=time.time(); p=quote(c,body)
        c.execute("INSERT INTO orders VALUES(?,?,?,?,?,?)",(oid,sid,now,"Awaiting owner approval",body.model_dump_json(),json.dumps(p)))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",(oid,"Awaiting owner approval",now))
        if body.idempotency_key:
            c.execute("INSERT INTO order_idempotency VALUES(?,?,?)",(body.idempotency_key,sid,oid))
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
    with db() as c:
        result=[]
        for row in c.execute("SELECT * FROM orders ORDER BY created DESC LIMIT 500").fetchall():
            order=view(row)
            file_ids=order["config"].get("file_ids",[])
            if file_ids:
                marks=",".join("?" for _ in file_ids)
                order["files"]=[dict(f) for f in c.execute(
                    f"SELECT id,name,size,created FROM files WHERE id IN ({marks})",file_ids)]
            else:
                order["files"]=[]
            order["payments_total_paise"]=max(0,
                c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(order["id"],)).fetchone()[0]
                - c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(order["id"],)).fetchone()[0]
                ) if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='refunds'").fetchone() else c.execute(
                    "SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(order["id"],)).fetchone()[0]
            result.append(order)
        return result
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
            refunded=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",(oid,)).fetchone()[0]
            covered=max(0,covered-refunded)
            if covered<total:
                raise HTTPException(409,"Record verified payment or approved credit before queuing")
        c.execute("UPDATE orders SET status=? WHERE id=?",(body.status,oid))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",(oid,body.status,time.time()))
        if body.status=="Queued": c.execute("INSERT INTO jobs VALUES(?,?,?,?)",(uid(),oid,"Queued",time.time()))
        if body.status=="Cancelled": c.execute("UPDATE jobs SET status='Cancelled' WHERE order_id=? AND status='Queued'",(oid,))
    return {"status":body.status}
