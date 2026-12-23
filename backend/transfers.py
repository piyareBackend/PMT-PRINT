"""Resumable private uploads, content verification, conversion and customer-owned previews."""
from __future__ import annotations
import shutil, subprocess, tempfile, time
from pathlib import Path
from fastapi import Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from main import app, db, customer, P, ROOT, FILES, uid, settings, HTTPException, Depends, SERVER_UPLOADS_ENABLED
from documents import ALLOWED, InvalidDocument, inspect_document

TMP=ROOT/"chunks"
TMP.mkdir(exist_ok=True)
with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS chunks(
        id TEXT PRIMARY KEY,session TEXT NOT NULL,name TEXT NOT NULL,
        size INTEGER NOT NULL,offset INTEGER NOT NULL,created REAL NOT NULL)""")
    c.execute("CREATE TABLE IF NOT EXISTS previews(file_id TEXT PRIMARY KEY,path TEXT NOT NULL)")
    c.execute("""CREATE TABLE IF NOT EXISTS document_metadata(
        file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
        mime TEXT NOT NULL,page_count INTEGER,sha256 TEXT NOT NULL,verified INTEGER NOT NULL DEFAULT 1)""")

class Start(BaseModel):
    name: str = Field(min_length=1,max_length=200)
    size: int = Field(gt=0)

@app.post(P+"/transfers")
def start(body:Start,sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED: raise HTTPException(410,"Server-side uploads are disabled; use direct shop-PC transfer.")
    name=Path(body.name).name
    if Path(name).suffix.lower() not in ALLOWED:
        raise HTTPException(415,"Unsupported format")
    with db() as c:
        if body.size>settings(c)["max_bytes"]:
            raise HTTPException(413,"File exceeds the shop upload limit")
        tid=uid()
        c.execute("INSERT INTO chunks VALUES(?,?,?,?,?,?)",(tid,sid,name,body.size,0,time.time()))
    return {"id":tid,"offset":0,"chunk_size":1048576}

@app.get(P+"/transfers/{tid}")
def progress(tid:str,sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED: raise HTTPException(410,"Server-side uploads are disabled; use direct shop-PC transfer.")
    with db() as c:
        row=c.execute("SELECT id,size,offset FROM chunks WHERE id=? AND session=?",(tid,sid)).fetchone()
    if not row: raise HTTPException(404,"Upload not found")
    return dict(row)

@app.put(P+"/transfers/{tid}")
async def chunk(tid:str,request:Request,offset:int,sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED: raise HTTPException(410,"Server-side uploads are disabled; use direct shop-PC transfer.")
    data=bytearray()
    async for part in request.stream():
        data.extend(part)
        if len(data)>1048576:
            raise HTTPException(413,"Chunk exceeds 1 MiB")
    if not data:
        raise HTTPException(400,"Empty upload chunk")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM chunks WHERE id=? AND session=?",(tid,sid)).fetchone()
        if not row: raise HTTPException(404,"Upload not found")
        if offset!=row["offset"] or offset+len(data)>row["size"]:
            raise HTTPException(409,"Upload offset mismatch; query progress and resume from the server offset")
        path=TMP/tid
        with path.open("r+b" if path.exists() else "w+b") as stream:
            stream.seek(offset)
            stream.write(data)
            stream.flush()
        c.execute("UPDATE chunks SET offset=? WHERE id=?",(offset+len(data),tid))
    return {"offset":offset+len(data)}

@app.delete(P+"/transfers/{tid}")
def cancel(tid:str,sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED: raise HTTPException(410,"Server-side uploads are disabled; use direct shop-PC transfer.")
    with db() as c:
        row=c.execute("SELECT id FROM chunks WHERE id=? AND session=?",(tid,sid)).fetchone()
        if not row: raise HTTPException(404,"Upload not found")
        c.execute("DELETE FROM chunks WHERE id=?",(tid,))
    (TMP/tid).unlink(missing_ok=True)
    return {"cancelled":True}

@app.post(P+"/transfers/{tid}/finish")
def finish(tid:str,sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED: raise HTTPException(410,"Server-side uploads are disabled; use direct shop-PC transfer.")
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM chunks WHERE id=? AND session=?",(tid,sid)).fetchone()
        if not row: raise HTTPException(404,"Upload not found")
        source=TMP/tid
        if row["offset"]!=row["size"] or not source.is_file() or source.stat().st_size!=row["size"]:
            raise HTTPException(409,"Upload is incomplete")
        try:
            metadata=inspect_document(source,row["name"])
        except InvalidDocument as exc:
            source.unlink(missing_ok=True)
            c.execute("DELETE FROM chunks WHERE id=?",(tid,))
            raise HTTPException(422,str(exc))
        fid=uid()
        destination=FILES/fid
        source.replace(destination)
        c.execute("INSERT INTO files VALUES(?,?,?,?,?,?)",
                  (fid,sid,row["name"],str(destination),row["size"],time.time()))
        c.execute("INSERT INTO document_metadata VALUES(?,?,?,?,?)",
                  (fid,metadata["mime"],metadata["page_count"],metadata["sha256"],1))
        c.execute("DELETE FROM chunks WHERE id=?",(tid,))
    return {"id":fid,"name":row["name"],"size":row["size"],
            "page_count":metadata["page_count"],"mime":metadata["mime"],"verified":True}

@app.post(P+"/uploads/{fid}/convert")
def convert(fid:str,sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED: raise HTTPException(410,"Server-side uploads are disabled; use direct shop-PC transfer.")
    with db() as c:
        row=c.execute("""SELECT f.*,p.path AS converted FROM files f
            LEFT JOIN previews p ON p.file_id=f.id WHERE f.id=? AND f.session=?""",
            (fid,sid)).fetchone()
    if not row:
        raise HTTPException(404,"File not found")
    ext=Path(row["name"]).suffix.lower()
    if ext==".pdf":
        return {"ready":True,"page_count":inspect_document(row["path"],row["name"])["page_count"]}
    if ext not in {".doc",".docx",".pptx",".xlsx",".txt"}:
        if ext in {".png",".jpg",".jpeg",".webp"}:
            return {"ready":True,"page_count":1,"preview_kind":"image"}
        raise HTTPException(415,"No conversion adapter is available for this format")
    executable=shutil.which("libreoffice") or shutil.which("soffice")
    if not executable:
        raise HTTPException(503,"Install LibreOffice on the conversion host")
    with tempfile.TemporaryDirectory(prefix="pmt-convert-") as temporary:
        work=Path(temporary)
        source=work/("input"+ext)
        shutil.copyfile(row["path"],source)
        profile=work/"profile"
        try:
            subprocess.run([executable,"-env:UserInstallation="+profile.as_uri(),
                "--headless","--convert-to","pdf","--outdir",str(work),str(source)],
                capture_output=True,timeout=90,check=True)
        except subprocess.TimeoutExpired:
            raise HTTPException(422,"Document conversion timed out")
        except (OSError,subprocess.CalledProcessError):
            raise HTTPException(422,"Document conversion failed")
        pdf=work/"input.pdf"
        if not pdf.is_file():
            raise HTTPException(422,"Conversion did not produce a PDF")
        try:
            metadata=inspect_document(pdf,"converted.pdf")
        except InvalidDocument as exc:
            raise HTTPException(422,"Converted PDF failed validation: "+str(exc))
        destination=FILES/(fid+".pdf")
        temporary_output=FILES/(fid+".pdf.tmp")
        shutil.copyfile(pdf,temporary_output)
        temporary_output.replace(destination)
    with db() as c:
        c.execute("INSERT OR REPLACE INTO previews VALUES(?,?)",(fid,str(destination)))
        c.execute("INSERT OR REPLACE INTO document_metadata VALUES(?,?,?,?,?)",
                  (fid,metadata["mime"],metadata["page_count"],metadata["sha256"],1))
    return {"ready":True,"page_count":metadata["page_count"],"converted":True}

@app.get(P+"/uploads/{fid}/preview")
def preview(fid:str,sid=Depends(customer)):
    if not SERVER_UPLOADS_ENABLED: raise HTTPException(410,"Server-side uploads are disabled; use direct shop-PC transfer.")
    with db() as c:
        row=c.execute("""SELECT f.path,f.name,p.path AS converted,m.mime
            FROM files f LEFT JOIN previews p ON p.file_id=f.id
            LEFT JOIN document_metadata m ON m.file_id=f.id
            WHERE f.id=? AND f.session=?""",(fid,sid)).fetchone()
    if not row:
        raise HTTPException(404,"File not found")
    path=row["converted"] or row["path"]
    if not Path(path).is_file():
        raise HTTPException(410,"File expired")
    return FileResponse(path,media_type="application/pdf" if row["converted"] else
        (row["mime"] or "application/octet-stream"),
        headers={"Cache-Control":"no-store, private","X-Content-Type-Options":"nosniff"})
