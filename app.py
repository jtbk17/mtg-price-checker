import logging
import os
import threading
import uuid

import requests
from flask import Flask, jsonify, render_template, request

import all_cards_lookup
import cardkingdom
import db
import manabox_import
import mtgjson_crosswalk
import release_sync
import scryfall
import tcgmarketplace
from refresh_job import export_alerts, export_snapshot, notify_alerts, refresh_watchlist_prices

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("tcg-price-checker")

app = Flask(__name__)
db.init_db()


def _db_sync(operation):
    """Runs `operation()` (a callable that mutates tcg_prices.db — e.g. a
    watchlist insert or a feedback update) and syncs the result to the
    shared tcg_prices.db release asset (see release_sync.py) — the
    nightly pipeline and the Telegram-feedback webhook both read/write
    the same asset, so this goes through the same compare-and-swap sync
    they do rather than just downloading/uploading blind."""
    return release_sync.sync("tcg_prices.db", operation)


def _is_foil(finish):
    return finish != "Normal"


def _serialize_card(card):
    scryfall_id = card["id"]
    set_code = card.get("set")
    uuid = mtgjson_crosswalk.get_uuid(scryfall_id, set_code)

    finishes = [f for f in card.get("finishes", []) if f in ("nonfoil", "foil", "etched")] or ["nonfoil"]
    labels = {"nonfoil": "Normal", "foil": "Foil", "etched": "Etched Foil"}

    variants = []
    for finish in finishes:
        label = labels[finish]
        ck_prices = cardkingdom.get_prices(uuid, foil=_is_foil(label), etched=finish == "etched") if uuid else None
        variants.append(
            {
                "variantId": f"{scryfall_id}:{finish}",
                "printing": label,
                "cardKingdomPrice": ck_prices["market"] if ck_prices else None,
                "cardKingdomBuylist": ck_prices["buylist"] if ck_prices else None,
                "tcgMarketplacePrice": tcgmarketplace.get_price_for_card(*tcgmarketplace.lookup_args(card, finish)),
                "tcgMarketplaceWtbPrice": tcgmarketplace.get_wtb_price_for_card(
                    *tcgmarketplace.lookup_args(card, finish)
                ),
            }
        )

    return {
        "scryfallId": scryfall_id,
        "mtgjsonId": uuid,
        "name": card.get("name"),
        "set": set_code,
        "setName": card.get("set_name"),
        "collectorNumber": card.get("collector_number"),
        "tcgplayerId": card.get("tcgplayer_id"),
        "imageUrl": scryfall.extract_image(card),
        "variants": variants,
    }


@app.route("/api/lookup/<mtgjson_id>")
def api_lookup(mtgjson_id):
    card = all_cards_lookup.get_by_uuid(mtgjson_id)
    if not card:
        return jsonify({"error": "No price history found for this card yet."}), 404
    return jsonify(card)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/autocomplete")
def api_autocomplete():
    q = request.args.get("q")
    if not q:
        return jsonify([])
    return jsonify(scryfall.autocomplete(q))


@app.route("/api/search")
def api_search():
    q = request.args.get("q")
    if not q:
        return jsonify({"error": "Query parameter 'q' is required."}), 400
    try:
        cards = scryfall.search_cards(q)
        # Warm the crosswalk cache for every set this result touches in
        # parallel before serializing — a broad, heavily-reprinted search
        # can span dozens of sets never seen before, and fetching those
        # sequentially inside _serialize_card (the old behavior) measured
        # at 84s for one such search.
        mtgjson_crosswalk.prefetch_sets(c.get("set") for c in cards)
        # Same reasoning for TheTCGMarketplace, in two passes: resolve
        # every card's id concurrently (warms find_id's cache), then fetch
        # every resolved id's price concurrently too (warms get_price's
        # cache) — both are needed, since id-resolution alone still leaves
        # _serialize_card doing one sequential product/single call per card.
        tcg_lookups = [
            tcgmarketplace.lookup_args(c, finish)
            for c in cards
            for finish in (c.get("finishes") or ["nonfoil"])
        ]
        tcgmarketplace.prefetch_ids(tcg_lookups)
        tcgmarketplace.prefetch_prices(tcg_lookups, include_wtb=True)
        return jsonify([_serialize_card(c) for c in cards])
    except scryfall.ScryfallError as exc:
        return jsonify({"error": str(exc)}), 400


MARKET_DEALS_URL = "https://jtbk17.github.io/mtg-price-checker/deals.json"
MARKET_DEALS_FILE = os.path.join(os.path.dirname(__file__), "docs", "deals.json")


AUCTIONS_URL = "https://jtbk17.github.io/mtg-price-checker/auctions.json"
AUCTIONS_FILE = os.path.join(os.path.dirname(__file__), "docs", "auctions.json")


def _published_json(url, local_path, what):
    """A docs/*.json file as last published by the GitHub jobs, fetched from
    the live dashboard so it's as fresh as what's published, falling back
    to this checkout's copy when offline."""
    try:
        resp = requests.get(url, timeout=10, headers={"Cache-Control": "no-cache"})
        resp.raise_for_status()
        return jsonify(resp.json())
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Couldn't fetch published %s, using local copy: %s", what, exc)
    if not os.path.exists(local_path):
        return jsonify({"error": f"No {what} generated yet."}), 404
    with open(local_path, encoding="utf-8") as f:
        return app.response_class(f.read(), mimetype="application/json")


@app.route("/api/market-deals")
def api_market_deals():
    """Market deals (market_deals.py, nightly / on-demand)."""
    return _published_json(MARKET_DEALS_URL, MARKET_DEALS_FILE, "market deals")


@app.route("/api/my-listings")
def api_my_listings():
    """Our shop's live TheTCGMarketplace listings, fetched fresh (one
    request) — the Sell plan overlays them on each card's stored listing
    key, so a listing shows up as soon as the plan is opened."""
    mine = tcgmarketplace.get_my_listings()
    if mine is None:
        return jsonify({"error": "Couldn't reach TheTCGMarketplace."}), 502
    return jsonify({"user_id": tcgmarketplace.SELLER_USER_ID, "listings": mine})


@app.route("/api/auctions")
def api_auctions():
    """Auction deals (auction_deals.py, every 30 minutes)."""
    return _published_json(AUCTIONS_URL, AUCTIONS_FILE, "auction deals")


@app.route("/api/owners")
def api_owners():
    return jsonify(db.list_owners())


@app.route("/api/conditions")
def api_conditions():
    return jsonify(db.CONDITIONS)


@app.route("/api/watchlist", methods=["GET"])
def api_watchlist_list():
    return jsonify(
        db.list_watchlist(owner=request.args.get("owner") or None, sort=request.args.get("sort"))
    )


@app.route("/api/watchlist", methods=["POST"])
def api_watchlist_add():
    payload = request.get_json(force=True)
    required = ["variantId", "name"]
    missing = [f for f in required if not payload.get(f)]
    if missing:
        return jsonify({"error": f"Missing fields: {', '.join(missing)}"}), 400

    owner = (payload.get("owner") or "").strip() or None
    try:
        quantity = max(1, int(payload.get("quantity") or 1))
    except (TypeError, ValueError):
        quantity = 1
    condition = payload.get("condition") or "Near Mint"
    if condition not in db.CONDITIONS:
        condition = "Near Mint"
    try:
        purchase_price = float(payload["purchasePrice"]) if payload.get("purchasePrice") not in (None, "") else None
    except (TypeError, ValueError):
        purchase_price = None
    card = {
        "variant_id": f"{payload['variantId']}:{db.condition_slug(condition)}",
        "card_id": payload.get("cardId"),
        "game": "Magic: The Gathering",
        "name": payload.get("name"),
        "set_name": payload.get("setName"),
        "set_code": payload.get("set"),
        "collector_number": payload.get("collectorNumber"),
        "condition": condition,
        "printing": payload.get("printing"),
        "tcgplayer_id": payload.get("tcgplayerId"),
        "image_url": payload.get("imageUrl"),
        "price": payload.get("cardKingdomPrice"),
        "mtgjson_id": payload.get("mtgjsonId"),
        "cardkingdom_price": payload.get("cardKingdomPrice"),
        "cardkingdom_buylist_price": payload.get("cardKingdomBuylist"),
        "purchase_price": purchase_price,
        "tcgmarketplace_price": payload.get("tcgMarketplacePrice"),
        "tcgmarketplace_wtb_price": payload.get("tcgMarketplaceWtbPrice"),
        "owner": owner,
        "quantity": quantity,
    }
    item = _db_sync(lambda: db.add_to_watchlist(card))
    return jsonify(item), 201


_import_jobs = {}
_import_jobs_lock = threading.Lock()


def _run_import_job(job_id, rows, owner, confirm_removals):
    def on_progress(phase, done, total):
        with _import_jobs_lock:
            job = _import_jobs.get(job_id)
            if job is not None:
                job.update(phase=phase, done=done, total=total)

    try:
        result = _db_sync(
            lambda: manabox_import.import_rows(
                rows, owner=owner, on_progress=on_progress, confirm_removals=confirm_removals
            )
        )
        with _import_jobs_lock:
            _import_jobs[job_id].update(finished=True, result=result, error=None)
    except requests.RequestException as exc:
        logger.warning("ManaBox import failed due to a network error: %s", exc)
        with _import_jobs_lock:
            _import_jobs[job_id].update(
                finished=True,
                result=None,
                error="Scryfall was unreachable during import — try again in a moment.",
            )
    except Exception as exc:  # a failure here must still reach the poller, not vanish in a background thread
        logger.exception("ManaBox import job failed")
        with _import_jobs_lock:
            _import_jobs[job_id].update(finished=True, result=None, error=str(exc))


@app.route("/api/watchlist/import", methods=["POST"])
def api_watchlist_import():
    file = request.files.get("file")
    if not file:
        return jsonify({"error": "No file uploaded"}), 400
    owner = (request.form.get("owner") or "").strip() or None
    confirm_removals = (request.form.get("confirmRemovals") or "").lower() == "true"
    try:
        rows = manabox_import.parse_csv(file.read())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except UnicodeDecodeError:
        return jsonify({"error": "Could not read file as text — is this a CSV file?"}), 400

    job_id = str(uuid.uuid4())
    with _import_jobs_lock:
        # Large imports are rare on this app, but prune finished jobs on
        # every new start anyway so a long-running server doesn't slowly
        # accumulate stale entries.
        for stale_id in [j for j, v in _import_jobs.items() if v.get("finished")]:
            del _import_jobs[stale_id]
        _import_jobs[job_id] = {
            "phase": "Starting…",
            "done": 0,
            "total": len(rows),
            "finished": False,
            "result": None,
            "error": None,
        }
    threading.Thread(target=_run_import_job, args=(job_id, rows, owner, confirm_removals), daemon=True).start()
    return jsonify({"jobId": job_id}), 202


@app.route("/api/watchlist/import/<job_id>/status")
def api_watchlist_import_status(job_id):
    with _import_jobs_lock:
        job = _import_jobs.get(job_id)
    if not job:
        return jsonify({"error": "Unknown import job"}), 404
    return jsonify(job)


@app.route("/api/watchlist/<int:watchlist_id>/add-copies", methods=["POST"])
def api_watchlist_add_copies(watchlist_id):
    item = db.get_watchlist_item(watchlist_id)
    if not item:
        return jsonify({"error": "Not found"}), 404

    payload = request.get_json(force=True)
    try:
        quantity = int(payload.get("quantity") or 0)
    except (TypeError, ValueError):
        quantity = 0
    if quantity <= 0:
        return jsonify({"error": "Quantity must be a positive number."}), 400
    try:
        purchase_price = float(payload["purchasePrice"]) if payload.get("purchasePrice") not in (None, "") else None
    except (TypeError, ValueError):
        purchase_price = None

    updated = _db_sync(lambda: db.add_copies(watchlist_id, quantity, purchase_price))
    return jsonify(updated), 200


@app.route("/api/watchlist/<int:watchlist_id>", methods=["DELETE"])
def api_watchlist_remove(watchlist_id):
    item = db.get_watchlist_item(watchlist_id)
    if item:
        _db_sync(lambda: db.remove_from_watchlist(watchlist_id))
    else:
        db.remove_from_watchlist(watchlist_id)
    return "", 204


@app.route("/api/watchlist/<int:watchlist_id>/history")
def api_watchlist_history(watchlist_id):
    item = db.get_watchlist_item(watchlist_id)
    if not item:
        return jsonify({"error": "Not found"}), 404
    kind = "buylist" if request.args.get("kind") == "buylist" else "market"
    history = db.get_history(item["variant_id"], kind=kind)

    # Merged in at read time rather than backfilled into tcg_prices.db:
    # that file is committed straight to git on every track/untrack/import,
    # and duplicating the all-cards database's ~92-day history into it for
    # every tracked card was measured at 15MB -> 144MB for a 9,478-card
    # collection — comfortably over GitHub's 100MB per-file push limit,
    # which would have broken syncing entirely. No such backfill exists
    # for buylist (the all-cards database only tracks retail/market).
    if kind == "market" and item.get("mtgjson_id"):
        backfill = all_cards_lookup.get_by_uuid(item["mtgjson_id"])
        if backfill:
            seen_dates = {h["recorded_at"][:10] for h in history}
            older_points = [
                {"price": p["price"], "recorded_at": p["date"]}
                for p in backfill["history"]
                if p["date"] not in seen_dates
            ]
            history = sorted(older_points + history, key=lambda h: h["recorded_at"])

    return jsonify(history)


@app.route("/api/market-deal-orders", methods=["GET"])
def api_market_deal_orders_list():
    include_sold = request.args.get("include_sold") == "true"
    return jsonify(db.list_market_deal_purchases(include_sold=include_sold))


@app.route("/api/market-deal-orders", methods=["POST"])
def api_market_deal_orders_create():
    payload = request.get_json(force=True)
    if not payload.get("name"):
        return jsonify({"error": "Missing field: name"}), 400
    try:
        quantity = max(1, int(payload.get("quantity") or 1))
    except (TypeError, ValueError):
        quantity = 1
    try:
        purchase_price = float(payload["purchase_price"]) if payload.get("purchase_price") not in (None, "") else None
    except (TypeError, ValueError):
        purchase_price = None
    try:
        gog_cash = float(payload["gog_cash"]) if payload.get("gog_cash") not in (None, "") else None
    except (TypeError, ValueError):
        gog_cash = None
    data = {
        "name": payload["name"],
        "set_name": payload.get("set_name"),
        "set_code": payload.get("set_code"),
        "collector_number": payload.get("collector_number"),
        "finish": payload.get("finish"),
        "lang": payload.get("lang"),
        "image_url": payload.get("image_url"),
        "purchase_price": purchase_price,
        "quantity": quantity,
        "gog_cash": gog_cash,
    }
    item = _db_sync(lambda: db.add_market_deal_purchase(data))
    return jsonify(item), 201


@app.route("/api/market-deal-orders/<int:purchase_id>/picked-up", methods=["POST"])
def api_market_deal_orders_picked_up(purchase_id):
    item = db.get_market_deal_purchase(purchase_id)
    if not item:
        return jsonify({"error": "Not found"}), 404
    if item["status"] != "purchased":
        return jsonify({"error": f"Order is {item['status']}, not purchased"}), 400
    updated = _db_sync(lambda: db.update_market_deal_purchase_status(purchase_id, "picked_up"))
    return jsonify(updated)


@app.route("/api/market-deal-orders/<int:purchase_id>/sold", methods=["POST"])
def api_market_deal_orders_sold(purchase_id):
    item = db.get_market_deal_purchase(purchase_id)
    if not item:
        return jsonify({"error": "Not found"}), 404
    if item["status"] != "picked_up":
        return jsonify({"error": f"Order is {item['status']}, not picked_up"}), 400
    payload = request.get_json(force=True) or {}
    try:
        refused = max(0, int(payload.get("refused_quantity") or 0))
    except (TypeError, ValueError):
        refused = 0
    refused = min(refused, item["quantity"])
    updated = _db_sync(lambda: db.mark_market_deal_sold(purchase_id, refused_quantity=refused))
    return jsonify(updated)


@app.route("/api/market-deal-orders/<int:purchase_id>/finish", methods=["POST"])
def api_market_deal_orders_finish(purchase_id):
    item = db.get_market_deal_purchase(purchase_id)
    if not item:
        return jsonify({"error": "Not found"}), 404
    payload = request.get_json(force=True, silent=True) or {}
    finish = payload.get("finish")
    if finish not in ("nonfoil", "foil", "etched"):
        return jsonify({"error": "finish must be 'nonfoil', 'foil', or 'etched'"}), 400
    updated = _db_sync(lambda: db.update_market_deal_purchase_finish(purchase_id, finish))
    return jsonify(updated)


@app.route("/api/market-deal-orders/<int:purchase_id>/intent", methods=["POST"])
def api_market_deal_orders_intent(purchase_id):
    item = db.get_market_deal_purchase(purchase_id)
    if not item:
        return jsonify({"error": "Not found"}), 404
    payload = request.get_json(force=True, silent=True) or {}
    intent = payload.get("intent")  # 'sell_gog', 'hold', or None to clear
    if intent not in ("sell_gog", "hold", None):
        return jsonify({"error": "intent must be 'sell_gog', 'hold', or null"}), 400
    updated = _db_sync(lambda: db.update_market_deal_purchase_intent(purchase_id, intent))
    return jsonify(updated)


@app.route("/api/market-deal-orders/<int:purchase_id>", methods=["DELETE"])
def api_market_deal_orders_delete(purchase_id):
    item = db.get_market_deal_purchase(purchase_id)
    if item:
        _db_sync(lambda: db.delete_market_deal_purchase(purchase_id))
    return "", 204


@app.route("/api/lot-purchases", methods=["GET"])
def api_lot_purchases_list():
    return jsonify(db.list_lot_purchases())


@app.route("/api/lot-purchases", methods=["POST"])
def api_lot_purchases_create():
    payload = request.get_json(force=True, silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400
    description = (payload.get("description") or "").strip()
    if not description:
        return jsonify({"error": "Missing field: description"}), 400
    if not (payload.get("purchase_date") or "").strip():
        return jsonify({"error": "Missing field: purchase_date"}), 400
    try:
        total_cost = float(payload["total_cost"])
        if total_cost < 0:
            raise ValueError("negative")
    except (TypeError, ValueError, KeyError):
        return jsonify({"error": "total_cost must be a non-negative number"}), 400
    data = {
        "purchase_date": payload["purchase_date"].strip(),
        "description": description,
        "total_cost": total_cost,
        "notes": payload.get("notes") or None,
    }
    item = _db_sync(lambda: db.add_lot_purchase(data))
    return jsonify(item), 201


@app.route("/api/lot-purchases/<int:lot_id>", methods=["DELETE"])
def api_lot_purchases_delete(lot_id):
    existing = db.get_lot_purchase(lot_id)
    if not existing:
        return "", 204
    _db_sync(lambda: db.delete_lot_purchase(lot_id))
    return "", 204


@app.route("/api/recommendations")
def api_recommendations():
    limit = min(int(request.args.get("limit", 50)), 200)
    return jsonify(db.list_recent_recommendations(limit))


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    alerts = refresh_watchlist_prices()
    export_snapshot()
    export_alerts(alerts)
    notify_alerts(alerts)
    return jsonify(db.list_watchlist())


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    # threaded=True is required, not just nice-to-have: ManaBox import now
    # runs in a background thread while the browser polls a status
    # endpoint, and Werkzeug's dev server is single-threaded by default —
    # without this, the status poll would just queue behind the import
    # instead of getting a live answer.
    app.run(host="127.0.0.1", port=port, debug=True, use_reloader=False, threaded=True)
