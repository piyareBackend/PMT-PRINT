/**
 * PMT-PRINT Google Sheets mirror.
 *
 * Bind this script to a new Google Spreadsheet, set Script Property
 * PMT_SHEETS_SECRET, then deploy as a Web App (execute as you, access: Anyone).
 * The secret is checked on every POST. This receives business records only;
 * customer document contents and print files are never part of the payload.
 */
function doGet() {
  return jsonOutput_({ok:true,service:"PMT-PRINT Sheets mirror",message:"POST only; configure the shared secret first."});
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    lock.waitLock(30000);
    const body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    const expected = PropertiesService.getScriptProperties().getProperty("PMT_SHEETS_SECRET") || "";
    const supplied = String(body.secret || "");
    if (!expected || !constantTimeEqual_(expected, supplied)) {
      return jsonOutput_({ok:false,error:"Unauthorized"});
    }
    const data = body.sheets || {};
    const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
    if (!spreadsheet) throw new Error("Bind this Apps Script project to a Google Spreadsheet.");
    Object.keys(data).forEach(function(name) {
      const safeName = String(name).slice(0, 90);
      const table = data[name] || {};
      const headers = Array.isArray(table.headers) ? table.headers : [];
      const rows = Array.isArray(table.rows) ? table.rows : [];
      if (!headers.length) return;
      if (rows.length > 10000) throw new Error("Too many rows in " + safeName);
      const sheet = spreadsheet.getSheetByName(safeName) || spreadsheet.insertSheet(safeName);
      sheet.clearContents();
      // Prevent formula injection from customer names, references and filenames.
      const safeRows = rows.map(function(row) {
        return row.map(function(value) {
          if (typeof value === "string" && /^[\\s]*[=+@]/.test(value)) return "'" + value;
          return value;
        });
      });
      const values = [headers].concat(safeRows);
      if (values.length) {
        sheet.getRange(1, 1, values.length, headers.length).setValues(values);
        sheet.setFrozenRows(1);
        sheet.getRange(1, 1, 1, headers.length).setFontWeight("bold");
        sheet.autoResizeColumns(1, headers.length);
      }
    });
    SpreadsheetApp.flush();
    return jsonOutput_({
      ok:true,
      spreadsheet_url:spreadsheet.getUrl(),
      synced_at:String(body.synced_at || new Date().toISOString())
    });
  } catch (error) {
    return jsonOutput_({ok:false,error:String(error && error.message || error)});
  } finally {
    try { lock.releaseLock(); } catch (ignored) {}
  }
}

function constantTimeEqual_(a, b) {
  a = String(a); b = String(b);
  let diff = a.length ^ b.length;
  const length = Math.max(a.length, b.length);
  for (let i = 0; i < length; i++) {
    diff |= (a.charCodeAt(i % Math.max(1, a.length)) || 0) ^
            (b.charCodeAt(i % Math.max(1, b.length)) || 0);
  }
  return diff === 0;
}

function jsonOutput_(value) {
  return ContentService.createTextOutput(JSON.stringify(value))
    .setMimeType(ContentService.MimeType.JSON);
}

function onOpen() {
  SpreadsheetApp.getUi().createMenu("PMT-PRINT")
    .addItem("Set shared secret", "setPmtPrintSecret")
    .addToUi();
}

function setPmtPrintSecret() {
  const ui = SpreadsheetApp.getUi();
  const result = ui.prompt(
    "PMT-PRINT shared secret",
    "Paste the exact secret from Owner → Google Sheets.",
    ui.ButtonSet.OK_CANCEL
  );
  if (result.getSelectedButton() !== ui.Button.OK) return;
  const secret = String(result.getResponseText() || "").trim();
  if (secret.length < 32) {
    ui.alert("Secret must be at least 32 characters.");
    return;
  }
  PropertiesService.getScriptProperties().setProperty("PMT_SHEETS_SECRET", secret);
  ui.alert("Secret saved in Script Properties.");
}
