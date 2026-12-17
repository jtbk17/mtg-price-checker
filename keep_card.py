"""Mark a card as 'keep' so it's never auto-listed, and delist it from TCGMP.

Adds the variant_id to docs/keep_flags.json. list_on_tcgmp.py skips any
card whose variant_id appears in that file. If the card is currently listed
on TCGMP it's deleted first.

Usage:
    python keep_card.py <variant_id>
    python keep_card.py <variant_id> --dry-run
"""

import argparse
import json
import sys
from pathlib import Path

import tcgmarketplace

WATCHLIST_FILE  = Path(__file__).parent / "docs" / "watchlist.json"
KEEP_FLAGS_FILE = Path(__file__).parent / "docs" / "keep_flags.json"
MY_LISTINGS_FILE = Path(__file__).parent / "docs" / "my_listings.json"
MTG_CAT = "3"
BATCH = 50


def _load_keep_flags():
    try:
        return set(json.loads(KEEP_FLAGS_FILE.read_text()).get("kept", []))
    except (OSError, ValueError):
        return set()


def _save_keep_flags(flags):
    KEEP_FLAGS_FILE.write_text(json.dumps({"kept": sorted(flags)}, indent=2))


def _fetch_listing_id(variant_id, watchlist_file):
    """Return the TCGMP listing_id for this variant, or None if not listed."""
    data = json.loads(watchlist_file.read_text())
    item = next(
        (i for i in data.get("items", []) if i.get("variant_id") == variant_id),
        None,
    )
    if not item or not item.get("tcgmarketplace_listed_qty"):
        return None, item

    # Find the listing_id from the live API.
    listing_key = item.get("tcgmarketplace_listing_key")
    if not listing_key:
        return None, item

    try:
        resp = tcgmarketplace._session.get(
            f"{tcgmarketplace.BASE_URL}/view/user/listing/{tcgmarketplace.SELLER_USER_ID}",
            timeout=20,
        )
        resp.raise_for_status()
        categories = resp.json().get("data", {}).get("data") or []
    except Exception as exc:
        print(f"Warning: could not fetch listings to find listing_id: {exc}")
        return None, item

    for cat in categories:
        if str(cat.get("category_id")) != MTG_CAT:
            continue
        for listing in cat.get("data") or []:
            raw_cond = listing.get("crd_condition") or "NM"
            cond_code = tcgmarketplace.CONDITION_CODES.get(raw_cond, raw_cond)
            key = tcgmarketplace.listing_key(
                listing.get("product_id"),
                tcgmarketplace._is_foil_listing(listing),
                listing.get("crd_language"),
                cond_code,
            )
            if key == listing_key:
                return listing.get("listing_id"), item
    return None, item


def main():
    parser = argparse.ArgumentParser(description="Mark a card as keep and delist from TCGMP")
    parser.add_argument("variant_id", help="The card's variant_id from watchlist.json")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not WATCHLIST_FILE.exists():
        print(f"Error: {WATCHLIST_FILE} not found")
        sys.exit(1)

    flags = _load_keep_flags()
    if args.variant_id in flags:
        print(f"{args.variant_id} is already in keep_flags.json")
    else:
        print(f"Adding {args.variant_id} to keep_flags.json")
        if not args.dry_run:
            flags.add(args.variant_id)
            _save_keep_flags(flags)

    # Delist from TCGMP if currently listed.
    listing_id, item = _fetch_listing_id(args.variant_id, WATCHLIST_FILE)
    name = (item or {}).get("name", args.variant_id)

    if listing_id is None:
        print(f"{name}: not currently listed on TCGMP — nothing to delist")
    elif args.dry_run:
        print(f"[DRY RUN] Would delist listing_id={listing_id} for {name}")
    else:
        token = tcgmarketplace.get_token()
        resp = tcgmarketplace._session.post(
            f"{tcgmarketplace.BASE_URL}/publish/delete-bulk",
            json={"list": [listing_id], "collection": 0},
            headers={"Authorization": token},
            timeout=30,
        )
        resp.raise_for_status()
        print(f"Delisted {name} (listing_id={listing_id})")
        # Refresh my_listings.json so the next auction_deals.py run sees the removal.
        tcgmarketplace.export_my_listings(MY_LISTINGS_FILE)
        print(f"Updated {MY_LISTINGS_FILE}")

    if not args.dry_run:
        print("\nCommit docs/keep_flags.json (and docs/my_listings.json if changed) to persist.")


if __name__ == "__main__":
    main()
