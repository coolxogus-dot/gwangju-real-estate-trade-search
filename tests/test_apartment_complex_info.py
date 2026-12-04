from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import apartment_complex_info as complex_info
import gwangju_trade_search as trade


def response(body):
    return Mock(status_code=200, json=Mock(return_value={
        "response": {"header": {"resultCode": "00"}, "body": body}
    }))


class ApartmentComplexInfoTest(unittest.TestCase):
    def test_nongseong_uses_both_name_and_address_with_paginated_district_list(self):
        district = "12240"
        name = "농성SKVIEWCentral"
        address = {"road_name": "상무대로1147번길", "building_main_no": "16", "building_sub_no": "0"}
        same_name = {"kaptName": "농성 SK VIEW Central", "bjdCode": "1224010600"}
        listed = [
            response({"items": [dict(same_name, kaptCode="A1")], "totalCount": 2, "pageNo": 1, "numOfRows": 1}),
            response({"items": [dict(same_name, kaptCode="A2")], "totalCount": 2, "pageNo": 2, "numOfRows": 1}),
        ]
        info = [
            response({"item": dict(same_name, kaptCode="A1", doroJuso="서구 상무대로1147번길 160")}),
            response({"item": dict(same_name, kaptCode="A2", doroJuso="서구 상무대로1147번길 16 (농성동)",
                kaptdaCnt=111.0, kaptDongCnt=3, kaptUsedate="20190901", codeHeatNm="개별난방")}),
            response({"item": {"kaptCode": "A2", "kaptdPcnt": 5, "kaptdPcntu": 100}}),
        ]
        with patch.object(complex_info.requests, "get", side_effect=listed + info) as send:
            result = complex_info.find_complex_info("list-key", district, name, address, basic_service_key="basic-key")
        self.assertEqual((result.code, result.households, result.buildings), ("A2",111,3))
        self.assertEqual((result.approval_date,result.heating,result.parking),("2019-09-01","개별난방",105))
        self.assertEqual([call.kwargs["params"]["pageNo"] for call in send.call_args_list[:2]], [1,2])
        self.assertEqual([call.kwargs["params"]["serviceKey"] for call in send.call_args_list[:4]],
                         ["list-key", "list-key", "basic-key", "basic-key"])
        self.assertEqual(send.call_args_list[-1].kwargs["params"]["ServiceKey"], "basic-key")

    def test_unapproved_service_produces_actionable_message_without_key(self):
        denied = Mock(status_code=403)
        with patch.object(complex_info.requests,"get",return_value=denied):
            with self.assertRaisesRegex(complex_info.ComplexInfoError, "단지 목록.*403") as error:
                complex_info.find_complex_info("secret", "12240", "농성SKVIEWCentral", {})
        self.assertNotIn("secret", str(error.exception))

    def test_base_address_matches_exact_number_and_subnumber(self):
        self.assertTrue(complex_info.matches_road("서구 상무대로1147번길 16", "상무대로1147번길", "16", "0"))
        self.assertFalse(complex_info.matches_road("서구 상무대로1147번길 160", "상무대로1147번길", "16", "0"))
        self.assertFalse(complex_info.matches_road("서구 상무대로1147번길 16-1", "상무대로1147번길", "16", "0"))
        self.assertTrue(complex_info.matches_road("서구 상무대로1147번길 16-1 (농성동)", "상무대로1147번길", "16", "1"))

    def test_trade_lot_verifies_official_profile_without_local_road_address(self):
        info = {"kaptAddr": "광주광역시 서구 화정동 1612-1", "doroJuso": "광주광역시 서구 화운로 24"}
        address = {"law_dong_name": "화정동"}
        self.assertTrue(complex_info._matches_address(info, address, "1612-1"))
        self.assertFalse(complex_info._matches_address(info, address, "1612"))
        self.assertFalse(complex_info._matches_address(info, {"law_dong_name": "농성동"}, "1612-1"))
        self.assertFalse(complex_info._matches_address(
            info, {**address, "road_name": "화운로", "building_main_no": "94"}, "1612-1",
        ))


    def test_save_separate_keys_and_preserve_trade_settings(self):
        with TemporaryDirectory() as folder, patch.object(trade, "CONFIG_FILE", str(Path(folder) / "settings.json")):
            trade.save_config({"molit_service_key": "trade", "api_usage_count": 11})
            trade.save_apartment_service_keys("  list  ", "  basis  ")
            self.assertEqual(trade.load_saved_config(), {
                "molit_service_key": "trade", "api_usage_count": 11,
                "apartment_list_service_key": "list", "apartment_basic_service_key": "basis",
            })
            trade.save_apartment_service_keys("", "basis")
            self.assertEqual(trade.get_apartment_service_keys("trade"), ("trade", "basis"))


if __name__ == "__main__":
    unittest.main()
