"""Basic smoke tests: catch import errors and obvious crashes in the core
modules before they reach production. Not exhaustive — no network calls
(Scryfall/Telegram/GitHub) are made, so this stays fast and doesn't depend
on external services being up. Run with: py -m unittest test_smoke -v

IMPORTANT: TCG_DB_PATH must be set before any of our modules are imported,
since db.py reads it once at import time — this is why it's set at the top
of this file, before the `import db` below.
"""

import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from pathlib import Path
from unittest.mock import MagicMock, patch

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["TCG_DB_PATH"] = _tmp_db.name

import all_cards_history as ach
import db
import manabox_import
import recommender


class DbTests(unittest.TestCase):
    def setUp(self):
        db.init_db()

    def test_watchlist_round_trip(self):
        card = {
            "variant_id": "test-scryfall-id:nonfoil",
            "card_id": "test-scryfall-id",
            "game": "Magic: The Gathering",
            "name": "Test Card",
            "set_name": "Test Set",
            "condition": "Near Mint",
            "printing": "Normal",
            "tcgplayer_id": None,
            "image_url": None,
            "price": 1.23,
            "mtgjson_id": "test-uuid",
            "cardkingdom_price": 1.23,
            "cardkingdom_buylist_price": 0.50,
            "owner": "TestOwner",
        }
        item = db.add_to_watchlist(card)
        self.assertEqual(item["name"], "Test Card")
        self.assertEqual(item["owner"], "TestOwner")

        items = db.list_watchlist(owner="TestOwner")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["latest_price"], 1.23)

        self.assertIn("TestOwner", db.list_owners())

        db.remove_from_watchlist(item["id"])
        self.assertEqual(db.list_watchlist(owner="TestOwner"), [])

    def test_list_watchlist_sort_options(self):
        def make(variant_id, name, price, quantity=1, purchase_price=None):
            item = db.add_to_watchlist(
                {
                    "variant_id": variant_id,
                    "card_id": variant_id,
                    "game": "Magic: The Gathering",
                    "name": name,
                    "set_name": "Test Set",
                    "condition": "Near Mint",
                    "printing": "Normal",
                    "owner": "SortTest",
                    "quantity": quantity,
                    "purchase_price": purchase_price,
                }
            )
            db.record_price(variant_id, price, kind="market")
            return item

        # Zebra: cheap but high quantity (biggest total value); no cost basis.
        # Apple: mid price, halved by a loss (worst gain).
        # Mango: pricier and doubled (best gain).
        make("sort-zebra:nonfoil", "Zebra Card", price=2.0, quantity=100)
        make("sort-apple:nonfoil", "Apple Card", price=5.0, purchase_price=10.0)
        make("sort-mango:nonfoil", "Mango Card", price=20.0, purchase_price=10.0)

        try:
            by_name = [i["name"] for i in db.list_watchlist(owner="SortTest", sort="name")]
            self.assertEqual(by_name, ["Apple Card", "Mango Card", "Zebra Card"])

            by_price = [i["name"] for i in db.list_watchlist(owner="SortTest", sort="price")]
            self.assertEqual(by_price, ["Mango Card", "Apple Card", "Zebra Card"])

            by_value = [i["name"] for i in db.list_watchlist(owner="SortTest", sort="value")]
            self.assertEqual(by_value, ["Zebra Card", "Mango Card", "Apple Card"])  # 100*2=200 tops both

            by_gain = [i["name"] for i in db.list_watchlist(owner="SortTest", sort="gain")]
            # Mango doubled (+100%), Apple halved (-50%); Zebra has no cost
            # basis, so its gain is undefined (NULL) and sinks to the end.
            self.assertEqual(by_gain, ["Mango Card", "Apple Card", "Zebra Card"])
        finally:
            for item in db.list_watchlist(owner="SortTest"):
                db.remove_from_watchlist(item["id"])

    def test_quantity_defaults_and_updates_on_retrack(self):
        card = {
            "variant_id": "qty-test:nonfoil",
            "card_id": "qty-test",
            "game": "Magic: The Gathering",
            "name": "Qty Card",
            "set_name": "Test Set",
            "condition": "Near Mint",
            "printing": "Normal",
            "price": 1.0,
            "cardkingdom_price": 1.0,
            "cardkingdom_buylist_price": 0.4,
            "owner": None,
        }
        item = db.add_to_watchlist(card)
        self.assertEqual(item["quantity"], 1)

        item = db.add_to_watchlist({**card, "quantity": 4})
        self.assertEqual(item["quantity"], 4)
        self.assertEqual(len(db.list_watchlist()), 1)  # still one row, not a duplicate

        db.remove_from_watchlist(item["id"])

    def test_retrack_does_not_wipe_purchase_price(self):
        card = {
            "variant_id": "cost-test:nonfoil",
            "card_id": "cost-test",
            "game": "Magic: The Gathering",
            "name": "Cost Card",
            "set_name": "Test Set",
            "condition": "Near Mint",
            "printing": "Normal",
            "price": 1.0,
            "cardkingdom_price": 1.0,
            "cardkingdom_buylist_price": 0.4,
            "owner": None,
            "purchase_price": 2.50,
        }
        item = db.add_to_watchlist(card)
        self.assertEqual(item["purchase_price"], 2.50)

        # Re-tracking without a purchase price (e.g. just bumping quantity
        # from search) must not silently erase the existing cost basis.
        item = db.add_to_watchlist({**card, "quantity": 3, "purchase_price": None})
        self.assertEqual(item["quantity"], 3)
        self.assertEqual(item["purchase_price"], 2.50)

        # Providing a new purchase price does update it.
        item = db.add_to_watchlist({**card, "purchase_price": 4.00})
        self.assertEqual(item["purchase_price"], 4.00)

        db.remove_from_watchlist(item["id"])

    def test_add_copies_blends_weighted_average_cost(self):
        card = {
            "variant_id": "add-copies-test:nonfoil",
            "card_id": "add-copies-test",
            "game": "Magic: The Gathering",
            "name": "Add Copies Card",
            "set_name": "Test Set",
            "condition": "Near Mint",
            "printing": "Normal",
            "owner": None,
            "quantity": 2,
            "purchase_price": 3.00,
        }
        item = db.add_to_watchlist(card)

        # 2 @ $3 + 1 @ $6 -> 3 copies averaging $4.
        updated = db.add_copies(item["id"], added_quantity=1, added_purchase_price=6.00)
        self.assertEqual(updated["quantity"], 3)
        self.assertAlmostEqual(updated["purchase_price"], 4.00)

        # Adding more with no price given contributes nothing to the
        # average (not treated as $0) — 3 @ $4 + 2 @ unknown still
        # averages to $4 over the priced copies, quantity still grows.
        updated = db.add_copies(item["id"], added_quantity=2, added_purchase_price=None)
        self.assertEqual(updated["quantity"], 5)
        self.assertAlmostEqual(updated["purchase_price"], 4.00)

        self.assertIsNone(db.add_copies(999999, 1, 1.0))  # unknown id

        db.remove_from_watchlist(item["id"])

    def test_market_and_buylist_history_are_independent(self):
        # record_price()'s recorded_at defaults to CURRENT_TIMESTAMP, which
        # only has second-level granularity, so inserting explicit
        # timestamps here (rather than calling record_price() twice in a
        # row for the same kind) avoids a same-second collision making
        # this test timing-dependent.
        variant_id = "history-test:nonfoil"
        conn = db.get_connection()
        conn.executemany(
            "INSERT INTO price_history (variant_id, price, kind, recorded_at) VALUES (?, ?, ?, ?)",
            [
                (variant_id, 5.00, "market", "2026-01-01 00:00:00"),
                (variant_id, 2.00, "buylist", "2026-01-01 00:00:00"),
                (variant_id, 6.00, "market", "2026-01-02 00:00:00"),
            ],
        )
        conn.commit()
        conn.close()

        market = db.get_history(variant_id, kind="market")
        buylist = db.get_history(variant_id, kind="buylist")
        self.assertEqual([h["price"] for h in market], [5.00, 6.00])
        self.assertEqual([h["price"] for h in buylist], [2.00])

    def test_second_owner_can_track_same_card(self):
        base_card = {
            "variant_id": "shared-variant:nonfoil",
            "card_id": "shared",
            "game": "Magic: The Gathering",
            "name": "Shared Card",
            "set_name": "Test Set",
            "condition": "Near Mint",
            "printing": "Normal",
            "tcgplayer_id": None,
            "image_url": None,
            "price": 5.00,
            "mtgjson_id": "shared-uuid",
            "cardkingdom_price": 5.00,
            "cardkingdom_buylist_price": 2.00,
        }
        item_a = db.add_to_watchlist({**base_card, "owner": "Alice"})
        item_b = db.add_to_watchlist({**base_card, "owner": "Bob"})
        self.assertNotEqual(item_a["id"], item_b["id"])
        db.remove_from_watchlist(item_a["id"])
        db.remove_from_watchlist(item_b["id"])

    def test_recommendation_feedback_round_trip(self):
        rec_id = db.record_recommendation("Rec Card", "Rec Set", 1.00, 2.00, 100.0)
        self.assertIsNone(db.get_recommendation(rec_id)["feedback"])

        db.set_recommendation_feedback(rec_id, "good")
        self.assertEqual(db.get_recommendation(rec_id)["feedback"], "good")

        labeled = db.get_labeled_recommendations()
        self.assertTrue(any(r["feedback"] == "good" for r in labeled))

    def test_app_state_round_trip(self):
        self.assertFalse(db.already_ran_today("smoke_test_key"))
        db.mark_ran_today("smoke_test_key")
        self.assertTrue(db.already_ran_today("smoke_test_key"))

    def test_record_article_if_new_dedupes_by_url(self):
        article_id = db.record_article_if_new("https://example.com/a", "Test Site", "A Title", None)
        self.assertIsNotNone(article_id)
        self.assertIsNone(db.record_article_if_new("https://example.com/a", "Test Site", "A Title", None))

    def test_news_signal_round_trip(self):
        article_id = db.record_article_if_new("https://example.com/signal-test", "Test Site", "Title", None)
        signal_id = db.record_news_signal(article_id, "Some Card", "combo_discovery", True)
        self.assertIsNotNone(signal_id)
        conn = db.get_connection()
        row = conn.execute("SELECT card_name, signal_type, is_genuine_interest FROM news_signals WHERE id = ?", (signal_id,)).fetchone()
        conn.close()
        self.assertEqual(row["card_name"], "Some Card")
        self.assertEqual(row["signal_type"], "combo_discovery")
        self.assertEqual(row["is_genuine_interest"], 1)

    def test_had_recent_news_signal_respects_window_and_genuineness(self):
        # Within window + genuine -> True
        article_id = db.record_article_if_new(
            "https://example.com/news-1", "Test Site", "Title", "2026-08-01T00:00:00+00:00"
        )
        db.record_news_signal(article_id, "Windowed Card", "combo_discovery", True)
        self.assertTrue(db.had_recent_news_signal("Windowed Card", "2026-08-30T00:00:00+00:00", window_days=60))

        # Outside the window -> False
        self.assertFalse(db.had_recent_news_signal("Windowed Card", "2026-12-01T00:00:00+00:00", window_days=60))

        # After the cutoff (not yet "prior") -> False
        self.assertFalse(db.had_recent_news_signal("Windowed Card", "2026-07-01T00:00:00+00:00", window_days=60))

        # Not genuine -> False
        article_id2 = db.record_article_if_new(
            "https://example.com/news-2", "Test Site", "Title", "2026-08-01T00:00:00+00:00"
        )
        db.record_news_signal(article_id2, "Routine Card", "routine_mention", False)
        self.assertFalse(db.had_recent_news_signal("Routine Card", "2026-08-30T00:00:00+00:00", window_days=60))

        # Unknown card -> False
        self.assertFalse(db.had_recent_news_signal("Nonexistent Card", "2026-08-30T00:00:00+00:00", window_days=60))

    def test_had_recent_news_signal_filters_by_signal_types(self):
        # recommender.py keeps "validation" and "leading" signal types as
        # separate features (see recommender.py) rather than one flat
        # flag — this is the filter that makes that split possible.
        article_id = db.record_article_if_new(
            "https://example.com/news-type-filter", "Test Site", "Title", "2026-08-01T00:00:00+00:00"
        )
        db.record_news_signal(article_id, "Typed Card", "reprint_announcement", True)

        def cleanup():
            conn = db.get_connection()
            conn.execute("DELETE FROM news_signals WHERE article_id = ?", (article_id,))
            conn.execute("DELETE FROM news_articles WHERE id = ?", (article_id,))
            conn.commit()
            conn.close()

        self.addCleanup(cleanup)  # this is a genuine "reprint_announcement" row — SendEarlyWarningsTests'
        # send_early_warnings() queries ALL of today's genuine leading signals (seen_at is real "now"
        # regardless of the fake published_at above), so a leftover row here would leak into those tests.

        self.assertTrue(
            db.had_recent_news_signal(
                "Typed Card", "2026-08-30T00:00:00+00:00", window_days=60, signal_types=("reprint_announcement",)
            )
        )
        self.assertFalse(
            db.had_recent_news_signal(
                "Typed Card", "2026-08-30T00:00:00+00:00", window_days=60, signal_types=("combo_discovery",)
            )
        )
        # No filter -> matches regardless of type (existing behavior).
        self.assertTrue(db.had_recent_news_signal("Typed Card", "2026-08-30T00:00:00+00:00", window_days=60))

    def test_had_recent_early_warning_tracks_mark_news_signal_sent(self):
        # news_signals.send_early_warnings() uses this pair to avoid
        # re-alerting on the same (card, signal_type) combo when the
        # same real event is covered by a second article on a later
        # night (confirmed live: one Secret Lair drop, 3 articles).
        article_id = db.record_article_if_new(
            "https://example.com/dedup-marker", "Test Site", "Title", None
        )
        signal_id = db.record_news_signal(article_id, "Dedup Card", "reprint_announcement", True)

        def cleanup():
            conn = db.get_connection()
            conn.execute("DELETE FROM news_signals WHERE article_id = ?", (article_id,))
            conn.execute("DELETE FROM news_articles WHERE id = ?", (article_id,))
            conn.commit()
            conn.close()

        self.addCleanup(cleanup)

        self.assertFalse(db.had_recent_early_warning("Dedup Card", "reprint_announcement", window_days=7))

        db.mark_news_signal_sent(signal_id)

        self.assertTrue(db.had_recent_early_warning("Dedup Card", "reprint_announcement", window_days=7))
        # Different signal_type on the same card is a distinct combo — not deduped.
        self.assertFalse(db.had_recent_early_warning("Dedup Card", "banned_restricted", window_days=7))


class RecommenderTests(unittest.TestCase):
    def setUp(self):
        db.init_db()

    def test_no_model_with_insufficient_data(self):
        model = recommender.train()
        self.assertIsNone(model)
        self.assertIsNone(recommender.score(model, 1.0, 10.0))

    def test_trains_once_enough_labeled_examples_exist(self):
        for i in range(recommender.MIN_LABELED_EXAMPLES):
            rec_id = db.record_recommendation(f"Card {i}", "Set", 1.0 + i, 2.0 + i, 50.0)
            db.set_recommendation_feedback(rec_id, "good" if i % 2 == 0 else "bad")

        model = recommender.train()
        self.assertIsNotNone(model)
        score = recommender.score(model, 1.5, 60.0)
        self.assertIsNotNone(score)
        self.assertGreaterEqual(score, 0)
        self.assertLessEqual(score, 100)

    def test_news_signal_presence_is_a_real_feature_in_training(self):
        # Build a dataset where "had a genuine news signal beforehand"
        # perfectly predicts "good pick", with price/pct_change held
        # identical across both groups — isolates the news-signal
        # feature's effect rather than conflating it with price. Uses a
        # dynamically-recent published_at (not a hardcoded date) since
        # recommendations get a real CURRENT_TIMESTAMP sent_at — a fixed
        # past date drifts out of the window as real time passes, which
        # is exactly what silently broke this the first time it ran.
        from datetime import datetime, timedelta, timezone

        recent = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        rec_ids = []
        for i in range(recommender.MIN_LABELED_EXAMPLES):
            with_news = i % 2 == 0
            card_name = f"NewsFeatureCard {i}"
            rec_id = db.record_recommendation(card_name, "Set", 10.0, 15.0, 50.0)
            rec_ids.append(rec_id)
            db.set_recommendation_feedback(rec_id, "good" if with_news else "bad")
            if with_news:
                article_id = db.record_article_if_new(f"https://example.com/nf-{i}", "Test Site", "Title", recent)
                db.record_news_signal(article_id, card_name, "combo_discovery", True)

        def cleanup():
            conn = db.get_connection()
            conn.execute("DELETE FROM recommendations WHERE id IN ({})".format(",".join("?" * len(rec_ids))), rec_ids)
            conn.execute("DELETE FROM news_signals WHERE card_name LIKE 'NewsFeatureCard%'")
            conn.execute("DELETE FROM news_articles WHERE url LIKE 'https://example.com/nf-%'")
            conn.commit()
            conn.close()

        self.addCleanup(cleanup)

        model = recommender.train()
        self.assertIsNotNone(model)

        score_with_news = recommender.score(model, 10.0, 50.0, "NewsFeatureCard 0")  # had a signal
        score_without_news = recommender.score(model, 10.0, 50.0, "Some Other Card")  # no signal recorded

        self.assertGreater(score_with_news, score_without_news)


class AllCardsHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "all_cards_test.db"

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_compute_movers_on_empty_db(self):
        conn = ach._get_connection(self.db_path)
        conn.close()
        movers = ach.compute_movers(self.db_path)
        for key in ("daily_gainers", "daily_losers", "weekly_gainers", "weekly_losers"):
            self.assertEqual(movers[key], [])

    def test_compute_movers_excludes_tokens_and_zero_change(self):
        conn = ach._get_connection(self.db_path)
        today = ach._day_number(__import__("datetime").date.today())

        def add_card(uuid, name, is_token):
            conn.execute(
                "INSERT INTO cards (mtgjson_uuid, name, set_code, is_token) VALUES (?, ?, 'TST', ?)",
                (uuid, name, is_token),
            )
            return conn.execute("SELECT id FROM cards WHERE mtgjson_uuid = ?", (uuid,)).fetchone()[0]

        real_card_id = add_card("real-1", "Real Card", 0)
        token_id = add_card("token-1", "Generic Token", 1)
        unchanged_id = add_card("unchanged-1", "Unchanged Card", 0)

        rows = [
            (real_card_id, today - 1, 100),
            (real_card_id, today, 200),
            (token_id, today - 1, 100),
            (token_id, today, 200),
            (unchanged_id, today - 1, 100),
            (unchanged_id, today, 100),
        ]
        conn.executemany(
            "INSERT INTO price_history (card_id, day, price_cents) VALUES (?, ?, ?)", rows
        )
        conn.commit()
        conn.close()

        movers = ach.compute_movers(self.db_path)
        names = {m["name"] for m in movers["daily_gainers"]}
        self.assertIn("Real Card", names)
        self.assertNotIn("Generic Token", names)
        self.assertNotIn("Unchanged Card", names)

    def test_reconcile_canonical_groups_merges_split_card_rows(self):
        # A split/adventure/DFC card's two per-face rows (see module
        # docstring): each only has data on alternating days, and neither
        # row alone shows a day-over-day change — but the merged series
        # does, and reconcile_canonical_groups is what makes compute_movers
        # see it as one continuous series instead of two gappy ones.
        conn = ach._get_connection(self.db_path)
        today = ach._day_number(__import__("datetime").date.today())

        conn.execute(
            "INSERT INTO cards (mtgjson_uuid, name, set_code, scryfall_id, is_token) "
            "VALUES ('face-a', 'Split Card // Other Half', 'TST', 'shared-sid', 0)"
        )
        conn.execute(
            "INSERT INTO cards (mtgjson_uuid, set_code, scryfall_id) "
            "VALUES ('face-b', 'TST', 'shared-sid')"
        )
        face_a_id = conn.execute("SELECT id FROM cards WHERE mtgjson_uuid = 'face-a'").fetchone()[0]
        face_b_id = conn.execute("SELECT id FROM cards WHERE mtgjson_uuid = 'face-b'").fetchone()[0]
        # face-a carried yesterday's price, face-b carries today's — never
        # both on the same day, matching what the real feed does.
        conn.executemany(
            "INSERT INTO price_history (card_id, day, price_cents) VALUES (?, ?, ?)",
            [(face_a_id, today - 1, 100), (face_b_id, today, 200)],
        )
        conn.commit()
        conn.close()

        ach.reconcile_canonical_groups(self.db_path)

        conn = ach._get_connection(self.db_path)
        canonical = conn.execute("SELECT canonical_card_id FROM cards WHERE id = ?", (face_b_id,)).fetchone()[0]
        self.assertEqual(canonical, face_a_id)
        # The canonical (face-a) row had no name of its own set — wait, it
        # does; check the *other* direction: face-b's row (no name) should
        # not have been promoted to canonical over face-a (which has one).
        name = conn.execute("SELECT name FROM cards WHERE id = ?", (face_a_id,)).fetchone()[0]
        self.assertEqual(name, "Split Card // Other Half")
        conn.close()

        movers = ach.compute_movers(self.db_path)
        names = {m["name"] for m in movers["daily_gainers"]}
        self.assertIn("Split Card // Other Half", names)

    def test_reconcile_canonical_groups_physically_moves_price_history(self):
        # compute_movers()/get_by_uuid() rely on price_history actually
        # being consolidated onto the canonical card_id — not merged at
        # query time (a self-join on a computed grouping column across
        # the full table, which hung for hours at real production scale
        # and got caught before it could do any damage). This locks in
        # that the move is physical, so a regression back to query-time
        # merging would fail loudly here instead of only at scale.
        conn = ach._get_connection(self.db_path)
        conn.execute("INSERT INTO cards (mtgjson_uuid, name, set_code, scryfall_id) VALUES ('face-a', 'X', 'TST', 'sid')")
        conn.execute("INSERT INTO cards (mtgjson_uuid, set_code, scryfall_id) VALUES ('face-b', 'TST', 'sid')")
        face_a_id = conn.execute("SELECT id FROM cards WHERE mtgjson_uuid = 'face-a'").fetchone()[0]
        face_b_id = conn.execute("SELECT id FROM cards WHERE mtgjson_uuid = 'face-b'").fetchone()[0]
        conn.execute("INSERT INTO price_history (card_id, day, price_cents) VALUES (?, 100, 35)", (face_b_id,))
        conn.commit()
        conn.close()

        ach.reconcile_canonical_groups(self.db_path)

        conn = ach._get_connection(self.db_path)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM price_history WHERE card_id = ?", (face_b_id,)).fetchone()[0], 0
        )
        moved = conn.execute("SELECT day, price_cents FROM price_history WHERE card_id = ?", (face_a_id,)).fetchone()
        self.assertEqual(tuple(moved), (100, 35))
        conn.close()

    def test_reconcile_canonical_groups_backfills_canonical_row_labels_from_child(self):
        # If backfill_names() happens to label the *second*-seen (higher
        # id) row first, the canonical (lowest id) row must still end up
        # with real labels — compute_movers() filters on c.name IS NOT NULL,
        # so an unlabeled canonical row would silently drop the whole group.
        conn = ach._get_connection(self.db_path)
        conn.execute("INSERT INTO cards (mtgjson_uuid, scryfall_id) VALUES ('face-a', 'shared-sid')")
        conn.execute(
            "INSERT INTO cards (mtgjson_uuid, name, set_code, set_name, scryfall_id, is_token) "
            "VALUES ('face-b', 'Split Card // Other Half', 'TST', 'Test Set', 'shared-sid', 0)"
        )
        conn.commit()
        conn.close()

        ach.reconcile_canonical_groups(self.db_path)

        conn = ach._get_connection(self.db_path)
        row = conn.execute(
            "SELECT name, set_code, set_name, is_token FROM cards WHERE mtgjson_uuid = 'face-a'"
        ).fetchone()
        conn.close()
        self.assertEqual(tuple(row), ("Split Card // Other Half", "TST", "Test Set", 0))


class AllCardsLookupTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "all_cards_lookup_test.db"

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_get_by_uuid_merges_history_across_canonical_group(self):
        import all_cards_lookup

        conn = ach._get_connection(self.db_path)
        conn.execute(
            "INSERT INTO cards (mtgjson_uuid, name, set_code, scryfall_id) "
            "VALUES ('face-a', 'Split Card // Other Half', 'TST', 'shared-sid')"
        )
        conn.execute("INSERT INTO cards (mtgjson_uuid, set_code, scryfall_id) VALUES ('face-b', 'TST', 'shared-sid')")
        face_a_id = conn.execute("SELECT id FROM cards WHERE mtgjson_uuid = 'face-a'").fetchone()[0]
        face_b_id = conn.execute("SELECT id FROM cards WHERE mtgjson_uuid = 'face-b'").fetchone()[0]
        conn.executemany(
            "INSERT INTO price_history (card_id, day, price_cents) VALUES (?, ?, ?)",
            [(face_a_id, 100, 35), (face_b_id, 101, 49), (face_a_id, 102, 40)],
        )
        conn.commit()
        conn.close()

        ach.reconcile_canonical_groups(self.db_path)

        with patch.object(all_cards_lookup, "_ensure_cached", return_value=self.db_path):
            result = all_cards_lookup.get_by_uuid("face-b")  # looked up by the *child* uuid

        self.assertEqual(len(result["history"]), 3)  # merged across both rows, not just face-b's one point


class ManaboxImportTests(unittest.TestCase):
    def setUp(self):
        db.init_db()

    def test_parse_csv_rejects_non_manabox_file(self):
        with self.assertRaises(ValueError):
            manabox_import.parse_csv(b"Name,Foo\nLightning Bolt,bar\n")

    def test_parse_csv_accepts_valid_header(self):
        csv_bytes = b"Name,Set code,Foil,Scryfall ID\nLightning Bolt,m10,normal,7673784e-db4b-43a1-8d55-1bb9fc1e284f\n"
        rows = manabox_import.parse_csv(csv_bytes)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Name"], "Lightning Bolt")

    def test_finish_and_label_mapping(self):
        self.assertEqual(manabox_import._finish_and_label("normal"), ("nonfoil", "Normal"))
        self.assertEqual(manabox_import._finish_and_label("foil"), ("foil", "Foil"))
        self.assertEqual(manabox_import._finish_and_label("etched"), ("etched", "Etched Foil"))

    def test_normalize_condition_maps_all_manabox_tiers(self):
        self.assertEqual(manabox_import._normalize_condition("mint"), "Near Mint")
        self.assertEqual(manabox_import._normalize_condition("near_mint"), "Near Mint")
        self.assertEqual(manabox_import._normalize_condition("excellent"), "Lightly Played")
        self.assertEqual(manabox_import._normalize_condition("good"), "Lightly Played")
        self.assertEqual(manabox_import._normalize_condition("light_played"), "Lightly Played")
        self.assertEqual(manabox_import._normalize_condition("played"), "Moderately Played")
        self.assertEqual(manabox_import._normalize_condition("poor"), "Damaged")
        # Unrecognized value: title-cased rather than silently defaulted.
        self.assertEqual(manabox_import._normalize_condition("weird_value"), "Weird Value")
        self.assertEqual(manabox_import._normalize_condition(""), "Near Mint")

    def test_parse_quantity_does_not_clamp_zero(self):
        self.assertEqual(manabox_import._parse_quantity("0"), 0)
        self.assertEqual(manabox_import._parse_quantity("-2"), -2)
        self.assertEqual(manabox_import._parse_quantity("3"), 3)
        self.assertEqual(manabox_import._parse_quantity("not a number"), 1)

    def test_import_rows_end_to_end(self):
        fake_card = {
            "id": "abc-123",
            "name": "Fake Card",
            "set": "tst",
            "set_name": "Test Set",
            "tcgplayer_id": 999,
            "image_uris": {"normal": "https://example.com/fake.jpg"},
        }
        rows = [
            # Same card+finish, different condition — must NOT merge.
            {
                "Scryfall ID": "abc-123",
                "Name": "Fake Card",
                "Set code": "tst",
                "Foil": "foil",
                "Condition": "near_mint",
                "Quantity": "2",
                "Purchase price": "2.00",
            },
            # A second near_mint row for the *same* variant — must merge
            # with the row above, weight-averaging the cost: (2*2 + 1*5)/3 = 3.
            {
                "Scryfall ID": "abc-123",
                "Name": "Fake Card",
                "Set code": "tst",
                "Foil": "foil",
                "Condition": "near_mint",
                "Quantity": "1",
                "Purchase price": "5.00",
            },
            {
                "Scryfall ID": "abc-123",
                "Name": "Fake Card",
                "Set code": "tst",
                "Foil": "foil",
                "Condition": "light_played",
                "Quantity": "1",
                "Purchase price": "1.50",
            },
            # Zero quantity — must be skipped entirely, not imported as 1.
            {
                "Scryfall ID": "abc-123",
                "Name": "Fake Card",
                "Set code": "tst",
                "Foil": "foil",
                "Condition": "near_mint",
                "Quantity": "0",
            },
            # Not resolvable on Scryfall — must be skipped with an error.
            {
                "Scryfall ID": "does-not-exist",
                "Name": "Ghost Card",
                "Set code": "tst",
                "Foil": "normal",
                "Condition": "near_mint",
                "Quantity": "1",
            },
        ]

        with patch.object(manabox_import, "_fetch_scryfall_cards", return_value={"abc-123": fake_card}), \
             patch.object(manabox_import.mtgjson_crosswalk, "get_uuid", return_value="fake-uuid"), \
             patch.object(manabox_import.mtgjson_crosswalk, "prefetch_sets"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_ids"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_prices"), \
             patch.object(manabox_import.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(
                 manabox_import.cardkingdom,
                 "get_prices",
                 return_value={"market": 3.50, "buylist": 1.25},
             ):
            result = manabox_import.import_rows(rows, owner="TestImporter")

        self.assertEqual(result["imported"], 2)  # near_mint and light_played, kept separate
        self.assertEqual(result["skipped"], 1)
        self.assertIn("Ghost Card", result["errors"][0])

        items = {i["condition"]: i for i in db.list_watchlist(owner="TestImporter")}
        self.assertEqual(set(items), {"Near Mint", "Lightly Played"})
        self.assertEqual(items["Near Mint"]["quantity"], 3)  # 2 + 1 merged; the 0-qty row added nothing
        self.assertEqual(items["Lightly Played"]["quantity"], 1)
        self.assertTrue(items["Near Mint"]["variant_id"].endswith(":near-mint"))
        self.assertTrue(items["Lightly Played"]["variant_id"].endswith(":lightly-played"))
        self.assertAlmostEqual(items["Near Mint"]["purchase_price"], 3.00)  # (2*2 + 1*5) / 3
        self.assertAlmostEqual(items["Lightly Played"]["purchase_price"], 1.50)

        for item in items.values():
            db.remove_from_watchlist(item["id"])

    def test_import_rows_reports_progress_through_all_three_phases(self):
        fake_card = {"id": "abc-123", "name": "Fake Card", "set": "tst", "set_name": "Test Set"}
        rows = [{"Scryfall ID": "abc-123", "Name": "Fake Card", "Set code": "tst", "Foil": "normal", "Quantity": "1"}]
        calls = []

        with patch.object(manabox_import, "_fetch_scryfall_cards", return_value={"abc-123": fake_card}), \
             patch.object(manabox_import.mtgjson_crosswalk, "get_uuid", return_value="fake-uuid"), \
             patch.object(manabox_import.mtgjson_crosswalk, "prefetch_sets") as mock_prefetch, \
             patch.object(manabox_import.tcgmarketplace, "prefetch_ids"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_prices"), \
             patch.object(manabox_import.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(manabox_import.cardkingdom, "get_prices", return_value={"market": 1.0, "buylist": 0.5}):
            # The two lower-level pieces (_fetch_scryfall_cards, prefetch_sets)
            # are mocked above for the rest of this test suite's purposes, but
            # here we want to confirm import_rows actually *passes* on_progress
            # through to them rather than dropping it, plus exercises its own
            # (real, unmocked) third-phase reporting.
            mock_prefetch.side_effect = lambda codes, on_progress=None: on_progress and on_progress(
                "Looking up Card Kingdom prices", 1, 1
            )
            manabox_import.import_rows(rows, owner="ProgressTest", on_progress=lambda *a: calls.append(a))

        phases = [c[0] for c in calls]
        self.assertIn("Looking up Card Kingdom prices", phases)
        self.assertIn("Saving to your watchlist", phases)
        save_calls = [c for c in calls if c[0] == "Saving to your watchlist"]
        self.assertEqual(save_calls[-1][1:], (1, 1))  # done == total on the last call

        item = db.list_watchlist(owner="ProgressTest")[0]
        db.remove_from_watchlist(item["id"])

    def test_import_syncs_removals_but_spares_ambiguous_matches(self):
        # Pre-existing state for this owner, as if from an earlier import.
        sold_item = db.add_to_watchlist(
            {
                "variant_id": "sold-card-id:nonfoil:near-mint",
                "card_id": "sold-card-id",
                "game": "Magic: The Gathering",
                "name": "Sold Card",
                "set_name": "Test Set",
                "condition": "Near Mint",
                "printing": "Normal",
                "owner": "SyncTest",
                "quantity": 1,
            }
        )
        ambiguous_item = db.add_to_watchlist(
            {
                "variant_id": "ambiguous-id:nonfoil:near-mint",
                "card_id": "ambiguous-id",
                "game": "Magic: The Gathering",
                "name": "Ambiguous Card",
                "set_name": "Test Set",
                "condition": "Near Mint",
                "printing": "Normal",
                "owner": "SyncTest",
                "quantity": 1,
            }
        )

        new_card = {"id": "new-card-id", "name": "New Card", "set": "tst", "set_name": "Test Set"}
        rows = [
            {"Scryfall ID": "new-card-id", "Name": "New Card", "Set code": "tst", "Foil": "normal", "Quantity": "1"},
            # "ambiguous-id" is present in the CSV but fails to resolve on
            # Scryfall this time (not in the mocked return dict below) — the
            # previously-tracked card for it must be spared, not treated as
            # absent, since we can't confirm it's actually gone.
            {"Scryfall ID": "ambiguous-id", "Name": "Ambiguous Card", "Set code": "tst", "Foil": "normal", "Quantity": "1"},
        ]

        with patch.object(manabox_import, "_fetch_scryfall_cards", return_value={"new-card-id": new_card}), \
             patch.object(manabox_import.mtgjson_crosswalk, "get_uuid", return_value=None), \
             patch.object(manabox_import.mtgjson_crosswalk, "prefetch_sets"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_ids"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_prices"), \
             patch.object(manabox_import.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(manabox_import.cardkingdom, "get_prices", return_value=None):
            # 1 of 2 pre-existing cards (50%) is over REMOVAL_WARNING_THRESHOLD,
            # so this exercises the confirmed-removal path explicitly.
            result = manabox_import.import_rows(rows, owner="SyncTest", confirm_removals=True)

        self.assertEqual(result["imported"], 1)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["removed"], 1)
        self.assertFalse(result["needs_confirmation"])

        remaining = {i["variant_id"] for i in db.list_watchlist(owner="SyncTest")}
        self.assertNotIn("sold-card-id:nonfoil:near-mint", remaining)  # genuinely absent -> removed
        self.assertIn("ambiguous-id:nonfoil:near-mint", remaining)  # present but unresolved -> spared
        self.assertIn("new-card-id:nonfoil:near-mint", remaining)  # newly imported

        for item in db.list_watchlist(owner="SyncTest"):
            db.remove_from_watchlist(item["id"])

    def _setup_owner_with_cards(self, owner, count):
        items = []
        for i in range(count):
            items.append(
                db.add_to_watchlist(
                    {
                        "variant_id": f"existing-{owner}-{i}:nonfoil:near-mint",
                        "card_id": f"existing-{owner}-{i}",
                        "game": "Magic: The Gathering",
                        "name": f"Existing Card {i}",
                        "set_name": "Test Set",
                        "condition": "Near Mint",
                        "printing": "Normal",
                        "owner": owner,
                        "quantity": 1,
                    }
                )
            )
        return items

    def test_import_withholds_large_removal_without_confirmation(self):
        # Confirmed live: a partial/stale CSV silently wiped 9,378 of 9,478
        # tracked cards with no warning at all. 9 of 10 pre-existing cards
        # here are missing from the CSV (90% > REMOVAL_WARNING_THRESHOLD),
        # so nothing should actually be deleted without confirmation.
        self._setup_owner_with_cards("BigRemovalTest", 10)
        new_card = {"id": "existing-BigRemovalTest-0", "name": "Existing Card 0", "set": "tst", "set_name": "Test Set"}
        rows = [
            {
                "Scryfall ID": "existing-BigRemovalTest-0",
                "Name": "Existing Card 0",
                "Set code": "tst",
                "Foil": "normal",
                "Condition": "near_mint",
                "Quantity": "1",
            }
        ]

        with patch.object(manabox_import, "_fetch_scryfall_cards", return_value={"existing-BigRemovalTest-0": new_card}), \
             patch.object(manabox_import.mtgjson_crosswalk, "get_uuid", return_value=None), \
             patch.object(manabox_import.mtgjson_crosswalk, "prefetch_sets"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_ids"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_prices"), \
             patch.object(manabox_import.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(manabox_import.cardkingdom, "get_prices", return_value=None):
            result = manabox_import.import_rows(rows, owner="BigRemovalTest")

        self.assertEqual(result["removed"], 0)
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["pending_removal_count"], 9)
        self.assertEqual(len(db.list_watchlist(owner="BigRemovalTest")), 10)  # nothing deleted

        for item in db.list_watchlist(owner="BigRemovalTest"):
            db.remove_from_watchlist(item["id"])

    def test_import_removes_large_batch_once_confirmed(self):
        self._setup_owner_with_cards("ConfirmedRemovalTest", 10)
        new_card = {
            "id": "existing-ConfirmedRemovalTest-0", "name": "Existing Card 0", "set": "tst", "set_name": "Test Set",
        }
        rows = [
            {
                "Scryfall ID": "existing-ConfirmedRemovalTest-0",
                "Name": "Existing Card 0",
                "Set code": "tst",
                "Foil": "normal",
                "Condition": "near_mint",
                "Quantity": "1",
            }
        ]

        with patch.object(
                 manabox_import, "_fetch_scryfall_cards",
                 return_value={"existing-ConfirmedRemovalTest-0": new_card},
             ), \
             patch.object(manabox_import.mtgjson_crosswalk, "get_uuid", return_value=None), \
             patch.object(manabox_import.mtgjson_crosswalk, "prefetch_sets"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_ids"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_prices"), \
             patch.object(manabox_import.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(manabox_import.cardkingdom, "get_prices", return_value=None):
            result = manabox_import.import_rows(rows, owner="ConfirmedRemovalTest", confirm_removals=True)

        self.assertEqual(result["removed"], 9)
        self.assertFalse(result["needs_confirmation"])
        self.assertEqual(len(db.list_watchlist(owner="ConfirmedRemovalTest")), 1)

        for item in db.list_watchlist(owner="ConfirmedRemovalTest"):
            db.remove_from_watchlist(item["id"])

    def test_import_small_removal_still_proceeds_without_confirmation(self):
        # Below REMOVAL_WARNING_THRESHOLD — the ordinary "a couple of cards
        # got sold" case must still work automatically, same as before.
        self._setup_owner_with_cards("SmallRemovalTest", 10)
        rows = [
            {
                "Scryfall ID": f"existing-SmallRemovalTest-{i}",
                "Name": f"Existing Card {i}",
                "Set code": "tst",
                "Foil": "normal",
                "Condition": "near_mint",
                "Quantity": "1",
            }
            for i in range(9)  # 9 of 10 present -> only 1 (10%) would be removed
        ]
        fake_cards = {
            f"existing-SmallRemovalTest-{i}": {
                "id": f"existing-SmallRemovalTest-{i}", "name": f"Existing Card {i}", "set": "tst", "set_name": "Test Set",
            }
            for i in range(9)
        }

        with patch.object(manabox_import, "_fetch_scryfall_cards", return_value=fake_cards), \
             patch.object(manabox_import.mtgjson_crosswalk, "get_uuid", return_value=None), \
             patch.object(manabox_import.mtgjson_crosswalk, "prefetch_sets"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_ids"), \
             patch.object(manabox_import.tcgmarketplace, "prefetch_prices"), \
             patch.object(manabox_import.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(manabox_import.cardkingdom, "get_prices", return_value=None):
            result = manabox_import.import_rows(rows, owner="SmallRemovalTest")

        self.assertEqual(result["removed"], 1)
        self.assertFalse(result["needs_confirmation"])
        self.assertEqual(len(db.list_watchlist(owner="SmallRemovalTest")), 9)

        for item in db.list_watchlist(owner="SmallRemovalTest"):
            db.remove_from_watchlist(item["id"])


class RefreshJobTests(unittest.TestCase):
    def test_alert_requires_both_dollar_and_percent_threshold(self):
        import refresh_job

        items = [
            {  # clears both $2 and 10% -> should alert
                "variant_id": "v1", "name": "Big Mover", "set_name": "Set", "card_id": None,
                "mtgjson_id": "uuid-1", "printing": "Normal", "latest_price": 20.0,
            },
            {  # clears 10% but not $2 (cheap-card noise) -> should NOT alert
                "variant_id": "v2", "name": "Cheap Noise", "set_name": "Set", "card_id": None,
                "mtgjson_id": "uuid-2", "printing": "Normal", "latest_price": 1.00,
            },
            {  # clears $2 but not 10% -> should NOT alert
                "variant_id": "v3", "name": "Slow Creep", "set_name": "Set", "card_id": None,
                "mtgjson_id": "uuid-3", "printing": "Normal", "latest_price": 100.0,
            },
        ]
        prices_by_uuid = {
            "uuid-1": {"market": 25.0, "buylist": None},   # +5.00, +25%
            "uuid-2": {"market": 1.15, "buylist": None},   # +0.15, +15%
            "uuid-3": {"market": 102.0, "buylist": None},  # +2.00, +2%
        }
        with patch.object(refresh_job.db, "list_watchlist", return_value=items), \
             patch.object(refresh_job.scryfall, "get_cards_by_ids", return_value={}), \
             patch.object(refresh_job.tcgmarketplace, "prefetch_ids"), \
             patch.object(refresh_job.tcgmarketplace, "prefetch_prices"), \
             patch.object(refresh_job.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(refresh_job.cardkingdom, "get_prices", side_effect=lambda uid, foil, etched=False: prices_by_uuid[uid]), \
             patch.object(refresh_job.db, "record_price"), \
             patch.object(refresh_job.db, "update_cardkingdom_price"):
            alerts = refresh_job.refresh_watchlist_prices()

        self.assertEqual([a["name"] for a in alerts], ["Big Mover"])

    def test_chunk_lines_keeps_short_batches_in_one_chunk(self):
        import refresh_job

        lines = ["short line"] * 5
        self.assertEqual(refresh_job._chunk_lines(lines, limit=1000), [lines])

    def test_chunk_lines_splits_when_over_limit(self):
        import refresh_job

        lines = ["x" * 30 for _ in range(10)]  # 10 lines, ~31 chars each with newlines
        chunks = refresh_job._chunk_lines(lines, limit=100)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len("\n".join(chunk)), 100)
        # No line dropped or duplicated across the split.
        self.assertEqual([line for chunk in chunks for line in chunk], lines)

    def test_notify_alerts_splits_large_batch_into_multiple_messages(self):
        import refresh_job

        alerts = [
            {
                "name": f"Card {i}",
                "set_name": "Test Set",
                "printing": "Normal",
                "owner": None,
                "price_before": 1.0,
                "price_now": 2.0,
                "pct_change": 100.0,
            }
            for i in range(200)  # enough to blow past 4096 chars in one message
        ]
        with patch.object(refresh_job.telegram_notify, "send_message") as mock_send:
            refresh_job.notify_alerts(alerts)

        self.assertGreater(mock_send.call_count, 1)
        for call in mock_send.call_args_list:
            self.assertLessEqual(len(call.args[0]), refresh_job.TELEGRAM_MESSAGE_LIMIT)
        # Every alert line appears exactly once across all the sent messages.
        sent_text = "\n".join(call.args[0] for call in mock_send.call_args_list)
        for i in range(200):
            self.assertEqual(sent_text.count(f"Card {i} ["), 1)

    def test_refresh_self_heals_stale_mtgjson_id_for_multi_candidate_cards(self):
        import refresh_job

        # A split/adventure card whose stored mtgjson_id ("uuid-a") no
        # longer has price data — the crosswalk now prefers "uuid-b" (see
        # MtgjsonCrosswalkTests) — refresh should correct the stored id
        # and fetch prices under the corrected one, not the stale one.
        item = {
            "variant_id": "v1",
            "name": "Ardenvale Tactician // Dizzying Swoop",
            "set_name": "Throne of Eldraine",
            "card_id": "sid1",
            "mtgjson_id": "uuid-a",
            "printing": "Normal",
            "latest_price": None,
        }
        with patch.object(refresh_job.db, "list_watchlist", return_value=[item]), \
             patch.object(refresh_job.scryfall, "get_cards_by_ids", return_value={}), \
             patch.object(refresh_job.tcgmarketplace, "prefetch_ids"), \
             patch.object(refresh_job.tcgmarketplace, "prefetch_prices"), \
             patch.object(refresh_job.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(refresh_job.mtgjson_crosswalk, "get_uuid_candidates", return_value=["uuid-a", "uuid-b"]), \
             patch.object(refresh_job.mtgjson_crosswalk, "get_uuid", return_value="uuid-b"), \
             patch.object(refresh_job.db, "update_mtgjson_id") as mock_update_id, \
             patch.object(
                 refresh_job.cardkingdom, "get_prices", return_value={"market": 1.23, "buylist": None}
             ) as mock_get_prices, \
             patch.object(refresh_job.db, "record_price"), \
             patch.object(refresh_job.db, "update_cardkingdom_price"):
            refresh_job.refresh_watchlist_prices()

        mock_update_id.assert_called_once_with("v1", "uuid-b")
        mock_get_prices.assert_called_once_with("uuid-b", foil=False, etched=False)

    def test_refresh_leaves_single_candidate_mtgjson_id_untouched(self):
        import refresh_job

        item = {
            "variant_id": "v1",
            "name": "Plain Old Card",
            "set_name": "Some Set",
            "card_id": "sid1",
            "mtgjson_id": "uuid-only",
            "printing": "Normal",
            "latest_price": None,
        }
        with patch.object(refresh_job.db, "list_watchlist", return_value=[item]), \
             patch.object(refresh_job.scryfall, "get_cards_by_ids", return_value={}), \
             patch.object(refresh_job.tcgmarketplace, "prefetch_ids"), \
             patch.object(refresh_job.tcgmarketplace, "prefetch_prices"), \
             patch.object(refresh_job.tcgmarketplace, "get_price_for_card", return_value=None), \
             patch.object(refresh_job.mtgjson_crosswalk, "get_uuid_candidates", return_value=["uuid-only"]), \
             patch.object(refresh_job.db, "update_mtgjson_id") as mock_update_id, \
             patch.object(
                 refresh_job.cardkingdom, "get_prices", return_value={"market": 1.23, "buylist": None}
             ) as mock_get_prices, \
             patch.object(refresh_job.db, "record_price"), \
             patch.object(refresh_job.db, "update_cardkingdom_price"):
            refresh_job.refresh_watchlist_prices()

        mock_update_id.assert_not_called()
        mock_get_prices.assert_called_once_with("uuid-only", foil=False, etched=False)


class MtgjsonCrosswalkTests(unittest.TestCase):
    def test_get_uuid_prefers_candidate_with_actual_price_data(self):
        # Split/adventure/DFC cards: MTGJSON emits one card object per face
        # sharing the same Scryfall id (see module docstring) — only one
        # face's uuid usually has real Card Kingdom price data, and it
        # isn't reliably the first (side "a") one.
        import mtgjson_crosswalk as mc

        original_cache = mc._cache
        mc._cache = {"fetched_sets": ["ELD"], "map": {"sid1": ["uuid-a", "uuid-b"]}}
        try:
            with patch("cardkingdom.has_prices", side_effect=lambda u: u == "uuid-b"):
                self.assertEqual(mc.get_uuid("sid1", "ELD"), "uuid-b")
                self.assertEqual(mc.get_uuid_candidates("sid1", "ELD"), ["uuid-a", "uuid-b"])
        finally:
            mc._cache = original_cache

    def test_get_uuid_falls_back_to_first_candidate_if_none_priced(self):
        import mtgjson_crosswalk as mc

        original_cache = mc._cache
        mc._cache = {"fetched_sets": ["ELD"], "map": {"sid1": ["uuid-a", "uuid-b"]}}
        try:
            with patch("cardkingdom.has_prices", return_value=False):
                self.assertEqual(mc.get_uuid("sid1", "ELD"), "uuid-a")
        finally:
            mc._cache = original_cache

    def test_get_uuid_candidates_cache_only_lookup_skips_fetch_without_set_code(self):
        import mtgjson_crosswalk as mc

        original_cache = mc._cache
        mc._cache = {"fetched_sets": [], "map": {}}
        try:
            with patch.object(mc, "_fetch_set") as mock_fetch:
                self.assertEqual(mc.get_uuid_candidates("unknown-sid", set_code=None), [])
                mock_fetch.assert_not_called()
        finally:
            mc._cache = original_cache

    def test_prefetch_sets_dedupes_and_skips_cached(self):
        import mtgjson_crosswalk as mc

        original_cache = mc._cache
        mc._cache = {"fetched_sets": ["ALREADY"], "map": {}}
        try:
            calls = []
            with patch.object(mc, "_fetch_set", side_effect=lambda code: calls.append(code)):
                mc.prefetch_sets(["m10", "M10", "already", "m11", None, ""])
            # Case-insensitive dedupe, already-cached set skipped, blanks ignored.
            self.assertEqual(sorted(calls), ["M10", "M11"])
        finally:
            mc._cache = original_cache

    def test_prefetch_sets_reports_progress_and_survives_a_bad_set(self):
        import mtgjson_crosswalk as mc

        original_cache = mc._cache
        mc._cache = {"fetched_sets": [], "map": {}}
        try:
            progress_calls = []

            def fake_fetch(code):
                if code == "BAD":
                    raise RuntimeError("boom")  # simulates an unexpected bug, not a normal RequestException

            with patch.object(mc, "_fetch_set", side_effect=fake_fetch):
                mc.prefetch_sets(
                    ["m10", "bad"], on_progress=lambda phase, done, total: progress_calls.append((phase, done, total))
                )
            # Both sets get counted as "done" even though one raised —
            # a bad set shouldn't stall progress reporting for the rest.
            self.assertEqual(len(progress_calls), 2)
            self.assertEqual(progress_calls[-1][1:], (2, 2))
            self.assertTrue(all(c[0] == "Looking up Card Kingdom prices" for c in progress_calls))
        finally:
            mc._cache = original_cache


class TcgMarketplaceTests(unittest.TestCase):
    def setUp(self):
        import tcgmarketplace as tcg

        self.tcg = tcg
        self._orig_id_cache = tcg._id_cache
        self._orig_price_cache = dict(tcg._price_cache)
        tcg._id_cache = {}
        tcg._price_cache = {}
        # Without this, find_id()'s real cache-save would write test data
        # into the actual tcgmarketplace_id_cache.json on disk — which
        # happened once already and poisoned it with a fake id.
        save_patcher = patch.object(tcg, "_save_id_cache")
        save_patcher.start()
        self.addCleanup(save_patcher.stop)

    def tearDown(self):
        self.tcg._id_cache = self._orig_id_cache
        self.tcg._price_cache = self._orig_price_cache

    def test_find_id_matches_by_normalized_set_name(self):
        results = [
            {"id": 1, "setname": "Some Other Set"},
            {"id": 2, "setname": "  30th  Anniversary Edition "},  # extra whitespace shouldn't break the match
            {"id": 3, "setname": "Yet Another Set"},
        ]
        with patch.object(self.tcg, "_search", return_value=results) as mock_search:
            found = self.tcg.find_id("Lightning Bolt", "30th Anniversary Edition")
            self.assertEqual(found, 2)

            # Second lookup for the same key must hit the cache, not search again.
            found_again = self.tcg.find_id("Lightning Bolt", "30th Anniversary Edition")
            self.assertEqual(found_again, 2)
            mock_search.assert_called_once()

    def test_find_id_picks_exact_printing_by_collector_number(self):
        # Real shape: Strixhaven Mystical Archive lists the English (sta_27)
        # and Japanese (sta_90) Demonic Tutor under the same set name, each
        # with a regular and an etched-foil product. Matching by set name
        # alone used to return the first (English, ~$55) for a Japanese
        # card worth ~$350.
        base = "https://thetcgmarketplace.com:3500/uploads/products/Magic%20The%20Gathering/Strixhaven%20Mystical%20Archive/"
        results = [
            {"id": "en", "setname": "Strixhaven Mystical Archive", "image": base + "sta_27%20Demonic%20Tutor.webp", "crd_foil_type": None},
            {"id": "ja", "setname": "Strixhaven Mystical Archive", "image": base + "sta_90%20Demonic%20Tutor.webp", "crd_foil_type": None},
            {"id": "en-etched", "setname": "Strixhaven Mystical Archive", "image": base + "sta_27%20Demonic%20Tutor.webp", "crd_foil_type": "Etched foil"},
            {"id": "ja-etched", "setname": "Strixhaven Mystical Archive", "image": base + "sta_90%20Demonic%20Tutor.webp", "crd_foil_type": "Etched foil"},
        ]
        with patch.object(self.tcg, "_search", return_value=results):
            self.assertEqual(self.tcg.find_id("Demonic Tutor", "Strixhaven Mystical Archive", "sta", "90"), "ja")
            self.assertEqual(self.tcg.find_id("Demonic Tutor", "Strixhaven Mystical Archive", "STA", "90", "etched"), "ja-etched")
            self.assertEqual(self.tcg.find_id("Demonic Tutor", "Strixhaven Mystical Archive", "sta", "27"), "en")
            # A printing that isn't listed must not borrow another printing's price.
            self.assertIsNone(self.tcg.find_id("Demonic Tutor", "Strixhaven Mystical Archive", "sta", "999"))

    def test_find_id_falls_back_to_set_name_only_when_unambiguous(self):
        # No usable image to read the printing from, but it's the only
        # product in that set, so it's safe to use.
        results = [{"id": 7, "setname": "Ice Age", "image": None}]
        with patch.object(self.tcg, "_search", return_value=results), \
             patch.object(self.tcg, "_fetch_printing_number", return_value=None):
            self.assertEqual(self.tcg.find_id("Brainstorm", "Ice Age", "ice", "61"), 7)

    def test_find_id_resolves_printing_from_product_when_image_has_none(self):
        # Real shape: The Hobbit Commander's images are named by an internal
        # id, not "<set>_<number>", and its surge foil One Ring (hoc_84,
        # ~$790) is a separate printing from the regular one (hoc_44, ~$200).
        base = "https://thetcgmarketplace.com:3500/uploads/products/Magic%20The%20Gathering/The%20Hobbit%20Commander/"
        results = [
            {"id": 1134821, "name": " [HOC] The One Ring (V1 - Borderless)", "setname": "The Hobbit Commander", "image": base + "c0986cb2-211f-4017-9c52-82d0d22da4f4.webp"},
            {"id": 1134825, "name": " [HOC] The One Ring (V2 - Borderless)(Surge Foil)", "setname": "The Hobbit Commander", "image": base + "aeee2b19-76d1-4afc-bb06-b7f8cce15b2e.webp", "crd_foil_type": "Surge Foil"},
        ]
        printing_by_id = {1134821: "44", 1134825: "84"}
        with patch.object(self.tcg, "_search", return_value=results), \
             patch.object(self.tcg, "_fetch_printing_number", side_effect=printing_by_id.get):
            self.assertEqual(self.tcg.find_id("The One Ring", "The Hobbit Eternal", "hoc", "84", "foil"), 1134825)
            self.assertEqual(self.tcg.find_id("The One Ring", "The Hobbit Eternal", "hoc", "44", "foil"), 1134821)

        # If the products can't be identified, two of them is ambiguous.
        self.tcg._id_cache = {}
        with patch.object(self.tcg, "_search", return_value=results), \
             patch.object(self.tcg, "_fetch_printing_number", return_value=None):
            self.assertIsNone(self.tcg.find_id("The One Ring", "The Hobbit Eternal", "hoc", "84", "foil"))

    def test_find_id_caches_negative_result_without_immediate_recheck(self):
        with patch.object(self.tcg, "_search", return_value=[{"id": 1, "setname": "Nonmatching Set"}]) as mock_search:
            found = self.tcg.find_id("Some Card", "A Set It's Not In")
            self.assertIsNone(found)
            self.assertIsNone(self.tcg.find_id("Some Card", "A Set It's Not In"))
            mock_search.assert_called_once()  # second call served from the negative cache

    def test_get_price_filters_listings_by_finish_and_language(self):
        # Real shape: Year of the Dragon Dragon Tempest (foil-only) had 14
        # Simplified Chinese copies at $18 and English from $43. Foil and
        # nonfoil copies share a product too (crd_foil "0"/"1", and some
        # surge foils literally say "Surge Foil").
        listings = [
            {"price": "18.00", "crd_language": "ZHS", "crd_foil": "1"},
            {"price": "43.00", "crd_language": "EN", "crd_foil": "1"},
            {"price": "45.00", "crd_language": "EN", "crd_foil": "Surge Foil"},
            {"price": "12.00", "crd_language": "EN", "crd_foil": "0"},
            {"price": "1.00", "crd_language": "EN", "crd_foil": "0", "suspended": 1},
            {"price": "30.00", "crd_language": "EN", "crd_foil": "1", "crd_condition": "SP"},
            {"price": "20.00", "crd_language": "EN", "crd_foil": "1", "crd_condition": "MP"},
        ]
        for listing in listings:
            listing.setdefault("crd_condition", "NM")
        resp = type("Resp", (), {})()
        resp.raise_for_status = lambda: None
        resp.json = lambda: {"data": {"data": listings}}
        with patch.object(self.tcg._session, "post", return_value=resp) as mock_post:
            self.assertEqual(self.tcg.get_price(111, foil=True, lang="en"), 20.00)  # any condition
            self.assertEqual(self.tcg.get_price(111, foil=True, lang="zhs"), 18.00)
            self.assertEqual(self.tcg.get_price(111, foil=False, lang="en"), 12.00)  # suspended one skipped
            # Nothing listed in that language: no price, not another language's.
            self.assertIsNone(self.tcg.get_price(111, foil=True, lang="ja"))
            # Condition: that grade or better only.
            self.assertEqual(self.tcg.get_price(111, foil=True, lang="en", condition="Near Mint"), 43.00)
            self.assertEqual(self.tcg.get_price(111, foil=True, lang="en", condition="Lightly Played"), 30.00)
            self.assertEqual(self.tcg.get_price(111, foil=True, lang="en", condition="Moderately Played"), 20.00)
            mock_post.assert_called_once()  # listings fetched once, then cached

    def test_get_wtb_price_takes_best_offer_this_copy_satisfies(self):
        offers = [
            {"price": "10.00", "crd_language": "EN", "crd_foil": "1", "crd_condition": "NM"},
            {"price": "28.00", "crd_language": "EN", "crd_foil": "1", "crd_condition": "NM"},
            {"price": "35.00", "crd_language": "ZHS", "crd_foil": "1", "crd_condition": "NM"},  # other language
            {"price": "40.00", "crd_language": "EN", "crd_foil": "0", "crd_condition": "NM"},  # nonfoil
            {"price": "20.00", "crd_language": "EN", "crd_foil": "1", "crd_condition": "SP"},
        ]
        with patch.object(self.tcg, "_get_listings", return_value=offers) as mock_listings:
            self.assertEqual(self.tcg.get_wtb_price(5, foil=True, lang="en", condition="Near Mint"), 28.00)
            # A Lightly Played copy only satisfies buyers asking for SP or worse.
            self.assertEqual(self.tcg.get_wtb_price(5, foil=True, lang="en", condition="Lightly Played"), 20.00)
            self.assertIsNone(self.tcg.get_wtb_price(5, foil=True, lang="ja", condition="Near Mint"))
        self.assertEqual(mock_listings.call_args.args, (5, "buy"))

    def test_own_listings_are_read_back_and_left_out_of_cheapest_prices(self):
        shop = {"data": {"data": [
            {"category_id": 15, "data": [{"product_id": 9, "price": "2488.00", "quantity": 1, "crd_foil": "1", "crd_language": "EN", "crd_condition": "NM"}]},
            {"category_id": 3, "data": [
                {"product_id": 706098, "price": "45.00", "quantity": 1, "crd_foil": "1", "crd_language": "EN", "crd_condition": "NM"},
                {"product_id": 706098, "price": "44.00", "quantity": 2, "crd_foil": "1", "crd_language": "EN", "crd_condition": "NM"},
            ]},
        ]}}
        resp = type("Resp", (), {})()
        resp.raise_for_status = lambda: None
        resp.json = lambda: shop
        with patch.object(self.tcg._session, "get", return_value=resp):
            mine = self.tcg.get_my_listings()
        self.assertEqual(list(mine), ["706098|1|en|NM"])  # the Riftbound listing (category 15) is ignored
        self.assertEqual(self.tcg.my_listing_for(mine, 706098, "foil", "en", "Near Mint"), {"quantity": 3, "price": 44.0})
        self.assertIsNone(self.tcg.my_listing_for(mine, 706098, "nonfoil", "en", "Near Mint"))

        listings = [
            {"price": "44.00", "crd_language": "EN", "crd_foil": "1", "user_id": self.tcg.SELLER_USER_ID},  # ours
            {"price": "48.00", "crd_language": "EN", "crd_foil": "1", "user_id": 999},
        ]
        with patch.object(self.tcg, "_get_listings", return_value=listings):
            self.assertEqual(self.tcg.get_price(706098, foil=True, lang="en"), 48.0)

    def test_prefetch_ids_and_prices_report_progress(self):
        with patch.object(self.tcg, "find_id", side_effect=[10, 20, 10, 10, 10, None]) as mock_find, \
             patch.object(self.tcg, "_get_listings", return_value=[]) as mock_listings:
            id_calls = []
            self.tcg.prefetch_ids(
                [("A", "Set A"), ("B", "Set B")],
                on_progress=lambda phase, done, total: id_calls.append((phase, done, total)),
            )
            self.assertEqual(mock_find.call_count, 2)
            self.assertEqual(len(id_calls), 2)
            self.assertEqual(id_calls[-1][1:], (2, 2))

            price_calls = []
            self.tcg.prefetch_prices(
                [
                    ("A", "Set A", "a", "1", "nonfoil", "en"),
                    ("A", "Set A", "a", "1", "foil", "en"),  # same product: listings cover every finish
                    ("A", "Set A", "a", "1", "nonfoil", "ja"),  # ...and every language
                    ("C", "Set C"),  # unresolved id: must be filtered out
                ],
                on_progress=lambda phase, done, total: price_calls.append((phase, done, total)),
            )
            self.assertEqual([c.args for c in mock_listings.call_args_list], [(10,)])
            self.assertEqual(len(price_calls), 1)


def _fake_rss(items):
    """Builds a minimal Google-News-RSS-shaped XML string from
    [(title, link, pub_date_rfc822, source)] tuples, for mocking
    requests.get in MtgNewsTests without hitting the real network."""
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link><pubDate>{pub_date}</pubDate>"
        f"<source url=\"https://example.com\">{source}</source></item>"
        for title, link, pub_date, source in items
    )
    return f'<?xml version="1.0"?><rss><channel>{body}</channel></rss>'.encode()


def _fake_sync_playwright(pages, browser=None):
    """Builds a fake object for mtg_news.sync_playwright — mtg_news.
    BrowserSession calls sync_playwright().start() (not `with sync_playwright()
    as p`), so the mock must support that same shape: a callable returning
    something with .start() -> p, and p.chromium.launch() -> browser."""
    fake_browser = browser if browser is not None else MagicMock()
    if browser is None:
        fake_browser.new_page.side_effect = pages

    fake_p = MagicMock()
    fake_p.chromium.launch.return_value = fake_browser

    fake_instance = MagicMock()
    fake_instance.start.return_value = fake_p
    return fake_instance


def _fake_playwright_context(page_behaviors):
    """Builds a fake sync_playwright()-shaped object for mocking
    mtg_news.py's headless-browser verification step, without launching a
    real browser in tests. `page_behaviors` is a list of either a body-text
    string (what inner_text("body") returns for that candidate, in call
    order) or an Exception instance (what goto() raises instead, simulating
    a blocked/failed fetch)."""
    pages = []
    for behavior in page_behaviors:
        page = MagicMock()
        page.url = "https://example.com/real-article"
        if isinstance(behavior, Exception):
            page.goto.side_effect = behavior
        else:
            page.inner_text.return_value = behavior
        pages.append(page)
    return _fake_sync_playwright(pages)


def _fake_feed_xml(items):
    """Builds a minimal WordPress-RSS-shaped XML string from
    [(title, link, pub_date_rfc822, content_html)] tuples, for mocking
    requests.get in MtgNewsFeedTests."""
    body = "".join(
        f'<item><title>{title}</title><link>{link}</link><pubDate>{pub_date}</pubDate>'
        f'<content:encoded><![CDATA[{content_html}]]></content:encoded></item>'
        for title, link, pub_date, content_html in items
    )
    return (
        '<?xml version="1.0"?>'
        '<rss xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        f"<channel>{body}</channel></rss>"
    ).encode()


class MarketDealsTests(unittest.TestCase):
    def setUp(self):
        import market_deals

        self.md = market_deals
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.db_path = Path(self.tmp_dir.name) / "all_cards_test.db"
        conn = ach._get_connection(self.db_path)
        rows = [
            # uuid, name, set_code, set_name, number, finishes, lang
            ("u-deal", "Dragon Tempest", "PL24", "Year of the Dragon 2024", "7", '["foil"]', "en"),
            ("u-face-a", "Fire // Ice", "MH2", "Modern Horizons 2", "290", '["nonfoil","foil"]', "en"),
            ("u-face-b", "Fire // Ice", "MH2", "Modern Horizons 2", "290", '["nonfoil","foil"]', "en"),
            ("u-etched", "Sol Ring", "SLD", "Secret Lair Drop", "1074", '["etched"]', "en"),
            ("u-cheap", "Llanowar Elves", "M19", "Core Set 2019", "314", '["nonfoil"]', "en"),
            ("u-bad", "Nissa, Who Shakes the World", "BLC", "Bloomburrow Commander", "84", '["foil","nonfoil"]', "en"),
        ]
        conn.executemany(
            "INSERT INTO cards (mtgjson_uuid, name, set_code, set_name, collector_number, finishes, lang, is_token) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            rows,
        )
        conn.commit()
        conn.close()

    def test_finds_deals_with_supply_and_skips_below_threshold(self):
        prices = {
            "u-deal": {"buylist_normal": None, "buylist_foil": 33.0},  # GOG Cash 37.95
            "u-face-a": {"buylist_normal": 10.0, "buylist_foil": None},  # same printing as u-face-b
            "u-face-b": {"buylist_normal": 10.0, "buylist_foil": None},
            "u-etched": {"buylist_normal": None, "buylist_foil": 20.0},
            "u-cheap": {"buylist_normal": 1.0, "buylist_foil": None},  # GOG Cash $1.15: below MIN_GOG_CASH
            # Bad feed data: buylist above Card Kingdom's own sell price.
            "u-bad": {"buylist_normal": None, "buylist_foil": 72.0, "retail_foil": 6.99},
        }
        listings = {
            "pid-deal": [(18.0, 2), (30.0, 1), (40.0, 5)],  # $40 is above GOG Cash: not supply
            "pid-fire": [(20.0, 1)],  # above GOG Cash $11.50: no deal
            "pid-sol": [(10.0, 3)],
        }
        product_ids = {"7": "pid-deal", "290": "pid-fire", "1074": "pid-sol"}
        listing_calls = []

        def fake_listings(product_id, foil=False, lang=None, condition=None):
            listing_calls.append((product_id, foil, lang, condition))
            return listings.get(product_id, [])

        with patch.object(self.md.cardkingdom, "get_all_prices", return_value=prices),              patch.object(self.md.all_cards_history, "backfill_names"),              patch.object(self.md.tcgmarketplace, "prefetch_ids"),              patch.object(self.md.tcgmarketplace, "prefetch_prices"),              patch.object(self.md.tcgmarketplace, "find_id", side_effect=lambda *a: product_ids.get(a[3])) as mock_find,              patch.object(self.md.tcgmarketplace, "matching_listings", side_effect=fake_listings):
            result = self.md.find_deals(self.db_path)

        self.assertEqual(result["checked"], 3)  # two faces deduped, cheap and bad-data cards skipped
        self.assertEqual([d["name"] for d in result["deals"]], ["Dragon Tempest", "Sol Ring"])  # by margin
        tempest = result["deals"][0]
        self.assertEqual(tempest["gog_cash"], 37.95)
        self.assertEqual(tempest["cheapest_price"], 18.0)
        self.assertEqual(tempest["copies_under_gog_cash"], 3)
        self.assertEqual(tempest["total_profit"], round((37.95 - 18) * 2 + (37.95 - 30), 2))
        self.assertEqual(tempest["listings"], [[18.0, 2], [30.0, 1]])  # only copies under GOG Cash
        self.assertEqual(result["deals"][1]["finish"], "etched")
        # Searched by front face, Near Mint, own language, right finish.
        self.assertIn(("Fire", "Modern Horizons 2", "mh2", "290", "nonfoil"), [c.args for c in mock_find.call_args_list])
        self.assertIn(("pid-deal", True, "en", "Near Mint"), listing_calls)


class EtchedPriceTests(unittest.TestCase):
    """Card Kingdom prices etched foil separately from foil."""

    def _feed(self):
        import gzip
        import json

        card = lambda ck: {"paper": {"cardkingdom": ck}}
        day = lambda price: {"2026-11-27": price}
        return gzip.compress(json.dumps({"data": {
            "etched-only": card({"retail": {"etched": day(27.99)}, "buylist": {"etched": day(14.0)}}),
            "both": card({"retail": {"foil": day(5.0), "etched": day(9.0)}, "buylist": {"foil": day(2.0)}}),
            "foil-only": card({"retail": {"foil": day(3.0)}, "buylist": {"foil": day(1.0)}}),
        }}).encode())

    def test_etched_cards_get_their_own_price(self):
        import io
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        import cardkingdom as ck

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(ck, "CACHE_FILE", Path(tmp) / "ck.json"), \
             patch.object(ck, "_memory_cache", {"data": None, "loaded_at": 0}), \
             patch.object(ck.urllib.request, "urlopen", return_value=io.BytesIO(self._feed())):
            self.assertEqual(ck.get_prices("etched-only", foil=True, etched=True), {"market": 27.99, "buylist": 14.0})
            self.assertTrue(ck.has_prices("etched-only"))
            # Never the foil buylist for an etched copy that has its own prices.
            self.assertEqual(ck.get_prices("both", foil=True, etched=True), {"market": 9.0, "buylist": None})
            self.assertEqual(ck.get_prices("both", foil=True), {"market": 5.0, "buylist": 2.0})
            self.assertEqual(ck.get_prices("foil-only", foil=True, etched=True), {"market": 3.0, "buylist": 1.0})

    def test_market_deals_check_etched_buylists(self):
        import market_deals as md

        out = md._candidates({"e": {"buylist_etched": 14.0, "retail_etched": 27.99}})
        self.assertEqual(out, [("e", "etched", 14.0)])
        self.assertEqual(md._finish("etched", ["etched"]), "etched")

    def test_auctions_use_the_etched_buylist(self):
        import auction_deals as ad

        prices = {"e": {"buylist_etched": 14.0, "buylist_foil": None}}
        self.assertEqual(ad._buylist(prices, ["e"], "etched"), 14.0)
        self.assertIsNone(ad._buylist(prices, ["e"], "foil"))


class MisfiledPriceTests(unittest.TestCase):
    """Antiquities Mishra's Factory: the feed has three arts' prices swapped round."""

    def test_each_art_gets_its_own_card_kingdom_price(self):
        import cardkingdom as ck

        a, b, c = ck._MISFILED
        feed = {a: {"buylist_normal": 230.0}, b: {"buylist_normal": 85.0}, c: {"buylist_normal": 165.0},
                "other": {"buylist_normal": 1.0}}
        fixed = ck._refile(feed)
        self.assertEqual([fixed[a]["buylist_normal"], fixed[b]["buylist_normal"], fixed[c]["buylist_normal"]],
                         [85.0, 165.0, 230.0])
        self.assertEqual(fixed["other"], {"buylist_normal": 1.0})

    def test_a_missing_price_is_not_filled_from_the_wrong_art(self):
        import cardkingdom as ck

        a, b, c = ck._MISFILED
        fixed = ck._refile({a: {"buylist_normal": 230.0}})
        self.assertNotIn(a, fixed)
        self.assertNotIn(b, fixed)
        self.assertEqual(fixed[c], {"buylist_normal": 230.0})


class DownloadRetryTests(unittest.TestCase):
    """An asset being replaced is briefly missing; downloads wait for it."""

    def _run(self, codes):
        from unittest.mock import MagicMock, patch

        import release_sync as rs

        results = [MagicMock(returncode=code) for code in codes]
        with patch.object(rs.subprocess, "run", side_effect=results) as run, patch.object(rs.time, "sleep"):
            return rs._download("tcg_prices.db"), run.call_count

    def test_retries_until_the_asset_is_back(self):
        self.assertEqual(self._run([1, 1, 0]), (True, 3))

    def test_gives_up_after_the_last_attempt(self):
        self.assertEqual(self._run([1, 1, 1, 1]), (False, 4))


class AuctionDealsTests(unittest.TestCase):
    def setUp(self):
        import auction_deals

        self.ad = auction_deals
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.db_path = Path(self.tmp_dir.name) / "all_cards_auctions.db"
        conn = ach._get_connection(self.db_path)
        conn.executemany(
            "INSERT INTO cards (mtgjson_uuid, name, set_code, set_name, collector_number, finishes, lang, is_token) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
            [
                ("u-wurm", "Impervious Greatwurm", "2X2", "Double Masters 2022", "152", '["nonfoil","foil"]', "en"),
                # Double-faced: two uuids for one printing, prices on the second.
                ("u-face-a", "Tithing Blade", "LCI", "Lost Caverns", "128", '["nonfoil","foil"]', "en"),
                ("u-face-b", "Tithing Blade", "LCI", "Lost Caverns", "128", '["nonfoil","foil"]', "en"),
            ],
        )
        conn.commit()
        conn.close()

    def _auction(self, **kw):
        base = {
            "new_bidding_id": "CBP-SG-1", "source_region": "SG", "product_id": 1, "crd_language": "EN",
            "crd_condition": "NM", "crd_foil": "0", "graded": 0, "current_bid": None, "min_price": "2.00",
            "starting_date": "2999-01-01T00:00:00.000Z", "duration": 3, "quantity": 1,
            "name": " [2X2] Impervious Greatwurm (V1 - Regular)", "setcode": "2X2", "setname": "Double Masters 2022",
            "image": "https://x/uploads/products/Magic%20The%20Gathering/Double%20Masters%202022/2x2_152%20Impervious%20Greatwurm.webp",
        }
        base.update(kw)
        return base

    def test_finds_deals_at_next_bid_or_buyout_for_near_mint_only(self):
        auctions = [
            self._auction(),  # next bid $2 vs GOG Cash 3.70*1.15 = $4.25: deal
            self._auction(new_bidding_id="CBP-SG-2", crd_condition="SP"),  # played: never a deal
            self._auction(new_bidding_id="CBP-SG-3", current_bid="5.00"),  # next bid $5.50: only the buyout could be
            self._auction(  # image named by printing only, double-faced
                new_bidding_id="CBP-SG-4", name=" [LCI] Tithing Blade // Consuming Sepulcher", setcode="LCI",
                crd_foil="1", image="https://x/uploads/products/Magic%20The%20Gathering/LCI/lci_128.webp",
            ),
            self._auction(new_bidding_id="CBP-SG-5", starting_date="2000-01-01T00:00:00.000Z"),  # ended: dropped
        ]
        details = {
            "CBP-SG-1": {"buyout_price": 3.5, "bid_increment": 0.5},
            "CBP-SG-2": {"buyout_price": 3.5, "bid_increment": 0.5},
            "CBP-SG-3": {"buyout_price": 4.0, "bid_increment": 0.5},
            "CBP-SG-4": {"buyout_price": 1.0, "bid_increment": 0.25},
        }
        prices = {
            "u-wurm": {"buylist_normal": 3.70, "buylist_foil": None},
            "u-face-b": {"buylist_normal": None, "buylist_foil": 0.75},
        }
        with patch.object(self.ad, "fetch_auctions", return_value=auctions), \
             patch.object(self.ad, "fetch_details", side_effect=lambda a: details.get(a["new_bidding_id"], {})), \
             patch.object(self.ad.cardkingdom, "get_all_prices", return_value=prices), \
             patch.object(self.ad.tcgmarketplace, "matching_listings", return_value=[(3.2, 1)]):
            rows = {r["id"]: r for r in self.ad.find_auction_deals(self.db_path)}

        self.assertNotIn("CBP-SG-5", rows)
        self.assertEqual(rows["CBP-SG-1"]["gog_cash"], 4.25)
        self.assertEqual(rows["CBP-SG-1"]["next_bid"], 2.0)
        self.assertTrue(rows["CBP-SG-1"]["is_deal"])
        self.assertEqual(rows["CBP-SG-1"]["cheapest_listing"], 3.2)
        self.assertFalse(rows["CBP-SG-2"]["is_deal"])
        self.assertEqual(rows["CBP-SG-3"]["next_bid"], 5.5)
        self.assertTrue(rows["CBP-SG-3"]["is_deal"])  # buyout $4.00 < $4.25
        self.assertEqual(rows["CBP-SG-4"]["collector_number"], "128")
        self.assertEqual(rows["CBP-SG-4"]["cardkingdom_buylist_price"], 0.75)  # the priced face


class MtgNewsFeedTests(unittest.TestCase):
    def _fake_response(self, xml_bytes):
        resp = type("Resp", (), {})()
        resp.content = xml_bytes
        resp.raise_for_status = lambda: None
        return resp

    def test_fetch_recent_articles_parses_full_content_and_strips_html(self):
        import mtg_news_feed as mnf

        xml = _fake_feed_xml(
            [("A Title", "https://example.com/a", "Fri, 02 Oct 2026 20:00:00 +0000", "<p>Hello <b>World</b></p>")]
        )
        with patch.object(mnf.requests, "get", return_value=self._fake_response(xml)):
            articles = mnf.fetch_recent_articles()

        mine = [a for a in articles if a["link"] == "https://example.com/a"]
        self.assertGreaterEqual(len(mine), 1)  # the same fake response is returned for every feed URL
        self.assertEqual(mine[0]["text"].strip(), "Hello World")
        self.assertEqual(mine[0]["published"].year, 2026)

    def test_fetch_recent_articles_skips_a_down_feed_without_crashing(self):
        import mtg_news_feed as mnf

        good_xml = _fake_feed_xml([("Good", "https://example.com/good", "Fri, 02 Oct 2026 20:00:00 +0000", "ok")])

        def fake_get(url, **kwargs):
            if "mtgrocks" in url:
                raise mnf.requests.RequestException("down")
            return self._fake_response(good_xml)

        with patch.object(mnf.requests, "get", side_effect=fake_get):
            articles = mnf.fetch_recent_articles()

        self.assertTrue(any(a["link"] == "https://example.com/good" for a in articles))

    def test_find_mentioned_cards_requires_multiword_by_default(self):
        import mtg_news_feed as mnf

        names = ["Exile", "Darklight Phoenix"]
        found = mnf.find_mentioned_cards("Exile this creature, then cast Darklight Phoenix.", names)
        self.assertEqual(found, ["Darklight Phoenix"])

    def test_find_mentioned_cards_respects_word_boundaries(self):
        import mtg_news_feed as mnf

        found = mnf.find_mentioned_cards("Check out Boltwing Hatchling in this deck.", ["Bolt Hatchling"])
        self.assertEqual(found, [])

    def test_find_mentioned_cards_can_include_single_word_when_requested(self):
        import mtg_news_feed as mnf

        found = mnf.find_mentioned_cards("Solitude is a strong card.", ["Solitude"], require_multiword=False)
        self.assertEqual(found, ["Solitude"])

    def test_fetch_excerpt_articles_returns_metadata_without_text(self):
        # EXCERPT_FEEDS sites' feeds only expose a short excerpt, not
        # real body text, so this intentionally returns no "text" key —
        # callers need fetch_full_text(link, browser) for that.
        import mtg_news_feed as mnf

        xml = _fake_rss([("Metagame Update", "https://example.com/qs-article", "Fri, 02 Oct 2026 20:00:00 +0000", "Ignored")])
        with patch.object(mnf.requests, "get", return_value=self._fake_response(xml)):
            articles = mnf.fetch_excerpt_articles()

        mine = [a for a in articles if a["link"] == "https://example.com/qs-article"]
        self.assertEqual(len(mine), 1)
        self.assertNotIn("text", mine[0])
        self.assertEqual(mine[0]["title"], "Metagame Update")

    def test_fetch_full_text_returns_cleaned_body_on_success(self):
        import mtg_news_feed as mnf

        page = MagicMock()
        page.inner_text.return_value = "  Some   article\n\nbody text  "
        browser = MagicMock()
        browser.new_page.return_value = page

        result = mnf.fetch_full_text("https://example.com/qs-article", browser)

        self.assertEqual(result, "Some article body text")
        page.goto.assert_called_once()
        page.close.assert_called_once()

    def test_fetch_full_text_returns_none_if_page_load_fails(self):
        # Same "can't verify, skip" treatment mtg_news.py uses for sites
        # that block headless browsers — never a target to defeat.
        import mtg_news_feed as mnf

        page = MagicMock()
        page.goto.side_effect = Exception("blocked")
        browser = MagicMock()
        browser.new_page.return_value = page

        result = mnf.fetch_full_text("https://example.com/qs-article", browser)

        self.assertIsNone(result)

    def test_find_mentioned_cards_orders_by_first_appearance_in_text(self):
        # A caller that truncates a long candidate list (news_signals.py
        # caps candidates per article for cost) should keep whichever
        # names are actually prominent in the article, not whatever
        # arbitrary order the source database happens to return rows in.
        import mtg_news_feed as mnf

        names = ["Zephyr Charge", "Darklight Phoenix", "Ambush Viper"]
        text = "First we discuss Ambush Viper, then later Darklight Phoenix, and finally Zephyr Charge."
        found = mnf.find_mentioned_cards(text, names)
        self.assertEqual(found, ["Ambush Viper", "Darklight Phoenix", "Zephyr Charge"])


class NewsSignalsTests(unittest.TestCase):
    def setUp(self):
        import news_signals

        self.news_signals = news_signals
        self.article = {
            "source": "Test Site",
            "title": "New Combo Discovered",
            "link": "https://example.com/combo-article",
            "published": None,
            "text": "This deck uses Darklight Phoenix to great effect.",
        }

    def test_classify_mentions_empty_when_claude_not_configured(self):
        with patch.object(self.news_signals.claude_client, "configured", return_value=False):
            result = self.news_signals._classify_mentions(self.article, ["Darklight Phoenix"])
        self.assertEqual(result, [])

    def test_classify_mentions_strips_markdown_fences_and_filters_hallucinations(self):
        fake_block = type("Block", (), {"type": "text", "text": (
            '```json\n[{"card_name": "Darklight Phoenix", "is_genuine_interest": true, '
            '"signal_type": "combo_discovery"}, {"card_name": "Made Up Card", '
            '"is_genuine_interest": true, "signal_type": "combo_discovery"}]\n```'
        )})()
        fake_response = type("Response", (), {"content": [fake_block]})()
        fake_client = type("Client", (), {})()
        fake_client.messages = type("Messages", (), {"create": lambda self, **kw: fake_response})()

        with patch.object(self.news_signals.claude_client, "configured", return_value=True), \
             patch.object(self.news_signals.claude_client, "get_client", return_value=fake_client):
            result = self.news_signals._classify_mentions(self.article, ["Darklight Phoenix"])

        self.assertEqual(len(result), 1)  # "Made Up Card" wasn't in the candidate list — dropped
        self.assertEqual(result[0]["card_name"], "Darklight Phoenix")

    def test_classify_mentions_caps_candidates_and_scales_max_tokens(self):
        # Live testing against a real day's articles found a fixed
        # max_tokens too small once an article had enough mentions —
        # Claude's JSON got cut off mid-string and the whole batch was
        # lost to a parse error. Scaling max_tokens with candidate count
        # (and capping candidates at all, for cost) fixes that.
        import news_signals as ns

        many_names = [f"Card {i}" for i in range(50)]
        captured_kwargs = {}

        def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            block = type("Block", (), {"type": "text", "text": "[]"})()
            return type("Response", (), {"content": [block]})()

        fake_client = type("Client", (), {})()
        fake_client.messages = type("Messages", (), {"create": staticmethod(fake_create)})()

        with patch.object(ns.claude_client, "configured", return_value=True), \
             patch.object(ns.claude_client, "get_client", return_value=fake_client):
            ns._classify_mentions(self.article, many_names)

        sent_names = json.loads(captured_kwargs["messages"][0]["content"].split("Candidate card names mentioned: ")[1])
        self.assertEqual(len(sent_names), ns.MAX_CANDIDATES_PER_ARTICLE)
        expected_tokens = ns.BASE_OUTPUT_TOKENS + ns.OUTPUT_TOKENS_PER_CANDIDATE * ns.MAX_CANDIDATES_PER_ARTICLE
        self.assertEqual(captured_kwargs["max_tokens"], expected_tokens)

    def test_classify_mentions_fails_soft_on_malformed_json(self):
        fake_block = type("Block", (), {"type": "text", "text": "not valid json at all"})()
        fake_response = type("Response", (), {"content": [fake_block]})()
        fake_client = type("Client", (), {})()
        fake_client.messages = type("Messages", (), {"create": lambda self, **kw: fake_response})()

        with patch.object(self.news_signals.claude_client, "configured", return_value=True), \
             patch.object(self.news_signals.claude_client, "get_client", return_value=fake_client):
            result = self.news_signals._classify_mentions(self.article, ["Darklight Phoenix"])

        self.assertEqual(result, [])

    def test_check_for_signals_skips_already_seen_articles(self):
        with patch.object(self.news_signals, "_load_known_card_names", return_value=["Darklight Phoenix"]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_recent_articles", return_value=[self.article]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_excerpt_articles", return_value=[]), \
             patch.object(self.news_signals.db, "record_article_if_new", return_value=None), \
             patch.object(self.news_signals.mtg_news_feed, "find_mentioned_cards") as mock_find:
            self.news_signals.check_for_signals()

        mock_find.assert_not_called()  # already-seen article never gets this far

    def test_check_for_signals_skips_stale_articles_without_recording_them(self):
        # A feed scanned for the first time can return its whole
        # back-catalog, not just recent posts (confirmed live) — a stale
        # article should never even reach db.record_article_if_new,
        # let alone get classified.
        from datetime import datetime, timedelta, timezone

        stale_article = dict(self.article, published=datetime.now(timezone.utc) - timedelta(days=200))
        with patch.object(self.news_signals, "_load_known_card_names", return_value=["Darklight Phoenix"]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_recent_articles", return_value=[stale_article]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_excerpt_articles", return_value=[]), \
             patch.object(self.news_signals.db, "record_article_if_new") as mock_record_article, \
             patch.object(self.news_signals.mtg_news_feed, "find_mentioned_cards") as mock_find:
            self.news_signals.check_for_signals()

        mock_record_article.assert_not_called()
        mock_find.assert_not_called()

    def test_check_for_signals_records_classified_signals_without_alerting(self):
        # news_signals.py no longer sends anything to Telegram — the
        # signals it finds only feed recommender.py's model
        # (db.had_recent_news_signal), so this just has to confirm the
        # row gets recorded, not that any message goes out.
        with patch.object(self.news_signals, "_load_known_card_names", return_value=["Darklight Phoenix"]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_recent_articles", return_value=[self.article]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_excerpt_articles", return_value=[]), \
             patch.object(self.news_signals.db, "record_article_if_new", return_value=42), \
             patch.object(
                 self.news_signals, "_classify_mentions",
                 return_value=[{"card_name": "Darklight Phoenix", "is_genuine_interest": True, "signal_type": "combo_discovery"}],
             ), \
             patch.object(self.news_signals.db, "record_news_signal", return_value=7) as mock_record_signal:
            self.news_signals.check_for_signals()

        mock_record_signal.assert_called_once_with(42, "Darklight Phoenix", "combo_discovery", True)

    def test_check_for_signals_records_routine_mentions_as_not_genuine(self):
        with patch.object(self.news_signals, "_load_known_card_names", return_value=["Darklight Phoenix"]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_recent_articles", return_value=[self.article]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_excerpt_articles", return_value=[]), \
             patch.object(self.news_signals.db, "record_article_if_new", return_value=42), \
             patch.object(
                 self.news_signals, "_classify_mentions",
                 return_value=[{"card_name": "Darklight Phoenix", "is_genuine_interest": False, "signal_type": "routine_mention"}],
             ), \
             patch.object(self.news_signals.db, "record_news_signal", return_value=7) as mock_record_signal:
            self.news_signals.check_for_signals()

        mock_record_signal.assert_called_once_with(42, "Darklight Phoenix", "routine_mention", False)

    def test_check_for_signals_skips_browser_fetch_for_already_seen_excerpt_articles(self):
        # Dedup against db.news_articles must happen BEFORE paying for a
        # headless-browser page load — an already-seen excerpt article
        # should never reach fetch_full_text.
        excerpt_item = {"source": "Quiet Speculation", "title": "Update", "link": "https://example.com/qs-1", "published": None}
        with patch.object(self.news_signals, "_load_known_card_names", return_value=["Darklight Phoenix"]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_recent_articles", return_value=[]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_excerpt_articles", return_value=[excerpt_item]), \
             patch.object(self.news_signals.db, "record_article_if_new", return_value=None), \
             patch.object(self.news_signals.mtg_news, "BrowserSession") as mock_session, \
             patch.object(self.news_signals.mtg_news_feed, "fetch_full_text") as mock_fetch_text:
            self.news_signals.check_for_signals()

        mock_session.assert_not_called()  # no new excerpt articles -> never even starts a browser
        mock_fetch_text.assert_not_called()

    def test_check_for_signals_fetches_and_classifies_new_excerpt_articles(self):
        excerpt_item = {"source": "Quiet Speculation", "title": "Update", "link": "https://example.com/qs-2", "published": None}
        fake_browser = MagicMock()
        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_browser

        with patch.object(self.news_signals, "_load_known_card_names", return_value=["Darklight Phoenix"]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_recent_articles", return_value=[]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_excerpt_articles", return_value=[excerpt_item]), \
             patch.object(self.news_signals.db, "record_article_if_new", return_value=99), \
             patch.object(self.news_signals.mtg_news, "BrowserSession", return_value=fake_session), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_full_text", return_value="Darklight Phoenix is great") as mock_fetch_text, \
             patch.object(
                 self.news_signals, "_classify_mentions",
                 return_value=[{"card_name": "Darklight Phoenix", "is_genuine_interest": True, "signal_type": "combo_discovery"}],
             ), \
             patch.object(self.news_signals.db, "record_news_signal", return_value=7) as mock_record_signal:
            self.news_signals.check_for_signals()

        mock_fetch_text.assert_called_once_with("https://example.com/qs-2", fake_browser)
        mock_record_signal.assert_called_once_with(99, "Darklight Phoenix", "combo_discovery", True)

    def test_check_for_signals_caps_excerpt_fetches_per_run(self):
        import news_signals as ns

        items = [
            {"source": "Quiet Speculation", "title": f"Update {i}", "link": f"https://example.com/qs-cap-{i}", "published": None}
            for i in range(ns.MAX_EXCERPT_FETCHES_PER_RUN + 3)
        ]
        fake_browser = MagicMock()
        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_browser

        with patch.object(self.news_signals, "_load_known_card_names", return_value=["Darklight Phoenix"]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_recent_articles", return_value=[]), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_excerpt_articles", return_value=items), \
             patch.object(self.news_signals.db, "record_article_if_new", return_value=1), \
             patch.object(self.news_signals.mtg_news, "BrowserSession", return_value=fake_session), \
             patch.object(self.news_signals.mtg_news_feed, "fetch_full_text", return_value=None) as mock_fetch_text:
            self.news_signals.check_for_signals()

        self.assertEqual(mock_fetch_text.call_count, ns.MAX_EXCERPT_FETCHES_PER_RUN)


class SendEarlyWarningsTests(unittest.TestCase):
    """Covers news_signals.send_early_warnings() — the bundled,
    once-a-day Telegram alert for leading-type signals (spoiler/ban/
    reprint) on cards that aren't already a mover tonight. Uses real db
    writes (the function reads via raw SQL) with telegram_notify and
    MOVERS_FILE mocked."""

    @staticmethod
    def _reset_state():
        # The "already sent today" guard is a global app_state flag, and
        # send_early_warnings() reads ALL of today's genuine leading
        # signals with no per-test scoping — without clearing both
        # before AND after each test, a leftover row could leak either
        # into a later test in this class or into any other test class
        # that happens to record a genuine leading signal.
        conn = db.get_connection()
        conn.execute("DELETE FROM app_state WHERE key = 'news_early_warnings_sent'")
        conn.execute(
            "DELETE FROM news_signals WHERE article_id IN "
            "(SELECT id FROM news_articles WHERE url LIKE 'https://example.com/ew-%')"
        )
        conn.execute("DELETE FROM news_articles WHERE url LIKE 'https://example.com/ew-%'")
        conn.commit()
        conn.close()

    def setUp(self):
        import news_signals

        db.init_db()
        self._reset_state()
        self.addCleanup(self._reset_state)

        self.news_signals = news_signals
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.no_movers_file = Path(self.tmp_dir.name) / "no_movers.json"  # deliberately doesn't exist
        self._movers_patcher = patch.object(news_signals, "MOVERS_FILE", self.no_movers_file)
        self._movers_patcher.start()
        self.addCleanup(self._movers_patcher.stop)
        self.addCleanup(self.tmp_dir.cleanup)

        self._send_patcher = patch.object(news_signals.telegram_notify, "send_message")
        self.mock_send = self._send_patcher.start()
        self.addCleanup(self._send_patcher.stop)

    def _write_movers_file(self, names, key="daily_gainers"):
        movers_file = Path(self.tmp_dir.name) / "movers.json"
        movers_file.write_text(json.dumps({key: [{"name": n} for n in names]}))
        patcher = patch.object(self.news_signals, "MOVERS_FILE", movers_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_alerts_on_leading_signal_not_in_movers(self):
        article_id = db.record_article_if_new("https://example.com/ew-1", "Test Site", "A Reprint Drop", None)
        db.record_news_signal(article_id, "Leading Card", "reprint_announcement", True)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_called_once()
        sent_text = self.mock_send.call_args.args[0]
        self.assertIn("Leading Card", sent_text)
        self.assertIn("Reprint Announcement", sent_text)

    def test_skips_stale_articles_discovered_for_the_first_time(self):
        # A feed scanned for the first time can surface its back-catalog,
        # not just recent posts (confirmed live: Quiet Speculation's feed
        # returned a ~5-month-old article about a ban that had already
        # happened) — seen_at being today doesn't make the NEWS itself
        # recent, so this must key off published_at, not just seen_at.
        from datetime import datetime, timedelta, timezone

        old_published = (datetime.now(timezone.utc) - timedelta(days=150)).isoformat()
        article_id = db.record_article_if_new(
            "https://example.com/ew-stale", "Test Site", "Old Ban News", old_published
        )
        db.record_news_signal(article_id, "Old Ban Card", "banned_restricted", True)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_not_called()

    def test_dedupes_the_same_card_covered_by_two_articles_in_one_run(self):
        # Confirmed live: a single reprint announcement covered by two
        # different articles sent two separate messages for the same
        # card seconds apart, because the cross-night dedup check only
        # sees PAST runs — marking a signal sent is deferred until after
        # this whole batch is grouped, so two articles in the SAME run
        # both passed it before either got marked.
        article_1 = db.record_article_if_new("https://example.com/ew-dup-1", "Test Site", "Reprint Article One", None)
        article_2 = db.record_article_if_new("https://example.com/ew-dup-2", "Test Site", "Reprint Article Two", None)
        db.record_news_signal(article_1, "Shared Card", "reprint_announcement", True)
        db.record_news_signal(article_2, "Shared Card", "reprint_announcement", True)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_called_once()

    def test_escapes_third_party_text_in_the_message(self):
        # Article titles and card names are third-party text, not a
        # tightly-controlled numeric/Scryfall field — a stray "&" or "<"
        # in one would otherwise produce malformed HTML that Telegram
        # rejects outright, silently dropping the whole message.
        article_id = db.record_article_if_new(
            "https://example.com/ew-escape", "Test Site", "Spoilers & <New> Cards Revealed", None
        )
        db.record_news_signal(article_id, 'Card & "Friends"', "reprint_announcement", True)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_called_once()
        sent_text = self.mock_send.call_args.args[0]
        self.assertIn("Spoilers &amp; &lt;New&gt; Cards Revealed", sent_text)
        self.assertIn("Card &amp; &quot;Friends&quot;", sent_text)
        self.assertNotIn("<New>", sent_text)

    def test_skips_cards_already_movers_tonight(self):
        self._write_movers_file(["Leading Card"])
        article_id = db.record_article_if_new("https://example.com/ew-2", "Test Site", "A Reprint Drop", None)
        db.record_news_signal(article_id, "Leading Card", "reprint_announcement", True)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_not_called()

    def test_skips_validation_type_signals(self):
        # combo_discovery is a VALIDATION type, not a LEADING one — it
        # only ever feeds recommender.py's model, never this alert.
        article_id = db.record_article_if_new("https://example.com/ew-3", "Test Site", "A Combo Deck", None)
        db.record_news_signal(article_id, "Validation Card", "combo_discovery", True)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_not_called()

    def test_skips_non_genuine_leading_signals(self):
        article_id = db.record_article_if_new("https://example.com/ew-4", "Test Site", "A Reprint Drop", None)
        db.record_news_signal(article_id, "Not Genuine Card", "reprint_announcement", False)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_not_called()

    def test_bundles_multiple_cards_from_the_same_article_into_one_message(self):
        article_id = db.record_article_if_new("https://example.com/ew-5", "Test Site", "A Secret Lair Drop", None)
        db.record_news_signal(article_id, "Card One", "reprint_announcement", True)
        db.record_news_signal(article_id, "Card Two", "reprint_announcement", True)

        self.news_signals.send_early_warnings()

        self.mock_send.assert_called_once()
        sent_text = self.mock_send.call_args.args[0]
        self.assertIn("Card One", sent_text)
        self.assertIn("Card Two", sent_text)

    def test_respects_already_ran_today_guard(self):
        article_id = db.record_article_if_new("https://example.com/ew-6", "Test Site", "A Reprint Drop", None)
        db.record_news_signal(article_id, "Leading Card", "reprint_announcement", True)

        self.news_signals.send_early_warnings()
        self.mock_send.reset_mock()
        self.news_signals.send_early_warnings()  # same calendar day — must not resend

        self.mock_send.assert_not_called()

    def test_skips_and_marks_sent_for_cross_night_dedup(self):
        # Same real event (e.g. one Secret Lair drop), two articles on
        # different nights — the second shouldn't re-alert on a card
        # already warned about for the same signal_type recently.
        article_id = db.record_article_if_new("https://example.com/ew-7", "Test Site", "A Reprint Drop", None)
        signal_id = db.record_news_signal(article_id, "Leading Card", "reprint_announcement", True)
        db.mark_news_signal_sent(signal_id)  # simulate: already warned about this combo recently

        self.news_signals.send_early_warnings()

        self.mock_send.assert_not_called()

    def test_marks_included_signals_as_sent(self):
        article_id = db.record_article_if_new("https://example.com/ew-8", "Test Site", "A Reprint Drop", None)
        db.record_news_signal(article_id, "Leading Card", "reprint_announcement", True)

        self.assertFalse(db.had_recent_early_warning("Leading Card", "reprint_announcement"))

        self.news_signals.send_early_warnings()

        self.mock_send.assert_called_once()
        self.assertTrue(db.had_recent_early_warning("Leading Card", "reprint_announcement"))


class MtgNewsTests(unittest.TestCase):
    def _fake_response(self, xml_bytes):
        resp = type("Resp", (), {})()
        resp.content = xml_bytes
        resp.raise_for_status = lambda: None
        return resp

    def test_find_news_keeps_recent_verified_items(self):
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        xml = _fake_rss([("Recent Article", "https://news.google.com/a", recent, "Some Site")])
        fake_ctx = _fake_playwright_context(["...this article is about Some Card and its price..."])
        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", return_value=fake_ctx):
            results = mtg_news.find_news("Some Card")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Recent Article")
        self.assertEqual(results[0]["link"], "https://example.com/real-article")
        self.assertEqual(results[0]["source"], "example.com")

    def test_find_news_strips_redundant_source_suffix_from_title(self):
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        # Google appends " - <source>" to every title itself (real example
        # observed live: "... - Polygon.com").
        xml = _fake_rss([("Big Price Spike - example.com", "https://news.google.com/a", recent, "Ignored")])
        fake_ctx = _fake_playwright_context(["Some Card appears right here in the body"])
        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", return_value=fake_ctx):
            results = mtg_news.find_news("Some Card")

        self.assertEqual(results[0]["title"], "Big Price Spike")

    def test_find_news_strips_suffix_when_title_uses_human_readable_site_name(self):
        # The title's site-name suffix ("MTG Rocks") rarely matches the
        # bare resolved domain ("mtgrocks.com") as an exact string — the
        # strip has to compare normalized forms, not do a literal suffix
        # check (confirmed live: this exact "MTG Rocks"/"mtgrocks.com"
        # pair wasn't stripped before normalizing).
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        xml = _fake_rss([("Big Price Spike - MTG Rocks", "https://news.google.com/a", recent, "Ignored")])
        page = MagicMock()
        page.url = "https://mtgrocks.com/some-article"
        page.inner_text.return_value = "Some Card appears right here in the body"
        fake_instance = _fake_sync_playwright([page])

        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", return_value=fake_instance):
            results = mtg_news.find_news("Some Card")

        self.assertEqual(results[0]["title"], "Big Price Spike")
        self.assertEqual(results[0]["source"], "mtgrocks.com")

    def test_find_news_drops_stale_items_without_even_verifying(self):
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        stale = format_datetime(datetime.now(timezone.utc) - timedelta(days=mtg_news.RECENCY_DAYS + 30))
        xml = _fake_rss([("Old Set Guide", "https://news.google.com/old", stale, "Old Site")])
        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright") as mock_pw:
            results = mtg_news.find_news("Some Card")

        self.assertEqual(results, [])
        mock_pw.assert_not_called()  # recency filtering happens before ever opening a browser

    def test_find_news_rejects_headline_match_card_name_not_in_body(self):
        # The real false positives this is modeled on: "Island" matched a
        # Red Dead Redemption article, "Zack Fair" matched an FF7 deals
        # roundup — same-window headline coincidence, card never actually
        # mentioned in the body.
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        xml = _fake_rss([("Unrelated Article", "https://news.google.com/a", recent, "Site")])
        fake_ctx = _fake_playwright_context(["this article never mentions that card at all"])
        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", return_value=fake_ctx):
            results = mtg_news.find_news("Some Card")

        self.assertEqual(results, [])

    def test_find_news_skips_blocked_candidate_and_tries_the_next_one(self):
        # Observed live: some publishers block the headless browser outright
        # (a 403, or a real response that's just an empty HTML shell) — that
        # candidate is skipped (not assumed true or false), and the next
        # headline-level candidate is still tried.
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        xml = _fake_rss(
            [
                ("Blocked Article", "https://news.google.com/blocked", recent, "Site"),
                ("Real Article", "https://news.google.com/real", recent, "Site"),
            ]
        )
        fake_ctx = _fake_playwright_context([RuntimeError("blocked"), "Some Card shows up here"])
        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", return_value=fake_ctx):
            results = mtg_news.find_news("Some Card")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["title"], "Real Article")

    def test_find_news_respects_max_results(self):
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=1))
        xml = _fake_rss([(f"Article {i}", f"https://news.google.com/{i}", recent, "Site") for i in range(5)])
        fake_ctx = _fake_playwright_context(["Some Card"] * 5)
        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", return_value=fake_ctx):
            results = mtg_news.find_news("Some Card", max_results=2)

        self.assertEqual(len(results), 2)

    def test_find_news_reuses_a_passed_in_browser_without_launching_its_own(self):
        # market_alerts.py checks ~20-30 movers a night — sharing one
        # BrowserSession across all of them avoids paying browser-startup
        # cost per card.
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        xml = _fake_rss([("Recent Article", "https://news.google.com/a", recent, "Site")])
        page = MagicMock()
        page.url = "https://example.com/real-article"
        page.inner_text.return_value = "Some Card is mentioned here"
        shared_browser = MagicMock()
        shared_browser.new_page.return_value = page

        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright") as mock_sync_playwright:
            results = mtg_news.find_news("Some Card", browser=shared_browser)

        self.assertEqual(len(results), 1)
        mock_sync_playwright.assert_not_called()  # never launched its own browser
        shared_browser.new_page.assert_called_once()

    def test_find_news_fails_soft_on_network_error(self):
        import mtg_news

        with patch.object(mtg_news.requests, "get", side_effect=mtg_news.requests.RequestException("boom")):
            self.assertEqual(mtg_news.find_news("Some Card"), [])

    def test_find_news_skips_basic_lands_without_any_network_call(self):
        # Body-text matching gives no real discriminative power for a bare
        # word like "Island" — confirmed live, it matched a Red Dead
        # Redemption article and a Hawaiian powwow story. Skip entirely
        # rather than risk a confident-looking wrong link.
        import mtg_news

        with patch.object(mtg_news.requests, "get") as mock_get, \
             patch.object(mtg_news, "sync_playwright") as mock_pw:
            for name in ("Island", "mountain", " Forest "):
                self.assertEqual(mtg_news.find_news(name), [])
        mock_get.assert_not_called()
        mock_pw.assert_not_called()

    def test_find_news_gives_up_if_redirect_never_resolves(self):
        # Observed live: Google's own interstitial page can render a
        # preview of the target headline before its JS redirect fires —
        # if the page is still on news.google.com after waiting, treat it
        # as unresolved rather than risk matching against Google's own
        # page instead of the real article.
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        xml = _fake_rss([("Some Headline", "https://news.google.com/a", recent, "Site")])
        page = MagicMock()
        page.url = "https://news.google.com/rss/articles/still-here"  # never leaves Google's domain
        fake_instance = _fake_sync_playwright([page])

        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", return_value=fake_instance), \
             patch.object(mtg_news.time, "monotonic", side_effect=[0, 100]):  # deadline elapses on first check
            results = mtg_news.find_news("Some Card")

        self.assertEqual(results, [])
        page.inner_text.assert_not_called()  # never trusted Google's own page as the article body

    def test_find_news_fails_soft_if_playwright_itself_is_unavailable(self):
        import mtg_news

        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        recent = format_datetime(datetime.now(timezone.utc) - timedelta(days=5))
        xml = _fake_rss([("Recent Article", "https://news.google.com/a", recent, "Site")])
        with patch.object(mtg_news.requests, "get", return_value=self._fake_response(xml)), \
             patch.object(mtg_news, "sync_playwright", side_effect=RuntimeError("browser not installed")):
            self.assertEqual(mtg_news.find_news("Some Card"), [])

    def test_news_lines_formats_and_escapes_html(self):
        import market_alerts

        items = [{"title": "Price Spike & Reprint News", "link": "https://x.com/a?b=1&c=2", "source": "Site <A>"}]
        rendered = market_alerts._news_lines(items)
        self.assertIn("Price Spike &amp; Reprint News", rendered)
        self.assertIn("https://x.com/a?b=1&amp;c=2", rendered)
        self.assertIn("Site &lt;A&gt;", rendered)
        self.assertNotIn("<A>", rendered)

    def test_news_lines_empty_for_no_items(self):
        import market_alerts

        self.assertEqual(market_alerts._news_lines([]), "")


class MarketAlertsTests(unittest.TestCase):
    def setUp(self):
        import market_alerts

        self.market_alerts = market_alerts
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.movers_file = Path(self.tmp_dir.name) / "movers.json"
        self.movers_file.write_text(json.dumps({"daily_gainers": [
            {"name": "Mover One", "set": "TST", "set_full_name": "Test Set",
             "price_before": 1.0, "price_now": 2.0, "pct_change": 100.0, "image_url": None},
        ], "daily_losers": [], "weekly_gainers": [], "weekly_losers": []}))
        self._base_patches = [
            patch.object(market_alerts, "MOVERS_FILE", self.movers_file),
            patch.object(market_alerts.db, "already_ran_today", return_value=False),
            patch.object(market_alerts.db, "mark_ran_today"),
            patch.object(market_alerts.db, "record_recommendation", return_value=1),
            patch.object(market_alerts.db, "set_recommendation_telegram_info"),
            patch.object(market_alerts.recommender, "train", return_value=None),
            patch.object(market_alerts.recommender, "score", return_value=None),
            patch.object(market_alerts.telegram_notify, "send_photo_with_buttons", return_value=None),
        ]
        for p in self._base_patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_send_market_alerts_passes_shared_browser_to_news_lookups(self):
        fake_session = MagicMock()
        fake_browser = MagicMock()
        fake_session.__enter__.return_value = fake_browser
        fake_session.__exit__.return_value = False

        with patch.object(self.market_alerts.mtg_news, "BrowserSession", return_value=fake_session), \
             patch.object(self.market_alerts.mtg_news, "find_news", return_value=[]) as mock_find_news:
            self.market_alerts.send_market_alerts()

        mock_find_news.assert_called_once_with("Mover One", browser=fake_browser)
        fake_session.__exit__.assert_called_once()

    def test_send_market_alerts_closes_browser_session_even_if_sending_fails(self):
        fake_session = MagicMock()
        fake_browser = MagicMock()
        fake_session.__enter__.return_value = fake_browser
        fake_session.__exit__.return_value = False

        with patch.object(self.market_alerts.mtg_news, "BrowserSession", return_value=fake_session), \
             patch.object(self.market_alerts.mtg_news, "find_news", return_value=[]), \
             patch.object(
                 self.market_alerts.telegram_notify, "send_photo_with_buttons", side_effect=RuntimeError("boom")
             ):
            with self.assertRaises(RuntimeError):
                self.market_alerts.send_market_alerts()

        fake_session.__exit__.assert_called_once()

    def test_send_market_alerts_falls_back_to_no_browser_if_session_fails_to_start(self):
        with patch.object(self.market_alerts.mtg_news, "BrowserSession", side_effect=RuntimeError("no chromium")), \
             patch.object(self.market_alerts.mtg_news, "find_news", return_value=[]) as mock_find_news:
            self.market_alerts.send_market_alerts()  # must not raise

        mock_find_news.assert_called_once_with("Mover One", browser=None)


class ImportsTests(unittest.TestCase):
    """Every module should at least import cleanly — catches syntax errors
    and top-level exceptions before they reach the nightly job."""

    def test_all_modules_import(self):
        import all_cards_lookup  # noqa: F401
        import cardkingdom  # noqa: F401
        import claude_client  # noqa: F401
        import market_alerts  # noqa: F401
        import mtg_news  # noqa: F401
        import mtg_news_feed  # noqa: F401
        import mtgjson_crosswalk  # noqa: F401
        import news_signals  # noqa: F401
        import record_feedback  # noqa: F401
        import refresh_job  # noqa: F401
        import release_sync  # noqa: F401
        import scryfall  # noqa: F401
        import tcgmarketplace  # noqa: F401
        import telegram_notify  # noqa: F401


class ReleaseSyncTests(unittest.TestCase):
    """Covers release_sync.sync()'s compare-and-swap retry logic in
    isolation from the actual `gh` subprocess calls (_download/_upload/
    _asset_digest are mocked directly) — this is what replaced
    tcg_prices.db's old git-commit-based sync once the file grew past
    GitHub's 100MB push limit, so the retry-on-conflict behavior here is
    the only thing standing between two writers and a silent clobber."""

    def test_sync_uploads_once_when_nothing_else_changes_the_asset(self):
        import release_sync as rs

        operation = MagicMock(return_value="ok")
        with patch.object(rs, "_asset_digest", return_value="sha256:same"), \
             patch.object(rs, "_download") as mock_download, \
             patch.object(rs, "_upload") as mock_upload:
            result = rs.sync("tcg_prices.db", operation)

        self.assertEqual(result, "ok")
        operation.assert_called_once()
        mock_download.assert_called_once_with("tcg_prices.db")
        mock_upload.assert_called_once_with("tcg_prices.db")

    def test_sync_redoes_the_operation_if_asset_changed_while_working(self):
        import release_sync as rs

        operation = MagicMock(return_value="ok")
        # Attempt 1: digest differs before vs. after our work (someone
        # else's upload landed in between) -> redo. Attempt 2: stable.
        with patch.object(rs, "_asset_digest", side_effect=["v1", "v2", "v2", "v2"]), \
             patch.object(rs, "_download") as mock_download, \
             patch.object(rs, "_upload") as mock_upload:
            result = rs.sync("tcg_prices.db", operation)

        self.assertEqual(result, "ok")
        self.assertEqual(operation.call_count, 2)  # replayed once on the detected conflict
        self.assertEqual(mock_download.call_count, 2)
        mock_upload.assert_called_once()

    def test_sync_gives_up_after_max_retries_if_always_racing(self):
        import release_sync as rs

        operation = MagicMock(return_value="ok")
        # Every attempt's digest changes between our download and our
        # pre-upload check — a permanently-racing scenario.
        with patch.object(rs, "_asset_digest", side_effect=["v1", "v2", "v2", "v3", "v3", "v4"]), \
             patch.object(rs, "_download"), \
             patch.object(rs, "_upload") as mock_upload:
            result = rs.sync("tcg_prices.db", operation, max_retries=3)

        self.assertEqual(operation.call_count, 3)
        mock_upload.assert_not_called()
        self.assertEqual(result, "ok")  # best-effort: last attempt's result, just never confirmed uploaded

    def test_sync_logs_and_continues_if_upload_itself_fails(self):
        import release_sync as rs

        operation = MagicMock(return_value="ok")
        with patch.object(rs, "_asset_digest", return_value="sha256:same"), \
             patch.object(rs, "_download"), \
             patch.object(rs, "_upload", side_effect=rs.subprocess.SubprocessError("boom")):
            result = rs.sync("tcg_prices.db", operation, max_retries=2)

        self.assertEqual(operation.call_count, 2)
        self.assertEqual(result, "ok")


class SheetSyncTests(unittest.TestCase):
    def setUp(self):
        import sheet_sync

        self.ss = sheet_sync
        self.owner_patch = patch.object(self.ss, "OWNER", "SheetTest")
        self.owner_patch.start()

    def tearDown(self):
        self.owner_patch.stop()
        for item in db.list_watchlist(owner="SheetTest"):
            db.remove_from_watchlist(item["id"])

    def _track(self):
        db.add_to_watchlist(
            {"variant_id": "old:nonfoil:near-mint", "card_id": "old", "name": "Old", "owner": "SheetTest", "quantity": 2}
        )

    def _row(self, scryfall_id, in_box):
        return {
            "Name": "Card", "Set code": "TST", "Foil": "normal", "Condition": "near_mint",
            "Scryfall ID": scryfall_id, "In box": in_box,
        }

    def _main(self, rows):
        result = {"imported": 1, "skipped": 0, "removed": 0, "errors": []}
        with patch.object(self.ss, "fetch_rows", return_value=rows),              patch.object(self.ss.manabox_import, "import_rows", return_value=result) as mock_import:
            self.ss.main()
        return mock_import

    def test_empty_sheet_is_nothing_to_do_for_an_owner_with_no_cards(self):
        self._main([]).assert_not_called()

    def test_empty_sheet_is_rejected_once_the_owner_has_cards(self):
        self._track()
        with self.assertRaises(ValueError):
            self._main([])
        self.assertEqual(len(db.list_watchlist(owner="SheetTest")), 1)

    def test_first_batch_imports_for_an_owner_with_no_cards(self):
        self._main([self._row("new", "1")]).assert_called_once()

    def test_count_change_on_a_tracked_card_skips_the_import(self):
        self._track()
        self._main([self._row("old", "5")]).assert_not_called()
        self.assertEqual(db.list_watchlist(owner="SheetTest")[0]["quantity"], 5)

    def test_only_new_cards_are_imported_and_rows_of_one_printing_add_up(self):
        self._track()
        mock_import = self._main([self._row("old", "1"), self._row("old", "2"), self._row("new", "1"), self._row("gone", "0")])
        imported_ids = [r["Scryfall ID"] for r in mock_import.call_args.args[0]]
        self.assertEqual(imported_ids, ["new"])
        self.assertEqual(db.list_watchlist(owner="SheetTest")[0]["quantity"], 3)

    def test_large_removal_is_refused_before_importing(self):
        self._track()
        with patch.object(self.ss.manabox_import, "import_rows") as mock_import,              patch.object(self.ss, "fetch_rows", return_value=[self._row("new", "1")]):
            with self.assertRaises(RuntimeError):
                self.ss.main()
        mock_import.assert_not_called()


class SheetSyncJobTests(unittest.TestCase):
    """sheet_sync_job.main() with the sheets, release and database stubbed."""

    def setUp(self):
        import sheet_sync_job

        self.job = sheet_sync_job
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.fingerprints = Path(self.tmp_dir.name) / "fp.txt"
        self.texts = {"shared-id": "shared v1", "joel-id": "joel v1"}
        self.bad = set()
        self.synced = []
        for p in (
            patch.object(self.job, "FINGERPRINT_FILE", str(self.fingerprints)),
            patch.object(self.job, "sheets", return_value=[("Shared", "shared-id"), ("Joel", "joel-id")]),
            patch.object(self.job.sheet_sync, "fetch_csv", side_effect=lambda sheet_id: self.texts[sheet_id]),
            patch.object(self.job.sheet_sync, "parse_rows", side_effect=lambda text: [text]),
            patch.object(self.job.sheet_sync, "sync", side_effect=self._sync),
            patch.object(self.job.release_sync, "sync", side_effect=lambda name, operation, **kw: operation()),
            patch.object(self.job.subprocess, "run"),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _sync(self, owner, rows):
        if owner in self.bad:
            raise ValueError("bad sheet")
        self.synced.append(owner)
        return False

    def test_both_owners_sync_then_only_the_changed_sheet(self):
        self.job.main()
        self.assertEqual(self.synced, ["Shared", "Joel"])
        self.job.main()
        self.assertEqual(self.synced, ["Shared", "Joel"])
        self.texts["shared-id"] = "shared v2"
        self.job.main()
        self.assertEqual(self.synced, ["Shared", "Joel", "Shared"])

    def test_fingerprint_from_the_old_format_resyncs_everything(self):
        self.fingerprints.write_text("ab" * 32)
        self.job.main()
        self.assertEqual(self.synced, ["Shared", "Joel"])

    def test_one_bad_sheet_does_not_block_the_other_and_is_retried(self):
        self.bad.add("Shared")
        with self.assertRaisesRegex(RuntimeError, "Shared"):
            self.job.main()
        self.assertEqual(self.synced, ["Joel"])
        self.assertEqual(list(json.loads(self.fingerprints.read_text())), ["Joel"])
        self.bad.clear()
        self.job.main()
        self.assertEqual(self.synced, ["Joel", "Shared"])

    def test_unreachable_sheet_does_not_block_the_other(self):
        del self.texts["shared-id"]
        with self.assertRaisesRegex(RuntimeError, "Shared"):
            self.job.main()
        self.assertEqual(self.synced, ["Joel"])


class CompletedOrdersTests(unittest.TestCase):
    def setUp(self):
        import sync_completed_orders

        self.sco = sync_completed_orders
        env = patch.dict(os.environ, {"SHEETS_PASSCODE": "x"})
        env.start()
        self.addCleanup(env.stop)

    def _run(self, argv, orders, version=18):
        with patch.object(self.sco.auto_tcgmp_sync, "fetch_orders", return_value=orders) as fetch, \
             patch.object(self.sco.auto_tcgmp_sync, "sheets_post", return_value={"ok": True, "tcgmp": [], "version": version}) as post:
            self.sco.main(argv)
        return fetch, post

    def _order(self, order_id, days_ago):
        from datetime import datetime, timedelta

        created = datetime.now(self.sco.auto_tcgmp_sync.SGT) - timedelta(days=days_ago)
        return {"order_id": order_id, "created_at": created.isoformat(), "items": []}

    def test_default_previews_recent_orders_only(self):
        _, post = self._run([], [self._order("OLD", 30), self._order("NEW", 2)])
        payload = post.call_args.args[1]
        self.assertEqual([o["order_id"] for o in payload["orders"]], ["NEW"])
        self.assertIs(payload["apply"], False)

    def test_named_order_is_synced_whatever_its_age(self):
        fetch, post = self._run(["--order", "OLD", "--apply"], [self._order("OLD", 30)])
        self.assertEqual(fetch.call_args.args[1], ["OLD"])
        self.assertIs(post.call_args.args[1]["apply"], True)

    def test_an_older_script_only_previews(self):
        _, post = self._run(["--apply"], [self._order("NEW", 2)], version=17)
        self.assertIs(post.call_args.args[1]["apply"], False)

    def test_nothing_to_sync_never_calls_the_sheets(self):
        _, post = self._run([], [])
        post.assert_not_called()

    def test_fetch_orders_keeps_only_the_wanted_statuses(self):
        ats = self.sco.auto_tcgmp_sync
        statuses = {"A": 1, "B": 9, "C": 3}

        def get(url, **kw):
            resp = MagicMock()
            if url.endswith("view-all"):
                resp.json.return_value = {"data": {"data": [{"type": 1, "ref_id": i} for i in "ABCB"]}}
            else:
                oid = url.rsplit("/", 1)[1]
                resp.json.return_value = {"data": {"data": [{"order_id": oid, "status": statuses[oid], "created_date": "25/12/2026 10:00", "items": []}]}}
            return resp

        with patch.object(ats.tcgmarketplace, "get_token", return_value="t"), patch.object(ats.requests, "get", side_effect=get), \
             patch.object(ats, "saved_state", return_value={}):
            self.assertEqual([o["order_id"] for o in ats.fetch_pending()], ["A"])
            self.assertEqual([o["order_id"] for o in ats.fetch_orders({2, 7, 9})], ["B"])


class ListingSalesTests(unittest.TestCase):
    def setUp(self):
        import listing_sales

        self.ls = listing_sales
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.sales_file = Path(self.tmp_dir.name) / "listing_sales.json"
        self.watchlist_file = Path(self.tmp_dir.name) / "watchlist.json"
        self.watchlist_file.write_text(json.dumps({"items": [
            {"name": "Sol Ring", "owner": "Shared", "card_id": "sol", "printing": "Foil", "tcgmarketplace_listing_key": "1|1|en|NM"},
            {"name": "Sol Ring", "owner": "Joel", "card_id": "sol", "printing": "Foil", "tcgmarketplace_listing_key": "1|1|en|NM"},
            {"name": "Unlisted", "owner": "Shared", "card_id": "x", "printing": "Normal"},
        ]}))

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _record(self, previous, current, now):
        return self.ls.record_drops(previous, current, now=now, sales_file=self.sales_file, watchlist_file=self.watchlist_file)

    def _saved(self):
        return json.loads(self.sales_file.read_text())["drops"]

    def test_find_drops_counts_lower_quantity_and_gone_listings_only(self):
        previous = {"a": {"quantity": 2, "price": 5.0}, "b": {"quantity": 1, "price": 9.0}, "c": {"quantity": 1, "price": 1.0}}
        current = {"a": {"quantity": 1, "price": 5.0}, "c": {"quantity": 3, "price": 1.0}, "d": {"quantity": 1, "price": 2.0}}
        drops = {d["key"]: (d["qty_before"], d["qty_after"], d["price"]) for d in self.ls.find_drops(previous, current)}
        self.assertEqual(drops, {"a": (2, 1, 5.0), "b": (1, 0, 9.0)})

    def test_empty_shop_read_is_held_then_compared_against_what_came_before(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        before = {"a": {"quantity": 1, "price": 1.0}, "b": {"quantity": 2, "price": 2.0}}
        self.assertEqual(self._record(before, {}, now), [])
        self.assertEqual(self._saved(), [])
        # Listings back: only what really went since before the empty read.
        drops = self._record({}, {"a": {"quantity": 1, "price": 1.0}, "b": {"quantity": 1, "price": 2.0}}, now)
        self.assertEqual([(d["key"], d["qty_before"], d["qty_after"]) for d in drops], [("b", 2, 1)])
        self.assertNotIn("held_before_empty", json.loads(self.sales_file.read_text()))

    def test_empty_shop_read_twice_in_a_row_counts_as_sold_out(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        self._record({"a": {"quantity": 1, "price": 1.0}}, {}, now)
        drops = self._record({}, {}, now)
        self.assertEqual([(d["key"], d["qty_before"], d["qty_after"]) for d in drops], [("a", 1, 0)])

    def test_record_drops_saves_matching_cards_for_every_owner(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        self._record({"1|1|en|NM": {"quantity": 1, "price": 27.9}, "2|0|en|NM": {"quantity": 1, "price": 1.0}},
                     {"2|0|en|NM": {"quantity": 1, "price": 1.0}}, now)
        [drop] = self._saved()
        self.assertEqual(drop["id"], "1|1|en|NM@" + now.isoformat())
        self.assertEqual(sorted(c["owner"] for c in drop["cards"]), ["Joel", "Shared"])
        self.assertEqual(drop["cards"][0]["card_id"], "sol")

    def test_record_drops_prunes_old_entries_and_keeps_recent_ones(self):
        from datetime import datetime, timedelta, timezone

        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        self._record({"1|1|en|NM": {"quantity": 2, "price": 1.0}}, {"1|1|en|NM": {"quantity": 1, "price": 1.0}}, start)
        self._record({"1|1|en|NM": {"quantity": 1, "price": 1.0}}, {"1|1|en|NM": {"quantity": 0, "price": 1.0}}, start + timedelta(days=10))
        self.assertEqual(len(self._saved()), 2)
        self._record({}, {}, start + timedelta(days=self.ls.RECENT_DAYS + 1))
        self.assertEqual([d["qty_before"] for d in self._saved()], [1])

    def test_record_drops_leaves_file_alone_when_nothing_changed(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        self._record({}, {}, now)
        before = self.sales_file.stat().st_mtime_ns
        self.assertEqual(self._record({"a": {"quantity": 1, "price": 1.0}}, {"a": {"quantity": 1, "price": 1.0}}, now), [])
        self.assertEqual(self.sales_file.stat().st_mtime_ns, before)


class DailyMessageTests(unittest.TestCase):
    def _text(self, orders=(), problems=(), statuses=(), missing=()):
        import daily_message
        now = datetime(2026, 12, 26, 9, tzinfo=timezone(timedelta(hours=8)))
        return daily_message.text(now, dict(problems), {"orders": list(orders), "missing": list(missing)}, dict(statuses))

    def _order(self, status, tcgmp="", paid="2026-12-26T00:00:00Z", **extra):
        return {"id": "o1", "status": status, "name": "Card", "owner": "Shared", "qty": 1, "tcgmp": tcgmp, "paid": paid,
                "offered": paid, "pulls": [{"location": "B01-02", "row": 3, "qty": 1}], "pulledOn": "", **extra}

    def test_three_lines_when_all_is_well(self):
        text = self._text([self._order("Paid", "A"), self._order("Paid", "A", pulledOn="2026-12-26"), self._order("Sold", "B")])
        self.assertEqual(len(text.split("\n")), 3)
        self.assertIn("all well", text)
        self.assertIn("1 order to drop off, 1 card still to pull", text)

    def test_problems_come_first_then_what_waits_on_you(self):
        text = self._text(
            [self._order("Paid", "OLD", paid="2026-12-20T00:00:00Z"), self._order("Paid", "GONE", paid="2026-12-20T00:00:00Z"),
             self._order("Put back"), self._order("Awaiting payment", paid="2026-12-22T00:00:00Z")],
            {"x": "SG1: it's <odd>"}, {"GONE": 4}, [{"name": "Lost", "owner": "Joel", "location": "B02-01", "since": "2026-12-25T00:00:00Z"}])
        places = [text.index(w) for w in ("it's &lt;odd&gt;", "Put these back", "Lost (Joel, B02-01), 1 day", "OLD: 1 card, 6 days", "not paid or pulled")]
        self.assertEqual(places, sorted(places))
        self.assertNotIn("GONE", text)

    def test_listing_drop_message_names_the_card(self):
        import listing_sales

        drop = {"key": "1|1|en|NM", "qty_before": 2, "qty_after": 1, "price": 27.9,
                "cards": [{"name": "Sol Ring", "set_name": "Set", "printing": "Foil"}]}
        with patch("telegram_notify.send_message_with_buttons") as mock_send:
            listing_sales.notify([drop])
            listing_sales.notify([])
        mock_send.assert_called_once()
        self.assertIn("Sol Ring (Set, Foil): 2 → 1 at $27.90", mock_send.call_args.args[0])


class AppRouteTests(unittest.TestCase):
    """Exercise the Flask routes that don't need network access
    (Scryfall/Card Kingdom search is out of scope here — no network calls
    in this test suite)."""

    @classmethod
    def setUpClass(cls):
        import app as flask_app_module

        cls.app = flask_app_module.app
        cls.app.testing = True

    def setUp(self):
        db.init_db()
        self.client = self.app.test_client()

    def test_market_deals_falls_back_to_local_copy_when_offline(self):
        import app as flask_app_module

        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "deals.json"
            local.write_text(json.dumps({"deals": [{"name": "Local Deal"}]}))
            with patch.object(flask_app_module.requests, "get", side_effect=flask_app_module.requests.ConnectionError("offline")), \
                 patch.object(flask_app_module, "MARKET_DEALS_FILE", str(local)):
                resp = self.client.get("/api/market-deals")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.get_json()["deals"][0]["name"], "Local Deal")

    def test_watchlist_and_owners_endpoints(self):
        resp = self.client.get("/api/watchlist")
        self.assertEqual(resp.status_code, 200)
        self.assertIsInstance(resp.get_json(), list)

        resp = self.client.get("/api/owners")
        self.assertEqual(resp.status_code, 200)
        self.assertIsInstance(resp.get_json(), list)

    def test_index_page_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)

    def test_unknown_import_job_status_404s(self):
        resp = self.client.get("/api/watchlist/import/not-a-real-job-id/status")
        self.assertEqual(resp.status_code, 404)

    def test_watchlist_add_requires_fields(self):
        resp = self.client.post("/api/watchlist", json={})
        self.assertEqual(resp.status_code, 400)

    def test_history_merges_all_cards_backfill_without_writing_to_db(self):
        import app as flask_app_module

        item = db.add_to_watchlist(
            {
                "variant_id": "history-merge-test:nonfoil",
                "card_id": "history-merge-test",
                "game": "Magic: The Gathering",
                "name": "History Merge Card",
                "set_name": "Test Set",
                "condition": "Near Mint",
                "printing": "Normal",
                "owner": "HistoryMergeTest",
                "mtgjson_id": "fake-mtgjson-uuid",
                "price": 5.00,  # seeds one local point "today"
            }
        )
        local_date = db.get_history("history-merge-test:nonfoil", kind="market")[0]["recorded_at"][:10]

        backfill_history = [
            {"date": "2026-01-01", "price": 1.00},
            {"date": "2026-01-02", "price": 1.50},
            {"date": local_date, "price": 999.00},  # same day as the local point — local must win
        ]

        try:
            with patch.object(
                flask_app_module.all_cards_lookup,
                "get_by_uuid",
                return_value={"name": "History Merge Card", "set": "tst", "history": backfill_history},
            ):
                resp = self.client.get(f"/api/watchlist/{item['id']}/history")
            self.assertEqual(resp.status_code, 200)
            history = resp.get_json()

            self.assertEqual([h["price"] for h in history], [1.00, 1.50, 5.00])  # sorted, local wins the overlap
            self.assertEqual(len(history), 3)

            # The merge must be response-only — nothing gets written back
            # into tcg_prices.db (that's the whole point of doing this at
            # read time instead of backfilling the file).
            raw_local_history = db.get_history("history-merge-test:nonfoil", kind="market")
            self.assertEqual(len(raw_local_history), 1)
        finally:
            db.remove_from_watchlist(item["id"])


class TestBulkListConditionCodes(unittest.TestCase):
    """TCGMP wants grade codes; the watchlist holds the app's full names."""

    def test_app_names_are_sent_as_codes(self):
        import tcgmarketplace
        item = {"product_id": 1, "quantity": 1, "price": 1}
        names = ["Near Mint", "Lightly Played", "Damaged", "NM", None]
        with mock.patch.object(tcgmarketplace._session, "post") as post:
            tcgmarketplace.bulk_list([dict(item, condition=c) for c in names], "token")
        self.assertEqual([p["condition"] for p in post.call_args.kwargs["json"]],
                         ["NM", "SP", "DMG", "NM", "NM"])

class TestAutoListingRoutes(unittest.TestCase):
    def _list(self, items, orders=(), live=None):
        """Runs list_on_tcgmp over `items`; the cards it sent to TCGMP."""
        import list_on_tcgmp
        from stock import Stock

        card = {"name": "X", "set_name": "Set", "quantity": 3, "printing": "Normal"}
        with tempfile.TemporaryDirectory() as d:
            watchlist = Path(d) / "watchlist.json"
            watchlist.write_text(json.dumps({"items": [dict(card, **i) for i in items]}))
            with mock.patch.object(list_on_tcgmp, "WATCHLIST_FILE", watchlist), \
                 mock.patch.object(list_on_tcgmp, "KEEP_FLAGS_FILE", Path(d) / "none.json"), \
                 mock.patch.object(list_on_tcgmp.tcgmarketplace, "find_id", return_value=7), \
                 mock.patch.object(list_on_tcgmp.tcgmarketplace, "get_my_listings", return_value=live or {}), \
                 mock.patch.object(list_on_tcgmp.stock, "load", side_effect=lambda data: Stock(data["items"], orders)), \
                 mock.patch.object(list_on_tcgmp.tcgmarketplace, "bulk_list") as bulk_list, \
                 mock.patch.dict("os.environ", {"TCGMP_TOKEN": "x"}), \
                 mock.patch("sys.argv", ["list_on_tcgmp.py", "--no-refresh"]):
                list_on_tcgmp.main()
        return bulk_list

    def test_doubtful_prices_are_held_for_every_owner(self):
        self._list([
            # TCGMP under a third of Card Kingdom's price.
            {"owner": "Shared", "latest_price": 5.0, "tcgmarketplace_price": 1.0},
            {"owner": "Joel", "latest_price": 5.0, "tcgmarketplace_price": 0.5},
            # No price to go on at all.
            {"owner": "Shared", "latest_price": None, "tcgmarketplace_price": None},
        ]).assert_not_called()

    def test_no_competing_listing_auto_lists_at_card_kingdoms_price(self):
        bulk_list = self._list([{"owner": "Shared", "latest_price": 5.0, "tcgmarketplace_price": None}])
        bulk_list.assert_called_once()
        self.assertIn("5.0", str(bulk_list.call_args))

    CARD = {"owner": "Shared", "quantity": 1, "card_id": "a", "latest_price": 0.5, "tcgmarketplace_price": None,
            "tcgmarketplace_listing_key": "7|0|en|NM"}
    SALE = {"owner": "Shared", "status": "Paid", "scryfallId": "a", "finish": "normal", "qty": 1, "tcgmp": "SG1",
            "pulls": [{"row": 2, "qty": 1}], "pulledOn": None}

    def test_a_sold_card_waiting_to_be_pulled_is_not_listed_again(self):
        self._list([self.CARD], [self.SALE]).assert_not_called()
        self._list([dict(self.CARD, quantity=3)], [self.SALE]).assert_called_once()

    def test_nothing_is_listed_when_the_orders_cannot_be_read(self):
        with mock.patch("stock.Stock", side_effect=RuntimeError("sheet down")), \
             mock.patch("tcgmarketplace._session.post") as post, self.assertRaises(SystemExit):
            self._list([self.CARD])
        post.assert_not_called()

    def test_owners_sharing_a_listing_are_counted_together(self):
        two = [dict(self.CARD, quantity=2), dict(self.CARD, owner="Joel", quantity=2)]
        sent = self._list(two, live={"7|0|en|NM": {"quantity": 1, "price": 1}}).call_args.args[0]
        # 2 Shared + 1 Joel (he keeps one) - 1 already live.
        self.assertEqual(sum(i["quantity"] for i in sent), 2)
        self._list(two, live={"7|0|en|NM": {"quantity": 3, "price": 1}}).assert_not_called()

    def test_joels_dearer_cards_still_wait_for_approval(self):
        self._list([{"owner": "Joel", "latest_price": 5.0, "tcgmarketplace_price": None}]).assert_not_called()


class TestListOneCardChecksLiveListings(unittest.TestCase):
    def test_second_tap_does_not_list_a_foil_again(self):
        import list_one_card
        tm = list_one_card.tcgmarketplace
        item = {"variant_id": "v", "name": "X", "set_name": "Set", "printing": "Foil", "owner": "Shared",
                "quantity": 1, "latest_price": 5.0, "tcgmarketplace_price": 5.0, "condition": "Near Mint"}
        with tempfile.TemporaryDirectory() as d:
            watchlist = Path(d) / "watchlist.json"
            watchlist.write_text(json.dumps({"items": [item]}))
            with mock.patch.object(list_one_card, "WATCHLIST_FILE", watchlist), \
                 mock.patch.object(tm, "find_id", return_value=7), \
                 mock.patch.object(tm, "get_my_listings", return_value={"7|1|en|NM": {"quantity": 1, "price": 5}}), \
                 mock.patch.object(tm, "bulk_list") as bulk_list, \
                 mock.patch.object(list_one_card.stock, "load", side_effect=lambda data: list_one_card.stock.Stock(data["items"])), \
                 mock.patch("sys.argv", ["list_one_card.py", "v"]):
                try:
                    list_one_card.main()
                except SystemExit:
                    pass
        bulk_list.assert_not_called()

    def test_second_tap_does_not_list_again(self):
        import list_one_card
        tm = list_one_card.tcgmarketplace
        item = {"variant_id": "v", "name": "X", "set_name": "Set", "printing": "Normal", "owner": "Shared",
                "quantity": 1, "latest_price": 5.0, "tcgmarketplace_price": 5.0, "condition": "Near Mint"}
        with tempfile.TemporaryDirectory() as d:
            watchlist = Path(d) / "watchlist.json"
            watchlist.write_text(json.dumps({"items": [item]}))
            for live, calls in (({}, 1), ({tm.card_listing_key(7, "Normal", None, "Near Mint"): {"quantity": 1, "price": 5}}, 0)):
                with mock.patch.object(list_one_card, "WATCHLIST_FILE", watchlist), \
                     mock.patch.object(tm, "find_id", return_value=7), \
                     mock.patch.object(tm, "get_my_listings", return_value=live), \
                     mock.patch.object(tm, "get_token", return_value="t"), \
                     mock.patch.object(tm, "bulk_list") as bulk_list, \
                     mock.patch.object(list_one_card.stock, "load", side_effect=lambda data: list_one_card.stock.Stock(data["items"])), \
                 mock.patch("sys.argv", ["list_one_card.py", "v"]):
                    try:
                        list_one_card.main()
                    except SystemExit:
                        pass
                self.assertEqual(bulk_list.call_count, calls)

class FakeShop:
    """TCGMP's shop, as far as the repricer sees it."""

    def __init__(self, listings, lose=0, broken_list=0):
        self.rows = {n: {"listing_id": n, "key": k, "product_id": int(k.split("|")[0]), "quantity": q, "price": p}
                     for n, (k, q, p) in enumerate(listings, 1)}
        self.lose, self.broken_list = lose, broken_list

    def live(self):
        return [dict(r) for r in self.rows.values()]

    def delete(self, url, json, headers, timeout):
        for i in json["list"]:
            self.rows.pop(i, None)
        return mock.Mock()

    def bulk_list(self, items, token):
        if self.lose:
            self.lose -= 1
            return
        for i in items:
            n = max(self.rows, default=100) + 1
            self.rows[n] = {"listing_id": n, "key": f"{i['product_id']}|{i['foil']}|{i['language'].lower()}|{i['condition']}",
                            "product_id": i["product_id"], "quantity": i["quantity"], "price": i["price"]}
        if self.broken_list:
            self.broken_list -= 1
            raise RuntimeError("timed out")

    def summary(self):
        out = {}
        for r in self.rows.values():
            q, _ = out.get(r["key"], (0, 0))
            out[r["key"]] = (q + r["quantity"], r["price"])
        return out


class RepriceTests(unittest.TestCase):
    KEY = "7|0|en|NM"

    def card(self, **over):
        return {"owner": "Shared", "name": "X", "set_name": "Set", "set_code": "x", "collector_number": "1", "card_id": "a",
                "printing": "Normal", "quantity": 2, "latest_price": 5.0, "tcgmarketplace_price": 3.0,
                "tcgmarketplace_listing_key": self.KEY, **over}

    def run_it(self, shop, items, orders=(), args=(), ledger=None):
        """Runs the repricer; (failed, what it saved in the ledger)."""
        import relist_undercut as r
        from stock import Stock
        with tempfile.TemporaryDirectory() as d:
            watchlist, book = Path(d) / "watchlist.json", Path(d) / "pending.json"
            watchlist.write_text(json.dumps({"items": items}))
            if ledger is not None:
                book.write_text(json.dumps(ledger))
            with mock.patch.object(r, "WATCHLIST_FILE", watchlist), mock.patch.object(r, "LEDGER", book), \
                 mock.patch.object(r, "CHECK_WAIT", 0), mock.patch.object(r, "live_listings", shop.live), \
                 mock.patch.object(r.stock, "load", side_effect=lambda data: Stock(data["items"], orders)), \
                 mock.patch.object(r.tcgmarketplace, "get_token", return_value="t"), \
                 mock.patch.object(r.tcgmarketplace, "bulk_list", shop.bulk_list), \
                 mock.patch.object(r.tcgmarketplace, "export_my_listings"), \
                 mock.patch.object(r.tcgmarketplace._session, "post", shop.delete), \
                 mock.patch.dict("os.environ", {"GITHUB_ACTIONS": ""}), \
                 mock.patch("sys.argv", ["relist_undercut.py", *args]):
                try:
                    r.main()
                    failed = False
                except SystemExit:
                    failed = True
            return failed, json.loads(book.read_text()) if book.exists() else None

    def test_a_listing_two_owners_share_keeps_its_quantity(self):
        shop = FakeShop([(self.KEY, 3, 4.0)])
        failed, left = self.run_it(shop, [self.card(), self.card(owner="Joel", quantity=1)])
        self.assertEqual((failed, left, shop.summary()), (False, [], {self.KEY: (3, 2.99)}))

    def test_too_many_copies_are_cut_to_what_is_in_stock_and_unsold(self):
        shop = FakeShop([(self.KEY, 8, 2.99)])
        sale = {"owner": "Shared", "status": "Paid", "scryfallId": "a", "finish": "normal", "qty": 1, "pulls": [{"row": 2, "qty": 1}]}
        self.run_it(shop, [self.card(quantity=3)], [sale])
        self.assertEqual(shop.summary(), {self.KEY: (2, 2.99)})

    def test_cutting_a_listing_holds_joels_play_copy_back(self):
        shop = FakeShop([(self.KEY, 4, 2.99)])
        self.run_it(shop, [self.card(quantity=1), self.card(owner="Joel", quantity=1)])
        self.assertEqual(shop.summary(), {self.KEY: (1, 2.99)})
        shop = FakeShop([(self.KEY, 2, 2.99)])  # listed on purpose, within stock
        self.run_it(shop, [self.card(quantity=1), self.card(owner="Joel", quantity=1)])
        self.assertEqual(shop.summary(), {self.KEY: (2, 2.99)})

    def test_preview_changes_nothing(self):
        shop = FakeShop([(self.KEY, 8, 4.0)])
        self.assertEqual(self.run_it(shop, [self.card()], args=["--dry-run"]), (False, None))
        self.assertEqual(shop.summary(), {self.KEY: (8, 4.0)})

    def test_a_listing_under_gog_cash_is_raised(self):
        # GOG pays 1.15 x 2 = 2.30; 2.00 less TCGMP's 4% is under that.
        shop = FakeShop([(self.KEY, 1, 2.0)])
        self.run_it(shop, [self.card(cardkingdom_buylist_price=2.0, tcgmarketplace_price=2.1)])
        price = shop.summary()[self.KEY][1]
        self.assertGreater(price * 0.96, 2.3)

    def test_a_failed_relist_is_tried_again(self):
        shop = FakeShop([(self.KEY, 2, 4.0)], lose=1)
        failed, left = self.run_it(shop, [self.card()])
        self.assertEqual((failed, left, shop.summary()), (False, [], {self.KEY: (2, 2.99)}))

    def test_an_error_after_listing_does_not_list_twice(self):
        shop = FakeShop([(self.KEY, 2, 4.0)], broken_list=1)
        self.run_it(shop, [self.card()])
        self.assertEqual(shop.summary(), {self.KEY: (2, 2.99)})

    def test_lost_listings_stop_the_run_and_come_back_next_time(self):
        other = "8|0|en|NM"
        shop = FakeShop([(self.KEY, 2, 4.0), (other, 1, 9.0)], lose=9)
        failed, left = self.run_it(shop, [self.card()])
        self.assertTrue(failed)
        self.assertEqual([e["key"] for e in left], [self.KEY])
        self.assertEqual(shop.summary(), {other: (1, 9.0)})
        shop.lose = 0
        failed, left = self.run_it(shop, [self.card()], ledger=left)
        self.assertEqual((failed, left, shop.summary()[self.KEY]), (False, [], (2, 2.99)))

    def test_a_lost_listing_that_has_since_sold_is_not_restored(self):
        shop = FakeShop([("8|0|en|NM", 1, 9.0)], lose=0)
        entry = {"key": self.KEY, "name": "X", "listing": {"product_id": 7, "quantity": 2, "price": 2.99,
                                                          "language": "EN", "condition": "NM", "foil": 0}}
        sale = {"owner": "Shared", "status": "Paid", "scryfallId": "a", "finish": "normal", "qty": 2, "pulls": [{"row": 2, "qty": 2}]}
        self.run_it(shop, [self.card()], [sale], ledger=[entry])
        self.assertNotIn(self.KEY, shop.summary())

    def test_two_versions_on_one_product_are_left_alone(self):
        shop = FakeShop([(self.KEY, 5, 4.0)])
        self.run_it(shop, [self.card(), self.card(collector_number="334", card_id="b")])
        self.assertEqual(shop.summary(), {self.KEY: (5, 4.0)})


class ConditionTests(unittest.TestCase):
    """Played copies: priced lower, sold as what they are."""

    CARD = {"name": "X", "latest_price": 10.0, "cardkingdom_buylist_price": 4.0, "condition": "Lightly Played"}

    def _get_price(self, condition, **asks):
        import tcgmarketplace as t
        listings = [{"price": p, "crd_foil": "0", "crd_language": "EN", "crd_condition": c} for c, p in asks.items()]
        with patch.object(t, "_get_listings", return_value=listings):
            return t.get_price(1, lang="en", condition=condition)

    def test_better_copies_count_for_what_they_would_ask_played(self):
        self.assertEqual(self._get_price("Lightly Played", NM=10.0), 8.5)
        self.assertEqual(self._get_price("Lightly Played", NM=10.0, SP=7.0), 7.0)
        self.assertEqual(self._get_price("Heavily Played", NM=10.0, SP=8.0), 4.71)
        self.assertEqual(self._get_price("Near Mint", NM=10.0, SP=7.0), 10.0)
        self.assertEqual(self._get_price(None, NM=10.0, SP=7.0), 7.0)

    def test_played_copies_never_ask_the_near_mint_price(self):
        import list_on_tcgmp as l
        for name, price in (("Near Mint", 10.0), ("Lightly Played", 8.5), ("Moderately Played", 7.0), ("Heavily Played", 5.0), ("Damaged", 3.0)):
            self.assertEqual(l._sell_route(dict(self.CARD, condition=name)), ("list", price))
        self.assertAlmostEqual(l.price_floor(self.CARD), l.price_floor(dict(self.CARD, condition="Near Mint")) * 0.85)
        self.assertEqual(l._sell_route(dict(self.CARD, condition="Sorta Ok")), ("review", None))

    def test_unknown_condition_is_never_sent_or_taken_for_near_mint(self):
        import tcgmarketplace as t
        with patch.object(t._session, "post") as post, self.assertRaises(ValueError):
            t.bulk_list([{"product_id": 1, "quantity": 1, "price": 1, "condition": c} for c in ("NM", "Sorta Ok")], "token")
        post.assert_not_called()
        self.assertEqual(t.card_listing_key(1, "normal", "en", "Sorta Ok"), "1|0|en|?")
        self.assertEqual([t.condition_code(c) for c in (None, "", "sp", "Slightly Played", "near mint")], ["NM", "NM", "SP", "SP", "NM"])

    def test_a_sale_holds_copies_in_its_own_condition(self):
        import stock
        nm = {"owner": "Shared", "card_id": "c", "printing": "Normal", "quantity": 2, "set_code": "x", "collector_number": "1", "condition": "Near Mint"}
        sp = dict(nm, condition="Lightly Played")
        free = lambda **k: [stock.Stock([nm, sp], **k).free(i) for i in (nm, sp)]
        order = {"owner": "Shared", "scryfallId": "c", "finish": "normal", "status": "Awaiting payment", "qty": 1}
        self.assertEqual(free(sheet_orders=[dict(order, condition="NM")]), [1, 2])
        self.assertEqual(free(sheet_orders=[order]), [1, 1])  # not said: held from both
        paid = dict(order, status="Paid", condition="SP", pulls=[{"qty": 1, "condition": "SP"}])
        self.assertEqual(free(sheet_orders=[paid]), [2, 1])
        line = {"name": "[X] C", "collector": "1", "foil": "0", "quantity": 1, "condition": "SP"}
        self.assertEqual(free(pending=[{"order_id": "A", "items": [line]}]), [2, 1])
        self.assertEqual(free(holds=[{"order": "B", "set": "x", "collector": "1", "qty": 1, "condition": "NM"}]), [1, 2])

    def test_the_script_and_dashboard_agree(self):
        import re
        import tcgmarketplace as t
        root = Path(__file__).parent
        script = (root / "google_apps_script.js").read_text()
        words = dict(re.findall(r'(\w+): "(\w+)"', re.search(r"const CONDITION_CODES = \{(.*?)\};", script, re.S)[1]))
        self.assertGreater(len(words), 15)
        for word, code in words.items():
            self.assertEqual(t.condition_code(manabox_import._normalize_condition(word)), code, word)
        shares = re.search(r"const CONDITION_SHARE = (\{.*?\});", (root / "docs" / "index.html").read_text())[1]
        self.assertEqual({t.condition_code(k): v for k, v in json.loads(shares).items()}, t.CONDITION_SHARE)


class StockTests(unittest.TestCase):
    ITEM = {"owner": "Shared", "name": "X", "set_code": "MH3", "collector_number": "5", "card_id": "a", "printing": "Foil", "quantity": 3}

    def test_what_counts_as_already_gone(self):
        from stock import Stock
        sale = {"owner": "Joel", "status": "Paid", "scryfallId": "a", "finish": "foil", "qty": 1, "name": "X", "tcgmp": "SG1",
                "pulls": [{"row": 2, "qty": 1, "pullOwner": "Shared"}]}
        now = "2026-12-25T12:00:00+00:00"
        free = lambda orders, pending=(): Stock([self.ITEM], orders, pending, now).free(self.ITEM)
        self.assertEqual(free([sale]), 2)
        self.assertEqual(free([dict(sale, pulledOn="2026-12-25T10:00:00.000Z")]), 3)  # already out of the count
        self.assertEqual(free([dict(sale, pulledOn="2026-12-25T11:58:00.000Z")]), 2)  # maybe not yet
        self.assertEqual(free([dict(sale, status="Cancelled")]), 3)
        order = {"order_id": "SG1", "items": [{"name": "[MH3] X (V1)", "foil": "1", "collector": "5", "quantity": 1}]}
        self.assertEqual(free([], [order]), 2)
        self.assertEqual(free([sale], [order]), 2)  # in the sheet already: counted once
        self.assertEqual(free([dict(sale, pulls=[], short=1)]), 2)  # a missing copy still needs replacing


class OrderProblemTests(unittest.TestCase):
    def test_each_problem_is_told_once(self):
        import auto_tcgmp_sync as a
        rows = [{"orderId": "SG1", "lineKey": "SG1:0", "card": "[X] A", "action": "unmatched", "why": "no copy"},
                {"orderId": "SG2", "lineKey": "SG2:0", "card": "[X] B", "action": "linked", "wrongVersion": "other"},
                {"orderId": "SG3", "lineKey": "SG3:0", "card": "[X] C", "action": "linked"}]
        found = a.problems_in(rows)
        self.assertEqual(sorted(found), ["SG1:0", "SG2:0"])
        with mock.patch.object(a.telegram_notify, "send_message") as send:
            noon = datetime(2026, 12, 26, 12, tzinfo=a.SGT)
            told = a.tell_about(found, {}, noon)
            a.tell_about(found, told, noon)
            send.assert_called_once()
            a.tell_about(dict(found, new="x"), told, datetime(2026, 12, 27, 3, tzinfo=a.SGT))  # not overnight
            send.assert_called_once()

    def test_a_message_that_was_not_sent_is_not_marked_told(self):
        import auto_tcgmp_sync as a
        with mock.patch.object(a.telegram_notify, "send_message", return_value=False):
            self.assertEqual(a.tell_about({"k": "why"}, {}, datetime(2026, 12, 26, 12, tzinfo=a.SGT)), {})


class OrderJobTests(unittest.TestCase):
    """auto_tcgmp_sync.run() against a pretend TCGMP and Apps Script."""

    def setUp(self):
        import auto_tcgmp_sync as a
        self.a = a
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "tcgmp_orders.json"
        self.noon = datetime(2026, 12, 26, 12, tzinfo=a.SGT)
        self.notified, self.status, self.sheet = [], {}, []
        self.version, self.refuse, self.unmatched, self.extra = 18, set(), set(), []
        self.posts, self.sent, self.asked = [], [], []
        self.notifications_down = False
        for p in (patch.object(a, "OUT", self.out), patch.object(a.tcgmarketplace, "get_token", return_value="t"),
                  patch.object(a.tcgmarketplace, "_fetch_printing_number", return_value="7"),
                  patch.object(a.requests, "get", side_effect=self._get), patch.object(a, "sheets_post", side_effect=self._post),
                  patch.object(a.telegram_notify, "send_message", side_effect=lambda t: self.sent.append(t) or True),
                  patch.dict(os.environ, {"SHEETS_PASSCODE": "x", "ORDERS_CHECK_IN_URL": "https://watch.test/ping"})):
            p.start()
            self.addCleanup(p.stop)

    def _get(self, url, **kw):
        import requests
        resp = MagicMock()
        last = url.rsplit("/", 1)[1]
        self.asked.append(last)
        if last == "view-all":
            if self.notifications_down:
                raise requests.ConnectionError("down")
            resp.json.return_value = {"data": {"data": [{"type": 1, "ref_id": i} for i in self.notified]}}
        elif last != "ping":
            if self.status.get(last) == "down":
                resp.raise_for_status.side_effect = requests.HTTPError("500")
            resp.json.return_value = {"data": {"data": [{
                "order_id": last, "status": self.status.get(last), "created_date": "25/12/2026 10:00", "buyer_username": "SECRET",
                "customer_username": "SECRET", "items": [{"name": "[X] Card", "quantity": 1, "product_id": 5}]}]}}
        return resp

    def _post(self, passcode, payload):
        self.posts.append(payload)
        if payload["action"] == "list":
            return {"ok": True, "orders": self.sheet, "version": self.version}
        if payload["action"] == "audit":
            return {"ok": True, "orders": [], "rows": [{"owner": "Joel", "row": 9, "name": "Stray", "scryfallId": "s", "qty": 1, "sold": 0, "pulled": 1}], "missing": [], "decks": []}
        if payload["action"] == "cancel":
            if payload["id"] in self.refuse:
                raise RuntimeError("no")
            return {"ok": True}
        if payload["action"] == "droppedOffMany":
            if payload["orders"][0]["id"] in self.refuse:
                raise RuntimeError("no")
            return {"ok": True}
        return {"ok": True, "version": self.version, "tcgmp": [
            {"orderId": o["order_id"], "lineKey": o["order_id"] + ":0", "card": "[X] Card", "why": "no copy",
             "action": "unmatched" if o["order_id"] in self.unmatched else "linked"} for o in payload["orders"]] + self.extra}

    def _run(self, daily_sent=True):
        self.posts, self.sent, self.asked = [], [], []
        if daily_sent:
            state = json.loads(self.out.read_text()) if self.out.exists() else {}
            self.out.write_text(json.dumps({"following": {}, **state, "daily": "2026-12-26"}))
        self.a.run(self.noon)
        return json.loads(self.out.read_text())

    def test_the_daily_message_goes_out_once_and_repeats_problems(self):
        self.status = {"A": 5}
        self.sheet = [self._paid("A", "o1", qty=1)]
        self._run(daily_sent=False)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Orders, 26 Dec", self.sent[0])
        self.assertIn("TCGMP status 5", self.sent[0])
        self.assertNotIn("add up", self.sent[0])  # the script is too old to be checked
        self._run(daily_sent=False)
        self.assertEqual(self.sent, [])
        self.noon += timedelta(days=1)
        self.version = 20
        self._run(daily_sent=False)
        self.assertIn("TCGMP status 5", self.sent[0])
        self.assertIn("Joel row 9 Stray: Pulled is 1, but 0 accounted for", self.sent[0])

    def test_a_cancelled_order_is_cancelled_in_the_sheet(self):
        self.status = {"A": 4, "B": 1}
        self.sheet = [self._paid("A", "o1", pulls=[{"row": 1, "location": "B01-02"}]), self._paid("A", "o2", pulledOn=""), self._paid("B", "o3")]
        cancelled = lambda: [(p["id"], p["toPutBack"]) for p in self.posts if p["action"] == "cancel"]
        self.noon = self.noon.replace(hour=2)
        self._run()
        self.assertEqual((cancelled(), self.sent), ([], []))  # nobody would hear about it now
        self.noon = self.noon.replace(hour=12)
        self._run()
        self.assertEqual(cancelled(), [("o1", True), ("o2", True)])
        self.assertIn("Put it back in B01-02, then tap Back in slot", self.sent[0])
        self.assertEqual(self._dropped(), [])
        self.refuse = {"o1"}
        self.out.unlink()
        self._run()
        self.assertIn("couldn't be cancelled", self.sent[0])

    def test_a_cancelled_order_nobody_has_cards_for_is_forgotten(self):
        self.notified, self.status, self.unmatched = ["A"], {"A": 1}, {"A"}
        self._run()
        self.status["A"] = 4
        state = self._run()
        self.assertEqual((state["following"], state["problems"], self.sent), ({}, {}, []))

    def test_a_changed_order_is_told(self):
        self.notified, self.status = ["A"], {"A": 1}
        self.extra = [{"orderId": "A", "lineKey": "A:o9", "card": "Card", "action": "extra", "problem": "the buyer's order doesn't have it"}]
        self._run()
        self.assertIn("the buyer's order doesn't have it", self.sent[0])

    def test_a_short_order_is_never_dropped_off(self):
        self.status = {"A": 7}
        self.sheet = [self._paid("A", "o1", short=1)]
        self._run()
        self.assertEqual(self._dropped(), [])
        self.assertIn("doesn't say which copy", self.sent[0])

    def test_holds_are_only_cleared_when_every_order_could_be_read(self):
        self.notified, self.status = ["A", "B"], {"A": 1, "B": "down"}
        everything = lambda: [p["all"] for p in self.posts if p["action"] == "tcgmpSync"]
        self._run()
        self.assertEqual(everything(), [False])
        self.status["B"] = 1
        self._run()
        self.assertEqual(everything(), [True])
        self.status["B"] = 5  # nobody knows what this means yet: it may still need its copy
        self._run()
        self.assertEqual(everything(), [False])

    def _paid(self, number, id_, **extra):
        return {"owner": "Shared", "id": id_, "name": "Card", "status": "Paid", "tcgmp": number, "pulls": [{"row": 1}], "pulledOn": "2026-12-25", **extra}

    def _dropped(self):
        return [p["orders"][0]["id"] for p in self.posts if p["action"] == "droppedOffMany"]

    def test_an_order_gone_from_the_notifications_is_still_followed(self):
        self.notified, self.status = ["A"], {"A": 1}
        self._run()
        self.notified = []
        self.assertEqual([o["order_id"] for o in self._run()["pending"]], ["A"])

    def test_handed_over_before_it_was_matched_is_still_recorded(self):
        self.notified, self.status, self.unmatched = ["A"], {"A": 1}, {"A"}
        self._run()
        self.status["A"] = 7
        state = self._run()
        self.assertEqual((state["pending"], list(state["following"])), ([], ["A"]))
        self.unmatched = set()
        self.assertEqual(self._run()["following"], {})
        self._run()
        self.assertNotIn("A", self.asked)  # finished: not looked up again

    def test_one_bad_drop_off_does_not_stop_the_rest(self):
        self.status = {"A": 7, "B": 9}
        self.sheet, self.refuse = [self._paid("A", "o1"), self._paid("B", "o2")], {"o1"}
        self._run()
        self.assertEqual(self._dropped(), ["o1", "o2"])
        self.assertIn("couldn't be marked", self.sent[0])

    def test_drop_off_waits_for_a_confirmed_pull(self):
        self.status = {"A": 7}
        self.sheet = [self._paid("A", "o1", pulledOn="")]
        self._run()
        self.assertEqual(self._dropped(), [])
        self.assertIn("Confirm pull", self.sent[0])

    def test_unconfirmed_statuses_ask_a_person(self):
        self.status = {"A": 5, "B": 1}
        self.sheet = [self._paid("A", "o1"), self._paid("B", "o2")]
        self._run()
        self.assertEqual(self._dropped(), [])
        self.assertEqual([p for p in self.posts if p["action"] == "cancel"], [])
        self.assertIn("TCGMP status 5", self.sent[0])

    def test_an_unreadable_order_stays_pending_and_is_mentioned_after_three_runs(self):
        self.notified, self.status = ["A", "B"], {"A": 1, "B": 1}
        self._run()
        self.status["A"] = "down"
        for expected in (0, 0, 1):
            state = self._run()
            self.assertEqual(sorted(o["order_id"] for o in state["pending"]), ["A", "B"])
            self.assertEqual(len(self.sent), expected)

    def test_notifications_down_still_does_the_rest_but_fails(self):
        self.notified, self.status = ["A"], {"A": 1}
        self._run()
        self.notifications_down, self.status["A"] = True, 7
        self.sheet = [self._paid("A", "o1")]
        with self.assertRaises(RuntimeError):
            self._run()
        self.assertEqual(self._dropped(), ["o1"])
        self.assertNotIn("ping", self.asked)

    def test_an_older_script_is_not_written_to(self):
        self.version, self.notified, self.status = 17, ["A"], {"A": 1}
        self._run()
        self.assertEqual([p["apply"] for p in self.posts if p["action"] == "tcgmpSync"], [False])
        self.assertIn("version 17", self.sent[0])

    def test_the_public_file_names_no_buyer_and_numbers_are_kept(self):
        self.notified, self.status = ["A"], {"A": 1}
        self._run()
        self.assertNotIn("SECRET", self.out.read_text())
        self.assertEqual(json.loads(self.out.read_text())["pending"][0]["created_at"], "2026-12-25T10:00:00+08:00")
        self.assertEqual([p["orders"][0]["created"] for p in self.posts if p["action"] == "tcgmpSync"], ["2026-12-25T10:00:00+08:00"])
        self._run()
        self.a.tcgmarketplace._fetch_printing_number.assert_called_once()
        self.assertIn("ping", self.asked)


class IntegrityTests(unittest.TestCase):
    NOW = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)

    def _order(self, status, row=2, qty=1, **extra):
        return {"owner": "Shared", "id": "o1", "name": "Card", "status": status, "qty": qty, "scryfallId": "s", "tcgmp": "A",
                "pulls": [{"row": row, "qty": qty}] if row else [], "short": 0, "closed": None, "pulledOn": None, **extra}

    def _rows(self, orders=(), missing=(), decks=(), sold=0, pulled=0, says=0):
        import integrity
        row = {"owner": "Shared", "row": 2, "name": "Card", "scryfallId": "s", "qty": 3, "sold": sold, "pulled": pulled, "boxSays": says}
        return integrity.row_problems({"orders": list(orders), "rows": [row], "missing": list(missing), "decks": list(decks)})

    def test_every_pulled_copy_needs_a_reason(self):
        pulled = self._order("Paid", pulledOn="2026-12-25")
        self.assertEqual(self._rows([pulled], [{"owner": "Shared", "row": 2, "qty": 1}], [{"owner": "Shared", "row": 2, "qty": 1, "deck": "D"}], pulled=3), [])
        self.assertIn("Pulled is 1, but 0", self._rows([self._order("Paid")], pulled=1)[0])
        self.assertIn("Pulled is 0, but 1", self._rows([pulled])[0])

    def test_sold_box_count_and_moved_rows(self):
        self.assertEqual(self._rows([self._order("Sold")], sold=1, says=2), [])
        self.assertIn("orders say 1", self._rows([self._order("Sold")])[0])
        self.assertIn("In box says 3", self._rows(sold=1, says=3)[0])
        self.assertIn("different card", self._rows([self._order("Sold", row=5)])[0])
        self.assertIn("4 sold", self._rows(sold=4)[0])

    def test_against_tcgmp(self):
        import integrity
        def found(status, order, wanted=1):
            return integrity.tcgmp_problems([order], {"A": {"status": status, "items": [{"quantity": wanted}]}}, self.NOW)
        old = "2026-12-20T00:00:00.000Z"
        self.assertEqual(found(7, self._order("Sold", closed=old)), [])
        self.assertIn("Cancelled in the sheet: Card", found(7, self._order("Cancelled"))[0])
        self.assertIn("Get back: Card", found(4, self._order("Sold", closed=old))[0])
        self.assertEqual(found(4, self._order("Cancelled")), [])
        self.assertIn("still waiting", found(1, self._order("Sold", closed=old))[0])
        self.assertEqual(found(1, self._order("Sold", closed="2026-12-25T00:00:00.000Z")), [])
        self.assertEqual(found(1, self._order("Sold", row=None, closed=old)), [])  # a card from outside the boxes

    def test_orders_that_cannot_be_read_are_mentioned(self):
        import integrity
        audit = {"orders": [self._order("Paid")], "rows": [{"owner": "Shared", "row": 2, "name": "Card", "scryfallId": "s", "qty": 1, "sold": 0, "pulled": 0}],
                 "missing": [], "decks": [], "stuck": {"at": "2026-12-26T01:00:00Z", "rows": ["Shared's Inventory row 7"]}}
        found = integrity.check(lambda p: audit, MagicMock(side_effect=RuntimeError), self.NOW)
        self.assertEqual(len(found), 2)
        self.assertIn("Inventory row 7", found[0])
        self.assertIn("1 order(s)", found[1])


class TelegramTests(unittest.TestCase):
    def _send(self, text, ok=True):
        import telegram_notify as t
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "b", "TELEGRAM_CHAT_ID": "1"}), \
             patch.object(t.requests, "post", return_value=MagicMock(ok=ok, text="")) as post:
            return t.send_message(text), [c.kwargs["json"]["text"] for c in post.call_args_list]

    def test_long_messages_are_split_between_lines(self):
        text = "\n".join(f"line {i} " + "x" * 90 for i in range(100))
        sent, pieces = self._send(text)
        self.assertTrue(sent)
        self.assertTrue(len(pieces) > 1 and all(len(p) <= 4096 for p in pieces))
        self.assertEqual("\n".join(pieces), text)

    def test_a_refusal_is_reported(self):
        self.assertFalse(self._send("hi", ok=False)[0])


class SafeguardTests(unittest.TestCase):
    def test_alert_fires_once_per_streak(self):
        from failure_alert import should_alert
        self.assertFalse(should_alert(["failure", "success"], 3))
        self.assertTrue(should_alert(["failure", "timed_out", "success"], 3))
        self.assertFalse(should_alert(["failure"] * 3, 3))

    def test_a_stopped_timer_is_told(self):
        import timer_check as t
        now = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
        for last, told in ((now - timedelta(minutes=10), 0), (now - timedelta(minutes=50), 1), (None, 1)):
            with patch.object(t, "last_start", return_value=last), patch.object(t.telegram_notify, "send_message", return_value=True) as send:
                t.main(now)
            self.assertEqual(send.call_count, told)
        with patch.object(t, "last_start", return_value=None), patch.object(t.telegram_notify, "send_message", return_value=False):
            self.assertRaises(SystemExit, t.main, now)

    def test_last_years_cards_until_the_new_database_is_filled(self):
        import sqlite3
        import all_cards_history as h
        with tempfile.TemporaryDirectory() as tmp, patch.object(h, "DB_DIR", Path(tmp)):
            old, new = h.db_path_for_year(2026), h.db_path_for_year(2027)
            h._get_connection(new).close()  # opened, so created, but empty
            for path, expected in ((old, old), (new, new)):
                conn = h._get_connection(path)
                conn.execute("INSERT INTO cards (mtgjson_uuid, collector_number) VALUES ('u', '1')")
                conn.commit(); conn.close()
                self.assertEqual(h.latest_db_path(date(2027, 1, 1)), expected)

    def test_price_lookups_stop_when_the_site_is_down(self):
        import tcgmarketplace as t
        with patch.object(t, "find_id", side_effect=lambda n, *a: n), patch.object(t, "_get_listings", side_effect=lambda *a: time.sleep(0.002)) as get:
            with self.assertRaises(t.TcgmpDown):
                t.prefetch_prices([(i, "s", "c", "1", "foil") for i in range(1, 2000)], strict=True)
        self.assertLess(get.call_count, 1000)

    def test_every_route_that_lists_is_paused_with_the_switch(self):
        for name in ("list-card", "change-finish", "list-batch", "delist-review", "relist-undercut", "nightly-refresh"):
            text = (Path(__file__).parent / ".github" / "workflows" / f"{name}.yml").read_text()
            self.assertIn("vars.AUTO_LISTING == 'on'", text, name)


class TestListingIdentity(unittest.TestCase):
    def test_language_and_etched_come_from_what_the_watchlist_holds(self):
        import list_on_tcgmp as l
        self.assertEqual(l.card_language({"tcgmarketplace_listing_key": "1|0|ja|NM"}), "JA")
        self.assertEqual(l.card_language({}), "EN")
        self.assertEqual(l.lookup_finish({"printing": "Etched Foil"}), "etched")

    def test_dashboard_quantity_lists_a_single_copy_joel_card(self):
        import list_one_card
        tm = list_one_card.tcgmarketplace
        item = {"variant_id": "v", "name": "X", "set_name": "Set", "printing": "Normal", "owner": "Joel",
                "quantity": 1, "latest_price": 5.0, "tcgmarketplace_price": 5.0,
                "tcgmarketplace_listing_key": "7|0|ja|NM"}
        with tempfile.TemporaryDirectory() as d:
            watchlist = Path(d) / "watchlist.json"
            watchlist.write_text(json.dumps({"items": [item]}))
            with mock.patch.object(list_one_card, "WATCHLIST_FILE", watchlist), \
                 mock.patch.object(tm, "find_id", return_value=7), \
                 mock.patch.object(tm, "get_my_listings", return_value={}), \
                 mock.patch.object(tm, "get_token", return_value="t"), \
                 mock.patch.object(tm, "bulk_list") as bulk_list, \
                 mock.patch.object(list_one_card.stock, "load", side_effect=lambda data: list_one_card.stock.Stock(data["items"])), \
                 mock.patch("sys.argv", ["list_one_card.py", "v", "--qty", "1"]):
                list_one_card.main()
        sent = bulk_list.call_args.args[0][0]
        self.assertEqual((sent["quantity"], sent["language"]), (1, "JA"))

if __name__ == "__main__":
    unittest.main()
