"""Card Kingdom retail prices for Magic cards, sourced from MTGJSON's
AllPricesToday feed (https://mtgjson.com), which republishes Card Kingdom's
pricing keyed by MTGJSON card uuid. JustTCG returns that same uuid as
`mtgjsonId` on Magic cards, so it's used here as the join key.
"""

import gzip
import json
import logging
import time
import urllib.request
from pathlib import Path

logger = logging.getLogger("tcg-price-checker")

SOURCE_URL = "https://mtgjson.com/api/v5/AllPricesToday.json.gz"
CACHE_FILE = Path(__file__).parent / "cardkingdom_cache.json"
CACHE_TTL_SECONDS = 20 * 3600  # MTGJSON refreshes this feed roughly daily

_memory_cache = {"data": None, "loaded_at": 0}


# MTGJSON has Card Kingdom's Spring, Summer and Autumn Antiquities Mishra's
# Factory on the wrong arts (checked against Card Kingdom's site: its Spring
# is #80a, the balloon art). {card's uuid: uuid its price is filed under}.
# Winter (#80d) is right.
_MISFILED = {
    "927c9c55-20a2-5ae1-a64f-31495b5d4d2c": "d947adc6-97e9-5acf-be62-3ebd8b00c7e4",  # #80a Spring
    "d947adc6-97e9-5acf-be62-3ebd8b00c7e4": "d8ad1e4e-4bc5-5c9f-a860-f5a48b02e9f2",  # #80b Summer
    "d8ad1e4e-4bc5-5c9f-a860-f5a48b02e9f2": "927c9c55-20a2-5ae1-a64f-31495b5d4d2c",  # #80c Autumn
}


def _refile(data):
    """`data` with each misfiled price under the card it belongs to."""
    moved = {card: data.get(filed) for card, filed in _MISFILED.items()}
    fixed = {uuid: entry for uuid, entry in data.items() if uuid not in _MISFILED}
    fixed.update({uuid: entry for uuid, entry in moved.items() if entry is not None})
    return fixed


def _download_and_distill():
    logger.info("Downloading Card Kingdom prices from MTGJSON...")
    req = urllib.request.Request(SOURCE_URL, headers={"User-Agent": "tcg-price-checker/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
    full = json.loads(gzip.decompress(raw))

    distilled = {}
    for uuid, entry in full.get("data", {}).items():
        ck = entry.get("paper", {}).get("cardkingdom")
        if not ck:
            continue
        retail = ck.get("retail", {})
        buylist = ck.get("buylist", {})
        retail_normal = list(retail.get("normal", {}).values())
        retail_foil = list(retail.get("foil", {}).values())
        retail_etched = list(retail.get("etched", {}).values())
        buylist_normal = list(buylist.get("normal", {}).values())
        buylist_foil = list(buylist.get("foil", {}).values())
        buylist_etched = list(buylist.get("etched", {}).values())
        distilled[uuid] = {
            "retail_normal": retail_normal[-1] if retail_normal else None,
            "retail_foil": retail_foil[-1] if retail_foil else None,
            "buylist_normal": buylist_normal[-1] if buylist_normal else None,
            "buylist_foil": buylist_foil[-1] if buylist_foil else None,
            "retail_etched": retail_etched[-1] if retail_etched else None,
            "buylist_etched": buylist_etched[-1] if buylist_etched else None,
        }

    CACHE_FILE.write_text(json.dumps(distilled))
    logger.info("Cached Card Kingdom prices for %d cards", len(distilled))
    return distilled


def _load():
    now = time.time()
    if _memory_cache["data"] is not None and (now - _memory_cache["loaded_at"] < CACHE_TTL_SECONDS):
        return _memory_cache["data"]

    if CACHE_FILE.exists() and (now - CACHE_FILE.stat().st_mtime < CACHE_TTL_SECONDS):
        data = json.loads(CACHE_FILE.read_text())
    else:
        try:
            data = _download_and_distill()
        except Exception as exc:  # network hiccup, stale site, etc.
            logger.warning("Could not refresh Card Kingdom prices: %s", exc)
            data = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}

    data = _refile(data)  # on every load: the cache file keeps the feed's own filing
    _memory_cache["data"] = data
    _memory_cache["loaded_at"] = now
    return data


def get_all_prices():
    """Return the full {uuid: {"retail_normal": ..., ...}} map for every
    card Card Kingdom prices — used by all_cards_history.py to snapshot
    every card, not just a single lookup."""
    return _load()


def has_prices(mtgjson_id):
    """Whether the feed has any actual price data at all for this uuid —
    used by mtgjson_crosswalk.get_uuid() to disambiguate a Scryfall id
    that maps to multiple MTGJSON uuids (split/adventure/DFC faces)."""
    entry = _load().get(mtgjson_id)
    return bool(entry) and any(
        entry.get(field) is not None
        for field in ("retail_normal", "retail_foil", "retail_etched", "buylist_normal", "buylist_foil", "buylist_etched")
    )


def finish_price(entry, kind, finish):
    """`entry`'s "retail" or "buylist" price for a finish ("nonfoil",
    "foil" or "etched"). Etched foil is priced separately; an entry with no
    etched prices at all falls back to its foil one."""
    column = finish if finish in ("foil", "etched") else "normal"
    if column == "etched" and entry.get("retail_etched") is None and entry.get("buylist_etched") is None:
        column = "foil"
    return entry.get(f"{kind}_{column}")


def get_prices(mtgjson_id, foil=False, etched=False):
    """Return {"market": ..., "buylist": ...} Card Kingdom prices for a
    Magic card, or None if the card isn't in the feed (e.g. non-Magic
    cards, or cards Card Kingdom doesn't stock)."""
    if not mtgjson_id:
        return None
    entry = _load().get(mtgjson_id)
    if not entry:
        return None
    finish = "etched" if etched else "foil" if foil else "nonfoil"
    return {"market": finish_price(entry, "retail", finish), "buylist": finish_price(entry, "buylist", finish)}
