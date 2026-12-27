// Google Apps Script web app: lets the GitHub Pages dashboard
// (docs/index.html) record sales — to WTB buyers or from our TCGMP
// listings or to GOG — and their progress in the two inventory sheets, and log new
// batches of cards from a ManaBox CSV export (Add cards).
// The dashboard is a static page with nowhere safe to keep Google
// credentials, so this runs inside Google as you, and the dashboard only
// ever sends it a passcode.
//
// Deploy (one-time):
//   1. script.google.com -> New project, and paste this file over Code.gs.
//   2. Project Settings -> Script properties, add:
//        PASSCODE      a long random string; the dashboard asks for it once
//                      per device
//        SHEET_SHARED  the shared inventory spreadsheet's ID
//        SHEET_JOEL    Joel's inventory spreadsheet's ID
//   3. Deploy -> New deployment -> type Web app. Execute as: Me. Who has
//      access: Anyone. Authorize when asked (it edits both sheets as you,
//      so your account needs edit access to both).
//   4. Put the web app URL in SHEETS_API_URL in docs/index.html.
// After changing this file: Deploy -> Manage deployments -> edit -> Version:
// New version, which keeps the same URL.
//
// Each spreadsheet gets an "Orders" tab (created on first use; an older
// "WTB orders" tab is renamed and given any newer columns) logging every
// order and its progress. "Not a sale" answers to the dashboard's "Looks
// sold?" listing drops are kept in script properties, not the sheets.
// Inventory's Sold/Pulled cells only change at these steps:
//   buyer paid         Pulled + qty on the row(s) the copies came from (you
//                      pick each row and how many, when they're spread out)
//   dropped off        Pulled - qty, Sold + qty — In box is Qty - Sold -
//                      Pulled, so adding to Sold alone would count the
//                      copies out twice
//   cancelled after    Pulled - qty (the copies go back in the box)
//   being paid
// A GOG sale uses the same steps with no buyer to wait on: recorded, then
// pulled from the box (the "paid" step), then sold at the store (the
// "dropped off" step), or cancelled and put back if GOG won't take it.
//
// Joel keeps one copy of every distinct printing/finish (KEEP_ONE_OWNERS),
// and every Secret Lair copy on top of that. A sale that would take the last
// copy of a printing is refused at both steps that move copies (recording it,
// and pulling it) — except a sale already detected on TCGMP, which has
// happened.
//
// Boxes don't all hold the same number of slots (their length, sleeves), so
// each can have its own count ("Boxes" tab); any other box uses the
// Dashboard tab's "Slots per box". The latest batch can be moved into the
// next box when it doesn't fit, or back into the previous one when it does.
//
// Joel's decks: a decklist takes copies out of the boxes (see Decks below).
//
// Add cards appends a batch to the bottom of Inventory behind one slot —
// the next empty one unless another is picked, worked out the same way as
// the Dashboard tab's "Next location" — and records it on an "Intake log"
// tab (created on first use), which is how a batch uploaded twice is
// caught and how the latest one can be undone.

const INVENTORY_TAB = "Inventory";
const ORDERS_TAB = "Orders";
const LEGACY_ORDERS_TAB = "WTB orders";
// New columns only ever go on the end, so older tabs can be extended in place.
const ORDER_HEADERS = [
  "Order", "Status", "Card", "Set", "Finish", "Scryfall ID", "Qty", "Price (USD)",
  "Location", "Inventory row", "Offered", "Paid", "Closed", "Type", "Source", "TCGMP order", "Pulled on", "Condition",
];
const ORDER_TYPES = ["WTB", "Listing", "GOG", "CK"];
const SHEET_PROPERTIES = { Shared: "SHEET_SHARED", Joel: "SHEET_JOEL" };
const RECENT_DAYS = 14;

// Bumped when the dashboard needs to know what this deployment supports
// (3: an order's copies can be pulled from several Inventory rows; 4: the
// list carries each waiting order's box locations, every change answers
// with the fresh list, and cancelled orders can be removed; 5: undo, several
// orders dropped off at once, a sales summary, and a cached list; 6: Add
// cards from a ManaBox CSV; 7: GOG sales; 8: "Not a sale" can be undone;
// 9: Joel's play copies and Secret Lair cards are kept; 10: a batch of
// exactly the same cards as an earlier one asks before logging; 11: slots
// per box, and moving the latest batch between boxes; 12: a summary per
// drop-off day for each sheet; 13: decks; 14: TCGMP order sync;
// 15: manual pull confirmation — Pulled is no longer auto-set on payment;
// 17: each order records when its pull was confirmed, "Pulled on";
// 18: a TCGMP order only matches the exact version it sold;
// 19: every order holds its copies, Missing cards, and "Put back";
// 20: a change cut short is taken back, and a repeated tap counts once;
// 21: a sale only takes copies in the condition it sold).
const VERSION = 21;
const BOXES_TAB = "Boxes";
const BOXES_HEADERS = ["Box", "Slots", "Set"];
const BOX_PATTERN = /^B\d{2}$/;
const MAX_SLOTS = 99;
const KEEP_ONE_OWNERS = ["Joel"];
const DECK_OWNERS = ["Joel"];
const DECKS_TAB = "Decks";
const DECKS_HEADERS = ["Line", "Deck", "Card", "Set", "Finish", "Scryfall ID", "Qty", "Inventory row", "Location", "Price (USD)",
  "Taken", "Unboxed", "Home"];
const PLAY_COPIES_TAB = "Play copies";
const PLAY_COPIES_HEADERS = ["Card", "Scryfall ID", "Finish", "Set", "Chosen"];
// A mis-tap can be stepped back for this long.
const UNDO_HOURS = 24;
// The list is cached this long between changes (each change refreshes it),
// so a hand edit in the sheet can take up to a minute to show.
const LIST_CACHE_SECONDS = 60;

const INTAKE_LOG_TAB = "Intake log";
const INTAKE_LOG_HEADERS = ["Batch", "Logged", "Location", "Cards", "Rows", "First row", "Added", "Fingerprint", "Undone"];
// The Inventory columns a batch fills, from one parsed ManaBox CSV row.
// Sold and Pulled start blank. In box and Value in box are each one formula
// in their header cell that fills every row, so writing there would break
// them for the whole sheet.
const INTAKE_FIELDS = {
  "Location": (r, batch) => batch.location,
  "Name": (r) => r.name,
  "Set code": (r) => r.setCode,
  "Set name": (r) => r.setName,
  "Collector #": (r) => r.collector,
  "Foil": (r) => r.foil,
  "Rarity": (r) => r.rarity,
  "Condition": (r) => r.condition,
  "Language": (r) => r.language,
  "Qty": (r) => r.qty,
  "Price (USD)": (r) => r.price,
  "Scryfall ID": (r) => r.scryfallId,
  "Date logged": (r, batch) => batch.today,
};
const BACKUP_TABS = ["Inventory", "Orders"];
// Backed up where a sheet has them.
const BACKUP_ALSO = ["Missing", "Decks", "Play copies", "Boxes", "Intake log"];
const BACKUP_DAYS = 14;
const SLOT_PATTERN = /^B(\d{2})-(\d{2})$/;
const SCRYFALL_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
// Only reads, so they skip the lock real changes need (and the fresh list).
const READ_ONLY = ["locations", "intakeStatus", "deckPreview", "deckSwapPreview"];
// Changes that don't need the fresh order list in their response — they only
// use their own return values (logged/moved/intake status/deck data), so
// skipping freshList() saves the full inventory re-read on these calls.
// The Telegram Worker uses all of these; the dashboard re-fetches the list
// separately after intake and deck actions.
const SKIP_FRESH_LIST = ["intake", "undoIntake", "refitBatch", "setBoxSlots",
  "deckTake", "deckReturn", "deckAdd", "deckUndoAdd", "deckSwap",
  "tcgmpSync", "backup", "audit"];

const AWAITING = "Awaiting payment";
const PAID = "Paid";
const SOLD = "Sold";
const CANCELLED = "Cancelled";
// Cancelled after its copies were pulled: they're in someone's hand, so they
// only count as in the box again once "Back in slot" says so.
const RETURNING = "Put back";
// Copies that weren't where the sheet says. They count as Pulled (out of the
// boxes, so nothing can sell them) until they're found.
const MISSING_TAB = "Missing";
const MISSING_HEADERS = ["Line", "Card", "Set", "Finish", "Scryfall ID", "Qty", "Location", "Inventory row", "Order", "Missing since", "Found"];

function doPost(e) {
  let result;
  try {
    const req = JSON.parse(e.postData.contents);
    const passcode = PropertiesService.getScriptProperties().getProperty("PASSCODE");
    if (!passcode || req.passcode !== passcode) {
      result = { ok: false, auth: true, error: "Wrong passcode" };
    } else if (!ACTIONS.hasOwnProperty(req.action)) {
      result = { ok: false, error: `Unknown action "${req.action}"` };
    } else if (READ_ONLY.indexOf(req.action) >= 0) {
      // Only reads, so they mustn't queue behind (or hold up) the lock
      // real changes need.
      result = Object.assign({ ok: true }, ACTIONS[req.action](req));
    } else {
      // One request at a time: two taps landing together must not both
      // read the same Pulled value and each add to it.
      const lock = LockService.getScriptLock();
      lock.waitLock(20000);
      try {
        takeBack();  // whatever the last request was cut off in the middle of
        // The answer to the first try got lost, so the same tap came again.
        const again = req.rid && doneRequests().indexOf(String(req.rid)) >= 0;
        try {
          if (again) {
            result = Object.assign({ ok: true, repeated: true }, JSON.parse(CacheService.getScriptCache().get(`ANSWER_${req.rid}`) || "{}"));
          } else {
            result = Object.assign({ ok: true }, ACTIONS[req.action](req));
            settle(req.rid);
            if (req.rid) keepAnswer(req.rid, result);
          }
        } catch (err) {
          takeBack();
          throw err;
        }
        // Answer every change with the fresh list, saving the dashboard a
        // second round trip (each one costs seconds of start-up).
        // Intake and deck actions skip this: they only use their own return
        // values, and re-reading the full inventory (now 5000+ rows) for
        // freshList() was making the Cloudflare Worker time out.
        if (SKIP_FRESH_LIST.indexOf(req.action) >= 0) CacheService.getScriptCache().remove("list");
        else if (req.action !== "list") Object.assign(result, freshList());
      } finally {
        lock.releaseLock();
      }
    }
  } catch (err) {
    // An error can carry details for the dashboard (sameAs: see intake).
    result = Object.assign({ ok: false, error: String((err && err.message) || err) }, (err && err.details) || {});
  }
  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}

// ---- Changes that can't stop halfway ----
//
// One change is several writes, across tabs and sheets, and Google can stop the
// script between any two. So each write is noted here first, with what was
// there before, and the notes only go once everything is saved. A change that
// didn't get that far is taken back: at once when it failed with an error,
// otherwise by the next request (the order job sends one every 5 minutes).
//
// Script properties: TX, the change under way ("" when there's none), and TX_1,
// TX_2... its notes, each [change, [write, ...]]. A write is one of
//   { t: "cells", o: owner, s: tab, r: row, k: [column, value], c: [[column, before, after], ...] }
//   { t: "add", o, s, id }          a line whose first cell is id
//   { t: "remove", o, s, r, v }     a line, with its values
//   { t: "batch", o, r, n }         new rows at the bottom of Inventory
//   { t: "unbatch", o, r, n }       those rows deleted; always the last write
const NOTE_LIMIT = 8000;  // a property holds 9 KB
let underWay = null;

const packed = (v) => (v instanceof Date ? { d: v.getTime() } : v);
const unpacked = (v) => (v && typeof v === "object" ? new Date(v.d) : v);
// As the sheet gives it back: "320" comes back a number, 0 may be left blank,
// and times lose a little.
function sameValue(a, b) {
  if (a instanceof Date && b instanceof Date) return Math.abs(a - b) < 2000;
  const plain = (v) => (v === 0 || v == null ? "" : String(v).trim());
  return plain(a) === plain(b);
}

function note(writes) {
  const props = PropertiesService.getScriptProperties();
  if (!underWay) {
    underWay = { id: freshId(), notes: 0 };
    props.setProperty("TX", underWay.id);
  }
  let part = [];
  let size = 0;
  const save = () => {
    if (part.length) props.setProperty(`TX_${++underWay.notes}`, JSON.stringify([underWay.id, part]));
    part = [];
    size = 0;
  };
  writes.forEach((w) => {
    const length = unescape(encodeURIComponent(JSON.stringify(w))).length + 1;
    if (size + length > NOTE_LIMIT) save();
    part.push(w);
    size += length;
  });
  save();
}

// rows: [{ row, key: [column, value], cells: [[column, before, after], ...] }],
// columns counted from 0. The key says it's still the same row.
function setCells(owner, sheet, rows) {
  if (!rows.length) return;
  note(rows.map(({ row, key, cells }) => ({ t: "cells", o: owner, s: sheet.getName(), r: row, k: key, c: cells.map(([col, before, after]) => [col, packed(before), packed(after)]) })));
  rows.forEach(({ row, cells }) => cells.forEach(([col, , after]) => sheet.getRange(row, col + 1).setValue(after)));
}

// Each line's first cell is its id.
function addLines(owner, sheet, lines) {
  note(lines.map((line) => ({ t: "add", o: owner, s: sheet.getName(), id: line[0] })));
  lines.forEach((line) => sheet.appendRow(line));
}

function removeLines(owner, sheet, rows) {
  if (!rows.length) return;
  const values = sheet.getDataRange().getValues();
  const from = rows.slice().sort((a, b) => b - a);  // bottom up, so no row number shifts
  note(from.map((r) => ({ t: "remove", o: owner, s: sheet.getName(), r, v: values[r - 1].map(packed) })));
  from.forEach((r) => sheet.deleteRow(r));
}

const doneRequests = () => JSON.parse(PropertiesService.getScriptProperties().getProperty("DONE") || "[]");

function keepAnswer(rid, result) {
  try {
    CacheService.getScriptCache().put(`ANSWER_${rid}`, JSON.stringify(result), 600);
  } catch (err) {
    // Over the cache's limit: a repeat is still not done twice, only told less.
  }
}

// Everything written so far stays, whatever happens next.
function settle(rid) {
  if (!underWay && !rid) return;
  SpreadsheetApp.flush();
  const props = { TX: "" };
  if (rid) props.DONE = JSON.stringify(doneRequests().concat(String(rid)).slice(-100));
  PropertiesService.getScriptProperties().setProperties(props);
  underWay = null;
}

function takeBack() {
  underWay = null;
  const props = PropertiesService.getScriptProperties();
  const id = props.getProperty("TX");
  if (!id) return;
  const writes = [];
  for (let i = 1; ; i++) {
    const [change, part] = JSON.parse(props.getProperty(`TX_${i}`) || "[]");
    if (change !== id) break;
    writes.push(...part);
  }
  const stuck = [];
  const tabOf = (w) => spreadsheet(w.o).getSheetByName(w.t === "batch" || w.t === "unbatch" ? INVENTORY_TAB : w.s);
  const last = writes[writes.length - 1];
  // Deleting a batch's rows is one write, and the last: if it went through, so
  // did everything before it.
  const finished = last && last.t === "unbatch" && lastFilledRow(inventoryTable(last.o)) < last.r;
  if (!finished) writes.reverse().forEach((w) => {
    const sheet = tabOf(w);
    if (!sheet) return;
    const lineAt = (key) => sheet.getDataRange().getValues().findIndex((r, i) => i > 0 && String(r[0]) === String(key)) + 1;
    if (w.t === "cells") {
      const at = (col) => sheet.getRange(w.r, col + 1);
      const same = !w.k || sameValue(at(w.k[0]).getValue(), w.k[1]);
      w.c.forEach(([col, before, after]) => {
        const now = same ? at(col).getValue() : null;
        if (same && sameValue(now, unpacked(before))) return;
        if (same && sameValue(now, unpacked(after))) at(col).setValue(unpacked(before));
        else stuck.push(`${w.o}'s ${w.s} row ${w.r}`);
      });
    } else if (w.t === "add") {
      const row = lineAt(w.id);
      if (row) sheet.deleteRow(row);
    } else if (w.t === "remove") {
      if (lineAt(w.v[0])) return;
      if (w.r <= sheet.getLastRow()) sheet.insertRowBefore(w.r);
      else if (w.r > sheet.getMaxRows()) sheet.insertRowsAfter(sheet.getMaxRows(), 1);
      sheet.getRange(w.r, 1, 1, w.v.length).setValues([w.v.map(unpacked)]);
    } else if (w.t === "batch") {
      if (lastFilledRow(inventoryTable(w.o)) >= w.r) sheet.deleteRows(w.r, w.n);
    }
  });
  SpreadsheetApp.flush();
  const done = { TX: "" };
  // Someone edited or sorted those rows meanwhile, so they're left alone.
  if (stuck.length) done.STUCK = JSON.stringify({ at: new Date().toISOString(), rows: Array.from(new Set(stuck)).slice(0, 20) });
  props.setProperties(done);
  CacheService.getScriptCache().remove("list");
}

// A tab, once it has its header row: the script can be stopped between making
// a tab and filling that in.
function filledTab(owner, tab) {
  const sheet = spreadsheet(owner).getSheetByName(tab);
  return sheet && sheet.getLastRow() ? sheet : null;
}

function newTab(owner, tab, headers) {
  const ss = spreadsheet(owner);
  const sheet = ss.getSheetByName(tab) || ss.insertSheet(tab);
  sheet.appendRow(headers);
  sheet.setFrozenRows(1);
  return sheet;
}

const ACTIONS = {
  // Everything the nightly check (integrity.py) holds the Inventory tabs to.
  audit(req) {
    const since = Date.now() - (Number(req.days) || 30) * 24 * 60 * 60 * 1000;
    const owners = Object.keys(SHEET_PROPERTIES).filter(sheetIdFor);
    const orders = [].concat(...owners.map((o) => readOrders(o).orders))
      .filter((o) => o.status === AWAITING || o.status === PAID || o.status === RETURNING || new Date(o.closed).getTime() >= since);
    const named = {};
    orders.forEach((o) => o.pulls.forEach((p) => (named[`${p.pullOwner || o.owner}:${p.row}`] = true)));
    // Only the rows there's something to check on: thousands are untouched.
    const off = (r) => r.boxSays && r.boxSays !== r.qty - r.sold - r.pulled;
    return {
      orders,
      rows: [].concat(...owners.map((owner) => readInventory(owner).rows
        .filter((r) => r.sold || r.pulled || off(r) || named[`${owner}:${r.row}`])
        .map(({ row, name, scryfallId, qty, sold, pulled, boxSays }) => ({ owner, row, name, scryfallId, qty, sold, pulled, boxSays })))),
      missing: [].concat(...owners.map(readMissing)),
      decks: [].concat(...owners.map((owner) => readDecks(owner).lines.map((l) => ({ owner, deck: l.deck, row: l.row, qty: l.qty })))),
      stuck: JSON.parse(PropertiesService.getScriptProperties().getProperty("STUCK") || "null"),
      version: VERSION,
    };
  },

  // Copies each owner's tabs into a private spreadsheet of their own
  // ("Backups of ..."), one dated set a day, newest BACKUP_DAYS
  // kept. To restore, paste cells back into the original tab: the jobs read
  // that spreadsheet and that tab, so a renamed copy won't do.
  backup() {
    const props = PropertiesService.getScriptProperties();
    const day = Utilities.formatDate(new Date(), "Asia/Singapore", "yyyy-MM-dd");
    const backups = Object.keys(SHEET_PROPERTIES).filter(sheetIdFor).map((owner) => {
      const from = spreadsheet(owner);
      const key = `BACKUP_${owner.toUpperCase()}`;
      const saved = props.getProperty(key);
      const to = saved ? SpreadsheetApp.openById(saved) : SpreadsheetApp.create(`Backups of ${owner}'s inventory`);
      if (!saved) props.setProperty(key, to.getId());
      const rows = {};
      BACKUP_TABS.concat(BACKUP_ALSO.filter((tab) => filledTab(owner, tab))).forEach((tab) => {
        const source = from.getSheetByName(tab);
        if (!source) throw new Error(`${owner}'s sheet has no ${tab} tab to back up`);
        const name = `${tab} ${day}`;
        if (!to.getSheetByName(name)) source.copyTo(to).setName(name);
        rows[tab] = to.getSheetByName(name).getLastRow();
        if (rows[tab] < (BACKUP_ALSO.indexOf(tab) < 0 ? 2 : 1)) throw new Error(`${owner}'s ${tab} backup came out empty`);
        // Only after today's copy is safely there.
        to.getSheets().map((s) => s.getName()).filter((n) => n.startsWith(`${tab} `) && /^\d{4}-\d\d-\d\d$/.test(n.slice(tab.length + 1)))
          .sort().slice(0, -BACKUP_DAYS).forEach((old) => to.deleteSheet(to.getSheetByName(old)));
      });
      return { owner, rows };
    });
    return { backups };
  },

  list() {
    const hit = CacheService.getScriptCache().get("list");
    return hit ? JSON.parse(hit) : freshList();
  },

  // Steps an order back one stage, for a mis-tap within UNDO_HOURS: Paid ->
  // Awaiting payment (copies back in the box), Sold -> Paid (back from Sold
  // to Pulled), Cancelled -> where it was before.
  undo(req) {
    const { order, update } = findOrder(req.owner, req.id);
    const when = order.status === PAID ? order.paid : order.closed;
    if (!when || Date.now() - new Date(when).getTime() > UNDO_HOURS * 60 * 60 * 1000) {
      throw new Error(`Only changes from the last ${UNDO_HOURS} hours can be undone`);
    }
    const inv = readInventory(req.owner);
    if (order.status === PAID) {
      order.pulls.forEach((p) => {
        const pullInv = p.pullOwner ? readInventory(p.pullOwner) : inv;
        const row = rowOf(pullInv.rows, order, p);
        if (row && order.pulledOn && row.pulled >= p.qty) pullInv.add(row, "Pulled", -p.qty);
      });
      update({ "Status": AWAITING, "Location": "", "Inventory row": "", "Paid": "", "Pulled on": "" });
    } else if (order.status === SOLD) {
      pulledRows(inv, order, "sold").forEach(({ row, qty, inv: pi }) => {
        pi.add(row, "Sold", -qty);
        pi.add(row, "Pulled", qty);
      });
      update({ "Status": PAID, "Closed": "", "Pulled on": order.pulledOn ? new Date(order.pulledOn) : new Date() });
    } else if (order.status === RETURNING) {
      update({ "Status": PAID, "Closed": "" });  // its copies never went back
    } else if (order.status === CANCELLED && order.pulls.length) {
      // Restore PAID status only. Pulled is not restored because we can't
      // distinguish "cancelled before pull" from "cancelled after pull" once
      // both end up with Pulled=0. Use confirmPull again if needed.
      update({ "Status": PAID, "Closed": "" });
    } else if (order.status === CANCELLED) {
      update({ "Status": AWAITING, "Closed": "" });
    } else {
      throw new Error(`Nothing to undo on an order that's ${order.status}`);
    }
    return {};
  },

  // Several paid orders dropped off together. Every one is checked before
  // any changes, including two orders that pulled from the same row.
  // Orders where Pulled < qty are skipped (not yet confirmed) so auto-dropoff
  // can process confirmed orders even when others are still unconfirmed.
  droppedOffMany(req) {
    const found = (req.orders || []).map((o) => Object.assign({ owner: o.owner }, findOrder(o.owner, o.id)));
    if (!found.length) throw new Error("No orders picked");
    const invs = {};
    const toProcess = found.filter(({ owner, order }) => {
      if (order.status !== PAID) throw new Error(`${order.name} is ${order.status}, not ${PAID}`);
      if (!order.pulledOn || order.short) return false;
      const inv = invs[owner] || (invs[owner] = readInventory(owner));
      return order.pulls.length > 0 && order.pulls.every((p) => {
        const pullInv = p.pullOwner ? (invs[p.pullOwner] || (invs[p.pullOwner] = readInventory(p.pullOwner))) : inv;
        const row = rowOf(pullInv.rows, order, p);
        return row && row.pulled >= p.qty;
      });
    });
    if (!toProcess.length) throw new Error("No orders have been confirmed as pulled yet — use Confirm Pull first");
    const need = new Map();
    const plans = toProcess.map(({ owner, order }) => {
      const inv = invs[owner];
      const rows = pulledRows(inv, order);
      rows.forEach(({ row, qty }) => need.set(row, (need.get(row) || 0) + qty));
      return { rows };
    });
    for (const [row, qty] of need) {
      if (row.pulled < qty) throw new Error(`Pulled is only ${row.pulled} at ${row.location} — fix Sold/Pulled by hand`);
    }
    plans.forEach(({ rows }) => rows.forEach(({ row, qty, inv: pi }) => {
      pi.add(row, "Pulled", -qty);
      pi.add(row, "Sold", qty);
    }));
    const closed = new Date();
    toProcess.forEach(({ update }) => update({ "Status": SOLD, "Closed": closed }));
    return {};
  },

  // Deletes a cancelled order's row from the Orders tab. One that came
  // from a "Looks sold?" listing drop leaves that drop dismissed, so it
  // doesn't come back asking.
  remove(req) {
    const { order, sheet } = findOrder(req.owner, req.id);
    if (order.status !== CANCELLED) throw new Error(`Only cancelled orders can be deleted (this one is ${order.status})`);
    if (order.source) {
      const dismissed = readDismissed();
      // Marked as from a deleted order, so it isn't offered as a "Not a sale"
      // to undo.
      dismissed[order.source] = { at: new Date().toISOString(), deleted: true };
      PropertiesService.getScriptProperties().setProperty("DISMISSED", JSON.stringify(dismissed));
    }
    removeLines(req.owner, sheet, [order.sheetRow]);
    return {};
  },

  // "Not a sale" for a listing drop the dashboard flagged (its id).
  dismiss(req) {
    if (!req.source) throw new Error("Missing which listing drop to dismiss");
    const dismissed = readDismissed();
    dismissed[req.source] = new Date().toISOString();
    PropertiesService.getScriptProperties().setProperty("DISMISSED", JSON.stringify(dismissed));
    return {};
  },

  // Brings back a listing drop answered "Not a sale" by mistake, within
  // UNDO_HOURS, so it shows as "Looks sold?" again.
  undismiss(req) {
    const dismissed = readDismissed();
    const when = dismissed[req.source];
    if (!when || typeof when !== "string") throw new Error("That listing isn't marked Not a sale");
    if (Date.now() - new Date(when).getTime() > UNDO_HOURS * 60 * 60 * 1000) {
      throw new Error(`Only answers from the last ${UNDO_HOURS} hours can be undone`);
    }
    delete dismissed[req.source];
    PropertiesService.getScriptProperties().setProperty("DISMISSED", JSON.stringify(dismissed));
    return {};
  },

  // Which printing of a card is the play copy kept back from sale.
  keep(req) {
    if (KEEP_ONE_OWNERS.indexOf(req.owner) < 0) throw new Error(`${req.owner}'s cards don't keep a play copy`);
    const inv = readInventory(req.owner);
    const row = inv.rows.find((r) => r.scryfallId === String(req.scryfallId) && r.finish === String(req.finish));
    if (!row) throw new Error(`That printing isn't in ${req.owner}'s Inventory`);
    if (isSecretLair(row.setName)) throw new Error("Secret Lair copies are kept anyway — pick a regular printing as the play copy");
    const sheet = playCopiesSheet(req.owner);
    const values = sheet.getDataRange().getValues();
    const name = cardKey(row.name);
    const at = values.findIndex((r, i) => i > 0 && cardKey(r[0]) === name);
    const line = [row.name, row.scryfallId, row.finish, row.setName, new Date()];
    if (at > 0) sheet.getRange(at + 1, 1, 1, line.length).setValues([line]);
    else sheet.appendRow(line);
    return {};
  },

  // Fixes a card logged as foil that isn't, or the other way round: flips the
  // Foil cell on every row of this printing. Refused once any copy has a sale
  // against it, since that sale was recorded under the old finish.
  changeFinish(req) {
    const from = String(req.from);
    if (from !== "foil" && from !== "normal") throw new Error("Only foil and non-foil can be swapped");
    const to = from === "foil" ? "normal" : "foil";
    const inv = readInventory(req.owner);
    const rows = inv.rows.filter((r) => r.scryfallId === String(req.scryfallId) && r.finish === from);
    if (!rows.length) throw new Error(`No ${from} copy of that printing in ${req.owner}'s Inventory`);
    if (rows.some((r) => r.sold || r.pulled)) throw new Error("Some copies are already sold or pulled — edit the sheet by hand");
    const open = readOrders(req.owner).orders.some((o) =>
      o.scryfallId === String(req.scryfallId) && o.finish === from && (o.status === AWAITING || o.status === PAID));
    if (open) throw new Error("This card has an open order — finish or cancel it first");
    if (new Set(rows.map((r) => r.condition)).size > 1) throw new Error("Copies are in different conditions — edit the sheet by hand");
    const table = inventoryTable(req.owner);
    const col = columnsOf(table.headers, ["Foil"], INVENTORY_TAB)["Foil"];
    const id = columnsOf(table.headers, ["Scryfall ID"], INVENTORY_TAB)["Scryfall ID"];
    setCells(req.owner, table.sheet, rows.map((r) => ({ row: r.row, key: [id, r.scryfallId], cells: [[col, table.values[r.row - 1][col], to]] })));
    return { changed: rows.reduce((n, r) => n + (r.inBox || 0), 0), to };
  },

  // Inventory rows holding this printing with copies still in the box.
  locations(req) {
    return { locations: locationsOf(stockBooks().find((b) => b.owner === req.owner).inv, req.scryfallId, req.finish, "left", conditionCode(req.condition, "")) };
  },

  // All in-box locations for a card across every owner's inventory.
  // Also returns the full owners list so the dashboard can offer external
  // fulfilment attribution when no alternatives exist.
  findAlternatives(req) {
    const result = [];
    const owners = [];
    const books = stockBooks([], req.id);
    for (const owner of Object.keys(SHEET_PROPERTIES)) {
      if (!sheetIdFor(owner)) continue;
      owners.push(owner);
      const locs = locationsOf(books.find((b) => b.owner === owner).inv, req.scryfallId, req.finish, "free");
      if (locs.length) result.push({ owner, locations: locs });
    }
    return { alternatives: result, owners };
  },

  // Close a Paid order fulfilled by an external (untracked) card.
  // Marks original inventory as missing, then:
  //   same owner  → droppedOff normally (inventory adjusted, order → Sold)
  //   cross-owner → cancel original, create Sold order in providingOwner's sheet
  // Also handles Awaiting orders (TCGMP matched but no copy in inventory).
  fulfillExternal(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== PAID && order.status !== AWAITING) {
      throw new Error(`Can only fulfil a Paid or Awaiting order (this one is ${order.status})`);
    }
    const providingOwner = req.providingOwner || req.owner;
    const inv = readInventory(req.owner);
    // Unwind confirmed pulls on the original inventory row (card is missing).
    // Skipped when the pull was never confirmed.
    if (order.pulls.length) {
      order.pulls.forEach((p) => {
        const pullInv = p.pullOwner ? readInventory(p.pullOwner) : inv;
        const row = rowOf(pullInv.rows, order, p);
        if (row && order.pulledOn && row.pulled >= p.qty) {
          pullInv.add(row, "Pulled", -p.qty);
          pullInv.add(row, "Sold", p.qty);
        }
      });
    }
    const now = new Date();
    if (providingOwner === req.owner) {
      const fields = { "Status": SOLD, "Closed": now };
      if (order.status === AWAITING) fields["Paid"] = now;
      update(fields);
      return { order: findOrder(req.owner, req.id).order };
    }
    // Cross-owner: cancel original, create a new already-Sold order in the
    // providing owner's sheet (no inventory row — card came from outside tracked stock).
    update({ "Status": CANCELLED, "Location": "", "Inventory row": "", "Closed": now });
    const newId = freshId();
    const newVals = {
      "Order": newId, "Status": SOLD,
      "Card": order.name, "Set": order.set, "Finish": order.finish,
      "Scryfall ID": order.scryfallId, "Qty": order.qty,
      "Price (USD)": order.price !== null ? order.price : "",
      "Location": "", "Inventory row": "",
      "Offered": order.offered ? new Date(order.offered) : now,
      "Paid": order.paid ? new Date(order.paid) : now, "Closed": now,
      "Type": order.type, "Source": order.source || "", "TCGMP order": order.tcgmp || "",
    };
    addLines(providingOwner, ordersSheet(providingOwner), [ORDER_HEADERS.map((h) => newVals[h] !== undefined ? newVals[h] : "")]);
    return { order: findOrder(providingOwner, newId).order };
  },

  // Swap a pull from one slot/owner to another on a Paid order.
  // Pull already confirmed: the original copy is marked Sold (missing — out of
  //   inventory, no revenue) and the new one Pulled.
  // Not confirmed yet: only the order changes; confirmPull moves the stock.
  // For same-owner: updates the order's Location/Inventory row in place.
  // For cross-owner: cancels the original order and creates a new Paid order
  //   in the new owner's sheet, so revenue goes to whoever provides the card.
  reassignPull(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== PAID) throw new Error("Can only reassign pulls on a Paid order");
    const fromOwner = req.fromOwner || req.owner;
    const toOwner = req.toOwner || req.owner;
    // fromRow is null when the original order had no tracked inventory row.
    const hasOldPull = req.fromRow != null;
    const ownerOf = (p) => p.pullOwner || req.owner;
    const pullIdx = hasOldPull ? order.pulls.findIndex((p) => p.row === req.fromRow && ownerOf(p) === fromOwner) : -1;
    if (hasOldPull && pullIdx < 0) throw new Error(`Pull from row ${req.fromRow} not found on this order`);
    const oldPull = hasOldPull ? order.pulls[pullIdx] : null;
    const qty = oldPull ? oldPull.qty : order.short;
    if (!qty) throw new Error("This order already has all its copies");
    if (order.pulls.some((p) => p.row === req.toRow && ownerOf(p) === toOwner)) {
      throw new Error("This order already takes copies from that slot — pick another");
    }
    // A copy to make up an order that has others already comes along as the
    // other owner's, on the same order.
    const joins = !hasOldPull && order.pulls.length > 0;
    if (toOwner !== req.owner && order.pulls.length > 1 && !joins) {
      throw new Error("This order's copies come from several slots — it can't move to another owner in part");
    }

    // Check both rows before changing either, so a refusal changes nothing.
    const wasPulled = !!(oldPull && order.pulledOn);
    const toInv = stockBooks([], order.id).find((b) => b.owner === toOwner).inv;
    const toRow = toInv.rows.find((r) => r.row === req.toRow);
    if (!toRow) throw new Error(`Row ${req.toRow} not found in ${toOwner}'s inventory`);
    if (toRow.scryfallId !== order.scryfallId || toRow.finish !== order.finish) {
      throw new Error("That Inventory row no longer holds this card — reload and pick again");
    }
    if (toRow.free < qty) throw new Error(`Only ${toRow.free} free at ${toRow.location}`);
    if (wasPulled) {
      const fromInv = fromOwner === toOwner ? toInv : readInventory(fromOwner);
      const fromRow = rowOf(fromInv.rows, order, oldPull);
      if (!fromRow) throw new Error(`Row ${req.fromRow} not found in ${fromOwner}'s inventory`);
      if (fromRow.pulled < qty) throw new Error(`Pulled is only ${fromRow.pulled} at ${fromRow.location} — fix Sold/Pulled by hand`);
      fromInv.add(fromRow, "Pulled", -qty);
      fromInv.add(fromRow, "Sold", qty);
      toInv.add(toRow, "Pulled", qty);
    }
    if (toOwner === req.owner || joins) {
      // Same owner: update the order's pull in place.
      const newPull = { row: toRow.row, location: toRow.location, qty, pullOwner: toOwner };
      update(pullsColumns(oldPull ? order.pulls.map((p, i) => (i === pullIdx ? newPull : p)) : order.pulls.concat(newPull), req.owner, order.qty));
      return { order: findOrder(req.owner, req.id).order };
    }
    // Cross-owner: cancel original order (clear Location/Inventory row so undo
    // won't attempt to restore inventory that's already been adjusted above).
    update({ "Status": CANCELLED, "Location": "", "Inventory row": "", "Closed": new Date(), "Pulled on": "" });
    // Create a new Paid order in the new owner's sheet — revenue goes to them.
    const newId = freshId();
    const newVals = {
      "Order": newId, "Status": PAID,
      "Card": order.name, "Set": order.set, "Finish": order.finish,
      "Scryfall ID": order.scryfallId, "Qty": order.qty,
      "Price (USD)": order.price !== null ? order.price : "",
      "Location": toRow.location, "Inventory row": toRow.row,
      "Offered": order.offered ? new Date(order.offered) : new Date(),
      "Paid": new Date(), "Closed": "",
      "Type": order.type, "Source": order.source || "", "TCGMP order": order.tcgmp || "",
      "Pulled on": wasPulled ? new Date() : "",
    };
    addLines(toOwner, ordersSheet(toOwner), [ORDER_HEADERS.map((h) => newVals[h] !== undefined ? newVals[h] : "")]);
    return { order: findOrder(toOwner, newId).order };
  },

  // Brings TCGMP's paid, not yet dropped off orders (req.orders, from
  // docs/tcgmp_orders.json) into the sheets. Without req.apply it only says
  // what it would do. req.all says these are all of the open ones, so a hold
  // for any other order is over. req.closed says they're long finished, so none
  // needs a copy held.
  tcgmpSync(req) {
    return { tcgmp: tcgmpSync(req.orders || [], !!req.apply, req.picks || {}, !!req.all, !!req.closed) };
  },

  // Marks an order's copies as physically pulled from the box. Called once
  // the user has the cards in hand; only then does Pulled increment and
  // droppedOffMany / auto-dropoff can proceed.
  confirmPull(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== PAID) throw new Error(`Order is ${order.status}, not ${PAID}`);
    if (!order.pulls.length) throw new Error("This order has no inventory row assigned — assign one first");
    // Pulled is a total per row, so only the order itself can say whether its
    // own copies are in it: a second tap would count them out twice.
    if (order.pulledOn) throw new Error("This order's pull is already confirmed");
    if (order.short) throw new Error(`This order still needs ${order.short} more ${order.short === 1 ? "copy" : "copies"} — pick another slot first`);
    const inv = readInventory(req.owner);
    pulledRows(inv, order, "inBox").forEach(({ row, qty, inv: pi }) => pi.add(row, "Pulled", qty));
    update({ "Pulled on": new Date() });
    return { order: findOrder(req.owner, req.id).order };
  },

  // A copy that isn't in the slot an order points at: it leaves stock at once
  // and goes on the Missing tab, and the order stays open for another copy.
  // The order's other copies are unconfirmed, so its pull is checked again.
  missing(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== PAID) throw new Error(`Order is ${order.status}, not ${PAID}`);
    const from = req.fromOwner || req.owner;
    const at = order.pulls.findIndex((p) => p.row === Number(req.fromRow) && (p.pullOwner || req.owner) === from);
    if (at < 0) throw new Error("This order doesn't take a copy from that slot — reload and try again");
    const lost = Number(req.qty) || order.pulls[at].qty;
    if (!Number.isInteger(lost) || lost < 1 || lost > order.pulls[at].qty) throw new Error("That's more copies than this order takes from there");
    const wasPulled = !!order.pulledOn;
    pulledRows(readInventory(req.owner), order, wasPulled ? "pulled" : "inBox").forEach(({ row, qty, inv }, i) => {
      const delta = (i === at ? lost : 0) - (wasPulled ? qty : 0);
      if (delta) inv.add(row, "Pulled", delta);
    });
    const sheet = missingSheet(from);
    const values = { "Line": freshId(), "Card": order.name, "Set": order.set, "Finish": order.finish, "Scryfall ID": order.scryfallId,
      "Qty": lost, "Location": order.pulls[at].location, "Inventory row": req.fromRow, "Order": order.id, "Missing since": new Date(), "Found": "" };
    addLines(from, sheet, [MISSING_HEADERS.map((h) => values[h])]);
    const left = order.pulls.map((p, i) => (i === at ? Object.assign({}, p, { qty: p.qty - lost }) : p)).filter((p) => p.qty);
    update(Object.assign({ "Pulled on": "" }, pullsColumns(left, req.owner, order.qty)));
    return {};
  },

  // A missing copy turned up and is back in its slot.
  found(req) {
    const line = readMissing(req.owner).find((l) => l.line === String(req.line));
    if (!line) throw new Error("That card isn't marked missing any more");
    const inv = readInventory(req.owner);
    const row = rowOf(inv.rows, line, line);
    if (!row || row.pulled < line.qty) {
      throw new Error(`Inventory row ${line.row} no longer holds this card at ${line.location} — fix Pulled by hand`);
    }
    inv.add(row, "Pulled", -line.qty);
    setCells(req.owner, missingSheet(req.owner), [{ row: line.sheetRow, key: [0, line.line], cells: [[MISSING_HEADERS.indexOf("Found"), "", new Date()]] }]);
    return {};
  },

  // The copies of an order cancelled after pulling are back where they were.
  backInSlot(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== RETURNING) throw new Error(`Order is ${order.status}, not waiting to be put back`);
    pulledRows(readInventory(req.owner), order).forEach(({ row, qty, inv }) => inv.add(row, "Pulled", -qty));
    update({ "Status": CANCELLED, "Pulled on": "" });
    return {};
  },

  offer(req) {
    const qty = Number(req.qty);
    if (!Number.isInteger(qty) || qty < 1) throw new Error("Quantity must be a whole number of at least 1");
    if (!req.scryfallId || !req.finish) throw new Error("Missing card details");
    const type = req.type || "WTB";
    if (ORDER_TYPES.indexOf(type) < 0) throw new Error(`Unknown order type "${type}"`);
    const sheet = ordersSheet(req.owner);
    // One order per flagged listing drop, even if "record" is tapped twice —
    // checked across both sheets, since either owner's copy can be picked.
    const owners = Object.keys(SHEET_PROPERTIES).filter(sheetIdFor);
    if (req.source && owners.some((o) => readOrders(o).orders.some((order) => order.source === req.source))) {
      throw new Error("That sale is already recorded");
    }
    if (!req.source) checkFree(req.owner, { name: req.name, scryfallId: req.scryfallId, finish: req.finish, condition: conditionCode(req.condition, "") }, qty);
    const id = freshId();
    const values = {
      "Order": id, "Status": AWAITING, "Card": req.name || "", "Set": req.set || "", "Finish": req.finish,
      "Scryfall ID": req.scryfallId, "Qty": qty, "Price (USD)": Number(req.price) || "", "Location": "",
      "Inventory row": "", "Offered": new Date(), "Paid": "", "Closed": "", "Type": type, "Source": req.source || "", "TCGMP order": "",
      "Condition": conditionCode(req.condition, ""),
    };
    addLines(req.owner, sheet, [ORDER_HEADERS.map((h) => values[h] !== undefined ? values[h] : "")]);
    return { order: findOrder(req.owner, id).order };
  },

  // req.picks: [{row, qty}] adding up to the order's quantity, since the
  // copies can come from several box locations. (Older dashboards send
  // req.row alone, meaning every copy from that row.)
  paid(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== AWAITING) throw new Error(`Order is ${order.status}, not ${AWAITING}`);
    const picks = (req.picks || [{ row: req.row, qty: order.qty }]).map((p) => ({ row: Number(p.row), qty: Number(p.qty) }));
    if (picks.some((p) => !Number.isInteger(p.qty) || p.qty < 1)) throw new Error("Each location needs a whole number of copies");
    if (new Set(picks.map((p) => p.row)).size !== picks.length) throw new Error("The same row was picked twice");
    const total = picks.reduce((n, p) => n + p.qty, 0);
    if (total !== order.qty) throw new Error(`Picked ${total} of the ${order.qty} copies`);

    // Check every row before changing any, so a bad pick changes nothing.
    const inv = stockBooks().find((b) => b.owner === req.owner).inv;
    const rows = picks.map((p) => {
      const row = inv.rows.find((r) => r.row === p.row);
      if (!row || row.scryfallId !== order.scryfallId || row.finish !== order.finish) {
        throw new Error("An Inventory row no longer holds this card — reload and pick again");
      }
      if (row.left < p.qty) throw new Error(`Only ${row.left} free at ${row.location}`);
      return row;
    });
    // checkFree runs at listing time (record step); by the time a card is
    // being pulled, the sale is committed and fulfillment should not block.
    update(Object.assign({ "Status": PAID, "Paid": new Date() }, pullsColumns(picks.map((p, i) => ({ row: p.row, location: rows[i].location, qty: p.qty })), req.owner, order.qty)));
    return { order: findOrder(req.owner, req.id).order };
  },

  droppedOff(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== PAID) throw new Error(`Order is ${order.status}, not ${PAID}`);
    if (order.pulls.length && !order.pulledOn) throw new Error("Confirm the pull first");
    const inv = readInventory(req.owner);
    pulledRows(inv, order).forEach(({ row, qty, inv: pi }) => {
      pi.add(row, "Pulled", -qty);
      pi.add(row, "Sold", qty);
    });
    update({ "Status": SOLD, "Closed": new Date() });
    return { order: findOrder(req.owner, req.id).order };
  },

  // Where the next batch goes and what's been logged, for each sheet.
  intakeStatus() {
    return { intake: intakeStatusAll() };
  },

  // A ManaBox CSV export, parsed by the dashboard: req.rows (see
  // cleanIntakeRows) logged behind req.location in req.owner's Inventory.
  intake(req) {
    const owners = Object.keys(SHEET_PROPERTIES).filter(sheetIdFor);
    if (owners.indexOf(req.owner) < 0) throw new Error(`No sheet set up for ${req.owner}`);
    const location = String(req.location || "").trim().toUpperCase();
    if (!SLOT_PATTERN.test(location)) throw new Error(`"${req.location}" isn't a slot like B01-10`);
    const rows = cleanIntakeRows(req.rows);
    const cards = rows.reduce((n, r) => n + r.qty, 0);

    const fingerprint = checkNotLogged(req, rows, cards);
    const inv = inventoryTable(req.owner);
    const batch = { location, today: Utilities.formatDate(new Date(), inv.timeZone, "yyyy-MM-dd") };
    const first = appendInventory(req.owner, inv, rows, batch);

    const id = freshId();
    const added = Array.from(new Set(rows.map((r) => r.added).filter(Boolean)));
    addLines(req.owner, intakeLogSheet(req.owner), [[id, new Date(), location, cards, rows.length, first, added.join(" "), fingerprint, ""]]);
    return { logged: { batch: id, owner: req.owner, location, cards, rows: rows.length, firstRow: first }, intake: intakeStatusAll() };
  },

  // How many slots one box holds, changeable at any time, but never fewer
  // than are already used in it.
  setBoxSlots(req) {
    const box = String(req.box || "").trim().toUpperCase();
    const slots = Number(req.slots);
    if (!BOX_PATTERN.test(box)) throw new Error(`"${req.box}" isn't a box like B02`);
    if (!Number.isInteger(slots) || slots < 1 || slots > MAX_SLOTS) throw new Error(`Slots must be a whole number from 1 to ${MAX_SLOTS}`);
    const used = highestSlotIn(usedSlots(inventoryTable(req.owner)), box);
    if (slots < used) throw new Error(`${box} already has cards up to slot ${used} — move that batch to the next box first`);
    saveBoxSlots(req.owner, box, slots);
    return { intake: intakeStatusAll() };
  },

  // Moves the latest batch across a box boundary and records what that says
  // about the box: it didn't fit (-> the next box's first slot, and its old
  // box holds one fewer), or the previous box had room after all (-> its
  // next slot). Only while it's the highest slot, holds just this batch, and
  // none of it is sold or pulled.
  refitBatch(req) {
    const log = readIntakeLog(req.owner);
    const live = slotBatches(log);
    const e = live[live.length - 1];
    if (!e || e.batch !== String(req.batch)) throw new Error("Only the latest batch can be moved");
    const inv = inventoryTable(req.owner);
    const plan = refitPlan(usedSlots(inv), e);
    if (!plan) throw new Error("Only a batch in the last slot used can move to another box");
    const col = columnsOf(inv.headers, ["Location", "Sold", "Pulled"], INVENTORY_TAB);
    const rows = [];
    for (let row = e.firstRow; row < e.firstRow + e.rows; row++) {
      const r = inv.values[row - 1] || [];
      if (String(r[col["Location"]]).trim().toUpperCase() !== e.location) throw new Error("This batch's rows have changed since — fix it by hand");
      if (Number(r[col["Sold"]]) || Number(r[col["Pulled"]])) throw new Error("Some of these cards are already sold or pulled — fix it by hand");
      rows.push(row);
    }
    const sharing = inv.values.some((r, i) => i > 0 && rows.indexOf(i + 1) < 0 && String(r[col["Location"]]).trim().toUpperCase() === e.location);
    if (sharing) throw new Error(`${e.location} holds other cards too — move them by hand`);
    setCells(req.owner, inv.sheet, rows.map((row) => ({ row, key: null, cells: [[col["Location"], e.location, plan.to]] })));
    setCells(req.owner, log.sheet, [{ row: e.sheetRow, key: [log.col["Batch"], e.batch], cells: [[log.col["Location"], e.location, plan.to]] }]);
    saveBoxSlots(req.owner, plan.box, plan.slots);
    return { moved: { batch: e.batch, from: e.location, to: plan.to, cards: e.cards, box: plan.box, slots: plan.slots }, intake: intakeStatusAll() };
  },

  // Takes the latest batch back out, for a wrong sheet or slot — only
  // within UNDO_HOURS, while it's still the last thing on Inventory and
  // none of its cards have been sold or pulled.
  undoIntake(req) {
    const log = readIntakeLog(req.owner);
    const live = slotBatches(log);
    const e = live[live.length - 1];
    if (!e || e.batch !== String(req.batch)) throw new Error("Only the latest batch can be undone");
    if (Date.now() - new Date(e.logged).getTime() > UNDO_HOURS * 60 * 60 * 1000) {
      throw new Error(`Only batches from the last ${UNDO_HOURS} hours can be undone`);
    }
    const inv = inventoryTable(req.owner);
    const col = columnsOf(inv.headers, ["Location", "Sold", "Pulled"], INVENTORY_TAB);
    if (lastFilledRow(inv) !== e.firstRow + e.rows - 1) throw new Error("Rows were added below this batch since — fix it by hand");
    for (let row = e.firstRow; row < e.firstRow + e.rows; row++) {
      const r = inv.values[row - 1];
      if (String(r[col["Location"]]).trim().toUpperCase() !== e.location) throw new Error("This batch's rows have changed since — fix it by hand");
      if (Number(r[col["Sold"]]) || Number(r[col["Pulled"]])) throw new Error("Some of these cards are already sold or pulled — fix it by hand");
    }
    unlogBatch(req.owner, log, inv, e);
    return { intake: intakeStatusAll() };
  },

  // What a decklist would take out: which copy from which slot, and what
  // isn't in the box. Changes nothing.
  deckPreview(req) {
    return { plan: deckPlan(deckOwner(req.owner), wantedCards(req)) };
  },

  // Takes a decklist's cards out of the boxes into a deck (whatever of it is
  // in the box). req.force adds to a deck that already has cards out.
  deckTake(req) {
    const owner = deckOwner(req.owner);
    const name = deckName(owner, req.deck);
    checkNewDeck(owner, name, req.force);
    const plan = deckPlan(owner, wantedCards(req));
    if (!plan.picks.length) throw new Error("None of these cards are in the boxes");
    const inv = readInventory(owner);
    inv.addAll(plan.picks.map((p) => [inv.rows.find((r) => r.row === p.row), "Pulled", p.qty]));
    appendDeckLines(owner, name, plan.picks);
    return { taken: Object.assign({ deck: name }, plan) };
  },

  // A deck whose cards were never logged: adds them to Inventory already out,
  // in the deck. req.rows as for intake (a ManaBox CSV).
  deckAdd(req) {
    const owner = deckOwner(req.owner);
    const name = deckName(owner, req.deck);
    const rows = cleanIntakeRows(req.rows);
    const cards = rows.reduce((n, r) => n + r.qty, 0);
    const fingerprint = checkNotLogged(req, rows, cards);
    checkNewDeck(owner, name, req.force);
    const inv = inventoryTable(owner);
    const location = deckLocation(name);
    const batch = { location, today: Utilities.formatDate(new Date(), inv.timeZone, "yyyy-MM-dd") };
    const first = appendInventory(req.owner, inv, rows, batch);
    const pulled = columnsOf(inv.headers, ["Pulled"], INVENTORY_TAB)["Pulled"];
    inv.sheet.getRange(first, pulled + 1, rows.length, 1).setValues(rows.map((r) => [r.qty]));
    appendDeckLines(owner, name, rows.map((r, i) => ({
      name: r.name, set: r.setName, finish: r.foil, scryfallId: r.scryfallId, qty: r.qty, row: first + i,
      location, price: r.price, unboxed: true,
    })));
    const id = freshId();
    const added = Array.from(new Set(rows.map((r) => r.added).filter(Boolean)));
    addLines(owner, intakeLogSheet(owner), [[id, new Date(), location, cards, rows.length, first, added.join(" "), fingerprint, ""]]);
    return { added: { batch: id, deck: name, cards } };
  },

  // Takes a just-added deck back out of the sheet (a wrong file): within
  // UNDO_HOURS, while its rows are still the last on Inventory and all still
  // in the deck.
  deckUndoAdd(req) {
    const owner = deckOwner(req.owner);
    const log = readIntakeLog(owner);
    const e = liveBatches(log).find((b) => b.batch === String(req.batch));
    if (!e || SLOT_PATTERN.test(e.location)) throw new Error("That deck can't be undone any more");
    if (Date.now() - new Date(e.logged).getTime() > UNDO_HOURS * 60 * 60 * 1000) {
      throw new Error(`Only decks added in the last ${UNDO_HOURS} hours can be undone`);
    }
    const inv = inventoryTable(owner);
    if (lastFilledRow(inv) !== e.firstRow + e.rows - 1) throw new Error("Rows were added below this deck since — return its cards instead");
    const col = columnsOf(inv.headers, ["Location", "Sold", "Pulled", "Qty"], INVENTORY_TAB);
    for (let row = e.firstRow; row < e.firstRow + e.rows; row++) {
      const r = inv.values[row - 1];
      if (String(r[col["Location"]]).trim() !== e.location || Number(r[col["Sold"]]) || Number(r[col["Pulled"]]) !== Number(r[col["Qty"]])) {
        throw new Error("Some of this deck's cards have moved since — return them instead");
      }
    }
    const decks = readDecks(owner);
    if (decks.sheet) removeLines(owner, decks.sheet, decks.lines.filter((l) => l.row >= e.firstRow && l.row < e.firstRow + e.rows).map((l) => l.sheetRow));
    unlogBatch(owner, log, inv, e);
    return {};
  },

  // Puts a deck's cards back: all of them, or just req.lines. The deck is
  // named by req.deck, or by any one of its lines (req.line).
  deckReturn(req) {
    const owner = deckOwner(req.owner);
    const lines = readDecks(owner).lines;
    const named = req.line ? (lines.find((l) => l.line === String(req.line)) || {}).deck : String(req.deck || "");
    const only = req.lines && new Set(req.lines.map(String));
    const back = lines.filter((l) => l.deck === named && (!only || only.has(l.line)));
    if (!back.length) throw new Error("Those cards aren't in the deck any more");
    const list = returnCards(owner, named, back, true);
    return { returned: { deck: named, cards: list.reduce((n, c) => n + c.qty, 0), list } };
  },

  // Swaps cards in a deck: req.out (a decklist) goes back to the boxes and
  // req.in comes out of them. The preview changes nothing.
  deckSwapPreview(req) {
    const s = swapPlan(req);
    return { swap: Object.assign({ deck: s.name, back: s.out.length ? returnCards(s.owner, s.name, s.out, false) : [] }, s.plan) };
  },

  deckSwap(req) {
    const s = swapPlan(req);
    if (!s.out.length && !s.plan.picks.length) throw new Error("None of these cards are in the boxes");
    const back = s.out.length ? returnCards(s.owner, s.name, s.out, true) : [];
    if (s.plan.picks.length) {
      const inv = readInventory(s.owner);
      inv.addAll(s.plan.picks.map((p) => [inv.rows.find((r) => r.row === p.row), "Pulled", p.qty]));
      appendDeckLines(s.owner, s.name, s.plan.picks);
    }
    return { swapped: Object.assign({ deck: s.name, back }, s.plan) };
  },

  cancel(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status === PAID && order.pulledOn && order.pulls.length && req.toPutBack) {
      update({ "Status": RETURNING, "Closed": new Date() });
      return { order: findOrder(req.owner, req.id).order };
    }
    if (order.status === PAID) {
      const inv = readInventory(req.owner);
      order.pulls.forEach((p) => {
        const pullInv = p.pullOwner ? readInventory(p.pullOwner) : inv;
        const row = rowOf(pullInv.rows, order, p);
        if (row && order.pulledOn && row.pulled >= p.qty) pullInv.add(row, "Pulled", -p.qty);
      });
    } else if (order.status !== AWAITING) {
      throw new Error(`Order is already ${order.status}`);
    }
    update({ "Status": CANCELLED, "Closed": new Date(), "Pulled on": "" });
    return { order: findOrder(req.owner, req.id).order };
  },

  // Cancel a Paid order whose physically-pulled card will be rescanned into
  // a new inventory location rather than returned to its original slot.
  // The original inventory row is marked Sold (copy has left that location);
  // the user then rescans the card through intake to add it at a new location.
  cancelAndRescan(req) {
    const { order, update } = findOrder(req.owner, req.id);
    if (order.status !== PAID && order.status !== RETURNING) throw new Error(`Order is ${order.status}, not ${PAID}`);
    if (!order.pulls.length) throw new Error("This order has no inventory row — use cancel instead");
    const inv = readInventory(req.owner);
    order.pulls.forEach((p) => {
      const pullInv = p.pullOwner ? readInventory(p.pullOwner) : inv;
      const row = rowOf(pullInv.rows, order, p);
      if (!row) return;
      if (order.pulledOn && row.pulled >= p.qty) pullInv.add(row, "Pulled", -p.qty);
      pullInv.add(row, "Sold", p.qty);
    });
    update({ "Status": CANCELLED, "Closed": new Date(), "Pulled on": "" });
    return { order: findOrder(req.owner, req.id).order };
  },
};

// What a swap moves: the deck lines (or part of one) going back, and the
// copies to pull for the cards going in.
function swapPlan(req) {
  const owner = deckOwner(req.owner);
  const name = deckName(owner, req.deck);
  const inDeck = readDecks(owner).lines.filter((l) => l.deck === name);
  if (!inDeck.length) {
    const names = decksOf(owner).map((d) => d.name);
    throw new Error(`No deck called ${name} has cards out${names.length ? ` — you have ${names.join(", ")}` : ""}`);
  }
  const outText = String(req.out || "").trim();
  const inText = String(req.in || "").trim();
  if (!outText && !inText) throw new Error("Say which cards to swap");
  const out = [];
  const left = new Map(inDeck.map((l) => [l.line, l.qty]));
  (outText ? parseDeckList(outText) : []).forEach((w) => {
    let need = w.qty;
    inDeck.filter((l) => frontName(l.name) === frontName(w.name) && (!w.foil || l.finish === w.foil)).forEach((l) => {
      const n = Math.min(need, left.get(l.line));
      if (!n) return;
      need -= n;
      left.set(l.line, left.get(l.line) - n);
      const taken = out.find((o) => o.line === l.line);
      if (taken) taken.qty += n;
      else out.push(Object.assign({}, l, { qty: n, full: l.qty }));
    });
    if (need) throw new Error(need === w.qty ? `${w.name} isn't in ${name}` : `${name} only has ${w.qty - need} × ${w.name}`);
  });
  const plan = inText ? deckPlan(owner, wantedCards({ text: inText })) : { picks: [], missing: [], cards: 0, found: 0 };
  return { owner, name, out, plan };
}

// Puts `back` (deck lines; qty less than full returns only part of one) into
// the boxes, to the slot they came from; never-logged ones to the next empty
// slot, the same one for the whole deck. write false only says where.
function returnCards(owner, named, back, write) {
  const decks = readDecks(owner);
  const inDeck = decks.lines.filter((l) => l.deck === named);
  const inv = readInventory(owner);
  // Check every card before moving any.
  const need = new Map();
  const rows = back.map((l) => {
    const holds = (r) => r && r.scryfallId === l.scryfallId && r.finish === l.finish && r.location === l.location
      && r.pulled - (need.get(r.row) || 0) >= l.qty;
    const at = inv.rows.find((r) => r.row === l.row);
    const row = holds(at) ? at : inv.rows.find(holds);
    if (!row) throw new Error(`Can't find ${l.name} at ${l.location} with a copy pulled — fix it by hand`);
    need.set(row.row, (need.get(row.row) || 0) + l.qty);
    return row;
  });
  let home = (inDeck.find((l) => l.home) || {}).home || "";
  if (!home && back.some((l) => l.unboxed)) {
    const settings = slotSettings(owner);
    home = nextSlot(usedSlots(inventoryTable(owner)), settings.slotsPerBox, readBoxes(owner));
  }
  const list = back.map((l) => ({ name: l.name, finish: l.finish, qty: l.qty, location: l.unboxed ? home : l.location }))
    .sort((a, b) => a.location.localeCompare(b.location) || a.name.localeCompare(b.name));
  if (!write) return list;

  const table = inventoryTable(owner);
  const column = columnsOf(table.headers, ["Location"], INVENTORY_TAB)["Location"];
  inv.addAll(back.map((l, i) => [rows[i], "Pulled", -l.qty]));
  setCells(owner, table.sheet, rows.filter((r, i) => back[i].unboxed)
    .map((r) => ({ row: r.row, key: null, cells: [[column, r.location, home]] })));
  const moving = new Map(back.map((l) => [l.line, l.qty]));
  const changes = [];
  const set = (l, field, value, before) => changes.push({ row: l.sheetRow, key: [decks.col["Line"], l.line], cells: [[decks.col[field], before, value]] });
  const gone = [];
  inDeck.forEach((l) => {
    const remaining = l.qty - (moving.get(l.line) || 0);
    if (!remaining) {
      gone.push(l);
      return;
    }
    if (remaining !== l.qty) {
      set(l, "Qty", remaining, l.qty);
      // Part of a never-boxed row went back, so the row now has a slot.
      if (l.unboxed) {
        set(l, "Location", home, l.location);
        set(l, "Unboxed", "", "yes");
      }
    }
    if (home && l.home !== home) set(l, "Home", home, l.home);
  });
  setCells(owner, decks.sheet, changes);
  removeLines(owner, decks.sheet, gone.map((l) => l.sheetRow));
  return list;
}

// ---- Joel's play copies ----

// "[MH3] Flare of Cultivation (V1-Borderless)" -> set "mh3", name
// "flare of cultivation". Double-faced cards compare by their front face.
function tcgmpCard(item) {
  const m = String(item.name || "").trim().match(/^\[([^\]]+)\]\s*(.*?)(?:\s*\([^)]+\))*$/);
  const foil = item.foil === undefined || item.foil === null || item.foil === "" ? null : String(item.foil) !== "0";
  const price = item.price != null && item.price !== "" ? Number(item.price) || null : null;
  const collector = item.collector ? String(item.collector).toLowerCase() : "";
  return { label: String(item.name || "").trim(), set: m ? m[1].toLowerCase() : "", name: frontFace(m ? m[2] : item.name),
    foil, qty: Number(item.quantity) || 1, price, collector, language: String(item.language || "").trim().toLowerCase(),
    condition: conditionCode(item.condition, "") };
}

// The Condition column's words (ManaBox's) and the app's, as TCGMP's grades.
// Matches manabox_import._CONDITION_MAP. A word that isn't known stays itself,
// so it never passes for a real grade.
const CONDITION_CODES = {
  nm: "NM", mint: "NM", near_mint: "NM", sp: "SP", lp: "SP", excellent: "SP", good: "SP", light_played: "SP", lightly_played: "SP", slightly_played: "SP",
  mp: "MP", played: "MP", moderately_played: "MP", hp: "HP", heavily_played: "HP", dmg: "DMG", poor: "DMG", damaged: "DMG",
};
function conditionCode(text, blank = "NM") {
  const word = String(text || "").trim().toLowerCase().replace(/[ -]+/g, "_");
  return word ? CONDITION_CODES[word] || word.toUpperCase() : blank;
}

// Whether a row's copies are in the condition sold; true when that isn't known.
const conditionFits = (row, condition) => !condition || conditionCode(row.condition) === condition;

// Whether an inventory row is the very version a TCGMP line sold: name, set,
// collector number, finish and (when TCGMP gives it) language. A set or
// number missing on either side can't confirm anything, so it's a no.
function sameVersion(row, card) {
  return frontFace(row.name) === card.name
    && !!card.set && row.setCode === card.set
    && !!card.collector && row.collector === card.collector
    && (card.foil === null || (row.finish !== "normal") === card.foil)
    && (!card.language || (row.language || "en") === card.language);
}

const otherConditionWhy = (card, rows) =>
  `the buyer bought ${card.condition}, but the boxes only have ${Array.from(new Set(rows.map((r) => conditionCode(r.condition)))).join(" and ")}`;

function frontFace(name) {
  return cardKey(String(name || "").split(" // ")[0]);
}

function tcgmpSync(tcgmpOrders, apply, userPicks, all, closed) {
  userPicks = userPicks || {};
  const ids = tcgmpOrders.map((t) => String(t.order_id));
  const books = stockBooks(ids);
  // Either sheet can name the version of an order: its copy may be in the
  // other owner's box.
  const byId = {};
  books.forEach((book) => book.inv.rows.forEach((r) => (byId[r.scryfallId] = byId[r.scryfallId] || []).push(r)));
  const sameFinish = (finish, foil) => foil === null || (finish !== "normal") === foil;
  // Each sheet order can answer for one TCGMP line only.
  const used = {};
  const lines = [];
  tcgmpOrders.forEach((t) => (t.items || []).forEach((item, idx) => lines.push({ id: String(t.order_id), lineKey: `${t.order_id}:${idx}`, created: t.created, card: tcgmpCard(item) })));
  const alike = (o, card) => frontFace(o.name) === card.name && o.qty === card.qty && sameFinish(o.finish, card.foil);
  const rowsOf = (o) => (byId[o.scryfallId] || []).filter((r) => r.finish === o.finish);
  const sameCard = (o, card) => alike(o, card) && rowsOf(o).some((r) => sameVersion(r, card));
  const findOrderFor = (card, test, same = sameCard) => {
    for (const book of books) {
      const order = book.orders.find((o) => !used[`${book.owner}:${o.id}`] && test(o) && same(o, card));
      if (order) {
        used[`${book.owner}:${order.id}`] = true;
        return { book, order };
      }
    }
    return null;
  };

  // Lines already linked by an earlier sync first, so nothing else claims them.
  // Exact versions first; what's left over on that order is still this sale,
  // so it's never pulled again, but a different version on it is reported.
  const cancelled = (o) => o.status === CANCELLED || o.status === RETURNING;
  const onOrder = (line) => (o) => o.tcgmp === line.id && !cancelled(o);
  const versionOff = (line) => !!line.hit && !!line.card.collector && rowsOf(line.hit.order).length > 0;
  const unfound = (use) => lines.filter((line) => !line.hit).forEach(use);
  lines.forEach((line) => (line.hit = findOrderFor(line.card, onOrder(line))));
  unfound((line) => {
    line.hit = findOrderFor(line.card, onOrder(line), alike);
    line.wrong = versionOff(line);
  });
  // The buyer changed how many they want.
  const but = (o, card) => frontFace(o.name) === card.name && sameFinish(o.finish, card.foil)
    && (!card.collector || !rowsOf(o).length || rowsOf(o).some((r) => sameVersion(r, card)));
  unfound((line) => {
    line.hit = findOrderFor(line.card, onOrder(line), but);
    if (line.hit) line.problem = `the sheet has ${line.hit.order.qty}, the buyer's order says ${line.card.qty}`;
  });
  // Cancelled here, which is no reason to pull another copy.
  unfound((line) => {
    line.hit = findOrderFor(line.card, (o) => o.tcgmp === line.id && cancelled(o), alike);
    if (line.hit) line.problem = "cancelled in the sheet, but the buyer's order still has it. Get it cancelled on TCGMP too";
  });
  const recent = Date.now() - RECENT_DAYS * 24 * 60 * 60 * 1000;
  // A sheet line marked before the TCGMP order existed is an earlier sale of
  // the same card, not this one.
  const unlinked = (status, created) => (o) => !o.tcgmp && o.type !== "GOG" && o.type !== "CK" && o.status === status
    && (status !== SOLD || new Date(o.closed).getTime() >= recent)
    && (status === AWAITING || !created || new Date(status === SOLD ? o.closed : o.paid).getTime() >= new Date(created).getTime());

  const results = lines.map((line) => {
    if (apply) settle();  // each line is a change of its own
    const { id, lineKey, card } = line;
    const out = (action, extra) => Object.assign({ orderId: id, lineKey, card: card.label, qty: card.qty, action }, extra);
    const known = (hit, action) => out(action, { owner: hit.book.owner, id: hit.order.id, location: hit.order.location });
    if (line.hit) {
      const row = known(line.hit, line.hit.order.status === SOLD ? "done" : "linked");
      if (line.wrong) {
        const has = rowsOf(line.hit.order)[0];
        row.wrongVersion = `the sheet has [${has.setCode.toUpperCase()}] #${has.collector}, the buyer ordered [${card.set.toUpperCase()}] #${card.collector}`;
      }
      if (line.problem && !closed) row.problem = line.problem;
      return row;
    }
    // Already in a sheet (marked paid or dropped off by hand): only note the
    // TCGMP number on it, never pull a second copy.
    const paid = findOrderFor(card, unlinked(PAID, line.created)) || findOrderFor(card, unlinked(SOLD, line.created));
    if (paid) {
      if (apply) findOrder(paid.book.owner, paid.order.id).update({ "TCGMP order": id });
      return known(paid, paid.order.status === SOLD ? "done" : "link");
    }
    let waiting = findOrderFor(card, unlinked(AWAITING));
    // A sale in the sheet that looks like this one but can't be checked (its
    // card is in no inventory row): pulling another copy could be a second one.
    const unsure = !waiting && [PAID, SOLD, AWAITING].some((status) =>
      books.some((book) => book.orders.some((o) => !used[`${book.owner}:${o.id}`] && unlinked(status, line.created)(o) && alike(o, card) && !rowsOf(o).length)));
    if (unsure) return out("unmatched", { why: "the sheet has a sale of this card that doesn't say which version — add this order number to it by hand" });
    // No Listing order: card was auto-listed outside the dashboard. Search
    // inventory by name+finish to auto-create the Listing order on the fly.
    const made = !waiting;
    if (made) {
      if (!card.set || !card.collector) return out("unmatched", { why: "TCGMP didn't say which version this is — trying again next sync" });
      const invMatches = [];
      const otherCondition = [];
      books.forEach((book) => book.inv.rows.forEach((r) => {
        if (r.free > 0 && sameVersion(r, card)) (conditionFits(r, card.condition) ? invMatches : otherCondition).push({ book, row: r });
      }));
      if (!invMatches.length && otherCondition.length) return out("unmatched", { why: otherConditionWhy(card, otherCondition.map((m) => m.row)) });
      if (!invMatches.length) return out("unmatched", { why: "this exact version isn't in the boxes" });
      const pick = userPicks[lineKey];
      let matched = null;
      if (pick) {
        matched = invMatches.find((m) => `${m.book.owner}|${m.row.row}` === pick);
      } else {
        // Several slots of one card are no choice to make; two finishes are.
        // Shared's copies go first. A kept copy goes last, and only because
        // this order is already placed and nothing else can fill it.
        const oneCard = new Set(invMatches.map((m) => `${m.row.scryfallId}|${m.row.finish}`)).size === 1;
        const owners = Array.from(new Set(invMatches.map((m) => m.book.owner)))
          .sort((a, b) => (KEEP_ONE_OWNERS.indexOf(a) >= 0) - (KEEP_ONE_OWNERS.indexOf(b) >= 0));
        const spare = (owner) => invMatches.filter((m) => m.book.owner === owner)
          .reduce((n, m) => n + m.row.free, 0) - (KEEP_ONE_OWNERS.indexOf(owner) >= 0 ? 1 : 0);
        const owner = owners.find((o) => spare(o) >= card.qty) || owners[0];
        if (oneCard) matched = invMatches.find((m) => m.book.owner === owner);
      }
      if (!matched) {
        return out("unmatched", {
          candidates: invMatches.map((m) => ({ key: `${m.book.owner}|${m.row.row}`, owner: m.book.owner, location: m.row.location, finish: m.row.finish }))
        });
      }
      const { book: invBook, row: invRow } = matched;
      const enough = invMatches.filter((m) => m.row.scryfallId === invRow.scryfallId && m.row.finish === invRow.finish).reduce((n, m) => n + m.row.free, 0);
      if (enough < card.qty) return out("unmatched", { why: `only ${enough} of ${card.qty} free in the boxes` });
      const autoId = freshId();
      if (apply) {
        const vals = {
          "Order": autoId, "Status": AWAITING, "Card": invRow.name, "Set": invRow.setName || "",
          "Finish": invRow.finish, "Scryfall ID": invRow.scryfallId, "Qty": card.qty,
          "Price (USD)": card.price || "", "Location": "", "Inventory row": "",
          "Offered": new Date(), "Paid": "", "Closed": "", "Type": "Listing", "Source": "", "TCGMP order": "",
          "Condition": card.condition,
        };
        addLines(invBook.owner, ordersSheet(invBook.owner), [ORDER_HEADERS.map((h) => vals[h] !== undefined ? vals[h] : "")]);
      }
      used[`${invBook.owner}:${autoId}`] = true;
      waiting = { book: invBook, order: { id: autoId, scryfallId: invRow.scryfallId, finish: invRow.finish, status: AWAITING, tcgmp: null, type: "Listing" } };
    }
    // A sale recorded earlier has its copies set aside already ("left" still
    // counts them); one made just now takes only what's free.
    const spareOf = (r) => (made ? r.free : r.left);
    const short = (why) => out("unmatched", { why, recorded: true });
    const found = [];
    const otherFound = [];
    // Search all books: the physical copy may be in a different owner's box.
    books.forEach((book) => book.inv.rows.forEach((r) => {
      if (r.scryfallId === waiting.order.scryfallId && r.finish === waiting.order.finish && spareOf(r) > 0)
        if (!card.language || (r.language || "en") === card.language) (conditionFits(r, card.condition) ? found : otherFound).push({ book, row: r });
    }));
    if (!found.length && otherFound.length) return short(otherConditionWhy(card, otherFound.map((f) => f.row)));
    if (!found.length) return short("no copy in the boxes");
    // The seller's own copies before the other owner's.
    found.sort((a, b) => (b.book.owner === waiting.book.owner) - (a.book.owner === waiting.book.owner));
    // Pull from all found copies across any location or owner, in order, until
    // the order is filled.  Only flag unmatched if the total available is still
    // less than what was ordered.
    let need = card.qty;
    const picks = [];
    found.forEach((f) => {
      const n = Math.min(need, spareOf(f.row));
      if (n > 0) picks.push({ book: f.book, row: f.row, qty: n });
      need -= n;
    });
    if (need > 0) return short(`only ${card.qty - need} of ${card.qty} in the boxes`);
    const orderBook = waiting.book;
    const where = pullsColumns(picks.map((p) => ({ row: p.row.row, location: p.row.location, qty: p.qty, pullOwner: p.book.owner })), orderBook.owner, card.qty);
    if (apply) {
      const fields = Object.assign({ "Status": PAID, "Paid": new Date(), "TCGMP order": id }, card.condition ? { "Condition": card.condition } : {}, where);
      findOrder(orderBook.owner, waiting.order.id).update(fields);
    }
    // So a later line can't claim the same copy.
    picks.forEach((p) => {
      p.row.left -= p.qty;
      p.row.free = made ? p.row.free - p.qty : Math.min(p.row.free, p.row.left);
    });
    return out("pay", { owner: orderBook.owner, location: where["Location"] });
  });
  if (apply && !closed) {
    // A line without a copy still holds its exact version, so nothing else can
    // sell it. One recorded in the sheet holds its copies there.
    const kept = all ? [] : readHolds().filter((h) => ids.indexOf(h.order) < 0);
    const open = lines.filter((line, i) => results[i].action === "unmatched" && !results[i].recorded)
      .map(({ id, card }) => ({ order: id, name: card.name, set: card.set, collector: card.collector, foil: card.foil, language: card.language, condition: card.condition, qty: card.qty }));
    PropertiesService.getScriptProperties().setProperty("HOLDS", JSON.stringify(kept.concat(open)));
  }
  // Waiting to be dropped off here, and not (or no longer) on the buyer's order.
  const listed = tcgmpOrders.filter((t) => (t.items || []).length).map((t) => String(t.order_id));
  if (!closed) books.forEach((book) => book.orders.forEach((o) => {
    if (o.status !== PAID || used[`${book.owner}:${o.id}`] || listed.indexOf(o.tcgmp) < 0) return;
    results.push({ orderId: o.tcgmp, lineKey: `${o.tcgmp}:${o.id}`, card: o.name, qty: o.qty, action: "extra", owner: book.owner, id: o.id, location: o.location,
      problem: "the sheet has this card, but the buyer's order doesn't. If they dropped it, cancel it here" });
  }));
  return results;
}

// ---- Free copies ----

// Versions of a card held for TCGMP orders that have no copy yet.
function readHolds() {
  return JSON.parse(PropertiesService.getScriptProperties().getProperty("HOLDS") || "[]");
}

// Both owners' inventory and orders, each Inventory row saying how many of its
// copies nobody has been promised. In box already leaves out what's pulled,
// sold, missing or in a deck, so what's still to take off is:
//   left   copies for paid orders not pulled yet, and versions on hold
//   free   and those for sales awaiting payment
// Never below zero. One owner's sales never come off the other's copies, unless
// a placed order has lost its copy and needs one from anywhere.
// Everything that promises a copy uses these. `resolving`: TCGMP orders being
// matched right now, whose own holds don't count against them. `orderId`: the
// sheet order a copy is being found for, likewise.
function stockBooks(resolving, orderId) {
  const books = Object.keys(SHEET_PROPERTIES).filter(sheetIdFor).map((owner) => ({ owner, inv: readInventory(owner), orders: readOrders(owner).orders }));
  const take = (rows, qty, field) => {
    rows.forEach((r) => {
      const n = Math.min(qty, r[field]);
      r[field] -= n;
      qty -= n;
    });
    return qty;
  };
  const rowsFor = (book, o) => book.inv.rows.filter((r) => r.scryfallId === o.scryfallId && r.finish === o.finish && conditionFits(r, o.condition));
  const each = (status, use) => books.forEach((book) => book.orders.filter((o) => o.status === status).forEach((o) => use(book, o)));
  books.forEach((book) => book.inv.rows.forEach((r) => (r.left = r.inBox)));
  each(PAID, (book, o) => {
    if (!o.pulledOn) o.pulls.forEach((p) => {
      const from = books.find((b) => b.owner === (p.pullOwner || book.owner));
      if (!from) return;
      // A slot that can't be told any more still holds a copy of the card.
      const row = rowOf(from.inv.rows, o, p);
      take(row ? [row] : rowsFor(from, o), p.qty, "left");
    });
  });
  // A copy still to be found for a placed order: either owner's can fill it.
  each(PAID, (book, o) => [book].concat(books.filter((b) => b !== book)).reduce((need, b) => take(rowsFor(b, o), need, "left"), o.id === orderId ? 0 : o.short));
  readHolds().filter((h) => (resolving || []).indexOf(h.order) < 0).forEach((h) => {
    take([].concat(...books.map((b) => b.inv.rows.filter((r) => sameVersion(r, h) && conditionFits(r, h.condition)))), h.qty, "left");
  });
  books.forEach((book) => book.inv.rows.forEach((r) => (r.free = r.left)));
  each(AWAITING, (book, o) => take(rowsFor(book, o), o.qty, "free"));
  return books;
}

function missingSheet(owner) {
  return filledTab(owner, MISSING_TAB) || newTab(owner, MISSING_TAB, MISSING_HEADERS);
}

// Copies still missing — reading never creates the tab.
function readMissing(owner) {
  const sheet = filledTab(owner, MISSING_TAB);
  if (!sheet) return [];
  const values = sheet.getDataRange().getValues();
  const col = columnsOf(values[0].map(String), MISSING_HEADERS, MISSING_TAB);
  const text = (r, name) => String(r[col[name]]).trim();
  return values.slice(1).map((r, i) => ({
    sheetRow: i + 2, owner, line: text(r, "Line"), name: text(r, "Card"), set: text(r, "Set"), finish: text(r, "Finish"),
    scryfallId: text(r, "Scryfall ID"), qty: Number(r[col["Qty"]]) || 0, location: text(r, "Location"), row: Number(r[col["Inventory row"]]) || 0,
    order: text(r, "Order"), found: text(r, "Found"),
    since: r[col["Missing since"]] instanceof Date ? r[col["Missing since"]].toISOString() : text(r, "Missing since"),
  })).filter((l) => l.line && !l.found);
}

const cardKey = (name) => String(name || "").trim().toLowerCase();
const isSecretLair = (setName) => /^secret lair/i.test(String(setName || "").trim());

// Refuses selling qty copies of this printing when fewer are free, or when it
// would leave an owner who keeps one of everything without it, or it's one of
// their Secret Lair cards.
function checkFree(owner, card, qty) {
  const rows = stockBooks().find((b) => b.owner === owner).inv.rows.filter((r) => r.scryfallId === String(card.scryfallId) && r.finish === card.finish);
  const label = rows.length ? rows[0].name : card.name;
  const free = rows.reduce((n, r) => n + r.free, 0);
  const keeps = KEEP_ONE_OWNERS.indexOf(owner) >= 0;
  if (keeps && rows.length && isSecretLair(rows[0].setName)) throw new Error(`${label} is a Secret Lair card — ${owner} keeps those`);
  // A copy out in a deck is the one being played, so none has to stay boxed.
  if (keeps && free - qty < 1 && !readDecks(owner).lines.some((l) => cardKey(l.name) === cardKey(label))) {
    throw new Error(`That would sell ${owner}'s last ${label} — ${owner} keeps one of every printing`);
  }
  const fits = rows.filter((r) => conditionFits(r, card.condition)).reduce((n, r) => n + r.free, 0);
  if (fits < qty) throw new Error(`Only ${fits} of ${label}${card.condition && fits < free ? ` in ${card.condition}` : ""} free — the rest are in orders or on hold`);
}

function playCopiesSheet(owner) {
  return filledTab(owner, PLAY_COPIES_TAB) || newTab(owner, PLAY_COPIES_TAB, PLAY_COPIES_HEADERS);
}

// {card name, lower case: "scryfall id:finish"} — reading never creates the tab.
function readPlayCopies(owner) {
  const sheet = filledTab(owner, PLAY_COPIES_TAB);
  const out = {};
  if (!sheet) return out;
  sheet.getDataRange().getValues().slice(1).forEach((r) => {
    if (cardKey(r[0]) && r[1]) out[cardKey(r[0])] = `${String(r[1]).trim()}:${String(r[2] || "normal").trim().toLowerCase()}`;
  });
  return out;
}

// ---- Decks ----
//
// Cards out of the boxes in a deck. Their copies count as Pulled (so In box,
// the dashboard and sales all leave them alone), and the "Decks" tab (created
// on first use) records which deck holds which copy and where it came from.
// A deck that was built before its cards were ever logged is added straight
// in: its rows sit at "Deck: <name>" until the cards first come back, when
// they get the next empty slot.

const deckLocation = (name) => `Deck: ${name}`;
const frontName = (name) => String(name || "").split(" // ")[0].trim().toLowerCase();

function deckOwner(owner) {
  if (DECK_OWNERS.indexOf(owner) < 0 || !sheetIdFor(owner)) throw new Error(`${owner} doesn't have decks`);
  return owner;
}

// A name that differs only in capitals means the deck already there.
function deckName(owner, name) {
  const clean = String(name || "").replace(/\s+/g, " ").trim().slice(0, 60);
  if (!clean) throw new Error("Give the deck a name");
  const same = readDecks(owner).lines.find((l) => l.deck.toLowerCase() === clean.toLowerCase());
  return same ? same.deck : clean;
}

function decksSheet(owner) {
  return filledTab(owner, DECKS_TAB) || newTab(owner, DECKS_TAB, DECKS_HEADERS);
}

// Every card currently out in a deck — reading never creates the tab.
function readDecks(owner) {
  const sheet = filledTab(owner, DECKS_TAB);
  if (!sheet) return { sheet: null, col: {}, lines: [] };
  const values = sheet.getDataRange().getValues();
  const col = columnsOf(values[0].map(String), DECKS_HEADERS, DECKS_TAB);
  const text = (r, name) => String(r[col[name]]).trim();
  const lines = values.slice(1).map((r, i) => ({
    sheetRow: i + 2,
    line: text(r, "Line"),
    deck: text(r, "Deck"),
    name: text(r, "Card"),
    set: text(r, "Set"),
    finish: text(r, "Finish"),
    scryfallId: text(r, "Scryfall ID"),
    qty: Number(r[col["Qty"]]) || 0,
    row: Number(r[col["Inventory row"]]) || 0,
    location: text(r, "Location"),
    unboxed: text(r, "Unboxed") === "yes",
    home: text(r, "Home"),
  })).filter((l) => l.line && l.qty > 0);
  return { sheet, col, lines };
}

function appendDeckLines(owner, name, cards) {
  const sheet = decksSheet(owner);
  const now = new Date();
  const home = (readDecks(owner).lines.find((l) => l.deck === name && l.home) || {}).home || "";
  addLines(owner, sheet, cards.map((c) => {
    const values = {
      "Line": freshId(), "Deck": name, "Card": c.name, "Set": c.set, "Finish": c.finish,
      "Scryfall ID": c.scryfallId, "Qty": c.qty, "Inventory row": c.row, "Location": c.location,
      "Price (USD)": c.price === "" || c.price == null ? "" : c.price, "Taken": now,
      "Unboxed": c.unboxed ? "yes" : "", "Home": home,
    };
    return DECKS_HEADERS.map((h) => values[h]);
  }));
}

// [{name, cards, out: [{line, name, set, finish, qty, location}]}] by name.
function decksOf(owner) {
  const decks = {};
  readDecks(owner).lines.forEach((l) => {
    const d = decks[l.deck] || (decks[l.deck] = { name: l.deck, cards: 0, out: [] });
    d.cards += l.qty;
    d.out.push({ line: l.line, name: l.name, set: l.set, finish: l.finish, qty: l.qty, location: l.unboxed ? l.home : l.location });
  });
  return Object.keys(decks).sort().map((name) => decks[name]);
}

// A pasted decklist ("1 Sol Ring (CMM) 217 *F*", one card a line) as
// [{name, qty, setCode, collector, foil}].
function parseDeckList(text) {
  const wanted = [];
  let skipping = false;
  String(text || "").split(/\r?\n/).forEach((raw) => {
    const line = raw.replace(/^\s*SB:\s*/i, "").trim();
    if (!line || /^(\/\/|#)/.test(line)) return;
    const header = line.match(/^(deck|mainboard|commander|companion|sideboard|maybeboard|considering|tokens|about)\b\s*(\(\d+\))?:?$/i);
    if (header) {
      skipping = /maybeboard|considering|tokens/i.test(header[1]);
      return;
    }
    if (skipping || /^name\s+/i.test(line)) return;
    const m = line.match(/^(?:(\d+)\s*[x×]?\s+)?(.+?)(?:\s+[\(\[]([A-Za-z0-9]{2,6})[\)\]](?:\s+([A-Za-z0-9★†\-]+))?)?((?:\s+\*[A-Za-z]\*)*)\s*$/);
    if (!m) return;
    const marks = (m[5] || "").toUpperCase();
    wanted.push({
      name: m[2].trim(), qty: Number(m[1] || 1), setCode: (m[3] || "").toLowerCase(), collector: (m[4] || "").toLowerCase(),
      foil: marks.indexOf("*E*") >= 0 ? "etched" : marks.indexOf("*F*") >= 0 ? "foil" : "",
    });
  });
  return wanted.filter((w) => w.qty > 0);
}

function wantedCards(req) {
  const wanted = req.rows
    ? (req.rows || []).map((r) => ({
      name: String(r.name || "").trim(), qty: Number(r.qty) || 0, setCode: String(r.setCode || "").toLowerCase(),
      collector: String(r.collector || "").toLowerCase(), foil: String(r.foil || "").toLowerCase(),
      scryfallId: String(r.scryfallId || "").toLowerCase(),
    })).filter((w) => w.name && w.qty > 0)
    : parseDeckList(req.text);
  if (!wanted.length) throw new Error('No cards found — one card a line, like "1 Sol Ring"');
  return wanted;
}

// Which copies to pull for a decklist: the printing asked for when it's in
// the box, otherwise the same card in another one (non-foil, not Secret Lair
// and cheapest first). Copies promised to a buyer are left alone.
function deckPlan(owner, wanted) {
  const rows = stockBooks().find((b) => b.owner === owner).inv.rows.filter((r) => r.free > 0);
  const free = new Map(rows.map((r) => [r.row, r.free]));
  const picks = new Map();
  const missing = [];
  let cards = 0;
  wanted.forEach((w) => {
    const exact = (r) => (w.scryfallId && r.scryfallId.toLowerCase() === w.scryfallId)
      || (w.setCode && w.collector && r.setCode === w.setCode && r.collector === w.collector);
    const score = (r) => [
      exact(r) ? 0 : 1,
      w.foil && r.finish !== w.foil ? 1 : 0,
      w.setCode && r.setCode !== w.setCode ? 1 : 0,
      !w.foil && r.finish !== "normal" ? 1 : 0,
      isSecretLair(r.setName) ? 1 : 0,
      r.price,
    ];
    const matches = rows.filter((r) => frontName(r.name) === frontName(w.name)).sort((a, b) => {
      const x = score(a);
      const y = score(b);
      for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return x[i] - y[i];
      return a.location.localeCompare(b.location) || a.row - b.row;
    });
    let need = w.qty;
    cards += w.qty;
    matches.forEach((r) => {
      const n = Math.min(need, free.get(r.row));
      if (n <= 0) return;
      free.set(r.row, free.get(r.row) - n);
      need -= n;
      const pick = picks.get(r.row) || { row: r.row, location: r.location, name: r.name, set: r.setName, finish: r.finish, scryfallId: r.scryfallId, price: r.price, qty: 0 };
      pick.qty += n;
      picks.set(r.row, pick);
    });
    if (need > 0) missing.push({ name: w.name, qty: need });
  });
  const list = Array.from(picks.values()).sort((a, b) => a.location.localeCompare(b.location) || a.row - b.row);
  return { picks: list, missing, cards, found: list.reduce((n, p) => n + p.qty, 0) };
}

// Appends CSV rows to the bottom of Inventory, filling INTAKE_FIELDS; returns
// the first row written.
function appendInventory(owner, inv, rows, batch) {
  const first = lastFilledRow(inv) + 1;
  const last = first + rows.length - 1;
  const max = inv.sheet.getMaxRows();
  if (max < last) inv.sheet.insertRowsAfter(max, last - max);
  const col = columnsOf(inv.headers, Object.keys(INTAKE_FIELDS), INVENTORY_TAB);
  // One write per run of side-by-side columns (normally just one).
  const indexes = Object.keys(INTAKE_FIELDS).map((name) => col[name]).sort((a, b) => a - b);
  const byIndex = {};
  Object.keys(INTAKE_FIELDS).forEach((name) => (byIndex[col[name]] = INTAKE_FIELDS[name]));
  const runs = [];
  indexes.forEach((i) => {
    const run = runs[runs.length - 1];
    if (run && run[run.length - 1] === i - 1) run.push(i);
    else runs.push([i]);
  });
  note([{ t: "batch", o: owner, r: first, n: rows.length }]);
  runs.forEach((run) => {
    inv.sheet.getRange(first, run[0] + 1, rows.length, run.length)
      .setValues(rows.map((r) => run.map((i) => byIndex[i](r, batch))));
  });
  return first;
}

// Takes a logged batch's rows off the bottom of Inventory. Deleting them has to
// be the change's last write (see takeBack).
function unlogBatch(owner, log, inv, e) {
  setCells(owner, log.sheet, [{ row: e.sheetRow, key: [log.col["Batch"], e.batch], cells: [[log.col["Undone"], "", new Date()]] }]);
  note([{ t: "unbatch", o: owner, r: e.firstRow, n: e.rows }]);
  inv.sheet.deleteRows(e.firstRow, e.rows);
}

// Refuses a CSV already logged (or, without req.force, one with exactly the
// same cards as a batch already logged).
function checkNotLogged(req, rows, cards) {
  // The same export uploaded twice, to either sheet. ManaBox stamps each
  // card with when it was added, so a card left in the Inbox binder and
  // exported again with the next stack is caught too.
  const logged = new Map();
  const fingerprints = new Map();
  Object.keys(SHEET_PROPERTIES).filter(sheetIdFor).forEach((owner) => liveBatches(readIntakeLog(owner)).forEach((e) => {
    e.added.forEach((a) => logged.set(a, Object.assign({ owner }, e)));
    fingerprints.set(e.fingerprint, Object.assign({ owner }, e));
  }));
  const again = rows.filter((r) => r.added && logged.has(r.added));
  const fingerprint = intakeFingerprint(rows);
  const earlier = again.length ? logged.get(again[0].added) : rows.some((r) => r.added) ? null : fingerprints.get(fingerprint);
  const place = (e) => (SLOT_PATTERN.test(e.location) ? `behind ${e.location}` : `in ${e.location}`)
    + (e.owner === req.owner ? "" : ` in ${e.owner}'s sheet`);
  if (earlier) {
    const n = again.length ? again.reduce((k, r) => k + r.qty, 0) : cards;
    const where = `${place(earlier)} on ${dayOf(earlier.logged, earlier.owner)}`;
    throw new Error(n === cards
      ? `This file was already logged ${where}.`
      : `${n} of these ${cards} cards were already logged ${where}. In ManaBox, move them from Inbox to Collection, then export and upload again.`);
  }
  // Exactly the same cards as a batch already logged, but stamped as newly
  // added in ManaBox (rescanned, or moved back into Inbox): most likely
  // the same stack twice, so ask first — req.force logs it anyway (two
  // identical stacks do happen, e.g. one card bought twice).
  const twin = fingerprints.get(fingerprint);
  if (twin && !req.force) {
    const err = new Error(`These are the same ${plural(cards)} as the batch ${place(twin)}, logged ${dayOf(twin.logged, twin.owner)}. Log them anyway?`);
    err.details = { sameAs: { owner: twin.owner, location: twin.location, logged: twin.logged, cards } };
    throw err;
  }
  return fingerprint;
}

// Stops a second tap taking a whole decklist out again.
function checkNewDeck(owner, name, force) {
  const out = readDecks(owner).lines.filter((l) => l.deck === name).reduce((n, l) => n + l.qty, 0);
  if (out && !force) {
    const err = new Error(`${name} already has ${plural(out)} out. Add these as well?`);
    err.details = { deckExists: { name, cards: out } };
    throw err;
  }
}

// Batches behind a slot: a deck's added cards aren't a stack to move or undo.
const slotBatches = (log) => liveBatches(log).filter((e) => SLOT_PATTERN.test(e.location));

// ---- Add cards ----

function intakeStatusAll() {
  const out = {};
  Object.keys(SHEET_PROPERTIES).filter(sheetIdFor).forEach((owner) => (out[owner] = intakeStatusOf(owner)));
  return out;
}

function intakeStatusOf(owner) {
  const inv = inventoryTable(owner);
  const settings = slotSettings(owner);
  const boxes = readBoxes(owner);
  const col = columnsOf(inv.headers, ["Location", "In box"], INVENTORY_TAB);
  const slots = {};
  inv.values.slice(1).forEach((r) => {
    const location = String(r[col["Location"]]).trim().toUpperCase();
    if (SLOT_PATTERN.test(location)) slots[location] = (slots[location] || 0) + (Number(r[col["In box"]]) || 0);
  });
  const log = readIntakeLog(owner);
  const live = slotBatches(log);
  const latest = live[live.length - 1];
  const highest = Object.keys(slots).sort().pop();
  const box = highest ? highest.slice(0, 3) : "B01";
  const plan = latest ? refitPlan(Object.keys(slots), latest) : null;
  return {
    next: nextSlot(Object.keys(slots), settings.slotsPerBox, boxes),
    // The box being filled: how many slots it holds and how many are used.
    box: { name: box, slots: boxes[box] || settings.slotsPerBox, used: highest ? Number(highest.slice(4)) : 0 },
    // Where the latest batch could move to across a box boundary.
    refit: plan ? { batch: latest.batch, to: plan.to, fits: plan.fits } : null,
    cardsPerSlot: settings.cardsPerSlot,
    slots: Object.keys(slots).sort().map((location) => ({ location, inBox: slots[location] })),
    added: Array.from(new Set([].concat(...liveBatches(log).map((e) => e.added)))),
    decks: DECK_OWNERS.indexOf(owner) >= 0,
    recent: live.slice(-5).reverse().map((e) => ({ batch: e.batch, logged: e.logged, location: e.location, cards: e.cards })),
    undoable: latest && Date.now() - new Date(latest.logged).getTime() <= UNDO_HOURS * 60 * 60 * 1000 ? latest.batch : null,
  };
}

// The slot after the highest one in use, rolling over to the next box after
// its last slot — the Dashboard tab's "Next location (auto)", but allowing
// for boxes with their own number of slots.
function nextSlot(locations, slotsPerBox, boxes) {
  const highest = locations.filter((l) => SLOT_PATTERN.test(l)).sort().pop();
  if (!highest) return "B01-01";
  const m = highest.match(SLOT_PATTERN);
  const box = Number(m[1]);
  const slot = Number(m[2]);
  const holds = (boxes || {})[`B${pad2(box)}`] || slotsPerBox;
  return slot >= holds ? `B${pad2(box + 1)}-01` : `B${pad2(box)}-${pad2(slot + 1)}`;
}

const pad2 = (n) => String(n).padStart(2, "0");

function usedSlots(inv) {
  const col = columnsOf(inv.headers, ["Location"], INVENTORY_TAB);
  const seen = {};
  inv.values.slice(1).forEach((r) => {
    const location = String(r[col["Location"]]).trim().toUpperCase();
    if (SLOT_PATTERN.test(location)) seen[location] = true;
  });
  return Object.keys(seen);
}

const highestSlotIn = (locations, box) =>
  locations.filter((l) => l.slice(0, 3) === box).reduce((n, l) => Math.max(n, Number(l.slice(4))), 0);

// For a batch in the last slot used: {to, fits, box, slots} — "next" moves it
// to the following box (its box then holds the slots before it), "previous"
// moves a box's first slot back into the box before (which then holds one
// more than it had used).
function refitPlan(locations, batch) {
  const m = String(batch.location).match(SLOT_PATTERN);
  if (!m || locations.slice().sort().pop() !== batch.location) return null;
  const box = Number(m[1]);
  const slot = Number(m[2]);
  if (slot > 1) return { to: `B${pad2(box + 1)}-01`, fits: "next", box: `B${pad2(box)}`, slots: slot - 1 };
  const before = `B${pad2(box - 1)}`;
  const used = highestSlotIn(locations, before);
  if (!used || used >= MAX_SLOTS) return null;
  return { to: `${before}-${pad2(used + 1)}`, fits: "previous", box: before, slots: used + 1 };
}

// {box: slots} for boxes given their own count — reading never creates the tab.
function readBoxes(owner) {
  const sheet = filledTab(owner, BOXES_TAB);
  const out = {};
  if (!sheet) return out;
  sheet.getDataRange().getValues().slice(1).forEach((r) => {
    const box = String(r[0]).trim().toUpperCase();
    const slots = Number(r[1]);
    if (BOX_PATTERN.test(box) && slots > 0) out[box] = slots;
  });
  return out;
}

function saveBoxSlots(owner, box, slots) {
  const sheet = filledTab(owner, BOXES_TAB) || newTab(owner, BOXES_TAB, BOXES_HEADERS);
  const values = sheet.getDataRange().getValues();
  const at = values.findIndex((r, i) => i > 0 && String(r[0]).trim().toUpperCase() === box);
  const line = [box, slots, new Date()];
  if (at > 0) setCells(owner, sheet, [{ row: at + 1, key: [0, values[at][0]], cells: [[1, values[at][1], slots], [2, values[at][2], line[2]]] }]);
  else addLines(owner, sheet, [line]);
}

// The Dashboard tab's "Cards per slot" and "Slots per box" settings.
function slotSettings(owner) {
  const settings = { cardsPerSlot: 100, slotsPerBox: 10 };
  const sheet = spreadsheet(owner).getSheetByName("Dashboard");
  if (!sheet) return settings;
  sheet.getDataRange().getValues().forEach((r) => {
    const label = String(r[0]).trim();
    const n = Number(r[1]);
    if (!(n > 0)) return;
    if (label === "Cards per slot") settings.cardsPerSlot = n;
    if (label === "Slots per box") settings.slotsPerBox = n;
  });
  return settings;
}

// Checks every row of a parsed ManaBox export before anything is written.
function cleanIntakeRows(rows) {
  if (!Array.isArray(rows) || !rows.length) throw new Error("The file has no cards in it");
  const text = (v) => (v == null ? "" : String(v).trim());
  return rows.map((r, i) => {
    const qty = Number(r.qty);
    const name = text(r.name);
    const scryfallId = text(r.scryfallId).toLowerCase();
    const where = `Row ${i + 2}${name ? ` (${name})` : ""}`;
    if (!name) throw new Error(`${where} has no card name`);
    if (!SCRYFALL_ID.test(scryfallId)) throw new Error(`${where} has no Scryfall ID`);
    if (!Number.isInteger(qty) || qty < 1) throw new Error(`${where} has no quantity`);
    const price = text(r.price) === "" ? "" : Number(r.price);
    if (price !== "" && !(price >= 0)) throw new Error(`${where} has a price that isn't a number`);
    return {
      name, scryfallId, qty, price,
      setCode: text(r.setCode), setName: text(r.setName), collector: text(r.collector),
      foil: text(r.foil).toLowerCase() || "normal", rarity: text(r.rarity),
      condition: text(r.condition) || "near_mint", language: text(r.language) || "en",
      added: text(r.added),
    };
  });
}

// For an export without ManaBox's Added column: the same cards again.
function intakeFingerprint(rows) {
  const key = rows.map((r) => [r.scryfallId, r.foil, r.condition, r.language, r.qty].join("|")).sort().join("\n");
  let h = 0x811c9dc5;
  for (let i = 0; i < key.length; i++) {
    h ^= key.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return ("0000000" + h.toString(16)).slice(-8);
}

const plural = (n) => `${n} card${n === 1 ? "" : "s"}`;

function dayOf(when, owner) {
  const d = new Date(when);
  return isNaN(d) ? String(when) : Utilities.formatDate(d, spreadsheet(owner).getSpreadsheetTimeZone(), "d MMM");
}

function inventoryTable(owner) {
  const ss = spreadsheet(owner);
  const sheet = ss.getSheetByName(INVENTORY_TAB);
  if (!sheet) throw new Error(`${owner}'s sheet has no ${INVENTORY_TAB} tab`);
  const values = sheet.getDataRange().getValues();
  return { sheet, values, headers: values[0].map(String), timeZone: ss.getSpreadsheetTimeZone() };
}

// The last row with a card in it (the header row when there are none). The
// formula columns fill every row, so only the card's own cells count.
function lastFilledRow(inv) {
  const col = columnsOf(inv.headers, ["Location", "Name", "Scryfall ID"], INVENTORY_TAB);
  for (let i = inv.values.length - 1; i >= 1; i--) {
    const r = inv.values[i];
    if ([col["Location"], col["Name"], col["Scryfall ID"]].some((c) => String(r[c]).trim() !== "")) return i + 1;
  }
  return 1;
}

function intakeLogSheet(owner) {
  return filledTab(owner, INTAKE_LOG_TAB) || newTab(owner, INTAKE_LOG_TAB, INTAKE_LOG_HEADERS);
}

// Every batch logged so far (none before the tab exists — reading never
// creates it).
function readIntakeLog(owner) {
  const sheet = filledTab(owner, INTAKE_LOG_TAB);
  if (!sheet) return { sheet: null, col: {}, entries: [] };
  const values = sheet.getDataRange().getValues();
  const col = columnsOf(values[0].map(String), INTAKE_LOG_HEADERS, INTAKE_LOG_TAB);
  const iso = (v) => (v instanceof Date ? v.toISOString() : v || null);
  const entries = values.slice(1).map((r, i) => ({
    sheetRow: i + 2,
    batch: String(r[col["Batch"]]),
    logged: iso(r[col["Logged"]]),
    location: String(r[col["Location"]]),
    cards: Number(r[col["Cards"]]) || 0,
    rows: Number(r[col["Rows"]]) || 0,
    firstRow: Number(r[col["First row"]]) || 0,
    added: String(r[col["Added"]]).split(/\s+/).filter(Boolean),
    fingerprint: String(r[col["Fingerprint"]]),
    undone: iso(r[col["Undone"]]),
  })).filter((e) => e.batch);
  return { sheet, col, entries };
}

function liveBatches(log) {
  return log.entries.filter((e) => !e.undone);
}

// ---- Orders ----

// Recent and open orders (waiting ones with where their copies are), the
// sales summary, and what this deployment supports — cached until the
// next change or LIST_CACHE_SECONDS.
function freshList() {
  const orders = [];
  const everySold = [];
  const dropOffs = [];
  const missing = [];
  const cutoff = Date.now() - RECENT_DAYS * 24 * 60 * 60 * 1000;
  const books = stockBooks();
  for (const { owner, inv, orders: all } of books) {
    missing.push(...readMissing(owner));
    everySold.push(...all.filter((o) => o.status === SOLD || o.status === PAID));
    dropOffs.push(...dropOffsOf(owner, all.filter((o) => o.status === SOLD)));
    const mine = all.filter((order) => {
      const open = order.status === AWAITING || order.status === PAID || order.status === RETURNING;
      return open || (order.closed && new Date(order.closed).getTime() >= cutoff);
    });
    // Where each waiting order's copies are, here rather than in a call per order.
    const waiting = mine.filter((o) => o.status === AWAITING);
    waiting.forEach((o) => (o.locations = locationsOf(inv, o.scryfallId, o.finish, "left", o.condition)));
    mine.filter((o) => o.status === PAID || o.status === RETURNING).forEach((o) => {
      const r = inv.rows.find((row) => row.scryfallId === o.scryfallId);
      if (r) { o.setCode = r.setCode; o.collector = r.collector; }
      o.pulls.forEach((p) => {
        const from = rowOf(books.find((b) => b.owner === (p.pullOwner || owner)).inv.rows, o, p);
        if (from) p.condition = conditionCode(from.condition);
      });
    });
    orders.push(...mine);
  }
  const dismissed = readDismissed();
  // When each was answered "Not a sale" (not drops whose order was deleted),
  // for the dashboard's Undo.
  const notSales = {};
  Object.keys(dismissed).forEach((id) => typeof dismissed[id] === "string" && (notSales[id] = dismissed[id]));
  const keeps = {};
  KEEP_ONE_OWNERS.filter(sheetIdFor).forEach((owner) => (keeps[owner] = readPlayCopies(owner)));
  const decks = {};
  DECK_OWNERS.filter(sheetIdFor).forEach((owner) => (decks[owner] = decksOf(owner)));
  const list = { orders, dismissed: Object.keys(dismissed), notSales, keeps, decks, missing, holds: readHolds(), version: VERSION, sales: salesSummary(everySold),
    dropOffs: dropOffs.sort((a, b) => b.date.localeCompare(a.date) || a.owner.localeCompare(b.owner)).slice(0, MAX_DROP_OFFS) };
  try {
    CacheService.getScriptCache().put("list", JSON.stringify(list), LIST_CACHE_SECONDS);
  } catch (err) {
    // Over the cache's 100KB limit: just serve it uncached.
  }
  return list;
}

const MAX_DROP_OFFS = 60;

// One entry per day the owner's orders were marked dropped off (a drop-off:
// whatever was marked together on a date), newest first: what was handed
// over and what it paid, gross, before TCGMP's commission.
function dropOffsOf(owner, sold) {
  const tz = spreadsheet(owner).getSpreadsheetTimeZone();
  const days = {};
  sold.filter((o) => o.closed).forEach((o) => {
    const date = Utilities.formatDate(new Date(o.closed), tz, "yyyy-MM-dd");
    const day = days[date] || (days[date] = { owner, date, orders: 0, copies: 0, gross: 0, WTB: 0, Listing: 0, GOG: 0, CK: 0, cards: [] });
    const type = ORDER_TYPES.indexOf(o.type) >= 0 ? o.type : "WTB";
    const gross = (o.price || 0) * o.qty;
    day.orders += 1;
    day.copies += o.qty;
    day.gross += gross;
    day[type] += gross;
    day.cards.push({ name: o.name, set: o.set, finish: o.finish, qty: o.qty, price: o.price, type, location: o.location });
  });
  return Object.values(days).map((day) => {
    ["gross"].concat(ORDER_TYPES).forEach((k) => (day[k] = Math.round(day[k] * 100) / 100));
    return day;
  });
}

// Sales by when they were dropped off (gross, before TCGMP's commission,
// which the dashboard takes off WTB and listing sales — GOG and CK pay in full),
// plus what paid orders will bring in.
function salesSummary(orders) {
  const now = new Date();
  const monthStart = new Date(now.getFullYear(), now.getMonth(), 1).getTime();
  const lastMonthStart = new Date(now.getFullYear(), now.getMonth() - 1, 1).getTime();
  const weekAgo = now.getTime() - 7 * 24 * 60 * 60 * 1000;
  const periods = {
    week: (t) => t >= weekAgo,
    month: (t) => t >= monthStart,
    lastMonth: (t) => t >= lastMonthStart && t < monthStart,
    all: () => true,
  };
  const blank = () => ({ orders: 0, copies: 0, gross: 0, WTB: 0, Listing: 0, GOG: 0, CK: 0 });
  const out = { pending: blank() };
  Object.keys(periods).forEach((name) => (out[name] = blank()));
  const add = (bucket, o) => {
    const gross = (o.price || 0) * o.qty;
    bucket.orders += 1;
    bucket.copies += o.qty;
    bucket.gross += gross;
    bucket[ORDER_TYPES.indexOf(o.type) >= 0 ? o.type : "WTB"] += gross;
  };
  for (const o of orders) {
    if (o.status === PAID) {
      add(out.pending, o);
    } else if (o.closed) {
      const t = new Date(o.closed).getTime();
      Object.entries(periods).forEach(([name, inPeriod]) => inPeriod(t) && add(out[name], o));
    }
  }
  for (const bucket of Object.values(out)) {
    ["gross"].concat(ORDER_TYPES).forEach((k) => (bucket[k] = Math.round(bucket[k] * 100) / 100));
  }
  return out;
}

// `count`: "left" or "free" (see stockBooks). With a condition, only the copies
// in it, unless there are none.
function locationsOf(inv, scryfallId, finish, count, condition) {
  const rows = inv.rows.filter((r) => r.scryfallId === scryfallId && r.finish === finish && r[count] > 0);
  const fits = rows.filter((r) => conditionFits(r, condition));
  return (fits.length ? fits : rows)
    .map((r) => ({ row: r.row, location: r.location, condition: conditionCode(r.condition), inBox: r[count] }));
}

// How a paid order records where its copies came from. One row keeps the
// plain form ("B01-02" / 3); several are listed with their counts
// ("B01-01 ×3, B01-02 ×7" / "2 ×3, 3 ×7") — "×" so Sheets never reads them
// as a number or a time. One row with only some of the order's copies is
// listed that way too. Cross-owner pulls are prefixed: "Shared:B01-02" / "Shared:3".
function pullsColumns(pulls, orderOwner, orderQty) {
  const fmtLoc = (p) => (p.pullOwner && p.pullOwner !== orderOwner) ? `${p.pullOwner}:${p.location}` : p.location;
  const fmtRow = (p) => (p.pullOwner && p.pullOwner !== orderOwner) ? `${p.pullOwner}:${p.row}` : String(p.row);
  if (pulls.length === 1 && pulls[0].qty === orderQty) return { "Location": fmtLoc(pulls[0]), "Inventory row": fmtRow(pulls[0]) };
  return {
    "Location": pulls.map((p) => `${fmtLoc(p)} ×${p.qty}`).join(", "),
    "Inventory row": pulls.map((p) => `${fmtRow(p)} ×${p.qty}`).join(", "),
  };
}

function parsePulls(location, inventoryRow, qty) {
  const locStr = String(location);
  const rowStr = String(inventoryRow);
  const parseOwner = (s) => { const m = s.match(/^([A-Za-z]+):(.+)$/); return m ? { pullOwner: m[1], val: m[2] } : { val: s }; };
  // Multi-pull: entries contain "×"
  const multi = rowStr.match(/(?:[A-Za-z]+:)?\d+\s*×\s*\d+/g);
  if (multi) {
    const locs = locStr.split(",").map((l) => l.replace(/\s*×\s*\d+\s*$/, "").trim());
    return multi.map((r, i) => {
      const { pullOwner, val } = parseOwner(r);
      const [row, n] = val.split("×").map((x) => Number(x.trim()));
      const { val: rawLoc } = parseOwner(locs[i] || "");
      return Object.assign({ row, location: rawLoc, qty: n }, pullOwner ? { pullOwner } : {});
    });
  }
  // Single pull
  const { pullOwner, val } = parseOwner(rowStr);
  const row = Number(val);
  if (!row) return [];
  const { val: loc } = parseOwner(locStr);
  return [Object.assign({ row, location: loc, qty }, pullOwner ? { pullOwner } : {})];
}

// The rows a paid order pulled from, each checked against what it recorded
// — rows are never deleted, but a sort of the Inventory tab would move them
// — and that each still has the copies about to be moved out of `from`
// (pulled, sold, or inBox when putting cancelled copies back).
const FROM_LABELS = { pulled: "Pulled", sold: "Sold", inBox: "In box" };
// Returns { row, qty, inv } per pull; inv is the owner-specific inventory
// object for cross-owner pulls (when pullOwner differs from order.owner).
// The Inventory row a pull means, even after the sheet was sorted or had rows
// deleted: the row number if it still holds this card in that slot, else the
// only row that does. Null when there's none, or no telling which.
function rowOf(rows, card, pull) {
  const same = rows.filter((r) => r.scryfallId === card.scryfallId && r.finish === card.finish && r.location === pull.location);
  return same.find((r) => r.row === pull.row) || (same.length === 1 ? same[0] : null);
}

function pulledRows(inv, order, from = "pulled") {
  if (!order.pulls.length) throw new Error("This order doesn't say which rows it pulled from — fix Sold/Pulled by hand");
  const invCache = { [order.owner]: inv };
  return order.pulls.map((p) => {
    const pullInv = p.pullOwner
      ? (invCache[p.pullOwner] || (invCache[p.pullOwner] = readInventory(p.pullOwner)))
      : inv;
    const row = rowOf(pullInv.rows, order, p);
    if (!row) {
      throw new Error(`Inventory row ${p.row} no longer holds this card at ${p.location} — fix Sold/Pulled by hand`);
    }
    if (row[from] < p.qty) {
      throw new Error(`${FROM_LABELS[from]} is only ${row[from]} at ${row.location} — fix Sold/Pulled by hand`);
    }
    return { row, qty: p.qty, inv: pullInv };
  });
}

function sheetIdFor(owner) {
  const key = SHEET_PROPERTIES[owner];
  return key ? PropertiesService.getScriptProperties().getProperty(key) : null;
}

function spreadsheet(owner) {
  const id = sheetIdFor(owner);
  if (!id) throw new Error(`No sheet set up for ${owner}`);
  return SpreadsheetApp.openById(id);
}

function columnsOf(headers, names, tab) {
  const cols = {};
  for (const name of names) {
    const i = headers.indexOf(name);
    if (i < 0) throw new Error(`${tab} tab has no "${name}" column`);
    cols[name] = i;
  }
  return cols;
}

function readInventory(owner) {
  const sheet = spreadsheet(owner).getSheetByName(INVENTORY_TAB);
  if (!sheet) throw new Error(`${owner}'s sheet has no ${INVENTORY_TAB} tab`);
  const values = sheet.getDataRange().getValues();
  const headers = values[0].map(String);
  let col;
  try {
    col = columnsOf(headers, ["Location", "Name", "Set name", "Scryfall ID", "Foil", "Condition", "Sold", "Pulled", "In box"], INVENTORY_TAB);
  } catch (e) {
    throw new Error(e.message + ` [owner=${owner}, row1=${headers.slice(0,20).join("|")}]`);
  }
  const num = (v) => Number(v) || 0;
  const optional = (r, name) => String(headers.indexOf(name) < 0 ? "" : r[headers.indexOf(name)]).trim().toLowerCase();
  const rows = values.slice(1).map((r, i) => {
    const qty = num(optional(r, "Qty"));
    const sold = num(r[col["Sold"]]);
    const pulled = num(r[col["Pulled"]]);
    const rawInBox = num(r[col["In box"]]);
    return {
      row: i + 2,
      setCode: optional(r, "Set code"),
      collector: optional(r, "Collector #"),
      language: optional(r, "Language"),
      price: num(optional(r, "Price (USD)").replace(/[$,]/g, "")),
      location: String(r[col["Location"]]),
      name: String(r[col["Name"]]),
      setName: String(r[col["Set name"]]),
      scryfallId: String(r[col["Scryfall ID"]]).trim(),
      finish: String(r[col["Foil"]]).trim().toLowerCase(),
      condition: String(r[col["Condition"]]),
      qty,
      sold,
      pulled,
      // Fall back to qty-sold-pulled when the "In box" formula column is empty
      // (the Shared sheet has this column unfilled for most rows).
      boxSays: rawInBox,
      inBox: rawInBox || Math.max(0, qty - sold - pulled),
    };
  });
  // [[row, "Sold" or "Pulled", change], ...]
  const addAll = (list) => setCells(owner, sheet, list.map(([row, field, delta]) => {
    const key = field === "Sold" ? "sold" : "pulled";
    const blank = (n) => (n === 0 ? "" : n);  // matching rows nobody has sold or pulled from
    const before = row[key];
    row[key] += delta;
    return { row: row.row, key: [col["Scryfall ID"], row.scryfallId], cells: [[col[field], blank(before), blank(row[key])]] };
  }));
  return { rows, addAll, add: (row, field, delta) => addAll([[row, field, delta]]) };
}

function ordersSheet(owner) {
  const ss = spreadsheet(owner);
  let sheet = ss.getSheetByName(ORDERS_TAB);
  if (!sheet) {
    sheet = ss.getSheetByName(LEGACY_ORDERS_TAB);
    if (sheet) sheet.setName(ORDERS_TAB);
  }
  if (!sheet || !sheet.getLastRow()) return newTab(owner, ORDERS_TAB, ORDER_HEADERS);
  // A tab made by an older version of this script lacks the newest columns.
  const headers = sheet.getDataRange().getValues()[0].map(String);
  const added = ORDER_HEADERS.filter((h) => headers.indexOf(h) < 0);
  added.forEach((h, i) => sheet.getRange(1, headers.length + i + 1).setValue(h));
  if (added.indexOf("Pulled on") >= 0) backfillPulledOn(owner);
  return sheet;
}

// Once, when the "Pulled on" column is first added: paid orders whose copies
// already show in Pulled were confirmed before the column existed. Oldest
// first, each using up its share of a row two orders pulled from.
function backfillPulledOn(owner) {
  const { sheet, col, orders } = readOrders(owner);
  const paid = orders.filter((o) => o.status === PAID && o.pulls.length);
  const left = {};
  const invs = {};
  paid.forEach((order) => {
    const pulls = order.pulls.map((p) => {
      const from = p.pullOwner || owner;
      const inv = invs[from] || (invs[from] = readInventory(from));
      const key = `${from}:${p.row}`;
      if (!(key in left)) left[key] = (inv.rows.find((r) => r.row === p.row) || { pulled: 0 }).pulled;
      return { key, qty: p.qty };
    });
    if (pulls.some((p) => left[p.key] < p.qty)) return;
    pulls.forEach((p) => (left[p.key] -= p.qty));
    sheet.getRange(order.sheetRow, col["Pulled on"] + 1).setValue(order.paid ? new Date(order.paid) : new Date());
  });
}

// {listing drop id: when answered "Not a sale" (an ISO string), or
// {at, deleted} for a drop whose order was deleted}, pruned to the
// dashboard's window.
function readDismissed() {
  let dismissed = {};
  try {
    dismissed = JSON.parse(PropertiesService.getScriptProperties().getProperty("DISMISSED") || "{}");
  } catch (err) {
    dismissed = {};
  }
  const cutoff = Date.now() - 2 * RECENT_DAYS * 24 * 60 * 60 * 1000;
  for (const [id, when] of Object.entries(dismissed)) {
    if (new Date(typeof when === "string" ? when : when && when.at).getTime() < cutoff) delete dismissed[id];
  }
  return dismissed;
}

function readOrders(owner) {
  const sheet = ordersSheet(owner);
  const values = sheet.getDataRange().getValues();
  const col = columnsOf(values[0].map(String), ORDER_HEADERS, ORDERS_TAB);
  const iso = (v) => (v instanceof Date ? v.toISOString() : v || null);
  const orders = values.slice(1).map((r, i) => ({
    sheetRow: i + 2,
    owner,
    id: String(r[col["Order"]]),
    status: String(r[col["Status"]]),
    name: String(r[col["Card"]]),
    set: String(r[col["Set"]]),
    finish: String(r[col["Finish"]]),
    scryfallId: String(r[col["Scryfall ID"]]),
    qty: Number(r[col["Qty"]]) || 0,
    price: r[col["Price (USD)"]] === "" ? null : Number(r[col["Price (USD)"]]),
    location: String(r[col["Location"]]),
    inventoryRow: Number(r[col["Inventory row"]]) || null,
    offered: iso(r[col["Offered"]]),
    paid: iso(r[col["Paid"]]),
    closed: iso(r[col["Closed"]]),
    type: String(r[col["Type"]]) || "WTB",
    source: String(r[col["Source"]]),
    tcgmp: String(r[col["TCGMP order"]] || ""),
    pulledOn: iso(r[col["Pulled on"]]),
    condition: conditionCode(r[col["Condition"]], ""),
    pulls: parsePulls(r[col["Location"]], r[col["Inventory row"]], Number(r[col["Qty"]]) || 0),
  }));
  // Copies the order needs that no slot has been picked for.
  orders.forEach((o) => (o.short = Math.max(0, o.qty - o.pulls.reduce((n, p) => n + p.qty, 0))));
  return { sheet, col, orders, values };
}

// Starts with a letter: Sheets turns an all-digit id, or one like 004651e2,
// into a number, and then nothing can find it again.
function freshId() {
  return "o" + Utilities.getUuid().slice(0, 8);
}

function findOrder(owner, id) {
  const { sheet, col, orders, values } = readOrders(owner);
  const order = orders.find((o) => o.id === String(id));
  if (!order) throw new Error(`No order ${id} in ${owner}'s sheet`);
  return {
    order,
    sheet,
    update(fields) {
      const now = values[order.sheetRow - 1];
      const cells = Object.entries(fields).map(([name, value]) => [col[name], now[col[name]], value]);
      setCells(owner, sheet, [{ row: order.sheetRow, key: [col["Order"], order.id], cells }]);
      cells.forEach(([c, , value]) => (now[c] = value));
    },
  };
}
