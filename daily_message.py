"""The 9am Telegram message: problems first, then what's waiting on you. Three
lines when all is well. Sent by auto_tcgmp_sync.py on its first run after 9."""

import html
from datetime import datetime

import auto_dropoff
from listing_sales import DASHBOARD_ORDERS_URL

AWAITING_DAYS = 2  # a buyer who hasn't paid
DROP_OFF_DAYS = 3  # paid, not dropped off
MAX_CHECKED = 15


def _days(iso, now):
    return int((now - datetime.fromisoformat(iso.replace("Z", "+00:00"))).total_seconds() // 86400) if iso else 0


def _n(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _card(o):
    slots = ", ".join(p["location"] for p in o.get("pulls") or []) or o.get("location") or ""
    return f"{o['name']}{' ×%d' % o['qty'] if o.get('qty', 1) > 1 else ''} ({o['owner']}{', ' + slots if slots else ''})"


def text(now, problems, listed, statuses, checked=()):
    """`listed` is the Apps Script's list; `statuses` TCGMP's {order: status};
    `checked` what integrity.py found."""
    orders = listed.get("orders") or []
    # Without the ones TCGMP says were handed over or cancelled: those are
    # either done or already among the problems.
    paid = [o for o in orders if o["status"] == "Paid"
            and statuses.get(o.get("tcgmp"), auto_dropoff.PENDING_STATUS) == auto_dropoff.PENDING_STATUS]
    late = {}
    for o in paid:
        if _days(o.get("paid"), now) >= DROP_OFF_DAYS:
            late.setdefault(o.get("tcgmp") or _card(o), []).append(o)
    unpaid = [o for o in orders if o["status"] == "Awaiting payment" and _days(o.get("offered"), now) >= AWAITING_DAYS]

    sections = [
        ("Needs you", list(problems.values())),
        ("The sheets don't add up", list(checked[:MAX_CHECKED]) + ([f"and {len(checked) - MAX_CHECKED} more"] if len(checked) > MAX_CHECKED else [])),
        ("Put these back in their slot (order cancelled)", [_card(o) for o in orders if o["status"] == "Put back"]),
        ("Missing cards", [f"{m['name']} ({m['owner']}, {m['location']}), {_n(_days(m.get('since'), now), 'day')}" for m in listed.get("missing") or []]),
        (f"Not dropped off after {DROP_OFF_DAYS} days", [
            f"{number}: {_n(sum(o['qty'] for o in group), 'card')}, {_n(max(_days(o['paid'], now) for o in group), 'day')}"
            for number, group in sorted(late.items(), key=lambda kv: min(o["paid"] for o in kv[1]))]),
        (f"Sold but not paid or pulled after {AWAITING_DAYS} days", [f"{_card(o)}, {_n(_days(o['offered'], now), 'day')}" for o in unpaid]),
    ]
    sections = [(title, lines) for title, lines in sections if lines]

    numbers = {o.get("tcgmp") or o["id"] for o in paid}
    unpulled = sum(o["qty"] for o in paid if not o.get("pulledOn"))
    parts = [f"<b>Orders, {now.day} {now:%b}</b>" + ("" if sections else ": all well")]
    for title, lines in sections:
        parts.append(f"\n<b>{title}</b>\n" + "\n".join("• " + html.escape(line, quote=False) for line in lines))
    parts.append(("\n" if sections else "") + f"{_n(len(numbers), 'order')} to drop off, {_n(unpulled, 'card')} still to pull")
    parts.append(f'<a href="{DASHBOARD_ORDERS_URL}">Open Orders on the dashboard</a>')
    return "\n".join(parts)
