"""Authenticated shop print-agent API. Jobs are claimed once and uncertain outcomes are never retried."""
from __future__ import annotations
import json, secrets, time
from fastapi import Depends, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pathlib import Path
from main import app, db, owner, P, uid, digest

with db() as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS agent_pairings(code_hash TEXT PRIMARY KEY, expires REAL NOT NULL, created REAL NOT NULL, used REAL NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS print_agents(id TEXT PRIMARY KEY,name TEXT NOT NULL,platform TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,printers TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,created REAL NOT NULL,last_seen REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS agent_jobs(job_id TEXT PRIMARY KEY REFERENCES jobs(id),agent_id TEXT NOT NULL REFERENCES print_agents(id),state TEXT NOT NULL,spooler_id TEXT NOT NULL DEFAULT '',detail TEXT NOT NULL DEFAULT '',updated REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS job_events(id INTEGER PRIMARY KEY AUTOINCREMENT,job_id TEXT NOT NULL,agent_id TEXT NOT NULL,event TEXT NOT NULL,detail TEXT NOT NULL DEFAULT '',created REAL NOT NULL);
    """)

def agent_user(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Agent token required")
    with db() as c:
        row = c.execute("SELECT * FROM print_agents WHERE token_hash=? AND enabled=1",
                        (digest(authorization[7:]),)).fetchone()
        if not row:
            raise HTTPException(401, "Invalid or disabled agent")
        c.execute("UPDATE print_agents SET last_seen=? WHERE id=?", (time.time(), row["id"]))
    return dict(row)

class Pairing(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    platform: str = Field(min_length=2, max_length=40)
    printers: list[str] = Field(default_factory=list, max_length=50)

@app.post(P + "/owner/agents/pairing", dependencies=[Depends(owner)])
def create_pairing():
    code = secrets.token_urlsafe(32)
    with db() as c:
        c.execute("DELETE FROM agent_pairings WHERE expires<? OR used>0", (time.time(),))
        c.execute("INSERT INTO agent_pairings(code_hash,expires,created) VALUES(?,?,?)",
                  (digest(code), time.time()+600, time.time()))
    return {"pairing_code": code, "expires_in": 600,
            "instructions": "Enter this one-time code on the shop computer. It expires in 10 minutes."}

@app.post(P + "/agent/register")
def register_agent(body: Pairing, authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "One-time pairing code required")
    code_hash = digest(authorization[7:])
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        pair = c.execute("SELECT * FROM agent_pairings WHERE code_hash=? AND used=0 AND expires>?",
                         (code_hash, time.time())).fetchone()
        if not pair:
            raise HTTPException(401, "Pairing code expired or already used")
        active = c.execute("SELECT id FROM print_agents WHERE enabled=1 LIMIT 1").fetchone()
        if active:
            raise HTTPException(409, "This release supports one active shop agent. Disable the existing agent before pairing a replacement.")
        token = secrets.token_urlsafe(48)
        aid = uid()
        c.execute("INSERT INTO print_agents VALUES(?,?,?,?,?,?,?,?)",
                  (aid, body.name, body.platform, digest(token),
                   json.dumps(sorted(set(body.printers))), 1, time.time(), time.time()))
        c.execute("UPDATE agent_pairings SET used=? WHERE code_hash=?", (time.time(), code_hash))
    return {"agent_id": aid, "token": token, "poll_seconds": 5}

@app.get(P + "/owner/agents", dependencies=[Depends(owner)])
def list_agents():
    now = time.time()
    with db() as c:
        rows = c.execute("SELECT id,name,platform,printers,enabled,created,last_seen FROM print_agents ORDER BY created DESC").fetchall()
    return [dict(r, printers=json.loads(r["printers"]),
                 status=("Online" if r["enabled"] and now-r["last_seen"]<90 else "Offline"))
            for r in rows]

@app.post(P + "/owner/agents/{aid}/disable", dependencies=[Depends(owner)])
def disable_agent(aid: str):
    with db() as c:
        cur = c.execute("UPDATE print_agents SET enabled=0 WHERE id=?", (aid,))
        if not cur.rowcount:
            raise HTTPException(404, "Agent not found")
    return {"disabled": True}

@app.get(P + "/agent/me")
def agent_me(agent=Depends(agent_user)):
    return {"id": agent["id"], "name": agent["name"], "platform": agent["platform"],
            "printers": json.loads(agent["printers"])}

@app.put(P + "/agent/printers")
def update_agent_printers(body: dict, agent=Depends(agent_user)):
    printers = body.get("printers", [])
    if not isinstance(printers, list) or len(printers)>50 or any(not isinstance(x,str) or len(x)>160 for x in printers):
        raise HTTPException(422, "Invalid printer list")
    with db() as c:
        c.execute("UPDATE print_agents SET printers=? WHERE id=?",
                  (json.dumps(sorted(set(printers))), agent["id"]))
    return {"printers": sorted(set(printers))}

@app.get(P + "/agent/jobs/next")
def next_job(agent=Depends(agent_user)):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        stale=c.execute("""SELECT aj.job_id,j.order_id FROM agent_jobs aj
          JOIN jobs j ON j.id=aj.job_id WHERE aj.state='Claimed' AND aj.updated<?""",(time.time()-300,)).fetchall()
        for item in stale:
            now=time.time()
            c.execute("UPDATE agent_jobs SET state='Unknown',detail=?,updated=? WHERE job_id=?",
                      ("Agent claim expired without a dispatch outcome; operator review required",now,item["job_id"]))
            c.execute("UPDATE jobs SET status='Unknown' WHERE id=?",(item["job_id"],))
            c.execute("UPDATE orders SET status='Needs operator review' WHERE id=?",(item["order_id"],))
            c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",(item["order_id"],"Needs operator review",now))
            c.execute("INSERT INTO job_events(job_id,agent_id,event,detail,created) VALUES(?,?,?,?,?)",
                      (item["job_id"],agent["id"],"claim_expired","Agent did not confirm submission; no automatic retry",now))
        row = c.execute("""SELECT j.* FROM jobs j
            LEFT JOIN agent_jobs aj ON aj.job_id=j.id
            WHERE j.status='Queued' AND aj.job_id IS NULL
            ORDER BY j.created LIMIT 1""").fetchone()
        if not row:
            return {"job": None}
        order = c.execute("SELECT * FROM orders WHERE id=?", (row["order_id"],)).fetchone()
        if not order:
            c.execute("UPDATE jobs SET status='Failed' WHERE id=?", (row["id"],))
            return {"job": None}
        config = json.loads(order["config"])
        files = []
        for fid in config.get("file_ids", []):
            f = c.execute("""SELECT f.id,f.name,f.size,p.path AS converted,d.local_filename
                FROM files f LEFT JOIN previews p ON p.file_id=f.id
                LEFT JOIN direct_transfers d ON d.file_id=f.id
                WHERE f.id=? AND f.session=?""", (fid, order["session"])).fetchone()
            if not f:
                c.execute("UPDATE jobs SET status='Needs review' WHERE id=?", (row["id"],))
                return {"job": None}
            item = dict(f)
            item["print_name"] = Path(f["converted"]).name if f["converted"] else f["name"]
            item["local_filename"] = f["local_filename"] or ""
            item.pop("converted", None)
            files.append(item)
        now = time.time()
        c.execute("INSERT INTO agent_jobs VALUES(?,?,?,?,?,?)",
                  (row["id"], agent["id"], "Claimed", "", "", now))
        c.execute("UPDATE jobs SET status='Claimed' WHERE id=?", (row["id"],))
        c.execute("INSERT INTO job_events(job_id,agent_id,event,detail,created) VALUES(?,?,?,?,?)",
                  (row["id"], agent["id"], "claimed", "Claimed by local agent", now))
    return {"job": {"id": row["id"], "order_id": row["order_id"], "files": files,
                    "copies": config.get("copies", 1), "pages": config.get("pages", 1),
                    "color": config.get("color", False), "duplex": config.get("duplex", False),
                    "paper_size": config.get("paper_size", "A4"),
                    "page_range": config.get("page_range", ""),
                    "pages_per_sheet": config.get("pages_per_sheet", 1)}}

@app.get(P + "/agent/jobs/{jid}/files/{fid}")
def agent_file(jid: str, fid: str, agent=Depends(agent_user)):
    with db() as c:
        claim = c.execute("SELECT 1 FROM agent_jobs WHERE job_id=? AND agent_id=?",
                          (jid, agent["id"])).fetchone()
        job = c.execute("SELECT order_id FROM jobs WHERE id=?", (jid,)).fetchone()
        if not claim or not job:
            raise HTTPException(404, "Job not assigned to this agent")
        order = c.execute("SELECT session,config FROM orders WHERE id=?", (job["order_id"],)).fetchone()
        cfg = json.loads(order["config"])
        if fid not in cfg.get("file_ids", []):
            raise HTTPException(403, "File is not part of this job")
        file = c.execute("""SELECT f.path,f.name,p.path AS converted FROM files f
          LEFT JOIN previews p ON p.file_id=f.id WHERE f.id=? AND f.session=?""",
          (fid, order["session"])).fetchone()
        if not file:
            raise HTTPException(410, "File unavailable or expired")
        if str(file["path"]).startswith("direct://"):
            raise HTTPException(409, "This document was transferred directly to the shop PC and is not downloadable from the server")
        path = file["converted"] or file["path"]
        if not Path(path).is_file():
            raise HTTPException(410, "File unavailable or expired")
        c.execute("INSERT INTO job_events(job_id,agent_id,event,detail,created) VALUES(?,?,?,?,?)",
                  (jid, agent["id"], "file_downloaded", fid, time.time()))
    return FileResponse(path, filename=(Path(path).name if file["converted"] else file["name"]), media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store, private"})

class AgentStatus(BaseModel):
    state: str = Field(pattern=r"^(submitted|printing|completed|unknown|failed)$")
    spooler_id: str = Field(default="", max_length=160)
    detail: str = Field(default="", max_length=500)

@app.post(P + "/agent/jobs/{jid}/status")
def agent_job_status(jid: str, body: AgentStatus, agent=Depends(agent_user)):
    allowed = {"Claimed": {"submitted", "failed", "unknown"},
               "Submitted": {"printing", "completed", "unknown", "failed"},
               "Printing": {"completed", "unknown", "failed"},
               "Unknown": set(), "Completed": set(), "Failed": set()}
    state_map = {"submitted":"Submitted", "printing":"Printing",
                 "completed":"Completed", "unknown":"Unknown", "failed":"Failed"}
    next_state = state_map[body.state]
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("""SELECT aj.state,j.order_id FROM agent_jobs aj JOIN jobs j ON j.id=aj.job_id
          WHERE aj.job_id=? AND aj.agent_id=?""", (jid, agent["id"])).fetchone()
        if not row:
            raise HTTPException(404, "Job not assigned to this agent")
        if body.state not in allowed.get(row["state"], set()):
            raise HTTPException(409, "Invalid or repeated job transition")
        now = time.time()
        c.execute("UPDATE agent_jobs SET state=?,spooler_id=?,detail=?,updated=? WHERE job_id=?",
                  (next_state, body.spooler_id, body.detail, now, jid))
        c.execute("UPDATE jobs SET status=? WHERE id=?", (next_state, jid))
        order_state = {"Submitted":"Printing", "Printing":"Printing", "Completed":"Completed",
                       "Unknown":"Needs operator review", "Failed":"Failed"}[next_state]
        c.execute("UPDATE orders SET status=? WHERE id=?", (order_state, row["order_id"]))
        c.execute("INSERT INTO history(order_id,status,created) VALUES(?,?,?)",
                  (row["order_id"], order_state, now))
        c.execute("INSERT INTO job_events(job_id,agent_id,event,detail,created) VALUES(?,?,?,?,?)",
                  (jid, agent["id"], next_state.lower(), body.detail, now))
    return {"job_status": next_state, "order_status": order_state,
            "physical_completion": "spooler-confirmed" if body.state == "completed" else "not-confirmed"}

@app.get(P + "/owner/agents/jobs", dependencies=[Depends(owner)])
def agent_job_history():
    with db() as c:
        return [dict(r) for r in c.execute("""SELECT aj.*,a.name AS agent_name,j.order_id
          FROM agent_jobs aj JOIN print_agents a ON a.id=aj.agent_id JOIN jobs j ON j.id=aj.job_id
          ORDER BY aj.updated DESC LIMIT 300""")]
