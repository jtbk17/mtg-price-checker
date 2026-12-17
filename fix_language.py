"""One-off: fix listings that went up as English for non-English cards.

Entries with a new_key are put back in the right language at the same price;
the rest are only taken down. Safe to run again after a failure.

    python fix_language.py [--dry-run]
"""

import json
import sys

import tcgmarketplace
from delist_review import live_listings


def main():
    plan = json.load(open("backups/language-fix.json"))
    rows = live_listings()
    old = {p["old_key"] for p in plan}
    ids = [r["listing_id"] for r in rows if r["key"] in old]
    live = {r["key"] for r in rows}
    add = [{"product_id": p["product_id"], "quantity": p["quantity"], "price": p["price"],
            "language": p["language"], "condition": "NM", "foil": p["foil"]}
           for p in plan if p["new_key"] and p["new_key"] not in live]
    print(f"remove {len(ids)} listing(s); add {len(add)}")
    if "--dry-run" in sys.argv:
        return
    token = tcgmarketplace.get_token()
    if ids:
        tcgmarketplace._session.post(
            f"{tcgmarketplace.BASE_URL}/publish/delete-bulk", json={"list": ids, "collection": 0},
            headers={**tcgmarketplace.HEADERS, "Authorization": token}, timeout=60).raise_for_status()
    if add:
        tcgmarketplace.bulk_list(add, token)
    after = {r["key"] for r in live_listings()}
    print(f"done; old still live: {len(old & after)}; missing: "
          f"{sum(1 for p in plan if p['new_key'] and p['new_key'] not in after)}")


if __name__ == "__main__":
    main()
