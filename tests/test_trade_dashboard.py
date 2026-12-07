from datetime import date
from pathlib import Path
import sys
import unittest

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from trade_dashboard import analyze_trades, preset_start


class DashboardTest(unittest.TestCase):
    def test_indicators_exclude_cancelled_without_hiding_recent_trade(self):
        rows = pd.DataFrame([
            ["서구", "2026-10-03", "농성동", "아파트A", "33", 10000, ""],
            ["서구", "2026-11-03", "농성동", "아파트A", "33", 20000, ""],
            ["서구", "2026-11-04", "농성동", "아파트A", "33", 90000, "O"],
            ["서구", "2026-12-01", "농성동", "아파트B", "0", 40000, ""],
            ["북구", "2026-11-01", "시연동", "아파트A", "33", 10000, ""],
        ], columns=["자치구","거래일","법정동","아파트명","전용면적","거래금액_만원","해제여부"])
        coverage = {"서구": {"2026-10","2026-11","2026-12"}}
        stats = analyze_trades(rows, coverage, ("서구",), "2026-10", "2026-12", date(2026,12,4))
        self.assertEqual(stats.total, 3)
        self.assertAlmostEqual(stats.unit_price, 1500)
        self.assertEqual(stats.top_complex, ("서구 농성동 아파트A", 2))
        self.assertIsNone(stats.growth)
        self.assertEqual([m.count for m in stats.monthly], [1,1,1])
        self.assertEqual(len(stats.recent), 4)

    def test_top_ten_respects_district_and_excludes_cancelled_sales(self):
        rows = pd.DataFrame([
            {"거래일": "2026-10-01", "자치구": "서구", "법정동": "화정동", "아파트명": f"단지{i:02d}", "지번": str(i)}
            for i in range(12)
        ] + [
            {"거래일": "2026-10-02", "자치구": "북구", "법정동": "운암동", "아파트명": "단지00", "지번": "1"},
            {"거래일": "2026-10-03", "자치구": "북구", "법정동": "운암동", "아파트명": "단지00", "지번": "1"},
            {"거래일": "2026-10-04", "자치구": "북구", "법정동": "운암동", "아파트명": "단지00", "지번": "1", "해제여부": "Y"},
        ])
        def ranked(districts):
            return analyze_trades(rows, {}, districts, "2026-10", "2026-10", date(2026, 12, 4)).top_trades

        whole, west = ranked(("서구", "북구")), ranked(("서구",))
        self.assertEqual(len(whole), 10)
        self.assertEqual((whole[0][0], whole[0][1]["자치구"]), (2, "북구"))
        self.assertEqual(len(west), 10)
        self.assertTrue(all(count == 1 and row["자치구"] == "서구" for count, row in west))

    def test_selected_area_range_uses_full_period_and_recent_list_excludes_cancelled(self):
        rows = pd.DataFrame([
            {"거래일": "2026-10-01", "자치구": "서구", "아파트명": "테스트", "전용면적": "84.49",
             "거래금액_만원": 50000},
            *[{"거래일": "2026-11-01", "자치구": "서구", "아파트명": "테스트", "전용면적": "84.49",
               "거래금액_만원": 40000} for _ in range(41)],
            {"거래일": "2026-11-02", "자치구": "서구", "아파트명": "테스트", "전용면적": "84.49",
             "거래금액_만원": 65000, "해제여부": "O"},
            {"거래일": "2026-11-03", "자치구": "서구", "아파트명": "테스트", "전용면적": "84.50",
             "거래금액_만원": 70000},
        ])
        stats = analyze_trades(rows, {}, ("서구",), "2026-10", "2026-11", date(2026, 12, 4), area_filter="84.49")
        self.assertEqual(stats.price_range, (40000, 50000))
        self.assertEqual(len(stats.valid_recent), 10)
        self.assertEqual(stats.valid_recent["거래금액_만원"].unique().tolist(), [40000])

    def test_missing_month_and_confirmed_zero_are_distinguished(self):
        stats = analyze_trades(pd.DataFrame(), {"서구": {"2025-02"}}, ("서구",), "2025-01", "2025-02", date(2026,12,4))
        self.assertIsNone(stats.monthly[0].count)
        self.assertEqual(stats.monthly[1].count, 0)
        self.assertEqual(stats.missing_pairs, 1)


    def test_quick_periods_are_inclusive_and_clamped_to_available_start(self):
        self.assertEqual(preset_start("3","2025-01","2026-12"),"2026-10")
        self.assertEqual(preset_start("6","2025-01","2026-12"),"2026-07")
        self.assertEqual(preset_start("12","2026-11","2026-12"),"2026-01")
        self.assertEqual(preset_start("12","2025-04","2026-12"),"2025-04")
        self.assertEqual(preset_start("6","2025-01","2025-02"),"2025-01")

    def test_complex_selection_distinguishes_same_name_and_preserves_full_months(self):
        rows = pd.DataFrame([
            ["서구", "2026-10-01", "농성동", "동명단지", "702", "33", 10000, ""],
            ["서구", "2026-10-02", "농성동", "동명단지", "703", "33", 90000, ""],
            ["북구", "2026-10-02", "농성동", "동명단지", "702", "33", 80000, ""],
            ["서구", "2026-11-03", "농성동", "동명단지", "702", "33", 20000, ""],
            ["서구", "2026-11-04", "농성동", "동명단지", "702", "33", 90000, "O"],
        ], columns=["자치구","거래일","법정동","아파트명","지번","전용면적","거래금액_만원","해제여부"])
        stats = analyze_trades(rows, {"서구": {"2026-10", "2026-11"}}, ("서구",), "2026-10", "2026-12",
                               date(2026,12,4), apartment=("서구","농성동","동명단지","702"))
        self.assertEqual(stats.total,2)
        self.assertAlmostEqual(stats.unit_price,1500)
        self.assertEqual([m.count for m in stats.monthly],[1,1,None])


if __name__ == "__main__":
    unittest.main()
