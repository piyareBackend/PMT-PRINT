# PMT-PRINT — Local-first QR Print Kiosk

PMT-PRINT is the Piyare Mobile Telecom QR print kiosk. The Windows shop app runs the FastAPI API, SQLite database, Cloudflare Quick Tunnel and local print agent on the shop PC. Customer documents are transferred over WebRTC DataChannel directly to that PC; the web/API host receives signalling and order metadata, not the document bytes.

> **Development release:** the app and workflows are implemented in this branch but have not been tested against the shop's physical printer, live mobile networks, or a production Cloudflare account. Do not take customer payments until the acceptance checklist in `backend/DEPLOYMENT.md` is complete.

## Main system

- Customer: scan current QR → choose a file (up to 500 MiB) → transfer directly to shop PC → configure copies/pages/colour/paper → submit order.
- Owner: mobile-friendly private dashboard → live order refresh → approve/reject → confirm payment → queue printing → confirm physical completion.
- Print agent: paired locally by the desktop app → receives WebRTC files → stores originals only in `C:\\PMT-PRINT\\Jobs` → prints using the installed Windows printer driver.
- Storage: SQLite metadata, orders and payments at `C:\\PMT-PRINT\\pmt.sqlite3`; originals stay under `C:\\PMT-PRINT\\Jobs`. The database, agent ledger/config, backups and QR share the same `C:\\PMT-PRINT` parent folder. No customer document is uploaded to Cloudflare, Google Drive or a cloud object store by the direct-transfer flow.
- Cleanup: owner deletion and retention expiry enqueue a local deletion command. The file is physically removed when the PC agent is online and acknowledges that command.

## Zero-hosting-cost operating mode

The Windows desktop app starts the FastAPI API locally and opens a Cloudflare Quick Tunnel for HTTPS customer and owner access. Quick Tunnels do not require a custom domain or payment card. The actual file content travels peer-to-peer using WebRTC; the tunnel carries pages, API requests and connection signalling only.

**Trade-offs:** the PC and internet must remain on while accepting orders. A Quick Tunnel URL is temporary and can change after restart, so use the QR displayed by the app and regenerate/reprint it after a restart. STUN-assisted direct WebRTC does not connect through every restrictive NAT/firewall; this build does not relay file bytes through the cloud when direct connectivity fails. Ask the customer to retry on another network or the shop Wi-Fi.

## Google Sheets business records

See [google-sheets/README.md](google-sheets/README.md). The optional Apps Script mirror splits Orders, Customers, Files metadata, Payments, Udhar, Refunds, Expenses and Order History into separate tabs. Only business records and metadata are sent; the original customer documents remain in the local Jobs folder. Setup uses a Google account and Apps Script; no paid database or credit card is required. Sync runs every five minutes when configured and can also be triggered by the owner.

## Windows setup

1. After the PR is merged to `main`, download the **PMT-PRINT Windows Desktop** executable from the repository Releases page. The Windows build is published as a release asset so it does not depend on the exhausted Actions artifact quota.
2. Install the printer driver and SumatraPDF on the shop PC. Install LibreOffice if Office documents must be converted.
3. Run `PMT-Print-Agent.exe`.
4. Enter the owner password, choose the installed printer and select **Start shop system**.
5. Scan the QR displayed in the desktop app. Save/print `C:\\PMT-PRINT\\shop-qr.png` for customers.
6. Open the owner dashboard from the app or on your phone at the displayed public URL.

The shop app creates its local database and pairs the print agent automatically. The local API listens on loopback only; Cloudflare Tunnel provides the public HTTPS entry point. The Quick Tunnel URL changes when restarted.

## Development run

Python 3.11+:

```powershell
cd backend
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements-dev.txt
pip install -r agent/requirements.txt
$env:PMT_DATA="$PWD\\private-data"
$env:PMT_OWNER_PASSWORD="replace-with-a-long-random-password"
$env:PMT_ALLOW_SERVER_UPLOADS="0"
python -m uvicorn service:app --host 127.0.0.1 --port 8000
```

This development command runs only the API. For direct customer transfers, start a paired agent with the desktop setup app and configure a public HTTPS tunnel/reverse proxy. Do not expose Uvicorn directly to the internet.

## Important limitations

- **500 MiB is the configured per-file maximum**, not a speed guarantee. Transfer speed depends on both endpoints' internet uplink/downlink and the route between them.
- Direct transfer requires the shop PC/agent to be online before the customer scans the QR. There is no cloud inbox for PC-offline uploads.
- No TURN relay or cloud file-storage fallback is enabled. Some mobile carriers, CGNAT or firewalls may block direct peer connectivity.
- The current direct transfer is not resumable after a lost peer connection; the customer must retry the upload.
- The owner can approve from a phone using order/file metadata and optional customer contact details. A remote file preview is intentionally unavailable because the file is not stored in the cloud. The original customer browser can preview its own selected file while the page remains open.
- Windows printing uses the installed queue and SumatraPDF. The agent refuses some unsupported Windows layouts (N-up/page ranges) rather than silently printing incorrect output. Physical print completion still needs owner/staff confirmation.
- Cloudflare Quick Tunnel is a convenience zero-cost access path, not a production SLA. A permanent stable QR requires a named tunnel and a domain.
- UPI/cash/udhar confirmation is manual. No payment gateway or automatic bank verification is included.

## Existing APIs and tests

The old server-side chunk-upload API remains available only when `PMT_ALLOW_SERVER_UPLOADS=1` is deliberately set for legacy compatibility. It is disabled by default in the desktop kiosk mode. New UI uploads use `/api/v1/direct-transfers`.

Run backend tests:

```bash
pip install -r backend/requirements-dev.txt
python -m compileall -q backend
node --check backend/web/ui.js
python -m unittest discover -s backend -p 'test_*.py'
```

See `backend/DEPLOYMENT.md` and `backend/agent/README.md` before real-world use.
