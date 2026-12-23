# PMT-PRINT deployment and operations

## Target operating model

The zero-cloud-file-storage deployment runs **one FastAPI process, one local SQLite database and one print agent on the shop PC**. The public HTTPS entry point is a Cloudflare Quick Tunnel. Customer file bytes do not pass through the tunnel: the customer browser and shop agent establish a WebRTC DataChannel and send the file directly to the shop PC.

| Data | Location |
|---|---|
| Customer documents | `C:\\PMT-PRINT\\Jobs\\JOB-<transfer-id>__<filename>` |
| Incomplete direct upload | Same Jobs folder, temporary `.part` suffix |
| SQLite database and order metadata | `C:\\PMT-PRINT\\pmt.sqlite3` |
| Agent ledger and logs | `C:\\PMT-PRINT\\agent.sqlite3`, `agent.log` |
| Customer/owner website and API | FastAPI on shop PC, exposed via HTTPS Quick Tunnel |
| File payload | WebRTC DataChannel directly between phone and shop PC |

The default Windows desktop executable starts the local API, creates a temporary public Quick Tunnel URL, pairs the local print agent and displays a QR. The API binds to `127.0.0.1:8000`; it is not directly exposed on the LAN or public internet.

## Cost and availability

- Cloudflare Quick Tunnel is used as a free HTTPS ingress convenience and does not store the print files.
- SQLite runs locally; no hosted database or cloud file storage is required.
- The shop PC and internet must be ON for new uploads and remote approval. If the PC is OFF, the public QR endpoint is unavailable and the customer cannot upload a file.
- Quick Tunnel URLs are temporary and may change when the app restarts. Regenerate and replace the shop QR after restart. For a stable permanent QR, configure a named Cloudflare Tunnel and a domain.
- WebRTC uses Cloudflare STUN and direct ICE candidates. STUN helps peers discover addresses but does not relay data. Restrictive carrier NAT, CGNAT or firewalls may prevent a direct connection; this build has no TURN relay or cloud-storage fallback. A transfer then fails visibly instead of uploading the file elsewhere.
- A direct transfer currently restarts from the beginning if its peer connection is lost.

## Google Sheets records mirror

The optional `google-sheets/Code.gs` Apps Script mirror can split Orders, Customers (optional name/phone), Files metadata, Payments, Udhar, Refunds, Expenses and Order History into spreadsheet tabs. It never sends document bytes or the `Jobs` directory. Follow `google-sheets/README.md`; the PC syncs changed records every five minutes and the owner can request a manual sync. This mirror is one-way: SQLite on the shop PC remains authoritative.

## Windows quick setup

1. After the PR is merged to `main`, download `PMT-Print-Agent.exe` from the latest **PMT-PRINT Windows Desktop** prerelease on the repository Releases page.
2. Install the Windows printer driver and SumatraPDF. Install LibreOffice if the shop prints Office documents or images requiring conversion.
3. Run `PMT-Print-Agent.exe`.
4. Enter the owner password already used for this shop database, select the printer queue and press **Start shop system**.
5. Wait for the public HTTPS URL and QR to appear. Save/print `C:\\PMT-PRINT\\shop-qr.png`.
6. Open the owner dashboard on the shop PC or phone using the displayed HTTPS URL followed by `/owner`.

The desktop app keeps the local API and tunnel alive until stopped. Use the displayed QR for customer access. Do not share the owner dashboard URL or credentials publicly.

## Manual development run

Install Python 3.11+, backend dependencies and agent dependencies:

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

For direct file transfers, pair and run the agent from the desktop application or the documented CLI. A public HTTPS tunnel/reverse proxy must point to this API. Never expose the development Uvicorn server directly to the internet.

## Security and privacy

- Owner and staff APIs require bearer-token authentication; customer files are scoped to customer sessions.
- The local agent uses one-time owner-issued pairing codes and a separate agent token. Disable lost agents from Owner → Agents.
- Customer DataChannel bytes are written to a `.part` file, size-checked, SHA-256 hashed and validated on the shop PC before being atomically renamed to a `JOB-...` file.
- Legacy server-side uploads are disabled in the one-click kiosk mode. They can be enabled only by setting `PMT_ALLOW_SERVER_UPLOADS=1` for a deliberate legacy migration; they are not used by the new customer UI.
- The API stores file metadata, hashes, order settings, payment records and a local path token, not the document bytes.
- No remote file preview is available on the owner phone. This is intentional: a cloud preview would require transferring or storing another file copy.
- Deletion requested from the owner dashboard is queued. The agent removes the exact validated filename under the Jobs directory and acknowledges deletion. If the PC is OFF, the delete is pending until the agent starts.
- Expiry cleanup protects files associated with non-terminal orders. Terminal/unused documents are queued for local deletion after the configured retention period.
- Keep Windows Defender, operating-system updates and strong owner/staff passwords enabled. Restrict access to the PC and its `PMT-PRINT` directory.

## Printer behavior

The print agent uses installed Windows Print Spooler or Linux CUPS queues. USB, Wi-Fi, Ethernet and Bluetooth work only when the OS driver exposes a queue. Windows uses SumatraPDF for PDF output; Linux uses `lp`/CUPS. Office formats are converted locally with LibreOffice into a temporary working directory.

The Windows spooler submission is not proof that paper physically printed. Staff/owner must inspect output and confirm completion in the dashboard. Ambiguous failures become Unknown; never auto-reprint an uncertain job.

## QR and routes

- Customer portal: `/`
- Owner dashboard: `/owner`
- Staff desk: `/staff`
- Health: `/healthz`
- Owner QR config: `/api/v1/owner/qr/config`
- Public QR image: `/api/v1/owner/qr?mode=public`

The QR endpoint reads `PMT_PUBLIC_URL`, which the desktop host fills after the Quick Tunnel starts. Local development can set this environment variable manually.

## Backup and restore

SQLite order metadata and the local Jobs directory must both be backed up. The Owner → Backups endpoint creates a database-only snapshot; use `restore.py` for a full backup that also includes the `Jobs` folder and agent ledger/config. For full offline backup, stop the kiosk and run:

```bash
cd backend
python restore.py backup /safe/location/pmt-backup.zip
python restore.py restore /safe/location/pmt-backup.zip --confirm
```

The restore archive is not encrypted. Store it on an encrypted drive and test restore against a separate copy. The local print agent ledger should also be preserved to prevent duplicate dispatch after a restore.

## Acceptance checklist before taking paid orders

- Build the Windows executable successfully in GitHub Actions.
- Run the app on the actual shop PC and confirm the Quick Tunnel URL and QR load on mobile data.
- Test two genuinely different networks (e.g. phone mobile data and shop broadband) for WebRTC; test additional mobile carriers used by customers.
- Transfer a harmless 500 MiB test file and compare its SHA-256 hash on the phone and PC.
- Confirm every file is saved only under `C:\\PMT-PRINT\\Jobs` and never appears in a cloud storage service.
- Test an interrupted transfer, a PC restart, a network restart, a disconnected agent and a full disk.
- Confirm mobile owner approval, verified payment gating, staff permissions, print queue, cancellation and physical completion confirmation.
- Test automatic expiry and owner-requested deletion while the PC is on and off.
- Test each supported paper size, B&W/colour, duplex and copies setting on the actual printer.
- Restore a backup to a separate test folder.

This code change cannot validate the physical printer, live carrier NAT, internet upload speed or real-world Cloudflare tunnel reliability. Those remain shop acceptance tests.
