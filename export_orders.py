"""Export pending TCGMP orders (status=1, buyer paid, needs drop-off) to docs/tcgmp_orders.json."""
import json, requests
from pathlib import Path
from datetime import datetime, timezone, timedelta

import tcgmarketplace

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

        pending.append({
            "order_id": o["order_id"],
            "created_at": created_iso,
            "created_display": o.get("created_date", ""),
            "item_name": item_name,
            "items": [{
                "name": i["name"].strip(),
                "quantity": i["quantity"],
                "foil": i.get("crd_foil"),
            } for i in items],
            "qty": sum(i["quantity"] for i in items),
            "grand_total": float(o.get("grand_total", 0)),
            "amount_to_receive": float(o.get("amount_to_receive", 0)),
            "shipping_method": o.get("shipping_method", ""),
            "pickup_branch": o.get("pickup_branch_name") or o.get("dropoff_branch_name") or "",
            "buyer_username": o.get("customer_username", ""),
            "region": o.get("buyer_region", "SG"),
        })

    pending.sort(key=lambda x: x["created_at"] or "")
    return pending


def main() -> None:
    pending = fetch_pending()
    out = {
        "exported_at": datetime.now(SGT).isoformat(),
        "pending": pending,
    }
    OUT.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    print(f"Exported {len(pending)} pending TCGMP order(s) → {OUT}")


if __name__ == "__main__":
    main()
