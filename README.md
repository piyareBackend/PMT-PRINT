# PMT-PRINT — QR Print Kiosk

PMT-PRINT is the Piyare Mobile Telecom self-service print workflow. It contains a FastAPI customer portal, private owner workspace, permission-based staff desk, SQLite store and a paired local print-agent protocol.

> **Deployment warning:** this repository is still a development release. Do not use it for live customer records or money until the deployment/security checklist and real printer acceptance tests in backend/DEPLOYMENT.md are complete.

## Run locally

Python 3.11+:

    cd backend
    python -m venv .venv
    # Windows: .venv\Scripts\activate
    # Linux: source .venv/bin/activate
    pip install -r requirements-dev.txt

Set a strong unique owner password and a private data directory outside the web root:

    # Linux/macOS
    export PMT_OWNER_PASSWORD='replace-with-a-long-random-password'
    export PMT_DATA="$PWD/private-data"
    python -m uvicorn service:app --host 127.0.0.1 --port 8000

    # Windows PowerShell
    $env:PMT_OWNER_PASSWORD='replace-with-a-long-random-password'
    $env:PMT_DATA="$PWD\private-data"
    python -m uvicorn service:app --host 127.0.0.1 --port 8000

Open:
- Customer portal: http://127.0.0.1:8000/
- Owner workspace: http://127.0.0.1:8000/owner
- Staff desk: http://127.0.0.1:8000/staff
- OpenAPI: http://127.0.0.1:8000/docs
- Health: http://127.0.0.1:8000/healthz

The old root-level HTML/JS preview is not the runtime application. Do not deploy the repository root as a static Cloudflare Pages site. The FastAPI app serves the connected UI and API from one origin.

## Print agent

See backend/agent/README.md. The owner creates a one-time pairing code in Owner → Agents. The shop PC pairs the Python agent and selects a printer queue exposed by Windows Print Spooler or Linux CUPS. A spooler submission is not proof that paper physically printed. Windows currently requires staff to confirm physical completion; Linux CUPS completion is reported when retained CUPS history confirms it.

## Deployment and operating modes

See backend/DEPLOYMENT.md and backend/OPERATIONS.md. SQLite requires persistent storage. Set PMT_PUBLIC_URL to the public customer portal URL. Set PMT_LAN_URL to a shop-PC URL reachable by customer phones connected to the shop Wi-Fi; the Owner → QR Code page can generate separate public and LAN QR codes.

A public QR cannot work when the internet is down. Local LAN orders can continue only if the shop API/PC remains powered on, phones can reach it over the local network, and the local system has the required drivers and document-conversion software. There is no cloud↔local database replication or automatic conflict resolution yet.

## Current implemented foundation

- Customer bearer sessions without a customer account; private per-session file listing and order tracking.
- Chunked upload and resume offsets; document magic/signature validation; PDF page count with pypdf; Office conversion through a local LibreOffice installation.
- Server-side pricing snapshots with paper-size overrides, pages-per-sheet, duplex discount/surcharge, bulk threshold, special paper, service charge, minimum charge and coupons.
- UPI URI/QR generation from configured VPA; cash/UPI/credit payment records are manually confirmed by owner or authorized staff.
- Separate staff login with hashed passwords, expiring tokens, permission checks, staff activity events and idempotent payment submissions.
- Owner-issued single-use print-agent pairing; authenticated job claiming; private file delivery; persistent local agent ledger; ambiguous outcomes become Unknown; explicit staff-confirmed reprint.
- Staff physical-completion confirmation; customer receipt; configurable file expiry down to 15 minutes; API health check.
- Owner controls for pricing/settings, staff accounts, paired agents and public/LAN QR generation.

## Known gaps — not production ready

- No PostgreSQL/SQLAlchemy/Alembic backend or cloud object-storage adapter; the current server persistence is SQLite on one persistent host.
- No cloud↔local synchronization, conflict engine or offline replication. Local shop LAN mode is a separate operating mode, not cloud sync.
- No external payment gateway or automatic bank reconciliation. UPI and cash are manually verified.
- No complete printer capability discovery or per-printer routing/cost configuration. The agent uses an explicitly selected OS queue; connection types depend on installed drivers.
- No Windows physical completion signal; staff confirmation is required. CUPS status depends on CUPS history retention and still does not inspect actual paper quality.
- No full per-file/per-page UI editor, advanced finishing, printer-specific pricing, full tax/expense/profit reports, notification delivery or encrypted scheduled backup.
- Office previews require LibreOffice on the backend host. Agent-side conversion is limited to formats LibreOffice can convert.
- Text file page count is not deterministic and remains an explicit customer estimate unless converted to PDF. PDF page count is verified; page ranges are validated against known page counts.
- Security, TLS/reverse-proxy deployment, rate limits, session lifecycle review, disaster recovery and real physical printer testing remain operator acceptance requirements.

Do not claim a feature as physically tested unless the shop printer has completed the corresponding acceptance case.
