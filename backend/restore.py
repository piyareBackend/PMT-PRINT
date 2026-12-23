"""Offline backup/restore. Stop ALL kiosk processes before running.
python restore.py backup /path/archive.zip
python restore.py restore /path/archive.zip --confirm
"""
import argparse, os, sqlite3, zipfile, tempfile, shutil
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('action',choices=['backup','restore'])
p.add_argument('archive',type=Path)
p.add_argument('--confirm',action='store_true')
a=p.parse_args()
root=Path(os.environ.get('PMT_DATA','./private-data')).resolve()
archive=a.archive.resolve()
if archive.is_relative_to(root): raise SystemExit('Archive must be outside data directory')
if a.action=='backup':
    if not (root/'pmt.sqlite3').exists(): raise SystemExit('Database missing')
    with tempfile.TemporaryDirectory() as t:
        snap=Path(t)/'pmt.sqlite3'
        src=sqlite3.connect(root/'pmt.sqlite3'); dst=sqlite3.connect(snap)
        try: src.backup(dst)
        finally: dst.close(); src.close()
        with zipfile.ZipFile(archive,'x',zipfile.ZIP_DEFLATED) as z:
            z.write(snap,'pmt.sqlite3')
            for folder in ('uploads','chunks','Jobs'):
                for f in (root/folder).rglob('*'):
                    if f.is_file() and not f.is_symlink(): z.write(f,f.relative_to(root))
            # Preserve local dispatch history and the active agent pairing on this shop PC.
            for filename in ('agent.sqlite3','agent.json'):
                f=root/filename
                if f.is_file() and not f.is_symlink(): z.write(f,filename)
else:
    if not a.confirm: raise SystemExit('Stop kiosk and pass --confirm')
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as t:
        stage=Path(t)/'data'; stage.mkdir()
        with zipfile.ZipFile(archive) as z:
            total=0
            for item in z.infolist():
                path=Path(item.filename)
                if path.is_absolute() or '..' in path.parts or '\\' in item.filename or not path.parts or path.parts[0] not in ('pmt.sqlite3','uploads','chunks','Jobs','agent.sqlite3','agent.json'): raise SystemExit('Invalid archive')
                if (item.external_attr>>16)&0o170000==0o120000: raise SystemExit('Symlink rejected')
                total+=item.file_size
                if total>20*1024**3: raise SystemExit('Archive too large')
                z.extract(item,stage)
        db=sqlite3.connect(stage/'pmt.sqlite3')
        try:
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise SystemExit('Invalid database')
            # Existing records use absolute paths: relocate to the target data directory.
            for table,col in [('files','path'),('previews','path')]:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                    for rowid,old in db.execute(f'SELECT rowid,{col} FROM {table}').fetchall():
                        if str(old).startswith('direct://'): continue
                        name=Path(old).name
                        db.execute(f'UPDATE {table} SET {col}=? WHERE rowid=?',(str(root/'uploads'/name),rowid))
            db.execute('DELETE FROM owner_tokens')
            db.commit()
        finally: db.close()
        previous=root.with_name(root.name+'.previous')
        if previous.exists(): raise SystemExit('Previous backup exists; move it first')
        if root.exists(): root.rename(previous)
        try: stage.rename(root)
        except Exception:
            if previous.exists(): previous.rename(root)
            raise
    print('Restored. Previous data retained at',previous)
