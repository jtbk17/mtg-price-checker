"""One-off, 27 Dec 2026: confirms the pulls on paid lines TCGMP shows as handed
over (statuses 2, 7 and 9 only), as the owner asked. --apply writes."""

import os
import sys

import auto_tcgmp_sync as sync
import tcgmarketplace

EXPECTED = 46
LEAVE = {"SG0000614072"}


def main():
    apply = "--apply" in sys.argv
    post = lambda payload: sync.sheets_post(os.environ["SHEETS_PASSCODE"], payload)
    orders = [o for o in post({"action": "list"})["orders"]
              if o["status"] == "Paid" and o.get("tcgmp") and not o.get("pulledOn") and o["tcgmp"] not in LEAVE]
    headers = {"Authorization": tcgmarketplace.get_token()}
    status = {oid: (sync.read_order(oid, headers) or {}).get("status") for oid in sorted({o["tcgmp"] for o in orders})}
    todo = [o for o in orders if status[o["tcgmp"]] in {2, 7, 9}]
    for o in todo:
        print(f"{o['tcgmp']} status {status[o['tcgmp']]} {o['owner']} {o['name']} x{o['qty']} from {[(p.get('pullOwner') or o['owner'], p['location'], p['row'], p['qty']) for p in o['pulls']]} short={o.get('short')}")
    print(f"{len(todo)} line(s), expected {EXPECTED}")
    if len(todo) != EXPECTED or any(o.get("short") or not o["pulls"] for o in todo):
        sys.exit("Not what was approved, so nothing was changed")
    if not apply:
        return
    failed = 0
    for o in todo:
        try:
            post({"action": "confirmPull", "owner": o["owner"], "id": o["id"], "rid": f"handed-over-{o['id']}"})
            print(f"confirmed {o['tcgmp']} {o['name']}")
        except Exception as exc:
            failed += 1
            print(f"NOT confirmed {o['tcgmp']} {o['name']}: {exc}")
    print(f"{len(todo) - failed} confirmed, {failed} failed")


if __name__ == "__main__":
    main()
