"""How many copies are really free to sell.

A sold card stays in the sheet's stock count until its pull is confirmed, and
Joel's and Shared's copies of a card share one TCGMP listing. So "quantity
minus what's listed" isn't enough: this also takes off copies promised to open
orders, and counts both owners against the one listing.
"""

import os
import re
from collections import defaultdict
from datetime import datetime, timedelta

import tcgmarketplace

FINISHES = {"Normal": "normal", "Foil": "foil", "Etched Foil": "etched"}
# Pulls confirmed this close to the watchlist snapshot may not be in it yet.
SNAPSHOT_LAG = timedelta(minutes=10)


def _when(text):
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else None


def _front(name):
    return str(name or "").split(" // ")[0].strip().lower()


def order_line(item):
    """(set code, collector number, foil, front name) of a TCGMP order line."""
    m = re.match(r"^\[([^\]]+)\]\s*(.*?)(?:\s*\([^)]+\))*$", str(item.get("name") or "").strip())
    return (m[1].lower() if m else "", str(item.get("collector") or "").lower(),
            str(item.get("foil") or "0") != "0", _front(m[2] if m else item.get("name")))


def _condition(text):
    """A condition as TCGMP's grade; "" if it isn't said, which holds a copy in
    every condition until it is."""
    return (tcgmarketplace.condition_code(text) or str(text)) if text else ""


class Stock:
    def __init__(self, items, sheet_orders=(), pending=(), generated_at=None, holds=()):
        self.items = items
        self.by_key = defaultdict(list)
        for i in items:
            if i.get("tcgmarketplace_listing_key"):
                self.by_key[i["tcgmarketplace_listing_key"]].append(i)
        self.reserved = defaultdict(int)  # (owner, card id, finish, condition) -> copies
        self.reserved_any = defaultdict(int)  # (card id, finish, condition) -> copies
        self.reserved_unlinked = defaultdict(int)  # (set, number, foil, condition) -> copies
        snapshot = _when(generated_at)
        for o in sheet_orders:
            if o.get("status") == "Cancelled":
                continue
            pulled = _when(o.get("pulledOn"))
            if o.get("status") == "Sold" and not pulled:
                continue
            if pulled and snapshot and pulled < snapshot - SNAPSHOT_LAG:
                continue  # already out of the snapshot's quantity
            sold_as = _condition(o.get("condition"))
            if o.get("status") == "Paid" and o.get("short"):  # a copy still to find: either owner's can fill it
                self.reserved_any[(o["scryfallId"], o["finish"], sold_as)] += o["short"]
            if o.get("status") == "Awaiting payment":
                self.reserved[(o["owner"], o["scryfallId"], o["finish"], sold_as)] += o.get("qty") or 0
            for p in o.get("pulls") or []:
                self.reserved[(p.get("pullOwner") or o["owner"], o["scryfallId"], o["finish"], _condition(p.get("condition")) or sold_as)] += p["qty"]
        # Orders TCGMP has but the sheets don't yet.
        linked = defaultdict(list)
        for o in sheet_orders:
            if o.get("tcgmp"):
                linked[o["tcgmp"]].append((_front(o.get("name")), o.get("finish") != "normal", o.get("qty")))
        for order in pending:
            left = linked[order["order_id"]]
            for line in order.get("items") or []:
                set_code, number, foil, name = order_line(line)
                qty = int(line.get("quantity") or 1)
                if (name, foil, qty) in left:
                    left.remove((name, foil, qty))
                else:
                    self.reserved_unlinked[(set_code, number, foil, _condition(line.get("condition")))] += qty

        # Versions the Apps Script holds for orders with no copy yet, including
        # ones already handed over, which `pending` no longer has.
        counted = {order["order_id"] for order in pending}
        for h in holds:
            if h["order"] not in counted:
                self.reserved_unlinked[(h["set"], h["collector"], bool(h.get("foil")), _condition(h.get("condition")))] += h["qty"]

    def _unlinked(self, item):
        version = (str(item.get("set_code") or "").lower(), str(item.get("collector_number") or "").lower(),
                   item.get("printing", "Normal") != "Normal")
        card = (item.get("card_id"), FINISHES.get(item.get("printing", "Normal")))
        return sum(self.reserved_unlinked[version + (c,)] + self.reserved_any[card + (c,)] for c in self._conditions(item))

    def _reserved(self, item):
        card = (item.get("owner"), item.get("card_id"), FINISHES.get(item.get("printing", "Normal")))
        return sum(self.reserved[card + (c,)] for c in self._conditions(item))

    @staticmethod
    def _conditions(item):
        """The sales that take from this card's copies: its condition's, and those that don't say."""
        return _condition(item.get("condition") or "Near Mint"), ""

    def free(self, item, keep=0):
        """Copies of this owner's card that aren't promised to anyone."""
        return max(0, (item.get("quantity") or 0) - keep - self._reserved(item) - self._unlinked(item))

    def free_for_key(self, key, item=None, keep_one=()):
        """The same across every owner whose copies go on this listing."""
        items = self.by_key.get(key) or ([item] if item else [])
        total, seen = 0, set()
        for i in items:
            total += (i.get("quantity") or 0) - (1 if i.get("owner") in keep_one and i.get("quantity") else 0)
            held = (i.get("owner"), i.get("card_id"), i.get("printing"))
            if held not in seen:
                seen.add(held)
                total -= self._reserved(i)
        return max(0, total - max((self._unlinked(i) for i in items), default=0))

    def mixed_versions(self, key):
        """Two different printings tied to one TCGMP product: one is wrong."""
        return len({(i.get("set_code"), i.get("collector_number"), i.get("printing"))
                    for i in self.by_key.get(key, [])}) > 1


def load(data):
    """Stock for watchlist.json's `data`, with open orders read live from the
    sheets and TCGMP. Raises if either can't be read: listing without knowing
    what's sold is how a sold card gets listed again."""
    import auto_tcgmp_sync

    passcode = os.environ.get("SHEETS_PASSCODE")
    if not passcode:
        raise RuntimeError("SHEETS_PASSCODE is not set, so open orders can't be checked")
    pending = auto_tcgmp_sync.fetch_pending()
    listed = auto_tcgmp_sync.sheets_post(passcode, {"action": "list"})
    return Stock(data.get("items", []), listed["orders"], pending, data.get("generated_at"), listed.get("holds") or [])
