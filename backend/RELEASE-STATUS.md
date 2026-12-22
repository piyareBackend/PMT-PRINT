# PMT-PRINT release status

**Development / pilot foundation only. Not approved for public live customer traffic.**

## Implemented
- Separate customer, owner and staff entry pages.
- Customer bearer sessions, private uploads, resumable chunks, previews, order tracking and receipt.
- PDF/image/Office/TXT content inspection; PDF page counts via pypdf; Office/TXT conversion via LibreOffice.
- Server-side price snapshots with colour/B&W and paper rates, N-up, duplex, bulk discount, coupons, special-paper, service-fee and minimum-charge configuration.
- UPI intent/QR using owner VPA; no automatic success on scan.
- Manual owner/staff payment confirmation, idempotent payments/refunds, refund-aware payment balances and credit ledger.
- Owner-managed staff accounts with hashed passwords, expiring staff tokens, endpoint permissions and audit events.
- One-time owner-issued agent pairing, private authenticated job downloads, one-time job claims, persistent agent duplicate guard and job state history.
- Windows Print Spooler and Linux CUPS agent adapters; uncertain jobs are not automatically retried; explicit reprint requires operator confirmation.
- Staff physical-completion confirmation, staff receipts, owner QR, expense entry, basic reports and CSV export.
- File retention, database snapshot, standalone backup/restore tools, health endpoint, Docker/Compose example and deployment guides.

## Known gaps
- No PostgreSQL, SQLAlchemy, Alembic, cloud object storage, cloud worker, or cloud-to-local synchronization/conflict resolution.
- One active print agent. Full printer capability discovery, multi-agent routing, owner printer routing and per-order/customer printer choice are incomplete.
- Windows reports spooler submission only; staff must inspect paper and confirm completion. CUPS status does not guarantee paper quality.
- CUPS page ranges and N-up are applied where supported. Windows explicitly rejects page ranges/N-up. Per-file/per-page settings, odd/even and individual page selection, scaling, margins and full layout controls are incomplete.
- Office conversion requires LibreOffice on backend or agent. It is time/file limited but not isolated in a hardened sandbox.
- Text page counts remain customer estimates until converted; per-file mixed-document editing is incomplete.
- No external payment gateway or automatic bank reconciliation. Refund records assume the owner has already returned the funds.
- Daily/weekly/monthly financial analytics, detailed tax/profit reporting, full printer configuration, notifications, receipt designer, encrypted/scheduled backup and full restore UI remain unfinished.
- Security hardening still required: owner login rate limiting, customer-session revocation, general API rate limiting, reverse-proxy/CSRF policy and independent security review. Customer sessions now expire after 30 days; security and no-store headers are applied by the API middleware.
- No actual shop printer, paper, jam, colour/duplex, long outage or Windows background-service acceptance tests performed.
- No production deployment or assigned public URLs.

## Acceptance required
Install on the shop PC with persistent storage; configure TLS and firewall; test owner/staff permissions and file isolation; verify UPI with the bank app; run physical B&W/colour/duplex/paper/multi-copy jobs; interrupt power/network during upload/printing; restore a full backup on a separate host; review retention and customer notice. CI simulation is not physical printer certification.
