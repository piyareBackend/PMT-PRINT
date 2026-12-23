"""One-window PMT-PRINT shop host and local print agent launcher."""
import json
import os
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import ttk, messagebox

from PIL import ImageTk
import qrcode

from pmt_print_agent import Agent
from shop_host import LocalShopHost, discover_printers, DATA, CONFIG


def worker():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    Agent(cfg["backend_url"], cfg["token"], cfg["printer"], DATA).run()


def gui():
    root = tk.Tk()
    root.title("PMT-PRINT · Shop Control")
    root.geometry("650x650")
    root.minsize(590, 590)
    runtime = LocalShopHost()
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text="PMT-PRINT", font=("Segoe UI", 22, "bold")).pack(anchor="w")
    ttk.Label(frame, text="Local-first QR printing · No cloud file storage",
              font=("Segoe UI", 10)).pack(anchor="w", pady=(0, 14))

    owner_password = tk.StringVar()
    printer = tk.StringVar()
    status = tk.StringVar(value="Stopped · QR is inactive")
    public_url = tk.StringVar(value="Start the shop system to create a temporary HTTPS URL.")
    ttk.Label(frame, text="Owner password").pack(anchor="w")
    ttk.Entry(frame, textvariable=owner_password, show="*").pack(fill="x", pady=(3, 10))

    ttk.Label(frame, text="Shop printer").pack(anchor="w")
    printers = discover_printers()
    combo = ttk.Combobox(frame, textvariable=printer, values=printers, state="readonly")
    combo.pack(fill="x", pady=(3, 6))
    if printers:
        printer.set(printers[0])

    actions = ttk.Frame(frame)
    actions.pack(fill="x", pady=8)
    start_button = ttk.Button(actions, text="Start shop system")
    stop_button = ttk.Button(actions, text="Stop", state="disabled")
    refresh_button = ttk.Button(actions, text="Refresh printers",
                                command=lambda: combo.configure(values=discover_printers()))
    start_button.pack(side="left", padx=(0, 6))
    stop_button.pack(side="left", padx=6)
    refresh_button.pack(side="left", padx=6)

    ttk.Separator(frame).pack(fill="x", pady=10)
    ttk.Label(frame, text="System status", font=("Segoe UI", 10, "bold")).pack(anchor="w")
    ttk.Label(frame, textvariable=status, wraplength=580).pack(anchor="w", pady=(2, 8))
    ttk.Label(frame, text="Public shop URL", font=("Segoe UI", 10, "bold")).pack(anchor="w")
    ttk.Label(frame, textvariable=public_url, wraplength=580).pack(anchor="w", pady=(2, 8))

    qr_label = ttk.Label(frame)
    qr_label.pack(pady=8)
    qr_label.image = None

    def show_qr(url):
        DATA.mkdir(parents=True, exist_ok=True)
        image = qrcode.make(url)
        image.save(DATA / "shop-qr.png")
        preview = image.resize((220, 220))
        photo = ImageTk.PhotoImage(preview)
        qr_label.configure(image=photo)
        qr_label.image = photo

    def started(url):
        status.set("Online · Customer QR and owner dashboard are available.")
        public_url.set(url)
        show_qr(url)
        start_button.configure(state="disabled")
        stop_button.configure(state="normal")

    def failed(message):
        status.set("Start failed · " + message)
        start_button.configure(state="normal")
        stop_button.configure(state="disabled")
        messagebox.showerror("PMT-PRINT", message)

    def start():
        password = owner_password.get()
        selected = printer.get()
        if not password:
            messagebox.showerror("PMT-PRINT", "Enter the owner password.")
            return
        if not selected:
            messagebox.showerror("PMT-PRINT", "Connect a printer and select its queue.")
            return
        start_button.configure(state="disabled")
        status.set("Starting local database/API, HTTPS tunnel and print agent…")

        def run():
            try:
                url = runtime.start(password, selected)
                root.after(0, lambda: started(url))
            except Exception as exc:
                runtime.stop()
                root.after(0, lambda message=str(exc): failed(message))

        threading.Thread(target=run, name="pmt-start", daemon=True).start()

    def stop():
        status.set("Stopping tunnel, agent and local API…")
        stop_button.configure(state="disabled")

        def run():
            runtime.stop()
            def done():
                status.set("Stopped · QR is inactive")
                public_url.set("Start the shop system to create a new temporary HTTPS URL.")
                qr_label.configure(image="")
                qr_label.image = None
                start_button.configure(state="normal")
            root.after(0, done)

        threading.Thread(target=run, name="pmt-stop", daemon=True).start()

    def open_owner():
        if runtime.public_url:
            webbrowser.open(runtime.public_url + "/owner")

    def open_customer():
        if runtime.public_url:
            webbrowser.open(runtime.public_url + "/")

    links = ttk.Frame(frame)
    links.pack(fill="x", pady=4)
    ttk.Button(links, text="Open owner dashboard", command=open_owner).pack(side="left", padx=(0, 6))
    ttk.Button(links, text="Open customer portal", command=open_customer).pack(side="left", padx=6)
    ttk.Button(links, text="Open QR folder", command=lambda: os.startfile(DATA)).pack(side="left", padx=6)

    ttk.Label(frame,
        text="Files are received directly by this PC and saved only in C:\\PMT-PRINT\\Jobs. "
             "Keep this software and the PC online while accepting orders. The free Quick Tunnel "
             "URL changes after a restart, so use the newly displayed QR each time. "
             "Networks that block direct WebRTC may not connect without a TURN relay.",
        wraplength=580, justify="left").pack(anchor="w", pady=(12, 0))

    start_button.configure(command=start)
    stop_button.configure(command=stop)

    def close():
        if runtime.server is not None:
            if not messagebox.askyesno("Stop PMT-PRINT",
                "Stop the shop system? The public QR will stop working and in-flight jobs must be checked."):
                return
            runtime.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    root.mainloop()


if __name__ == "__main__":
    if "--worker" in sys.argv:
        worker()
    else:
        gui()
