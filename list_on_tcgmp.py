"""List unlisted inventory cards on TheTCGMarketplace.

Reads docs/watchlist.json (the same file the dashboard uses), finds every
card where quantity > tcgmarketplace_listed_qty, and lists them using the
same sell-plan routing logic as the web dashboard:

  "list" route   → list 1 copy (confident price, undercutting competitor)
  "review" route → list all copies (no matching competitor or price looks off)
  "wtb" / "gog"  → skip (better to sell WTB or via GoG Cash)

Usage:
    python list_on_tcgmp.py                   # list all unlisted copies
    python list_on_tcgmp.py --dry-run         # preview without actually listing
    python list_on_tcgmp.py --owner Joel      # filter to one owner
    python list_on_tcgmp.py --owner Joel --owner Shared

The TCGMP bearer token must be in the TCGMP_TOKEN environment variable.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import tcgmarketplace

WATCHLIST_FILE  = Path(__file__).parent / "docs" / "watchlist.json"
KEEP_FLAGS_FILE = Path(__file__).parent / "docs" / "keep_flags.json"

FINISH_TO_FOIL = {"Normal": 0, "Foil": 1, "Etched Foil": 1}

# Cards belonging to these owners keep one copy for personal play.
# Only the extras (quantity - 1) are eligible to be listed.
KEEP_ONE_OWNERS = {"Joel"}
# Auto-list Joel's extras only when the TCGMP market price is below this.
# At or above it, the card sits as "pending" in the sell plan for manual approval.
JOEL_AUTO_LIST_THRESHOLD = 1.00

# Mirror of SELL_RULES / GOG_CASH_MULTIPLIER in static/app.js
_GOG_MULT = 1.15
_RULES = {
    "undercutSmall": 0.01,
    "undercutBig":   0.10,
    "switchPrice":   10.0,
    "floorOverGog":  0.10,
    "gogWithin":     0.15,
    "wtbShareOfSale":0.90,
    "tcgmpFee":      0.04,
    "sanityFactor":  3.0,
}


def _sell_route(item):
    """Return (route, price) mirroring sellRecommendationFor() in app.js.

    Routes: "list", "review", "wtb", "gog"
    """
    cheapest = item.get("tcgmarketplace_price")
    wtb      = item.get("tcgmarketplace_wtb_price")
    ck_bl    = item.get("cardkingdom_buylist_price")
    ck       = item.get("latest_price")
    gog      = ck_bl * _GOG_MULT if ck_bl is not None else None

    if cheapest is None:
        return "review", None

    if ck and (cheapest > ck * _RULES["sanityFactor"] or cheapest < ck / _RULES["sanityFactor"]):
        return "review", None

    undercut = _RULES["undercutBig"] if cheapest >= _RULES["switchPrice"] else _RULES["undercutSmall"]
    floor = max(
        (gog * (1 + _RULES["floorOverGog"])) / (1 - _RULES["tcgmpFee"]) if gog is not None else 0.0,
        wtb if wtb is not None else 0.0,
    )
    ceiling = min(cheapest - undercut, ck) if ck else cheapest - undercut
    price   = round(max(ceiling, floor, 0.01), 2)
    realistic_sale = min(price, ck) if ck else price

    if wtb is not None and wtb >= realistic_sale * _RULES["wtbShareOfSale"]:
        return "wtb", wtb
    if gog is not None and gog * (1 + _RULES["gogWithin"]) > cheapest * (1 - _RULES["tcgmpFee"]):
        return "gog", gog
    return "list", price


def main():
    parser = argparse.ArgumentParser(description="Bulk-list inventory cards on TCGMP")
    parser.add_argument("--dry-run", action="store_true", help="Preview without listing")
    parser.add_argument("--owner", action="append", metavar="NAME",
                        help="Only list cards belonging to this owner (repeat for multiple)")
    parser.add_argument("--no-refresh", action="store_true",
                        help="Skip triggering the marketplace refresh after listing")
    args = parser.parse_args()

    token = os.environ.get("TCGMP_TOKEN")
    if not token and not args.dry_run:
        try:
            token = tcgmarketplace.get_token()
            print("Obtained fresh TCGMP token via login.")
        except Exception as exc:
            print(f"Error: could not obtain TCGMP token: {exc}")
            sys.exit(1)

    if not WATCHLIST_FILE.exists():
        print(f"Error: {WATCHLIST_FILE} not found — run the nightly refresh first")
        sys.exit(1)

    data  = json.loads(WATCHLIST_FILE.read_text())
    items = data.get("items", [])

    try:
        keep_flags = set(json.loads(KEEP_FLAGS_FILE.read_text()).get("kept", []))
    except (OSError, ValueError):
        keep_flags = set()
    if keep_flags:
        before = len(items)
        items = [i for i in items if i.get("variant_id") not in keep_flags]
        print(f"Skipping {before - len(items)} card(s) marked as 'keep' in keep_flags.json")

    all_owners = sorted({i.get("owner") for i in items if i.get("owner")})
    if args.owner:
        owners = set(args.owner)
        items  = [i for i in items if i.get("owner") in owners]
        if not items:
            print(f"No cards found for owner(s): {', '.join(args.owner)}")
            print(f"Available owners: {', '.join(all_owners)}")
            return

    to_list = []
    for i in items:
        qty = i.get("quantity") or 0
        listed = i.get("tcgmarketplace_listed_qty") or 0
        if i.get("owner") in KEEP_ONE_OWNERS:
            # Reserve one copy as the play copy; only extras are listable.
            listable = max(0, qty - 1)
        else:
            listable = qty
        if listable > listed:
            i = dict(i, _listable=listable)
            to_list.append(i)

    if not to_list:
        print("No unlisted cards found.")
        return

    print(f"Found {len(to_list)} card(s) with unlisted quantity (owners: {', '.join(all_owners)}):\n")

    payload = []
    skipped = {"wtb": 0, "gog": 0, "no_id": 0, "no_price": 0}
    total_to_scan = len(to_list)

    for idx, item in enumerate(to_list, 1):
        if idx % 500 == 0 or idx == total_to_scan:
            print(f"  [{idx}/{total_to_scan}] scanning...", flush=True)
        name     = item.get("name", "?")
        set_name = item.get("set_name", "")
        finish   = item.get("printing", "Normal")
        foil     = FINISH_TO_FOIL.get(finish, 0)
        lang     = (item.get("lang") or "en").upper()
        listed_qty   = item.get("tcgmarketplace_listed_qty") or 0
        listable_qty = item.get("_listable", item.get("quantity") or 0)
        unlisted_qty = listable_qty - listed_qty
        is_keep_one  = item.get("owner") in KEEP_ONE_OWNERS

        route, price = _sell_route(item)

        if route == "wtb":
            skipped["wtb"] += 1
            continue
        if route == "gog":
            skipped["gog"] += 1
            continue

        # For KEEP_ONE_OWNERS: only auto-list when the market price is below
        # the threshold; at or above it the card needs manual approval from
        # the sell plan dashboard.
        if is_keep_one and route == "list":
            effective_price = price if price is not None else (item.get("tcgmarketplace_price") or 0)
            if effective_price >= JOEL_AUTO_LIST_THRESHOLD:
                skipped.setdefault("pending", 0)
                skipped["pending"] += 1
                continue
        # For KEEP_ONE_OWNERS on the "review" route: skip entirely (no good
        # auto-price, needs manual approval from the sell plan).
        if is_keep_one and route == "review":
            skipped.setdefault("pending", 0)
            skipped["pending"] += 1
            continue

        # "review": list all unlisted copies; "list": list all unlisted extras
        # (for KEEP_ONE_OWNERS already capped to listable = qty-1 above).
        qty = unlisted_qty if route == "review" else unlisted_qty

        if price is None:
            # review route with no competitor price — fall back to CK retail
            ck_price = item.get("latest_price")
            if ck_price is None:
                print(f"  SKIP  {name} ({set_name}, {finish}) — no price available")
                skipped["no_price"] += 1
                continue
            price = round(max(ck_price - _RULES["undercutSmall"], 0.01), 2)
            price_source = "CK retail"
        else:
            price_source = "TCGMP"

        product_id = tcgmarketplace.find_id(
            name, set_name,
            set_code=item.get("set_code"),
            collector_number=item.get("collector_number"),
            finish=finish,
            lang=item.get("lang"),
        )
        if not product_id:
            print(f"  SKIP  {name} ({set_name}, {finish}) — product not found on TCGMP")
            skipped["no_id"] += 1
            continue

        route_label = f"LIST×{qty}" if route == "list" else f"REVIEW×{qty}"
        print(f"  {route_label}  {name} ({set_name}, {finish}) @ ${price:.2f}  [{price_source}, id={product_id}]")
        payload.append({
            "product_id": product_id,
            "quantity":   qty,
            "price":      price,
            "language":   lang,
            "condition":  item.get("condition", "NM"),
            "foil":       foil,
        })

    print()
    if skipped["wtb"] or skipped["gog"]:
        print(f"  Skipped {skipped['wtb']} WTB + {skipped['gog']} GoG cards (better to sell there)")
    if skipped.get("pending"):
        print(f"  Skipped {skipped['pending']} card(s) pending manual approval in sell plan (≥${JOEL_AUTO_LIST_THRESHOLD:.2f})")
    if skipped["no_price"]:
        print(f"  Skipped {skipped['no_price']} card(s) with no price data")
    if skipped["no_id"]:
        print(f"  Skipped {skipped['no_id']} card(s) not found on TCGMP")

    if not payload:
        print("Nothing to list after filtering.")
        return

    if args.dry_run:
        print(f"\n[DRY RUN] Would list {len(payload)} item(s) — rerun without --dry-run to execute.")
        return

    batch_size    = 30
    total         = len(payload)
    total_batches = (total + batch_size - 1) // batch_size
    print(f"Listing {total} item(s) on TCGMP in batches of {batch_size}...")
    for i in range(0, total, batch_size):
        batch     = payload[i:i + batch_size]
        batch_num = i // batch_size + 1
        print(f"  Batch {batch_num}/{total_batches} ({len(batch)} items)...", end=" ", flush=True)
        try:
            tcgmarketplace.bulk_list(batch, token)
            print("OK")
        except Exception as exc:
            print(f"Error: {exc}")
            sys.exit(1)

    print(f"\nDone — listed {total} item(s).")

    if not args.no_refresh:
        print("Triggering marketplace refresh to update inventory...")
        try:
            subprocess.run(
                ["gh", "workflow", "run", "refresh-marketplace.yml"],
                check=True, capture_output=True, text=True,
            )
            print("Refresh triggered — inventory will update in a few minutes.")
        except subprocess.CalledProcessError as exc:
            print(f"Could not trigger refresh (run manually): {exc.stderr.strip()}")


if __name__ == "__main__":
    main()
