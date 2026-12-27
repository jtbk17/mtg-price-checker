"""One-off: takes one listing down, by its exact key. Prints what it would do unless --apply."""

import sys

import tcgmarketplace
from delist_review import live_listings

KEY, NAME = "947898|0|en|NM", "Myrel, Shield of Argive"

rows = [r for r in live_listings() if r["key"] == KEY]
for r in rows:
    print({k: v for k, v in r.items() if k in ("listing_id", "product_id", "quantity", "price", "crd_language", "crd_condition", "crd_foil") or "name" in k and "user" not in k})
if len(rows) != 1 or int(rows[0]["quantity"]) != 1 or NAME not in str(rows[0]):
    sys.exit(f"Expected one copy of {NAME} on one listing, so nothing was changed")
if "--apply" in sys.argv:
    resp = tcgmarketplace._session.post(
        f"{tcgmarketplace.BASE_URL}/publish/delete-bulk", json={"list": [rows[0]["listing_id"]], "collection": 0},
        headers={**tcgmarketplace.HEADERS, "Authorization": tcgmarketplace.get_token()}, timeout=60)
    resp.raise_for_status()
    if any(r["key"] == KEY for r in live_listings()):
        sys.exit("Still listed")
    print("Taken down, and no longer in the live listings")
