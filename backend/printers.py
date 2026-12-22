"""Local printer discovery and explicit dispatch. Requires OS print drivers."""
import os, shutil, subprocess, time, json
from pathlib import Path
from main import app, db, owner, P, HTTPException, Depends
from pydantic import BaseModel

def printers():
    if os.name=='nt':
        cmd=['powershell','-NoProfile','-NonInteractive','-Command',
             'Get-Printer | Select-Object -ExpandProperty Name | ConvertTo-Json -Compress']
    elif shutil.which('lpstat'):
        cmd=['lpstat','-a']
    else: return []
    try:
        r=subprocess.run(cmd,capture_output=True,text=True,timeout=10,check=True)
        if os.name=='nt':
            v=json.loads(r.stdout or '[]')
            return [v] if isinstance(v,str) else v
        return [line.split()[0] for line in r.stdout.splitlines() if line.strip()]
    except (OSError,subprocess.SubprocessError,ValueError): return []

@app.get(P+'/owner/printers',dependencies=[Depends(owner)])
def list_printers():
    return [{'name':n,'status':'unknown'} for n in printers()]

class Dispatch(BaseModel):
    printer:str
@app.post(P+'/owner/jobs/{jid}/dispatch',dependencies=[Depends(owner)])
def dispatch(jid:str,b:Dispatch):
    if b.printer not in printers(): raise HTTPException(409,'Printer unavailable')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        j=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
        if not j or j['status']!='Queued': raise HTTPException(409,'Job not queued')
        o=c.execute('SELECT * FROM orders WHERE id=?',(j['order_id'],)).fetchone()
        if not o or o['status']!='Queued': raise HTTPException(409,'Order not queued')
        config=json.loads(o['config'])
        paths=[]
        for fid in config['file_ids']:
            f=c.execute('SELECT path,name FROM files WHERE id=? AND session=?',(fid,o['session'])).fetchone()
            if not f or not Path(f['path']).is_file(): raise HTTPException(409,'Missing file')
            # Only PDF and text via CUPS; other formats need local conversion.
            converted=c.execute('SELECT path FROM previews WHERE file_id=?',(fid,)).fetchone()
            path=converted[0] if converted else f['path']
            if not converted and Path(f['name']).suffix.lower() not in {'.pdf','.txt'}:
                raise HTTPException(409,'Convert document to PDF first')
            if os.name=='nt' and (not shutil.which('SumatraPDF') or not (converted or Path(f['name']).suffix.lower()=='.pdf')):
                raise HTTPException(409,'Windows PDF printing requires SumatraPDF on PATH')
            paths.append(path)
        c.execute("UPDATE jobs SET status='Dispatching' WHERE id=?",(jid,))
    try:
        for path in paths:
            if os.name=='nt':
                opts='fit, '+str(config['copies'])+'x'+(',duplexlong' if config.get('duplex') else ',simplex')+(',color' if config['color'] else ',monochrome')
                subprocess.run(['SumatraPDF','-print-to',b.printer,'-print-settings',opts,'-silent',path],check=True,capture_output=True,timeout=60)
            else:
                cmd=['lp','-d',b.printer,'-n',str(config['copies']),'-o','ColorModel='+('RGB' if config['color'] else 'Gray')]
                if config.get('duplex'): cmd+=['-o','sides=two-sided-long-edge']
                subprocess.run(cmd+[path],check=True,capture_output=True,timeout=30)
        status='Submitted'
    except (OSError,subprocess.SubprocessError):
        status='Needs review'
    with db() as c: c.execute('UPDATE jobs SET status=? WHERE id=?',(status,jid))
    return {'status':status,'note':'Submission does not confirm physical completion.'}
