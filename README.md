# Shop PMT — QR Print Kiosk

Responsive, dependency-free static UI prototype for Customer, Owner and Staff. No build step or paid service required for the static site.

## Cloudflare Pages
In Cloudflare dashboard, create a Pages project and connect the GitHub repository `piyareBackend/PMT-PRINT` (grant repository access to the Cloudflare GitHub app). Select branch `main`, framework preset None, leave build command empty and set build output directory to `/` (repository root). Deploy. Alternatively upload the static files to a Pages direct-upload project. Use the free plan within its limits; no paid services are required for this UI.

## Files
- index.html: app shell
- style.css: responsive light/dark layout and mobile navigation
- app.js: demo flows and in-memory state

## Limitations
This is a UI prototype, not a production print system. Data resets on refresh. Role switching is for demonstration, not authentication. File selection does not upload or process files. Document previews and page counts are placeholders. Payment verification, QR generation, actual printing, translations, API and persistent storage are not implemented. Owner approval is simulated; no print job is dispatched. Do not use for real customer data or payments. A production backend, authenticated owner authorization and a local print bridge are required before live operation.
