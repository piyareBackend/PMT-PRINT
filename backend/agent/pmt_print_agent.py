#!/usr/bin/env python3
"""PMT-PRINT local print agent. Never retries an uncertain physical print."""
from __future__ import annotations
import argparse, asyncio, hashlib, json, logging, os, platform, re, shutil, sqlite3, subprocess, tempfile, threading, time, zipfile
from pathlib import Path
import requests

LOG = logging.getLogger("pmt-agent")
API = "/api/v1"


def validate_direct_document(path: Path, filename: str):
    """Validate document signatures and basic structure on the shop PC."""
    ext = Path(filename).suffix.lower()
    allowed = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".doc", ".docx", ".pptx", ".xlsx", ".txt"}
    if ext not in allowed or not path.is_file() or path.stat().st_size <= 0:
        raise ValueError("Empty file or unsupported extension")
    with path.open("rb") as stream:
        head = stream.read(32)
    mime, pages = "application/octet-stream", None
    if ext == ".pdf":
        if not head.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF signature")
        from pypdf import PdfReader
        reader = PdfReader(str(path), strict=True)
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 2000:
            raise ValueError("Encrypted PDF or unsupported page count")
        mime, pages = "application/pdf", len(reader.pages)
    elif ext in {".png", ".jpg", ".jpeg", ".webp"}:
        signatures = {".png": bytes.fromhex("89504e470d0a1a0a"),
                      ".jpg": bytes.fromhex("ffd8ff"), ".jpeg": bytes.fromhex("ffd8ff")}
        valid = (len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP") if ext == ".webp" else head.startswith(signatures[ext])
        if not valid:
            raise ValueError("Image signature does not match selected extension")
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}[ext]
        pages = 1
    elif ext in {".docx", ".pptx", ".xlsx"}:
        if not zipfile.is_zipfile(path):
            raise ValueError("Office document is not a valid ZIP package")
        expected = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml", ".xlsx": "xl/workbook.xml"}[ext]
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if expected not in archive.namelist() or len(entries) > 20000:
                raise ValueError("Office package structure does not match extension")
            if sum(item.file_size for item in entries) > 200 * 1024 * 1024:
                raise ValueError("Office package expands beyond safety limit")
        mime = "application/vnd.openxmlformats-officedocument"
    elif ext == ".doc":
        if not head.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
            raise ValueError("DOC signature does not match")
        mime = "application/msword"
    else:
        with path.open("r", encoding="utf-8-sig") as stream:
            if chr(0) in stream.read(65536):
                raise ValueError("Text file contains binary data")
        mime = "text/plain"
    return {"mime": mime, "page_count": pages}

class Agent:
    def __init__(self, base, token, printer, data_dir, poll=5):
        self.base, self.token, self.printer = base.rstrip("/"), token, printer
        self.poll = max(2, poll)
        self.data = Path(data_dir).expanduser().resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.jobs_dir = self.data / 'Jobs'
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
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
            c.execute("INSERT INTO local_jobs(job_id,state) VALUES(?,'Preparing')",(jid,))
        work=Path(tempfile.mkdtemp(prefix="pmt-print-"))
        submitted_ids=[]
        started=False
        try:
            printable=[]
            for f in job["files"]:
                download_name=f.get("print_name",f["name"])
                ext=Path(download_name).suffix.lower()
                local_name=f.get("local_filename","")
                if local_name:
                    safe=Path(local_name).name
                    if safe!=local_name or not safe.startswith("JOB-"):
                        raise RuntimeError("Unsafe direct-file name in print job")
                    source=self.jobs_dir/safe
                    if not source.is_file():
                        raise RuntimeError("Direct customer file is missing from C:\\PMT-PRINT\\Jobs; request customer re-upload")
                    target=source
                else:
                    target=work/(f["id"]+ext)
                    with self.request("GET",f"/agent/jobs/{jid}/files/{f['id']}") as resp,target.open("wb") as out:
                        for chunk in resp.iter_content(1024*1024):
                            if chunk:out.write(chunk)
                if ext not in {".pdf",".txt"}:
                    exe=shutil.which("libreoffice") or shutil.which("soffice")
                    if not exe:raise RuntimeError("LibreOffice is required to convert "+ext)
                    output=work/(Path(download_name).stem+".pdf")
                    subprocess.run([exe,"-env:UserInstallation="+(work/"lo-profile").as_uri(),
                      "--headless","--convert-to","pdf","--outdir",str(work),str(target)],
                      capture_output=True,timeout=180,check=True)
                    if not output.is_file():raise RuntimeError("LibreOffice did not create a printable PDF")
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
                      capture_output=True,timeout=180,check=True)
                else:
                    cmd=["lp","-d",self.printer,"-n",str(job.get("copies",1)),
                      "-o","ColorModel="+("RGB" if job.get("color") else "Gray"),
                      "-o","media="+str(job.get("paper_size","A4"))]
                    if job.get("duplex"):cmd+=["-o","sides=two-sided-long-edge"]
                    if job.get("page_range"):cmd+=["-o","page-ranges="+str(job["page_range"])]
                    if job.get("pages_per_sheet",1)>1:cmd+=["-o","number-up="+str(job["pages_per_sheet"])]
                    result=subprocess.run(cmd+[str(target)],capture_output=True,text=True,timeout=90,check=True)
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
            self.report(jid,"submitted",joined,"Files submitted to the OS spooler; direct originals remain in the Jobs folder until retention cleanup")
            LOG.info("Order %s submitted to %s; awaiting spooler evidence or owner/staff completion confirmation",jid,self.printer)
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
            shutil.rmtree(work,ignore_errors=True)

    def uncertain(self,jid,detail):
        with self.database() as c:c.execute("UPDATE local_jobs SET state='Unknown',detail=? WHERE job_id=?",(detail[:400],jid))
        try:self.report(jid,"unknown","",detail)
        except requests.RequestException:LOG.exception("Could not report uncertain outcome for %s",jid)
        LOG.error("Job %s has an uncertain/partial outcome. Automatic reprint is forbidden.",jid)

    async def receive_direct(self, item):
        """Receive one customer file over WebRTC; payload never passes through the API host."""
        from aiortc import RTCPeerConnection, RTCConfiguration, RTCIceServer, RTCSessionDescription

        tid = item["id"]
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[
            RTCIceServer(urls=["stun:stun.cloudflare.com:3478", "stun:stun.l.google.com:19302"])
        ]))
        loop = asyncio.get_running_loop()
        channel_ready = loop.create_future()
        stored = loop.create_future()
        state = {"file": None, "part": None, "target": None, "received": 0,
                 "expected": int(item["size"]), "hasher": hashlib.sha256(), "finished": False}

        async def complete_file(channel):
            try:
                stream = state["file"]
                if stream is None or state["received"] != state["expected"]:
                    raise RuntimeError("Received byte count does not match the expected file size")
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                state["file"] = None
                os.replace(state["part"], state["target"])
                metadata = await asyncio.to_thread(validate_direct_document, state["target"], item["name"])
                result = await asyncio.to_thread(
                    self.request, "POST", f"/agent/direct-transfers/{tid}/complete",
                    json={"local_filename": state["target"].name,
                          "sha256": state["hasher"].hexdigest(), "size": state["received"],
                          **metadata})
                channel.send(json.dumps({"type":"stored","file_id":result.json()["file_id"],
                                         "name":state["target"].name,"sha256":state["hasher"].hexdigest()}))
                state["finished"] = True
                if not stored.done():
                    stored.set_result(True)
                LOG.info("Direct upload stored locally: %s (%s bytes)", state["target"].name, state["received"])
            except Exception as exc:
                LOG.exception("Direct upload %s failed during finalization", tid)
                if not stored.done():
                    stored.set_exception(exc)

        @pc.on("datachannel")
        def on_datachannel(channel):
            if not channel_ready.done():
                channel_ready.set_result(channel)

            @channel.on("message")
            def on_message(message):
                if isinstance(message, str):
                    try:
                        packet = json.loads(message)
                    except ValueError:
                        return
                    if packet.get("type") == "start":
                        if state["file"] is not None or packet.get("transferId") != tid or int(packet.get("size", -1)) != state["expected"]:
                            channel.close()
                            return
                        original = Path(item["name"]).name
                        safe = re.sub(r"[^A-Za-z0-9._() -]+", "_", original).strip(" .")[:150] or "document"
                        target = self.jobs_dir / f"JOB-{tid[:12]}__{safe}"
                        part = target.with_name(target.name + ".part")
                        if target.exists():
                            channel.close()
                            if not stored.done():
                                stored.set_exception(RuntimeError("A file with this transfer ID already exists; refusing to overwrite it"))
                            return
                        part.unlink(missing_ok=True)
                        state["target"], state["part"] = target, part
                        state["file"] = part.open("xb")
                    elif packet.get("type") == "finish":
                        asyncio.create_task(complete_file(channel))
                    return
                if state["file"] is None or state["finished"]:
                    channel.close()
                    return
                state["received"] += len(message)
                if state["received"] > state["expected"]:
                    if not stored.done():
                        stored.set_exception(RuntimeError("Upload exceeded the declared file size"))
                    channel.close()
                    return
                state["file"].write(message)
                state["hasher"].update(message)

        try:
            after = 0
            offer_set = False
            deadline = time.monotonic() + 120
            while not offer_set and time.monotonic() < deadline:
                rows = await asyncio.to_thread(
                    self.request, "GET", f"/agent/direct-transfers/{tid}/signals?after={after}")
                for row in rows.json():
                    after = max(after, int(row["id"]))
                    message = row["message"]
                    if message.get("type") == "offer":
                        await pc.setRemoteDescription(RTCSessionDescription(sdp=message["sdp"], type="offer"))
                        answer = await pc.createAnswer()
                        await pc.setLocalDescription(answer)
                        while pc.iceGatheringState != "complete":
                            await asyncio.sleep(0.1)
                        await asyncio.to_thread(
                            self.request, "POST", f"/agent/direct-transfers/{tid}/signals",
                            json={"type":"answer","sdp":pc.localDescription.sdp})
                        offer_set = True
                        break
                if not offer_set:
                    await asyncio.sleep(0.25)
            if not offer_set:
                raise TimeoutError("Customer did not establish a WebRTC connection in time")
            channel = await asyncio.wait_for(channel_ready, timeout=120)
            await asyncio.wait_for(stored, timeout=15*60)
        except Exception as exc:
            LOG.exception("Direct transfer %s failed", tid)
            if state["file"] is not None:
                try: state["file"].close()
                except OSError: pass
            if state["part"] is not None:
                state["part"].unlink(missing_ok=True)
            try:
                await asyncio.to_thread(
                    self.request, "POST", f"/agent/direct-transfers/{tid}/fail",
                    json={"reason": str(exc)[:280]})
            except Exception:
                LOG.exception("Could not report direct-transfer failure %s", tid)
        finally:
            try:
                await pc.close()
            except Exception:
                pass

    async def direct_worker_loop(self):
        """Keep direct-transfer signalling alive alongside the existing print queue."""
        while True:
            try:
                commands = await asyncio.to_thread(self.request, "GET", "/agent/direct-files/deletions")
                for command in commands.json():
                    filename = Path(command["local_filename"]).name
                    if filename != command["local_filename"] or not filename.startswith("JOB-"):
                        LOG.error("Refusing unsafe local deletion command %s", command["id"])
                        continue
                    target = self.jobs_dir / filename
                    target.unlink(missing_ok=True)
                    await asyncio.to_thread(
                        self.request, "POST",
                        f"/agent/direct-files/deletions/{command['id']}/ack")
                next_item = await asyncio.to_thread(self.request, "GET", "/agent/direct-transfers/next")
                item = next_item.json().get("transfer")
                if item:
                    await self.receive_direct(item)
            except Exception:
                LOG.exception("Direct-transfer worker loop error")
            await asyncio.sleep(0.75)

    def run(self):
        LOG.info("Agent started: backend=%s printer=%s jobs=%s",self.base,self.printer,self.jobs_dir)
        direct_thread = threading.Thread(target=lambda: asyncio.run(self.direct_worker_loop()), name="pmt-direct-transfer", daemon=True)
        direct_thread.start()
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
    p.add_argument("--config",default=str(Path("C:/PMT-PRINT/agent.json") if os.name=="nt" else Path.home()/"PMT-PRINT"/"agent.json"))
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
