// Stops the real Apps Script code (google_apps_script.js) at every single
// write of every kind of change, the way Google stopping it would: from there
// on nothing more is saved. The next request has to leave the sheets exactly as
// they were before, and the same tap again as if nothing had happened.
//   node test_crashes.js
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const read = (f) => fs.readFileSync(path.join(__dirname, f), "utf8");
const HARNESS = `
window.api = (a) => JSON.parse(doPost({ postData: { contents: JSON.stringify(Object.assign({ passcode: "pw" }, a)) } }).s);
window.writes = 0; window.stopAt = 0; window.stopped = false;
const write = () => { if (stopped || ++writes === stopAt) { stopped = true; throw new Error("STOPPED"); } };
const guard = (o, names) => names.forEach((n) => { const f = o[n]; o[n] = function (...a) { write(); return f.apply(this, a); }; });
guard(Sheet.prototype, ["appendRow", "deleteRow", "deleteRows", "insertRowBefore", "insertRowsAfter"]);
const range = Sheet.prototype.getRange;
Sheet.prototype.getRange = function (...a) { const r = range.apply(this, a); guard(r, ["setValue", "setValues"]); return r; };
const props = PropertiesService.getScriptProperties();
guard(props, ["setProperty", "setProperties"]);
PropertiesService.getScriptProperties = () => props;
// Everything in the sheets but ids and times, which differ from run to run.
window.state = () => {
  const out = {};
  for (const b of ["S", "J"]) for (const [tab, s] of Object.entries(__books[b])) {
    if (s.rows.length < 2) continue;
    const ids = ["Order", "Line", "Batch"].map((h) => s.rows[0].indexOf(h));
    out[b + " " + tab] = s.rows.map((r) => r.map((v, i) => (v instanceof Date ? "time" : ids.includes(i) && /^o/.test(v) ? "id" : v === 0 ? "" : v)).join("|").replace(/[|]+$/, "")).filter(Boolean);
  }
  return JSON.stringify(out);
};`;
function world() {
  const c = { console };
  c.window = c;
  vm.createContext(c);
  vm.runInContext(read("test_orders_mocks.js") + "\n" + read("google_apps_script.js") + HARNESS, c);
  c.ok = (a) => { const r = c.api(a); if (!r.ok) throw new Error(`${a.action}: ${r.error}`); return r; };
  return c;
}
const uid = (n) => `00000000-0000-0000-0000-00000000000${n}`;
const S = { owner: "Shared" };
const paid = (c, picks) => {
  const qty = picks.reduce((n, p) => n + p.qty, 0);
  const { id } = c.ok({ action: "offer", ...S, name: "Bulk Card", scryfallId: "bulk", finish: "normal", qty }).order;
  c.ok({ action: "paid", ...S, id, picks });
  return id;
};
const two = [{ row: 7, qty: 1 }, { row: 8, qty: 2 }];
const pulled = (c) => { const id = paid(c, two); c.ok({ action: "confirmPull", ...S, id }); return id; };
const twin = (c) => c.__books.J.Inventory.rows.push(c.__books.S.Inventory.rows[6].slice());
const cards = [1, 2, 3].map((n) => ({ name: `New ${n}`, scryfallId: uid(n), qty: n, foil: "normal", price: 1, setCode: "x", setName: "Set", collector: String(n) }));
const deck = (c) => c.ok({ action: "deckTake", owner: "Joel", deck: "Test", text: "1 Lightning Bolt\n2 Arcane Signet" });

const CASES = {
  "record a sale": [() => {}, () => ({ action: "offer", ...S, name: "Bulk Card", scryfallId: "bulk", finish: "normal", qty: 1 })],
  "mark paid": [(c) => c.ok({ action: "offer", ...S, name: "Bulk Card", scryfallId: "bulk", finish: "normal", qty: 3 }).order.id, (id) => ({ action: "paid", ...S, id, picks: two })],
  "confirm a pull": [(c) => paid(c, two), (id) => ({ action: "confirmPull", ...S, id })],
  "drop off": [pulled, (id) => ({ action: "droppedOff", ...S, id })],
  "drop off several": [(c) => [pulled(c), pulled(c)], (ids) => ({ action: "droppedOffMany", orders: ids.map((id) => ({ ...S, id })) })],
  "undo a drop-off": [(c) => { const id = pulled(c); c.ok({ action: "droppedOff", ...S, id }); return id; }, (id) => ({ action: "undo", ...S, id })],
  "cancel after pulling": [pulled, (id) => ({ action: "cancel", ...S, id, toPutBack: true })],
  "back in slot": [(c) => { const id = pulled(c); c.ok({ action: "cancel", ...S, id, toPutBack: true }); return id; }, (id) => ({ action: "backInSlot", ...S, id })],
  "cancel and rescan": [pulled, (id) => ({ action: "cancelAndRescan", ...S, id })],
  "delete a cancelled order": [(c) => { const id = paid(c, two); c.ok({ action: "cancel", ...S, id }); paid(c, two); return id; }, (id) => ({ action: "remove", ...S, id })],
  "missing": [pulled, (id) => ({ action: "missing", ...S, id, fromRow: 7 })],
  "found": [(c) => { const id = pulled(c); return c.ok({ action: "missing", ...S, id, fromRow: 7 }).missing[0].line; }, (line) => ({ action: "found", ...S, line })],
  "swap to the other owner": [(c) => { twin(c); const id = paid(c, [{ row: 7, qty: 1 }]); c.ok({ action: "confirmPull", ...S, id }); return id; },
    (id, c) => ({ action: "reassignPull", ...S, id, fromRow: 7, fromOwner: "Shared", toOwner: "Joel", toRow: 9 })],
  "filled with an outside card": [pulled, (id) => ({ action: "fulfillExternal", ...S, id, providingOwner: "Joel" })],
  "change a finish": [() => {}, () => ({ action: "changeFinish", ...S, scryfallId: "bulk", from: "normal" })],
  "log a batch": [() => {}, () => ({ action: "intake", ...S, location: "B09-01", rows: cards })],
  "undo a batch": [(c) => c.ok({ action: "intake", ...S, location: "B09-01", rows: cards }).logged.batch, (batch) => ({ action: "undoIntake", ...S, batch })],
  "move a batch to the next box": [(c) => c.ok({ action: "intake", ...S, location: "B09-02", rows: cards }).logged.batch, (batch) => ({ action: "refitBatch", ...S, batch })],
  "take a deck": [() => {}, () => ({ action: "deckTake", owner: "Joel", deck: "Test", text: "1 Lightning Bolt\n2 Arcane Signet" })],
  "return a deck": [deck, () => ({ action: "deckReturn", owner: "Joel", deck: "Test" })],
  "add a deck": [() => {}, () => ({ action: "deckAdd", owner: "Joel", deck: "Test", rows: cards })],
  "undo an added deck": [(c) => c.ok({ action: "deckAdd", owner: "Joel", deck: "Test", rows: cards }).added.batch, (batch) => ({ action: "deckUndoAdd", owner: "Joel", batch })],
  "return an added deck": [(c) => c.ok({ action: "deckAdd", owner: "Joel", deck: "Test", rows: cards }), () => ({ action: "deckReturn", owner: "Joel", deck: "Test" })],
  "record a TCGMP order": [() => {}, () => ({ action: "tcgmpSync", apply: true, orders: [{ order_id: "SG1", created: "2026-11-20T00:00:00Z",
    items: [{ name: "[X] Bulk Card", quantity: 2, collector: "1", foil: "0" }] }] })],
};

let failed = 0;
let stops = 0;
const fail = (name, at, what, got, want) => { failed += 1; console.log(`FAIL ${name}, stopped at write ${at}: ${what}\n  got  ${got}\n  want ${want}`); };
for (const [name, [setup, request]] of Object.entries(CASES)) {
  const start = () => { const c = world(); const req = { ...request(setup(c), c), rid: "tap-1" }; c.ok({ action: "list" }); c.writes = 0; return [c, req]; };
  let [c, req] = start();
  const before = c.state();
  c.ok(req);
  const total = c.writes;
  const after = c.state();
  if (after === before) fail(name, 0, "changed nothing", after, "a change");
  c.__cacheOn = true;
  const lost = c.api(req);  // it worked, but the answer never arrived
  if (!lost.ok || c.state() !== after) fail(name, total, "a repeated tap counted twice", lost.error || c.state(), after);
  for (let at = 1; at <= total; at++) {
    [c, req] = start();
    c.stopAt = at;
    c.api(req);
    c.stopped = false;  // the next request comes along
    c.stopAt = 0;
    stops += 1;
    c.ok({ action: "list" });
    const settled = c.state();
    const saved = settled === after;
    // Decks and batches may leave an empty new tab behind; state() skips those.
    if (settled !== before && !saved) fail(name, at, "left half done", settled, before);
    const again = c.api(req);
    if (c.state() !== after && !(saved && !again.ok)) fail(name, at, "the same tap again", again.error || c.state(), after);
    if (c.__props.STUCK) fail(name, at, "couldn't take back", c.__props.STUCK, "nothing stuck");
  }
}

// Someone sorted the sheet between the stop and the next request: those rows
// are left alone, and reported.
{
  const c = world();
  const id = paid(c, two);
  c.writes = 0;
  c.stopAt = 5;
  c.api({ action: "confirmPull", ...S, id });
  c.stopped = false;
  c.stopAt = 0;
  const rows = c.__books.S.Inventory.rows;
  rows.splice(1, 0, rows.pop());
  c.ok({ action: "list" });
  if (!/Inventory row 7/.test(c.ok({ action: "audit" }).stuck?.rows.join())) fail("sorted meanwhile", 5, "not reported", c.__props.STUCK, "row 7");
}
// What a buyer changes on their order, or the seller in the sheet.
{
  const c = world();
  const sync = (items) => c.ok({ action: "tcgmpSync", apply: true, orders: [{ order_id: "SG1", created: "2026-11-20T00:00:00Z", items }] }).tcgmp;
  const bulk = (quantity) => ({ name: "[X] Bulk Card", quantity, collector: "1", foil: "0" });
  const ring = { name: "[X] Sol Ring", quantity: 1, collector: "1", foil: "1" };
  const orders = () => c.ok({ action: "list" }).orders.filter((o) => o.tcgmp === "SG1");
  const expect = (name, got, want) => { if (JSON.stringify(got) !== JSON.stringify(want)) fail(name, 0, "", JSON.stringify(got), JSON.stringify(want)); };
  const says = (rows) => rows.map((r) => `${r.action}: ${r.problem || ""}`);
  expect("recorded", says(sync([bulk(2), ring])), ["pay: ", "pay: "]);
  expect("unchanged", says(sync([bulk(2), ring])), ["linked: ", "linked: "]);
  expect("fewer wanted", says(sync([bulk(1), ring])), ["linked: the sheet has 2, the buyer's order says 1", "linked: "]);
  expect("card dropped", says(sync([bulk(2)])).map((s) => s.slice(0, 40)), ["linked: ", "extra: the sheet has this card, but the "]);
  expect("nothing new recorded", orders().length, 2);
  expect("no items came back", says(sync([])), []);
  const o = orders().find((x) => x.name === "Bulk Card");
  c.ok({ action: "cancel", owner: o.owner, id: o.id, toPutBack: true });
  expect("cancelled here only", says(sync([bulk(2), ring])).map((s) => s.slice(0, 32)), ["linked: cancelled in the sheet, b", "linked: "].map((s) => s.slice(0, 32)));
  // Replaced by a card from outside: the cancelled line isn't the one to look at.
  const other = orders().find((x) => x.name === "Sol Ring");
  c.ok({ action: "fulfillExternal", owner: other.owner, id: other.id, providingOwner: other.owner === "Joel" ? "Shared" : "Joel" });
  expect("replaced from outside", sync([bulk(2), ring])[1].action, "done");
}

// A buyer gets the condition they bought, and nothing else is held for them.
{
  const c = world();
  const inv = c.__books.S.Inventory;
  const add = (condition, qty, location) => {
    const r = inv.rows[7].slice();
    Object.assign(r, { 0: location, 1: "Worn Card", 7: condition, 9: qty, 11: "worn" });
    inv.rows.push(r);
    inv.maxRows += 1;
    return inv.rows.length;
  };
  const sp = add("light_played", 2, "B06-01");
  const nm = add("near_mint", 2, "B06-02");
  const expect = (name, got, want) => { if (JSON.stringify(got) !== JSON.stringify(want)) fail(`condition: ${name}`, 0, "", JSON.stringify(got), JSON.stringify(want)); };
  const sync = (id, condition, quantity = 1) => c.ok({ action: "tcgmpSync", apply: true, orders: [{ order_id: id, created: "2026-11-20T00:00:00Z",
    items: [{ name: "[X] Worn Card", quantity, collector: "1", foil: "0", condition }] }] }).tcgmp[0];
  const order = (id) => c.ok({ action: "list" }).orders.find((o) => o.tcgmp === id);
  const free = () => c.stockBooks()[0].inv.rows.filter((r) => r.scryfallId === "worn").map((r) => r.free);
  sync("A", "NM");
  expect("near mint sale takes near mint", [order("A").pulls[0].row, order("A").condition, order("A").pulls[0].condition], [nm, "NM", "NM"]);
  expect("and holds only that", free(), [2, 1]);
  sync("B", "SP");
  expect("played sale takes the played one", [order("B").pulls[0].row, order("B").condition], [sp, "SP"]);
  const none = sync("C", "SP", 1) && sync("D", "SP");
  expect("never swapped for another", [none.action, none.why, !!order("D")], ["unmatched", "the buyer bought SP, but the boxes only have NM", false]);
  expect("the hold is for that condition", free(), [0, 1]);
  c.ok({ action: "offer", ...S, name: "Worn Card", scryfallId: "worn", finish: "normal", qty: 1, condition: "Near Mint" });
  expect("a recorded sale holds its own", free(), [0, 0]);
  expect("and says where", c.ok({ action: "list" }).orders.find((o) => o.scryfallId === "worn" && o.status === "Awaiting payment").locations.map((l) => l.row), [nm]);
  expect("no more to sell", /in SP|Only 0/.test(c.api({ action: "offer", ...S, name: "Worn Card", scryfallId: "worn", finish: "normal", qty: 1, condition: "Lightly Played" }).error), true);
  expect("already recorded stays as it is", sync("A", "NM").action, "linked");
  expect("words", ["", "near_mint", "Lightly Played", "SP", "played", "heavily_played", "poor", "odd one"].map((w) => c.conditionCode(w)), ["NM", "NM", "SP", "SP", "MP", "HP", "DMG", "ODD_ONE"]);
}

// The nightly check's view, before and after a stray pull.
{
  const c = world();
  pulled(c);
  c.ok({ action: "offer", owner: "Joel", name: "Arcane Signet", scryfallId: "sig", finish: "normal", qty: 1 });
  const { rows, orders } = c.ok({ action: "audit" });
  const got = JSON.stringify(rows.map((r) => [r.owner, r.row, r.pulled])) + orders.find((o) => o.pulledOn).status;
  if (got !== '[["Shared",7,1],["Shared",8,2]]Paid') fail("audit", 0, "", got, "rows 7 and 8");
  const b = c.ok({ action: "backup" }).backups[0].rows;
  if (b.Missing) fail("backup", 0, "", "Missing", "no Missing tab yet");
  c.ok({ action: "missing", ...S, id: orders.find((o) => o.pulledOn).id, fromRow: 7 });
  if (c.ok({ action: "backup" }).backups[0].rows.Missing !== 2) fail("backup", 0, "", "no Missing", "its header and one card");
}
console.log(failed ? `${failed} failed` : `${Object.keys(CASES).length} kinds of change, stopped at ${stops} places: all passed`);
process.exit(failed ? 1 : 0);
