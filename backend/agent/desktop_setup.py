"""Windows desktop setup for the PMT print agent (no terminal required)."""
import json
import os
import platform
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox
import requests
from pmt_print_agent import Agent, discover, API

DATA = Path("C:/PMT-PRINT") if os.name == "nt" else Path.home() / "PMT-PRINT"
CONFIG = DATA / "agent.json"

def worker():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    Agent(cfg["backend_url"], cfg["token"], cfg["printer"], DATA).run()

def gui():
    root = tk.Tk()
    root.title("PMT Print Agent")
    root.geometry("560x440")
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="PMT Print Agent", font=("Segoe UI", 18, "bold")).pack(anchor="w")
    ttk.Label(frame, text="Connect this shop computer to your kiosk.").pack(anchor="w", pady=(0, 12))
    url = tk.StringVar()
    code = tk.StringVar()
    printer = tk.StringVar()
    status = tk.StringVar(value="Not running")
    proc = None
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        url.set(cfg.get("backend_url", ""))
        printer.set(cfg.get("printer", ""))
    except (OSError, ValueError):
        pass
    for label, var in [("Backend URL (HTTPS)", url), ("One-time pairing code", code)]:
        ttk.Label(frame, text=label).pack(anchor="w")
        ttk.Entry(frame, textvariable=var, show="*" if var is code else "").pack(fill="x", pady=(0, 8))
    ttk.Label(frame, text="Installed printer queue").pack(anchor="w")
    queues = discover()
    combo = ttk.Combobox(frame, textvariable=printer, values=queues, state="readonly")
    combo.pack(fill="x")
    if not printer.get() and queues: printer.set(queues[0])
    def refresh():
        found = discover()
        combo.configure(values=found)
        if found and printer.get() not in found: printer.set(found[0])
    ttk.Button(frame, text="Refresh printers", command=refresh).pack(anchor="w", pady=5)
    def pair():
        base = url.get().strip().rstrip("/")
        if not base.startswith("https://") or not code.get().strip() or printer.get() not in combo["values"]:
            messagebox.showerror("Setup", "Enter an HTTPS backend URL, pairing code and installed printer.")
            return
        try:
            r = requests.post(base + API + "/agent/register",
                headers={"Authorization": "Bearer " + code.get().strip()},
                json={"name": platform.node() or "Shop PC", "platform": platform.system(), "printers": list(combo["values"])}, timeout=30)
            r.raise_for_status()
            data = r.json()
            DATA.mkdir(parents=True, exist_ok=True)
            CONFIG.write_text(json.dumps({"backend_url":base, "agent_id":data["agent_id"], "token":data["token"], "printer":printer.get()}, indent=2), encoding="utf-8")
            code.set("")
            status.set("Paired. Ready to start.")
        except Exception as exc:
            messagebox.showerror("Pairing failed", str(exc))
    def start():
        nonlocal proc
        if proc and proc.poll() is None: return
        if not CONFIG.exists():
            messagebox.showerror("Setup", "Pair this computer first.")
            return
        try:
            cmd = [sys.executable, "--worker"] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).resolve()), "--worker"]
            proc = subprocess.Popen(cmd)
            status.set("Agent running")
        except OSError as exc: messagebox.showerror("Start failed", str(exc))
    def stop():
        nonlocal proc
        if proc and proc.poll() is None: proc.terminate()
        proc = None
        status.set("Stopped. Inspect any in-flight print before restarting.")
    def check():
        nonlocal proc
        if proc and proc.poll() is not None:
            proc = None
            status.set("Agent stopped; check agent.log in the PMT data folder.")
        root.after(2000, check)
    row = ttk.Frame(frame)
    row.pack(fill="x", pady=10)
    for label, fn in [("Pair", pair), ("Start", start), ("Stop", stop)]:
        ttk.Button(row, text=label, command=fn).pack(side="left", padx=4)
    ttk.Label(frame, textvariable=status, wraplength=490).pack(anchor="w")
    auto_start = tk.BooleanVar(value=False)
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\\Microsoft\\Windows\\CurrentVersion\\Run") as key:
                winreg.QueryValueEx(key, "PMT-Print-Agent")
                auto_start.set(True)
        except (OSError, ImportError):
            pass

        def save_auto_start():
            import winreg
            key_path = r"Software\\Microsoft\\Windows\\CurrentVersion\\Run"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                if auto_start.get():
                    winreg.SetValueEx(key, "PMT-Print-Agent", 0, winreg.REG_SZ, f'"{sys.executable}" --worker')
                else:
                    try:
                        winreg.DeleteValue(key, "PMT-Print-Agent")
                    except FileNotFoundError:
                        pass
            messagebox.showinfo("Startup", "Automatic startup setting saved.")

        ttk.Checkbutton(frame, text="Start automatically when I sign in", variable=auto_start).pack(anchor="w", pady=6)
        ttk.Button(frame, text="Save startup setting", command=save_auto_start).pack(anchor="w")
    ttk.Label(frame, text="Customer documents are kept in the single C:\\PMT-PRINT\\Jobs folder. Windows needs SumatraPDF and an installed printer driver.", wraplength=490).pack(anchor="w", pady=8)
    def close():
        if proc and proc.poll() is None:
            if not messagebox.askyesno("Exit", "Stop the agent? Inspect any in-flight print before restarting."): return
            stop()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", close)
    check()
    root.mainloop()

if __name__ == "__main__":
    if "--worker" in sys.argv: worker()
    else: gui()
