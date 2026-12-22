"""Auto-mark TCGMP orders as dropped off when TCGMP shows them as completed.

Fetches all PAID orders from the Google Sheet that have a TCGMP order ID,
checks each order's current status on TCGMP, and calls droppedOffMany for
any that are no longer pending (status 2 = Completed, 9 = Settled).
Runs nightly so the dashboard stays in sync without manual ticking.
"""

import json
import logging
import os

import requests

import tcgmarketplace

logger = logging.getLogger("tcg-price-checker")

SHEETS_API_URL = "https://script.google.com/macros/s/AKfycbyHzEPynfBNbjd6_ZawrW47MmlicWc0BZuznQYO-wJmZ5l49v0enPtAK6tbz0EUzXyT/exec"

# TCGMP statuses that mean the order was physically dropped off.
# 7 = Arrived at branch, 9 = In transit, 2 = Completed/settled.
COMPLETED_STATUSES = {2, 7, 9}


def sheets_post(passcode, payload):
    resp = requests.post(SHEETS_API_URL, data=json.dumps({"passcode": passcode, **payload}), timeout=90)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Apps Script error: {data.get('error')}")
    return data


def _pulls_for(drop_entry, all_candidates):
    """Return the pulls list for the matching candidate order, or [] if missing."""
    for o in all_candidates:
        if o.get("id") == drop_entry.get("id") and o.get("owner") == drop_entry.get("owner"):
            return o.get("pulls") or []
    return []


def run():
    passcode = os.environ.get("SHEETS_PASSCODE")
    if not passcode:
        logger.info("No SHEETS_PASSCODE — skipping auto drop-off")
        return

    # 1. Get all PAID sheet orders that have a TCGMP order ID.
    all_orders = sheets_post(passcode, {"action": "list"}).get("orders", [])
    candidates = [o for o in all_orders if o.get("status") == "Paid" and o.get("tcgmp")]
    if not candidates:
        logger.info("No paid TCGMP orders to check")
        return

    logger.info("Checking %d paid TCGMP order(s) for completion…", len(candidates))

    # 2. Check live TCGMP status for each candidate.
    token = tcgmarketplace.get_token()
    BASE = tcgmarketplace.BASE_URL
    h = {"Authorization": token}

    to_drop = []
    for o in candidates:
        tcgmp_id = o["tcgmp"]
        raw = requests.get(f"{BASE}/order/{tcgmp_id}", headers=h, timeout=10).json()
        d = raw.get("data", {}).get("data") or []
        if not d:
            logger.warning("No TCGMP data for %s", tcgmp_id)
            continue
        status_code = d[0].get("status")
        if status_code in COMPLETED_STATUSES:
            logger.info("  %s (%s) status=%s → will drop off", tcgmp_id, o.get("name", "?"), status_code)
            to_drop.append({"owner": o["owner"], "id": o["id"]})
        else:
            logger.info("  %s (%s) status=%s → still pending", tcgmp_id, o.get("name", "?"), status_code)

    if not to_drop:
        logger.info("No completed orders found — nothing to do")
        return

    # Filter out orders with no inventory row (pulls=[]) — they need manual fixing.
    cand_map = {(c["owner"], c["id"]): c for c in candidates}
    no_pulls = [o for o in to_drop if not _pulls_for(o, candidates)]
    if no_pulls:
        names = ", ".join(
            cand_map.get((o["owner"], o["id"]), {}).get("name", o["id"])
            for o in no_pulls
        )
        logger.warning(
            "Skipping %d order(s) with no inventory row — fix column J by hand: %s",
            len(no_pulls), names,
        )
    to_drop = [o for o in to_drop if _pulls_for(o, candidates)]

    if not to_drop:
        logger.info("All completed orders lack inventory rows — nothing to auto-mark")
        return

    # 3. Mark them all as dropped off in the sheet.
    logger.info("Marking %d order(s) as dropped off…", len(to_drop))
    sheets_post(passcode, {"action": "droppedOffMany", "orders": to_drop})
    logger.info("Done — %d order(s) marked Sold", len(to_drop))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
