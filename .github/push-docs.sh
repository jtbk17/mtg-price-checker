#!/usr/bin/env bash
# Commits docs/<name>.json for each name given and pushes, retrying when
# another job pushed meanwhile. The files are regenerated whole each run, so a
# conflict is settled by putting them back on top of whatever landed.
#   push-docs.sh "Commit message" name [name...]
set -euo pipefail
message=$1; shift
git config user.name "github-actions[bot]"
git config user.email "github-actions[bot]@users.noreply.github.com"
out=$(mktemp -d)
for f in "$@"; do if [ -f "docs/$f.json" ]; then cp "docs/$f.json" "$out/"; fi; done
for attempt in 1 2 3 4 5; do
  git fetch -q origin main
  git reset -q --hard origin/main
  for f in "$@"; do if [ -f "$out/$f.json" ]; then cp "$out/$f.json" docs/ && git add "docs/$f.json"; fi; done
  if git diff --cached --quiet; then exit 0; fi
  git commit -q -m "$message"
  if git push -q origin HEAD:main; then exit 0; fi
  sleep "$attempt"
done
echo "Could not push docs after 5 attempts" >&2
exit 1
