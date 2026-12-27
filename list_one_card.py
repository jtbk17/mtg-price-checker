"""List a single card on TCGMP by its variant_id.

Used by the sell plan dashboard's "List on TCGMP" button, dispatched via
the list-card.yml GitHub Actions workflow.

Usage:
    python list_one_card.py <variant_id>
    python list_one_card.py <variant_id> --dry-run
"""

import argparse
import json
import sys
from pathlib import Path

import stock
import tcgmarketplace
from list_on_tcgmp import (
    FINISH_TO_FOIL, KEEP_ONE_OWNERS, LISTABLE_LANGS, _sell_route, card_language, ck_prices, get_fx_rate, lookup_finish)

WATCHLIST_FILE = Path(__file__).parent / "docs" / "watchlist.json"


def main():
    parser = argparse.ArgumentParser(description="List a single card on TCGMP")
    parser.add_argument("variant_id", help="The card's variant_id from watchlist.json")
    parser.add_argument("--qty", type=int, help="Copies the dashboard says are for sale")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not WATCHLIST_FILE.exists():
        print(f"Error: {WATCHLIST_FILE} not found — run the nightly refresh first")
        sys.exit(1)

    data = json.loads(WATCHLIST_FILE.read_text())
    item = next(
        (i for i in data.get("items", []) if i.get("variant_id") == args.variant_id),
        None,
    )
    if item is None:
        print(f"Error: variant_id '{args.variant_id}' not found in watchlist.json")
        sys.exit(1)

    name     = item.get("name", "?")
    set_name = item.get("set_name", "")
    finish   = item.get("printing", "Normal")
    foil     = FINISH_TO_FOIL.get(finish, 0)
    lang     = card_language(item)
    if lang not in LISTABLE_LANGS:
        print(f"{name} ({set_name}): language {lang} — list this one by hand")
        sys.exit(1)
    qty      = item.get("quantity") or 0

    # The dashboard works out play copies across printings and decks, so its
    # count wins. Without one, hold a copy back for KEEP_ONE_OWNERS.
    if args.qty is not None:
        listable = max(0, min(args.qty, qty))
    elif item.get("owner") in KEEP_ONE_OWNERS:
        listable = max(0, qty - 1)
    else:
        listable = qty

    condition = tcgmarketplace.condition_code(item.get("condition"))
    if not condition:
        print(f"{name} ({set_name}): unknown condition {item['condition']!r} — fix it in the sheet")
        sys.exit(1)

    fx = get_fx_rate()
    route, price = _sell_route(item, fx)
    if route in ("wtb", "gog"):
        print(f"{name} ({set_name}): route is {route} — not listing on TCGMP")
        sys.exit(0)

    if price is None:
        ck_price, _ = ck_prices(item)
        if ck_price is None:
            print(f"{name} ({set_name}): no price available — cannot list")
            sys.exit(1)
        price = round(max(ck_price - 0.01, 0.01), 2)

    product_id = tcgmarketplace.find_id(
        name, set_name,
        set_code=item.get("set_code"),
        collector_number=item.get("collector_number"),
        finish=lookup_finish(item),
        lang=lang,
    )
    if not product_id:
        print(f"{name} ({set_name}): product not found on TCGMP")
        sys.exit(1)

    # Count what's live now, not in the snapshot, so a second tap can't list twice.
    mine = tcgmarketplace.get_my_listings()
    if mine is None:
        print("Error: couldn't read the shop's live listings, so nothing was listed")
        sys.exit(1)
    key = tcgmarketplace.listing_key(
        product_id, foil, lang, condition)
    live = mine.get(key)
    listed = live["quantity"] if live else 0
    try:
        on_hand = stock.load(data)
    except Exception as exc:
        print(f"Error: couldn't check open orders, so nothing was listed: {exc}")
        sys.exit(1)
    if on_hand.mixed_versions(key):
        print(f"{name} ({set_name}): two versions are tied to TCGMP product {product_id} — list this one by hand")
        sys.exit(1)
    # Copies already sold but not pulled yet still count in `quantity`, and
    # another owner's copies of this card share the listing.
    keep = 1 if item.get("owner") in KEEP_ONE_OWNERS else 0
    listable = min(listable, on_hand.free(item))
    others = max(0, on_hand.free_for_key(key, item, KEEP_ONE_OWNERS) - on_hand.free(item, keep))
    to_list = min(listable, listable + others - listed)
    if to_list <= 0:
        print(f"{name} ({set_name}): nothing unlisted to list (listable={listable}, already listed={listed})")
        sys.exit(0)

    print(f"Listing {to_list}× {name} ({set_name}, {finish}) @ ${price:.2f} [product_id={product_id}]")

    if args.dry_run:
        print("[DRY RUN] Would list — rerun without --dry-run to execute.")
        return

    token = tcgmarketplace.get_token()
    tcgmarketplace.bulk_list(
        [{"product_id": product_id, "quantity": to_list, "price": price,
          "language": lang, "condition": condition, "foil": foil}],
        token,
    )
    print("Done.")


if __name__ == "__main__":
    main()
