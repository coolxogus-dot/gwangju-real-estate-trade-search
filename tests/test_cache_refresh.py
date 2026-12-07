from contextlib import closing
from datetime import datetime
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import gwangju_trade_search as trade


class CacheRefreshTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cache = patch.object(trade, "TRADE_CACHE_DB_FILE", str(Path(folder.name) / "cache.db"))
        cache.start()
        self.addCleanup(cache.stop)

    def save(self, month, rows):
        trade.save_trade_month_cache("29140", month, rows)

    def row(self, **fields):
        return {
            "dealYear": "2026", "dealMonth": "10", "dealDay": "2",
            "aptNm": "시연아파트", "umdNm": "시연동", "excluUseAr": "84.95",
            "dealAmount": "50,000", "floor": "8", **fields,
        }

    def test_rechecks_empty_months_after_last_data_without_discarding_history(self):
        self.save("202610", [self.row()])
        self.save("202611", [])
        self.save("202612", [])
        with patch.object(trade, "fetch_molit_month",
                          side_effect=[[self.row(dealMonth="11")], []]) as request:
            updated = trade.refresh_trade_cache("example", ["29140"], datetime(2026, 12, 3))
        self.assertEqual(updated, 2)
        self.assertEqual([call.args[2] for call in request.call_args_list], ["202611", "202612"])
        self.assertTrue(all(call.args[1] == "12240" for call in request.call_args_list))
        self.assertEqual(len(trade.load_trade_cache("29140", ["202610", "202611"])), 2)

    def test_failed_month_stays_unchanged_and_completed_month_is_retained(self):
        self.save("202611", [self.row(dealMonth="11")])
        with patch.object(trade, "fetch_molit_month", side_effect=[
            [self.row(dealMonth="11", cdealType="O")],
            RuntimeError("unavailable"),
        ]):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                trade.refresh_trade_cache("example", ["29140"], datetime(2026, 12, 3))
        previous = trade.load_trade_cache("29140", ["202611"])
        self.assertEqual(previous["해제여부"].tolist(), ["O"])
        self.assertFalse(trade.is_trade_month_cached("29140", "202612"))

    def test_new_district_starts_with_current_and_previous_month(self):
        with patch.object(trade, "fetch_molit_month", return_value=[]) as request:
            self.assertEqual(trade.refresh_trade_cache("example", ["29170"], datetime(2027, 1, 1)), 2)
        self.assertEqual([call.args[2] for call in request.call_args_list], ["202612", "202701"])

    def test_2025_backfill_uses_only_missing_months_and_is_repeatable(self):
        self.save("202501", [self.row(dealYear="2025", dealMonth="1")])
        with patch.object(trade, "GWANGJU_DISTRICTS", {"12240": "서구"}), patch.object(
            trade, "fetch_molit_month", return_value=[]
        ) as request:
            self.assertEqual(trade.backfill_2025_trade_cache("example"), 11)
            self.assertEqual(trade.backfill_2025_trade_cache("example"), 0)
            self.assertEqual([call.args[2] for call in request.call_args_list],
                             [f"2025{month:02d}" for month in range(2, 13)])
        self.assertEqual(len(trade.load_trade_cache("29140", ["202501"])), 1)


    def test_empty_api_response_preserves_populated_month_metadata(self):
        self.save("202611", [self.row(dealMonth="11")])
        with closing(trade.sqlite3.connect(trade.TRADE_CACHE_DB_FILE)) as conn, conn:
            conn.execute("UPDATE trade_cache_month SET fetched_at = '2026-11-10 09:00:00'")
        messages = []
        trade.save_trade_month_cache("29140", "202611", [], report=messages.append)
        with closing(trade.sqlite3.connect(trade.TRADE_CACHE_DB_FILE)) as conn, conn:
            row = conn.execute("SELECT fetched_at, row_count FROM trade_cache_month").fetchone()
        self.assertEqual(row, ("2026-11-10 09:00:00", 1))
        self.assertIn("캐시 1건 유지", messages[0])

    def test_current_code_uses_populated_legacy_cache_but_retries_legacy_zero(self):
        self.save("202610", [self.row()])
        self.save("202611", [])
        self.assertTrue(trade.is_trade_month_cached("12240", "202610"))
        self.assertFalse(trade.is_trade_month_cached("12240", "202611"))
        old = trade.load_trade_cache("12240", ["202610", "202611"])
        self.assertEqual(old["아파트명"].tolist(), ["시연아파트"])
        self.assertEqual(old["조회년월"].tolist(), ["202610"])

    def test_prefer_current_month_without_duplicating_or_deleting_legacy(self):
        self.save("202610", [self.row()])
        trade.save_trade_month_cache("12240", "202610", [self.row(cdealType="O")])
        current = trade.load_trade_cache("29140", ["202610"])
        self.assertEqual(current["해제여부"].tolist(), ["O"])
        with closing(trade.sqlite3.connect(trade.TRADE_CACHE_DB_FILE)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM apartment_trade").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM apartment_trade_snapshot").fetchone()[0], 1)


    def test_full_current_month_keeps_duplicate_transactions_and_refresh_is_idempotent(self):
        self.save("202610", [self.row()])
        rows = [self.row(cdealType="O"), self.row(), self.row()]
        trade.save_trade_month_cache("12240", "202610", rows)
        trade.save_trade_month_cache("12240", "202610", rows)
        saved = trade.load_trade_cache("29140", ["202610"])
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved["해제여부"].tolist().count("O"), 1)
        with closing(trade.sqlite3.connect(trade.TRADE_CACHE_DB_FILE)) as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM apartment_trade WHERE lawd_cd='29140'"
            ).fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()

