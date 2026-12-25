"""Reprice our TCGMP listings, and correct any showing more copies than we have.

For every listing whose price should change (undercut, competitor gone, or
paying less than GOG Cash), and every one with too many copies, deletes the
listing and re-creates it. TCGMP has no known way to edit one in place.

Safeguards:
  - One entry per listing, not per card: Joel's and Shared's copies share a
    listing, and relisting it once each used to double its quantity.
  - Never relists more copies than are in stock and not already sold.
  - What's about to be deleted is saved (and pushed) to LEDGER first. Each
    batch is checked against the live shop and retried; anything still missing
    stays in the ledger, the run fails, and the next run restores it.

Usage:
    python relist_undercut.py                 # reprice
    python relist_undercut.py --dry-run       # preview without making changes
    python relist_undercut.py --owner Joel    # only listings with this owner's cards

Requires TCGMP_EMAIL + TCGMP_PASSWORD and SHEETS_PASSCODE env vars.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import stock
import tcgmarketplace
from delist_review import live_listings
from list_on_tcgmp import KEEP_ONE_OWNERS, _sell_route, below_gog, price_floor

ROOT = Path(__file__).parent
WATCHLIST_FILE = ROOT / "docs" / "watchlist.json"
MY_LISTINGS_FILE = ROOT / "docs" / "my_listings.json"
LEDGER = ROOT / "backups" / "reprice-pending.json"
BATCH = 30
CHECKS = 4       # looks at the live shop before deciding a listing is missing
CHECK_WAIT = 15  # seconds between them


def target_price(item, our_price):
    """What this listing should ask, or None to leave its price alone."""
    route, price = _sell_route(item)
    if route != "list":
        # Better sold elsewhere, or a doubtful price: left as it is, unless
        # it would pay less than taking the card to GOG.
        price = round(price_floor(item), 2) if below_gog(item, our_price) else None
    if price is None or abs(price - our_price) < 0.01:
        return None
    return price


def live_by_key():
    rows = {}
    for row in live_listings():
        rows.setdefault(row["key"], []).append(row)
    return rows


def quantity(rows):
    return sum(int(r.get("quantity") or 0) for r in rows or [])


def plan(on_hand, live, owners=None):
    """[{key, ids, old_quantity, old_price, reason, listing}] — one per listing."""
    changes = []
    for key, rows in live.items():
        items = on_hand.by_key.get(key)
        if not items or (owners and not any(i.get("owner") in owners for i in items)):
            continue
        item = items[0]
        if on_hand.mixed_versions(key):
            print(f"  CHECK  {item.get('name')} ({item.get('set_name')}) — two versions are tied to this listing; left alone")
            continue
        listed = quantity(rows)
        copies = listed
        if listed > on_hand.free_for_key(key):
            # Cut to what may be sold, Joel's play copy held back. (A play copy
            # listed on purpose from the dashboard isn't over stock, so it stays.)
            copies = on_hand.free_for_key(key, keep_one=KEEP_ONE_OWNERS) or on_hand.free_for_key(key)
        our_price = min(float(r["price"]) for r in rows)
        price = target_price(item, our_price)
        if price is None and copies == listed:
            continue
        product_id, foil, lang, condition = key.split("|")
        changes.append({
            "key": key, "ids": [r["listing_id"] for r in rows], "name": item.get("name"),
            "set_name": item.get("set_name"), "printing": item.get("printing"),
            "old_quantity": listed, "old_price": our_price, "below_gog": below_gog(item, our_price),
            "listing": {"product_id": rows[0].get("product_id") or int(product_id), "quantity": copies,
                        "price": price if price is not None else our_price,
                        "language": lang.upper(), "condition": condition, "foil": int(foil)},
        })
    return changes


def describe(c):
    new = c["listing"]
    what = []
    if new["price"] != c["old_price"]:
        what.append(f"${c['old_price']:.2f} → ${new['price']:.2f}" + (" (was under GOG Cash)" if c["below_gog"] else ""))
    if new["quantity"] != c["old_quantity"]:
        what.append(f"{c['old_quantity']} → {new['quantity']} copies (more listed than in stock)")
    return f"  {c['name']} ({c['set_name']}, {c['printing']}): {', '.join(what)}"


def save_ledger(entries):
    """Writes what must end up live, and on GitHub pushes it, so it outlives a
    run that dies half way. Raises if it can't be saved."""
    LEDGER.parent.mkdir(exist_ok=True)
    LEDGER.write_text(json.dumps(entries, indent=1))
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return

    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, check=True)

    git("add", str(LEDGER))
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode:
        git("commit", "-m", "Reprice: listings in progress" if entries else "Reprice: all listings confirmed live")
    for attempt in range(4):
        try:
            git("pull", "--rebase", "--autostash", "origin", "main")
            git("push", "origin", "HEAD:main")
            return
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def missing_from(entries, live):
    """The entries with fewer copies live than they should have."""
    return [e for e in entries if quantity(live.get(e["key"])) < e["listing"]["quantity"]]


def top_up(entries, live, on_hand):
    """The listings that bring `entries` up to their quantity, as far as the
    copies are still there: one that just sold isn't missing."""
    out = []
    for e in entries:
        have = quantity(live.get(e["key"]))
        copies = min(e["listing"]["quantity"], on_hand.free_for_key(e["key"])) - have
        if copies > 0:
            out.append({**e["listing"], "quantity": copies})
    return out


def still_short(entries, on_hand):
    """`entries` that aren't live and can't be explained by a sale."""
    live = live_by_key()
    return [e for e in missing_from(entries, live) if top_up([e], live, on_hand)]


def wait_until_live(entries):
    """Looks at the shop a few times; returns what's still missing."""
    for attempt in range(CHECKS):
        missing = missing_from(entries, live_by_key())
        if not missing:
            return []
        if attempt < CHECKS - 1:
            time.sleep(CHECK_WAIT)
    return missing


def create(entries, token, reload_stock):
    """Lists `entries`, trying twice, and returns the ones that never showed
    up. An error reply doesn't prove nothing was listed, so only the live shop
    decides, and the orders are re-read before anything is sent again."""
    if not entries:
        return []
    send = [e["listing"] for e in entries]
    for attempt in range(2):
        try:
            tcgmarketplace.bulk_list(send, token)
        except Exception as exc:
            print(f"  Listing returned an error, checking the shop: {exc}", flush=True)
        missing = wait_until_live(entries)
        if not missing:
            return []
        live, on_hand = live_by_key(), reload_stock()
        missing = [e for e in missing if top_up([e], live, on_hand)]
        send = top_up(missing, live, on_hand)
        if not send:
            return []
    return missing


def delete(ids, token):
    for i in range(0, len(ids), 50):
        tcgmarketplace._session.post(
            f"{tcgmarketplace.BASE_URL}/publish/delete-bulk",
            json={"list": ids[i:i + 50], "collection": 0},
            headers={**tcgmarketplace.HEADERS, "Authorization": token},
            timeout=60,
        ).raise_for_status()


def restore(on_hand, token):
    """Puts back what an earlier run deleted and never re-listed, as far as
    the copies are still there to sell. Returns what couldn't be restored."""
    if not LEDGER.exists():
        return []
    live = live_by_key()
    entries = json.loads(LEDGER.read_text())
    wanted = [e for e in missing_from(entries, live) if top_up([e], live, on_hand)]
    if not wanted:
        return []
    print(f"Restoring {len(wanted)} listing(s) an earlier run left off the shop...")
    try:
        tcgmarketplace.bulk_list(top_up(wanted, live, on_hand), token)
    except Exception as exc:
        print(f"  Listing returned an error, checking the shop: {exc}")
    wait_until_live(wanted)
    return still_short(wanted, on_hand)


def apply(changes, token, reload_stock):
    """Deletes and re-creates each change. Returns what's missing afterwards,
    and whether it stopped early."""
    missing = []
    for start in range(0, len(changes), BATCH):
        batch = changes[start:start + BATCH]
        # A copy may have sold since the plan was made.
        now = live_by_key()
        ready = []
        for c in batch:
            rows = now.get(c["key"])
            if not rows or quantity(rows) != c["old_quantity"]:
                print(f"  SKIP  {c['name']} — changed while repricing; next run will catch it")
                continue
            ready.append({**c, "ids": [r["listing_id"] for r in rows]})
        if not ready:
            continue
        failed = None
        try:
            delete([i for c in ready for i in c["ids"]], token)
        except Exception as exc:
            failed = exc
        # Only re-create what is really gone, or it would be listed twice.
        still = {r["listing_id"] for rows in live_by_key().values() for r in rows}
        gone = [c for c in ready if not still & set(c["ids"])]
        partly = [c for c in ready if c not in gone and set(c["ids"]) - still]
        for c in partly:
            print(f"  CHECK  {c['name']} — only some of its listings were deleted; left alone")
        missing += create([c for c in gone if c["listing"]["quantity"] > 0], token, reload_stock)
        print(f"  Batch {start // BATCH + 1}: {len(gone)} of {len(ready)} updated", flush=True)
        if failed:
            print(f"Stopping: TCGMP refused a delete ({failed})")
            return missing, True
        if missing:
            print("Stopping: some listings didn't come back, so nothing more will be deleted.")
            return missing, True
    return missing, False


def main():
    parser = argparse.ArgumentParser(description="Reprice TCGMP listings")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--owner", action="append", metavar="NAME")
    args = parser.parse_args()

    if not WATCHLIST_FILE.exists():
        sys.exit(f"Error: {WATCHLIST_FILE} not found — run the nightly refresh first")

    # The shop before the orders: see list_on_tcgmp.py.
    live = live_by_key()
    if not live:
        sys.exit("Error: the shop shows no listings at all, so nothing was changed")
    data = json.loads(WATCHLIST_FILE.read_text())
    on_hand = stock.load(data)

    token = None if args.dry_run else tcgmarketplace.get_token()
    if not args.dry_run:
        lost = restore(on_hand, token)
        if lost:
            save_ledger(lost)
            sys.exit(f"Error: {len(lost)} listing(s) still missing: {', '.join(e['name'] for e in lost)}")
        live = live_by_key()

    unknown = [k for k in live if k not in on_hand.by_key]
    if unknown:
        print(f"{len(unknown)} listing(s) match no card in the sheets; check by hand: {', '.join(unknown)}")
    changes = plan(on_hand, live, set(args.owner) if args.owner else None)
    print(f"{len(changes)} listing(s) to update:")
    for c in changes:
        print(describe(c))
    if args.dry_run:
        print("\n[DRY RUN] Nothing was changed.")
        return
    if not changes:
        save_ledger([])
        return

    save_ledger([c for c in changes if c["listing"]["quantity"] > 0])
    missing, stopped = apply(changes, token, lambda: stock.load(data))
    save_ledger(missing)
    tcgmarketplace.export_my_listings(MY_LISTINGS_FILE)
    if missing:
        sys.exit(f"Error: {len(missing)} listing(s) didn't come back and will be restored next run: "
                 + ", ".join(e["name"] for e in missing))
    if stopped:
        sys.exit(1)
    print("\nDone — every listing was confirmed live.")


if __name__ == "__main__":
    main()
