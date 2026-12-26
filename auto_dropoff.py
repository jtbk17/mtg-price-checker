"""Marks paid orders dropped off once TCGMP shows they were handed over.

Called by auto_tcgmp_sync.py, which has already read every order's TCGMP
status. Orders are marked one at a time, so one that can't be marked never
holds up the rest.
"""

import logging

logger = logging.getLogger("tcg-price-checker")

# TCGMP documents none of these. 7 = arrived at branch, 9 = in transit,
# 2 = completed, 4 = cancelled (it matches the orders cancelled by hand). 3 is
# only a guess. Neither 3 nor 4 changes the sheets: they ask a person.
PENDING_STATUS = 1
COMPLETED_STATUSES = {2, 7, 9}
CANCELLED_STATUS = 4
STATUS_GUESSES = {3: "looks completed"}


def waiting(sheet_orders):
    """The sheets' paid orders that came from TCGMP."""
    return [o for o in sheet_orders if o.get("status") == "Paid" and o.get("tcgmp")]


def odd_status(status):
    if status == CANCELLED_STATUS:
        return "cancelled on TCGMP. If you still have the cards, cancel it on the dashboard to put them back in stock"
    return f"TCGMP status {status} ({STATUS_GUESSES.get(status, 'not one we know')}). Check it on TCGMP before doing anything with the cards"


def drop_off(sheet_orders, statuses, post):
    """Marks what TCGMP says was handed over. `statuses` is {TCGMP order:
    status}, `post` sends one Apps Script request. Returns {order: what a
    person has to do}."""
    problems = {}
    for o in waiting(sheet_orders):
        status = statuses.get(o["tcgmp"])
        if status is None or status == PENDING_STATUS:
            continue
        key, card = f"{o['tcgmp']}:{o['id']}", f"{o['tcgmp']} {o.get('name', '?')}"
        if status not in COMPLETED_STATUSES:
            problems[key] = f"{card}: {odd_status(status)}"
        elif not o.get("pulls") or o.get("short"):
            problems[key] = f"{card}: handed over, but the sheet doesn't say which copy it was"
        elif not o.get("pulledOn"):
            # Without a confirmed pull, "Pulled" on that row may belong to
            # another order of the same card.
            problems[key] = f"{card}: handed over, but its pull was never confirmed. Tap Confirm pull"
        else:
            try:
                post({"action": "droppedOffMany", "orders": [{"owner": o["owner"], "id": o["id"]}]})
                logger.info("  %s: marked dropped off", card)
            except Exception as exc:
                logger.warning("  %s: couldn't mark dropped off: %s", card, exc)
                problems[key] = f"{card}: handed over, but couldn't be marked dropped off ({exc})"
    return problems
