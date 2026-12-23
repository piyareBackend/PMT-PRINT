"""Direct-to-shop transfers.

Customer bytes travel over a WebRTC DataChannel directly to the paired shop agent.
The API stores only transfer metadata and short-lived signalling messages.
"""
from __future__ import annotations

import json
import mimetypes
import re
import time
from pathlib import Path

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from main import app, db, customer, P, uid, settings
from agent_api import agent_user
from documents import ALLOWED

MAX_DIRECT_BYTES = 500 * 1024 * 1024
SIGNAL_TTL_SECONDS = 3 * 60 * 60
ONLINE_SECONDS = 35

with db() as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS direct_transfers(
      id TEXT PRIMARY KEY,
      session TEXT NOT NULL REFERENCES sessions(id),
      name TEXT NOT NULL,
      size INTEGER NOT NULL,
      status TEXT NOT NULL,
      agent_id TEXT,
      file_id TEXT UNIQUE,
      local_filename TEXT,
      sha256 TEXT,
      error TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL,
      updated REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS direct_signals(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      transfer_id TEXT NOT NULL REFERENCES direct_transfers(id) ON DELETE CASCADE,
      sender TEXT NOT NULL,
      payload TEXT NOT NULL,
      created REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_direct_signals_transfer
      ON direct_signals(transfer_id,id);
    CREATE INDEX IF NOT EXISTS idx_direct_transfer_queue
      ON direct_transfers(status,created);
    CREATE TABLE IF NOT EXISTS direct_deletions(
      id TEXT PRIMARY KEY,
      file_id TEXT NOT NULL,
      agent_id TEXT NOT NULL,
      local_filename TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'Pending',
      created REAL NOT NULL
    );
    """)

def _safe_filename(value: str) -> str:
    name = Path(value or "document").name.replace("\\", "_").replace("/", "_")
    name = re.sub(r"[^A-Za-z0-9._() -]+", "_", name).strip(" .")
    return name[:160] or "document"

class DirectStart(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    size: int = Field(gt=0, le=MAX_DIRECT_BYTES)

class Signal(BaseModel):
    type: str = Field(pattern=r"^(offer|answer|candidate|error)$")
    sdp: str = Field(default="", max_length=240000)
    candidate: dict | None = None
    message: str = Field(default="", max_length=300)

class DirectComplete(BaseModel):
    local_filename: str = Field(min_length=8, max_length=240)
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    size: int = Field(gt=0, le=MAX_DIRECT_BYTES)
    mime: str = Field(min_length=1, max_length=120)
    page_count: int | None = Field(default=None, ge=1, le=2000)

def _owned_transfer(c, tid: str, sid: str):
    row = c.execute("SELECT * FROM direct_transfers WHERE id=? AND session=?", (tid, sid)).fetchone()
    if not row:
        raise HTTPException(404, "Transfer not found")
    return row

@app.post(P + "/direct-transfers")
def start_direct_transfer(body: DirectStart, sid=Depends(customer)):
    name = _safe_filename(body.name)
    if Path(name).suffix.lower() not in ALLOWED:
        raise HTTPException(415, "This file type is not supported by the shop")
    now = time.time()
    with db() as c:
        limit = min(MAX_DIRECT_BYTES, int(settings(c).get("max_bytes", MAX_DIRECT_BYTES)))
        if body.size > limit:
            raise HTTPException(413, f"Shop upload limit is {limit // (1024*1024)} MiB")
        agent = c.execute("""SELECT id FROM print_agents
          WHERE enabled=1 AND last_seen>? ORDER BY last_seen DESC LIMIT 1""",
          (now-ONLINE_SECONDS,)).fetchone()
        if not agent:
            raise HTTPException(409, "Shop PC is offline. Ask the shop to start PMT-PRINT Agent, then scan the QR again.")
        tid = uid()
        c.execute("""INSERT INTO direct_transfers
          (id,session,name,size,status,agent_id,created,updated)
          VALUES(?,?,?,?,?,?,?,?)""",
          (tid, sid, name, body.size, "Waiting for agent", agent["id"], now, now))
    return {"id": tid, "name": name, "size": body.size, "status": "Waiting for agent",
            "max_bytes": limit, "transport": "WebRTC DataChannel", "cloud_file_storage": False}

@app.get(P + "/direct-transfers/{tid}")
def direct_status(tid: str, sid=Depends(customer)):
    with db() as c:
        row = _owned_transfer(c, tid, sid)
        return {k: row[k] for k in ("id","name","size","status","file_id","error","created","updated")}

@app.post(P + "/direct-transfers/{tid}/signals")
def customer_signal(tid: str, body: Signal, sid=Depends(customer)):
    now = time.time()
    with db() as c:
        row = _owned_transfer(c, tid, sid)
        if row["status"] in {"Failed","Expired","Delete requested"}:
            raise HTTPException(409, "Transfer is no longer active")
        cur = c.execute("INSERT INTO direct_signals(transfer_id,sender,payload,created) VALUES(?,?,?,?)",
                        (tid, "customer", body.model_dump_json(), now))
        c.execute("UPDATE direct_transfers SET updated=? WHERE id=?", (now, tid))
        return {"signal_id": cur.lastrowid}

@app.get(P + "/direct-transfers/{tid}/signals")
def customer_signals(tid: str, after: int = 0, sid=Depends(customer)):
    with db() as c:
        _owned_transfer(c, tid, sid)
        rows = c.execute("""SELECT id,payload,created FROM direct_signals
          WHERE transfer_id=? AND sender='agent' AND id>? ORDER BY id LIMIT 50""",
          (tid, after)).fetchall()
        return [dict(id=r["id"], message=json.loads(r["payload"]), created=r["created"]) for r in rows]

@app.get(P + "/agent/direct-transfers/next")
def next_direct_transfer(agent=Depends(agent_user)):
    now = time.time()
    with db() as c:
        # Old negotiations are failed explicitly; never silently reuse an old upload.
        c.execute("""UPDATE direct_transfers SET status='Failed',error='Transfer timed out',updated=?
          WHERE status IN ('Waiting for agent','Negotiating') AND updated<?""",
          (now, now-3*60*60))
        row = c.execute("""SELECT * FROM direct_transfers
          WHERE status='Waiting for agent' AND agent_id=? ORDER BY created LIMIT 1""",
          (agent["id"],)).fetchone()
        if not row:
            return {"transfer": None}
        c.execute("UPDATE direct_transfers SET status='Negotiating',updated=? WHERE id=?",
                  (now, row["id"]))
    return {"transfer": {"id": row["id"], "name": row["name"], "size": row["size"],
                         "session": row["session"], "created": row["created"]}}

@app.post(P + "/agent/direct-transfers/{tid}/signals")
def agent_signal(tid: str, body: Signal, agent=Depends(agent_user)):
    now = time.time()
    with db() as c:
        row = c.execute("SELECT status,agent_id FROM direct_transfers WHERE id=?", (tid,)).fetchone()
        if not row or row["agent_id"] != agent["id"]:
            raise HTTPException(404, "Transfer is not assigned to this agent")
        if row["status"] in {"Failed","Expired","Delete requested","Stored"}:
            raise HTTPException(409, "Transfer is no longer negotiating")
        cur = c.execute("INSERT INTO direct_signals(transfer_id,sender,payload,created) VALUES(?,?,?,?)",
                        (tid, "agent", body.model_dump_json(), now))
        c.execute("UPDATE direct_transfers SET updated=? WHERE id=?", (now, tid))
        return {"signal_id": cur.lastrowid}

@app.get(P + "/agent/direct-transfers/{tid}/signals")
def agent_signals(tid: str, after: int = 0, agent=Depends(agent_user)):
    with db() as c:
        row = c.execute("SELECT agent_id FROM direct_transfers WHERE id=?", (tid,)).fetchone()
        if not row or row["agent_id"] != agent["id"]:
            raise HTTPException(404, "Transfer is not assigned to this agent")
        rows = c.execute("""SELECT id,payload,created FROM direct_signals
          WHERE transfer_id=? AND sender='customer' AND id>? ORDER BY id LIMIT 50""",
          (tid, after)).fetchall()
        return [dict(id=r["id"], message=json.loads(r["payload"]), created=r["created"]) for r in rows]

@app.post(P + "/agent/direct-transfers/{tid}/complete")
def complete_direct_transfer(tid: str, body: DirectComplete, agent=Depends(agent_user)):
    now = time.time()
    with db() as c:
        row = c.execute("SELECT * FROM direct_transfers WHERE id=?", (tid,)).fetchone()
        if not row or row["agent_id"] != agent["id"]:
            raise HTTPException(404, "Transfer is not assigned to this agent")
        if row["status"] == "Stored" and row["file_id"]:
            return {"file_id": row["file_id"], "duplicate": True}
        expected_prefix = f"JOB-{tid[:12]}__"
        if not body.local_filename.startswith(expected_prefix) or Path(body.local_filename).name != body.local_filename:
            raise HTTPException(422, "Invalid local file name")
        if body.size != row["size"]:
            raise HTTPException(422, "Received file size does not match the upload")
        fid = uid()
        c.execute("INSERT INTO files VALUES(?,?,?,?,?,?)",
                  (fid, row["session"], row["name"], "direct://" + tid, row["size"], now))
        c.execute("INSERT INTO document_metadata VALUES(?,?,?,?,?)",
                  (fid, body.mime, body.page_count, body.sha256.lower(), 1))
        c.execute("""UPDATE direct_transfers SET status='Stored',file_id=?,local_filename=?,sha256=?,updated=?
          WHERE id=?""", (fid, body.local_filename, body.sha256.lower(), now, tid))
        c.execute("DELETE FROM direct_signals WHERE transfer_id=?", (tid,))
    return {"file_id": fid, "status": "Stored", "local_filename": body.local_filename,
            "cloud_file_storage": False}

@app.post(P + "/agent/direct-transfers/{tid}/fail")
def fail_direct_transfer(tid: str, body: dict, agent=Depends(agent_user)):
    reason = str(body.get("reason", "Direct transfer failed"))[:300]
    with db() as c:
        row = c.execute("SELECT agent_id,status FROM direct_transfers WHERE id=?", (tid,)).fetchone()
        if not row or row["agent_id"] != agent["id"]:
            raise HTTPException(404, "Transfer is not assigned to this agent")
        if row["status"] == "Stored":
            raise HTTPException(409, "Already stored")
        c.execute("UPDATE direct_transfers SET status='Failed',error=?,updated=? WHERE id=?",
                  (reason, time.time(), tid))
        c.execute("DELETE FROM direct_signals WHERE transfer_id=?", (tid,))
    return {"status": "Failed"}

@app.get(P + "/agent/direct-files/deletions")
def direct_deletion_commands(agent=Depends(agent_user)):
    with db() as c:
        return [dict(r) for r in c.execute("""SELECT id,file_id,local_filename
          FROM direct_deletions WHERE agent_id=? AND status='Pending' ORDER BY created LIMIT 100""",
          (agent["id"],))]

@app.post(P + "/agent/direct-files/deletions/{command_id}/ack")
def ack_direct_deletion(command_id: str, agent=Depends(agent_user)):
    with db() as c:
        row = c.execute("SELECT * FROM direct_deletions WHERE id=? AND agent_id=?",
                        (command_id, agent["id"])).fetchone()
        if not row:
            raise HTTPException(404, "Deletion command not found")
        c.execute("DELETE FROM previews WHERE file_id=?", (row["file_id"],))
        c.execute("DELETE FROM files WHERE id=?", (row["file_id"],))
        c.execute("DELETE FROM direct_transfers WHERE file_id=?", (row["file_id"],))
        c.execute("DELETE FROM direct_deletions WHERE id=?", (command_id,))
    return {"deleted": True}

@app.get(P + "/owner/direct-transfers", dependencies=[Depends(__import__("main").owner)])
def owner_direct_transfers():
    with db() as c:
        return [dict(r) for r in c.execute("""SELECT id,name,size,status,local_filename,created,updated,error
          FROM direct_transfers ORDER BY created DESC LIMIT 250""")]
