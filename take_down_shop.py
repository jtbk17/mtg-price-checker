"""One-off, 27 Dec 2026: takes down every Magic listing, for the owner's stock count.

    python take_down_shop.py            # save every listing to backups/shop-listings.json
    python take_down_shop.py --apply    # delete exactly the listings in that backup
"""

import collections
import json
import sys
from pathlib import Path

import tcgmarketplace

BACKUP = Path(__file__).parent / "backups" / "shop-listings.json"
FIELDS = ("listing_id", "product_id", "name", "setname", "quantity", "price", "crd_language", "crd_condition", "crd_foil", "created_date")


def shop():
    resp = tcgmarketplace._session.get(f"{tcgmarketplace.BASE_URL}/view/user/listing/{tcgmarketplace.SELLER_USER_ID}", timeout=60)
    resp.raise_for_status()
    cats = resp.json()["data"]["data"] or []
    print("listings by category:", {str(c.get("category_id")): len(c.get("data") or []) for c in cats})
    return {r["listing_id"]: r for c in cats if str(c.get("category_id")) == tcgmarketplace.MTG_CATEGORY_ID for r in c.get("data") or []}


live = shop()
if "--apply" not in sys.argv:
    rows = [{k: r.get(k) for k in FIELDS} for r in live.values()]
    BACKUP.write_text("[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n")
    print(f"backed up {len(rows)} listing(s), {sum(int(r['quantity']) for r in rows)} copies, ${sum(int(r['quantity']) * float(r['price']) for r in rows):.2f}")
    print("fields seen:", sorted(next(iter(live.values()))))
    print(collections.Counter((r["crd_language"], r["crd_condition"], str(r["crd_foil"])) for r in rows).most_common(8))
    sys.exit()

saved = {r["listing_id"] for r in json.loads(BACKUP.read_text())}
ids = sorted(saved & set(live))
print(f"{len(ids)} to take down; {len(set(live) - saved)} live listing(s) aren't in the backup and stay")
token = tcgmarketplace.get_token()
for i in range(0, len(ids), 50):
    try:
        resp = tcgmarketplace._session.post(f"{tcgmarketplace.BASE_URL}/publish/delete-bulk", json={"list": ids[i:i + 50], "collection": 0},
                                            headers={**tcgmarketplace.HEADERS, "Authorization": token}, timeout=60)
        resp.raise_for_status()
        print(f"batch {i // 50 + 1} OK", flush=True)
    except Exception as exc:
        print(f"batch {i // 50 + 1} FAILED: {exc}", flush=True)
left = shop()
print(f"taken down {len(set(ids) - set(left))} of {len(ids)}; Magic listings still live: {len(left)}")
if set(ids) & set(left):
    sys.exit(1)
