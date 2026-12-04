#!/usr/bin/env bash
# `gh release download data "$@"`, retried. Replacing a release asset
# (`gh release upload --clobber`) deletes it before uploading the new one,
# so for a few seconds there is nothing to download - e.g. while the sheet
# sync, which doesn't share the other jobs' queue, saves tcg_prices.db.
for attempt in 1 2 3 4 5 6; do
  gh release download data "$@" --clobber && exit 0
  if [ "$attempt" != 6 ]; then
    echo "Download failed (attempt $attempt of 6) - retrying in 15s" >&2
    sleep 15
  fi
done
exit 1
