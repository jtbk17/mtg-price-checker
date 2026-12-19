import os
import sqlite3
from pathlib import Path

# Overridable so tests can point at a throwaway file instead of the real
# production database (must be set before this module is first imported).
DB_PATH = Path(os.environ.get("TCG_DB_PATH", Path(__file__).parent / "tcg_prices.db"))

# The canonical 5-tier condition scale used app-wide (search tracking,
# ManaBox import normalization, and the condition picker in the UI).
CONDITIONS = ["Near Mint", "Lightly Played", "Moderately Played", "Heavily Played", "Damaged"]


def condition_slug(condition):
    return (condition or "Near Mint").strip().lower().replace(" ", "-")

SCHEMA = """
CREATE TABLE IF NOT EXISTS watchlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id TEXT NOT NULL,
    card_id TEXT,
    game TEXT,
    name TEXT,
    set_name TEXT,
    set_code TEXT,
    collector_number TEXT,
    condition TEXT,
    printing TEXT,
    tcgplayer_id TEXT,
    image_url TEXT,
    mtgjson_id TEXT,
    cardkingdom_price REAL,
    cardkingdom_buylist_price REAL,
    owner TEXT,
    quantity INTEGER DEFAULT 1,
    purchase_price REAL,
    tcgmarketplace_price REAL,
    tcgmarketplace_wtb_price REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (variant_id, owner)
);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id TEXT NOT NULL,
    price REAL,
    kind TEXT NOT NULL DEFAULT 'market',
    recorded_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_name TEXT,
    set_name TEXT,
    price_before REAL,
    price_now REAL,
    pct_change REAL,
    sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
    telegram_chat_id TEXT,
    telegram_message_id TEXT,
    feedback TEXT,
    feedback_at TEXT
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- news_signals.py: tracks which news articles have already been
-- processed (so a re-run doesn't re-classify/re-alert the same
-- article) and what card-mention signals were found in each.
CREATE TABLE IF NOT EXISTS news_articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE NOT NULL,
    source TEXT,
    title TEXT,
    published_at TEXT,
    seen_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS news_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id INTEGER NOT NULL REFERENCES news_articles(id),
    card_name TEXT NOT NULL,
    signal_type TEXT,
    is_genuine_interest INTEGER,
    telegram_sent_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- market_deal_purchases: tracks the pipeline for deals bought on
-- TheTCGMarketplace to sell to GOG.
-- status: 'purchased' (bought, awaiting pickup) →
--         'picked_up'  (physically have it, ready to sell to GOG) →
--         'sold'       (dropped off and paid by GOG)
CREATE TABLE IF NOT EXISTS market_deal_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    set_name TEXT,
    set_code TEXT,
    collector_number TEXT,
    finish TEXT,
    lang TEXT,
    image_url TEXT,
    purchase_price REAL,
    quantity INTEGER NOT NULL DEFAULT 1,
    gog_cash REAL,
    status TEXT NOT NULL DEFAULT 'purchased',
    intent TEXT,
    refused_quantity INTEGER NOT NULL DEFAULT 0,
    purchased_at TEXT DEFAULT CURRENT_TIMESTAMP,
    picked_up_at TEXT,
    sold_at TEXT
);

-- lot_purchases: bulk buy log at lot level (e.g. "Boxes A-E, $100 total").
CREATE TABLE IF NOT EXISTS lot_purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_date TEXT NOT NULL,
    description TEXT NOT NULL,
    total_cost REAL NOT NULL,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_connection()
    try:
        conn.executescript(SCHEMA)
        existing_columns = {row["name"] for row in conn.execute("PRAGMA table_info(watchlist)")}
        for column, coltype in (
            ("mtgjson_id", "TEXT"),
            ("cardkingdom_price", "REAL"),
            ("cardkingdom_buylist_price", "REAL"),
            ("owner", "TEXT"),
            ("quantity", "INTEGER DEFAULT 1"),
            ("purchase_price", "REAL"),
            ("tcgmarketplace_price", "REAL"),
            # Highest TheTCGMarketplace want-to-buy offer this copy would satisfy.
            ("tcgmarketplace_wtb_price", "REAL"),
            # Our own TheTCGMarketplace listing of this card, if any.
            ("tcgmarketplace_product_id", "TEXT"),
            ("tcgmarketplace_listed_qty", "INTEGER"),
            ("tcgmarketplace_listed_price", "REAL"),
            ("tcgmarketplace_listing_key", "TEXT"),  # see tcgmarketplace.listing_key()
            ("set_code", "TEXT"),
            ("collector_number", "TEXT"),
        ):
            if column not in existing_columns:
                conn.execute(f"ALTER TABLE watchlist ADD COLUMN {column} {coltype}")

        price_history_columns = {row["name"] for row in conn.execute("PRAGMA table_info(price_history)")}
        if "kind" not in price_history_columns:
            conn.execute("ALTER TABLE price_history ADD COLUMN kind TEXT NOT NULL DEFAULT 'market'")
            # The old unique index was (variant_id, recorded_at); a buylist
            # point recorded in the same instant as a market point would
            # collide with it, so it has to be replaced rather than kept
            # alongside the new one.
            conn.execute("DROP INDEX IF EXISTS idx_price_history_variant_time")

        # Created here (not in SCHEMA) so it always runs after the `kind`
        # column above is guaranteed to exist, whether that's from the
        # ALTER TABLE just above or because CREATE TABLE already included
        # it for a brand new database.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_price_history_variant_kind_time "
            "ON price_history (variant_id, kind, recorded_at)"
        )

        # Normalize any pre-existing NULL owners to '' — see the comment in
        # add_to_watchlist() for why NULL doesn't work as the "no owner"
        # sentinel with a UNIQUE(variant_id, owner) constraint.
        conn.execute("UPDATE watchlist SET owner = '' WHERE owner IS NULL")

        # Condition used to be a display-only label (always "Near Mint",
        # never actually used to distinguish anything) — variant_id was
        # just "<scryfall_id>:<finish>". Now that condition is part of a
        # card's tracked identity (so e.g. a Near Mint and a Lightly Played
        # copy of the same printing can be tracked as separate entries),
        # rewrite any old 2-segment variant_id into the new 3-segment
        # "<scryfall_id>:<finish>:<condition-slug>" form, carrying its
        # price_history along by the same rename. Already-migrated (or
        # non-Scryfall-shaped) variant_ids are left alone.
        for row in conn.execute("SELECT id, variant_id, condition FROM watchlist").fetchall():
            old_variant_id = row["variant_id"]
            if old_variant_id.count(":") != 1:
                continue
            new_variant_id = f"{old_variant_id}:{condition_slug(row['condition'])}"
            conn.execute("UPDATE watchlist SET variant_id = ? WHERE id = ?", (new_variant_id, row["id"]))
            conn.execute(
                "UPDATE price_history SET variant_id = ? WHERE variant_id = ?",
                (new_variant_id, old_variant_id),
            )

        table_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='watchlist'"
        ).fetchone()[0]
        if "UNIQUE (variant_id, owner)" not in table_sql:
            # Older databases had a bare UNIQUE(variant_id), which blocks a
            # second owner from tracking the same card+finish. SQLite can't
            # alter a constraint in place, so recreate the table.
            conn.executescript(
                """
                CREATE TABLE watchlist_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    variant_id TEXT NOT NULL,
                    card_id TEXT,
                    game TEXT,
                    name TEXT,
                    set_name TEXT,
                    condition TEXT,
                    printing TEXT,
                    tcgplayer_id TEXT,
                    image_url TEXT,
                    mtgjson_id TEXT,
                    cardkingdom_price REAL,
                    cardkingdom_buylist_price REAL,
                    owner TEXT,
                    quantity INTEGER DEFAULT 1,
                    purchase_price REAL,
                    tcgmarketplace_price REAL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (variant_id, owner)
                );
                INSERT INTO watchlist_new
                    (id, variant_id, card_id, game, name, set_name, condition, printing,
                     tcgplayer_id, image_url, mtgjson_id, cardkingdom_price,
                     cardkingdom_buylist_price, owner, quantity, purchase_price,
                     tcgmarketplace_price, created_at)
                SELECT id, variant_id, card_id, game, name, set_name, condition, printing,
                       tcgplayer_id, image_url, mtgjson_id, cardkingdom_price,
                       cardkingdom_buylist_price, owner, quantity, purchase_price,
                       tcgmarketplace_price, created_at
                FROM watchlist;
                DROP TABLE watchlist;
                ALTER TABLE watchlist_new RENAME TO watchlist;
                """
            )
        deal_columns = {row["name"] for row in conn.execute("PRAGMA table_info(market_deal_purchases)")}
        if "intent" not in deal_columns:
            conn.execute("ALTER TABLE market_deal_purchases ADD COLUMN intent TEXT")
        if "refused_quantity" not in deal_columns:
            conn.execute("ALTER TABLE market_deal_purchases ADD COLUMN refused_quantity INTEGER NOT NULL DEFAULT 0")

        conn.commit()
    finally:
        conn.close()


_WATCHLIST_FIELDS = (
    "variant_id",
    "card_id",
    "game",
    "name",
    "set_name",
    "set_code",
    "collector_number",
    "condition",
    "printing",
    "tcgplayer_id",
    "image_url",
    "mtgjson_id",
    "cardkingdom_price",
    "cardkingdom_buylist_price",
    "owner",
    "purchase_price",
    "tcgmarketplace_price",
    "tcgmarketplace_wtb_price",
)


def add_to_watchlist(card):
    conn = get_connection()
    try:
        # Callers only need to pass the fields they actually have — treat
        # anything else as null rather than crashing on a missing binding.
        # `price` (the initial market price to seed history with) isn't a
        # watchlist column, so it's carried over separately.
        price = card.get("price")
        quantity = card.get("quantity") or 1
        card = {field: card.get(field) for field in _WATCHLIST_FIELDS}
        card["quantity"] = quantity
        card["price"] = price
        # SQL's UNIQUE(variant_id, owner) treats every NULL as distinct
        # from every other NULL, so an untagged card would never actually
        # be deduplicated against itself — a second "track" of the exact
        # same card+finish would silently insert a duplicate row instead
        # of hitting ON CONFLICT. Normalize "no owner" to '' so the
        # constraint (and re-tracking with an updated quantity) works.
        card["owner"] = card.get("owner") or ""
        conn.execute(
            """
            INSERT INTO watchlist (variant_id, card_id, game, name, set_name, set_code, collector_number, condition, printing, tcgplayer_id, image_url, mtgjson_id, cardkingdom_price, cardkingdom_buylist_price, owner, quantity, purchase_price, tcgmarketplace_price, tcgmarketplace_wtb_price)
            VALUES (:variant_id, :card_id, :game, :name, :set_name, :set_code, :collector_number, :condition, :printing, :tcgplayer_id, :image_url, :mtgjson_id, :cardkingdom_price, :cardkingdom_buylist_price, :owner, :quantity, :purchase_price, :tcgmarketplace_price, :tcgmarketplace_wtb_price)
            ON CONFLICT(variant_id, owner) DO UPDATE SET
                quantity = excluded.quantity,
                purchase_price = COALESCE(excluded.purchase_price, watchlist.purchase_price)
            """,
            card,
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM watchlist WHERE variant_id = ? AND owner IS ?",
            (card["variant_id"], card.get("owner")),
        ).fetchone()
        if card.get("price") is not None:
            record_price(row["variant_id"], card["price"], kind="market")
        if card.get("cardkingdom_buylist_price") is not None:
            record_price(row["variant_id"], card["cardkingdom_buylist_price"], kind="buylist")
        return dict(row)
    finally:
        conn.close()


def add_copies(watchlist_id, added_quantity, added_purchase_price):
    """Add more copies of an already-tracked card, blending the new
    purchase price into a weighted-average cost rather than replacing it
    — unlike add_to_watchlist's re-track path, which intentionally
    overwrites quantity/cost outright (needed for ManaBox re-imports to
    stay idempotent). A row with no price yet contributes nothing to the
    average (rather than as $0), same convention as manabox_import's
    merge logic."""
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM watchlist WHERE id = ?", (watchlist_id,)).fetchone()
        if not row:
            return None

        existing_qty = row["quantity"] or 1
        existing_price = row["purchase_price"]

        total_cost = 0.0
        total_weight = 0
        if existing_price is not None:
            total_cost += existing_price * existing_qty
            total_weight += existing_qty
        if added_purchase_price is not None:
            total_cost += added_purchase_price * added_quantity
            total_weight += added_quantity
        new_price = total_cost / total_weight if total_weight else None

        conn.execute(
            "UPDATE watchlist SET quantity = ?, purchase_price = ? WHERE id = ?",
            (existing_qty + added_quantity, new_price, watchlist_id),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM watchlist WHERE id = ?", (watchlist_id,)).fetchone())
    finally:
        conn.close()


def remove_from_watchlist(watchlist_id, keep_history=False):
    conn = get_connection()
    try:
        row = conn.execute("SELECT variant_id FROM watchlist WHERE id = ?", (watchlist_id,)).fetchone()
        conn.execute("DELETE FROM watchlist WHERE id = ?", (watchlist_id,))
        if row:
            # price_history is keyed by variant alone, so another owner's
            # copy of the same card shares these rows — only drop them
            # once nobody's tracking it anymore.
            still_tracked = conn.execute(
                "SELECT 1 FROM watchlist WHERE variant_id = ? LIMIT 1", (row["variant_id"],)
            ).fetchone()
            if not keep_history and not still_tracked:
                conn.execute("DELETE FROM price_history WHERE variant_id = ?", (row["variant_id"],))
        conn.commit()
    finally:
        conn.close()


def record_price(variant_id, price, kind="market"):
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO price_history (variant_id, price, kind) VALUES (?, ?, ?)",
            (variant_id, price, kind),
        )
        conn.commit()
    finally:
        conn.close()


# Fixed, hardcoded SQL fragments only — `sort` is used purely as a dict key
# to pick one of these, never concatenated into the query itself, so this
# stays injection-safe despite building the ORDER BY with an f-string.
_WATCHLIST_SORTS = {
    "name": "w.name COLLATE NOCASE ASC",
    "price": "latest_price DESC NULLS LAST",
    "value": "(latest_price * w.quantity) DESC NULLS LAST",
    "gain": "((latest_price - w.purchase_price) / w.purchase_price) DESC NULLS LAST",
}


def list_watchlist(owner=None, sort=None):
    conn = get_connection()
    try:
        # latest/previous market price used to live behind a query-per-row
        # loop here — fine at dozens of rows, not at thousands (a 9,478-
        # card watchlist made that 9,478 separate round trips). Correlated
        # subqueries fold it into one query, and the existing
        # (variant_id, kind, recorded_at) index keeps each one an index
        # range scan rather than a table scan.
        where = "WHERE w.owner = ?" if owner else ""
        params = (owner,) if owner else ()
        order_by = _WATCHLIST_SORTS.get(sort, "w.created_at DESC")
        rows = conn.execute(
            f"""
            SELECT w.*,
                (SELECT price FROM price_history
                 WHERE variant_id = w.variant_id AND kind = 'market'
                 ORDER BY recorded_at DESC LIMIT 1) AS latest_price,
                (SELECT price FROM price_history
                 WHERE variant_id = w.variant_id AND kind = 'market'
                 ORDER BY recorded_at DESC LIMIT 1 OFFSET 1) AS previous_price
            FROM watchlist w
            {where}
            ORDER BY {order_by}
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def list_owners():
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT DISTINCT owner FROM watchlist WHERE owner IS NOT NULL AND owner != '' ORDER BY owner"
        ).fetchall()
        return [r["owner"] for r in rows]
    finally:
        conn.close()


def get_history(variant_id, kind="market"):
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT price, recorded_at FROM price_history WHERE variant_id = ? AND kind = ? "
            "ORDER BY recorded_at ASC",
            (variant_id, kind),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_watchlist_item(watchlist_id):
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM watchlist WHERE id = ?", (watchlist_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_mtgjson_id(variant_id, mtgjson_id):
    """Corrects a previously-stored mtgjson_id — needed because some
    split/adventure/DFC cards have their Card Kingdom price data attached
    to a different MTGJSON uuid than the one they were originally
    crosswalked to (see mtgjson_crosswalk.py), and which uuid that is can
    change from one day's price feed to the next."""
    conn = get_connection()
    try:
        conn.execute("UPDATE watchlist SET mtgjson_id = ? WHERE variant_id = ?", (mtgjson_id, variant_id))
        conn.commit()
    finally:
        conn.close()


def update_cardkingdom_price(variant_id, market_price, buylist_price):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE watchlist SET cardkingdom_price = ?, cardkingdom_buylist_price = ? WHERE variant_id = ?",
            (market_price, buylist_price, variant_id),
        )
        conn.commit()
    finally:
        conn.close()


def update_tcgmarketplace_listing(variant_id, product_id, listed_qty, listed_price, listing_key=None):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE watchlist SET tcgmarketplace_product_id = ?, tcgmarketplace_listed_qty = ?, "
            "tcgmarketplace_listed_price = ?, tcgmarketplace_listing_key = ? WHERE variant_id = ?",
            (product_id, listed_qty, listed_price, listing_key, variant_id),
        )
        conn.commit()
    finally:
        conn.close()


def update_tcgmarketplace_wtb_price(variant_id, price):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE watchlist SET tcgmarketplace_wtb_price = ? WHERE variant_id = ?",
            (price, variant_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_quantity(watchlist_id, quantity):
    conn = get_connection()
    try:
        conn.execute("UPDATE watchlist SET quantity = ? WHERE id = ?", (quantity, watchlist_id))
        conn.commit()
    finally:
        conn.close()


def update_tcgmarketplace_price(variant_id, price):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE watchlist SET tcgmarketplace_price = ? WHERE variant_id = ?",
            (price, variant_id),
        )
        conn.commit()
    finally:
        conn.close()


def update_image_url(variant_id, image_url):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE watchlist SET image_url = ? WHERE variant_id = ?",
            (image_url, variant_id),
        )
        conn.commit()
    finally:
        conn.close()


def record_recommendation(card_name, set_name, price_before, price_now, pct_change):
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO recommendations (card_name, set_name, price_before, price_now, pct_change)
            VALUES (?, ?, ?, ?, ?)
            """,
            (card_name, set_name, price_before, price_now, pct_change),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def set_recommendation_telegram_info(rec_id, chat_id, message_id):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE recommendations SET telegram_chat_id = ?, telegram_message_id = ? WHERE id = ?",
            (str(chat_id), str(message_id), rec_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_recommendation_feedback(rec_id, feedback):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE recommendations SET feedback = ?, feedback_at = CURRENT_TIMESTAMP WHERE id = ?",
            (feedback, rec_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_recommendation(rec_id):
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM recommendations WHERE id = ?", (rec_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_recent_recommendations(limit=50):
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM recommendations ORDER BY sent_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_labeled_recommendations():
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT card_name, price_before, price_now, pct_change, sent_at, feedback "
            "FROM recommendations WHERE feedback IS NOT NULL"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_state(key, default=None):
    conn = get_connection()
    try:
        row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def set_state(key, value):
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO app_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


def already_ran_today(key):
    """True if mark_ran_today(key) was already called today — lets a
    once-daily action (like sending Telegram alerts) stay safe to re-run
    if a CI retry replays the whole pipeline after a git conflict, without
    sending duplicate notifications."""
    from datetime import date

    return get_state(key) == date.today().isoformat()


def mark_ran_today(key):
    from datetime import date

    set_state(key, date.today().isoformat())


def record_article_if_new(url, source, title, published_at):
    """Inserts a news article and returns its id, or returns None if this
    URL was already recorded (by an earlier run) — the caller's signal
    on whether to bother processing it further."""
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO news_articles (url, source, title, published_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(url) DO NOTHING",
            (url, source, title, published_at),
        )
        conn.commit()
        return cur.lastrowid if cur.rowcount else None
    finally:
        conn.close()


def record_news_signal(article_id, card_name, signal_type, is_genuine_interest):
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO news_signals (article_id, card_name, signal_type, is_genuine_interest) "
            "VALUES (?, ?, ?, ?)",
            (article_id, card_name, signal_type, int(bool(is_genuine_interest))),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def mark_news_signal_sent(signal_id):
    """Marks a news_signals row as having gone out in an early-warning
    Telegram message (news_signals.send_early_warnings) — used by
    had_recent_early_warning() to dedupe: the same real event covered by
    multiple articles over several nights (confirmed live: one Secret
    Lair drop was covered by 3 separate articles) shouldn't re-alert on
    the same (card, signal_type) combo each time."""
    conn = get_connection()
    try:
        conn.execute("UPDATE news_signals SET telegram_sent_at = CURRENT_TIMESTAMP WHERE id = ?", (signal_id,))
        conn.commit()
    finally:
        conn.close()


def had_recent_early_warning(card_name, signal_type, window_days=7):
    """Whether an early-warning message already went out for this exact
    (card_name, signal_type) combo within the last `window_days`."""
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT 1 FROM news_signals
            WHERE card_name = ? AND signal_type = ? AND telegram_sent_at IS NOT NULL
              AND datetime(telegram_sent_at) > datetime('now', '-' || ? || ' days')
            LIMIT 1
            """,
            (card_name, signal_type, window_days),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def add_market_deal_purchase(data):
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO market_deal_purchases
                (name, set_name, set_code, collector_number, finish, lang, image_url,
                 purchase_price, quantity, gog_cash, status)
            VALUES (:name, :set_name, :set_code, :collector_number, :finish, :lang, :image_url,
                    :purchase_price, :quantity, :gog_cash, 'purchased')
            """,
            data,
        )
        conn.commit()
        row = conn.execute("SELECT * FROM market_deal_purchases WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def list_market_deal_purchases(include_sold=False):
    conn = get_connection()
    try:
        if include_sold:
            rows = conn.execute(
                "SELECT * FROM market_deal_purchases ORDER BY purchased_at DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM market_deal_purchases WHERE status != 'sold' ORDER BY purchased_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_market_deal_purchase(purchase_id):
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM market_deal_purchases WHERE id = ?", (purchase_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_market_deal_purchase_status(purchase_id, status):
    conn = get_connection()
    try:
        if status == "picked_up":
            conn.execute(
                "UPDATE market_deal_purchases SET status = 'picked_up', picked_up_at = CURRENT_TIMESTAMP WHERE id = ?",
                (purchase_id,),
            )
        elif status == "sold":
            conn.execute(
                "UPDATE market_deal_purchases SET status = 'sold', sold_at = CURRENT_TIMESTAMP WHERE id = ?",
                (purchase_id,),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM market_deal_purchases WHERE id = ?", (purchase_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def mark_market_deal_sold(purchase_id, refused_quantity=0):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE market_deal_purchases SET status = 'sold', sold_at = CURRENT_TIMESTAMP, "
            "refused_quantity = ? WHERE id = ?",
            (max(0, int(refused_quantity)), purchase_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM market_deal_purchases WHERE id = ?", (purchase_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_market_deal_purchase_finish(purchase_id, finish):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE market_deal_purchases SET finish = ? WHERE id = ?",
            (finish, purchase_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM market_deal_purchases WHERE id = ?", (purchase_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_market_deal_purchase_intent(purchase_id, intent):
    """Set intent to 'sell_gog', 'hold', or None to clear."""
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE market_deal_purchases SET intent = ? WHERE id = ?",
            (intent, purchase_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM market_deal_purchases WHERE id = ?", (purchase_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def delete_market_deal_purchase(purchase_id):
    conn = get_connection()
    try:
        conn.execute("DELETE FROM market_deal_purchases WHERE id = ?", (purchase_id,))
        conn.commit()
    finally:
        conn.close()


def add_lot_purchase(data):
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO lot_purchases (purchase_date, description, total_cost, notes) "
            "VALUES (:purchase_date, :description, :total_cost, :notes)",
            data,
        )
        conn.commit()
        row = conn.execute("SELECT * FROM lot_purchases WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def list_lot_purchases():
    conn = get_connection()
    try:
        rows = conn.execute("SELECT * FROM lot_purchases ORDER BY purchase_date DESC, created_at DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_lot_purchase(lot_id):
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM lot_purchases WHERE id = ?", (lot_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def delete_lot_purchase(lot_id):
    conn = get_connection()
    try:
        conn.execute("DELETE FROM lot_purchases WHERE id = ?", (lot_id,))
        conn.commit()
    finally:
        conn.close()


def had_recent_news_signal(card_name, before_timestamp, window_days=60, signal_types=None):
    """Whether a genuine news signal (news_signals.py) was recorded for
    this card within `window_days` before `before_timestamp` — used by
    recommender.py as a predictive feature, not an alert. The window
    matches what was validated by backtesting real historical movers
    against a control group of non-movers: movers were about 4x more
    likely to have this kind of prior coverage (70% vs 18% in that
    test). Uses the article's actual publish date when known, falling
    back to when this app first saw it.

    `signal_types`, if given, restricts the match to those specific
    signal_type values — recommender.py uses this to keep "validation"
    coverage (price_movement, deck_tech_feature, combo_discovery — tends
    to appear alongside or after a move, confirming it) and "leading"
    coverage (spoiler_preview, banned_restricted, reprint_announcement —
    tends to precede a move and hint at future direction) as separate
    features, since conflating them into one flat signal risks teaching
    the model the wrong thing for a type like reprint_announcement,
    which usually predicts a price *drop* (more supply), not a rise."""
    conn = get_connection()
    try:
        query = """
            SELECT 1 FROM news_signals ns
            JOIN news_articles na ON na.id = ns.article_id
            WHERE ns.card_name = ?
              AND ns.is_genuine_interest = 1
              AND datetime(COALESCE(na.published_at, na.seen_at)) <= datetime(?)
              AND datetime(COALESCE(na.published_at, na.seen_at)) > datetime(?, '-' || ? || ' days')
        """
        params = [card_name, before_timestamp, before_timestamp, window_days]
        if signal_types:
            query += f" AND ns.signal_type IN ({','.join('?' * len(signal_types))})"
            params.extend(signal_types)
        query += " LIMIT 1"
        row = conn.execute(query, params).fetchone()
        return row is not None
    finally:
        conn.close()
