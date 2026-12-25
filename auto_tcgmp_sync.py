"""Fetch TCGMP pending (status=1) orders, update docs/tcgmp_orders.json,
and auto-apply tcgmpSync for unambiguous matches. Replaces the manual
"Write these to the sheets" step and the nightly export_orders.py run.
Runs every 5 min via auction-deals.yml.
"""

import html
import json
import logging
import os
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path

import tcgmarketplace
import telegram_notify

logger = logging.getLogger("tcg-price-checker")

SHEETS_API_URL = "https://script.google.com/macros/s/AKfycbyHzEPynfBNbjd6_ZawrW47MmlicWc0BZuznQYO-wJmZ5l49v0enPtAK6tbz0EUzXyT/exec"
SGT = timezone(timedelta(hours=8))
OUT = Path(__file__).parent / "docs" / "tcgmp_orders.json"


def fetch_orders(statuses, order_ids=None) -> list[dict]:
    """Our TCGMP orders whose status is in `statuses`, oldest first: the given
    ids, or every order in the account's notifications."""
    token = tcgmarketplace.get_token()
    BASE = tcgmarketplace.BASE_URL
    h = {"Authorization": token}

    if order_ids is None:
        r = requests.get(f"{BASE}/notification/view-all", headers=h, timeout=15)
        r.raise_for_status()
        notifs = r.json().get("data", {}).get("data") or []
        order_ids = [n["ref_id"] for n in notifs if n.get("type") == 1 and n.get("ref_id")]
    order_ids = list(dict.fromkeys(order_ids))

    orders = []
    for oid in order_ids:
        r2 = requests.get(f"{BASE}/order/{oid}", headers=h, timeout=10)
        d = r2.json().get("data", {}).get("data") or []
        if not d:
            continue
        o = d[0]
        if o.get("status") not in statuses:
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
            if i.get("crd_language"):
                d["language"] = str(i["crd_language"]).lower()
            product_id = i.get("product_id")
            if product_id:
                collector = tcgmarketplace._fetch_printing_number(product_id)
                if collector:
                    d["collector"] = collector
            return d

        orders.append({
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

    orders.sort(key=lambda x: x["created_at"] or "")
    return orders


def fetch_pending() -> list[dict]:
    return fetch_orders({1})


def sync_to_sheets(passcode, orders, apply):
    """Runs the Apps Script's tcgmpSync over `orders` and returns its rows
    (apply=False only previews). It maps created_at → created like the web app."""
    payload = [{"order_id": o["order_id"], "created": o["created_at"], "items": o["items"]} for o in orders]
    return sheets_post(passcode, {"action": "tcgmpSync", "orders": payload, "apply": apply, "picks": {}}).get("tcgmp") or []


def print_rows(rows):
    for r in rows:
        action = r.get("action", "?")
        line = f"  {r.get('orderId','?')} {r.get('card','?')} qty={r.get('qty')} → {action}"
        if action == "unmatched":
            line += f" ({r.get('why','?')})"
        else:
            line += f" [{r.get('owner','')}]"
        if r.get("wrongVersion"):
            line += f" WRONG VERSION: {r['wrongVersion']}"
        print(line)


def problems_in(rows):
    """{order line: what's wrong} for the lines that need a person."""
    found = {}
    for r in rows:
        why = r.get("wrongVersion")
        if r.get("action") == "unmatched":
            why = r.get("why") or "more than one copy fits, pick one on the dashboard"
        if why:
            found[str(r.get("lineKey") or r.get("orderId"))] = f"{r.get('orderId')} {r.get('card')}: {why}"
    return found


def tell_about(problems, already_told):
    """Telegram, once per problem. Returns the ones that have been told."""
    new = {k: v for k, v in problems.items() if already_told.get(k) != v}
    if new:
        try:
            telegram_notify.send_message("TCGMP orders that need you:\n" + "\n".join(html.escape(v) for v in new.values()))
        except Exception as exc:
            logger.warning("Couldn't send the order alert: %s", exc)
            return {k: v for k, v in problems.items() if k not in new}
    return problems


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
    try:
        told = json.loads(OUT.read_text()).get("problems") or {}
    except (OSError, ValueError):
        told = {}

    def export(problems):
        OUT.write_text(json.dumps({"exported_at": datetime.now(SGT).isoformat(), "pending": pending, "problems": problems},
                                  indent=2, ensure_ascii=False))

    export(told)
    print(f"Exported {len(pending)} pending TCGMP order(s) → {OUT}")

    passcode = os.environ.get("SHEETS_PASSCODE")
    if not passcode:
        logger.info("No SHEETS_PASSCODE — skipping auto tcgmpSync")
        return
    if not pending:
        print("No pending orders to sync")
        return

    print(f"Calling tcgmpSync(apply=True) for {len(pending)} order(s)…")
    rows = sync_to_sheets(passcode, pending, apply=True)
    print_rows(rows)
    export(tell_about(problems_in(rows), told))

    applied = sum(1 for r in rows if r.get("action") in ("add", "pay", "link"))
    unmatched = sum(1 for r in rows if r.get("action") == "unmatched")
    print(f"Done — {applied} applied, {unmatched} unmatched (need manual review)")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
