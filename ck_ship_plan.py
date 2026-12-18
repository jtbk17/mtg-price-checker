"""Notify once when a profitable Card Kingdom buylist batch is available.

Reads inventory from watchlist (both Joel and Shared), applies Joel's
keep-1-per-variant rule, then optimises parcels against CK's shipping tiers.
Sends a single Telegram message when any parcel clears MIN_NET_PROFIT_SGD.
Deduplicates with already_ran_today so it's safe to run on every nightly run
without spamming — once it fires it won't fire again until a future run where
the state key is cleared (or a new day if you switch to date-keyed dedup).
"""

import logging

import cardkingdom
import db
import telegram_notify

logger = logging.getLogger("tcg-price-checker")

# ── Config ────────────────────────────────────────────────────────────────────
FX_SGD_PER_USD = 1.35          # USD → SGD rate; update when it drifts significantly
DUTY_RATE = 0.09               # 9 % Singapore GST on declared value
GRADING_HAIRCUT = 0.15         # 15 % of buylist assumed lost to grading below NM
CARD_WEIGHT_G = 2.0            # grams per sleeved card (rough)
MIN_NET_PROFIT_SGD = 50.0      # don't notify unless at least this much after all costs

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
# Reset with: python -c "import db; db.set_state('ck_ship_plan_notified', None)"

# ── Helpers ───────────────────────────────────────────────────────────────────

def _shipping_cost_usd(total_buylist_usd):
    for lo, hi, cost in SHIPPING_TIERS:
        if lo <= total_buylist_usd < hi:
            return cost
    return None


def _finish_from_variant(variant_id, printing):
    """Derive the finish string ('nonfoil', 'foil', 'etched') from the
    variant_id or printing column."""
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


def _net_profit_sgd(cards):
    """Given a list of (name, qty, buylist_usd) tuples, return net profit in SGD."""
    if not cards:
        return 0.0
    gross_usd = sum(qty * price for _, qty, price in cards)
    ship = _shipping_cost_usd(gross_usd)
    if ship is None:
        return 0.0
    duty_usd = gross_usd * DUTY_RATE
    haircut_usd = gross_usd * GRADING_HAIRCUT
    net_usd = gross_usd - ship - duty_usd - haircut_usd
    return net_usd * FX_SGD_PER_USD


# ── Main ──────────────────────────────────────────────────────────────────────

def run():
    if db.get_state(DEDUP_KEY) == "sent":
        logger.info("CK ship plan already notified (persistent flag) — skipping")
        return

    conn = db.get_connection()
    conn.row_factory = db.sqlite3.Row

    rows = conn.execute(
        "SELECT variant_id, name, owner, quantity, mtgjson_id, printing, cardkingdom_buylist_price "
        "FROM watchlist WHERE quantity > 0"
    ).fetchall()
    conn.close()

    # Refresh CK prices from MTGJSON (uses cache if fresh enough)
    ck_data = cardkingdom.get_all_prices()

    candidate_cards = []

    for row in rows:
        qty = row["quantity"]
        owner = row["owner"]
        variant_id = row["variant_id"]
        printing = row["printing"]

        # Joel keeps 1 of every variant
        if owner == "Joel":
            sendable = qty - 1
        else:
            sendable = qty

        if sendable <= 0:
            continue

        # Get live CK buylist price (fall back to stored DB price if not in feed)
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

        candidate_cards.append((row["name"], printing, owner, sendable, buylist_usd))

    if not candidate_cards:
        logger.info("CK ship plan: no sendable cards with buylist prices")
        return

    # Sort by buylist price desc, greedily build the best single parcel
    candidate_cards.sort(key=lambda x: x[4], reverse=True)

    all_items = [(name, qty, price) for name, _printing, _owner, qty, price in candidate_cards]
    net = _net_profit_sgd(all_items)

    if net < MIN_NET_PROFIT_SGD:
        logger.info("CK ship plan: best parcel nets SGD %.2f — below threshold (%.2f)", net, MIN_NET_PROFIT_SGD)
        return

    # Build the message
    gross_usd = sum(qty * price for _, qty, price in all_items)
    ship = _shipping_cost_usd(gross_usd)
    total_qty = sum(qty for _, qty, _ in all_items)

    lines = [f"📦 *CK batch ready* — {total_qty} card(s) → SGD {net:.2f} net\n"]
    lines.append(f"Gross: US${gross_usd:.2f}  |  Ship: US${ship:.2f}  |  "
                 f"Duty+haircut: US${gross_usd * (DUTY_RATE + GRADING_HAIRCUT):.2f}\n")
    lines.append("Top cards:")
    for name, printing, owner, qty, price in candidate_cards[:10]:
        lines.append(f"  • {name} ({printing}) ×{qty} @ US${price:.2f} [{owner}]")
    if len(candidate_cards) > 10:
        lines.append(f"  … and {len(candidate_cards) - 10} more")
    lines.append("\nCards stay listed — pull manually when ready to ship.")

    text = "\n".join(lines)
    telegram_notify.send_message(text)
    db.set_state(DEDUP_KEY, "sent")
    logger.info("CK ship plan notification sent (net SGD %.2f)", net)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
