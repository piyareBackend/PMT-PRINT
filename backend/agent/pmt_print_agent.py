#!/usr/bin/env python3
"""PMT-PRINT local print agent. Never retries an uncertain physical print."""
from __future__ import annotations
import argparse, json, logging, os, platform, shutil, sqlite3, subprocess, time
from pathlib import Path
import requests

LOG = logging.getLogger("pmt-agent")
API = "/api/v1"

class Agent:
    def __init__(self, base, token, printer, data_dir, poll=5):
        self.base, self.token, self.printer = base.rstrip("/"), token, printer
        self.poll = max(2, poll)
        self.data = Path(data_dir).expanduser().resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.http = requests.Session()
        self.http.headers.update({"Authorization": "Bearer " + token, "User-Agent": "PMT-PRINT-Agent/1.0"})
        with self.database() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS local_jobs(
              job_id TEXT PRIMARY KEY,state TEXT NOT NULL,spooler_id TEXT NOT NULL DEFAULT '',
              submitted REAL NOT NULL DEFAULT 0,detail TEXT NOT NULL DEFAULT '')""")
        logging.basicConfig(level=logging.INFO,
            handlers=[logging.StreamHandler(), logging.FileHandler(self.data / "agent.log", encoding="utf-8")],
            format="%(asctime)s %(levelname)s %(message)s")

    def database(self):
        c=sqlite3.connect(self.data/"agent.sqlite3", timeout=20)
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def request(self, method, path, **kwargs):
        response=self.http.request(method,self.base+API+path,timeout=30,**kwargs)
        response.raise_for_status()
        return response

    def report(self,jid,state,spooler="",detail=""):
        self.request("POST",f"/agent/jobs/{jid}/status",
            json={"state":state,"spooler_id":spooler[:160],"detail":detail[:500]})

    def monitor(self):
        with self.database() as c:
            rows=c.execute("SELECT * FROM local_jobs WHERE state IN ('Submitted','Printing')").fetchall()
        if os.name=="nt":
            return
        for row in rows:
            ids=[x for x in row["spooler_id"].split("|") if x]
            if not ids: continue
            try:
                active=subprocess.run(["lpstat","-W","not-completed","-o",self.printer],capture_output=True,text=True,timeout=8).stdout
                done=subprocess.run(["lpstat","-W","completed","-o",self.printer],capture_output=True,text=True,timeout=8).stdout
                if all(x in done for x in ids):
                    self.report(row["job_id"],"completed",row["spooler_id"],"CUPS lists all submitted print requests as completed")
                    with self.database() as c:c.execute("UPDATE local_jobs SET state='Completed' WHERE job_id=?",(row["job_id"],))
                elif any(x in active for x in ids):
                    if row["state"]!="Printing":
                        self.report(row["job_id"],"printing",row["spooler_id"],"CUPS reports request active")
                        with self.database() as c:c.execute("UPDATE local_jobs SET state='Printing' WHERE job_id=?",(row["job_id"],))
                elif time.time()-row["submitted"]>180:
                    self.report(row["job_id"],"unknown",row["spooler_id"],"CUPS no longer lists all requests as active or completed; operator review required")
                    with self.database() as c:c.execute("UPDATE local_jobs SET state='Unknown' WHERE job_id=?",(row["job_id"],))
            except (OSError,subprocess.SubprocessError,requests.RequestException):
                LOG.exception("Cannot reconcile spooler state for %s",row["job_id"])

    def dispatch(self,job):
        jid=job["id"]
        with self.database() as c:
            if c.execute("SELECT 1 FROM local_jobs WHERE job_id=?",(jid,)).fetchone():
                LOG.error("Duplicate delivery %s refused by persistent local ledger",jid)
                return
            c.execute("INSERT INTO local_jobs(job_id,state) VALUES(?,'Downloading')",(jid,))
        work=self.data/"jobs"/jid
        work.mkdir(parents=True,exist_ok=True)
        submitted_ids=[]
        started=False
        try:
            printable=[]
            for f in job["files"]:
                download_name=f.get("print_name",f["name"])
                ext=Path(download_name).suffix.lower()
                target=work/(f["id"]+ext)
                with self.request("GET",f"/agent/jobs/{jid}/files/{f['id']}") as resp,target.open("wb") as out:
                    for chunk in resp.iter_content(1024*1024):
                        if chunk:out.write(chunk)
                if ext not in {".pdf",".txt"}:
                    exe=shutil.which("libreoffice") or shutil.which("soffice")
                    if not exe:raise RuntimeError("LibreOffice is required to convert "+ext)
                    output=work/(target.stem+".pdf")
                    subprocess.run([exe,"-env:UserInstallation="+(work/"lo-profile").as_uri(),
                      "--headless","--convert-to","pdf","--outdir",str(work),str(target)],
                      capture_output=True,timeout=90,check=True)
                    if not output.is_file():raise RuntimeError("Conversion did not create a PDF")
                    target=output
                printable.append(target)
            if not printable:raise RuntimeError("No printable files in order")
            for target in printable:
                if os.name=="nt":
                    exe=shutil.which("SumatraPDF")
                    if not exe:raise RuntimeError("SumatraPDF is required on Windows for PDF dispatch")
                    if job.get("pages_per_sheet",1)!=1:
                        raise RuntimeError("This Windows adapter cannot safely guarantee N-up layout; use one page per sheet")
                    if job.get("page_range"):
                        raise RuntimeError("Page-range dispatch is not enabled in this Windows adapter; set All pages")
                    opts=f"fit,{job.get('copies',1)}x,"+("duplexlong," if job.get("duplex") else "")+("color" if job.get("color") else "monochrome")
                    subprocess.run([exe,"-print-to",self.printer,"-print-settings",opts,"-silent",str(target)],
                      capture_output=True,timeout=120,check=True)
                else:
                    cmd=["lp","-d",self.printer,"-n",str(job.get("copies",1)),
                      "-o","ColorModel="+("RGB" if job.get("color") else "Gray"),
                      "-o","media="+str(job.get("paper_size","A4"))]
                    if job.get("duplex"):cmd+=["-o","sides=two-sided-long-edge"]
                    if job.get("page_range"):cmd+=["-o","page-ranges="+str(job["page_range"])]
                    if job.get("pages_per_sheet",1)>1:cmd+=["-o","number-up="+str(job["pages_per_sheet"])]
                    result=subprocess.run(cmd+[str(target)],capture_output=True,text=True,timeout=60,check=True)
                    value=result.stdout.strip()
                    spooler=value.split(" is ")[-1].split(" ")[0] if " is " in value else ""
                    if spooler:submitted_ids.append(spooler)
                started=True
                with self.database() as c:
                    c.execute("UPDATE local_jobs SET state='Dispatching',spooler_id=? WHERE job_id=?",
                              ("|".join(submitted_ids),jid))
            now=time.time()
            joined="|".join(submitted_ids)
            with self.database() as c:
                c.execute("UPDATE local_jobs SET state='Submitted',spooler_id=?,submitted=? WHERE job_id=?",(joined,now,jid))
            self.report(jid,"submitted",joined,"All files submitted to the OS spooler; this does not by itself prove physical completion")
            LOG.info("Order %s submitted to %s; awaiting spooler evidence or operator confirmation",jid,self.printer)
        except subprocess.TimeoutExpired as exc:
            self.uncertain(jid,str(exc))
        except requests.RequestException as exc:
            self.uncertain(jid,"Network error during dispatch/report: "+str(exc))
        except Exception as exc:
            if submitted_ids or started:
                self.uncertain(jid,"Partial submission; inspect output before any reprint: "+str(exc))
            else:
                with self.database() as c:c.execute("UPDATE local_jobs SET state='Failed',detail=? WHERE job_id=?",(str(exc)[:400],jid))
                try:self.report(jid,"failed","",str(exc))
                except requests.RequestException:LOG.exception("Could not report failed job")
                LOG.exception("Job %s failed before any print request was submitted",jid)
        finally:
            # Keep customer documents only for the duration of this dispatch attempt.
            shutil.rmtree(work,ignore_errors=True)

    def uncertain(self,jid,detail):
        with self.database() as c:c.execute("UPDATE local_jobs SET state='Unknown',detail=? WHERE job_id=?",(detail[:400],jid))
        try:self.report(jid,"unknown","",detail)
        except requests.RequestException:LOG.exception("Could not report uncertain outcome for %s",jid)
        LOG.error("Job %s has an uncertain/partial outcome. Automatic reprint is forbidden.",jid)

    def run(self):
        LOG.info("Agent started: backend=%s printer=%s",self.base,self.printer)
        try:
            self.request("PUT","/agent/printers",json={"printers":discover()})
        except requests.RequestException:
            LOG.exception("Could not publish printer discovery")
        while True:
            try:
                self.monitor()
                job=self.request("GET","/agent/jobs/next").json().get("job")
                if job:self.dispatch(job)
            except requests.RequestException as exc:LOG.warning("Backend unavailable; retrying connection in %ss: %s",self.poll,exc)
            except Exception:LOG.exception("Agent loop error")
            time.sleep(self.poll)

def discover():
    command=(["powershell","-NoProfile","-NonInteractive","-Command","Get-Printer | Select-Object -ExpandProperty Name"]
      if os.name=="nt" else ["lpstat","-e"])
    try:
        r=subprocess.run(command,capture_output=True,text=True,timeout=10,check=True)
        return [x.strip() for x in r.stdout.splitlines() if x.strip()]
    except Exception:return []

def main():
    p=argparse.ArgumentParser(description="PMT-PRINT local shop print agent")
    p.add_argument("--config",default=str(Path.home()/".pmt-print"/"agent.json"))
    p.add_argument("--backend-url");p.add_argument("--pair-code");p.add_argument("--name",default=platform.node() or "PMT shop PC")
    p.add_argument("--printer");p.add_argument("--data-dir",default=str(Path("C:/PMT-PRINT") if os.name=="nt" else Path.home()/"PMT-PRINT"))
    p.add_argument("--list-printers",action="store_true")
    a=p.parse_args()
    if a.list_printers:
        print("\n".join(discover()) or "No printer queues discovered through the operating system");return
    path=Path(a.config).expanduser();path.parent.mkdir(parents=True,exist_ok=True)
    if a.pair_code:
        if not a.backend_url:p.error("--backend-url is required for pairing")
        found=discover()
        r=requests.post(a.backend_url.rstrip("/") + API + "/agent/register",
          headers={"Authorization":"Bearer "+a.pair_code},
          json={"name":a.name,"platform":platform.system(),"printers":found},timeout=30)
        r.raise_for_status();data=r.json()
        config={"backend_url":a.backend_url.rstrip("/"),"agent_id":data["agent_id"],"token":data["token"],
          "printer":a.printer or (found[0] if found else "")}
        path.write_text(json.dumps(config,indent=2),encoding="utf-8")
        try:os.chmod(path,0o600)
        except OSError:pass
        print("Agent paired. Config saved:",path)
    if not path.is_file():p.error("No config found; pair with --backend-url and --pair-code first")
    config=json.loads(path.read_text(encoding="utf-8"));printer=a.printer or config.get("printer")
    if not printer:p.error("No printer selected. Run --list-printers, then pass --printer.")
    Agent(config["backend_url"],config["token"],printer,a.data_dir).run()

if __name__=="__main__":main()
