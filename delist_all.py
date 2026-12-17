"""Delete all our TCGMP listings in bulk.

Usage:
    python delist_all.py              # delete everything
    python delist_all.py --dry-run   # preview only

Requires TCGMP_TOKEN env var.
"""

import argparse
import os
import sys
import requests

BASE_URL  = "https://thetcgmarketplace.com:3501"
USER_ID   = 250
MTG_CAT   = "3"
BATCH     = 50


def fetch_listing_ids(today_only=False):
    resp = requests.get(f"{BASE_URL}/view/user/listing/{USER_ID}", timeout=20)
    resp.raise_for_status()
    categories = resp.json().get("data", {}).get("data") or []
    from datetime import date
    today_str = date.today().strftime("%d/%m/%Y")
    ids = []
    for cat in categories:
        if str(cat.get("category_id")) != MTG_CAT:
            continue
        for listing in cat.get("data") or []:
            if today_only and listing.get("created_date") != today_str:
                continue
            lid = listing.get("listing_id")
            if lid is not None:
                ids.append(lid)
    return ids


def delete_bulk(ids, token):
    resp = requests.post(
        f"{BASE_URL}/publish/delete-bulk",
        json={"list": ids, "collection": 0},
        headers={"Authorization": token},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def main():
    parser = argparse.ArgumentParser(description="Delete all TCGMP listings")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--today-only", action="store_true",
                        help="Only delete listings created today")
    args = parser.parse_args()

    token = os.environ.get("TCGMP_TOKEN")
    if not token and not args.dry_run:
        print("Error: TCGMP_TOKEN not set")
        sys.exit(1)

    print("Fetching listings...")
    ids = fetch_listing_ids(today_only=args.today_only)
    label = "today's" if args.today_only else "all"
    print(f"Found {len(ids)} {label} listing(s).")

    if not ids:
        print("Nothing to delete.")
        return

    if args.dry_run:
        print(f"[DRY RUN] Would delete {len(ids)} listing(s).")
        return

    total_batches = (len(ids) + BATCH - 1) // BATCH
    for i in range(0, len(ids), BATCH):
        batch     = ids[i:i + BATCH]
        batch_num = i // BATCH + 1
        print(f"  Batch {batch_num}/{total_batches} ({len(batch)} items)...", end=" ", flush=True)
        delete_bulk(batch, token)
        print("OK")

    print(f"\nDone — deleted {len(ids)} listing(s).")


if __name__ == "__main__":
    main()
