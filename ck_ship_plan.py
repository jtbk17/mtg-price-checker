"""Build the CK buylist ship plan and write docs/ck_ship_plan.json.

Reads inventory from watchlist (both Joel and Shared), applies Joel's
keep-1-per-variant rule, and exports a full sendable-cards list so the
dashboard can show it as a dedicated menu. Also sends a single Telegram
message once the total sendable weight hits PARCEL_TARGET_KG.

The dashboard subtracts in-flight CK orders client-side (cards already
pulled/en-route) using the variant_id field exported here.

Reset the one-time Telegram flag with:
  python -c "import db; db.set_state('ck_ship_plan_notified', None)"
"""

import json
import logging
import requests
from datetime import datetime, timezone
from pathlib import Path

import cardkingdom
import db
import telegram_notify

logger = logging.getLogger("tcg-price-checker")

OUT = Path(__file__).parent / "docs" / "ck_ship_plan.json"

def _get_fx_rate(fallback=1.35):
    """Fetch current USD/SGD rate from Frankfurter. Falls back to `fallback`."""
    try:
        resp = requests.get("https://api.frankfurter.app/latest?from=USD&to=SGD", timeout=10)
        resp.raise_for_status()
        return float(resp.json()["rates"]["SGD"])
    except Exception as exc:
        logger.warning("Could not fetch USD/SGD rate: %s — using fallback %.4f", exc, fallback)
        return fallback


# ── Config ────────────────────────────────────────────────────────────────────
DUTY_RATE = 0.09               # 9 % Singapore GST on declared value
GRADING_HAIRCUT = 0.15         # 15 % of buylist assumed lost to grading below NM
CARD_WEIGHT_G = 2.0            # grams per sleeved card (rough)
PARCEL_TARGET_KG = 5.0         # Telegram alert threshold

# CK shipping tiers (declared USD value → flat shipping cost USD).
# Source: Card Kingdom's international shipping page (verify before each batch).
SHIPPING_TIERS = [
    (0,    1,   None),    # <$1 — CK won't accept
    (1,    75,  12.00),
    (75,   150, 20.00),
    (150,  300, 30.00),
    (300,  float("inf"), 40.00),
]

DEDUP_KEY = "ck_ship_plan_notified"

# ── Helpers ───────────────────────────────────────────────────────────────────

def _shipping_cost_usd(total_buylist_usd):
    for lo, hi, cost in SHIPPING_TIERS:
        if lo <= total_buylist_usd < hi:
            return cost
    return None


def _finish_from_variant(variant_id, printing):
    if variant_id:
        parts = variant_id.split(":")
        if len(parts) >= 2:
            return parts[1]
    p = (printing or "").lower()
    if "etched" in p:
        return "etched"
    if "foil" in p:
        return "foil"
    return "nonfoil"


# ── Main ──────────────────────────────────────────────────────────────────────

def run():
    conn = db.get_connection()
    conn.row_factory = db.sqlite3.Row

    rows = conn.execute(
        "SELECT variant_id, name, owner, quantity, mtgjson_id, printing, cardkingdom_buylist_price "
        "FROM watchlist WHERE quantity > 0"
    ).fetchall()
    conn.close()

    ck_data = cardkingdom.get_all_prices()

    cards = []
    for row in rows:
        qty = row["quantity"]
        owner = row["owner"]
        variant_id = row["variant_id"]
        printing = row["printing"]

        sendable = (qty - 1) if owner == "Joel" else qty
        if sendable <= 0:
            continue

        finish = _finish_from_variant(variant_id, printing)
        mtgjson_id = row["mtgjson_id"]
        buylist_usd = None
        if mtgjson_id and ck_data:
            entry = ck_data.get(mtgjson_id)
            if entry:
                buylist_usd = cardkingdom.finish_price(entry, "buylist", finish)
        if buylist_usd is None:
            buylist_usd = row["cardkingdom_buylist_price"]
        if not buylist_usd or buylist_usd <= 0:
            continue

        cards.append({
            "name": row["name"],
            "printing": printing,
            "owner": owner,
            "variant_id": variant_id or "",
            "qty": sendable,
            "buylist_usd": round(buylist_usd, 2),
        })

    cards.sort(key=lambda c: c["buylist_usd"], reverse=True)

    fx = _get_fx_rate()
    total_qty = sum(c["qty"] for c in cards)
    total_weight_kg = round(total_qty * CARD_WEIGHT_G / 1000, 3)
    gross_usd = round(sum(c["qty"] * c["buylist_usd"] for c in cards), 2)
    ship = _shipping_cost_usd(gross_usd) or 0.0
    duty_usd = round(gross_usd * DUTY_RATE, 2)
    haircut_usd = round(gross_usd * GRADING_HAIRCUT, 2)
    net_usd = round(gross_usd - ship - duty_usd - haircut_usd, 2)
    net_sgd = round(net_usd * fx, 2)
    ready = total_weight_kg >= PARCEL_TARGET_KG

    plan = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "parcel_target_kg": PARCEL_TARGET_KG,
        "total_qty": total_qty,
        "total_weight_kg": total_weight_kg,
        "gross_usd": gross_usd,
        "shipping_usd": ship,
        "duty_usd": duty_usd,
        "haircut_usd": haircut_usd,
        "net_usd": net_usd,
        "net_sgd": net_sgd,
        "ready": ready,
        "fx_sgd_per_usd": fx,
        "cards": cards,
    }

    OUT.write_text(json.dumps(plan, ensure_ascii=False))
    logger.info(
        "CK ship plan: %d cards, %.2f kg, US$%.2f gross, SGD %.2f net — ready=%s",
        total_qty, total_weight_kg, gross_usd, net_sgd, ready,
    )

    if not cards:
        return

    # One-time Telegram alert when we hit the weight threshold.
    if ready and db.get_state(DEDUP_KEY) != "sent":
        lines = [f"📦 *CK {PARCEL_TARGET_KG:.0f} kg parcel ready* — {total_qty} cards ({total_weight_kg:.1f} kg) → SGD {net_sgd:.2f} net\n"]
        lines.append(f"Gross: US${gross_usd:.2f}  |  Ship: US${ship:.2f}  |  "
                     f"Duty+haircut: US${(duty_usd + haircut_usd):.2f}\n")
        lines.append("Top cards:")
        for c in cards[:10]:
            lines.append(f"  • {c['name']} ({c['printing']}) ×{c['qty']} @ US${c['buylist_usd']:.2f} [{c['owner']}]")
        if len(cards) > 10:
            lines.append(f"  … and {len(cards) - 10} more")
        lines.append("\nSee the dashboard CK Ship Plan for the full list.")
        telegram_notify.send_message("\n".join(lines))
        db.set_state(DEDUP_KEY, "sent")
        logger.info("CK ship plan Telegram alert sent")
    elif not ready:
        # Reset flag so the alert fires again next time we fill up.
        db.set_state(DEDUP_KEY, None)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
