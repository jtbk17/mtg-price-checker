"""One-time migration: populate set_code and collector_number for all watchlist
cards that have a Scryfall card_id but are missing these fields.

Also clears the TCGMP ID cache entries for cards that gain a collector_number,
forcing a stricter re-match on the next listing run.

Usage:
    python migrate_set_collector.py
    python migrate_set_collector.py --dry-run   # show what would change
"""

import argparse
import json
import sqlite3
import time
from pathlib import Path

import requests

DB_PATH        = Path(__file__).parent / "tcg_prices.db"
CACHE_FILE     = Path(__file__).parent / "tcgmarketplace_id_cache.json"
SCRYFALL_HEADERS = {"User-Agent": "TCGPriceChecker/1.0"}
RATE_LIMIT_S   = 0.12  # ~8 req/s (Scryfall asks ≤10 req/s)


def fetch_scryfall_card(card_id, retries=4):
    """GET /cards/{id} with retry on 429/503."""
    for attempt in range(retries):
        try:
            resp = requests.get(
                f"https://api.scryfall.com/cards/{card_id}",
                headers=SCRYFALL_HEADERS,
                timeout=15,
            )
            if resp.status_code in (429, 503):
                wait = 2 ** attempt
                time.sleep(wait)
                continue
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException:
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
            else:
                return None
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # Ensure columns exist (safe if already added by init_db)
    for col in ("set_code", "collector_number"):
        try:
            conn.execute(f"ALTER TABLE watchlist ADD COLUMN {col} TEXT")
            conn.commit()
        except sqlite3.OperationalError:
            pass  # already exists

    rows = conn.execute(
        "SELECT DISTINCT card_id FROM watchlist WHERE card_id IS NOT NULL AND (set_code IS NULL OR collector_number IS NULL)"
    ).fetchall()
    card_ids = [r["card_id"] for r in rows]
    print(f"Found {len(card_ids)} card(s) needing set_code / collector_number.")

    if not card_ids:
        print("Nothing to do.")
        return

    # Individual lookups from Scryfall (cached to disk so a crash doesn't lose progress)
    FETCH_CACHE = Path(__file__).parent / "migrate_scryfall_cache.json"
    results = json.loads(FETCH_CACHE.read_text()) if FETCH_CACHE.exists() else {}
    remaining = [cid for cid in card_ids if cid not in results]
    total = len(card_ids)
    if remaining:
        print(f"  Fetching {len(remaining)} card(s) from Scryfall (skipping {total - len(remaining)} cached)...")
    for idx, card_id in enumerate(remaining, 1):
        if idx % 100 == 0 or idx == len(remaining):
            print(f"  [{idx}/{len(remaining)}] fetching...", flush=True)
            FETCH_CACHE.write_text(json.dumps(results))
        card = fetch_scryfall_card(card_id)
        if card:
            results[card_id] = {
                "set_code": card.get("set"),
                "collector_number": card.get("collector_number"),
            }
        time.sleep(RATE_LIMIT_S)
    FETCH_CACHE.write_text(json.dumps(results))

    # Apply to DB
    updated = 0
    cache_keys_to_clear = set()

    for card_id, info in results.items():
        set_code = info.get("set_code")
        collector_number = info.get("collector_number")
        if not set_code and not collector_number:
            continue

        affected = conn.execute(
            "SELECT id, name, set_name, printing FROM watchlist WHERE card_id = ?",
            (card_id,),
        ).fetchall()

        for row in affected:
            if args.dry_run:
                print(f"  WOULD UPDATE  {row['name']} ({row['set_name']}, {row['printing']}) → set_code={set_code}, collector_number={collector_number}")
            else:
                conn.execute(
                    "UPDATE watchlist SET set_code = ?, collector_number = ? WHERE id = ?",
                    (set_code, collector_number, row["id"]),
                )
                updated += 1

            # Build cache key to clear (name + set_name + set_code + collector_number)
            # The cache key format in tcgmarketplace.py:
            # f"{name.lower()}\x1f{set_name.lower()}\x1f{set_code}_{collector_number}"
            name = (row["name"] or "").lower()
            sname = (row["set_name"] or "").lower()
            finish = row["printing"] or "Normal"
            etched = finish == "Etched Foil"
            key = f"{name}\x1f{sname}\x1f{set_code.lower()}_{collector_number}"
            if etched:
                key += "\x1fetched"
            cache_keys_to_clear.add(key)

    if not args.dry_run:
        conn.commit()
        print(f"\nUpdated {updated} watchlist row(s).")

        # Clear stale TCGMP ID cache entries
        if CACHE_FILE.exists() and cache_keys_to_clear:
            cache = json.loads(CACHE_FILE.read_text())
            before = len(cache)
            for key in cache_keys_to_clear:
                cache.pop(key, None)
            after = len(cache)
            CACHE_FILE.write_text(json.dumps(cache))
            print(f"Cleared {before - after} stale TCGMP cache entry/entries.")
        FETCH_CACHE.unlink(missing_ok=True)
    else:
        print(f"\n[DRY RUN] Would update {len(results)} card(s). Rerun without --dry-run to apply.")

    conn.close()


if __name__ == "__main__":
    main()
