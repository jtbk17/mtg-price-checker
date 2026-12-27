"""Live prices from TheTCGMarketplace (thetcgmarketplace.com) — a
Singapore-based TCG marketplace. It publishes no API docs, but its own
web app calls a public REST API at thetcgmarketplace.com:3501 that
needs no authentication for browsing/pricing (confirmed by inspecting
that app's network calls: robots.txt is fully open, and there's no
bot-detection wall).

Pricing a card costs two calls: their search endpoint (POST
/product/filter, by name) returns candidate products to match against,
then that product's listings give its actual price.
Search results carry no set code or collector number fields, but each
one's image filename is Scryfall-style "<set>_<collector number> <name>"
(e.g. "sta_90 Demonic Tutor.webp") — and that's what tells apart
printings sharing a set name. Matching by set name alone used to grab
whichever printing came first: e.g. the $55 English Mystical Archive
Demonic Tutor (sta_27) for a ~$350 Japanese one (sta_90). Etched foils
are listed as their own separate products, so those are told apart by
finish too. Regular foil and nonfoil copies share one product, though,
as do every language's copies — so the price is worked out from the
product's individual listings (POST /product/listed_item_filter), keeping
only those in the card's own finish and language. Otherwise e.g. an
English foil Year of the Dragon Dragon Tempest got the $18 price of a
Simplified Chinese copy, when the cheapest English one was $43. Listings
in a worse condition than the card's are left out too.
The id itself never changes once found, so it's cached to disk
permanently; a short negative-cache TTL covers a card that isn't listed
*yet* without hammering the search endpoint for it every single day.
Listings are live marketplace data that can change throughout the
day, so they're cached only briefly (in memory, not on disk).
"""

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import unquote

import requests

logger = logging.getLogger("tcg-price-checker")

BASE_URL = "https://thetcgmarketplace.com:3501"
# Our own seller account (shop GUDDEALS): its listings are left out of
# "cheapest copy" prices — so the Sell plan never says to undercut
# ourselves — and are read back into the watchlist (get_my_listings()).
# TheTCGMarketplace has no public lookup by shop name; this id came from
# the shop's listings (user_id on a listing row).
SELLER_USER_ID = int(os.environ.get("TCGMP_USER_ID", "250"))
MTG_CATEGORY_ID = "3"
HEADERS = {"User-Agent": "tcg-price-checker/1.0 (local personal project)"}

ID_CACHE_FILE = Path(__file__).parent / "tcgmarketplace_id_cache.json"
NEGATIVE_CACHE_TTL_SECONDS = 7 * 24 * 3600  # re-check an unlisted card weekly, not every run
PRICE_CACHE_TTL_SECONDS = 4 * 3600

_id_cache = None
_id_cache_lock = threading.Lock()
_price_cache = {}
_price_cache_lock = threading.Lock()

_session = requests.Session()
_session.headers.update(HEADERS)
_session.mount("https://", requests.adapters.HTTPAdapter(pool_connections=25, pool_maxsize=25))


def _load_id_cache():
    global _id_cache
    with _id_cache_lock:
        if _id_cache is None:
            _id_cache = json.loads(ID_CACHE_FILE.read_text()) if ID_CACHE_FILE.exists() else {}
        return _id_cache


def _save_id_cache():
    ID_CACHE_FILE.write_text(json.dumps(_id_cache))


def _cache_key(card_name, set_name, set_code=None, collector_number=None, etched=False):
    key = f"{card_name}\x1f{set_name}"
    if set_code and collector_number:
        key += f"\x1f{set_code.lower()}_{collector_number}" + ("\x1fetched" if etched else "")
    return key


def _normalize(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


SEARCH_PAGE_SIZE = 100  # the most the endpoint returns per page
SEARCH_MAX_PAGES = 10


def _search(card_name):
    # Heavily-reprinted staples (e.g. Sol Ring: ~130 products) don't fit
    # in one page, and the printing we want can be on any of them.
    results = []
    for page in range(1, SEARCH_MAX_PAGES + 1):
        resp = _session.post(
            f"{BASE_URL}/product/filter",
            json={"category_id": MTG_CATEGORY_ID, "name": card_name, "page": page, "item": SEARCH_PAGE_SIZE},
            timeout=15,
        )
        resp.raise_for_status()
        batch = resp.json().get("data", {}).get("data", [])
        results.extend(batch)
        if len(batch) < SEARCH_PAGE_SIZE:
            break
    return results


def _printing_number(result):
    """The collector number "90" from an image URL ending
    ".../sta_90%20Demonic%20Tutor.webp", or None if the result has no
    image named that way. Only the number is used: the set prefix doesn't
    always match Scryfall's set code (The List is "plist" here, "plst" on
    Scryfall), so the set is checked via _set_code() instead."""
    filename = unquote((result.get("image") or "").rsplit("/", 1)[-1])
    # Some images have no card name after the printing ("mh1_40.webp"),
    # so drop the extension before taking the first word.
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    key = stem.split(" ", 1)[0]
    return key.split("_", 1)[1].lower() if "_" in key else None


def _set_code(result):
    """"HOC" from a product name like " [HOC] The One Ring (V2 - ...)"."""
    match = re.match(r"\s*\[([^\]]+)\]", result.get("name") or "")
    return match.group(1).lower() if match else None


def _is_etched(result):
    return "etched" in (result.get("crd_foil_type") or "").lower()


def _fetch_printing_number(product_id):
    """The collector number from product/single's card_id ("hoc_84") —
    the fallback for newer products whose image is named by an internal
    id (e.g. "aeee2b19-....webp") rather than the printing. Matters for
    e.g. The Hobbit Commander, whose surge foil One Ring (#84, ~$790) is
    its own printing next to the regular one (#44, ~$200)."""
    try:
        resp = _session.get(f"{BASE_URL}/product/single/{product_id}", timeout=15)
        resp.raise_for_status()
        data = resp.json().get("data", {}).get("data")
    except requests.RequestException as exc:
        logger.warning("TheTCGMarketplace product fetch failed for id %s: %s", product_id, exc)
        return None
    card_id = (data[0].get("card_id") if data else None) or ""
    return card_id.split("_", 1)[1].lower() if "_" in card_id else None


def _pick_match(results, set_name, set_code=None, collector_number=None, etched=False):
    # Set names don't always agree with Scryfall's (e.g. Scryfall's "The
    # Hobbit Eternal" is "The Hobbit Commander" here), so a product's
    # bracketed set code counts as a match too.
    target_set = _normalize(set_name)
    same_set = [
        r for r in results
        if _normalize(r.get("setname")) == target_set or (set_code and _set_code(r) == set_code.lower())
    ]
    if set_code and collector_number:
        target_number = str(collector_number).lower()
        numbers = [_printing_number(r) for r in same_set]
        if target_number not in numbers and None in numbers:
            numbers = [n or _fetch_printing_number(r["id"]) for r, n in zip(same_set, numbers)]
        exact = [r for r, n in zip(same_set, numbers) if n == target_number]
        if not exact:
            # A product whose number is known and different is another version,
            # even when it's the only one listed. Only a lone product with no
            # number at all can still be this card.
            if len(same_set) != 1 or numbers[0] is not None:
                return None
            exact = same_set
        same_set = exact
    same_finish = [r for r in same_set if _is_etched(r) == etched]
    return (same_finish or [None])[0]


def lookup_args(card, finish=None, name=None, set_name=None, condition=None):
    """find_id()/get_price_for_card() arguments for a Scryfall card
    object, pinned to its exact printing, finish, language and condition.
    `finish` ("nonfoil", "foil", "etched") defaults to the card's only
    finish if it has just one, else nonfoil; `condition` (one of
    db.CONDITIONS) defaults to Near Mint."""
    if finish is None:
        finishes = card.get("finishes") or []
        finish = finishes[0] if len(finishes) == 1 else "nonfoil"
    return (
        name or card.get("name"),
        set_name or card.get("set_name"),
        card.get("set"),
        card.get("collector_number"),
        finish,
        card.get("lang"),
        condition or "Near Mint",
    )


def find_id(card_name, set_name, set_code=None, collector_number=None, finish=None, lang=None, condition=None):
    """Find TheTCGMarketplace's internal product id for this exact
    printing, or None if not found/not carried there. Pass set_code +
    collector_number whenever known; without them it can only match by
    set name, which is ambiguous for sets with several printings of the
    same card (see module docstring). `lang` and `condition` don't
    affect the match (every language and condition shares one product) —
    they're accepted only so a lookup_args() tuple can be passed straight
    through. Cached to disk —
    positive matches permanently, negative ones for NEGATIVE_CACHE_TTL_
    SECONDS — so repeated lookups (nightly refresh, re-imports) don't
    re-search every time."""
    etched = finish == "etched"
    cache = _load_id_cache()
    key = _cache_key(card_name, set_name, set_code, collector_number, etched)

    with _id_cache_lock:
        entry = cache.get(key)
    if entry is not None:
        found_id, cached_at = entry
        if found_id is not None:
            return found_id
        if time.time() - cached_at < NEGATIVE_CACHE_TTL_SECONDS:
            return None

    try:
        results = _search(card_name)
    except requests.RequestException as exc:
        logger.warning("TheTCGMarketplace search failed for %r: %s", card_name, exc)
        return None

    match = _pick_match(results, set_name, set_code, collector_number, etched)
    found_id = match["id"] if match else None

    with _id_cache_lock:
        cache[key] = [found_id, time.time()]
        _save_id_cache()
    return found_id


class TcgmpDown(RuntimeError):
    """Too many price lookups failed for the rest to be worth anything."""


def prefetch_ids(lookups, max_workers=10, on_progress=None):
    """Resolve many find_id() argument tuples — (card_name, set_name,
    set_code, collector_number, finish, lang, condition), trailing ones optional — to
    internal ids concurrently, warming the id cache before a batch of
    get_price_for_card() calls. on_progress(phase, done, total), if given, is called
    as each pair finishes (order not guaranteed — these run concurrently)."""
    pairs = list(dict.fromkeys(tuple(lookup) for lookup in lookups))
    total = len(pairs)
    if not total:
        return
    completed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(find_id, *lookup) for lookup in pairs]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                logger.warning("Unexpected error resolving a TheTCGMarketplace id: %s", exc)
            completed += 1
            if on_progress:
                on_progress("Looking up TheTCGMarketplace prices", completed, total)


# Sell listings, and want-to-buy (WTB) offers — same request and row
# shape, different endpoint.
MAX_FAILED_LOOKUPS = 20
LISTING_ENDPOINTS = {"sell": "product/listed_item_filter", "buy": "buy/listed_item_filter"}


def _get_listings(product_id, kind="sell"):
    """Every active sell listing (or, with kind="buy", want-to-buy offer)
    for this product id — foil and nonfoil, all languages — or None if
    they couldn't be fetched. Cached briefly in memory only (not on disk):
    unlike the id, these actually change."""
    cache_key = product_id if kind == "sell" else (kind, product_id)
    with _price_cache_lock:
        cached = _price_cache.get(cache_key)
    if cached and (time.time() - cached["fetched_at"] < PRICE_CACHE_TTL_SECONDS):
        return cached["listings"]

    try:
        # foil "0" returns every listing; "1" would return foil ones only.
        resp = _session.post(
            f"{BASE_URL}/{LISTING_ENDPOINTS[kind]}",
            json={"product_id": str(product_id), "foil": "0"},
            timeout=15,
        )
        resp.raise_for_status()
        listings = resp.json().get("data", {}).get("data") or []
    except requests.RequestException as exc:
        logger.warning("TheTCGMarketplace %s listings fetch failed for id %s: %s", kind, product_id, exc)
        return cached["listings"] if cached else None

    with _price_cache_lock:
        _price_cache[cache_key] = {"listings": listings, "fetched_at": time.time()}
    return listings


def _is_foil_listing(listing):
    # "0"/"1" for most listings, but some surge foils say "Surge Foil".
    return str(listing.get("crd_foil") or "0") != "0"


# TheTCGMarketplace's condition grades, best first, and the app's names
# for the same grades (db.CONDITIONS — "Lightly Played" is their "SP").
CONDITION_RANKS = {"NM": 0, "SP": 1, "MP": 2, "HP": 3, "DMG": 4}
APP_CONDITION_RANKS = {
    "Near Mint": 0,
    "Lightly Played": 1,
    "Moderately Played": 2,
    "Heavily Played": 3,
    "Damaged": 4,
}
# What a played copy is worth next to a near mint one. The owner's call; the
# sell plan in docs/index.html has the same numbers.
CONDITION_SHARE = {"NM": 1.0, "SP": 0.85, "MP": 0.70, "HP": 0.50, "DMG": 0.30}


def get_price(product_id, foil=False, lang=None, condition=None):
    """Lowest live listing price for this product id among copies in the
    given finish (foil or not), language (a Scryfall language code like
    "en" or "ja"; any language if None) and condition or better (one of
    db.CONDITIONS; any condition if None). None if nothing matching is
    listed right now — deliberately not falling back to recent sale
    prices, which mix every language, finish and condition together.
    A better copy counts for what it would ask in this condition: nobody buys a
    played copy for a cent less than a near mint one."""
    code = condition_code(condition) if condition else None
    prices = []
    for price, _, grade in _matching(product_id, foil, lang, condition):
        if code and grade in CONDITION_SHARE and grade != code:
            price = round(price * CONDITION_SHARE[code] / CONDITION_SHARE[grade], 2)
        prices.append(price)
    return min(prices) if prices else None


def matching_listings(product_id, foil=False, lang=None, condition=None):
    """[(price, quantity)] for this product id's live listings in the given
    finish, language and condition or better."""
    return [(price, quantity) for price, quantity, _ in _matching(product_id, foil, lang, condition)]


def _matching(product_id, foil, lang, condition):
    """matching_listings(), with each listing's grade code."""
    if product_id is None:
        return []
    worst_rank = APP_CONDITION_RANKS.get(condition) if condition else None
    matches = []
    for listing in _get_listings(product_id) or []:
        if listing.get("suspended") or _is_foil_listing(listing) != bool(foil):
            continue
        if listing.get("user_id") == SELLER_USER_ID:
            continue  # our own listing
        if lang and (listing.get("crd_language") or "").lower() != lang.lower():
            continue
        if worst_rank is not None:
            # An unrecognised grade is treated as worst, never as NM.
            rank = CONDITION_RANKS.get((listing.get("crd_condition") or "").upper(), len(CONDITION_RANKS))
            if rank > worst_rank:
                continue
        try:
            price = float(listing["price"])
        except (KeyError, TypeError, ValueError):
            continue
        try:
            quantity = max(int(listing.get("quantity") or 1), 1)
        except (TypeError, ValueError):
            quantity = 1
        matches.append((price, quantity, (listing.get("crd_condition") or "").upper()))
    return matches


def listing_key(product_id, foil, lang, condition_code):
    """"706098|1|en|NM": identifies one of our listings' exact card —
    product, finish, language, condition. Stored per watchlist card
    (tcgmarketplace_listing_key) so the pages can match our shop's live
    listings to cards without redoing the product lookup."""
    return f"{product_id}|{1 if foil else 0}|{(lang or 'en').lower()}|{(condition_code or 'NM').upper()}"


def get_my_listings(user_id=None):
    """Our shop's live Magic listings, as {listing_key(...): {"quantity":
    n, "price": lowest}} — from the public
    shop listing endpoint (GET /view/user/listing/<user id>), no login
    needed. None if it couldn't be fetched (so callers can keep what they
    had rather than wipe it)."""
    user_id = SELLER_USER_ID if user_id is None else user_id
    try:
        resp = _session.get(f"{BASE_URL}/view/user/listing/{user_id}", timeout=20)
        resp.raise_for_status()
        categories = resp.json().get("data", {}).get("data") or []
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Couldn't fetch our TheTCGMarketplace listings: %s", exc)
        return None
    mine = {}
    for category in categories:
        if str(category.get("category_id")) != MTG_CATEGORY_ID:
            continue
        for listing in category.get("data") or []:
            try:
                price = float(listing["price"])
                quantity = int(listing.get("quantity") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            raw_cond = listing.get("crd_condition") or "NM"
            # API returns full names ("Near Mint") but listing_key expects codes ("NM")
            cond_code = CONDITION_CODES.get(raw_cond, raw_cond)
            key = listing_key(
                listing.get("product_id"),
                _is_foil_listing(listing),
                listing.get("crd_language"),
                cond_code,
            )
            entry = mine.setdefault(key, {"quantity": 0, "price": price})
            entry["quantity"] += quantity
            entry["price"] = min(entry["price"], price)
    return mine


# The app's condition names -> TheTCGMarketplace's grade codes.
CONDITION_CODES = {name: code for code, rank in CONDITION_RANKS.items() for name, r in APP_CONDITION_RANKS.items() if r == rank}
CONDITION_CODES["Slightly Played"] = "SP"  # their own name for it


def condition_code(condition):
    """TCGMP's grade for a condition name or code (blank is near mint), or None
    if it isn't one — never listed, and never taken for near mint."""
    text = str(condition or "").strip() or "NM"
    return text.upper() if text.upper() in CONDITION_RANKS else CONDITION_CODES.get(text.title())


def card_listing_key(product_id, finish, lang, condition):
    """listing_key() for a watchlist card (app finish and condition names)."""
    if product_id is None:
        return None
    return listing_key(product_id, _is_foil(finish), lang, condition_code(condition) or "?")


def my_listing_for(my_listings, product_id, finish, lang, condition):
    """Our listing (quantity and price) for this exact card, or None."""
    if not my_listings or product_id is None:
        return None
    return my_listings.get(card_listing_key(product_id, finish, lang, condition))


def export_my_listings(path):
    """Write our shop's live Magic listings to `path` (docs/my_listings.json)
    for the dashboard's Sell plan, and return them. Leaves any existing
    file alone, and returns None, if the shop couldn't be read."""
    from datetime import datetime, timezone

    mine = get_my_listings()
    if mine is None:
        return None
    Path(path).write_text(
        json.dumps(
            {"generated_at": datetime.now(timezone.utc).isoformat(), "user_id": SELLER_USER_ID, "listings": mine},
            separators=(",", ":"),
        )
    )
    return mine


def get_wtb_price(product_id, foil=False, lang=None, condition=None):
    """Highest live want-to-buy offer for this product id that a copy in
    the given finish, language and condition would satisfy — i.e. from a
    buyer asking for that condition or worse (a Near Mint copy meets any
    request). None if there's no such offer."""
    if product_id is None:
        return None
    card_rank = APP_CONDITION_RANKS.get(condition, 0) if condition else 0
    prices = []
    for offer in _get_listings(product_id, "buy") or []:
        if offer.get("suspended") or _is_foil_listing(offer) != bool(foil):
            continue
        if lang and (offer.get("crd_language") or "").lower() != lang.lower():
            continue
        wanted_rank = CONDITION_RANKS.get((offer.get("crd_condition") or "").upper())
        if condition and wanted_rank is not None and wanted_rank < card_rank:
            continue  # buyer wants a better copy than this one
        try:
            prices.append(float(offer["price"]))
        except (KeyError, TypeError, ValueError):
            continue
    return max(prices) if prices else None


def _is_foil(finish):
    return finish in ("foil", "etched")


def get_price_for_card(
    card_name, set_name, set_code=None, collector_number=None, finish=None, lang=None, condition=None
):
    """Convenience: find_id + get_price in one call."""
    product_id = find_id(card_name, set_name, set_code, collector_number, finish)
    return get_price(product_id, foil=_is_foil(finish), lang=lang, condition=condition)


def get_wtb_price_for_card(
    card_name, set_name, set_code=None, collector_number=None, finish=None, lang=None, condition=None
):
    """Convenience: find_id + get_wtb_price in one call."""
    product_id = find_id(card_name, set_name, set_code, collector_number, finish)
    return get_wtb_price(product_id, foil=_is_foil(finish), lang=lang, condition=condition)


def prefetch_prices(lookups, max_workers=10, on_progress=None, include_wtb=False, strict=False):
    """Warm the (short-lived) listings cache for many find_id() argument
    tuples (see prefetch_ids()) concurrently. Resolving ids via
    prefetch_ids() alone isn't enough to keep a batch of get_price_for_
    card() calls fast — each still fetches its product's listings once
    unless that's warmed too. include_wtb also warms want-to-buy offers
    (for get_wtb_price_for_card()). With strict, for jobs that save what
    they find, raises TcgmpDown when MAX_FAILED_LOOKUPS in a row fail, or more
    than 1 in 20 overall: a price that couldn't be read would otherwise be
    saved as "nobody else sells it"."""
    ids = list(dict.fromkeys(find_id(*tuple(lookup)[:5]) for lookup in lookups))
    ids = [i for i in ids if i is not None]
    jobs = [(product_id,) for product_id in ids]
    if include_wtb:
        jobs += [(product_id, "buy") for product_id in ids]
    total = len(jobs)
    if not total:
        return
    completed = failed = in_a_row = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_get_listings, *job) for job in jobs]
        for future in as_completed(futures):
            listings = None
            try:
                listings = future.result()
            except Exception as exc:
                logger.warning("Unexpected error prefetching a TheTCGMarketplace price: %s", exc)
            completed += 1
            failed += listings is None
            in_a_row = in_a_row + 1 if listings is None else 0
            if strict and in_a_row >= MAX_FAILED_LOOKUPS:
                executor.shutdown(wait=False, cancel_futures=True)
                raise TcgmpDown(f"{in_a_row} TheTCGMarketplace price lookups failed in a row")
            if on_progress:
                on_progress("Fetching TheTCGMarketplace prices", completed, total)
    if strict and failed > max(MAX_FAILED_LOOKUPS, total / 20):
        raise TcgmpDown(f"{failed} of {total} TheTCGMarketplace price lookups failed")


def get_token():
    """Obtain a fresh TCGMP JWT by logging in with TCGMP_EMAIL + TCGMP_PASSWORD env vars.

    The API endpoint is POST /auth with body {"user": <email>, "pwd": <password>}.
    Returns accessToken (the bearer JWT) and refreshToken.
    """
    email = os.environ.get("TCGMP_EMAIL")
    password = os.environ.get("TCGMP_PASSWORD")
    if not email or not password:
        raise RuntimeError("Set TCGMP_EMAIL and TCGMP_PASSWORD to auto-login")
    resp = _session.post(
        f"{BASE_URL}/auth",
        json={"user": email, "pwd": password},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()

    def _find_jwt(obj):
        if isinstance(obj, str) and obj.startswith("eyJ"):
            return obj
        if isinstance(obj, dict):
            for v in obj.values():
                found = _find_jwt(v)
                if found:
                    return found
        if isinstance(obj, list):
            for v in obj:
                found = _find_jwt(v)
                if found:
                    return found
        return None

    token = _find_jwt(data)
    if not token:
        raise RuntimeError(f"Login response contained no JWT: {data}")
    return token


def bulk_list(items, token):
    """Create sell listings on TCGMP via the add-bulk endpoint.

    items: list of dicts with keys:
        product_id, quantity, price, language (default "EN"),
        condition (default "NM"), foil (default 0)
    token: TCGMP bearer token (TCGMP_TOKEN env var)

    Returns the parsed JSON response from TCGMP.
    Raises requests.HTTPError on a non-2xx response, and ValueError, before
    anything is sent, on a condition TCGMP doesn't have."""
    for item in items:
        if not condition_code(item.get("condition")):
            raise ValueError(f"not a condition TCGMP has: {item.get('condition')!r}")
    payload = [
        {
            "product_id": item["product_id"],
            "quantity": item["quantity"],
            "price": round(float(item["price"]), 2),
            "language": item.get("language", "EN"),
            # Callers pass the app's names ("Near Mint"); TCGMP takes grade codes.
            "condition": condition_code(item.get("condition")),
            "foil": item.get("foil", 0),
            "signed": 0,
            "first": 0,
        }
        for item in items
    ]
    resp = _session.post(
        f"{BASE_URL}/publish/add-bulk",
        json=payload,
        headers={**HEADERS, "Authorization": token},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()
