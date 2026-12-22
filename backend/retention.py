"""Retention of unreferenced or terminal-order uploads."""
from main import app, db, settings, P, owner, Depends, ROOT
from pathlib import Path
import time, json, asyncio
from contextlib import suppress

def cleanup():
    removed=0
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        config=settings(c)
        minutes=config.get('retention_minutes') or config['retention_hours']*60
        cutoff=time.time()-minutes*60
        rows=c.execute('SELECT * FROM files WHERE created<?',(cutoff,)).fetchall()
        orders=c.execute('SELECT status,config FROM orders').fetchall()
        protected=set()
        for o in orders:
            if o['status'] not in {'Completed','Collected','Cancelled','Failed','Refunded'}:
                protected.update(json.loads(o['config']).get('file_ids',[]))
        for f in rows:
            if f['id'] in protected: continue
            preview=c.execute('SELECT path FROM previews WHERE file_id=?',(f['id'],)).fetchone()
            if preview: Path(preview['path']).unlink(missing_ok=True)
            c.execute('DELETE FROM previews WHERE file_id=?',(f['id'],))
            Path(f['path']).unlink(missing_ok=True)
            c.execute('DELETE FROM files WHERE id=?',(f['id'],))
            removed+=1
        stale_chunks=c.execute('SELECT id FROM chunks WHERE created<?',(cutoff,)).fetchall() if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'").fetchone() else []
        for chunk in stale_chunks:
            (ROOT/'chunks'/chunk['id']).unlink(missing_ok=True)
            c.execute('DELETE FROM chunks WHERE id=?',(chunk['id'],))
    return removed

@app.post(P+'/owner/cleanup',dependencies=[Depends(owner)])
def manual_cleanup(): return {'removed':cleanup()}

@app.on_event('startup')
async def start_cleanup():
    async def loop():
        while True:
            await asyncio.sleep(300)
            try: await asyncio.to_thread(cleanup)
            except Exception: pass
    app.state.cleanup_task=asyncio.create_task(loop())
@app.on_event('shutdown')
async def stop_cleanup():
    task=getattr(app.state,'cleanup_task',None)
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError): await task
