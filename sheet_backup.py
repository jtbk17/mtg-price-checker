"""Has the Apps Script copy both owners' Inventory and Orders tabs into private
backup spreadsheets (its `backup` action, version 18+). Run nightly by
nightly-refresh.yml; a second run the same day changes nothing."""

import json
import os
import sys

import requests

import auto_tcgmp_sync

BACKUP_VERSION = 18


def main():
    passcode = os.environ.get("SHEETS_PASSCODE")
    if not passcode:
        sys.exit("SHEETS_PASSCODE is not set")
    version = auto_tcgmp_sync.sheets_post(passcode, {"action": "list"}).get("version") or 0
    if version < BACKUP_VERSION:
        sys.exit(f"No backup: the Apps Script is version {version}, this needs {BACKUP_VERSION}")
    # Copying thousands of rows takes longer than the usual request.
    resp = requests.post(auto_tcgmp_sync.SHEETS_API_URL, data=json.dumps({"passcode": passcode, "action": "backup"}), timeout=360)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        sys.exit(f"Backup failed: {data.get('error')}")
    for b in data["backups"]:
        print(f"{b['owner']}: " + ", ".join(f"{tab} {rows - 1} rows" for tab, rows in b["rows"].items()))


if __name__ == "__main__":
    main()
