# PMT-PRINT operator guide

## Start
Install Python 3.11+, requirements-dev.txt, set PMT_OWNER_PASSWORD and a persistent PMT_DATA directory. Run start.sh (Linux) or start.ps1 (Windows). Default address is 127.0.0.1:8000.

- Customer: http://127.0.0.1:8000/
- Owner: http://127.0.0.1:8000/owner
- Staff: http://127.0.0.1:8000/staff
- OpenAPI (development): http://127.0.0.1:8000/docs
- Health: http://127.0.0.1:8000/healthz

Do not use root-level static hosting for the app. A customer phone must use the public URL or shop PC LAN address, not its own localhost.

## Owner first run
1. Sign in with PMT_OWNER_PASSWORD.
2. Open Rates. Configure B&W/colour prices, paper-size overrides, duplex discounts/surcharge, minimum, bulk threshold, special-paper and service charges, coupons, UPI VPA and payee.
3. Open Settings. Configure shop name, order availability, upload limit and retention period.
4. Set PMT_PUBLIC_URL and optionally PMT_LAN_URL in the environment. Restart after changing environment variables.
5. Open QR Code and download the public or LAN customer QR.
6. Create staff accounts and grant only required permissions.
7. Open Agents and generate a one-time pairing code. Pair the shop PC. This release permits one active agent at a time.
8. Verify UPI in the bank app before recording it. Record cash only after collection. Udhar is an owner/staff-authorized credit entry.

## Order flow
Customer scans QR, uploads files, previews them and receives a server-calculated quote. The order awaits owner approval. Authorized staff records cash, bank-verified UPI or approved credit. Owner approves the order; staff can queue it. The paired agent claims queued work and submits files to the OS spooler. Submission is not proof that paper physically printed. Inspect output and use staff physical-completion confirmation. Inspect uncertain outcomes before any explicit reprint.

## Offline operation
Public QR is unavailable without internet. LAN mode works only while the shop PC is powered on, the FastAPI service is reachable on the LAN and customer phones can reach its reserved address. This is one local SQLite database, not a replicated cloud database. No cloud sync or conflict resolution is implemented.

## Privacy and recovery
Keep PMT_DATA private and outside public paths. Do not share bearer tokens. Staff document access requires documents.view and is audited. Retention cleanup removes expired files and conversion previews. The owner dashboard snapshot is database-only. Use the standalone backup utility for a complete data-directory archive and test restore on a separate copy.
