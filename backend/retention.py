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
            if str(f['path']).startswith('direct://'):
                direct=c.execute('SELECT agent_id,local_filename FROM direct_transfers WHERE file_id=?',(f['id'],)).fetchone()
                if direct and direct['local_filename']:
                    pending=c.execute("SELECT 1 FROM direct_deletions WHERE file_id=? AND status='Pending'",(f['id'],)).fetchone()
                    if not pending:
                        import uuid
                        c.execute('INSERT INTO direct_deletions VALUES(?,?,?,?,?,?)',
                                  (uuid.uuid4().hex,f['id'],direct['agent_id'],direct['local_filename'],'Pending',time.time()))
                    c.execute("UPDATE direct_transfers SET status='Delete requested',updated=? WHERE file_id=?",(time.time(),f['id']))
                    continue
                # Keep metadata for operator investigation if the paired-agent record is missing.
                continue
            Path(f['path']).unlink(missing_ok=True)
            c.execute('DELETE FROM files WHERE id=?',(f['id'],))
            removed+=1
        stale_chunks=c.execute('SELECT id FROM chunks WHERE created<?',(cutoff,)).fetchall() if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'").fetchone() else []
        for chunk in stale_chunks:
            (ROOT/'chunks'/chunk['id']).unlink(missing_ok=True)
            c.execute('DELETE FROM chunks WHERE id=?',(chunk['id'],))
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='direct_signals'").fetchone():
            c.execute('DELETE FROM direct_signals WHERE created<?',(time.time()-600,))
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
