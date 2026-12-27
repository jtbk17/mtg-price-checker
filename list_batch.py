"""List a saved batch of cards on TCGMP, once.

    python list_batch.py backups/joel-cheap-list.json [--dry-run]

Copies already live are subtracted, so running it again doesn't list twice.
"""

import json
import sys

import tcgmarketplace
from list_on_tcgmp import FINISH_TO_FOIL


def main():
    cards = json.load(open(sys.argv[1]))
    mine = tcgmarketplace.get_my_listings()
    if mine is None:
        sys.exit("Couldn't read the shop's live listings, so nothing was listed")
    wanted, missing = {}, []
    for c in cards:
        pid = tcgmarketplace.find_id(
            c["name"], c["set_name"], set_code=c.get("set_code"),
            collector_number=c.get("collector_number"), finish=c["printing"], lang=c.get("lang"))
        condition = tcgmarketplace.condition_code(c.get("condition"))
        if not condition:
            sys.exit(f"{c['name']}: unknown condition {c['condition']!r}, so nothing was listed")
        if not pid:
            missing.append(f"{c['name']} ({c['set_name']}, {c['printing']})")
            continue
        # printing is "Foil"/"Normal" here, which card_listing_key() doesn't read.
        key = tcgmarketplace.listing_key(
            pid, FINISH_TO_FOIL.get(c["printing"], 0), c.get("lang"),
            condition)
        entry = wanted.setdefault(key, {
            "product_id": pid, "quantity": 0, "price": c["price"], "language": (c.get("lang") or "en").upper(),
            "condition": condition, "foil": FINISH_TO_FOIL.get(c["printing"], 0)})
        entry["quantity"] += c["quantity"]
    items = []
    for key, entry in wanted.items():
        entry["quantity"] -= mine.get(key, {}).get("quantity", 0)
        if entry["quantity"] > 0:
            items.append(entry)
    print(f"to list: {len(items)} listing(s), {sum(i['quantity'] for i in items)} copies, "
          f"${sum(i['quantity'] * i['price'] for i in items):.2f}; not found on TCGMP: {len(missing)}")
    for name in missing:
        print(f"  not found: {name}")
    if "--dry-run" in sys.argv or not items:
        return
    token = tcgmarketplace.get_token()
    for i in range(0, len(items), 30):
        tcgmarketplace.bulk_list(items[i:i + 30], token)
        print(f"batch {i // 30 + 1} OK", flush=True)


if __name__ == "__main__":
    main()
