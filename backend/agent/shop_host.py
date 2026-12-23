"""Run the PMT-PRINT API, Cloudflare Quick Tunnel and local agent on one shop PC.

The tunnel carries HTTPS pages/API signalling only. WebRTC DataChannel carries file bytes
directly from the customer device to the shop PC and stores them under PMT-PRINT/Jobs.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

API = "/api/v1"
LOCAL_URL = "http://127.0.0.1:8000"
DATA = Path("C:/PMT-PRINT") if os.name == "nt" else Path.home() / "PMT-PRINT"
CONFIG = DATA / "agent.json"


def cloudflared_binary() -> str:
    bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "cloudflared.exe"
    if os.name == "nt" and bundled.is_file():
        return str(bundled)
    found = shutil.which("cloudflared")
    if found:
        return found
    raise RuntimeError("cloudflared.exe is missing. Reinstall PMT-PRINT or add cloudflared to PATH.")


class LocalShopHost:
    def __init__(self):
        self.server = None
        self.server_thread = None
        self.tunnel = None
        self.agent = None
        self.public_url = ""
        self.log_lines: list[str] = []

    def _wait_for_api(self):
        for _ in range(80):
            try:
                response = requests.get(LOCAL_URL + "/healthz", timeout=2)
                if response.ok:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.25)
        raise RuntimeError("Local PMT-PRINT API did not start on port 8000.")

    def _start_api(self, owner_password: str):
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "Jobs").mkdir(exist_ok=True)
        os.environ["PMT_DATA"] = str(DATA / "database")
        os.environ["PMT_ALLOW_SERVER_UPLOADS"] = "0"
        os.environ["PMT_OWNER_PASSWORD"] = owner_password
        os.environ["PMT_PUBLIC_URL"] = ""
        os.environ["PMT_LAN_URL"] = ""
        backend_root = (Path(sys._MEIPASS) if getattr(sys, "frozen", False)
                        else Path(__file__).resolve().parents[1])
        sys.path.insert(0, str(backend_root))
        os.chdir(backend_root)
        import uvicorn
        from service import app

        config = uvicorn.Config(app, host="127.0.0.1", port=8000,
                                log_level="warning", access_log=False)
        self.server = uvicorn.Server(config)
        self.server_thread = threading.Thread(target=self.server.run,
                                              name="pmt-api", daemon=True)
        self.server_thread.start()
        self._wait_for_api()

    def _start_tunnel(self):
        binary = cloudflared_binary()
        self.tunnel = subprocess.Popen(
            [binary, "tunnel", "--url", LOCAL_URL, "--no-autoupdate"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        )
        found: queue.Queue[str] = queue.Queue()

        def read_output():
            if self.tunnel is None or self.tunnel.stdout is None:
                return
            for line in self.tunnel.stdout:
                line = line.rstrip()
                self.log_lines.append(line)
                self.log_lines = self.log_lines[-30:]
                match = re.search(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", line)
                if match:
                    found.put(match.group(0))

        threading.Thread(target=read_output, name="pmt-tunnel-log", daemon=True).start()
        try:
            self.public_url = found.get(timeout=75)
        except queue.Empty:
            detail = "\n".join(self.log_lines[-8:])
            self.stop()
            raise RuntimeError("Cloudflare Quick Tunnel did not provide a public URL. " + detail)
        os.environ["PMT_PUBLIC_URL"] = self.public_url

    def _pair_agent(self, owner_password: str, printer: str):
        login = requests.post(LOCAL_URL + API + "/owner/login",
                              json={"password": owner_password}, timeout=15)
        login.raise_for_status()
        owner_headers = {"Authorization": "Bearer " + login.json()["token"]}
        if CONFIG.is_file():
            try:
                existing = json.loads(CONFIG.read_text(encoding="utf-8"))
                if existing.get("backend_url") == LOCAL_URL:
                    check = requests.get(LOCAL_URL + API + "/agent/me",
                        headers={"Authorization": "Bearer " + existing["token"]}, timeout=10)
                    if check.ok:
                        existing["printer"] = printer
                        CONFIG.write_text(json.dumps(existing, indent=2), encoding="utf-8")
                        return
            except (OSError, ValueError, KeyError, requests.RequestException):
                pass

        agents = requests.get(LOCAL_URL + API + "/owner/agents",
                              headers=owner_headers, timeout=15)
        agents.raise_for_status()
        for agent in agents.json():
            if agent.get("enabled"):
                requests.post(LOCAL_URL + API + f"/owner/agents/{agent['id']}/disable",
                              headers=owner_headers, timeout=15).raise_for_status()

        pairing = requests.post(LOCAL_URL + API + "/owner/agents/pairing",
                                headers=owner_headers, timeout=15)
        pairing.raise_for_status()
        code = pairing.json()["pairing_code"]
        printers = discover_printers()
        registered = requests.post(LOCAL_URL + API + "/agent/register",
            headers={"Authorization": "Bearer " + code},
            json={"name": os.environ.get("COMPUTERNAME", "PMT Shop PC"),
                  "platform": "Windows" if os.name == "nt" else sys.platform,
                  "printers": printers}, timeout=20)
        registered.raise_for_status()
        data = registered.json()
        DATA.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps({
            "backend_url": LOCAL_URL,
            "agent_id": data["agent_id"],
            "token": data["token"],
            "printer": printer
        }, indent=2), encoding="utf-8")
        try:
            os.chmod(CONFIG, 0o600)
        except OSError:
            pass

    def start(self, owner_password: str, printer: str) -> str:
        if not owner_password:
            raise ValueError("Enter the owner password.")
        if not printer:
            raise ValueError("Select an installed printer.")
        self._start_api(owner_password)
        self._start_tunnel()
        self._pair_agent(owner_password, printer)
        script = Path(__file__).with_name("desktop_setup.py")
        command = ([sys.executable, "--worker"] if getattr(sys, "frozen", False)
                   else [sys.executable, str(script), "--worker"])
        self.agent = subprocess.Popen(command, cwd=str(script.parent),
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
        return self.public_url

    def stop(self):
        for process in (self.agent, self.tunnel):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
        self.agent = None
        self.tunnel = None
        if self.server is not None:
            self.server.should_exit = True
            if self.server_thread is not None:
                self.server_thread.join(timeout=8)
        self.server = None
        self.server_thread = None
        self.public_url = ""


def discover_printers():
    command = (["powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Get-Printer | Select-Object -ExpandProperty Name"]
               if os.name == "nt" else ["lpstat", "-e"])
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=12, check=True)
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    except Exception:
        return []
