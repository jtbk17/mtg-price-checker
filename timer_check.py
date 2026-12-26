"""Telegrams when the Cloudflare Worker's timer has stopped starting the
5-minute order job. Run by timer-check.yml on GitHub's own timer, which is late
but separate. A job that starts and fails has its own alert (failure_alert.py).
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import telegram_notify

STOPPED_AFTER = timedelta(minutes=40)


def last_start():
    """When the order job was last started by anything but GitHub's timer."""
    out = subprocess.run(
        ["gh", "run", "list", "-R", os.environ["GITHUB_REPOSITORY"], "--workflow", "auction-deals.yml",
         "--event", "workflow_dispatch", "--limit", "1", "--json", "createdAt"],
        capture_output=True, text=True, check=True, timeout=60).stdout
    runs = json.loads(out)
    return datetime.fromisoformat(runs[0]["createdAt"].replace("Z", "+00:00")) if runs else None


def main(now=None):
    now = now or datetime.now(timezone.utc)
    last = last_start()
    if last and now - last < STOPPED_AFTER:
        print(f"The timer is working: last start {last:%H:%M} UTC")
        return
    since = f"since {last + timedelta(hours=8):%d %b %H:%M}" if last else "for a long time"
    if not telegram_notify.send_message(
            f"⚠️ The timer that starts your jobs has stopped. The order job hasn't been started {since}, "
            "so new orders may not be reaching the sheets. Check the Cloudflare Worker: its cron triggers, "
            "and whether its GITHUB_TOKEN has expired."):
        sys.exit("The alert couldn't be sent")


if __name__ == "__main__":
    main()
