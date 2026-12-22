"""Owner printer inventory is sourced from paired shop agents, not this web host."""
import json, time
from fastapi import Depends, HTTPException
from main import app, db, owner, P

@app.get(P+"/owner/printers",dependencies=[Depends(owner)])
def list_printers():
    now=time.time()
    with db() as c:
        agents=c.execute("SELECT id,name,printers,enabled,last_seen FROM print_agents ORDER BY name").fetchall()
    result=[]
    for agent in agents:
        for name in json.loads(agent["printers"]):
            result.append({"name":name,"agent_id":agent["id"],"agent_name":agent["name"],
                "status":"Online" if agent["enabled"] and now-agent["last_seen"]<90 else "Offline",
                "enabled":bool(agent["enabled"])})
    return result

@app.post(P+"/owner/jobs/{jid}/dispatch",dependencies=[Depends(owner)])
def legacy_dispatch_disabled(jid:str):
    raise HTTPException(409,"Direct server printing is disabled. Pair a shop Print Agent; it claims queued jobs securely.")
