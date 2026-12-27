"""Keeps the sheets in step with TCGMP's paid orders. Every 5 minutes, from
auction-deals.yml:

1. Reads every order that isn't finished: the ones in TCGMP's notifications,
   the ones we were already following, and the sheets' own paid orders. (The
   notifications alone reach back only a few days.)
2. Writes the pending ones to docs/tcgmp_orders.json for the dashboard.
3. Records them in the sheets through the Apps Script's tcgmpSync.
4. Marks the ones TCGMP says were handed over or cancelled (auto_dropoff.py).
5. Telegrams whatever needs a person, and each morning the day's message, which
   repeats what isn't fixed (daily_message.py) and says whether the sheets
   still add up (integrity.py).

An order is followed until its copies are assigned in the sheets, even after
it's handed over. docs/tcgmp_orders.json is public: no buyer details in it.
"""

import html
import json
import logging
import os
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path

import auto_dropoff
import daily_message
import integrity
import tcgmarketplace
import telegram_notify

logger = logging.getLogger("tcg-price-checker")

SHEETS_API_URL = "https://script.google.com/macros/s/AKfycbyHzEPynfBNbjd6_ZawrW47MmlicWc0BZuznQYO-wJmZ5l49v0enPtAK6tbz0EUzXyT/exec"
SGT = timezone(timedelta(hours=8))
OUT = Path(__file__).parent / "docs" / "tcgmp_orders.json"
EXACT_VERSIONS = 18  # the Apps Script version that only matches exact versions
FOLLOW_DAYS = 30  # give up on an order nobody has sorted out by then
UNREADABLE_RUNS = 3  # runs in a row before an unreadable order is mentioned
QUIET_FROM, QUIET_UNTIL, DAILY_FROM = 23, 8, 9  # hours, Singapore time


def saved_state():
    try:
        return json.loads(OUT.read_text())
    except (OSError, ValueError):
        return {}


def followed(state):
    """{order: when we first saw it} for the orders still being followed."""
    if "following" in state:
        return dict(state["following"])
    return {o["order_id"]: o.get("created_at") for o in state.get("pending") or []}


def notified_ids(headers):
    r = requests.get(f"{tcgmarketplace.BASE_URL}/notification/view-all", headers=headers, timeout=15)
    r.raise_for_status()
    notifs = r.json().get("data", {}).get("data") or []
    return list(dict.fromkeys(n["ref_id"] for n in notifs if n.get("type") == 1 and n.get("ref_id")))


def read_order(order_id, headers):
    """TCGMP's record of one order, None if it has none. Raises if TCGMP
    can't say: not knowing isn't the same as there being no order."""
    for attempt in (1, 2):
        try:
            r = requests.get(f"{tcgmarketplace.BASE_URL}/order/{order_id}", headers=headers, timeout=10)
            r.raise_for_status()
            found = r.json().get("data", {}).get("data") or []
            return found[0] if found else None
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise


def as_order(o, collectors=None):
    """TCGMP's record in the shape the dashboard and the Apps Script use.
    `collectors` ({product id: number}) saves looking a number up again."""
    collectors = {} if collectors is None else collectors
    items = o.get("items", [])
    if len(items) == 1:
        item_name = items[0]["name"].strip()
    elif items:
        item_name = f"{items[0]['name'].strip()} (+{len(items) - 1} more)"
    else:
        item_name = "Unknown"

    # In Singapore time, e.g. "20/12/2026 12:15". Without a date a new order
    # could be matched to an older sale of the same card, so one that can't be
    # read stops the job rather than passing as unknown.
    created_iso = datetime.strptime(o["created_date"], "%d/%m/%Y %H:%M").replace(tzinfo=SGT).isoformat()

    def item_dict(i):
        d = {"name": i["name"].strip(), "quantity": i["quantity"], "foil": i.get("crd_foil"),
             "price": round(float(i.get("price") or 0), 2) or None}
        if i.get("crd_language"):
            d["language"] = str(i["crd_language"]).lower()
        if i.get("crd_condition"):
            d["condition"] = tcgmarketplace.condition_code(i["crd_condition"]) or str(i["crd_condition"])
        product_id = i.get("product_id")
        if product_id:
            d["product_id"] = product_id
            number = collectors.get(str(product_id)) or tcgmarketplace._fetch_printing_number(product_id)
            if number:
                d["collector"] = collectors[str(product_id)] = number
        return d

    return {
        "order_id": o["order_id"],
        "created_at": created_iso,
        "created_display": o.get("created_date", ""),
        "item_name": item_name,
        "items": [item_dict(i) for i in items],
        "qty": sum(i["quantity"] for i in items),
        "grand_total": float(o.get("grand_total") or 0),
        "amount_to_receive": float(o.get("amount_to_receive") or 0),
        "shipping_method": o.get("shipping_method", ""),
        "pickup_branch": o.get("pickup_branch_name") or o.get("dropoff_branch_name") or "",
        "region": o.get("buyer_region", "SG"),
    }


def fetch_orders(statuses, order_ids=None) -> list[dict]:
    """Our TCGMP orders whose status is in `statuses`, oldest first: the given
    ids, or every order in the notifications plus the ones being followed.
    Raises if any of them can't be read."""
    headers = {"Authorization": tcgmarketplace.get_token()}
    if order_ids is None:
        order_ids = notified_ids(headers) + list(followed(saved_state()))
    raw = [read_order(oid, headers) for oid in dict.fromkeys(order_ids)]
    collectors = {}
    orders = [as_order(o, collectors) for o in raw if o and o.get("status") in statuses]
    return sorted(orders, key=lambda x: x["created_at"] or "")


def fetch_pending() -> list[dict]:
    return fetch_orders({auto_dropoff.PENDING_STATUS})


def sync_to_sheets(passcode, orders, apply, everything=False, closed=False):
    """Runs the Apps Script's tcgmpSync over `orders` and returns its rows
    (apply=False only previews). `everything` says no other order is open, so
    holds for any other are dropped; `closed` that these are finished, so need
    none. It maps created_at → created like the web app."""
    payload = [{"order_id": o["order_id"], "created": o["created_at"], "items": o["items"]} for o in orders]
    return sheets_post(passcode, {"action": "tcgmpSync", "orders": payload, "apply": apply, "all": everything, "closed": closed, "picks": {}}).get("tcgmp") or []


def print_rows(rows):
    for r in rows:
        action = r.get("action", "?")
        line = f"  {r.get('orderId','?')} {r.get('card','?')} qty={r.get('qty')} → {action}"
        if action == "unmatched":
            line += f" ({r.get('why','?')})"
        else:
            line += f" [{r.get('owner','')}]"
        if r.get("problem"):
            line += f" ({r['problem']})"
        if r.get("wrongVersion"):
            line += f" WRONG VERSION: {r['wrongVersion']}"
        print(line)


def problems_in(rows):
    """{order line: what's wrong} for the lines that need a person."""
    found = {}
    for r in rows:
        why = r.get("wrongVersion") or r.get("problem")
        if r.get("action") == "unmatched":
            why = r.get("why") or "more than one copy fits, pick one on the dashboard"
        if why:
            found[str(r.get("lineKey") or r.get("orderId"))] = f"{r.get('orderId')} {r.get('card')}: {why}"
    return found


def quiet(now):
    return now.hour >= QUIET_FROM or now.hour < QUIET_UNTIL


def tell_about(problems, told, now=None):
    """Telegrams new problems at once, but not overnight. (The daily message
    repeats unsolved ones.) `told` and the result are {problem: {"why"}}; one
    that couldn't be sent stays untold, so the next run tries again."""
    now = now or datetime.now(SGT)
    told = {k: v for k, v in told.items() if k in problems and isinstance(v, dict)}
    if quiet(now):
        return told

    lines = [k for k in problems if k not in told or told[k]["why"] != problems[k]]
    if lines and telegram_notify.send_message(
            "TCGMP orders that need you:\n" + "\n".join("• " + html.escape(problems[k], quote=False) for k in lines)):
        told.update({k: {"why": problems[k]} for k in lines})
    return told


def send_daily(state, now, problems, listed, statuses, check):
    """The 9am message. `check` runs integrity.py's check. Returns the last day
    it went out."""
    today = now.date().isoformat()
    if now.hour < DAILY_FROM or state.get("daily") == today:
        return state.get("daily")
    sent = telegram_notify.send_message(daily_message.text(now, problems, listed, statuses, check()))
    return today if sent else state.get("daily")


def sheets_post(passcode, payload):
    resp = requests.post(SHEETS_API_URL, data=json.dumps({"passcode": passcode, **payload}), timeout=90)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Apps Script error: {data.get('error')}")
    return data


def check_in():
    """Tells the outside watchdog this run worked. It raises the alarm when
    these stop, whatever the reason."""
    url = os.environ.get("ORDERS_CHECK_IN_URL")
    if url:
        try:
            requests.get(url, timeout=10).raise_for_status()
        except requests.RequestException:
            logger.warning("Couldn't check in with the watchdog")  # the address is a secret


def run(now=None):
    now = now or datetime.now(SGT)
    state = saved_state()
    passcode = os.environ.get("SHEETS_PASSCODE")
    failures, problems = [], {}

    def post(payload):
        return sheets_post(passcode, payload)

    # The sheets being down mustn't stop the dashboard's list being updated.
    listed, sheet_orders, version = {}, [], 0
    if passcode:
        try:
            listed = post({"action": "list"})
            sheet_orders, version = listed.get("orders") or [], listed.get("version") or 0
        except Exception as exc:
            failures.append(f"couldn't read the sheets: {exc}")

    headers = {"Authorization": tcgmarketplace.get_token()}
    following = followed(state)
    finished = set(state.get("finished") or [])
    try:
        notified = notified_ids(headers)
    except (requests.RequestException, ValueError) as exc:
        failures.append(f"couldn't read TCGMP's notifications: {exc}")
        notified = list(finished)
    paid = [o["tcgmp"] for o in auto_dropoff.waiting(sheet_orders)]
    wanted = dict.fromkeys([i for i in notified if i not in finished] + list(following) + paid)

    raw, misses = {}, {}
    for oid in wanted:
        try:
            raw[oid] = read_order(oid, headers)
        except (requests.RequestException, ValueError) as exc:
            misses[oid] = (state.get("misses") or {}).get(oid, 0) + 1
            logger.warning("Couldn't read order %s: %s", oid, exc)
            if misses[oid] >= UNREADABLE_RUNS:
                problems[f"{oid}:read"] = f"{oid}: TCGMP can't show this order. Check it there"
    if wanted and not raw:
        raise RuntimeError("TCGMP couldn't show any of our orders")
    statuses = {oid: o.get("status") for oid, o in raw.items() if o}

    before = {o["order_id"]: o for o in state.get("pending") or []}
    collectors = {str(i["product_id"]): i["collector"] for o in before.values() for i in o.get("items") or []
                  if i.get("product_id") and i.get("collector")}
    pending, late = [], []
    for oid in wanted:
        if statuses.get(oid) == auto_dropoff.PENDING_STATUS:
            pending.append(as_order(raw[oid], collectors))
        elif oid in misses and oid in before:
            pending.append(before[oid])  # still pending as far as we know
        elif oid in following and statuses.get(oid) in auto_dropoff.COMPLETED_STATUSES:
            late.append(as_order(raw[oid], collectors))  # handed over before its copies were assigned
        elif oid in following and oid not in paid and statuses.get(oid, auto_dropoff.CANCELLED_STATUS) != auto_dropoff.CANCELLED_STATUS:
            problems[f"{oid}:status"] = f"{oid}: {auto_dropoff.odd_status(statuses[oid])}"
    pending.sort(key=lambda x: x["created_at"] or "")
    # Orders in a state we don't know might still need their copy.
    unsure = [oid for oid in following if f"{oid}:status" in problems]

    daily = state.get("daily")

    def export(told, still_following):
        OUT.write_text(json.dumps({
            "exported_at": now.isoformat(), "pending": pending, "problems": problems, "told": told,
            "following": still_following, "misses": misses, "daily": daily,
            # Only as far back as the notifications reach.
            "finished": [i for i in notified if i not in still_following and (i in finished or i in statuses)],
        }, indent=2, ensure_ascii=False))

    # Followed until assigned: pending, unreadable, or no luck matching yet.
    first_seen = {o["order_id"]: following.get(o["order_id"]) or o["created_at"] or now.isoformat() for o in pending + late}
    first_seen.update({oid: following[oid] or now.isoformat() for oid in misses if oid in following})
    first_seen.update({oid: following[oid] or now.isoformat() for oid in following if f"{oid}:status" in problems})
    cutoff = (now - timedelta(days=FOLLOW_DAYS)).isoformat()
    first_seen = {oid: at for oid, at in first_seen.items() if at > cutoff or statuses.get(oid) == auto_dropoff.PENDING_STATUS}
    export(state.get("told") or {}, first_seen)
    print(f"Exported {len(pending)} pending TCGMP order(s), following {len(first_seen)}")

    if not passcode:
        logger.info("No SHEETS_PASSCODE — skipping the sheets")
        return
    if version:
        to_sync = pending + late
        exact = version >= EXACT_VERSIONS
        if to_sync or listed.get("holds"):
            try:
                rows = sync_to_sheets(passcode, to_sync, apply=exact, everything=not misses and not unsure)
                print_rows(rows)
                problems.update(problems_in(rows))
                if not exact:
                    problems["script"] = (f"New orders aren't being recorded: the Apps Script is version {version}, "
                                          f"and this needs {EXACT_VERSIONS}. Paste the latest google_apps_script.js")
                stuck = {r.get("orderId") for r in rows if r.get("action") == "unmatched"}
                if exact:
                    first_seen = {oid: at for oid, at in first_seen.items()
                                  if oid not in {o["order_id"] for o in late} or oid in stuck}
            except Exception as exc:
                failures.append(f"couldn't record orders in the sheets: {exc}")
        problems.update(auto_dropoff.update_sheets(sheet_orders, statuses, post, asleep=quiet(now)))

    # The daily message says everything, so on that run nothing goes out twice.
    if version:
        def check():
            if version < integrity.AUDIT_VERSION:
                return []
            try:
                return integrity.check(post, lambda oid: raw.get(oid) or read_order(oid, headers), now)
            except Exception as exc:
                logger.warning("The sheet check failed: %s", exc)
                return [f"The check couldn't run today ({type(exc).__name__})"]

        daily = send_daily(state, now, problems, listed, statuses, check)
    told = {k: {"why": why} for k, why in problems.items()} if daily != state.get("daily") else state.get("told") or {}
    export(tell_about(problems, told, now), first_seen)
    print(f"Done — {len(problems)} thing(s) need a person")
    for why in problems.values():
        print(f"  {why}")
    if failures:
        raise RuntimeError("; ".join(failures))
    check_in()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
