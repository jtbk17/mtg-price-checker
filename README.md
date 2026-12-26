# MTG Opportunity

Personal Magic: The Gathering collection management and selling tool. Tracks
inventory across owners and boxes, manages TCGMP listings, records sales, and
surfaces deals — all from a GitHub Pages dashboard backed by a Google Apps
Script web app.

## Overview

```
Google Sheets ←→ Apps Script web app ←→ GitHub Pages dashboard
                                     ←→ GitHub Actions workflows
Cloudflare Worker ←→ Telegram bot (@MTGopportunitybot)
TCGMP API ←→ tcgmarketplace.py (list, delist, orders)
```

## Dashboard (docs/index.html)

GitHub Pages static page — no server, reads JSON files and calls the Apps
Script endpoint. Sections:

- **Sell plan** — cards recommended for listing, with 1-click List / Keep / Delist buttons
- **Market deals** — CK buylist ≥ GOG Cash value; auction snipes
- **Watchlist** — price history for tracked cards (Card Kingdom market + buylist)
- **Marketplace** — live TCGMP listings, undercut alerts, foil/finish flip
- **Orders** — TCGMP paid orders to pull and drop off; copy picker for ambiguous matches
- **Card intake** — log a ManaBox CSV batch to a box slot
- **Decks** — track cards checked out into decks

## Apps Script (google_apps_script.js)

Google Apps Script web app (deployed as a URL — not committed secrets). Owns
all writes to the Google Sheet (inventory, orders, listings). Actions called by
the dashboard:

- `list` / `delist` / `changeFinish` — record listing state changes
- `tcgmpSync` — match TCGMP paid orders to inventory copies; supports a copy
  picker (`userPicks`) for ambiguous multi-copy matches
- `intake` / `intakeDeck` / `returnDeck` — card intake and deck management
- `keepCard`, `sellPlan`, `watchlist`, `marketDeals`, `auctionDeals`

Redeploy after any change: paste `google_apps_script.js` into the Apps Script
editor and deploy as a **new version of the existing deployment** (URL must not
change). Current version: `VERSION = 17`.

## Telegram bot (@MTGopportunitybot)

Cloudflare Worker handles the webhook. Features:

- Share a ManaBox CSV → bot asks Shared/Joel, logs to next box slot, supports Undo
- Sold / Not-a-sale inline buttons on listing-drop alerts
- Swap a single card in a deck
- Card intake commands

## Cloudflare Worker (cloudflare_worker.js)

Runs scheduled jobs (every 5 minutes, hourly and nightly) and handles the
Telegram webhook. Dispatches GitHub Actions workflows via the GitHub API.
Deploy via the Cloudflare dashboard. Worker secrets: `GITHUB_TOKEN`,
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `SHEETS_PASSCODE`,
`TELEGRAM_CHAT_ID`, `GITHUB_REPO`.

## GitHub Actions workflows

| Workflow | Trigger | What it does |
|---|---|---|
| `auction-deals.yml` | Every 5 min (Cloudflare cron) | Find auctions below GOG Cash value; record new TCGMP orders; mark drop-offs |
| `sheet-sync.yml` | Every 5 min (Cloudflare cron) | Sync both inventory sheets → database and `docs/watchlist.json`, if either changed |
| `sync-listings.yml` | Every 15 min (GitHub cron) | Snapshot live TCGMP listings into `docs/my_listings.json` |
| `refresh-marketplace.yml` | Hourly except 10pm SGT (Cloudflare cron) | Refresh TCGMP prices, market deals and live listings |
| `relist-undercut.yml` | Every 6 hours (GitHub cron) | Reprice listings, down when undercut or up when there's room |
| `nightly-refresh.yml` | 10pm SGT (Cloudflare cron) | Sync both sheets; refresh CK prices, movers, deals, news and the CK ship plan; send Telegram alerts; then list unlisted cards for each owner whose sheet synced |
| `weekly-backup.yml` | Sundays 11:30am SGT | Back up the SQLite databases (newest four weeks kept) |
| `list-card.yml` | Dashboard button | List one card on TCGMP |
| `keep-card.yml` | Dashboard button | Delist + flag a card as kept |
| `change-finish.yml` | Dashboard button | Take down old-finish listing when flipping foil/non-foil |
| `telegram-webhook-feedback.yml` | Telegram button (via the Worker) | Record Good pick / False positive feedback |
| `list-batch.yml` | Manual | List or repair a saved batch |
| `delist-review.yml` | Manual | Delist (or relist) doubtful listings |
| `sync-completed-orders.yml` | Manual | Record completed TCGMP sales the 5-minute sync missed; previews unless `dry_run` is `false` |
| `check-order-status.yml` | Manual | Print the status of every TCGMP order |
| `market-alerts.yml` | Manual | Mark drop-offs, then send the nightly alerts and reminders |
| `telegram-check.yml` | Manual | Print Telegram webhook status |
| `tests.yml` | Push to `main` that changes code | Smoke tests + e2e Playwright orders tests |

Cloudflare-started jobs also have a GitHub schedule as a backup, which often
runs late.

## Data storage

- **Google Sheet** — primary inventory: cards, owners, locations, listings, orders, decks
- **SQLite DB** (`tcg_prices.db`) — watchlist + CK price history; stored as a
  GitHub Release asset (`data` release), not committed to git
- **All-cards history** (`all_cards_<year>.db`) — daily CK price snapshot for
  every card (~85k+); also a Release asset, new file each calendar year
- **`docs/*.json`** — JSON snapshots committed to git for the dashboard:
  `watchlist.json`, `movers.json`, `my_listings.json`, `tcgmp_orders.json`,
  `deals.json`, `auctions.json`, `listing_sales.json`, `alerts.json`,
  `keep_flags.json`

## Local scripts

- `app.py` — Flask local app for searching cards and managing the watchlist
- `tcgmarketplace.py` — TCGMP API client (list, delist, orders, prices)
- `list_on_tcgmp.py` / `list_one_card.py` / `list_batch.py` — listing helpers
- `delist_all.py` / `delist_joel.py` / `delist_review.py` — delist helpers
- `auto_tcgmp_sync.py` — record pending TCGMP orders in the sheets
- `auto_dropoff.py` — mark dropped-off TCGMP orders as sold
- `sync_completed_orders.py` — record completed sales the sync missed
- `relist_undercut.py` — reprice listings
- `sheet_sync.py` / `sheet_sync_job.py` — Google Sheet → watchlist sync
- `change_finish.py` — take down an old-finish listing (foil ↔ non-foil flip)
- `refresh_job.py` — nightly price refresh + snapshot export
- `refresh_marketplace.py` — hourly marketplace snapshot
- `all_cards_history.py` — full-catalog daily snapshot + movers
- `manabox_import.py` — bulk-import a ManaBox CSV into the watchlist
- `market_deals.py` / `auction_deals.py` — deal-finding logic
- `cardkingdom.py` — CK market/buylist prices via MTGJSON
- `scryfall.py` — card search + images
- `db.py` — SQLite schema and queries
- `release_sync.py` — compare-and-swap sync of DB against GitHub Release asset

## Running the local app

```
py -m pip install -r requirements.txt
py app.py
```

Open http://127.0.0.1:5000 to search and manage the watchlist.

## When something goes wrong

- **Alerts:** a job that keeps failing sends one Telegram message (`failure_alert.py`). To hear when nothing runs at
  all, create a check at a service such as healthchecks.io and save its address as the secret `ORDERS_CHECK_IN_URL`;
  each good order run pings it.
- **Restoring a sheet:** the nightly job copies both owners' Inventory and Orders tabs into private spreadsheets called
  "Backups of ...'s inventory" (last 14 days). Open the dated tab, copy its cells and paste them into the original tab.
  Don't swap in the backup tab itself: the jobs read the original spreadsheet and tab.
- **Pausing listing:** the repository variable `AUTO_LISTING` must be `on` for any job to list a card. The dashboard's
  buttons are hidden separately, by `LISTING_PAUSED` in `docs/index.html`.
