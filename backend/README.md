# Local API foundation — development only
Python 3.11+. From backend/, create a virtual environment, install requirements.txt, set PMT_OWNER_PASSWORD to a unique password in the process environment, then run:
```
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```
Open http://127.0.0.1:8000/docs for OpenAPI. PMT_DATA selects the private data directory (default ./private-data). Keep it outside static hosting roots. Never commit data or passwords.

Customer session creation returns a bearer token; use it for uploads, quotes and orders. Owner login returns a separate one-hour bearer token for owner routes. Prices are calculated server-side and stored as snapshots. Owner approval and queue transitions are recorded, but queue entries do NOT print.

## Incomplete — do not use for real customer data or payments
The existing static prototype is not connected to this API. It still has demo role switching and must not be used as a private dashboard. Remaining: production authentication and deployment review, session expiry, rate limits, upload content validation, resumable uploads, previews and verified page counts, automatic retention, printer adapters, payment verification and ledger, invoices, reporting, backups, live updates, responsive connected UI and full tests. Page counts currently come from the client; verify manually. File extensions alone do not establish file type. No automatic printing or document conversion is implemented.

Localhost is the device itself. A phone needs a reachable shop PC LAN address, appropriate network configuration and a reviewed deployment. Cloudflare Pages cannot automatically access a private PC. Do not expose this development server to the public internet. Physical printer testing and owner configuration remain necessary.
