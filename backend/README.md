# PMT-PRINT FastAPI service

Python 3.11+. Install dependencies with requirements-dev.txt, set PMT_OWNER_PASSWORD to a strong unique value and PMT_DATA to a persistent private directory outside the web root.

    python -m venv .venv
    # Windows: .venv/Scripts/activate
    # Linux: source .venv/bin/activate
    python -m pip install -r requirements-dev.txt
    python -m uvicorn service:app --host 127.0.0.1 --port 8000

Pages: / customer portal, /owner owner login, /staff permission-controlled staff login, /docs development OpenAPI, /healthz database-backed health.

Customer bearer sessions are created automatically. Owner and staff use separate authentication and server-side permission checks.

SQLite is the active persistence backend. Keep database and private files under PMT_DATA outside static directories. Schema setup uses additive CREATE TABLE IF NOT EXISTS statements. PostgreSQL, SQLAlchemy/Alembic and cloud object storage are not implemented in this release.

See agent/README.md for the local print agent. Only one active shop agent is supported. It claims jobs once, downloads files privately, and submits to OS queues. Uncertain outcomes are not retried automatically. CUPS may report queue completion; Windows requires staff physical-completion confirmation.

See DEPLOYMENT.md and RELEASE-STATUS.md. This is a development/pilot foundation; it has not been deployed or tested on the shop printers. Public QR requires internet. LAN mode works only while the shop PC and local network are available. There is no cloud-to-local replication.
