# Kiosk release checklist
Run from backend/ using the existing startup instructions. Set PMT_OWNER_PASSWORD to a strong unique password and PMT_DATA to a persistent private directory outside the web root. Never publish the data directory. Keep the owner route private at the network/reverse-proxy level. Use HTTPS for remote access; do not expose the development server directly to the internet.

## Local dependencies
Install requirements.txt. Install LibreOffice for office-document PDF conversion. Install OS printer drivers and CUPS (lp/lpstat) on Linux/macOS, or SumatraPDF on PATH on Windows for PDF dispatch. Conversion is optional and requires a host with sufficient resources. Printer discovery is not a guarantee of compatibility. Windows adapter currently accepts PDF only; images and other formats may need manual conversion. No Bluetooth/USB/Wi-Fi protocol is implemented directly: the OS driver must expose the printer as a queue.

## Backup and restore
Stop all kiosk processes before backing up or restoring. From backend/:
```
python restore.py backup /safe/location/pmt-backup.zip
python restore.py restore /safe/location/pmt-backup.zip --confirm
```
Restore keeps the previous data directory as .previous. Keep archives private: they contain customer documents. The dashboard snapshot is database-only, not a complete backup. Test restore on a separate machine before relying on it.

## Checkout
Set rates and UPI ID in Owner > Rates. QR is generated locally. Payment is manual: verify receipt in your banking app before recording it. Never treat QR display as payment confirmation. Udhar and split payments require owner recording. Pricing currently supports per-page B&W/color, copies, minimum charge and duplex discount; verify actual page counts manually.

## Acceptance required before real orders
- Verify customer session isolation, upload interruption/resume, conversion and file retention.
- Verify page counts, quote, UPI amount and split/credit reconciliation.
- Test each installed printer/driver and connection with one-page B&W, color, duplex and multiple copies; confirm actual output and paper size.
- Confirm queue submission is not physical completion. Inspect failed/partial jobs before retrying to avoid duplicate prints.
- Test backup and restore on a separate host.
- Run tests and deploy only after operator review. Hardware testing and production deployment have not been performed by this change.
