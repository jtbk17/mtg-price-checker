"""Fetch TCGMP pending (status=1) orders, update docs/tcgmp_orders.json,
and auto-apply tcgmpSync for unambiguous matches. Replaces the manual
"Write these to the sheets" step and the nightly export_orders.py run.
Runs every 30 min via auction-deals.yml.
"""

import json
import logging
import os
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path

import tcgmarketplace

logger = logging.getLogger("tcg-price-checker")

SHEETS_API_URL = "https://script.google.com/macros/s/AKfycbyHzEPynfBNbjd6_ZawrW47MmlicWc0BZuznQYO-wJmZ5l49v0enPtAK6tbz0EUzXyT/exec"
SGT = timezone(timedelta(hours=8))
OUT = Path(__file__).parent / "docs" / "tcgmp_orders.json"


def fetch_pending() -> list[dict]:
    token = tcgmarketplace.get_token()
    BASE = tcgmarketplace.BASE_URL
    h = {"Authorization": token}

    r = requests.get(f"{BASE}/notification/view-all", headers=h, timeout=15)
    r.raise_for_status()
    notifs = r.json().get("data", {}).get("data") or []

    seen: set[str] = set()
    order_ids: list[str] = []
    for n in notifs:
        if n.get("type") == 1:
            ref = n.get("ref_id")
            if ref and ref not in seen:
                seen.add(ref)
                order_ids.append(ref)

    pending = []
    for oid in order_ids:
        r2 = requests.get(f"{BASE}/order/{oid}", headers=h, timeout=10)
        d = r2.json().get("data", {}).get("data") or []
        if not d:
            continue
        o = d[0]
        if o.get("status") != 1:
            continue

        items = o.get("items", [])
        if len(items) == 1:
            item_name = items[0]["name"].strip()
        elif items:
            item_name = f"{items[0]['name'].strip()} (+{len(items) - 1} more)"
        else:
            item_name = "Unknown"

        try:
            dt = datetime.strptime(o["created_date"], "%d/%m/%Y %H:%M").replace(tzinfo=SGT)
            created_iso = dt.isoformat()
        except Exception:
            created_iso = None

        def _item_dict(i):
            d = {"name": i["name"].strip(), "quantity": i["quantity"], "foil": i.get("crd_foil"),
                 "price": round(float(i.get("price") or 0), 2) or None}
            product_id = i.get("product_id")
            if product_id:
                collector = tcgmarketplace._fetch_printing_number(product_id)
                if collector:
                    d["collector"] = collector
            return d

        pending.append({
            "order_id": o["order_id"],
            "created_at": created_iso,
            "created_display": o.get("created_date", ""),
            "item_name": item_name,
            "items": [_item_dict(i) for i in items],
            "qty": sum(i["quantity"] for i in items),
            "grand_total": float(o.get("grand_total", 0)),
            "amount_to_receive": float(o.get("amount_to_receive") or 0),
            "shipping_method": o.get("shipping_method", ""),
            "pickup_branch": o.get("pickup_branch_name") or o.get("dropoff_branch_name") or "",
            "buyer_username": o.get("customer_username", ""),
            "region": o.get("buyer_region", "SG"),
        })

    pending.sort(key=lambda x: x["created_at"] or "")
    return pending


def sheets_post(passcode, payload):
    resp = requests.post(SHEETS_API_URL, data=json.dumps({"passcode": passcode, **payload}), timeout=90)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Apps Script error: {data.get('error')}")
    return data


def run():
    pending = fetch_pending()

    # Update tcgmp_orders.json for the dashboard panel.
    OUT.write_text(json.dumps({"exported_at": datetime.now(SGT).isoformat(), "pending": pending}, indent=2, ensure_ascii=False))
    print(f"Exported {len(pending)} pending TCGMP order(s) → {OUT}")

    passcode = os.environ.get("SHEETS_PASSCODE")
    if not passcode:
        logger.info("No SHEETS_PASSCODE — skipping auto tcgmpSync")
        return
    if not pending:
        print("No pending orders to sync")
        return

    # Web app maps created_at → created before sending; replicate that here.
    sync_orders = [{"order_id": o["order_id"], "created": o["created_at"], "items": o["items"]} for o in pending]

    print(f"Calling tcgmpSync(apply=True) for {len(sync_orders)} order(s)…")
    result = sheets_post(passcode, {"action": "tcgmpSync", "orders": sync_orders, "apply": True, "picks": {}})
    rows = result.get("tcgmp") or []

    for r in rows:
        action = r.get("action", "?")
        line = f"  {r.get('orderId','?')} {r.get('card','?')} qty={r.get('qty')} → {action}"
        if action == "unmatched":
            line += f" ({r.get('why','?')})"
        else:
            line += f" [{r.get('owner','')}]"
        print(line)

    applied = sum(1 for r in rows if r.get("action") in ("add", "pay", "link"))
    unmatched = sum(1 for r in rows if r.get("action") == "unmatched")
    print(f"Done — {applied} applied, {unmatched} unmatched (need manual review)")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
