"""List unlisted inventory cards on TheTCGMarketplace.

Reads docs/watchlist.json (the same file the dashboard uses), finds every
card where quantity > tcgmarketplace_listed_qty, looks up the TCGMP product
id from the local cache, and calls the add-bulk endpoint.

Usage:
    python list_on_tcgmp.py                        # list all unlisted copies
    python list_on_tcgmp.py --dry-run              # preview without actually listing
    python list_on_tcgmp.py --owner Joel           # filter to one owner
    python list_on_tcgmp.py --owner Joel --owner Shared  # multiple owners
    python list_on_tcgmp.py --price-below 0.01     # undercut cheapest by $0.01
    python list_on_tcgmp.py --max-qty 1            # list at most 1 copy per card

The TCGMP bearer token must be in the TCGMP_TOKEN environment variable.
Price defaults to tcgmarketplace_price (cheapest competitor, excluding your
own listings). Falls back to CK retail price for cards with no TCGMP
listings yet. --price-below subtracts that amount from whichever price is
used, rounded to 2 decimal places (minimum $0.01).
Only cards with neither a TCGMP nor a CK price are skipped.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import tcgmarketplace

WATCHLIST_FILE = Path(__file__).parent / "docs" / "watchlist.json"

# TCGMP foil field: 0 = non-foil, 1 = foil (covers both regular foil and
# etched foil — TCGMP distinguishes etched via a separate product, not
# the foil flag, so they always have their own product_id already).
FINISH_TO_FOIL = {"Normal": 0, "Foil": 1, "Etched Foil": 1}


def main():
    parser = argparse.ArgumentParser(description="Bulk-list inventory cards on TCGMP")
    parser.add_argument("--dry-run", action="store_true", help="Preview without listing")
    parser.add_argument("--owner", action="append", metavar="NAME",
                        help="Only list cards belonging to this owner (repeat for multiple)")
    parser.add_argument("--price-below", type=float, default=0.0, metavar="AMOUNT",
                        help="Undercut cheapest competitor by this amount (e.g. 0.01)")
    parser.add_argument("--max-qty", type=int, default=None, metavar="N",
                        help="Cap quantity per card (e.g. --max-qty 1 to list one copy each)")
    parser.add_argument("--no-refresh", action="store_true",
                        help="Skip triggering the marketplace refresh after listing")
    args = parser.parse_args()

    token = os.environ.get("TCGMP_TOKEN")
    if not token and not args.dry_run:
        print("Error: TCGMP_TOKEN environment variable not set")
        sys.exit(1)

    if not WATCHLIST_FILE.exists():
        print(f"Error: {WATCHLIST_FILE} not found — run the nightly refresh first")
        sys.exit(1)

    data = json.loads(WATCHLIST_FILE.read_text())
    items = data.get("items", [])

    all_owners = sorted({i.get("owner") for i in items if i.get("owner")})
    if args.owner:
        owners = set(args.owner)
        items = [i for i in items if i.get("owner") in owners]
        if not items:
            data = json.loads(WATCHLIST_FILE.read_text())
            all_owners = sorted({i.get("owner") for i in data.get("items", []) if i.get("owner")})
            print(f"No cards found for owner(s): {', '.join(args.owner)}")
            print(f"Available owners: {', '.join(all_owners)}")
            return

    to_list = [
        i for i in items
        if (i.get("quantity") or 0) > (i.get("tcgmarketplace_listed_qty") or 0)
    ]

    if not to_list:
        print("No unlisted cards found.")
        return

    print(f"Found {len(to_list)} card(s) with unlisted quantity (owners: {', '.join(all_owners)}):\n")

    payload = []
    for item in to_list:
        unlisted_qty = item["quantity"] - (item.get("tcgmarketplace_listed_qty") or 0)
        if args.max_qty is not None:
            unlisted_qty = min(unlisted_qty, args.max_qty)
        finish = item.get("printing", "Normal")
        foil = FINISH_TO_FOIL.get(finish, 0)
        name = item.get("name", "?")
        set_name = item.get("set_name", "")
        price = item.get("tcgmarketplace_price")
        lang = (item.get("lang") or "en").upper()

        price_source = "TCGMP"
        if price is None:
            ck_price = item.get("latest_price")
            if ck_price is None:
                print(f"  SKIP  {name} ({set_name}, {finish}) — no TCGMP or CK price")
                continue
            price = ck_price
            price_source = "CK retail"

        price = max(0.01, round(price - args.price_below, 2))

        product_id = tcgmarketplace.find_id(
            name, set_name,
            set_code=item.get("set_code"),
            collector_number=item.get("collector_number"),
            finish=finish,
            lang=item.get("lang"),
        )
        if not product_id:
            print(f"  SKIP  {name} ({set_name}, {finish}) — product not found on TCGMP")
            continue

        print(f"  LIST  {name} ({set_name}, {finish}) x{unlisted_qty} @ ${price:.2f}  [{price_source}, id={product_id}]")
        payload.append({
            "product_id": product_id,
            "quantity": unlisted_qty,
            "price": price,
            "language": lang,
            "condition": item.get("condition", "NM"),
            "foil": foil,
        })

    print()
    if not payload:
        print("Nothing to list after filtering.")
        return

    if args.dry_run:
        print(f"[DRY RUN] Would list {len(payload)} item(s) — rerun without --dry-run to execute.")
        return

    print(f"Listing {len(payload)} item(s) on TCGMP...")
    try:
        result = tcgmarketplace.bulk_list(payload, token)
        print("Done:", result)
    except Exception as exc:
        print(f"Error: {exc}")
        sys.exit(1)

    if not args.no_refresh:
        print("\nTriggering marketplace refresh to update inventory...")
        try:
            subprocess.run(
                ["gh", "workflow", "run", "refresh-marketplace.yml"],
                check=True, capture_output=True, text=True,
            )
            print("Refresh triggered — inventory will update in a few minutes.")
        except subprocess.CalledProcessError as exc:
            print(f"Could not trigger refresh (run manually): {exc.stderr.strip()}")


if __name__ == "__main__":
    main()
