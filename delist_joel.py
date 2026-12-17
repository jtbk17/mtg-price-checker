"""Delist all Joel's current TCGMP listings.

Loads Joel's listing keys from docs/watchlist.json, fetches every live
shop listing from TCGMP, deletes the ones that belong to Joel's cards,
then refreshes docs/my_listings.json so the next auction_deals.py run
sees an already-empty state and fires no false "looks sold?" notifications.

Usage:
    python delist_joel.py               # delist for real
    python delist_joel.py --dry-run     # preview without deleting
"""

import argparse
import json
import os
import sys
from pathlib import Path

import tcgmarketplace

WATCHLIST_FILE = Path(__file__).parent / "docs" / "watchlist.json"
MY_LISTINGS_FILE = Path(__file__).parent / "docs" / "my_listings.json"
MTG_CAT = "3"
BATCH = 50


def _fetch_listings_with_ids():
    """All live MTG shop listings as [{listing_id, key}]."""
    resp = tcgmarketplace._session.get(
        f"{tcgmarketplace.BASE_URL}/view/user/listing/{tcgmarketplace.SELLER_USER_ID}",
        timeout=20,
    )
    resp.raise_for_status()
    categories = resp.json().get("data", {}).get("data") or []
    result = []
    for cat in categories:
        if str(cat.get("category_id")) != MTG_CAT:
            continue
        for listing in cat.get("data") or []:
            lid = listing.get("listing_id")
            if lid is None:
                continue
            raw_cond = listing.get("crd_condition") or "NM"
            cond_code = tcgmarketplace.CONDITION_CODES.get(raw_cond, raw_cond)
            key = tcgmarketplace.listing_key(
                listing.get("product_id"),
                tcgmarketplace._is_foil_listing(listing),
                listing.get("crd_language"),
                cond_code,
            )
            result.append({"listing_id": lid, "key": key})
    return result


def _delete_bulk(ids, token):
    import requests
    resp = tcgmarketplace._session.post(
        f"{tcgmarketplace.BASE_URL}/publish/delete-bulk",
        json={"list": ids, "collection": 0},
        headers={"Authorization": token},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def main():
    parser = argparse.ArgumentParser(description="Delist all Joel's TCGMP listings")
    parser.add_argument("--dry-run", action="store_true", help="Preview only, no deletes")
    args = parser.parse_args()

    if not WATCHLIST_FILE.exists():
        print(f"Error: {WATCHLIST_FILE} not found — run the nightly refresh first")
        sys.exit(1)

    # Joel's listing keys from watchlist.json
    data = json.loads(WATCHLIST_FILE.read_text())
    joel_keys = {
        item["tcgmarketplace_listing_key"]
        for item in data.get("items", [])
        if item.get("owner") == "Joel" and item.get("tcgmarketplace_listing_key")
    }
    print(f"Joel has {len(joel_keys)} listing key(s) tracked in watchlist.json")

    # Fetch all live listings
    print("Fetching live shop listings from TCGMP...")
    all_listings = _fetch_listings_with_ids()
    print(f"Found {len(all_listings)} total listing(s) in shop")

    # Keep only Joel's
    joel_listings = [l for l in all_listings if l["key"] in joel_keys]
    joel_ids = [l["listing_id"] for l in joel_listings]
    print(f"Matched {len(joel_ids)} listing(s) to Joel's cards")

    if not joel_ids:
        print("Nothing to delete.")
    elif args.dry_run:
        print(f"[DRY RUN] Would delete {len(joel_ids)} listing(s).")
    else:
        token = os.environ.get("TCGMP_TOKEN") or tcgmarketplace.get_token()
        print("Logged in to TCGMP.")

        total_batches = (len(joel_ids) + BATCH - 1) // BATCH
        for i in range(0, len(joel_ids), BATCH):
            batch = joel_ids[i : i + BATCH]
            batch_num = i // BATCH + 1
            print(f"  Batch {batch_num}/{total_batches} ({len(batch)} items)...", end=" ", flush=True)
            _delete_bulk(batch, token)
            print("OK")

        print(f"\nDeleted {len(joel_ids)} listing(s).")

    # Always refresh my_listings.json so the next auction_deals.py run
    # reads an already-updated state as "previous" and fires no notifications.
    if not args.dry_run:
        print("\nRefreshing docs/my_listings.json...")
        tcgmarketplace.export_my_listings(MY_LISTINGS_FILE)
        print(f"Updated {MY_LISTINGS_FILE}")
        print(
            "\nNext step: commit and push my_listings.json so GitHub Actions sees"
            " the new baseline before it next runs:\n"
            "  git add docs/my_listings.json && git commit -m 'Delist Joel: update listing snapshot' && git push"
        )


if __name__ == "__main__":
    main()
