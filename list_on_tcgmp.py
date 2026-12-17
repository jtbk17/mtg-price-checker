"""List unlisted inventory cards on TheTCGMarketplace.

Reads docs/watchlist.json (the same file the dashboard uses), finds every
card where quantity > tcgmarketplace_listed_qty, looks up the TCGMP product
id from the local cache, and calls the add-bulk endpoint.

Usage:
    python list_on_tcgmp.py              # list all unlisted cards
    python list_on_tcgmp.py --dry-run    # preview without actually listing
    python list_on_tcgmp.py --owner Joel # filter to one owner

The TCGMP bearer token must be in the TCGMP_TOKEN environment variable.
Price defaults to tcgmarketplace_price (the current market price for the
card's condition/finish). Cards with no TCGMP price are skipped with a
warning — list those manually or add a price override.
"""

import argparse
import json
import os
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
    parser.add_argument("--owner", help="Only list cards belonging to this owner")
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

    if args.owner:
        items = [i for i in items if i.get("owner") == args.owner]

    to_list = [
        i for i in items
        if (i.get("quantity") or 0) > (i.get("tcgmarketplace_listed_qty") or 0)
    ]

    if not to_list:
        print("No unlisted cards found.")
        return

    print(f"Found {len(to_list)} card(s) with unlisted quantity:\n")

    payload = []
    for item in to_list:
        unlisted_qty = item["quantity"] - (item.get("tcgmarketplace_listed_qty") or 0)
        finish = item.get("printing", "Normal")
        foil = FINISH_TO_FOIL.get(finish, 0)
        name = item.get("name", "?")
        set_name = item.get("set_name", "")
        price = item.get("tcgmarketplace_price")
        lang = (item.get("lang") or "en").upper()

        if price is None:
            print(f"  SKIP  {name} ({set_name}, {finish}) — no TCGMP price, list manually")
            continue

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

        print(f"  LIST  {name} ({set_name}, {finish}) x{unlisted_qty} @ ${price:.2f}  [id={product_id}]")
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


if __name__ == "__main__":
    main()
