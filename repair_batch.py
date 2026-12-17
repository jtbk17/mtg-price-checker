"""One-off: replace the Joel listings that merged foil and non-foil copies.

    python repair_batch.py [--dry-run]
"""

import json
import sys

import tcgmarketplace
from delist_review import live_listings


def match(spec, rows):
    """The newest live listing that is exactly what the faulty run created."""
    found = [r for r in rows
             if str(r.get("product_id")) == str(spec["product_id"])
             and (str(r.get("crd_foil") or "0") != "0") == bool(spec["foil"])
             and r.get("crd_condition") == "NM" and r.get("created_date") == "17/12/2026"
             and int(r["quantity"]) == spec["quantity"] and abs(float(r["price"]) - spec["price"]) < 0.001]
    return max((r["listing_id"] for r in found), default=None)


def main():
    plan = json.load(open("backups/joel-repair.json"))
    rows = live_listings()
    ids = [match(spec, rows) for spec in plan["remove"]]
    missing = [s["name"] for s, i in zip(plan["remove"], ids) if i is None]
    print(f"remove {len(plan['remove'])} listing(s), matched {len(ids) - len(missing)}; add {len(plan['add'])}")
    if missing or len(set(ids)) != len(ids):
        sys.exit(f"Not every faulty listing matched, so nothing was changed: {missing}")
    if "--dry-run" in sys.argv:
        return
    token = tcgmarketplace.get_token()
    for i in range(0, len(ids), 50):
        resp = tcgmarketplace._session.post(
            f"{tcgmarketplace.BASE_URL}/publish/delete-bulk", json={"list": ids[i:i + 50], "collection": 0},
            headers={**tcgmarketplace.HEADERS, "Authorization": token}, timeout=60)
        resp.raise_for_status()
    print(f"removed {len(ids)}")
    add = [{k: v for k, v in e.items() if k != "name"} for e in plan["add"]]
    for i in range(0, len(add), 30):
        tcgmarketplace.bulk_list(add[i:i + 30], token)
    print(f"added {len(add)}")


if __name__ == "__main__":
    main()
