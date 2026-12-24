"""Reprice TCGMP listings that have been undercut by a competitor.

Finds every card we have listed on TCGMP where a competitor is now cheaper,
runs the same sell-route logic as the dashboard and list_on_tcgmp.py, then
deletes the old listing and re-creates it at the corrected price.

Usage:
    python relist_undercut.py                 # reprice all undercut listings
    python relist_undercut.py --dry-run       # preview without making changes
    python relist_undercut.py --owner Joel    # filter to one owner

Requires TCGMP_EMAIL + TCGMP_PASSWORD (or TCGMP_TOKEN) env vars.
"""

import argparse
import json
import sys
from pathlib import Path

import tcgmarketplace
from delist_review import live_listings
from list_on_tcgmp import FINISH_TO_FOIL, KEEP_ONE_OWNERS, _sell_route, get_fx_rate

ROOT = Path(__file__).parent
WATCHLIST_FILE  = ROOT / "docs" / "watchlist.json"
MY_LISTINGS_FILE = ROOT / "docs" / "my_listings.json"


def main():
    parser = argparse.ArgumentParser(description="Reprice undercut TCGMP listings")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--owner", action="append", metavar="NAME")
    args = parser.parse_args()

    if not WATCHLIST_FILE.exists():
        print(f"Error: {WATCHLIST_FILE} not found — run the nightly refresh first")
        sys.exit(1)
    if not MY_LISTINGS_FILE.exists():
        print(f"Error: {MY_LISTINGS_FILE} not found — run the nightly refresh first")
        sys.exit(1)

    fx = get_fx_rate()
    print(f"USD/SGD rate: {fx:.4f}", flush=True)

    data = json.loads(WATCHLIST_FILE.read_text())
    snapshot = json.loads(MY_LISTINGS_FILE.read_text()).get("listings", {})
    items = data.get("items", [])

    if args.owner:
        owners = set(args.owner)
        items = [i for i in items if i.get("owner") in owners]

    # Find listed cards where the price should change — either we're being
    # undercut and need to lower, or competitors are gone and we can raise.
    to_relist = []
    skipped_review = 0
    skipped_other = 0
    for item in items:
        if not item.get("tcgmarketplace_listed_qty"):
            continue
        key = item.get("tcgmarketplace_listing_key")
        if not key or key not in snapshot:
            continue
        our_price = snapshot[key]["price"]
        cheapest = item.get("tcgmarketplace_price")
        if cheapest is None:
            continue
        route, new_price = _sell_route(item, fx)
        if route == "review":
            skipped_review += 1
            continue
        if route in ("wtb", "gog"):
            skipped_other += 1
            continue
        # Skip if change is trivial (< 1 cent in either direction).
        if new_price is None or abs(new_price - our_price) < 0.01:
            continue
        to_relist.append({**item, "_our_price": our_price, "_new_price": new_price, "_key": key})

    if not to_relist:
        print("No undercut listings found.")
        if skipped_review:
            print(f"  ({skipped_review} skipped — doubtful price, review manually)")
        if skipped_other:
            print(f"  ({skipped_other} skipped — WTB/GoG route is better)")
        return

    n_raise = sum(1 for i in to_relist if i["_new_price"] > i["_our_price"])
    n_lower = len(to_relist) - n_raise
    summary = ", ".join(filter(None, [
        f"{n_lower} to lower" if n_lower else "",
        f"{n_raise} to raise" if n_raise else "",
    ]))
    print(f"Found {len(to_relist)} listing(s) to reprice ({summary}):\n")

    # Fetch live listings once to get listing_id values.
    print("Fetching live listings from TCGMP...", flush=True)
    live = live_listings()
    live_by_key: dict[str, list] = {}
    for row in live:
        live_by_key.setdefault(row["key"], []).append(row)

    to_delete: list[int] = []
    relist_payload: list[dict] = []

    for item in to_relist:
        name     = item.get("name", "?")
        set_name = item.get("set_name", "")
        finish   = item.get("printing", "Normal")
        key      = item["_key"]
        our_price = item["_our_price"]
        new_price = item["_new_price"]
        cheapest  = item.get("tcgmarketplace_price")
        rows = live_by_key.get(key, [])
        if not rows:
            print(f"  SKIP  {name} ({set_name}, {finish}) — listing_id not found in live data")
            continue
        total_qty = sum(int(r.get("quantity") or 0) for r in rows)
        ids = [r["listing_id"] for r in rows]
        product_id = rows[0].get("product_id")
        lang = (rows[0].get("crd_language") or "EN").upper()
        condition = rows[0].get("crd_condition") or "NM"
        foil = FINISH_TO_FOIL.get(finish, 0)

        direction = "RAISE " if new_price > our_price else "LOWER"
        print(
            f"  {direction}  {name} ({set_name}, {finish}) "
            f"${our_price:.2f} → ${new_price:.2f}  "
            f"[market={cheapest:.2f}, qty={total_qty}]"
        )
        to_delete.extend(ids)
        relist_payload.append({
            "product_id": product_id,
            "quantity": total_qty,
            "price": new_price,
            "language": lang,
            "condition": condition,
            "foil": foil,
        })

    if skipped_review:
        print(f"\n  Skipped {skipped_review} with doubtful prices — review manually")
    if skipped_other:
        print(f"  Skipped {skipped_other} where WTB/GoG is a better route")

    if not relist_payload:
        print("\nNothing to relist after filtering.")
        return

    if args.dry_run:
        print(f"\n[DRY RUN] Would reprice {len(relist_payload)} listing(s) — rerun without --dry-run to execute.")
        return

    token = tcgmarketplace.get_token()

    # Delete old listings in batches of 50.
    print(f"\nDeleting {len(to_delete)} old listing(s)...", flush=True)
    for i in range(0, len(to_delete), 50):
        batch = to_delete[i:i + 50]
        tcgmarketplace._session.post(
            f"{tcgmarketplace.BASE_URL}/publish/delete-bulk",
            json={"list": batch, "collection": 0},
            headers={**tcgmarketplace.HEADERS, "Authorization": token},
            timeout=60,
        ).raise_for_status()
        print(f"  Deleted batch {i // 50 + 1} ({len(batch)} listings)", flush=True)

    # Re-list at new prices in batches of 30.
    print(f"Re-listing {len(relist_payload)} item(s) at new prices...", flush=True)
    for i in range(0, len(relist_payload), 30):
        batch = relist_payload[i:i + 30]
        tcgmarketplace.bulk_list(batch, token)
        print(f"  Listed batch {i // 30 + 1} ({len(batch)} items)", flush=True)

    # Update the snapshot so the dashboard doesn't flag these as "Looks sold?".
    tcgmarketplace.export_my_listings(MY_LISTINGS_FILE)
    print(f"\nDone — repriced {len(relist_payload)} listing(s).")


if __name__ == "__main__":
    main()
