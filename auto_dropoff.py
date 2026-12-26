"""Marks paid orders dropped off, or cancelled, once TCGMP says they were.

Called by auto_tcgmp_sync.py, which has already read every order's TCGMP
status. Orders are marked one at a time, so one that can't be marked never
holds up the rest.
"""

import logging

logger = logging.getLogger("tcg-price-checker")

# TCGMP documents none of these. 7 = arrived at branch, 9 = in transit,
# 2 = completed, 3 = completed too (all 9 of our orders on it by 26 Dec 2026
# had been dropped off), 4 = cancelled (it matches the ones cancelled by hand).
# Any other asks a person.
PENDING_STATUS = 1
COMPLETED_STATUSES = {2, 3, 7, 9}
CANCELLED_STATUS = 4


def waiting(sheet_orders):
    """The sheets' paid orders that came from TCGMP."""
    return [o for o in sheet_orders if o.get("status") == "Paid" and o.get("tcgmp")]


def odd_status(status):
    return f"TCGMP status {status}, not one we know. Check it on TCGMP before doing anything with the cards"


def _cancel(o, card, post):
    """Cancels a sheet line whose TCGMP order was cancelled: a copy still in its
    slot is for sale again, one already pulled waits for "Back in slot"."""
    slots = ", ".join(str(p.get("location") or "") for p in o.get("pulls") or [])
    try:
        post({"action": "cancel", "owner": o["owner"], "id": o["id"], "toPutBack": True})
    except Exception as exc:
        logger.warning("  %s: couldn't cancel: %s", card, exc)
        return f"{card}: cancelled on TCGMP, but couldn't be cancelled in the sheet ({exc})"
    logger.info("  %s: cancelled", card)
    if o.get("pulledOn") and o.get("pulls"):
        return f"{card}: cancelled on TCGMP. Put it back in {slots}, then tap Back in slot"
    return f"{card}: cancelled on TCGMP, so it's cancelled in the sheet too. If you already took it out of {slots or 'its slot'}, put it back"


def update_sheets(sheet_orders, statuses, post, asleep=False):
    """Marks what TCGMP says was handed over or cancelled. `statuses` is {TCGMP
    order: status}, `post` sends one Apps Script request. Cancellations wait
    while the owner is `asleep`, as no message goes out then. Returns {order:
    what a person has to do}."""
    problems = {}
    for o in waiting(sheet_orders):
        status = statuses.get(o["tcgmp"])
        if status is None or status == PENDING_STATUS:
            continue
        key, card = f"{o['tcgmp']}:{o['id']}", f"{o['tcgmp']} {o.get('name', '?')}"
        if status == CANCELLED_STATUS:
            if not asleep:
                problems[key] = _cancel(o, card, post)
        elif status not in COMPLETED_STATUSES:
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
