"""Record TCGMP sales that completed before the sheets caught them.

auto_tcgmp_sync.py only looks at orders still waiting for drop-off, so one it
couldn't match in time is missed once TCGMP moves it on. This runs the same
tcgmpSync over orders already dropped off or settled. Orders the sheets
already have are left alone; auto_dropoff.py then marks new ones Sold.

Without --order, only orders from the last RECENT_DAYS are looked at: the
Apps Script recognises a sale recorded by hand (no TCGMP number on it) only
that far back, and would pull a second copy for an older one.

Runs nightly; --apply needs Apps Script 18, whose matching is exact.

Usage (previews unless --apply is given):
    python sync_completed_orders.py
    python sync_completed_orders.py --apply
    python sync_completed_orders.py --order SG0000000001 --order SG0000000002
"""

import argparse
import html
import os
import sys
from datetime import datetime, timedelta

import auto_tcgmp_sync
import telegram_notify
from auto_dropoff import COMPLETED_STATUSES

RECENT_DAYS = 14  # same as google_apps_script.js
EXACT_VERSIONS = 18  # the Apps Script version that only matches exact versions


def recent(orders, now=None):
    cutoff = (now or datetime.now(auto_tcgmp_sync.SGT)) - timedelta(days=RECENT_DAYS)
    return [o for o in orders if o["created_at"] and datetime.fromisoformat(o["created_at"]) >= cutoff]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Record completed TCGMP sales in the sheets")
    parser.add_argument("--order", action="append", metavar="ID", help="only this order (repeat for more)")
    parser.add_argument("--apply", action="store_true", help="write to the sheets instead of previewing")
    parser.add_argument("--notify", action="store_true", help="Telegram the sales found and any that need a person")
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

    if args.apply:
        version = auto_tcgmp_sync.sheets_post(passcode, {"action": "list"}).get("version") or 0
        if version < EXACT_VERSIONS:
            print(f"Apps Script is version {version}; previewing only until {EXACT_VERSIONS} is deployed")
            args.apply = False

    rows = auto_tcgmp_sync.sync_to_sheets(passcode, orders, apply=args.apply)
    auto_tcgmp_sync.print_rows(rows)
    if args.notify:
        lines = [f"{r['orderId']} {r['card']}: " + ("recorded" if args.apply else "missing from the sheets")
                 for r in rows if r.get("action") == "pay"]
        lines += auto_tcgmp_sync.problems_in(rows).values()
        if lines:
            telegram_notify.send_message("Completed TCGMP sales missing from the sheets:\n" + "\n".join(html.escape(x) for x in lines[:40]))
    print("Done." if args.apply else "Preview only, nothing written.")


if __name__ == "__main__":
    main()
