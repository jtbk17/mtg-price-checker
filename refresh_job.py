"""Nightly price refresh, runnable standalone (e.g. from GitHub Actions)
without needing the Flask app or any background scheduler running.

Also exports static docs/watchlist.json and docs/alerts.json snapshots for
the read-only dashboard served by GitHub Pages, and sends a Telegram
notification for any triggered alerts (see telegram_notify.py — a no-op
if Telegram isn't configured).
"""

import json
import logging
from pathlib import Path

import requests

import cardkingdom
import db
import mtgjson_crosswalk
import scryfall
import tcgmarketplace
import telegram_notify
from list_on_tcgmp import get_fx_rate

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("tcg-price-checker")

DOCS_DIR = Path(__file__).parent / "docs"
SNAPSHOT_FILE = DOCS_DIR / "watchlist.json"
ALERTS_FILE = DOCS_DIR / "alerts.json"

ALERT_PCT_THRESHOLD = 10.0
ALERT_ABS_THRESHOLD = 2.0


def _is_foil(finish):
    return finish != "Normal"


def refresh_tcgmarketplace_prices(items):
    """Re-price every given watchlist row's TheTCGMarketplace price.
    Independent of Card Kingdom: TheTCGMarketplace is matched by printing,
    not mtgjson_id, so it applies even to cards Card Kingdom doesn't carry.
    Also run on its own by refresh_marketplace.py."""
    # TheTCGMarketplace has no bulk price file to cache from like MTGJSON —
    # every card needs a live call. Resolving ids then fetching prices
    # concurrently (same two-pass pattern as /api/search) turns what would
    # be one blocking round trip per card, sequentially, into however long
    # the slowest one takes.
    #
    # Watchlist rows don't store the set code/collector number needed to
    # pin TheTCGMarketplace's exact printing (see tcgmarketplace.py), so
    # look them up from Scryfall in bulk first (~75 cards per request).
    try:
        scryfall_cards = scryfall.get_cards_by_ids(item.get("card_id") for item in items)
    except requests.RequestException as exc:
        logger.warning("Scryfall lookup failed, skipping TheTCGMarketplace prices this run: %s", exc)
        scryfall_cards = {}

    for item in items:
        card = scryfall_cards.get(item.get("card_id"))
        if not card:
            continue
        fresh_url = scryfall.extract_image(card)
        if fresh_url and fresh_url != item.get("image_url"):
            db.update_image_url(item["variant_id"], fresh_url)

    def _tcg_lookup(item):
        card = scryfall_cards.get(item.get("card_id"))
        if not card:
            return None
        finish = item["variant_id"].split(":")[1] if item["variant_id"].count(":") >= 2 else None
        return tcgmarketplace.lookup_args(
            card, finish, name=item["name"], set_name=item["set_name"], condition=item.get("condition")
        )

    tcg_lookups = {item["variant_id"]: _tcg_lookup(item) for item in items}
    tcgmarketplace.prefetch_ids(lookup for lookup in tcg_lookups.values() if lookup)
    tcgmarketplace.prefetch_prices((lookup for lookup in tcg_lookups.values() if lookup), include_wtb=True, strict=True)
    my_listings = tcgmarketplace.get_my_listings()

    for item in items:
        tcg_lookup = tcg_lookups[item["variant_id"]]
        if tcg_lookup and my_listings is not None:
            # Which of our own shop's listings (if any) is this card.
            product_id = tcgmarketplace.find_id(*tcg_lookup[:5])
            _, _, _, _, finish, lang, condition = tcg_lookup
            mine = tcgmarketplace.my_listing_for(my_listings, product_id, finish, lang, condition)
            db.update_tcgmarketplace_listing(
                item["variant_id"],
                str(product_id) if product_id is not None else None,
                mine["quantity"] if mine else None,
                mine["price"] if mine else None,
                tcgmarketplace.card_listing_key(product_id, finish, lang, condition),
            )
        if tcg_lookup:
            # Written even when None: an exact-printing miss means any
            # stored price came from the wrong printing and must go.
            db.update_tcgmarketplace_price(item["variant_id"], tcgmarketplace.get_price_for_card(*tcg_lookup))
            db.update_tcgmarketplace_wtb_price(
                item["variant_id"], tcgmarketplace.get_wtb_price_for_card(*tcg_lookup)
            )


def refresh_watchlist_prices():
    """Refresh every tracked card's Card Kingdom price, and return a list
    of cards whose market price rose by at least ALERT_ABS_THRESHOLD *and*
    at least ALERT_PCT_THRESHOLD since the last recorded price (increases
    only). Requiring both (not either) is what suppresses the noise the
    old "either" logic let through: in one real run, the median alert was
    a $0.30 move that only cleared the percent side — a cheap card can
    still alert here (e.g. $5 -> $7.50 clears both), it just can't ride in
    on a trivial dollar amount the way it could when either threshold
    alone was enough."""
    items = db.list_watchlist()
    logger.info("Refreshing prices for %d watched card(s)", len(items))

    try:
        refresh_tcgmarketplace_prices(items)
    except tcgmarketplace.TcgmpDown as exc:
        # Nothing was saved, so the last good prices stay. Card Kingdom's
        # don't depend on it.
        logger.warning("Keeping the last TheTCGMarketplace prices: %s", exc)

    alerts = []
    for item in items:
        if not item.get("mtgjson_id"):
            continue

        mtgjson_id = item["mtgjson_id"]
        # Some split/adventure/double-faced cards have Card Kingdom's price
        # attached to a different MTGJSON uuid than the one this card was
        # originally crosswalked to (see mtgjson_crosswalk.py's module
        # docstring) — and which uuid that is can drift from one day's
        # price feed to the next. Re-check (cache-only: no network call
        # for a card already crosswalked, since set_code is omitted) and
        # self-heal the stored id if it's drifted.
        if item.get("card_id"):
            candidates = mtgjson_crosswalk.get_uuid_candidates(item["card_id"], set_code=None)
            if len(candidates) > 1:
                preferred = mtgjson_crosswalk.get_uuid(item["card_id"], set_code=None)
                if preferred and preferred != mtgjson_id:
                    db.update_mtgjson_id(item["variant_id"], preferred)
                    mtgjson_id = preferred

        printing = item.get("printing")
        ck_prices = cardkingdom.get_prices(mtgjson_id, foil=_is_foil(printing), etched=printing == "Etched Foil")
        if not ck_prices:
            continue

        new_price = ck_prices["market"]
        previous_price = item.get("latest_price")
        if new_price is not None:
            if previous_price:
                diff = new_price - previous_price
                pct = diff / previous_price * 100
                if diff >= ALERT_ABS_THRESHOLD and pct >= ALERT_PCT_THRESHOLD:
                    alerts.append(
                        {
                            "name": item["name"],
                            "set_name": item["set_name"],
                            "printing": item["printing"],
                            "owner": item.get("owner"),
                            "price_before": previous_price,
                            "price_now": new_price,
                            "pct_change": round(pct, 1),
                        }
                    )
            db.record_price(item["variant_id"], new_price, kind="market")
        if ck_prices["buylist"] is not None:
            db.record_price(item["variant_id"], ck_prices["buylist"], kind="buylist")
        db.update_cardkingdom_price(item["variant_id"], new_price, ck_prices["buylist"])

    return alerts


# Only what docs/index.html actually shows. Writing every column plus
# each card's full price history (pretty-printed) made this file ~66MB
# for a ~9,500-card watchlist — far too much for the dashboard to load
# on a phone, and re-committed to git every night.
SNAPSHOT_FIELDS = (
    "variant_id",  # unique key for each printing/condition; used by list-card and keep-card workflows
    "card_id",  # Scryfall ID: how the dashboard's WTB orders find the card's sheet rows
    "name",
    "set_name",
    "set_code",
    "collector_number",
    "printing",
    "condition",
    "owner",
    "quantity",
    "image_url",
    "latest_price",
    "previous_price",
    "cardkingdom_buylist_price",
    "tcgmarketplace_price",
    "tcgmarketplace_wtb_price",
    "tcgmarketplace_listed_qty",
    "tcgmarketplace_listed_price",
    "tcgmarketplace_listing_key",
    "purchase_price",
    "created_at",
)
SPARKLINE_POINTS = 30


def export_snapshot():
    from datetime import datetime, timezone

    items = []
    for item in db.list_watchlist():
        entry = {field: item.get(field) for field in SNAPSHOT_FIELDS}
        # Plain price lists (oldest first) — the dashboard's sparklines
        # don't use the dates.
        for key, kind in (("history", "market"), ("buylist_history", "buylist")):
            history = db.get_history(item["variant_id"], kind=kind)[-SPARKLINE_POINTS:]
            entry[key] = [point["price"] for point in history]
        items.append(entry)

    DOCS_DIR.mkdir(exist_ok=True)
    SNAPSHOT_FILE.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "fx_sgd_per_usd": get_fx_rate(),
                "items": items,
            },
            separators=(",", ":"),
        )
    )
    logger.info("Wrote snapshot for %d card(s) to %s", len(items), SNAPSHOT_FILE)


def export_alerts(alerts):
    from datetime import datetime, timezone

    DOCS_DIR.mkdir(exist_ok=True)
    ALERTS_FILE.write_text(
        json.dumps(
            {"generated_at": datetime.now(timezone.utc).isoformat(), "alerts": alerts},
            indent=2,
        )
    )
    logger.info("Wrote %d alert(s) to %s", len(alerts), ALERTS_FILE)


TELEGRAM_MESSAGE_LIMIT = 4096


def _alert_line(a):
    owner_tag = f" ({a['owner']})" if a.get("owner") else ""
    return (
        f"{a['name']} [{a['set_name']}, {a['printing']}]{owner_tag}: "
        f"${a['price_before']:.2f} → ${a['price_now']:.2f} (+{a['pct_change']}%)"
    )


def _chunk_lines(lines, limit):
    """Group lines into as few messages as possible, each under `limit`
    characters — a single alert line is never anywhere close to Telegram's
    per-message cap on its own, so there's no need to split a line
    itself."""
    chunks = []
    current, current_len = [], 0
    for line in lines:
        extra = len(line) + (1 if current else 0)  # +1 for the joining newline
        if current and current_len + extra > limit:
            chunks.append(current)
            current, current_len, extra = [], 0, len(line)
        current.append(line)
        current_len += extra
    if current:
        chunks.append(current)
    return chunks


def notify_alerts(alerts):
    """Sends one or more Telegram messages listing every triggered
    watchlist alert, splitting across messages when there are enough that
    one would exceed Telegram's 4096-character-per-message limit —
    previously every alert was crammed into a single sendMessage call, so
    a big batch (163 alerts, once observed) failed outright and silently
    dropped every alert in it, not just the ones past the limit."""
    if not alerts:
        return
    lines = [_alert_line(a) for a in alerts]
    header = "<b>MTG price alerts</b>"
    chunks = _chunk_lines(lines, TELEGRAM_MESSAGE_LIMIT - len(header) - 20)  # headroom for the "(n/N)" suffix
    total = len(chunks)
    for i, chunk_lines in enumerate(chunks, start=1):
        title = header if total == 1 else f"{header} ({i}/{total})"
        telegram_notify.send_message(title + "\n" + "\n".join(chunk_lines))


if __name__ == "__main__":
    db.init_db()
    alerts = refresh_watchlist_prices()
    export_snapshot()
    export_alerts(alerts)
    # Guarded here (the CI entrypoint) rather than inside notify_alerts()
    # itself, so a CI retry-replay after a git conflict can't double-send —
    # but app.py's manual "Refresh prices" button still notifies every time,
    # since a user-triggered refresh finding a real threshold crossing
    # should always alert regardless of how many times they've clicked it.
    if not db.already_ran_today("watchlist_alerts_sent"):
        notify_alerts(alerts)
        db.mark_ran_today("watchlist_alerts_sent")
