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
change). Current version: `VERSION = 15`.

## Telegram bot (@MTGopportunitybot)

Cloudflare Worker handles the webhook. Features:

- Share a ManaBox CSV → bot asks Shared/Joel, logs to next box slot, supports Undo
- Sold / Not-a-sale inline buttons on listing-drop alerts
- Swap a single card in a deck
- Card intake commands

## Cloudflare Worker (cloudflare_worker.js)

Runs scheduled jobs (cron every 30 min, hourly marketplace refresh) and handles
the Telegram webhook. Dispatches GitHub Actions workflows via the GitHub API.
Deploy via the Cloudflare dashboard. Worker secrets: `GITHUB_TOKEN`,
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `SHEETS_PASSCODE`,
`TELEGRAM_CHAT_ID`, `GITHUB_REPO`.

## GitHub Actions workflows

| Workflow | Trigger | What it does |
|---|---|---|
| `nightly-refresh.yml` | Nightly (Cloudflare cron) | Refresh CK prices, movers, watchlist snapshot |
| `refresh-marketplace.yml` | Hourly (Cloudflare cron) | Pull live TCGMP listings + orders into `docs/` |
| `list-card.yml` | Dashboard button | List one card on TCGMP |
| `list-batch.yml` | Dashboard button | List a saved batch |
| `delist-review.yml` | Dashboard button | Delist doubtful listings |
| `change-finish.yml` | Dashboard button | Take down old-finish listing when flipping foil/non-foil |
| `keep-card.yml` | Dashboard button | Delist + flag a card as kept |
| `auction-deals.yml` | Nightly (Cloudflare cron) | Find MTG auction deals below GOG Cash value |
| `sheet-sync.yml` | Nightly | Sync inventory sheet → `docs/` JSON |
| `weekly-backup.yml` | Weekly | Back up the SQLite database |
| `tests.yml` | Every push | Smoke tests + e2e Playwright orders tests |
| `telegram-check.yml` | Manual | Print Telegram webhook status |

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
- `export_orders.py` — export TCGMP paid orders to `docs/tcgmp_orders.json`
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
