"""Take down the listing made under a card's old finish.

Copies that still are that finish (another owner's, say) share the listing
key, so up to --keep of them go straight back up at the same price.

    python change_finish.py <listing_key> --keep N [--dry-run]
"""

import argparse
from pathlib import Path

import tcgmarketplace
from delist_review import live_listings

MY_LISTINGS_FILE = Path(__file__).parent / "docs" / "my_listings.json"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("listing_key")
    parser.add_argument("--keep", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    rows = [r for r in live_listings() if r["key"] == args.listing_key]
    live = sum(int(r.get("quantity") or 0) for r in rows)
    keep = max(0, min(args.keep, live))
    if live <= keep:
        print(f"{args.listing_key}: {live} listed, {args.keep} still that finish - nothing to take down")
        return
    price = min(float(r["price"]) for r in rows)
    print(f"{args.listing_key}: remove {live} copies, put {keep} back at {price}")
    if args.dry_run:
        return
    product_id, foil, lang, condition = args.listing_key.split("|")
    token = tcgmarketplace.get_token()
    tcgmarketplace._session.post(
        f"{tcgmarketplace.BASE_URL}/publish/delete-bulk",
        json={"list": [r["listing_id"] for r in rows], "collection": 0},
        headers={**tcgmarketplace.HEADERS, "Authorization": token}, timeout=60).raise_for_status()
    if keep:
        tcgmarketplace.bulk_list([{
            "product_id": int(product_id), "quantity": keep, "price": price,
            "language": lang.upper(), "condition": condition, "foil": int(foil)}], token)
    # A fresh baseline, so this isn't reported as "Looks sold?".
    tcgmarketplace.export_my_listings(MY_LISTINGS_FILE)


if __name__ == "__main__":
    main()
