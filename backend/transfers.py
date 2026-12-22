"""Chunked uploads and optional local document conversion."""
from main import app, db, customer, owner, P, ROOT, FILES, uid, settings, HTTPException, Depends
from fastapi import Request
from pydantic import BaseModel, Field
from pathlib import Path
import time, shutil, subprocess, os, hashlib, json
from fastapi.responses import FileResponse
TMP=ROOT/'chunks'
TMP.mkdir(exist_ok=True)
with db() as c:
    c.execute('CREATE TABLE IF NOT EXISTS chunks(id TEXT PRIMARY KEY, session TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, offset INTEGER NOT NULL, created REAL NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS previews(file_id TEXT PRIMARY KEY, path TEXT NOT NULL)')
class Start(BaseModel):
    name:str=Field(min_length=1,max_length=200)
    size:int=Field(gt=0)
@app.post(P+'/transfers')
def start(b:Start,sid=Depends(customer)):
    name=Path(b.name).name
    if Path(name).suffix.lower() not in {'.pdf','.png','.jpg','.jpeg','.webp','.doc','.docx','.txt','.ppt','.pptx','.xls','.xlsx','.svg','.snote'}: raise HTTPException(415,'Unsupported format')
    with db() as c:
        if b.size>settings(c)['max_bytes']: raise HTTPException(413)
        tid=uid()
        c.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?)',(tid,sid,name,b.size,0,time.time()))
    return {'id':tid,'offset':0}
@app.get(P+'/transfers/{tid}')
def progress(tid:str,sid=Depends(customer)):
    with db() as c: r=c.execute('SELECT id,size,offset FROM chunks WHERE id=? AND session=?',(tid,sid)).fetchone()
    if not r: raise HTTPException(404)
    return dict(r)
@app.put(P+'/transfers/{tid}')
async def chunk(tid:str,request:Request,offset:int,sid=Depends(customer)):
    data=bytearray()
    async for part in request.stream():
        data.extend(part)
        if len(data)>1048576: raise HTTPException(413,'Chunk exceeds 1 MiB')
    if not data: raise HTTPException(400,'Empty chunk')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute('SELECT * FROM chunks WHERE id=? AND session=?',(tid,sid)).fetchone()
        if not r: raise HTTPException(404)
        if offset!=r['offset'] or offset+len(data)>r['size']: raise HTTPException(409,'Offset mismatch')
        path=TMP/tid
        with path.open('r+b' if path.exists() else 'w+b') as f:
            f.seek(offset); f.write(data); f.truncate(offset+len(data))
        c.execute('UPDATE chunks SET offset=? WHERE id=?',(offset+len(data),tid))
    return {'offset':offset+len(data)}
@app.post(P+'/transfers/{tid}/finish')
def finish(tid:str,sid=Depends(customer)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute('SELECT * FROM chunks WHERE id=? AND session=?',(tid,sid)).fetchone()
        if not r: raise HTTPException(404)
        path=TMP/tid
        if r['offset']!=r['size'] or not path.exists() or path.stat().st_size!=r['size']: raise HTTPException(409,'Incomplete')
        fid=uid(); dest=FILES/fid
        path.rename(dest)
        c.execute('INSERT INTO files VALUES(?,?,?,?,?,?)',(fid,sid,r['name'],str(dest),r['size'],time.time()))
        c.execute('DELETE FROM chunks WHERE id=?',(tid,))
    return {'id':fid,'name':r['name'],'size':r['size']}
@app.post(P+'/uploads/{fid}/convert')
def convert(fid:str,sid=Depends(customer)):
    with db() as c: r=c.execute('SELECT * FROM files WHERE id=? AND session=?',(fid,sid)).fetchone()
    if not r: raise HTTPException(404)
    ext=Path(r['name']).suffix.lower()
    if ext=='.pdf': return {'ready':True}
    if ext not in {'.doc','.docx','.txt','.ppt','.pptx','.xls','.xlsx'}: raise HTTPException(415,'Conversion not supported')
    exe=shutil.which('libreoffice') or shutil.which('soffice')
    if not exe: raise HTTPException(503,'Install LibreOffice on kiosk host')
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        src=Path(tmp)/('document'+ext); shutil.copyfile(r['path'],src)
        try:
            subprocess.run([exe,'-env:UserInstallation='+ (Path(tmp)/'profile').as_uri(),'--headless','--convert-to','pdf','--outdir',tmp,str(src)],timeout=90,check=True,capture_output=True)
        except (OSError,subprocess.SubprocessError): raise HTTPException(422,'Conversion failed')
        pdf=Path(tmp)/'document.pdf'
        if not pdf.exists(): raise HTTPException(422,'No PDF produced')
        dest=FILES/(fid+'.pdf'); shutil.copyfile(pdf,dest)
    with db() as c: c.execute('INSERT OR REPLACE INTO previews VALUES(?,?)',(fid,str(dest)))
    return {'ready':True}
@app.get(P+'/uploads/{fid}/preview')
def preview(fid:str,sid=Depends(customer)):
    with db() as c:
        r=c.execute('SELECT f.path,f.name,p.path AS converted FROM files f LEFT JOIN previews p ON p.file_id=f.id WHERE f.id=? AND f.session=?',(fid,sid)).fetchone()
    if not r: raise HTTPException(404)
    path=r['converted'] or r['path']
    return FileResponse(path,media_type='application/pdf' if r['converted'] or r['name'].lower().endswith('.pdf') else 'application/octet-stream')
