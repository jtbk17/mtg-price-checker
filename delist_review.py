"""Delist Shared cards whose price is doubtful, so they can be reviewed by hand.

Doubtful = list_on_tcgmp's "review" route (no other seller to price against,
or a price more than 3x away from Card Kingdom). A listing is left alone if
any Joel card, or a Shared card with a confident price, sits on the same
listing key.

    python delist_review.py plan     # write the backup, drop them from my_listings.json
    python delist_review.py delete   # delete the listings named in the backup

    python delist_review.py relist   # put back the ones flagged only for having no
                                     # other seller, at their old price (add --dry-run)

The baseline (my_listings.json) is committed between the two steps, so the
delisting is never reported as "Looks sold?".
"""

import json
import sys
from pathlib import Path

import tcgmarketplace
from list_on_tcgmp import FINISH_TO_FOIL, _sell_route

ROOT = Path(__file__).parent
BACKUP = ROOT / "backups" / "delisted-review.json"
WATCHLIST = ROOT / "docs" / "watchlist.json"
MY_LISTINGS = ROOT / "docs" / "my_listings.json"


def live_listings():
    resp = tcgmarketplace._session.get(
        f"{tcgmarketplace.BASE_URL}/view/user/listing/{tcgmarketplace.SELLER_USER_ID}", timeout=30)
    resp.raise_for_status()
    rows = {}
    for cat in resp.json().get("data", {}).get("data") or []:
        if str(cat.get("category_id")) != tcgmarketplace.MTG_CATEGORY_ID:
            continue
        for row in cat.get("data") or []:
            cond = row.get("crd_condition") or "NM"
            row["key"] = tcgmarketplace.listing_key(
                row.get("product_id"), tcgmarketplace._is_foil_listing(row),
                row.get("crd_language"), tcgmarketplace.CONDITION_CODES.get(cond, cond))
            rows[row["listing_id"]] = row
    return list(rows.values())


def select(items, listings):
    doubtful, safe = {}, set()
    for item in items:
        key = item.get("tcgmarketplace_listing_key")
        if not key or not item.get("tcgmarketplace_listed_qty"):
            continue
        if item.get("owner") == "Shared" and _sell_route(item)[0] == "review":
            doubtful[key] = item
        else:
            safe.add(key)
    picked = []
    for row in listings:
        item = doubtful.get(row["key"])
        if item and row["key"] not in safe:
            picked.append({
                "listing_id": row["listing_id"], "key": row["key"], "product_id": row.get("product_id"),
                "name": item.get("name"), "set_name": item.get("set_name"), "printing": item.get("printing"),
                "quantity": int(row.get("quantity") or 0), "price": float(row.get("price") or 0),
                "condition": row.get("crd_condition"), "language": row.get("crd_language"),
                "listed_on": row.get("created_date"), "card_kingdom": item.get("latest_price"),
                "other_seller": item.get("tcgmarketplace_price"),
            })
    return picked


def plan():
    picked = select(json.loads(WATCHLIST.read_text())["items"], live_listings())
    BACKUP.parent.mkdir(exist_ok=True)
    BACKUP.write_text(json.dumps(picked, indent=1))
    print(f"{len(picked)} listing(s), {sum(p['quantity'] for p in picked)} copies, "
          f"${sum(p['quantity'] * p['price'] for p in picked):.2f}")
    mine = json.loads(MY_LISTINGS.read_text())
    for p in picked:
        mine["listings"].pop(p["key"], None)
    MY_LISTINGS.write_text(json.dumps(mine, separators=(",", ":")))


def delete():
    ids = [p["listing_id"] for p in json.loads(BACKUP.read_text())]
    token = tcgmarketplace.get_token()
    for i in range(0, len(ids), 50):
        resp = tcgmarketplace._session.post(
            f"{tcgmarketplace.BASE_URL}/publish/delete-bulk",
            json={"list": ids[i:i + 50], "collection": 0},
            headers={**tcgmarketplace.HEADERS, "Authorization": token}, timeout=60)
        resp.raise_for_status()
        print(f"batch {i // 50 + 1}: {str(resp.json())[:200]}")
    left = {row["listing_id"] for row in live_listings()} & set(ids)
    tcgmarketplace.export_my_listings(MY_LISTINGS)
    print(f"deleted {len(ids) - len(left)} of {len(ids)}; still live: {len(left)}")
    if left:
        sys.exit(1)


def to_relist(backup, listings):
    """Backed-up listings with no other seller whose key isn't live now, so a
    second run never lists the same card twice."""
    live = {row["key"] for row in listings}
    return [{"product_id": p["product_id"], "quantity": p["quantity"], "price": p["price"],
             "language": p["language"], "condition": p["condition"],
             "foil": FINISH_TO_FOIL.get(p["printing"], 0)}
            for p in backup if p["other_seller"] is None and p["key"] not in live]


def relist(dry_run):
    items = to_relist(json.loads(BACKUP.read_text()), live_listings())
    print(f"to relist: {len(items)} listing(s), {sum(i['quantity'] for i in items)} copies, "
          f"${sum(i['quantity'] * i['price'] for i in items):.2f}")
    if dry_run or not items:
        return
    token = tcgmarketplace.get_token()
    for i in range(0, len(items), 30):
        tcgmarketplace.bulk_list(items[i:i + 30], token)
        print(f"batch {i // 30 + 1} OK", flush=True)
    tcgmarketplace.export_my_listings(MY_LISTINGS)
    print(f"still not live: {len(to_relist(json.loads(BACKUP.read_text()), live_listings()))}")


if __name__ == "__main__":
    if sys.argv[1] == "relist":
        relist("--dry-run" in sys.argv)
    else:
        {"plan": plan, "delete": delete}[sys.argv[1]]()
