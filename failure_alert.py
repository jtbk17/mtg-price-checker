"""Telegrams once when a workflow has failed --after times in a row, run by the
workflow's own alert job. Later failures of the same streak stay quiet.

Usage: python failure_alert.py --after 3 "What it means for the owner"
"""

import argparse
import html
import json
import os
import subprocess
import sys

import telegram_notify

FAILED = ("failure", "timed_out")


def should_alert(earlier, after):
    """`earlier` is the previous finished runs' results, newest first."""
    streak = 1  # this run
    for result in earlier:
        if result not in FAILED:
            break
        streak += 1
    return streak == after


def earlier_results():
    env = os.environ
    out = subprocess.run(
        ["gh", "run", "list", "-R", env["GITHUB_REPOSITORY"], "--workflow", env["GITHUB_WORKFLOW"], "--branch",
         env["GITHUB_REF_NAME"], "--status", "completed", "--limit", "20", "--json", "databaseId,conclusion"],
        capture_output=True, text=True, check=True, timeout=60).stdout
    # Cancelled or skipped runs say nothing either way.
    return [r["conclusion"] for r in json.loads(out)
            if str(r["databaseId"]) != env["GITHUB_RUN_ID"] and r["conclusion"] in (*FAILED, "success")]


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--after", type=int, default=1)
    parser.add_argument("message")
    args = parser.parse_args(argv)
    try:
        alert = args.after == 1 or should_alert(earlier_results(), args.after)
    except Exception as exc:
        print(f"Couldn't read the earlier runs, so alerting anyway: {exc}")
        alert = True
    if not alert:
        print("Not this time")
        return
    env = os.environ
    url = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    if not telegram_notify.send_message(f"⚠️ {html.escape(args.message, quote=False)}\n{url}"):
        sys.exit("The alert couldn't be sent")


if __name__ == "__main__":
    main()
