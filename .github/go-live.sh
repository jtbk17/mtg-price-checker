#!/usr/bin/env bash
# Puts the checked-out branch on main, which is what runs, but only if the Smoke
# tests passed on GitHub for exactly this commit. Changes go live this way only.
#   bash .github/go-live.sh
set -euo pipefail
sha=$(git rev-parse HEAD)
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "Commit your changes first" >&2; exit 1; }
result=$(gh run list --workflow tests.yml --commit "$sha" --limit 1 --json status,conclusion --jq '.[0] | "\(.status) \(.conclusion)"')
if [ "$result" != "completed success" ]; then
  echo "Not going live: the tests for ${sha:0:8} say '${result:-nothing yet}'. Push the branch and wait for them to pass." >&2
  exit 1
fi
# The order and price jobs commit to main every few minutes.
for attempt in 1 2 3 4; do
  git fetch -q origin main
  git merge -q origin/main -m "Merge main"
  if git push -q origin HEAD:main; then echo "Live"; exit 0; fi
  sleep "$attempt"
done
echo "Could not push to main" >&2
exit 1
