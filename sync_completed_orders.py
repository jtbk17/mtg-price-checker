"""Record TCGMP sales that completed before the sheets caught them.

auto_tcgmp_sync.py only looks at orders still waiting for drop-off, so one it
couldn't match in time is missed once TCGMP moves it on. This runs the same
tcgmpSync over orders already dropped off or settled. Orders the sheets
already have are left alone; auto_dropoff.py then marks new ones Sold.

Without --order, only orders from the last RECENT_DAYS are looked at: the
Apps Script recognises a sale recorded by hand (no TCGMP number on it) only
that far back, and would pull a second copy for an older one.

Usage (previews unless --apply is given):
    python sync_completed_orders.py
    python sync_completed_orders.py --apply
    python sync_completed_orders.py --order SG0000000001 --order SG0000000002
"""

import argparse
import os
import sys
from datetime import datetime, timedelta

import auto_tcgmp_sync
from auto_dropoff import COMPLETED_STATUSES

RECENT_DAYS = 14  # same as google_apps_script.js


def recent(orders, now=None):
    cutoff = (now or datetime.now(auto_tcgmp_sync.SGT)) - timedelta(days=RECENT_DAYS)
    return [o for o in orders if o["created_at"] and datetime.fromisoformat(o["created_at"]) >= cutoff]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Record completed TCGMP sales in the sheets")
    parser.add_argument("--order", action="append", metavar="ID", help="only this order (repeat for more)")
    parser.add_argument("--apply", action="store_true", help="write to the sheets instead of previewing")
    args = parser.parse_args(argv)

    passcode = os.environ.get("SHEETS_PASSCODE")
    if not passcode:
        sys.exit("SHEETS_PASSCODE is not set")

    orders = auto_tcgmp_sync.fetch_orders(COMPLETED_STATUSES, args.order)
    if args.order:
        missing = sorted(set(args.order) - {o["order_id"] for o in orders})
        if missing:
            print(f"Skipping {', '.join(missing)}: not found, or not completed")
    else:
        orders = recent(orders)
    if not orders:
        print("No completed orders to sync")
        return

    rows = auto_tcgmp_sync.sync_to_sheets(passcode, orders, apply=args.apply)
    auto_tcgmp_sync.print_rows(rows)
    print("Done." if args.apply else "Preview only, nothing written.")


if __name__ == "__main__":
    main()
