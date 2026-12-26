"""Cross-checks the sheets against themselves and against TCGMP. Only reads.

In box = Qty - Sold - Pulled, so every copy in Pulled has to belong to
something: an order pulled and not dropped off yet, a card to put back, a
missing card, or a deck. Prints cards and row numbers only: the logs are public.
"""

import csv
import io
import os
import re
import sys
from collections import Counter, defaultdict

import requests

import auto_dropoff
import auto_tcgmp_sync


def _n(value):
    return int(float(value)) if str(value or "").strip() else 0


def row_problems(inventory, orders, missing, decks):
    """`inventory` {owner: rows as in the sheet, first one row 2}."""
    problems = []
    owed = defaultdict(list)  # (owner, row) -> [(copies, what)]
    sold = Counter()
    seen = Counter((o["owner"], o["id"]) for o in orders)
    problems += [f"{owner}: two orders share the id {oid}" for (owner, oid), n in seen.items() if n > 1]
    cards = {(owner, i): r for owner, rows in inventory.items() for i, r in enumerate(rows, 2)}

    for o in orders:
        label = f"{o.get('tcgmp') or o['id']} {o['name']}"
        if o["status"] in ("Paid", "Put back") and sum(p["qty"] for p in o.get("pulls") or []) + (o.get("short") or 0) != o["qty"]:
            problems.append(f"{label}: its slots don't add up to {o['qty']}")
        for p in o.get("pulls") or []:
            at = (p.get("pullOwner") or o["owner"], p["row"])
            if o["status"] not in ("Paid", "Put back", "Sold"):
                continue
            row = cards.get(at)
            if not row or row["Scryfall ID"].strip() != o["scryfallId"]:
                problems.append(f"{label} ({o['status']}): {at[0]} row {at[1]} is a different card now")
            elif o["status"] == "Sold":
                sold[at] += p["qty"]
            elif o.get("pulledOn"):
                owed[at].append((p["qty"], label))
    for m in missing:
        owed[(m["owner"], m["row"])].append((m["qty"], "missing"))
    for d in decks:
        owed[(d["owner"], d["row"])].append((d["qty"], f"deck {d['deck']}"))

    for at, r in cards.items():
        if not r["Name"].strip():
            continue
        qty, gone, pulled = _n(r["Qty"]), _n(r.get("Sold")), _n(r.get("Pulled"))
        where = f"{at[0]} row {at[1]} {r['Name']}"
        if qty - gone - pulled < 0 or min(qty, gone, pulled) < 0:
            problems.append(f"{where}: {gone} sold and {pulled} pulled of {qty}")
        box = str(r.get("In box") or "").strip()
        if box and _n(box) != qty - gone - pulled:
            problems.append(f"{where}: In box says {box}, but it adds up to {qty - gone - pulled}")
        want = sum(n for n, _ in owed[at])
        if want != pulled:
            problems.append(f"{where}: Pulled is {pulled}, but {want} accounted for ({', '.join(w for _, w in owed[at]) or 'nothing'})")
        if sold[at] > gone:
            problems.append(f"{where}: Sold is {gone}, but orders say {sold[at]}")
    return problems


def tcgmp_problems(orders, raw):
    """`raw` {order: TCGMP's record}."""
    problems = []
    by_order = defaultdict(list)
    for o in orders:
        if o.get("tcgmp") in raw:
            by_order[o["tcgmp"]].append(o)
    for oid, lines in sorted(by_order.items()):
        status = raw[oid].get("status")
        live = [o for o in lines if o["status"] != "Cancelled"]
        want = sum(int(i.get("quantity") or 1) for i in raw[oid].get("items") or [])
        have = sum(o["qty"] for o in live)
        if status == auto_dropoff.PENDING_STATUS or status in auto_dropoff.COMPLETED_STATUSES:
            if have != want:
                off = ", ".join(o["name"] for o in lines if o["status"] == "Cancelled")
                problems.append(f"{oid} (status {status}): TCGMP has {want} card(s), the sheets {have}" + (f"; cancelled in the sheet: {off}" if off else ""))
        elif status == auto_dropoff.CANCELLED_STATUS and any(o["status"] == "Sold" for o in live):
            problems.append(f"{oid}: counted as sold, but cancelled on TCGMP: {', '.join(o['name'] for o in live)}")
        if status == auto_dropoff.PENDING_STATUS and any(o["status"] == "Sold" for o in live):
            problems.append(f"{oid}: marked dropped off, but TCGMP is still waiting for it")
    return problems


def _csv(url):
    r = requests.get(url, timeout=90)
    r.raise_for_status()
    if "text/csv" not in r.headers.get("content-type", ""):
        raise RuntimeError("a sheet didn't answer with its rows")
    return list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))


def main():
    listed = auto_tcgmp_sync.sheets_post(os.environ["SHEETS_PASSCODE"], {"action": "list"})
    orders = listed["orders"]
    sheets = {"Shared": os.environ.get("INVENTORY_SHEET_ID") or auto_tcgmp_sync_sheet(), "Joel": os.environ.get("JOEL_SHEET_ID")}
    base = "https://docs.google.com/spreadsheets/d/"
    inventory, decks = {}, []
    for owner, sid in sheets.items():
        gid = os.environ.get("JOEL_SHEET_GID") if owner == "Joel" else "0"
        inventory[owner] = _csv(f"{base}{sid}/export?format=csv&gid={gid or 0}")
        print(f"{owner}: {len(inventory[owner])} rows, columns ok: {'Pulled' in inventory[owner][0]}")
        rows = _csv(f"{base}{sid}/gviz/tq?tqx=out:csv&sheet=Decks")
        if rows and "Deck" in rows[0] and "Inventory row" in rows[0]:
            decks += [{"owner": owner, "deck": r["Deck"], "row": _n(r["Inventory row"]), "qty": _n(r["Qty"])} for r in rows
                      if _n(r["Qty"]) and _n(r["Inventory row"]) and r.get("Unboxed") != "yes"]
    print(f"{len(orders)} orders {dict(Counter(o['status'] for o in orders))}, {len(decks)} deck lines, {len(listed.get('missing') or [])} missing")
    found = row_problems(inventory, orders, listed.get("missing") or [], decks)

    import tcgmarketplace
    headers = {"Authorization": tcgmarketplace.get_token()}
    raw, unread = {}, []
    for oid in sorted({o["tcgmp"] for o in orders if o.get("tcgmp")}):
        try:
            record = auto_tcgmp_sync.read_order(oid, headers)
        except Exception:
            record = None
        if record:
            raw[oid] = record
        else:
            unread.append(oid)
    print(f"TCGMP: read {len(raw)} orders {dict(Counter(r.get('status') for r in raw.values()))}, couldn't read {unread}")
    print("TCGMP status and sheet status:", dict(Counter((raw[o["tcgmp"]].get("status"), o["status"]) for o in orders if o.get("tcgmp") in raw)))
    found += tcgmp_problems(orders, raw)
    print(f"\n{len(found)} problem(s)")
    for f in found:
        print("  " + f)


def auto_tcgmp_sync_sheet():
    import sheet_sync
    return sheet_sync.SHEET_ID


if __name__ == "__main__":
    sys.exit(main())
