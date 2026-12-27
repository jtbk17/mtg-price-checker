"""End-to-end check of the dashboard's Orders section: the real
docs/index.html in a real browser, its Apps Script calls answered by the
real google_apps_script.js running against fake spreadsheets
(test_orders_mocks.js) — so the sheet arithmetic (Pulled, Sold, In box),
the order flow and both files' version handling are tested together.

Run with `python test_orders_e2e.py` (needs `pip install playwright` and
`playwright install chromium`); exits non-zero if any check fails.
tests.yml runs it on every push touching either file.
"""
import csv
import functools
import http.server
import io
import json
import re
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding="utf-8")
REPO = Path(__file__).parent
SHOTS = Path(tempfile.mkdtemp())  # screenshots, for looking at a failure locally
API = "https://script.google.com/macros/s/TEST/exec"
html = (REPO / "docs" / "index.html").read_text(encoding="utf-8")
real = re.search(r'const SHEETS_API_URL = "([^"]*)";', html).group(1)
assert real.startswith("https://script.google.com/macros/s/")
test_html = html.replace(real, API)
off_html = html.replace(real, "")


def item(**k):
    base = {"name": "", "set_name": "Set", "printing": "Normal", "condition": "Near Mint", "owner": "Shared", "quantity": 1,
            "image_url": None, "latest_price": 10.0, "previous_price": 10.0, "cardkingdom_buylist_price": 3.0,
            "tcgmarketplace_price": 9.5, "tcgmarketplace_wtb_price": None, "history": [], "buylist_history": []}
    return {**base, **k}


watchlist = {"generated_at": "2026-11-15T00:00:00Z", "items": [
    item(name="Psychic Frog", card_id="frog", quantity=2, tcgmarketplace_wtb_price=9.0),
    item(name="Snap", card_id="snap", printing="Foil", owner="Joel", tcgmarketplace_wtb_price=5.0, latest_price=5.0, tcgmarketplace_price=5.2),
    item(name="No Offer", card_id="none"),
    item(name="Bulk Card", card_id="bulk", quantity=18, tcgmarketplace_wtb_price=1.0, latest_price=1.1, tcgmarketplace_price=1.2),
    item(name="Sol Ring", card_id="sol", printing="Foil", latest_price=28.0, tcgmarketplace_price=27.5, tcgmarketplace_listing_key="1|1|en|NM"),
]}
my_listings = {"generated_at": "2026-11-15T00:00:00Z", "listings": {"1|1|en|NM": {"quantity": 1, "price": 27.9}}}


def card(owner, cid, name, printing="Normal"):
    return {"owner": owner, "card_id": cid, "name": name, "set_name": "Set", "printing": printing, "condition": "Near Mint", "image_url": None}


sales = {"drops": [
    {"id": "2|1|en|NM@2026-11-15T10:00:00+00:00", "key": "2|1|en|NM", "qty_before": 1, "qty_after": 0, "price": 27.9,
     "detected_at": "2026-11-15T10:00:00+00:00", "cards": [card("Shared", "sol", "Sol Ring", "Foil"), card("Joel", "sol", "Sol Ring", "Foil")]},
    {"id": "3|0|en|NM@2026-11-15T11:00:00+00:00", "key": "3|0|en|NM", "qty_before": 2, "qty_after": 0, "price": 21.9,
     "detected_at": "2026-11-15T11:00:00+00:00", "cards": [card("Shared", "waste", "Wasteland")]},
    {"id": "9|0|en|NM@2026-11-15T12:00:00+00:00", "key": "9|0|en|NM", "qty_before": 1, "qty_after": 0, "price": 5.0,
     "detected_at": "2026-11-15T12:00:00+00:00", "cards": []},
]}

http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(REPO / "docs")))
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
threading.Thread(target=srv.serve_forever, daemon=True).start()
results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


with sync_playwright() as p:
    try:
        b = p.chromium.launch()
    except Exception:
        b = p.chromium.launch(channel="msedge")  # no bundled Chromium locally: use Edge
    ctx = b.new_context(viewport={"width": 1280, "height": 1000})
    gas = ctx.new_page()
    gas.set_content("<html><body></body></html>")
    gas.add_script_tag(path=str(REPO / "test_orders_mocks.js"))
    gas.add_script_tag(path=str(REPO / "google_apps_script.js"))
    calls = []
    lose = {"answers": 0}  # how many answers to "offer" go missing on the way back

    def api(route):
        body = route.request.post_data
        calls.append(json.loads(body)["action"])
        out = gas.evaluate("body => doPost({ postData: { contents: body } }).s", body)
        if lose["answers"] and calls[-1] == "offer":
            lose["answers"] -= 1
            route.abort()
            return
        route.fulfill(status=200, content_type="application/json", body=out, headers={"Access-Control-Allow-Origin": "*"})

    def open_dashboard(page_html, unfold=True):
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("dialog", lambda d: d.accept("1") if d.type == "prompt" else d.accept())
        pg.route(API, api)
        pg.route("**/index.html", lambda r: r.fulfill(status=200, content_type="text/html", body=page_html))
        pg.route("**/watchlist.json", lambda r: r.fulfill(json=watchlist))
        pg.route("**/my_listings.json", lambda r: r.fulfill(json=my_listings))
        pg.route("**/listing_sales.json", lambda r: r.fulfill(json=sales))
        pg.route("**/tcgmp_orders.json", lambda r: r.fulfill(json={"pending": []}))
        pg.add_init_script("localStorage.setItem('sellPlanOwner','')")
        if unfold:
            # Sections start folded; these checks are about what's inside them.
            pg.add_init_script("document.addEventListener('DOMContentLoaded', () => document.querySelectorAll('section.fold').forEach((s) => s.classList.remove('collapsed')))")
        pg.goto(f"{BASE}/index.html")
        pg.wait_for_timeout(800)
        return pg, errs

    pg, errs = open_dashboard(test_html)

    def cell(book, row, field):
        return gas.evaluate("([b,r,f]) => { const s=__books[b].Inventory; return s.getDataRange().getValues()[r][s.rows[0].indexOf(f)]; }", [book, row, field])

    def orders(book):
        return gas.evaluate("b => __books[b].Orders ? __books[b].Orders.getDataRange().getValues().map(r=>r.map(v=>v instanceof Date?'DATE':v)) : []", book)

    def tabs(book):
        return gas.evaluate("b => Object.keys(__books[b])", book)

    def sell(name):
        return pg.locator("#sell-plan .card", has_text=name)

    def order_card(text):
        return pg.locator("#orders-list .card", has_text=text)

    def looks_sold():
        return pg.locator("#orders-list .card", has_text="Looks sold?")

    def pull_from(where=""):
        # "pull from" until the pull is confirmed, "pulled from" after.
        return re.compile("pull(ed)? from" + re.escape(where))

    def confirm_pull(order):
        # Marking paid only assigns the rows; Pulled moves once this is tapped.
        order.get_by_role("button", name="Confirm pull").click(); pg.wait_for_timeout(100)
        ticks = order.locator('.card-actions input[type="checkbox"]')
        if ticks.count():  # several copies: one tick each
            [t.check() for t in ticks.all()]
            order.get_by_role("button", name="Confirm pull").click()
        pg.wait_for_timeout(600)

    def back_in_slot(text):
        pg.locator("#orders-list .card", has_text="Cancelled after pulling").filter(has_text=text).locator("text=Back in slot").click(); pg.wait_for_timeout(600)

    frog = lambda: sell("Psychic Frog")

    # ---- connecting ----
    check("section + nav link shown", pg.is_visible("#orders-section") and pg.is_visible("#orders-link"))
    check("connect form shown, no sale buttons yet", pg.is_visible("#orders-connect") and pg.locator("text=Sold to WTB buyer").count() == 0)
    pg.fill("#orders-passcode", "nope"); pg.click("#orders-connect button"); pg.wait_for_timeout(400)
    check("wrong passcode rejected", pg.is_visible("#orders-connect") and "Wrong passcode" in pg.inner_text("#orders-connect-error"))
    pg.fill("#orders-passcode", "pw"); pg.click("#orders-connect button"); pg.wait_for_timeout(600)
    check("connected", not pg.is_visible("#orders-connect"))

    # ---- old "WTB orders" tab upgraded in place ----
    o = orders("S")
    check("legacy tab renamed to Orders, columns added, old row kept",
          "WTB orders" not in tabs("S") and "Orders" in tabs("S") and o[0][-5:] == ["Type", "Source", "TCGMP order", "Pulled on", "Condition"] and o[1][0] == "legacy01", (tabs("S"), o[:2]))
    check("legacy order shows as WTB", "WTB · Shared" in order_card("Old Card").inner_text())

    # ---- buttons per card ----
    check("WTB button only on cards with an offer",
          frog().locator("text=Sold to WTB buyer").count() == 1 and sell("Psychic Frog").locator("text=Sold to WTB buyer").count() == 1
          and sell("No Offer").locator("text=Sold to WTB buyer").count() == 0
          and [b.strip() for b in sell("No Offer").locator("button:not(.copy-name):not(.finish-swap)").all_inner_texts()] == ["Sold to GOG", "Sold to CK direct"])
    check("listed card gets Sold on TCGMP instead",
          sell("Sol Ring").locator("text=Sold on TCGMP").count() == 1 and sell("Sol Ring").locator("text=Sold to WTB buyer").count() == 0)

    # ---- WTB flow ----
    check("copies box up front", frog().locator("input").count() == 1 and sell("No Offer").locator("input").count() == 0)
    frog().locator("input").fill("3"); frog().locator("text=Sold to WTB buyer").click()
    check("qty above copies rejected before sending", "Enter 1–2" in frog().inner_text())
    frog().locator("input").fill("2"); frog().locator("text=Sold to WTB buyer").click()
    check("confirm shows count and total", frog().locator("text=Record 2 at $9.00 = $18.00").count() == 1)
    frog().locator("text=Back").click()
    check("back keeps the chosen count", frog().locator("input").input_value() == "2")
    frog().locator("text=Sold to WTB buyer").click(); frog().locator("text=Record 2 at $9.00 = $18.00").click(); pg.wait_for_timeout(500)
    o = orders("S")
    check("WTB order row written with Type WTB", o[-1][1] == "Awaiting payment" and o[-1][6] == 2 and o[-1][13] == "WTB" and o[-1][14] == "", o[-1])
    check("sell card shows 2 in orders, no button left", "2 in orders" in frog().inner_text() and frog().locator("text=Sold to WTB buyer").count() == 0)
    pg.wait_for_timeout(400)
    where = order_card("Psychic Frog ×2").inner_text()
    check("awaiting order lists every box location up front, in box order",
          "In the box at B01-01 ×1 (row 2) · B01-02 ×1 (row 3)" in where and "B01-03" not in where, where)
    check("card not in the box says so", "None left in the box" in order_card("Old Card").inner_text())
    two = order_card("Psychic Frog ×2")
    two.locator("text=Buyer paid").click(); pg.wait_for_timeout(400)
    boxes = two.locator('.pick [type="checkbox"]')
    check("2 copies over two boxes: both pre-ticked with 1 each, button ready",
          boxes.count() == 2 and boxes.nth(0).is_checked() and boxes.nth(1).is_checked()
          and two.locator('.pick [type="number"]').nth(0).input_value() == "1" and "Picking 2 of 2" in two.inner_text()
          and two.locator("text=Pull 2 & mark paid").is_enabled())
    boxes.nth(1).uncheck()
    check("untick one: short of the order, button off", "Picking 1 of 2" in two.inner_text() and not two.locator("text=Pull 2 & mark paid").is_enabled())
    two.locator("text=Back").click(); pg.wait_for_timeout(300)
    order_card("Psychic Frog ×2").locator("text=Buyer cancelled").click(); pg.wait_for_timeout(500)
    check("awaiting order cancelled, Inventory untouched",
          "Cancelled" in order_card("Psychic Frog ×2").inner_text() and cell("S", 1, "Pulled") == "" and cell("S", 2, "Pulled") == "")
    frog().locator("input").fill("1"); frog().locator("text=Sold to WTB buyer").click(); frog().locator("text=Record 1 at $9.00").click(); pg.wait_for_timeout(500)
    c = order_card("Psychic Frog").filter(has_text="Awaiting drop-off")
    c.locator("text=Buyer paid").click(); pg.wait_for_timeout(400)
    labels = [" ".join(t.split()) for t in c.locator(".pick label").all_inner_texts()]
    check("picker lists both normal rows with row numbers, not the foil row",
          labels == ["B01-01 row 2 · 1 in box", "B01-02 row 3 · 1 in box"], labels)
    boxes = c.locator('.pick [type="checkbox"]')
    check("one location holds it all: just that one ticked",
          boxes.nth(0).is_checked() and not boxes.nth(1).is_checked() and c.locator('.pick [type="number"]').nth(1).is_disabled())
    boxes.nth(0).uncheck(); boxes.nth(1).check()
    c.locator("text=Pull 1 & mark paid").click(); pg.wait_for_timeout(500)
    check("paid: rows assigned, nothing pulled until confirmed", cell("S", 2, "Pulled") == "" and cell("S", 2, "In box") == 1)
    refused = gas.evaluate("""() => { const s = __books.S.Orders; const h = s.rows[0];
        const id = s.rows.find((x) => x[h.indexOf("Card")] === "Psychic Frog" && x[h.indexOf("Status")] === "Paid")[h.indexOf("Order")];
        return JSON.parse(doPost({postData:{contents: JSON.stringify({action:'droppedOffMany',passcode:'pw',orders:[{owner:'Shared',id}]})}}).s); }""")
    check("can't be dropped off before the pull is confirmed", not refused["ok"] and "Confirm Pull" in refused["error"], refused)
    confirm_pull(order_card(pull_from(" B01-02")))
    twice = gas.evaluate("""() => { const s = __books.S.Orders; const h = s.rows[0];
        const id = s.rows.find((x) => x[h.indexOf("Card")] === "Psychic Frog" && x[h.indexOf("Status")] === "Paid")[h.indexOf("Order")];
        return JSON.parse(doPost({postData:{contents: JSON.stringify({action:'confirmPull',passcode:'pw',owner:'Shared',id})}}).s); }""")
    check("confirming again is refused, and the button is gone", not twice["ok"] and "already confirmed" in twice["error"]
          and order_card(pull_from(" B01-02")).get_by_role("button", name="Confirm pull").count() == 0, twice)
    check("pull confirmed: Pulled=1 on B01-02 only", cell("S", 2, "Pulled") == 1 and cell("S", 2, "In box") == 0 and cell("S", 1, "Pulled") == "")
    check("paid order shows where it came from, with row", order_card(pull_from(" B01-02 (row 3)")).count() == 1)
    order_card(pull_from(" B01-02")).locator("text=Dropped off").click(); pg.wait_for_timeout(500)
    check("dropped off: Pulled -> Sold", cell("S", 2, "Pulled") == "" and cell("S", 2, "Sold") == 1 and cell("S", 2, "In box") == 0)

    # ---- one order, copies spread over several boxes ----
    bulk = lambda: sell("Bulk Card")
    bulk().locator("input").fill("10"); bulk().locator("text=Sold to WTB buyer").click()
    bulk().locator("text=Record 10 at $1.00 = $10.00").click(); pg.wait_for_timeout(600)
    bc = order_card("Bulk Card ×10")
    check("10 copies: every box location listed up front",
          "In the box at B05-01 ×6 (row 7) · B05-02 ×9 (row 8) · B05-03 ×3 (row 9)" in bc.inner_text(), bc.inner_text())
    bc.locator("text=Buyer paid").click(); pg.wait_for_timeout(400)
    qty = bc.locator('.pick [type="number"]')
    boxes = bc.locator('.pick [type="checkbox"]')
    check("no box has 10: pre-filled box by box (6 + 4), third unticked",
          [qty.nth(i).input_value() for i in range(2)] == ["6", "4"] and not boxes.nth(2).is_checked() and "Picking 10 of 10" in bc.inner_text())
    pg.set_viewport_size({"width": 390, "height": 900}); pg.wait_for_timeout(200)
    bc.scroll_into_view_if_needed(); bc.screenshot(path=SHOTS / "picker_phone.png")
    pg.set_viewport_size({"width": 1280, "height": 1000}); pg.wait_for_timeout(200)
    qty.nth(0).fill("1"); qty.nth(1).fill("7")
    check("totals follow edits", "Picking 8 of 10" in bc.inner_text() and not bc.locator("text=Pull 10 & mark paid").is_enabled())
    boxes.nth(2).check(); qty.nth(2).fill("4")
    check("more than that box holds is refused",
          "up to what's in the box" in bc.inner_text() and not bc.locator("text=Pull 10 & mark paid").is_enabled())
    qty.nth(2).fill("2")
    check("1 + 7 + 2 = 10: ready", "Picking 10 of 10" in bc.inner_text() and bc.locator("text=Pull 10 & mark paid").is_enabled())
    bc.locator("text=Pull 10 & mark paid").click(); pg.wait_for_timeout(600)
    confirm_pull(order_card("Bulk Card ×10"))
    check("each row gets its own Pulled", [cell("S", r, "Pulled") for r in (6, 7, 8)] == [1, 7, 2])
    o = orders("S")[-1]
    check("order records every location and row", o[8] == "B05-01 ×1, B05-02 ×7, B05-03 ×2" and o[9] == "7 ×1, 8 ×7, 9 ×2", o[8:10])
    check("order card shows the split",
          order_card(pull_from(" B05-01 ×1 (row 7), B05-02 ×7 (row 8), B05-03 ×2 (row 9)")).count() == 1)
    order_card("Bulk Card ×10").locator("text=Dropped off").click(); pg.wait_for_timeout(600)
    check("dropped off: each row's Pulled moved to its Sold",
          [cell("S", r, "Pulled") for r in (6, 7, 8)] == ["", "", ""] and [cell("S", r, "Sold") for r in (6, 7, 8)] == [1, 7, 2])
    bulk().locator("input").fill("7"); bulk().locator("text=Sold to WTB buyer").click()
    bulk().locator("text=Record 7 at $1.00 = $7.00").click(); pg.wait_for_timeout(600)
    bc = order_card("Bulk Card ×7")
    bc.locator("text=Buyer paid").click(); pg.wait_for_timeout(400)
    bc.locator("text=Pull 7 & mark paid").click(); pg.wait_for_timeout(600)
    confirm_pull(order_card("Bulk Card ×7"))
    check("second split (5 + 2) pulled", [cell("S", r, "Pulled") for r in (6, 7, 8)] == [5, 2, ""])
    order_card("Bulk Card ×7").get_by_role("button", name="Cancelled", exact=True).click(); pg.wait_for_timeout(600)
    check("cancel after a split pull: still out of the boxes", [cell("S", r, "Pulled") for r in (6, 7, 8)] == [5, 2, ""])
    back_in_slot("Bulk Card ×7")
    check("back in slot after a split pull puts every row back", [cell("S", r, "Pulled") for r in (6, 7, 8)] == ["", "", ""])

    # ---- manual listing sale ----
    sell("Sol Ring").locator("text=Sold on TCGMP").click(); sell("Sol Ring").locator("text=Record 1 at $27.90").click(); pg.wait_for_timeout(500)
    o = orders("S")
    check("manual listing order: Type Listing, listed price, no source",
          o[-1][2] == "Sol Ring" and o[-1][7] == 27.9 and o[-1][13] == "Listing" and o[-1][14] == "", o[-1])
    check("order card labelled Listing", "Listing · Shared" in order_card("Sol Ring").filter(has_text="Awaiting drop-off").inner_text())

    # ---- Listing orders via drops ("Looks sold?" UI sunsetted in dc9ea39f; set up state via API) ----
    gas.evaluate(
        "s => doPost({postData:{contents: JSON.stringify({action:'offer',passcode:'pw',owner:'Joel',name:'Sol Ring',scryfallId:'sol',finish:'foil',qty:1,type:'Listing',source:s})}}).s",
        sales["drops"][0]["id"])
    oj = orders("J")
    check("recorded into Joel's sheet with the drop as source",
          oj[-1][2] == "Sol Ring" and oj[-1][13] == "Listing" and oj[-1][14] == sales["drops"][0]["id"], oj[-1:])
    dup = gas.evaluate(
        "s => JSON.parse(doPost({postData:{contents: JSON.stringify({action:'offer',passcode:'pw',owner:'Joel',scryfallId:'sol',finish:'foil',qty:1,type:'Listing',source:s})}}).s)",
        sales["drops"][0]["id"])
    check("same drop can't be recorded twice", not dup["ok"] and "already recorded" in dup["error"], dup)
    dup2 = gas.evaluate(
        "s => JSON.parse(doPost({postData:{contents: JSON.stringify({action:'offer',passcode:'pw',owner:'Shared',scryfallId:'sol',finish:'foil',qty:1,type:'Listing',source:s})}}).s)",
        sales["drops"][0]["id"])
    check("...not even into the other owner's sheet", not dup2["ok"] and "already recorded" in dup2["error"], dup2)
    gas.evaluate(
        "s => doPost({postData:{contents: JSON.stringify({action:'offer',passcode:'pw',owner:'Shared',name:'Wasteland',scryfallId:'waste',finish:'normal',qty:1,type:'Listing',source:s})}}).s",
        sales["drops"][1]["id"])
    check("drop recorded with chosen copies", orders("S")[-1][2] == "Wasteland" and orders("S")[-1][6] == 1)
    pg.reload(); pg.wait_for_timeout(1000)
    wc = order_card("Wasteland").filter(has_text="Awaiting drop-off")
    pg.wait_for_timeout(400)
    check("single location shown as Take from", "Take from B04-02 ×2 (row 6)" in wc.inner_text(), wc.inner_text())
    wc.locator("text=Buyer paid").click(); pg.wait_for_timeout(400); wc.locator("text=Pull 1 & mark paid").click(); pg.wait_for_timeout(500)
    confirm_pull(order_card("Wasteland").filter(has_text=pull_from("")))
    check("listing order runs the same paid flow", cell("S", 5, "Pulled") == 1 and cell("S", 5, "In box") == 1)
    rec = lambda **kw: pg.evaluate("(i) => sellRecommendationFor(i)", {"latest_price": 57.99, "cardkingdom_buylist_price": 32.0,
                                                                         "tcgmarketplace_price": 88.88, "tcgmarketplace_wtb_price": 43.21, **kw})
    # Card Kingdom's USD price is used 1:1 as SGD, as on TCGMP.
    check("list price is capped at Card Kingdom's price, not a lone high listing", rec()["route"] == "list" and rec()["price"] == 57.99, rec())
    check("...a cheaper listing is still undercut", rec(tcgmarketplace_price=50.0)["price"] == 49.9, rec(tcgmarketplace_price=50.0))
    check("a played copy is capped at its share of Card Kingdom's price", rec(condition="Lightly Played")["price"] == 49.29, rec(condition="Lightly Played"))
    check("...and an unknown condition is never priced", rec(condition="Sorta Ok")["route"] == "review")
    pg.reload(); pg.wait_for_timeout(1000)

    # ---- fewer round trips (Apps Script v4) ----
    n = len(calls); pg.reload(); pg.wait_for_timeout(1200)
    # (v6 adds one read for Add cards, which needs no lock and no list.)
    check("loading: box locations come with the list, no call per order", calls[n:] == ["list", "intakeStatus"], calls[n:])
    check("waiting orders still show where to take them", "Take from B02-01 ×1 (row 3)" in order_card("Sol Ring").filter(has_text="Joel").inner_text())

    # ---- deleting cancelled orders ----
    joel_sol = lambda: order_card("Sol Ring").filter(has_text="Joel")
    n = len(calls); joel_sol().locator("text=Buyer cancelled").click(); pg.wait_for_timeout(600)
    check("a change is one call (its answer carries the list)", calls[n:] == ["cancel"], calls[n:])
    check("only cancelled orders get Delete",
          pg.locator("#orders-list .card", has_text="Awaiting drop-off").locator("text=Delete").count() == 0
          and pg.locator("#orders-list .card", has_text=pull_from("")).locator("text=Delete").count() == 0
          and joel_sol().locator("text=Delete").count() == 1)
    rows_before = len(orders("J"))
    joel_sol().locator("text=Delete").click(); pg.wait_for_timeout(600)
    check("Delete removes the order's row", len(orders("J")) == rows_before - 1 and joel_sol().count() == 0)
    check("its Looks sold? flag stays answered", looks_sold().count() == 0)
    pg.reload(); pg.wait_for_timeout(1000)
    check("...after a reload too", looks_sold().count() == 0 and joel_sol().count() == 0)
    waiting = order_card("Old Card")
    refused = gas.evaluate(
        "id => JSON.parse(doPost({postData:{contents: JSON.stringify({action:'remove',passcode:'pw',owner:'Shared',id})}}).s)", "legacy01")
    check("the script refuses to delete an order that isn't cancelled", not refused["ok"] and "Only cancelled" in refused["error"], refused)

    # ---- Apps Script v5: undo, fee, editable price, both sale kinds ----
    def card_for(text, status):
        return order_card(text).filter(has_text=status)

    bulk().locator("input").fill("1"); bulk().locator("text=Sold to WTB buyer").click()
    check("confirm shows what you get after TCGMP's 4%", "You get $0.96 after TCGMP's 4%" in bulk().inner_text())
    bulk().locator(".price-input").fill("2.5")
    check("price can be changed before recording", bulk().locator("text=Record 1 at $2.50").count() == 1
          and "You get $2.40 after TCGMP's 4%" in bulk().inner_text())
    bulk().locator("text=Record 1 at $2.50").click(); pg.wait_for_timeout(600)
    o = orders("S")[-1]
    check("edited price is what's recorded", o[2] == "Bulk Card" and o[7] == 2.5, o)
    check("order card shows the after-fee amount", "You get $2.40 after TCGMP's 4%" in card_for("Bulk Card", "Awaiting drop-off").inner_text())
    bc = card_for("Bulk Card", "Awaiting drop-off")
    bc.locator("text=Buyer paid").click(); pg.wait_for_timeout(400); bc.locator("text=Pull 1 & mark paid").click(); pg.wait_for_timeout(600)
    confirm_pull(card_for("Bulk Card", pull_from("")).filter(has_text="$2.50"))
    row_pulled = lambda: [cell("S", r, "Pulled") for r in (6, 7, 8)]
    after_paid = row_pulled()
    card_for("Bulk Card", pull_from("")).locator("text=Undo paid").click(); pg.wait_for_timeout(600)
    check("Undo paid: back to awaiting payment, copies back in the box",
          card_for("Bulk Card", "Awaiting drop-off").count() == 1 and row_pulled() == ["", "", ""] and after_paid != ["", "", ""])
    bc = card_for("Bulk Card", "Awaiting drop-off")
    bc.locator("text=Buyer paid").click(); pg.wait_for_timeout(400); bc.locator("text=Pull 1 & mark paid").click(); pg.wait_for_timeout(600)
    confirm_pull(card_for("Bulk Card", pull_from("")).filter(has_text="$2.50"))
    sold_before = [cell("S", r, "Sold") for r in (6, 7, 8)]
    card_for("Bulk Card", pull_from("")).locator("text=Dropped off").click(); pg.wait_for_timeout(600)
    card_for("Bulk Card ", "Sold · dropped off").filter(has_text="$2.50").locator("text=Undo drop-off").click(); pg.wait_for_timeout(600)
    check("Undo drop-off: back to paid, Sold moved back to Pulled",
          [cell("S", r, "Sold") for r in (6, 7, 8)] == sold_before and row_pulled() == after_paid
          and card_for("Bulk Card", pull_from("")).filter(has_text="$2.50").count() == 1)
    card_for("Bulk Card", pull_from("")).filter(has_text="$2.50").get_by_role("button", name="Cancelled", exact=True).click(); pg.wait_for_timeout(600)
    back_in_slot("$2.50")
    check("cancel after paid, then back in slot, puts it back", row_pulled() == ["", "", ""])
    card_for("Bulk Card", "Cancelled").filter(has_text="$2.50").locator("text=Undo cancel").click(); pg.wait_for_timeout(600)
    check("Undo cancel (was paid): same rows assigned, waiting to be confirmed", row_pulled() == ["", "", ""]
          and card_for("Bulk Card", pull_from("")).filter(has_text="$2.50").count() == 1)
    confirm_pull(card_for("Bulk Card", pull_from("")).filter(has_text="$2.50"))
    check("...and confirming pulls them again", row_pulled() == after_paid)
    old_undo = gas.evaluate("""() => { const s = __books.S.Orders; const h = s.rows[0];
        const r = s.rows.find((x) => x[h.indexOf("Card")] === "Old Card"); return r[h.indexOf("Status")]; }""")
    gas.evaluate("""() => { const s = __books.S.Orders; const h = s.rows[0];
        const r = s.rows.find((x) => x[h.indexOf("Card")] === "Psychic Frog" && x[h.indexOf("Status")] === "Sold");
        r[h.indexOf("Closed")] = new Date(Date.now() - 25 * 3600 * 1000); }""")
    pg.reload(); pg.wait_for_timeout(1200)
    check("no Undo once a change is over 24 hours old",
          card_for("Psychic Frog", "Sold · dropped off").locator("text=Undo drop-off").count() == 0 and old_undo == "Awaiting payment")

    # ---- paid orders: pick list in box order, several dropped off at once ----
    panel = pg.locator("#orders-paid")
    lines = [" ".join(t.split()) for t in panel.locator(".pick-list li").all_inner_texts()]
    check("paid panel lists every paid order in box order",
          len(lines) >= 2 and lines == sorted(lines) and any("Bulk Card" in t for t in lines), lines)
    check("drop-off button waits for a tick", not panel.locator("text=Tick the ones you dropped off").is_enabled())
    panel.locator("text=Select all").click()
    n_paid = len(lines)
    check("select all ticks every one", panel.locator(f"text=Mark {n_paid} dropped off").is_enabled())
    n = len(calls)
    panel.locator(f"text=Mark {n_paid} dropped off").click(); pg.wait_for_timeout(800)
    check("all dropped off in one call", calls[n:] == ["droppedOffMany"] and panel.is_hidden()
          and order_card(pull_from("")).count() == 0, calls[n:])
    check("their copies moved from Pulled to Sold", row_pulled() == ["", "", ""])

    # ---- the pick list split by whose boxes, then by box ----
    # Paid orders already pulled: two in Joel's boxes (B01, B02), one in Shared's.
    gas.evaluate("""() => {
      const add = (book, row) => { const s = __books[book].Orders || (__books[book].Orders = new Sheet("Orders", [ORDER_HEADERS.slice()]));
        const h = s.rows[0]; s.rows.push(h.map((name) => name in row ? row[name] : "")); };
      const pull = (book, r) => { const s = __books[book].Inventory; s.rows[r - 1][s.rows[0].indexOf("Pulled")] = 1; };
      const S = __books.S.Inventory;
      S.rows.push(["B01-05", "Pick Me", "X", "Set", "1", "normal", "rare", "near_mint", "en", 1, "$1", "pickme", "2026-11-01", "", "", "", "", ""]);
      pull("S", S.rows.length); pull("J", 2); pull("J", 3);
      const base = { Status: "Paid", Qty: 1, "Price (USD)": 2, Offered: new Date(), Paid: new Date(), "Pulled on": new Date(), Type: "WTB" };
      add("S", Object.assign({ Order: "grp-s1", Card: "Pick Me", Set: "Set", Finish: "normal", "Scryfall ID": "pickme", Location: "B01-05", "Inventory row": S.rows.length }, base));
      add("J", Object.assign({ Order: "grp-j1", Card: "Snap", Set: "Set", Finish: "foil", "Scryfall ID": "snap", Location: "B01-01", "Inventory row": 2 }, base));
      add("J", Object.assign({ Order: "grp-j2", Card: "Sol Ring", Set: "Set", Finish: "foil", "Scryfall ID": "sol", Location: "B02-01", "Inventory row": 3 }, base));
    }""")
    pg.reload(); pg.wait_for_timeout(1500)
    owners = [" ".join(t.split()) for t in panel.locator(".pick-owner h4").all_inner_texts()]
    joel = panel.locator(".pick-owner", has_text="Joel's boxes")
    joel_boxes = [" ".join(t.split()) for t in joel.locator(".pick-box > .meta").all_inner_texts()]
    check("pick list: one group per owner's boxes", owners == ["Joel's boxes", "Shared's boxes"], owners)
    check("...then one per box, in walking order", joel_boxes == ["Box B01 · 1 copy", "Box B02 · 1 copy"], joel_boxes)
    check("each line says which finish to grab",
          "Foil" in joel.locator(".pick-box", has_text="Box B01").locator("li").inner_text()
          and "Normal" in panel.locator(".pick-owner", has_text="Shared's boxes").locator("li").inner_text()
          and joel.locator(".finish-tag.shiny").count() == 2)
    check("...each order under its own box", "Snap" in joel.locator(".pick-box", has_text="Box B01").inner_text()
          and "Sol Ring" in joel.locator(".pick-box", has_text="Box B02").inner_text()
          and "Pick Me" in panel.locator(".pick-owner", has_text="Shared's boxes").inner_text())
    joel.locator(".pick-box", has_text="Box B02").locator("input").check()
    panel.locator("text=Mark 1 dropped off").click(); pg.wait_for_timeout(800)
    status = gas.evaluate("""() => { const out = {}; for (const b of ["S", "J"]) { const s = __books[b].Orders; const h = s.rows[0];
        s.rows.slice(1).forEach((r) => { if (String(r[0]).startsWith("grp-")) out[r[0]] = r[h.indexOf("Status")]; }); } return out; }""")
    check("ticking one line drops off exactly that order", status == {"grp-s1": "Paid", "grp-j1": "Paid", "grp-j2": "Sold"}, status)
    panel.locator("text=Select all").click(); panel.locator("text=Mark 2 dropped off").click(); pg.wait_for_timeout(800)
    check("...and the rest go together", panel.is_hidden())
    # Joel's two copies back in the box for the checks further down.
    gas.evaluate("""() => { const s = __books.J.Inventory; const h = s.rows[0];
        [1, 2].forEach((i) => { s.rows[i][h.indexOf("Sold")] = ""; s.rows[i][h.indexOf("Pulled")] = ""; }); }""")

    # ---- sales summary ----
    tiles = [" ".join(t.split()) for t in pg.locator("#orders-summary > div").all_inner_texts()]
    gross = gas.evaluate("""() => { let g = 0; for (const b of Object.values(__books)) { const s = b.Orders; if (!s) continue;
        const h = s.rows[0]; s.rows.slice(1).forEach((r) => { if (r[h.indexOf("Status")] === "Sold") g += r[h.indexOf("Price (USD)")] * r[h.indexOf("Qty")]; }); }
        return Math.round(g * 100) / 100; }""")
    net = f"${gross * 0.96:,.2f}"
    check("summary: all-time sales after the 4% fee", any(t.startswith("All time") and net in t for t in tiles), (net, tiles))
    check("summary: nothing paid but not dropped off now", any(t.startswith("Paid, not dropped off $0.00") for t in tiles), tiles)

    # ---- a summary per drop-off (same owner, same date) ----
    import re as _re
    sold_copies = gas.evaluate("""() => { let n = 0; for (const b of Object.values(__books)) { const s = b.Orders; if (!s) continue;
        const h = s.rows[0]; s.rows.slice(1).forEach((r) => { if (r[h.indexOf("Status")] === "Sold") n += Number(r[h.indexOf("Qty")]); }); } return n; }""")
    panel_drops = pg.locator("#orders-dropoffs")
    lines = [" ".join(t.split()) for t in panel_drops.locator("summary").all_inner_texts()]
    shown = sum(int(_re.search(r"(\d+) cop", t).group(1)) for t in lines)
    check("drop-offs: a panel with one line per owner and day", panel_drops.is_visible() and "Drop-offs" in panel_drops.inner_text() and len(lines) >= 1, lines)
    check("...copies add up to every sold copy", shown == sold_copies, (shown, sold_copies, lines))
    check("...each shows its net after fees and lists its cards", all("$" in t for t in lines)
          and panel_drops.locator(".dropoff li").count() >= len(lines), lines)
    owners_shown = panel_drops.locator(".pick-owner h4").all_inner_texts()
    check("...grouped by owner", len(owners_shown) == len(set(o.split()[0] for o in owners_shown)) and len(owners_shown) >= 1, owners_shown)

    # ---- a listed card that also has a WTB offer ----
    watchlist["items"].append(item(name="Both Ways", card_id="both", printing="Foil", latest_price=28.0, tcgmarketplace_price=27.5,
                                   tcgmarketplace_wtb_price=20.0, tcgmarketplace_listing_key="5|1|en|NM"))
    my_listings["listings"]["5|1|en|NM"] = {"quantity": 1, "price": 26.9}
    pg.reload(); pg.wait_for_timeout(1200)
    both = sell("Both Ways")
    check("listed card with a WTB offer can be recorded either way",
          both.locator("text=Sold on TCGMP").count() == 1 and both.locator("text=Sold to WTB buyer").count() == 1)
    both.locator("text=Sold to WTB buyer").click()
    check("...and the WTB route uses the offer's price", both.locator(".price-input").input_value() == "20.00")
    both.locator("text=Back").click()

    # ---- the list cache: served between changes, refreshed by every change ----
    def api_list():
        return json.loads(gas.evaluate("() => doPost({postData:{contents: JSON.stringify({action:'list',passcode:'pw'})}}).s"))

    gas.evaluate("() => { __cacheOn = true; __cache = {}; }")
    api_list()
    gas.evaluate("() => { const s = __books.S.Orders; s.rows.push(s.rows[1].slice()); s.rows[s.rows.length - 1][0] = 'byhand01'; }")
    cached_ids = [o["id"] for o in api_list()["orders"]]
    gas.evaluate("() => { const s = __books.S.Orders; const h = s.rows[0]; s.rows[s.rows.length - 1][h.indexOf('Status')] = 'Cancelled'; s.rows[s.rows.length - 1][h.indexOf('Closed')] = new Date(); }")
    changed = json.loads(gas.evaluate("() => doPost({postData:{contents: JSON.stringify({action:'remove',passcode:'pw',owner:'Shared',id:'byhand01'})}}).s"))
    check("list is cached between changes (a hand edit shows within the minute, not instantly)",
          "byhand01" not in cached_ids and changed["ok"] and "byhand01" not in [o["id"] for o in changed["orders"]], changed.get("error"))
    gas.evaluate("() => { __cacheOn = false; }")

    # ---- Sold to GOG: GOG Cash, no fee, pull then sold at the store ----
    watchlist["items"].append(item(name="Wasteland", card_id="waste", quantity=2, cardkingdom_buylist_price=10.0,
                                   latest_price=14.0, tcgmarketplace_price=13.5))
    pg.reload(); pg.wait_for_timeout(1500)

    def waste_row(field):
        return gas.evaluate("""f => { const s = __books.S.Inventory; const h = s.rows[0];
            const r = s.getDataRange().getValues().find((x) => x[h.indexOf("Scryfall ID")] === "waste" && x[h.indexOf("Location")] === "B04-02");
            return Number(r[h.indexOf(f)]) || 0; }""", field)

    waste = sell("Wasteland")
    check("Sold to GOG on a card GOG buys", waste.locator("text=Sold to GOG").count() == 1)
    check("...and on every card with a GOG price, not just 'Sell to GOG' ones", sell("No Offer").locator("text=Sold to GOG").count() == 1)
    waste.locator("text=Sold to GOG").click()
    check("GOG Cash price, no TCGMP fee", waste.locator(".price-input").input_value() == "11.50" and "GOG Cash, no fee" in waste.inner_text())
    waste.locator("text=Record 1 at $11.50").click(); pg.wait_for_timeout(700)
    o = orders("S")[-1]
    check("recorded as a GOG order", o[2] == "Wasteland" and o[7] == 11.5 and o[13] == "GOG" and o[1] == "Awaiting payment", o)
    wc = lambda status: order_card("Wasteland").filter(has_text=status)
    card_text = wc("To pull for GOG").inner_text()
    check("order says where to take it from", "To pull for GOG" in card_text and "B04-02" in card_text and "GOG Cash, no fee" in card_text, card_text)
    pulled0, sold0 = waste_row("Pulled"), waste_row("Sold")
    wc("To pull for GOG").locator("text=Pull it").click(); pg.wait_for_timeout(400)
    wc("To pull for GOG").locator("text=Pull 1 for GOG").click(); pg.wait_for_timeout(700)
    wc("bring to GOG").get_by_role("button", name="Confirm I pulled it").click(); pg.wait_for_timeout(700)
    check("pulled: Pulled +1 on its row", waste_row("Pulled") == pulled0 + 1)
    check("then: bring to GOG", wc("bring to GOG").count() == 1 and wc("bring to GOG").locator("text=Sold at GOG").count() == 1)
    check("pick list marks it as going to GOG", "to GOG" in pg.inner_text("#orders-paid"))
    wc("bring to GOG").locator("text=Sold at GOG").click(); pg.wait_for_timeout(700)
    check("sold at GOG: Pulled back, Sold +1", waste_row("Pulled") == pulled0 and waste_row("Sold") == sold0 + 1)
    check("shows as sold at GOG, can be undone", wc("Sold at GOG").count() == 1 and wc("Sold at GOG").locator("text=Undo sold").count() == 1)
    tiles = [" ".join(t.split()) for t in pg.locator("#orders-summary > div").all_inner_texts()]
    by_type = gas.evaluate("""() => { const g = { GOG: 0, other: 0 }; for (const b of Object.values(__books)) { const s = b.Orders; if (!s) continue;
        const h = s.rows[0]; s.rows.slice(1).forEach((r) => { if (r[h.indexOf("Status")] === "Sold")
          g[r[h.indexOf("Type")] === "GOG" ? "GOG" : "other"] += r[h.indexOf("Price (USD)")] * r[h.indexOf("Qty")]; }); }
        return g; }""")
    net = f"${by_type['other'] * 0.96 + by_type['GOG']:,.2f}"
    check("summary: GOG sales count in full, no 4% off them", by_type["GOG"] == 11.5 and any(t.startswith("All time") and net in t for t in tiles), (net, tiles))

    # ---- Add cards: a ManaBox CSV logged behind the next empty slot ----
    MANABOX = ["Name", "Set code", "Set name", "Collector number", "Foil", "Rarity", "Quantity", "ManaBox ID", "Scryfall ID",
               "Purchase price", "Misprint", "Altered", "Signed", "Condition", "Language", "Proxy", "Purchase price currency", "Added"]

    def uid(n):
        return f"{n:08x}-0000-4000-8000-000000000000"

    def mb(name, n, qty=1, price="1.50", foil="normal", added="2026-11-21T03:04:34.722382Z"):
        return [name, "msh", "Marvel Super Heroes", str(100 + n), foil, "rare", str(qty), str(n), uid(n), price,
                "FALSE", "FALSE", "FALSE", "near_mint", "en", "FALSE", "USD", added]

    def csv_bytes(rows, header=MANABOX):
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\r\n").writerows([header] + rows)
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    def pick(rows, name="ManaBox_Inbox.csv", header=MANABOX):
        pg.set_input_files("#intake input[type=file]", files=[{"name": name, "mimeType": "text/csv", "buffer": csv_bytes(rows, header)}])
        pg.wait_for_timeout(300)

    def intake_api(**params):
        body = json.dumps({"passcode": "pw", **params})
        return json.loads(gas.evaluate("b => doPost({ postData: { contents: b } }).s", body))

    def inv_rows(book):
        return gas.evaluate("b => __books[b].Inventory.rows.map(r => r.slice())", book)

    def log_rows(book):
        return gas.evaluate("b => __books[b]['Intake log'] ? __books[b]['Intake log'].rows.map(r => r.map(v => v instanceof Date ? 'DATE' : v)) : []", book)

    intake = pg.locator("#intake")
    pg.reload(); pg.wait_for_timeout(1500)
    check("Add cards: section and nav link shown once connected", pg.is_visible("#intake-section") and pg.is_visible("#intake-link"))
    check("Add cards: Shared's next empty slot follows the highest one (B05-03)", "Next empty slot: B05-04" in intake.inner_text(), intake.inner_text())

    batch_a = [mb('Thor, God of Thunder', 1, price="16.99", foil="foil"), mb('Avengers "Assemble!"', 2, qty=2), mb("Castle Doom", 3, price="")]
    s_before = len(inv_rows("S"))
    pick(batch_a)
    check("preview: cards, rows and what they cost", "4 cards in 3 rows" in intake.inner_text() and "bought for $19.99" in intake.inner_text(), intake.inner_text())
    check("preview: logs behind the next empty slot", intake.locator("text=Log 4 cards → B05-04").count() == 1)
    n = len(calls)
    intake.locator("text=Log 4 cards → B05-04").click(); pg.wait_for_timeout(800)
    rows = inv_rows("S")
    new = rows[s_before:]
    H = rows[0]
    c = lambda name: H.index(name)
    check("one call logs the batch", calls[n:] == ["intake", "list"], calls[n:])
    check("rows added at the bottom, behind B05-04", len(new) == 3 and all(r[c("Location")] == "B05-04" for r in new), new)
    check("name with a comma and quotes kept whole", new[0][c("Name")] == "Thor, God of Thunder" and new[1][c("Name")] == 'Avengers "Assemble!"')
    check("columns mapped like the Staging tab",
          new[0][c("Foil")] == "foil" and new[1][c("Qty")] == 2 and new[0][c("Price (USD)")] == 16.99 and new[2][c("Price (USD)")] == ""
          and new[0][c("Scryfall ID")] == uid(1) and new[0][c("Set name")] == "Marvel Super Heroes" and new[0][c("Collector #")] == "101"
          and new[0][c("Condition")] == "near_mint" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", new[0][c("Date logged")]), new[0])
    check("Sold/Pulled left blank, In box and Value never written (they're formulas)",
          all(len(r) <= c("In box") for r in new) and all((r + [""] * 20)[c("Sold")] == "" and (r + [""] * 20)[c("Pulled")] == "" for r in new), new)
    check("In box counts the new copies", cell("S", s_before + 1, "In box") == 2)
    lg = log_rows("S")
    check("Intake log tab records the batch",
          lg and lg[0][:3] == ["Batch", "Logged", "Location"] and lg[1][2] == "B05-04" and lg[1][3] == 4 and lg[1][4] == 3
          and lg[1][5] == s_before + 1 and lg[1][6] == "2026-11-21T03:04:34.722382Z", lg)
    check("what now: write the slot on the divider, move Inbox to Collection",
          "Logged 4 cards behind B05-04" in intake.inner_text() and "move Inbox to Collection" in intake.inner_text())
    check("next empty slot moves on", "Next empty slot: B05-05" in intake.inner_text() and "Last batch: 4 cards → B05-04" in intake.inner_text())

    pick(batch_a)
    check("same file again: flagged, Log disabled", "This file was already logged" in intake.inner_text()
          and not intake.locator("text=Log 4 cards").is_enabled(), intake.inner_text())
    again = intake_api(action="intake", owner="Shared", location="B05-05",
                       rows=[{"name": "Castle Doom", "scryfallId": uid(3), "qty": 1, "added": "2026-11-21T03:04:34.722382Z"}])
    check("...and the script refuses it too", not again["ok"] and "already logged behind B05-04" in again["error"], again)
    pick([mb("Castle Doom", 3), mb("New Card", 4, added="2026-11-22T09:00:00.000000Z")])
    check("Inbox not emptied in ManaBox: says which cards and what to do",
          "1 card in this file was already logged" in intake.inner_text() and "move them from Inbox to Collection" in intake.inner_text(), intake.inner_text())
    intake.locator("text=Cancel").click()

    pg.select_option("#intake .intake-owner select", "Joel"); pg.wait_for_timeout(200)
    check("Joel's sheet: its own next slot", "Next empty slot: B02-02" in intake.inner_text(), intake.inner_text())
    pick(batch_a)
    check("a file logged in the other sheet is caught too", "already logged in Shared's sheet" in intake.inner_text(), intake.inner_text())
    big = [mb("Big Stack", 5, qty=120, added="2026-11-22T10:00:00.000000Z")]
    pick(big)
    check("more than a slot holds: warned, still allowed", "more than a slot holds (100)" in intake.inner_text()
          and intake.locator("text=Log 120 cards → B02-02").is_enabled(), intake.inner_text())
    opts = pg.locator("#intake .intake-slot option").all_inner_texts()
    check("slot choices: next empty, then part-full slots with room", opts[0] == "B02-02 — next empty slot" and "B01-01 — 99 free" in opts, opts)
    pg.select_option("#intake .intake-slot", "B01-01"); pg.wait_for_timeout(200)
    check("picked slot: room left shown, button follows", "B01-01 has room for 99 more" in intake.inner_text()
          and intake.locator("text=Log 120 cards → B01-01").count() == 1, intake.inner_text())
    intake.locator("text=Cancel").click()
    pg.select_option("#intake .intake-owner select", "Shared"); pg.wait_for_timeout(200)

    pick([["Foo", "Bar"], ["1", "2"]], name="notes.csv", header=["Card", "Count"])
    check("not a ManaBox export: says so", "doesn't look like a ManaBox CSV export" in intake.inner_text(), intake.inner_text())
    bad = intake_api(action="intake", owner="Shared", location="box 5", rows=[{"name": "X", "scryfallId": uid(9), "qty": 1}])
    bad_id = intake_api(action="intake", owner="Shared", location="B05-05", rows=[{"name": "X", "scryfallId": "nope", "qty": 1}])
    check("script checks the slot and every row", "isn't a slot like B01-10" in bad["error"] and "has no Scryfall ID" in bad_id["error"], (bad, bad_id))
    check("...and writes nothing when it refuses", len(inv_rows("S")) == s_before + 3)

    # undo: only the latest batch, only while untouched
    last_row = s_before + 3
    gas.evaluate(f"() => {{ const s = __books.S.Inventory; s.rows[{last_row - 1}][s.rows[0].indexOf('Sold')] = 1; }}")
    intake.locator("text=Undo").click(); pg.wait_for_timeout(700)
    check("undo refused once a card is sold", "already sold or pulled" in intake.inner_text() and len(inv_rows("S")) == last_row, intake.inner_text())
    gas.evaluate(f"() => {{ const s = __books.S.Inventory; s.rows[{last_row - 1}][s.rows[0].indexOf('Sold')] = ''; }}")
    intake.locator("text=Undo").click(); pg.wait_for_timeout(700)
    check("undo takes the batch back out", len(inv_rows("S")) == s_before and "Next empty slot: B05-04" in intake.inner_text()
          and "Last batch" not in intake.inner_text(), intake.inner_text())
    check("...and marks it undone in the log", log_rows("S")[1][8] == "DATE")
    pick(batch_a)
    check("an undone file can be logged again", intake.locator("text=Log 4 cards → B05-04").is_enabled())
    intake.locator("text=Log 4 cards → B05-04").click(); pg.wait_for_timeout(800)
    # the same cards rescanned (new Added stamps): asked about, not refused
    rescanned = [r[:17] + ["2026-11-28T08:07:25.935423Z"] for r in batch_a]
    s_rows = len(inv_rows("S"))
    pick(rescanned)
    intake.locator("text=Log 4 cards → B05-05").click(); pg.wait_for_timeout(800)
    check("same cards as an earlier batch: warned, nothing written yet",
          "same 4 cards as the batch behind B05-04" in intake.inner_text() and len(inv_rows("S")) == s_rows, intake.inner_text())
    intake.locator("text=Log anyway → B05-05").click(); pg.wait_for_timeout(800)
    check("Log anyway logs them", len(inv_rows("S")) == s_rows + 3 and "Logged 4 cards behind B05-05" in intake.inner_text(), intake.inner_text())
    twin = intake_api(action="intakeStatus")["intake"]["Shared"]["undoable"]
    intake_api(action="undoIntake", owner="Shared", batch=twin)
    gas.evaluate("() => { const s = __books.S.Inventory; s.rows.push(s.rows[1].slice()); }")
    st = intake_api(action="intakeStatus")["intake"]["Shared"]
    refused = intake_api(action="undoIntake", owner="Shared", batch=st["undoable"])
    check("undo refused once rows are added below the batch", not refused["ok"] and "added below" in refused["error"], refused)
    gas.evaluate("() => { __books.S.Inventory.rows.pop(); }")
    gas.evaluate("""() => { const s = __books.S['Intake log']; const h = s.rows[0];
        const live = s.rows.filter((r, i) => i > 0 && !r[h.indexOf('Undone')]);
        live[live.length - 1][h.indexOf('Logged')] = new Date(Date.now() - 25 * 3600 * 1000); }""")
    st = intake_api(action="intakeStatus")["intake"]["Shared"]
    old_undo = intake_api(action="undoIntake", owner="Shared", batch=st["recent"][0]["batch"])
    check("no undo after 24 hours", st["undoable"] is None and not old_undo["ok"], old_undo)

    # a bigger batch than the tab has rows for, and the last slot of a box
    gas.evaluate("() => { const s = __books.J.Inventory; s.rows.push(s.rows[2].slice()); s.rows[s.rows.length - 1][0] = 'B02-10'; s.maxRows = s.rows.length; }")
    check("after a box's last slot: the next box", intake_api(action="intakeStatus")["intake"]["Joel"]["next"] == "B03-01")
    j_before = len(inv_rows("J"))
    many = [{"name": f"Card {i}", "scryfallId": uid(100 + i), "qty": 1, "added": "2026-11-22T11:00:00Z"} for i in range(12)]
    out = intake_api(action="intake", owner="Joel", location="B03-01", rows=many)
    check("rows inserted when the tab runs out", out["ok"] and len(inv_rows("J")) == j_before + 12 and out["logged"]["firstRow"] == j_before + 1, out.get("error"))
    check("the answer carries the fresh status and orders", out["intake"]["Joel"]["next"] == "B03-02")
    gas.evaluate("() => { const s = __books.J.Inventory; s.rows.splice(" + str(j_before - 1) + "); }")
    pg.reload(); pg.wait_for_timeout(1500)
    pick([mb("Phone Card", 7, added="2026-11-22T12:00:00.000000Z")])
    pg.set_viewport_size({"width": 390, "height": 900}); pg.wait_for_timeout(300)
    check("Add cards at phone width: no horizontal scroll", not pg.evaluate("document.documentElement.scrollWidth > innerWidth"))
    pg.locator("#intake-section").screenshot(path=SHOTS / "intake_phone.png")
    pg.set_viewport_size({"width": 1280, "height": 1000}); pg.wait_for_timeout(200)
    intake.locator("text=Cancel").click()

    # ---- slots per box, and moving a batch between boxes ----
    pg.reload(); pg.wait_for_timeout(1500)
    pg.select_option("#intake .intake-owner select", "Joel"); pg.wait_for_timeout(200)
    box_row = pg.locator("#intake .intake-box")
    check("box being filled and its slots", "Box B02 holds" in box_row.inner_text() and "1 used" in box_row.inner_text()
          and box_row.locator("input").input_value() == "10" and not box_row.locator("text=Save").is_enabled(), box_row.inner_text())
    pick([mb("Box Card", 20, added="2026-11-28T10:00:00Z")])
    intake.locator("text=Log 1 card → B02-02").click(); pg.wait_for_timeout(800)
    box_row.locator("input").fill("2"); box_row.locator("text=Save").click(); pg.wait_for_timeout(800)
    check("set how many slots a box holds: next slot follows", "Next empty slot: B03-01" in intake.inner_text()
          and box_row.locator("input").input_value() == "2", intake.inner_text())
    tab = gas.evaluate("() => __books.J.Boxes.rows.map(r => r.slice(0, 2))")
    check("saved on the sheet's Boxes tab", tab == [["Box", "Slots"], ["B02", 2]], tab)
    box_row.locator("input").fill("1"); box_row.locator("text=Save").click(); pg.wait_for_timeout(800)
    check("not fewer than the slots already used", "already has cards up to slot 2" in intake.inner_text()
          and intake_api(action="intakeStatus")["intake"]["Joel"]["box"]["slots"] == 2, intake.inner_text())
    box_row.locator("input").fill("12"); box_row.locator("text=Save").click(); pg.wait_for_timeout(800)
    check("a longer box: more slots, any time", "Next empty slot: B02-03" in intake.inner_text(), intake.inner_text())

    locations = lambda: [r[0] for r in inv_rows("J") if r[1] == "Box Card"]
    intake.locator("text=Doesn't fit → move to B03-01").click(); pg.wait_for_timeout(800)
    st = intake_api(action="intakeStatus")["intake"]["Joel"]
    check("doesn't fit: batch moves to the next box's first slot", locations() == ["B03-01"] and "Last batch: 1 card → B03-01" in intake.inner_text(), locations())
    check("...the old box now holds one fewer", gas.evaluate("() => __books.J.Boxes.rows[1][1]") == 1 and st["next"] == "B03-02", st["next"])
    check("...and the log follows the move", log_rows("J")[-1][2] == "B03-01", log_rows("J")[-1])
    intake.locator("text=Fits in B02 → move to B02-02").click(); pg.wait_for_timeout(800)
    check("fits after all: moved back into the previous box", locations() == ["B02-02"]
          and gas.evaluate("() => __books.J.Boxes.rows[1][1]") == 2 and "Next empty slot: B03-01" in intake.inner_text(), locations())
    gas.evaluate("() => { const s = __books.J.Inventory; const h = s.rows[0]; s.rows.find((r) => r[1] === 'Box Card')[h.indexOf('Pulled')] = 1; }")
    intake.locator("text=Doesn't fit → move to B03-01").click(); pg.wait_for_timeout(800)
    check("not once a card is pulled", "already sold or pulled" in intake.inner_text() and locations() == ["B02-02"], intake.inner_text())
    gas.evaluate("() => { const s = __books.J.Inventory; const h = s.rows[0]; s.rows.find((r) => r[1] === 'Box Card')[h.indexOf('Pulled')] = ''; }")
    intake.locator("text=Undo").click(); pg.wait_for_timeout(800)
    check("a moved batch can still be undone", locations() == [], locations())
    pg.set_viewport_size({"width": 390, "height": 900}); pg.wait_for_timeout(300)
    check("box controls at phone width: no horizontal scroll", not pg.evaluate("document.documentElement.scrollWidth > innerWidth"))
    pg.set_viewport_size({"width": 1280, "height": 1000}); pg.wait_for_timeout(200)
    gas.evaluate("() => { delete __books.J.Boxes; }")

    # ---- Joel keeps one copy of each card, and every Secret Lair card ----
    watchlist["items"].extend([
        item(name="Lightning Bolt", card_id="bolt-a", set_name="Alpha", owner="Joel", tcgmarketplace_price=1.0, latest_price=1.2, tcgmarketplace_wtb_price=0.9),
        item(name="Lightning Bolt", card_id="bolt-b", set_name="Beta", printing="Foil", owner="Joel", tcgmarketplace_price=20.0, latest_price=22.0, tcgmarketplace_wtb_price=19.0),
        item(name="Arcane Signet", card_id="sig-sl", set_name="Secret Lair Drop", owner="Joel", tcgmarketplace_wtb_price=4.0),
        item(name="Arcane Signet", card_id="sig", set_name="Commander Legends", owner="Joel", quantity=2, tcgmarketplace_wtb_price=1.0, latest_price=1.1, tcgmarketplace_price=1.2),
        item(name="Galaxy Sword", card_id="sword", set_name="Secret Lair Drop", owner="Joel", tcgmarketplace_wtb_price=12.0, latest_price=14.0, tcgmarketplace_price=13.5),
    ])
    pg.reload(); pg.wait_for_timeout(1500)

    def plan(name, set_name):
        return pg.locator("#sell-plan .card", has_text=name).filter(has=pg.locator("div.meta", has_text=re.compile(f"^{re.escape(set_name)}$")))

    def offer_api(card_id, finish="normal", qty=1, name="Lightning Bolt", **extra):
        body = json.dumps({"action": "offer", "passcode": "pw", "owner": "Joel", "scryfallId": card_id, "finish": finish,
                           "name": name, "set": "Set", "qty": qty, "price": 1, **extra})
        return json.loads(gas.evaluate("b => doPost({ postData: { contents: b } }).s", body))

    def cancel_api(order_id):
        gas.evaluate("id => doPost({ postData: { contents: JSON.stringify({ action: 'cancel', passcode: 'pw', owner: 'Joel', id }) } })", order_id)

    snap = sell("Snap")
    check("Joel's only copy: Keep, nothing to sell", "Keep" in snap.inner_text() and "Joel's play copy" in snap.inner_text()
          and snap.locator("button:not(.copy-name):not(.finish-swap)").count() == 0, snap.inner_text())
    alpha, beta = plan("Lightning Bolt", "Alpha"), plan("Lightning Bolt", "Beta")
    check("two printings: the cheapest is kept by default", "Joel's play copy (cheapest printing)" in alpha.inner_text()
          and alpha.locator("text=Sold to WTB buyer").count() == 0, alpha.inner_text())
    check("...and the other can be sold, saying which is kept", beta.locator("text=Sold to WTB buyer").count() == 1
          and "play copy is Alpha · Normal" in beta.inner_text(), beta.inner_text())
    sword = plan("Galaxy Sword", "Secret Lair Drop")
    check("Secret Lair: always kept", "Secret Lair — Joel keeps every copy" in sword.inner_text() and sword.locator("button:not(.copy-name):not(.finish-swap)").count() == 0)
    sig = plan("Arcane Signet", "Commander Legends")
    check("Secret Lair copies don't count as the play copy: a regular one is kept too",
          "Joel's play copy" in sig.inner_text() and "1 kept, 1 to sell" in sig.inner_text()
          and sig.locator("input").count() == 0 and sig.locator("text=Sold to WTB buyer").count() == 1, sig.inner_text())
    check("Shared's cards aren't held back", "Keep" not in frog().inner_text() and frog().locator("text=Sold to WTB buyer").count() == 1)
    pg.select_option("#sell-plan-route", "keep"); pg.wait_for_timeout(300)
    kept = sorted({" ".join(t.split()[:2]) for t in pg.locator("#sell-plan .card .name").all_inner_texts()})
    check("filter: Keep lists Joel's kept cards", kept == ["Arcane Signet", "Galaxy Sword", "Lightning Bolt", "Snap"], kept)
    pg.select_option("#sell-plan-route", ""); pg.wait_for_timeout(300)

    # the script refuses on its own, whatever the dashboard shows
    last = offer_api("snap", "foil", name="Snap")
    check("script: Joel's last copy can't be sold", not last["ok"] and "last Snap" in last["error"], last)
    sl = offer_api("sword", name="Galaxy Sword")
    check("script: nor a Secret Lair card", not sl["ok"] and "Secret Lair" in sl["error"], sl)
    first = offer_api("bolt-b", "foil")
    second = offer_api("bolt-a")
    check("script: neither printing can go — Joel keeps one of each variant", not first["ok"] and not second["ok"] and "last Lightning Bolt" in first["error"] and "last Lightning Bolt" in second["error"], (first, second))
    two_sig = offer_api("sig", qty=2, name="Arcane Signet")
    one_sig = offer_api("sig", qty=1, name="Arcane Signet")
    check("script: with a Secret Lair copy, a regular one is still kept", not two_sig["ok"] and one_sig["ok"], (two_sig, one_sig))
    cancel_api(one_sig["order"]["id"])
    sl_keep = json.loads(gas.evaluate("""() => doPost({ postData: { contents: JSON.stringify({ action: 'keep', passcode: 'pw', owner: 'Joel',
        name: 'Arcane Signet', scryfallId: 'sig-sl', finish: 'normal' }) } }).s"""))
    check("script: a Secret Lair printing can't be the play copy", not sl_keep["ok"] and "Secret Lair" in sl_keep["error"], sl_keep)
    detected = offer_api("snap", "foil", name="Snap", type="Listing", source="drop-x")
    check("script: a sale already seen on TCGMP is still recorded", detected["ok"], detected)
    cancel_api(detected["order"]["id"])

    # choosing the play copy
    pg.reload(); pg.wait_for_timeout(1500)
    check("the play copy itself has no toggle", plan("Lightning Bolt", "Alpha").locator("text=Keep this one instead").count() == 0)
    plan("Lightning Bolt", "Beta").locator("text=Keep this one instead").click(); pg.wait_for_timeout(800)
    alpha, beta = plan("Lightning Bolt", "Alpha"), plan("Lightning Bolt", "Beta")
    check("choose another printing: it's kept instead", "Joel's play copy (chosen)" in beta.inner_text()
          and beta.locator("text=Sold to WTB buyer").count() == 0 and alpha.locator("text=Sold to WTB buyer").count() == 1, beta.inner_text())
    tab = gas.evaluate("() => __books.J['Play copies'].rows.map(r => r.slice(0, 4))")
    check("choice saved in Joel's sheet (Play copies tab)", tab == [["Card", "Scryfall ID", "Finish", "Set"], ["Lightning Bolt", "bolt-b", "foil", "Beta"]], tab)
    chosen = offer_api("bolt-b", "foil")
    other = offer_api("bolt-a")
    check("script: play copy choice is a UI hint; both variants still kept", not chosen["ok"] and "last Lightning Bolt" in chosen["error"] and not other["ok"] and "last Lightning Bolt" in other["error"], (chosen, other))

    # ---- tap a name to copy it (cards to list, and listed) ----
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
    watchlist["items"].extend([
        item(name="Jwari Disruption // Jwari Ruins", card_id="jwari", quantity=2),
        item(name="Copy Me", card_id="copyme", tcgmarketplace_listing_key="7|0|en|NM"),
    ])
    my_listings["listings"]["7|0|en|NM"] = {"quantity": 1, "price": 9.4}
    pg.reload(); pg.wait_for_timeout(1500)
    clip = lambda: pg.evaluate("() => navigator.clipboard.readText()")
    two = sell("Jwari Disruption")
    check("a card to list has a tappable name", "Not yet listed" in two.inner_text() and two.locator(".copy-name").count() == 1, two.inner_text())
    two.locator(".copy-name").click(); pg.wait_for_timeout(300)
    check("copies only the front name", clip() == "Jwari Disruption", clip())
    check("...and says so", pg.locator("#sell-plan .copy-name", has_text="Copied ✓").count() == 1)
    pg.wait_for_timeout(1300)
    check("...then shows the name again", "Jwari Disruption // Jwari Ruins" in two.locator(".name").inner_text())
    listed = sell("Copy Me")
    listed.locator(".copy-name").click(); pg.wait_for_timeout(300)
    check("listed cards too, just the name", "Listed ×1" in listed.inner_text() and clip() == "Copy Me", clip())
    check("WTB, GOG and kept cards too", frog().locator(".copy-name").count() == 1 and sell("Snap").locator(".copy-name").count() == 1)
    frog().locator(".copy-name").click(); pg.wait_for_timeout(300)
    check("...copying that card's name", clip() == frog().locator(".copy-name").get_attribute("data-name"), clip())
    check("names elsewhere on the page copy too", pg.locator("#orders-list .copy-name, #watchlist .copy-name, #deals .copy-name").count() >= 0
          and pg.locator(".copy-name").count() > pg.locator("#sell-plan .copy-name").count())

    # ---- safety ----
    frog().locator("text=Sold to WTB buyer").click(); frog().locator("text=Record 1 at $9.00").click(); pg.wait_for_timeout(500)
    c = order_card("Psychic Frog").filter(has_text="Awaiting drop-off")
    c.locator("text=Buyer paid").click(); pg.wait_for_timeout(400); c.locator("text=Pull 1 & mark paid").click(); pg.wait_for_timeout(500)
    confirm_pull(order_card(pull_from(" B01-01 (row 2)")))
    gas.evaluate("() => { const r = __books.S.Inventory.rows; __slot = r[1][0]; r[1][0] = 'B99-99'; }")
    before = gas.evaluate("() => JSON.stringify(__books.S.Inventory.rows)")
    order_card(pull_from(" B01-01 (row 2)")).locator("text=Dropped off").click(); pg.wait_for_timeout(500)
    check("a slot that's gone from the sheet: nothing written",
          "fix Sold/Pulled by hand" in pg.inner_text("#orders-list") and gas.evaluate("() => JSON.stringify(__books.S.Inventory.rows)") == before)
    gas.evaluate("() => { __props.PASSCODE = 'new'; }")
    order_card(pull_from(" B01-01 (row 2)")).locator("text=Dropped off").click(); pg.wait_for_timeout(500)
    check("revoked passcode -> connect form back, sale buttons gone",
          pg.is_visible("#orders-connect") and pg.locator("text=Sold to WTB buyer").count() == 0 and pg.locator("text=Sold on TCGMP").count() == 0)
    check("no page errors", not errs, errs)
    gas.evaluate("() => { __props.PASSCODE = 'pw'; }")
    pg.fill("#orders-passcode", "pw"); pg.click("#orders-connect button"); pg.wait_for_timeout(600)
    pg.locator("#orders-section").screenshot(path=SHOTS / "orders_desktop.png")
    pg.set_viewport_size({"width": 390, "height": 900}); pg.wait_for_timeout(300)
    check("phone width: no horizontal scroll", not pg.evaluate("document.documentElement.scrollWidth > innerWidth"))
    pg.locator("#orders-section").screenshot(path=SHOTS / "orders_phone.png")

    # ---- the old script still deployed (no listing support) ----
    gas.evaluate("() => { const list = ACTIONS.list; ACTIONS.list = (r) => { const out = list(r); delete out.dismissed; delete out.version; return out; }; }")
    # ...and, like v3, changes answer without the list.
    gas.evaluate("""() => { const real = doPost; doPost = (e) => { const out = JSON.parse(real(e).s);
        if (JSON.parse(e.postData.contents).action !== "list") { delete out.orders; delete out.dismissed; delete out.version; }
        return { s: JSON.stringify(out) }; }; }""")
    old, old_errs = open_dashboard(test_html)
    ob = old.locator("#sell-plan .card", has_text="Bulk Card")
    ob.locator("input").fill("7"); ob.locator("text=Sold to WTB buyer").click()
    ob.locator("text=Record 7 at $1.00 = $7.00").click(); old.wait_for_timeout(600)
    oc = old.locator("#orders-list .card", has_text="Bulk Card ×7").filter(has_text="Awaiting drop-off")
    oc.locator("text=Buyer paid").click(); old.wait_for_timeout(400)
    before = gas.evaluate("() => JSON.stringify(__books.S.Inventory.rows)")
    oc.locator("text=Pull 7 & mark paid").click(); old.wait_for_timeout(400)
    check("old script: no Delete button", old.locator("#orders-list .card", has_text="Cancelled").count() > 0
          and old.locator("#orders-list .card", has_text="Cancelled").locator("text=Delete").count() == 0)
    check("old script + split: asks to update the script, writes nothing",
          "Update the Apps Script to pull from several" in oc.inner_text() and gas.evaluate("() => JSON.stringify(__books.S.Inventory.rows)") == before)
    n = len(calls); oc.locator("text=Back").click(); oc.locator("text=Buyer cancelled").click(); old.wait_for_timeout(700)
    check("old script: a change falls back to fetching the list", calls[n:] == ["cancel", "list"]
          and "Cancelled" in old.locator("#orders-list .card", has_text="Bulk Card ×7").first.inner_text(), calls[n:])
    check("old script: Add cards asks for the script update", "update the Apps Script" in old.inner_text("#intake"))
    check("old script: no box controls", old.locator(".intake-box").count() == 0)
    check("old script: no Sold to GOG button", old.locator("text=Sold to GOG").count() == 0)
    check("old script: no drops, WTB still works",
          old.locator("#orders-list .card", has_text="Looks sold?").count() == 0
          and old.locator("text=Sold to WTB buyer").count() >= 1 and not old_errs, old_errs)

    # ---- sections start folded ----
    fp, fold_errs = open_dashboard(test_html, unfold=False)
    folded = fp.evaluate("() => [...document.querySelectorAll('section.fold')].map((s) => [s.id, s.classList.contains('collapsed')])")
    check("every main section starts folded", len(folded) == 9 and all(c for _, c in folded), folded)
    check("folded: heading only", fp.is_visible("#sell-plan-section h2") and not fp.is_visible("#sell-plan")
          and not fp.is_visible("#sell-plan-owner"))
    fp.evaluate("() => localStorage.removeItem('sheetsPasscode')"); fp.reload(); fp.wait_for_timeout(800)
    check("folded Orders hides the passcode box too", fp.is_visible("#orders-section h2") and not fp.is_visible("#orders-connect"))
    fp.evaluate("() => localStorage.setItem('sheetsPasscode', 'pw')"); fp.reload(); fp.wait_for_timeout(1000)
    fp.click("#sell-plan-section h2")
    check("tap the heading: it opens", fp.is_visible("#sell-plan") and fp.is_visible("#sell-plan-owner")
          and fp.get_attribute("#sell-plan-section h2", "aria-expanded") == "true")
    fp.click("#sell-plan-section h2")
    check("tap again: folded", not fp.is_visible("#sell-plan"))
    fp.click("nav.jump a[href='#watchlist-section']"); fp.wait_for_timeout(200)
    check("menu link opens its section", fp.is_visible("#watchlist") and not fp.is_visible("#sell-plan"))
    fp.goto(f"{BASE}/"); fp.goto(f"{BASE}/index.html#orders-section"); fp.wait_for_timeout(1000)
    check("a link to #orders-section (Telegram's) opens Orders", fp.is_visible("#orders-list") and not fp.is_visible("#watchlist"))
    fp.focus("#movers-section h2"); fp.keyboard.press("Enter")
    check("keyboard: Enter opens a section", fp.is_visible("#movers-section .movers-columns"))
    fp.set_viewport_size({"width": 390, "height": 900}); fp.wait_for_timeout(200)
    check("folded page at phone width: no horizontal scroll", not fp.evaluate("document.documentElement.scrollWidth > innerWidth"))
    fp.screenshot(path=SHOTS / "folded_phone.png", full_page=True)
    check("no page errors when folded", not fold_errs, fold_errs)

    # ---- decks: cards taken out of the boxes, and put back ----
    gas.goto("about:blank")  # fresh sheets
    gas.set_content("<html><body></body></html>")
    gas.add_script_tag(path=str(REPO / "test_orders_mocks.js"))
    gas.add_script_tag(path=str(REPO / "google_apps_script.js"))
    dk, dk_errs = open_dashboard(test_html)
    decks = dk.locator("#decks")

    def joel(name, finish=None):
        rows = inv_rows("J")
        col = {h: i for i, h in enumerate(rows[0])}
        return [{h: (r[i] if i < len(r) else "") for h, i in col.items()} for r in rows[1:]
                if r[col["Name"]] == name and (finish is None or r[col["Foil"]] == finish)]

    check("Decks: section and nav link shown once connected", dk.is_visible("#decks-section") and dk.is_visible("#decks-link")
          and "No cards are out in decks" in decks.inner_text())
    decks.locator(".deck-name").fill("Burn")
    decks.locator(".deck-text").fill("Deck\n1 Lightning Bolt *F*\n1x Sol Ring (CMM) 217\n1 Mountain Goat\n\nMaybeboard\n1 Snap")
    decks.locator("text=Show what to pull").click(); dk.wait_for_timeout(600)
    plan = decks.locator(".deck-plan").inner_text() if decks.locator(".deck-plan").count() else decks.inner_text()
    check("Decks: preview lists slots, missing cards, and skips the maybeboard",
          "2 cards of 3" in plan and "B01-02" in plan and "B02-01" in plan and "Mountain Goat" in plan and "Snap" not in plan, plan)
    check("Decks: preview writes nothing", not joel("Sol Ring")[0]["Pulled"])
    decks.locator("text=Take 2 cards out").click(); dk.wait_for_timeout(700)
    check("Decks: taking marks them pulled, the foil asked for",
          joel("Sol Ring")[0]["Pulled"] == 1 and joel("Lightning Bolt", "foil")[0]["Pulled"] == 1
          and not joel("Lightning Bolt", "normal")[0]["Pulled"], joel("Lightning Bolt"))
    check("Decks: the deck is listed", "Burn · 2 cards out" in decks.inner_text(), decks.inner_text())
    again = intake_api(action="deckTake", owner="Joel", deck="burn", text="1 Snap")
    check("Decks: adding to a deck with cards out asks first", not again.get("ok") and (again.get("details") or again).get("deckExists")
          and not joel("Snap")[0]["Pulled"], again)
    shared = intake_api(action="deckPreview", owner="Shared", text="1 Sol Ring")
    check("Decks: Joel only", not shared.get("ok"), shared)

    decks.locator(".deck-unlogged").check(); dk.wait_for_timeout(200)
    decks.locator(".deck-name").fill("Old Deck")
    j_before = len(inv_rows("J"))
    dk.set_input_files("#decks input[type=file]", files=[{"name": "old.csv", "mimeType": "text/csv",
        "buffer": csv_bytes([mb("Deck Only Card", 21, qty=2), mb("Snap", 22)])}])
    dk.wait_for_timeout(300)
    check("Decks: unlogged deck preview counts its cards", "3 cards to add" in decks.inner_text(), decks.inner_text())
    decks.locator("text=Add as this deck").click(); dk.wait_for_timeout(700)
    added = joel("Deck Only Card")
    check("Decks: unlogged cards are added already out, at the deck",
          len(inv_rows("J")) == j_before + 2 and added[0]["Location"] == "Deck: Old Deck" and added[0]["Pulled"] == 2, added)
    check("Decks: both decks listed", "Old Deck · 3 cards out" in decks.inner_text(), decks.inner_text())
    decks.locator(".deck-undo-add button").click(); dk.wait_for_timeout(700)
    check("Decks: undo takes them back out of the sheet", len(inv_rows("J")) == j_before and "Old Deck" not in decks.locator(".deck-list").inner_text())

    intake_api(action="deckAdd", owner="Joel", deck="Old Deck", rows=[
        {"name": "Deck Only Card", "setCode": "msh", "setName": "S", "collector": "121", "foil": "normal", "rarity": "rare",
         "qty": 2, "price": "1.50", "scryfallId": uid(21), "condition": "near_mint", "language": "en"}])
    dk.reload(); dk.wait_for_timeout(1500)
    old_deck = decks.locator("details[data-deck='Old Deck']")
    old_deck.locator("summary").click()
    old_deck.locator("text=Return whole deck").click(); dk.wait_for_timeout(700)
    home = joel("Deck Only Card")[0]
    check("Decks: returning a never-boxed deck gives it a slot and says where",
          re.fullmatch(r"B\d\d-\d\d", home["Location"]) and not home["Pulled"] and home["Location"] in decks.locator(".deck-result").inner_text(),
          (home, decks.inner_text()))
    burn = decks.locator("details[data-deck='Burn']")
    burn.locator("summary").click()
    burn.locator("li", has_text="Sol Ring").locator("text=Return").click(); dk.wait_for_timeout(700)
    check("Decks: returning one card leaves the rest out",
          not joel("Sol Ring")[0]["Pulled"] and joel("Lightning Bolt", "foil")[0]["Pulled"] == 1 and "Burn · 1 card out" in decks.inner_text(),
          decks.inner_text())
    dk.set_viewport_size({"width": 390, "height": 900}); dk.wait_for_timeout(300)
    check("Decks at phone width: no horizontal scroll", not dk.evaluate("document.documentElement.scrollWidth > innerWidth"))
    dk.locator("#decks-section").screenshot(path=SHOTS / "decks_phone.png")
    check("Decks: no page errors", not dk_errs, dk_errs)

    off = ctx.new_page()
    off.route("**/index.html", lambda r: r.fulfill(status=200, content_type="text/html", body=off_html))
    off.route("**/watchlist.json", lambda r: r.fulfill(json=watchlist))
    off.route("**/tcgmp_orders.json", lambda r: r.fulfill(json={"pending": []}))
    off.goto(f"{BASE}/index.html"); off.wait_for_timeout(600)
    check("blank SHEETS_API_URL: section hidden, no buttons",
          not off.is_visible("#orders-section") and not off.is_visible("#orders-link") and off.locator("text=Sold to WTB buyer").count() == 0)
    print("api calls:", len(calls))
    # ---- TCGMP sync ----
    gas.evaluate("""() => { const s = __books.J.Inventory; for (const [loc, name, foil, qty, id] of [
        ['B09-01', 'Zed Card', 'normal', 2, 'zed'], ['B09-02', 'Two Ways', 'normal', 1, 'two'], ['B09-03', 'Two Ways', 'foil', 1, 'two']]) {
      s.rows.push([loc, name, 'X', 'Set', '1', foil, 'rare', 'near_mint', 'en', qty, '$1', id, '2026-11-01', '', '', '', '', '']); s.maxRows = s.rows.length; } }""")
    gas.evaluate("""() => doPost({ postData: { contents: JSON.stringify({ action: 'offer', passcode: 'pw', owner: 'Joel',
        name: 'Zed Card', scryfallId: 'zed', finish: 'normal', qty: 1, type: 'Listing', price: 1 }) } })""")
    tcg = [{"order_id": "SG1", "items": [{"name": "[X] Zed Card (V2 - Showcase)", "quantity": 1, "collector": "1"}]},
           {"order_id": "SG2", "items": [{"name": "[X] Two Ways", "quantity": 1, "collector": "1"}]},
           {"order_id": "SG3", "items": [{"name": "[X] Zed Card", "quantity": 1, "collector": "1"}]}]
    before = inv_rows("J")
    plan = intake_api(action="tcgmpSync", orders=tcg)["tcgmp"]
    check("tcgmp: preview matches listing order; both-finishes waits for a pick; the spare copy is matched too", [p["action"] for p in plan] == ["pay", "unmatched", "pay"], plan)
    check("tcgmp: preview writes nothing", inv_rows("J") == before)
    out = intake_api(action="tcgmpSync", orders=tcg, apply=True)
    applied = [p for p in out["tcgmp"] if p.get("action") == "pay"]
    check("tcgmp: apply adds a Paid order per copy with its slot", [(p["orderId"], p["location"]) for p in applied] == [("SG1", "B09-01"), ("SG3", "B09-01")], applied)
    after = inv_rows("J")
    again = intake_api(action="tcgmpSync", orders=tcg, apply=True)["tcgmp"]
    check("tcgmp: a second sync pulls nothing more", again[0]["action"] == "linked" and inv_rows("J") == after, again)
    zed_rows = gas.evaluate("() => readOrders('Joel').orders.filter(o => o.tcgmp === 'SG1')")
    intake_api(action="confirmPull", owner="Joel", id=zed_rows[0]["id"])
    intake_api(action="droppedOff", owner="Joel", id=zed_rows[0]["id"])
    check("tcgmp: dropped off stays done", intake_api(action="tcgmpSync", orders=tcg[:1], apply=True)["tcgmp"][0]["action"] == "done")

    # the same through the dashboard's buttons
    gas.evaluate("""() => { const s = __books.J.Inventory; s.rows.push(['B09-04', 'Button Card', 'X', 'Set', '1', 'normal', 'rare', 'near_mint', 'en', 1, '$1', 'btn', '2026-11-01', '', '', '', '', '']); s.maxRows = s.rows.length; }""")
    tp, tp_errs = open_dashboard(test_html)
    tp.route("**/tcgmp_orders.json", lambda r: r.fulfill(json={"exported_at": "2026-11-20T10:00:00+08:00", "pending": [
        {"order_id": "SG9", "item_name": "[X] Button Card", "qty": 1, "amount_to_receive": 2.5, "created_at": "2026-11-19T10:00:00+08:00", "items": [{"name": "[X] Button Card", "quantity": 1, "collector": "1"}]}]}))
    tp.reload(); tp.wait_for_timeout(1500)
    panel = tp.locator("#tcgmp-pending")
    panel.locator("text=Preview matching").click(); tp.wait_for_timeout(700)
    check("tcgmp ui: preview shows the slot", "mark offer Paid" in panel.inner_text() and "B09-04" in panel.inner_text(), panel.inner_text())
    panel.locator("text=Write these to the sheets").click(); tp.wait_for_timeout(900)
    check("tcgmp ui: moves into the Paid list with its amount", not panel.is_visible()
          and "SG9 · " in tp.locator("#orders-paid").inner_text() and not tp_errs, (tp.locator("#orders-paid").inner_text(), tp_errs))

    # an earlier sale of the same card must not stand in for a new order
    gas.evaluate("""() => { const s = __books.J.Inventory; s.rows.push(['B09-05', 'Twice Sold', 'X', 'Set', '1', 'normal', 'rare', 'near_mint', 'en', 2, '$1', 'twice', '2026-11-01', '', '', '', '', '']); s.maxRows = s.rows.length; }""")
    first = intake_api(action="tcgmpSync", apply=True, orders=[{"order_id": "OLD", "created": "2020-01-01T00:00:00Z", "items": [{"name": "[X] Twice Sold", "quantity": 1, "collector": "1"}]}])
    check("tcgmp: an unlisted card gets its order made on the spot", first["tcgmp"][0]["action"] == "pay", first["tcgmp"])
    old = [o for o in intake_api(action="list")["orders"] if o.get("tcgmp") == "OLD"][0]
    intake_api(action="confirmPull", owner="Joel", id=old["id"])
    intake_api(action="droppedOff", owner="Joel", id=old["id"])
    new = intake_api(action="tcgmpSync", apply=True, orders=[{"order_id": "NEW", "created": "2099-01-01T00:00:00Z", "items": [{"name": "[X] Twice Sold", "quantity": 1, "collector": "1"}]}])
    check("tcgmp: a later order for the same card pulls its own copy", new["tcgmp"][0]["action"] == "pay", new["tcgmp"])
    # an open WTB offer for the card is marked paid rather than duplicated
    gas.evaluate("""() => { const s = __books.J.Inventory; s.rows.push(['B09-06', 'Offered Card', 'X', 'Set', '1', 'normal', 'rare', 'near_mint', 'en', 1, '$1', 'offd', '2026-11-01', '', '', '', '', '']); s.maxRows = s.rows.length; }""")
    intake_api(action="offer", owner="Joel", name="Offered Card", set="Set", finish="normal", scryfallId="offd", qty=1, type="Listing", source="e2e-offer")
    paid = intake_api(action="tcgmpSync", apply=True, orders=[{"order_id": "OFF", "items": [{"name": "[X] Offered Card", "quantity": 1, "collector": "1"}]}])
    mine = [o for o in intake_api(action="list")["orders"] if o["name"] == "Offered Card"]
    check("tcgmp: an open offer becomes Paid, once", paid["tcgmp"][0]["action"] == "pay" and len(mine) == 1 and mine[0]["status"] == "Paid", (paid["tcgmp"], mine))
    # ---- only the exact version sold ----
    def stock_row(book, name, number, sid, qty=1, foil="normal", lang="en", loc="B09-20"):
        gas.evaluate("""([b, r]) => { const s = __books[b].Inventory; s.rows.push(r); s.maxRows = s.rows.length; }""",
                     [book, [loc, name, "X", "Set", number, foil, "rare", "near_mint", lang, qty, "$1", sid, "2026-11-01", "", "", "", "", ""]])

    def sync(oid, name, number, foil="0", qty=1, **more):
        item = {"name": f"[X] {name}", "quantity": qty, "foil": foil, "collector": number, **more}
        return intake_api(action="tcgmpSync", apply=True, orders=[{"order_id": oid, "created": "2026-11-19T00:00:00Z", "items": [item]}])["tcgmp"][0]

    def order_of(oid):
        return [o for o in intake_api(action="list")["orders"] if o.get("tcgmp") == oid]

    stock_row("J", "Many Arts", "10", "art10", qty=3)
    stock_row("J", "Many Arts", "20", "art20", qty=3)
    check("versions: the ordered number is the one picked", sync("V1", "Many Arts (V2)", "20")["action"] == "pay" and order_of("V1")[0]["scryfallId"] == "art20", order_of("V1"))
    none = sync("V2", "Many Arts (V3)", "30")
    check("versions: another version is never used instead", none["action"] == "unmatched" and not order_of("V2"), none)
    blank = sync("V3", "Many Arts", "")
    check("versions: no number from TCGMP matches nothing", blank["action"] == "unmatched" and not order_of("V3"), blank)
    intake_api(action="offer", owner="Joel", name="Many Arts", set="Set", finish="normal", scryfallId="art10", qty=1, type="Listing", source="e2e-arts")
    check("versions: an open sale of another version isn't taken over", sync("V4", "Many Arts (V2)", "20")["action"] == "pay" and order_of("V4")[0]["scryfallId"] == "art20", order_of("V4"))
    gas.evaluate("""() => { const o = readOrders('Joel').orders.find((o) => o.tcgmp === 'V4'); findOrder('Joel', o.id).update({ 'Scryfall ID': 'art10' }); settle(); }""")
    wrong = sync("V4", "Many Arts (V2)", "20")
    check("versions: a wrong one already linked is reported, not pulled again", wrong["action"] == "linked" and "#10" in wrong.get("wrongVersion", "") and len(order_of("V4")) == 1, wrong)
    stock_row("J", "Two Tongues", "11", "tongue", lang="ja", qty=2)
    check("versions: a Japanese copy doesn't fill an English order", sync("V5", "Two Tongues", "11", language="en")["action"] == "unmatched")
    check("versions: but fills a Japanese one", sync("V6", "Two Tongues", "11", language="ja")["action"] == "pay")
    stock_row("S", "Two Slots", "12", "slots", loc="B09-21")
    stock_row("S", "Two Slots", "12", "slots", loc="B09-22")
    check("versions: one card in two slots needs no pick", sync("V7", "Two Slots", "12")["action"] == "pay")
    stock_row("J", "Keep Mine", "13", "keep", loc="B09-23")
    stock_row("S", "Keep Mine", "13", "keep", loc="B09-24")
    kept = sync("V8", "Keep Mine", "13")
    check("versions: Joel's only copy is left alone when Shared has one", kept["action"] == "pay" and kept["owner"] == "Shared" and kept["location"] == "B09-24", kept)
    intake_api(action="offer", owner="Shared", name="Keep Mine", set="Set", finish="normal", scryfallId="keep", qty=1, type="Listing", source="e2e-keep")
    cross = sync("V9", "Keep Mine", "13")
    pulls = order_of("V9")[0]["pulls"]
    check("versions: a copy from the other owner's box says whose it is", cross["action"] == "pay" and pulls[0].get("pullOwner") == "Joel", (cross, pulls))
    done = intake_api(action="confirmPull", owner="Shared", id=order_of("V9")[0]["id"])
    check("versions: confirming it counts the right sheet's row", done.get("ok") and [r[14] for r in inv_rows("J") if r[1] == "Keep Mine"] == [1], (done.get("error"), [r for r in inv_rows("J") if r[1] == "Keep Mine"]))

    # swapping a wrongly logged finish
    gas.evaluate("""() => { const s = __books.J.Inventory; s.rows.push(['B09-07', 'Swap Card', 'X', 'Set', '1', 'normal', 'rare', 'near_mint', 'en', 2, '$1', 'swap', '2026-11-01', '', '', '', '', '']); s.maxRows = s.rows.length; }""")
    swapped = intake_api(action="changeFinish", owner="Joel", scryfallId="swap", **{"from": "normal"})
    check("finish: the Foil cell flips", swapped.get("to") == "foil" and [r[5] for r in inv_rows("J") if r[1] == "Swap Card"] == ["foil"], swapped)
    intake_api(action="offer", owner="Joel", name="Swap Card", set="Set", finish="foil", scryfallId="swap", qty=1, type="Listing", source="e2e-swap")
    held = intake_api(action="changeFinish", owner="Joel", scryfallId="swap", **{"from": "foil"})
    check("finish: refused while an order is open", "open order" in str(held.get("error")), held)

    # ---- one order's pull, told apart from others on the same row; swaps ----
    def stock(book, loc, name, qty, cid):
        return gas.evaluate("""([b, loc, name, qty, id]) => { const s = __books[b].Inventory;
            s.rows.push([loc, name, 'X', 'Set', '1', 'normal', 'rare', 'near_mint', 'en', qty, '$1', id, '2026-11-01', '', '', '', '', '']);
            s.maxRows = s.rows.length; return s.rows.length; }""", [book, loc, name, qty, cid])

    def moved(book, row):
        return (cell(book, row - 1, "Pulled") or 0, cell(book, row - 1, "Sold") or 0)

    def paid_order(cid, picks, owner="Shared"):
        oid = intake_api(action="offer", owner=owner, name=cid, scryfallId=cid, finish="normal", qty=sum(q for _, q in picks))["order"]["id"]
        return intake_api(action="paid", owner=owner, id=oid, picks=[{"row": r, "qty": q} for r, q in picks])["order"]["id"]

    def swap(oid, frm, to, to_owner="Shared"):
        return intake_api(action="reassignPull", owner="Shared", id=oid, fromRow=frm, fromOwner="Shared", toRow=to, toOwner=to_owner)

    def find(book, oid):
        return gas.evaluate("([o, id]) => readOrders(o).orders.find((x) => x.id === id)", [book, oid])

    row = stock("S", "B20-01", "Double Tap", 3, "dbl")
    one, two = paid_order("dbl", [(row, 1)]), paid_order("dbl", [(row, 1)])
    intake_api(action="confirmPull", owner="Shared", id=one)
    again = intake_api(action="confirmPull", owner="Shared", id=one)
    check("pull: a second confirm counts nothing twice", not again["ok"] and moved("S", row) == (1, 0), (again.get("error"), moved("S", row)))
    intake_api(action="cancel", owner="Shared", id=two)
    check("pull: cancelling an unpulled order leaves the other's copy pulled", moved("S", row) == (1, 0), moved("S", row))
    intake_api(action="undo", owner="Shared", id=one)
    intake_api(action="paid", owner="Shared", id=one, picks=[{"row": row, "qty": 1}])
    redo = intake_api(action="confirmPull", owner="Shared", id=one)
    check("pull: can be confirmed again after Undo paid", redo["ok"] and moved("S", row) == (1, 0), (redo.get("error"), moved("S", row)))

    a, c, d = stock("S", "B21-01", "Swap Me", 1, "swp"), stock("S", "B21-02", "Swap Me", 1, "swp"), stock("S", "B21-03", "Swap Me", 1, "swp")
    j = stock("J", "B21-04", "Swap Me", 2, "swp")
    oid = paid_order("swp", [(a, 1)])
    got = swap(oid, a, c)
    check("swap before pulling: the order points at the new slot, stock untouched",
          got["ok"] and got["order"]["location"] == "B21-02" and moved("S", a) == (0, 0) and moved("S", c) == (0, 0), got.get("error"))
    intake_api(action="confirmPull", owner="Shared", id=oid)
    got = swap(oid, c, d)
    check("swap after pulling: missing copy leaves stock, new one is pulled",
          got["ok"] and moved("S", c) == (0, 1) and moved("S", d) == (1, 0), (got.get("error"), moved("S", c), moved("S", d)))
    got = swap(oid, d, d)
    check("swap to the same slot is refused", not got["ok"] and moved("S", d) == (1, 0), got)
    got = swap(oid, d, j, "Joel")
    new = got.get("order") or {}
    check("swap to the other owner: sale moves to their sheet, already pulled",
          got["ok"] and new["owner"] == "Joel" and new["location"] == "B21-04" and new["pulledOn"] and moved("J", j) == (1, 0)
          and moved("S", d) == (0, 1) and find("Shared", oid)["status"] == "Cancelled", got.get("error"))
    done = intake_api(action="droppedOff", owner="Joel", id=new["id"])
    check("...and drops off as usual", done["ok"] and moved("J", j) == (0, 1), done.get("error"))

    e, f, g2 = (stock("S", f"B22-0{n}", "Split Swap", 2, "spl") for n in (1, 2, 3))
    oid = paid_order("spl", [(e, 2), (f, 1)])
    intake_api(action="confirmPull", owner="Shared", id=oid)
    got = swap(oid, f, g2)
    check("swap one slot of a split order moves only that slot's copies",
          got["ok"] and [moved("S", r) for r in (e, f, g2)] == [(2, 0), (0, 1), (1, 0)]
          and got["order"]["location"] == "B22-01 ×2, B22-03 ×1", (got.get("error"), [moved("S", r) for r in (e, f, g2)]))

    # a sheet from before the "Pulled on" column
    m = stock("S", "B23-01", "Before Column", 2, "old2")
    first, second = paid_order("old2", [(m, 1)]), paid_order("old2", [(m, 1)])
    intake_api(action="confirmPull", owner="Shared", id=first)
    gas.evaluate("""() => { const s = __books.S.Orders; const c = s.rows[0].indexOf("Pulled on"); s.rows.forEach((r) => r.splice(c, 1)); }""")
    check("upgrade: orders already pulled are marked, others still need confirming",
          bool(find("Shared", first)["pulledOn"]) and not find("Shared", second)["pulledOn"])

    # rows sorted between pulling and dropping off
    n1, n2 = stock("S", "B25-01", "Moved Row", 1, "mov"), stock("S", "B25-02", "Not That", 1, "nt")
    oid = paid_order("mov", [(n1, 1)])
    swap_rows = lambda: gas.evaluate("([a, b]) => { const r = __books.S.Inventory.rows; [r[a - 1], r[b - 1]] = [r[b - 1], r[a - 1]]; }", [n1, n2])
    swap_rows()
    intake_api(action="confirmPull", owner="Shared", id=oid)
    swap_rows()
    got = intake_api(action="droppedOff", owner="Shared", id=oid)
    check("a moved row is found again by its card and slot", got["ok"] and moved("S", n1) == (0, 1) and moved("S", n2) == (0, 0), got.get("error"))

    # through the dashboard: Missing? takes the copy out of stock, then picks another
    h1, h2 = stock("S", "B24-01", "Lost Card", 1, "lost"), stock("S", "B24-02", "Lost Card", 1, "lost")
    paid_order("lost", [(h1, 1)])
    mp, mp_errs = open_dashboard(test_html)
    line = mp.locator("#orders-paid li", has_text="B24-0")
    line.locator("text=Missing?").click(); mp.wait_for_timeout(700)
    needs = mp.locator("#orders-paid li", has_text="Needs another copy")
    needs.locator("text=Pick another copy").click(); mp.wait_for_timeout(500)
    needs.locator(f"text=B24-02 row {h2}").click(); mp.wait_for_timeout(700)
    check("Missing? swaps the slot and the list shows it straight away", "B24-02" in line.inner_text() and "B24-01" not in line.inner_text()
          and not mp_errs, (line.inner_text(), mp_errs))

    # ---- every order holds its copies ----
    sync1 = lambda oid, name, qty=1, **k: intake_api(action="tcgmpSync", apply=True, orders=[{"order_id": oid, "created": "2026-11-20T00:00:00Z",
        "items": [{"name": f"[X] {name}", "quantity": qty, "collector": "1", "foil": "0"}]}], **k)["tcgmp"][0]
    left = lambda book, cid: gas.evaluate("([o, id]) => stockBooks().find((b) => b.owner === o).inv.rows.filter((r) => r.scryfallId === id).map((r) => [r.left, r.free])", [book, cid])
    s1 = stock("S", "B30-01", "Hold Me", 2, "hold")
    first = paid_order("hold", [(s1, 1)])
    check("hold: a paid order holds its copy before it's pulled", left("Shared", "hold") == [[1, 1]], left("Shared", "hold"))
    waiting = intake_api(action="offer", owner="Shared", name="Hold Me", scryfallId="hold", finish="normal", qty=1)
    too_many = intake_api(action="offer", owner="Shared", name="Hold Me", scryfallId="hold", finish="normal", qty=1)
    check("hold: a sale can't promise a copy another order has", waiting["ok"] and not too_many["ok"] and "Only 0" in too_many["error"], too_many)
    intake_api(action="confirmPull", owner="Shared", id=first)
    check("hold: pulling doesn't count the copy twice", left("Shared", "hold") == [[1, 0]], left("Shared", "hold"))

    stock("S", "B30-02", "No Room", 1, "room")
    short = sync1("T-SHORT", "No Room", 3)
    check("hold: an order that can't be filled makes no half order", short["action"] == "unmatched" and "only 1 of 3" in short["why"]
          and not gas.evaluate("() => readOrders('Shared').orders.some((o) => o.name === 'No Room')"), short)
    check("hold: but its version is off sale", left("Shared", "room") == [[0, 0]], left("Shared", "room"))
    sync1("T-OTHER", "Nothing Like It")
    check("hold: another order's sync leaves it held", left("Shared", "room") == [[0, 0]])
    held = lambda: intake_api(action="list")["holds"]
    was_held = held()
    sync1("T-OLD", "No Room", 3, closed=True)
    check("hold: a finished order's check neither adds nor drops one", held() == was_held and any(h["order"] == "T-SHORT" for h in was_held), held())
    sync1("T-OTHER", "Nothing Like It", all=True)
    check("hold: over once the order is no longer open", left("Shared", "room") == [[1, 1]], left("Shared", "room"))

    stock("S", "B30-03", "Whose Copy", 1, "whose"); stock("J", "B30-03", "Whose Copy", 2, "whose")
    check("who fills it: Shared first", sync1("T-W1", "Whose Copy")["owner"] == "Shared")
    check("who fills it: then Joel's spare", sync1("T-W2", "Whose Copy")["owner"] == "Joel")
    check("who fills it: Joel's kept copy only when nothing else can", sync1("T-W3", "Whose Copy")["owner"] == "Joel" and left("Joel", "whose") == [[0, 0]])

    # ---- missing, and cancelled after pulling ----
    m1, m2, m3 = stock("S", "B31-01", "Gone Card", 2, "Gone Card"), stock("S", "B31-02", "Gone Card", 1, "Gone Card"), stock("J", "B31-03", "Gone Card", 3, "Gone Card")
    oid = paid_order("Gone Card", [(m1, 2), (m2, 1)])
    intake_api(action="confirmPull", owner="Shared", id=oid)
    got = intake_api(action="missing", owner="Shared", id=oid, fromRow=m1, qty=1)
    o = find("Shared", oid)
    check("missing: only that copy leaves stock, and the order asks for another", got["ok"] and moved("S", m1) == (1, 0) and moved("S", m2) == (0, 0)
          and o["short"] == 1 and not o["pulledOn"] and o["status"] == "Paid" and [p["qty"] for p in o["pulls"]] == [1, 1], (got.get("error"), o))
    refused = [intake_api(action=a, owner="Shared", id=oid) for a in ("confirmPull", "droppedOff")]
    check("missing: the order can't be pulled or dropped off a copy short", not any(r["ok"] for r in refused), refused)
    got = intake_api(action="reassignPull", owner="Shared", id=oid, fromRow=None, toRow=m3, toOwner="Joel")
    o = find("Shared", oid)
    check("missing: another owner's copy makes it up on the same order", got["ok"] and o["short"] == 0 and o["status"] == "Paid"
          and [p.get("pullOwner") for p in o["pulls"]] == [None, None, "Joel"], (got.get("error"), o))
    intake_api(action="confirmPull", owner="Shared", id=oid)
    check("missing: then it's pulled as usual", (moved("S", m1), moved("S", m2), moved("J", m3)) == ((2, 0), (1, 0), (1, 0)))
    line = [m for m in intake_api(action="list")["missing"] if m["name"] == "Gone Card"]
    back = intake_api(action="found", owner="Shared", line=line[0]["line"])
    twice = intake_api(action="found", owner="Shared", line=line[0]["line"])
    check("missing: found again, once", len(line) == 1 and back["ok"] and not twice["ok"] and moved("S", m1) == (1, 0) and not [m for m in back["missing"] if m["name"] == "Gone Card"])
    intake_api(action="cancel", owner="Shared", id=oid, toPutBack=True)
    check("cancelled after pulling: stays out of stock", find("Shared", oid)["status"] == "Put back" and moved("S", m1) == (1, 0))
    intake_api(action="undo", owner="Shared", id=oid)
    check("cancelled after pulling: undo keeps the pull", find("Shared", oid)["status"] == "Paid" and bool(find("Shared", oid)["pulledOn"]) and moved("S", m1) == (1, 0))
    intake_api(action="cancel", owner="Shared", id=oid, toPutBack=True)
    intake_api(action="backInSlot", owner="Shared", id=oid)
    check("cancelled after pulling: back in slot returns every copy", find("Shared", oid)["status"] == "Cancelled"
          and (moved("S", m1), moved("S", m2), moved("J", m3)) == ((0, 0), (0, 0), (0, 0)))

    # the same through the dashboard
    u1 = stock("S", "B32-01", "Screen Card", 2, "Screen Card"); stock("S", "B32-02", "Screen Card", 1, "Screen Card")
    oid = paid_order("Screen Card", [(u1, 2)])
    up, up_errs = open_dashboard(test_html)
    mine = lambda: up.locator("#orders-list .card", has_text="Screen Card").first
    mine().get_by_role("button", name="Confirm pull").click()
    confirm = mine().get_by_role("button", name="Confirm pull")
    mine().screenshot(path=SHOTS / "ticks.png")
    was = confirm.is_disabled(); mine().locator("input").nth(0).check(); half = confirm.is_disabled(); mine().locator("input").nth(1).check()
    check("pull ticks: confirm waits for every copy", was and half and not confirm.is_disabled())
    up.locator("#orders-paid li", has_text="Screen Card").locator("text=Missing?").click(); up.wait_for_timeout(800)
    panel = up.locator("#orders-paid li", has_text="Needs another copy").filter(has_text="Screen Card")
    check("missing ui: listed as missing, and the order asks for another copy", "Screen Card" in up.locator("#orders-missing").inner_text() and panel.count() == 1, up.locator("#orders-paid").inner_text()[-400:])
    up.locator("#orders-paid").screenshot(path=SHOTS / "paid.png")
    panel.locator("text=Pick another copy").click(); up.wait_for_timeout(600)
    panel.locator("text=/B32-02 row/").click(); up.wait_for_timeout(800)
    mine().get_by_role("button", name="Confirm pull").click(); [t.check() for t in mine().locator("input").all()]
    mine().get_by_role("button", name="Confirm pull").click(); up.wait_for_timeout(700)
    mine().get_by_role("button", name="Cancelled", exact=True).click(); up.wait_for_timeout(700)
    check("put back ui: asks for the card back in its slots", "put it back in B32-01" in mine().inner_text(), mine().inner_text())
    mine().screenshot(path=SHOTS / "put_back.png"); up.locator("#orders-missing").screenshot(path=SHOTS / "missing.png")
    mine().locator("text=Back in slot").click(); up.wait_for_timeout(700)
    up.locator("#orders-missing").locator("li", has_text="Screen Card").locator("text=Found").click(); up.wait_for_timeout(700)
    check("put back ui: everything is in the boxes again", moved("S", u1) == (0, 0) and "Screen Card" not in up.locator("#orders-missing").inner_text() and not up_errs, up_errs)

    # an answer lost on the way back: sent again by itself, then by a second tap
    stock_row("S", "Lost Answer", "60", "lost-answer", qty=5)
    offer = """() => sheetsApi("offer", { owner: "Shared", name: "Lost Answer", set: "Set", finish: "normal", scryfallId: "lost-answer", qty: 1 })
      .then((d) => "saved" + (d.repeated ? " before" : ""), (e) => e.message)"""
    sales = lambda: len([o for o in intake_api(action="list")["orders"] if o["scryfallId"] == "lost-answer"])
    lose["answers"] = 1
    first = up.evaluate(offer)
    check("lost answer: tried again, one sale", sales() == 1 and first == "saved before", first)
    lose["answers"] = 3
    failed = up.evaluate(offer)
    check("lost answer: says so when it keeps failing", "didn't answer" in failed and sales() == 2, failed)
    check("lost answer: tapping again doesn't sell a second", up.evaluate(offer) == "saved before" and sales() == 2)
    check("lost answer: a new sale after that counts", up.evaluate(offer) == "saved" and sales() == 3)

    # the nightly backup: private dated copies, the oldest dropped, originals untouched
    before = gas.evaluate("() => JSON.stringify(['S', 'J'].map((k) => Object.keys(__books[k]).map((t) => [t, __books[k][t].rows])))")
    made = intake_api(action="backup")
    check("backup: both owners' Inventory and Orders are copied", made["ok"] and [x["owner"] for x in made["backups"]] == ["Shared", "Joel"]
          and all(x["rows"]["Inventory"] > 1 and x["rows"]["Orders"] > 1 for x in made["backups"]), made)
    copies = gas.evaluate("""() => { const b = Object.entries(__books).filter(([id]) => id.startsWith("new")).map(([, tabs]) => tabs);
      for (let d = 1; d <= 16; d++) { const n = `Inventory 2020-01-${String(d).padStart(2, "0")}`; b[0][n] = new Sheet(n, [["x"]]); }
      return b.length; }""")
    intake_api(action="backup")
    kept = gas.evaluate("() => Object.entries(__books).filter(([id]) => id.startsWith('new')).map(([, tabs]) => Object.keys(tabs))")
    check("backup: a second run the same day reuses the files and keeps 14 days", copies == 2 and len(kept) == 2
          and len([n for n in kept[0] if n.startswith("Inventory ")]) == 14 and "Inventory 2020-01-03" not in kept[0]
          and {n.rsplit(" ", 1)[0] for n in kept[1]} == {"Inventory", "Orders", "Decks", "Intake log"}, kept)
    check("backup: the sheets themselves don't change", before == gas.evaluate(
        "() => JSON.stringify(['S', 'J'].map((k) => Object.keys(__books[k]).map((t) => [t, __books[k][t].rows])))"))
    check("ids always start with a letter", all(re.match("[a-z]", o["id"]) for o in intake_api(action="list")["orders"]))
    b.close()
srv.shutdown()
print(f"{sum(results)}/{len(results)} passed (screenshots in {SHOTS})")
sys.exit(0 if all(results) else 1)
