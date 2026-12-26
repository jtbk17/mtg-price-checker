"""Cross-checks the sheets against themselves and against TCGMP. Only reads.
Part of the 9am message (auto_tcgmp_sync.py); run by hand it prints.

In box = Qty - Sold - Pulled, so every copy in Pulled has to belong to
something: an order pulled and not dropped off yet, a card to put back, a
missing card, or a deck. Names cards and rows only: the logs are public.
"""

import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import auto_dropoff

AUDIT_VERSION = 20  # the first Apps Script version with `audit`
DAYS = 30  # how long after drop-off an order is still checked
DROP_OFF_DAYS = 3  # TCGMP has scanned a dropped off order by then


def _since(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def row_problems(audit):
    """`audit` is the Apps Script's answer to that action."""
    problems = []
    owed = defaultdict(list)  # (owner, row) -> [(copies, what)]
    sold = Counter()
    seen = Counter((o["owner"], o["id"]) for o in audit["orders"])
    problems += [f"{owner}: two orders share the id {oid}" for (owner, oid), n in seen.items() if n > 1]
    cards = {(r["owner"], r["row"]): r for r in audit["rows"]}

    for o in audit["orders"]:
        label = f"{o.get('tcgmp') or o['id']} {o['name']}"
        pulls = o.get("pulls") or []
        if o["status"] in ("Paid", "Put back") and sum(p["qty"] for p in pulls) + (o.get("short") or 0) != o["qty"]:
            problems.append(f"{label}: its slots don't add up to {o['qty']}")
        if o["status"] not in ("Paid", "Put back", "Sold"):
            continue
        for p in pulls:
            at = (p.get("pullOwner") or o["owner"], p["row"])
            row = cards.get(at)
            if not row or row["scryfallId"] != o["scryfallId"]:
                problems.append(f"{label} ({o['status']}): {at[0]} row {at[1]} is a different card now")
            elif o["status"] == "Sold":
                sold[at] += p["qty"]
            elif o.get("pulledOn"):
                owed[at].append((p["qty"], label))
    for m in audit["missing"]:
        owed[(m["owner"], m["row"])].append((m["qty"], "missing"))
    for d in audit["decks"]:
        owed[(d["owner"], d["row"])].append((d["qty"], f"deck {d['deck']}"))

    for at, r in cards.items():
        qty, gone, pulled = r["qty"], r["sold"], r["pulled"]
        where = f"{at[0]} row {at[1]} {r['name']}"
        if qty - gone - pulled < 0 or min(qty, gone, pulled) < 0:
            problems.append(f"{where}: {gone} sold and {pulled} pulled of {qty}")
        elif r.get("boxSays") and r["boxSays"] != qty - gone - pulled:
            problems.append(f"{where}: In box says {r['boxSays']}, but it adds up to {qty - gone - pulled}")
        want = sum(n for n, _ in owed[at])
        if want != pulled:
            problems.append(f"{where}: Pulled is {pulled}, but {want} accounted for ({', '.join(w for _, w in owed[at]) or 'nothing'})")
        if sold[at] > gone:
            problems.append(f"{where}: Sold is {gone}, but orders say {sold[at]}")
    if audit.get("stuck"):
        problems.append(f"A change cut short on {audit['stuck']['at'][:10]} couldn't be taken back at {', '.join(audit['stuck']['rows'])}. Check those rows")
    return problems


def tcgmp_problems(orders, raw, now):
    """`raw` {order: TCGMP's record}. Lines on open orders are checked by the
    order sync itself (tcgmpSync)."""
    problems = []
    by_order = defaultdict(list)
    for o in orders:
        if o.get("tcgmp") in raw:
            by_order[o["tcgmp"]].append(o)
    for oid, lines in sorted(by_order.items()):
        status = raw[oid].get("status")
        live = [o for o in lines if o["status"] not in ("Cancelled", "Put back")]
        done = [o for o in live if o["status"] == "Sold"]
        if status in auto_dropoff.COMPLETED_STATUSES:
            want, have = sum(int(i.get("quantity") or 1) for i in raw[oid].get("items") or []), sum(o["qty"] for o in live)
            if have != want:
                off = ", ".join(o["name"] for o in lines if o not in live)
                problems.append(f"{oid}: handed over with {want} card(s), but the sheets have {have}" + (f". Cancelled in the sheet: {off}" if off else ""))
        elif status == auto_dropoff.CANCELLED_STATUS and done:
            problems.append(f"{oid}: cancelled on TCGMP after you dropped it off. Get back: {', '.join(o['name'] for o in done)}")
        elif status == auto_dropoff.PENDING_STATUS:
            # A card from outside the boxes counts as sold before it's dropped off.
            waiting = [o["name"] for o in done if o.get("pulls") and o.get("closed") and now - _since(o["closed"]) > timedelta(days=DROP_OFF_DAYS)]
            if waiting:
                problems.append(f"{oid}: dropped off over {DROP_OFF_DAYS} days ago, but TCGMP is still waiting for it: {', '.join(waiting)}")
    return problems


def check(post, read, now):
    """What doesn't add up. `post` sends one Apps Script request, `read` gives
    TCGMP's record of an order."""
    audit = post({"action": "audit", "days": DAYS})
    raw, unread = {}, []
    for oid in sorted({o["tcgmp"] for o in audit["orders"] if o.get("tcgmp")}):
        try:
            raw[oid] = read(oid)
        except Exception:
            unread.append(oid)
    raw = {oid: record for oid, record in raw.items() if record}
    found = row_problems(audit) + tcgmp_problems(audit["orders"], raw, now)
    if unread:
        found.append(f"TCGMP couldn't show {len(unread)} order(s), so those weren't checked")
    return found


def main():
    import auto_tcgmp_sync as sync
    import tcgmarketplace
    headers = {"Authorization": tcgmarketplace.get_token()}
    found = check(lambda payload: sync.sheets_post(os.environ["SHEETS_PASSCODE"], payload), lambda oid: sync.read_order(oid, headers), datetime.now(timezone.utc))
    print(f"{len(found)} problem(s)")
    for f in found:
        print("  " + f)


if __name__ == "__main__":
    main()
