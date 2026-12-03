from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import gwangju_trade_search as trade


class TradeSearchTest(unittest.TestCase):
    def test_missing_road_requires_matching_building_and_not_just_dong(self):
        address = {
            "road_name": "상무대로1147번길", "building_main_no": "16", "building_sub_no": "0",
            "law_dong_name": "농성동", "road_addr": "상무대로1147번길 16 (농성동, 농성 SK VIEW Central)",
        }
        rows = pd.DataFrame([
            ["농성SKVIEWCentral", "농성동", "", "", "", "702"],
            ["농성동유탑유블레스", "농성동", "", "", "", "600"],
            ["농성SKVIEWCentral", "농성동", "상무대로1147번길", "16", "1", "702"],
            ["농성SKVIEWCentral", "농성동", "다른길", "16", "0", "702"],
        ], columns=["아파트명", "법정동", "도로명", "도로명본번", "도로명부번", "지번"], index=[2,4,6,8])
        result = trade.filter_trade_by_selected_address(rows, address)
        self.assertEqual(result["지번"].tolist(), ["702"])
        self.assertEqual(result["도로명"].tolist(), [""])

    def test_api_uses_only_general_apartment_sales_endpoint(self):
        responses = [
            Mock(status_code=403, text="SERVICE_KEY_IS_NOT_REGISTERED_ERROR"),
            Mock(status_code=200, text="<response><header><resultCode>00</resultCode></header><body/></response>"),
        ]
        records = []
        with (
            patch.object(trade, "get_api_usage_info", return_value={"remaining": 5}),
            patch.object(trade, "increase_api_usage_count"),
            patch.object(trade.requests, "get", side_effect=responses) as send,
        ):
            rows, _, _ = trade.request_molit_apt_trade("mock%2Bkey", "29140", "202612", report=records.append)
        self.assertEqual(rows, [])
        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            self.assertTrue(call.args[0].endswith("/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"))
            self.assertEqual(call.kwargs["params"]["LAWD_CD"], "12240")
        log = "\n".join(records)
        for expected in ("HTTP 403", "접속 성공", "수신 성공", "0건"):
            self.assertIn(expected, log)
        self.assertNotIn("mock", log)

    def test_rejects_non_gwangju_before_network_or_cache_lookup(self):
        with (
            patch.object(trade.requests, "get") as send,
            patch.object(trade, "get_missing_trade_months") as cache,
        ):
            with self.assertRaisesRegex(ValueError, "광주"):
                trade.request_molit_apt_trade("synthetic", "11110", "202612")
            with self.assertRaisesRegex(ValueError, "광주"):
                trade.fetch_recent_trades_with_cache("synthetic", "11110", 1)
        send.assert_not_called()
        cache.assert_not_called()


    def test_failed_missing_month_returns_available_cache_and_reports_failure(self):
        cached = pd.DataFrame({"아파트명": ["시연아파트"]})
        messages = []
        with (
            patch.object(trade, "months_back_list", return_value=["202612", "202611"]),
            patch.object(trade, "get_missing_trade_months", return_value=(["202611"], ["202612"])),
            patch.object(trade, "fetch_molit_month", side_effect=RuntimeError("HTTP 403")),
            patch.object(trade, "load_trade_cache", return_value=cached),
            patch.object(trade, "save_trade_month_cache") as save,
        ):
            result, info = trade.fetch_recent_trades_with_cache("synthetic", "29140", 2, report=messages.append)
        self.assertIs(result, cached)
        self.assertEqual(info["failed_month"], "202612")
        self.assertEqual(info["api_called_months"], [])
        self.assertIn("로컬 캐시", messages[0])
        self.assertIn("HTTP 403", messages[-1])
        save.assert_not_called()


    def test_sample_distinguishes_empty_response_from_a_received_trade(self):
        row = {
            "aptNm": "시연아파트", "dealYear": "2026", "dealMonth": "3",
            "dealDay": "2", "dealAmount": "50,000",
        }
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.object(trade, "load_saved_config", return_value={"molit_service_key": "synthetic"}),
            patch.object(trade, "request_molit_apt_trade", side_effect=[([], "000", ""), ([row], "000", "")]) as request,
        ):
            self.assertEqual(trade.run_api_sample("29170", "202603"), 2)
            self.assertEqual(trade.run_api_sample("29170", "202603"), 0)
        self.assertTrue(all(call.kwargs["num_rows"] == 1 for call in request.call_args_list))
        self.assertIn("실수신 확인 미완료", output.getvalue())
        self.assertIn("실수신 확인: 시연아파트 · 2026-03-02 · 50,000만원", output.getvalue())


    def test_day_fetch_uses_all_month_pages_and_filters_exact_contract_day(self):
        def page(number, day):
            return Mock(status_code=200, text=(
                "<response><header><resultCode>000</resultCode></header><body>"
                f"<numOfRows>1</numOfRows><pageNo>{number}</pageNo><totalCount>2</totalCount>"
                f"<items><item><sggCd>12240</sggCd><dealYear>2026</dealYear>"
                f"<dealMonth>11</dealMonth><dealDay>{day}</dealDay><aptNm>시연단지</aptNm>"
                "</item></items></body></response>"
            ))
        with (
            patch.object(trade, "get_api_usage_info", return_value={"remaining": 5}),
            patch.object(trade, "increase_api_usage_count"),
            patch.object(trade.requests, "get", side_effect=[page(1, 2), page(2, 1)]) as send,
        ):
            rows = trade.fetch_gwangju_district_day("synthetic", "29140", date(2026, 11, 1))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["dealDay"], "1")
        self.assertEqual([call.kwargs["params"]["pageNo"] for call in send.call_args_list], [1, 2])
        self.assertTrue(all(call.kwargs["params"]["DEAL_YMD"] == "202611" for call in send.call_args_list))


    def test_day_export_contains_every_gwangju_district_when_all_succeed(self):
        contract_date = date(2026, 11, 1)
        row = {"aptNm": "시연단지", "dealAmount": "50,000"}
        with TemporaryDirectory() as folder, (
            patch.object(trade, "load_saved_config", return_value={"molit_service_key": "synthetic"})
        ), patch.object(trade, "fetch_gwangju_district_day", return_value=[row]) as fetch, redirect_stdout(StringIO()):
            output = Path(folder) / "sample.csv"
            self.assertEqual(trade.run_api_day(contract_date, output), 0)
            exported = pd.read_csv(output, dtype=str)
        self.assertEqual([call.args[1] for call in fetch.call_args_list], list(trade.GWANGJU_DISTRICT_CODES))
        self.assertEqual(exported["지역코드"].tolist(), list(trade.GWANGJU_DISTRICT_CODES))
        self.assertEqual(exported["계약일"].tolist(), ["2026-11-01"] * 5)
        self.assertEqual(exported["dealAmount"].tolist(), ["50,000"] * 5)


if __name__ == "__main__":
    unittest.main()
