# PMT-PRINT Windows Shop Desktop

The Windows desktop executable is the shop host and print agent manager. After the PR is merged to `main`, download it from the repository Releases page (PMT-PRINT Windows Desktop prerelease). It starts the local FastAPI service, creates a Cloudflare Quick Tunnel HTTPS URL, pairs the agent to the local database, displays the customer QR, and runs the print worker.

## One-window setup

1. Install the printer driver and SumatraPDF. Install LibreOffice if Office documents or images need conversion.
2. Run `PMT-Print-Agent.exe`.
3. Enter the shop owner password, select an installed printer and click **Start shop system**.
4. Wait for the temporary public HTTPS URL and QR code.
5. Save/print `C:\\PMT-PRINT\\shop-qr.png`. Scan it from mobile data to test customer access.
6. Open the owner dashboard on your phone at `<public-url>/owner`.

The app creates:
- `C:\\PMT-PRINT\\pmt.sqlite3` — orders, settings, payments and metadata.
- `C:\\PMT-PRINT\\Jobs\\` — all direct customer originals, each named `JOB-<transfer-id>__<filename>`.
- `C:\\PMT-PRINT\\agent.json` — the private paired-agent token and selected printer.
- `C:\\PMT-PRINT\\agent.sqlite3` — persistent print dispatch ledger.
- `C:\\PMT-PRINT\\agent.log` — diagnostics.
- `C:\\PMT-PRINT\\shop-qr.png` — current customer QR.

## Network and file transfer

- Customer file size: up to 500 MiB per file.
- WebRTC DataChannel carries the document directly between the customer browser and shop PC.
- Cloudflare Quick Tunnel carries only HTTPS pages/API requests and WebRTC signalling, not the file bytes.
- The shop PC and agent must be online before new orders can upload.
- Direct peer connectivity is not guaranteed on every carrier/NAT/firewall. No cloud file-storage fallback or TURN relay is included; failed connections must be retried on another network or shop Wi-Fi.
- A dropped WebRTC transfer restarts from the beginning. The browser displays transfer progress and does not mark the file received until the PC validates it and confirms its stored file ID/hash.

The Quick Tunnel URL can change on restart. Reprint the newly displayed QR. A stable QR requires a custom domain and a named tunnel.

## Manual developer mode

Python 3.11+ and the backend dependencies are required:

```powershell
cd backend
pip install -r requirements-dev.txt
pip install -r agent/requirements.txt
python -m agent.desktop_setup
```

For direct development use, the API and agent must share the same local SQLite database. The UI customer upload path uses direct transfer; legacy HTTP file uploads are disabled by default in the desktop host.

## Printer behavior

The agent uses installed Windows Print Spooler queues and SumatraPDF. USB, Wi-Fi, Ethernet or Bluetooth printers work when Windows exposes a queue with a valid driver. Office documents are converted locally using LibreOffice in a temporary directory.

Some advanced Windows settings (N-up and arbitrary page range) are explicitly rejected until they can be reliably mapped to SumatraPDF options. The app never claims a Windows spooler submission proves the paper physically printed. Confirm physical completion after inspecting the printer output.

## Local file lifecycle

- Direct originals are written to a `.part` file inside `Jobs` and renamed only after byte count, document structure and SHA-256 checks.
- Printing uses the file in the Jobs folder; conversion scratch files go to an OS temporary directory and are removed after the print attempt.
- Files are removed only on the configured retention schedule or by an owner delete request.
- Owner deletion and expiry are queued in the API. If the PC is offline, the file remains on disk until the agent returns and acknowledges deletion.
- The SQLite agent ledger remains after document deletion to prevent duplicate dispatch.
