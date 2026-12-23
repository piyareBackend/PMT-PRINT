# PMT-PRINT Google Sheets mirror

This is an optional records/report mirror for a shop that wants to keep business records in Google Sheets without storing print-file bytes in Google Drive.

## One-time setup

1. Create a new Google Spreadsheet in the shop's Google account.
2. Open **Extensions → Apps Script**.
3. Replace the default script with the full contents of `Code.gs` in this folder and save.
4. Reload the spreadsheet. Open **PMT-PRINT → Set shared secret**.
5. In the owner dashboard, open **Google Sheets** and press **Generate secret**. Copy the value into the Apps Script prompt. Keep it private.
6. In Apps Script, choose **Deploy → New deployment → Web app**.
7. Set **Execute as: Me** and **Who has access: Anyone**. Deploy and approve Google's authorization prompts.
8. Copy the deployed Web App URL ending in `/exec`.
9. Return to PMT-PRINT Owner → **Google Sheets**. Paste the URL and the same secret, then press **Save connection** and **Sync now**.

The shared secret is stored in the local PMT-PRINT SQLite integration settings on the shop PC. Anyone who obtains it can submit a false snapshot to the sheet, so do not share it or place it in public website code. The Web App does not accept requests without the secret.

## Sheets created

- **Overview** — counts and financial totals, stored in paise.
- **Orders** — order status, customer details, print settings and price total.
- **Customers** — customer session, optional name/phone and repeat-order count.
- **Files** — filename, file ID, byte size and session metadata only.
- **Payments** — cash/UPI/other/credit ledger entries.
- **Udhar** — credit issues and repayments.
- **Refunds** — refunds recorded by owner/staff.
- **Expenses** — shop expense ledger.
- **Order History** — order status changes.

Only the owner-controlled business data above is sent. The original PDFs, images, office documents, local paths, agent tokens and print payloads are never sent to Google Sheets.

## Sync behavior

The desktop shop PC runs the sync worker. It compares a hash of the current snapshot and posts changed records automatically every five minutes. The owner can also select **Sync now**. The sync is one-way from the shop's local SQLite database to Google Sheets; edits made directly in the spreadsheet do not modify the kiosk database.

The integration needs the shop PC online and signed in to the internet. If Google blocks the Web App, the owner dashboard displays the last sync error; the local kiosk keeps working and data stays in SQLite until sync can succeed.
