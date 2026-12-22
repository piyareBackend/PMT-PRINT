# PMT-PRINT deployment

## Deployment scope
Supported runtime: one FastAPI process, one persistent SQLite data directory and one active local print agent. This is not a horizontally scaled cloud deployment. Do not run multiple API replicas against one SQLite volume. PostgreSQL, cloud object storage and cloud/local replication are not implemented.

## Environment
Copy .env.example to .env. Set a strong unique PMT_OWNER_PASSWORD. Keep PMT_DATA persistent and private, outside any static web root. Set PMT_PUBLIC_URL to the public HTTPS customer portal and PMT_LAN_URL to the shop-PC LAN URL reachable by phones on shop Wi-Fi.

## Local install
Python 3.11+, install backend/requirements-dev.txt. Install LibreOffice on the backend host for Office/TXT conversion. Set PMT_OWNER_PASSWORD and PMT_DATA, then run from backend:
    python -m uvicorn service:app --host 127.0.0.1 --port 8000

For LAN use, reserve a DHCP address for the shop PC, bind only to the trusted LAN after firewall configuration and permit the API port only on the shop network. HTTPS is mandatory for internet-facing upload and login. Never expose the development Uvicorn server directly to the internet.

## Docker
The repository Docker image installs LibreOffice Writer/Calc/Impress and fonts for conversion. The image is comparatively large and conversion is CPU/memory intensive. Create .env and run:
    docker compose up -d --build
    docker compose logs -f
    docker compose ps

The named volume stores SQLite and private files. Keep it persistent, back it up before upgrades and run one container only.

## Routes
- / customer portal
- /owner owner login
- /staff staff login
- /docs development OpenAPI (protect or disable at the internet reverse proxy)
- /healthz database-backed health endpoint

Owner/staff entry pages are login shells; data APIs require separate tokens. Customer files/orders are session-isolated.

## QR
Set PMT_PUBLIC_URL and optionally PMT_LAN_URL before generating QR codes in Owner → QR Code. Public QR requires internet. LAN QR requires phones to reach the shop PC while the local service is running. A public QR does not work during an internet outage.

## Print agent
Follow agent/README.md. Install OS printer drivers and verify queue names. Pair with a one-time Owner → Agents code. One active agent is supported. Windows uses Print Spooler and SumatraPDF. Linux uses CUPS lp/lpstat. USB, Wi-Fi, Ethernet or Bluetooth works only if the OS driver exposes a usable print queue.

## Backup and restore
Owner dashboard snapshot is database-only. For full data backup, stop kiosk processes and run:
    cd backend
    python restore.py backup /safe/location/pmt-backup.zip

Restore to a separate test copy first:
    python restore.py restore /safe/location/pmt-backup.zip --confirm

The archive is not encrypted by this script. Store it on encrypted storage with restricted access. Restore validates archive paths and SQLite integrity and preserves an existing data directory as .previous. Never test restore against live shop data.

## Acceptance before public release
Configure TLS, firewall, request limits and security headers. Test customer isolation and role permissions, PDF/image/Office conversion, real UPI verification, every physical printer mode, power/network interruption and backup restoration. Physical printer acceptance has not been performed by this code change.
