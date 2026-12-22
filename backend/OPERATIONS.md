# Local development setup
From backend/ with Python 3.11 or newer:
```
python -m venv .venv
```
Activate .venv (Windows PowerShell: .venv\Scripts\Activate.ps1; Linux: source .venv/bin/activate), then:
```
python -m pip install -r requirements-dev.txt
```
Set PMT_OWNER_PASSWORD in the process environment to a unique strong password. Do not commit it. Set PMT_DATA to a private directory outside any web root. Run `python -m uvicorn service:app --host 127.0.0.1 --port 8000`.
- Customer portal: http://127.0.0.1:8000/
- Owner login: http://127.0.0.1:8000/owner
- API docs: http://127.0.0.1:8000/docs

The local service serves the new UI; the old static prototype remains unchanged. Cloudflare Pages cannot run this Python service. The public static prototype is not connected and must not be used for real orders. A phone's localhost is the phone, not the shop PC. LAN access requires a reviewed network deployment; do not expose this development service to the internet.

## Limitations
This is an incomplete development build, not a production deployment. The customer enters page counts manually. Uploads are not resumable or validated by content. The owner UI can approve and queue records, but no printer adapter dispatches them. Payment records are manual and are not bank verification. Backups are database-only and do not include files; restore is not implemented. Do not use for real customer data or payments yet.
No automatic restart service, retention worker, invoice PDF, full ledger, dynamic pricing, or full settings UI yet. Physical printer support and conversion must be implemented and tested on the actual shop PC. Tests can be run with `python -m unittest discover -s . -p 'test_*.py'` from backend/.
