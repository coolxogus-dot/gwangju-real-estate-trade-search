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
    def test_gyerim_trade_name_matches_official_sk_alias_and_full_parcel(self):
        directory = [{"kaptName": "계림아이파크SK뷰", "kaptCode": "A1"}]
        basic = {"kaptCode": "A1", "kaptName": "계림아이파크SK뷰",
                 "kaptAddr": "동구 계림동 1869", "doroJuso": "동구 필문대로 70"}
        with patch.object(complex_info, "_district_complexes", return_value=directory), patch.object(
            complex_info, "_item", side_effect=[basic, {"kaptdPcnt": 50, "kaptdPcntu": 2093}, basic],
        ):
            address = {"law_dong_name": "계림동"}
            profile = complex_info.find_complex_info("key", "12210", "계림아이파크에스케이뷰", address, "1869")
            self.assertEqual((profile.address, profile.parking), ("동구 필문대로 70", 2143))
            with self.assertRaises(complex_info.ComplexInfoError):
                complex_info.find_complex_info("key", "12210", "계림아이파크에스케이뷰", address, "1869-1")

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
        self.assertEqual((result.match_basis, result.match_address), ("도로명주소", "서구 상무대로1147번길 16 (농성동)"))
        self.assertEqual([call.kwargs["params"]["pageNo"] for call in send.call_args_list[:2]], [1,2])
        self.assertEqual([call.kwargs["params"]["serviceKey"] for call in send.call_args_list[:4]],
                         ["list-key", "list-key", "basic-key", "basic-key"])
        self.assertEqual(send.call_args_list[-1].kwargs["params"]["ServiceKey"], "basic-key")

    def test_short_trade_name_uses_unique_official_lot_in_same_dong(self):
        directory = [
            {"kaptName": "상무버들1단지", "kaptCode": "A1", "as3": "유촌동"},
            {"kaptName": "다른 후보", "kaptCode": "A2", "as3": "유촌동"},
            {"kaptName": "다른 동", "kaptCode": "A3", "as3": "농성동"},
        ]
        profiles = {
            "A1": {"kaptCode": "A1", "kaptName": "상무버들1단지", "kaptAddr": "서구 유촌동 864",
                   "doroJuso": "서구 상무버들로40번길 14", "kaptdaCnt": 937},
            "A2": {"kaptCode": "A2", "kaptName": "다른 후보", "kaptAddr": "서구 유촌동 864-1"},
        }
        def fetch(url, service, key, code, **kwargs):
            return profiles[code] if url == complex_info.BASIS_URL else {"kaptdPcnt": 100, "kaptdPcntu": 400}

        with patch.object(complex_info, "_district_complexes", return_value=directory), patch.object(
            complex_info, "_item", side_effect=fetch
        ):
            address = {"law_dong_name": "유촌동"}
            result = complex_info.find_complex_info("key", "12240", "버들마을", address, "864")
            self.assertEqual((result.name, result.households, result.parking), ("상무버들1단지", 937, 500))
            self.assertEqual((result.match_basis, result.match_address), ("법정동·지번", "유촌동 864"))
            profiles["A2"]["kaptAddr"] = "서구 유촌동 864"
            with self.assertRaisesRegex(complex_info.ComplexInfoError, "여러 개"):
                complex_info.find_complex_info("key", "12240", "버들마을", address, "864")

    def test_unapproved_service_produces_actionable_message_without_key(self):
        denied = Mock(status_code=403)
        with patch.object(complex_info.requests,"get",return_value=denied):
            with self.assertRaisesRegex(complex_info.ComplexInfoError, "단지 목록.*403") as error:
                complex_info.find_complex_info("secret", "12240", "농성SKVIEWCentral", {})
        self.assertNotIn("secret", str(error.exception))

    def test_road_only_accepts_one_exact_address_with_different_official_name(self):
        directory = [{"kaptCode": code, "as3": "우산동"} for code in ("A1", "A2")]
        addresses = {"A1": "광산구 금봉로 106", "A2": "광산구 금봉로 106-1"}

        def fetch(url, service, key, code, **kwargs):
            return {"kaptCode": code, "kaptName": "공식명", "doroJuso": addresses[code]}

        with patch.object(complex_info, "_district_complexes", return_value=directory), patch.object(
            complex_info, "_item", side_effect=fetch
        ):
            address = {"law_dong_name": "우산동", "road_name": "금봉로", "building_main_no": "106"}
            result = complex_info.find_complex_info("key", "12330", "거래명", address, road_only=True)
            self.assertEqual((result.code, result.match_basis), ("A1", "도로명주소"))
            addresses["A2"] = addresses["A1"]
            with self.assertRaisesRegex(complex_info.ComplexInfoError, "여러 개"):
                complex_info.find_complex_info("key", "12330", "거래명", address, road_only=True)

    def test_households_falls_back_to_positive_ho_count(self):
        directory = [{"kaptCode": "A1", "kaptName": "푸른길 두산위브"}]
        address = {"law_dong_name": "계림동"}
        basis = {"kaptCode": "A1", "kaptName": "푸른길 두산위브", "kaptAddr": "동구 계림동 1815"}
        for total, fallback, expected in ((700, 648, 700), (0, 648, 648), ("", "648", 648), (None, 0, None)):
            with self.subTest(total=total, fallback=fallback), patch.object(
                complex_info, "_district_complexes", return_value=directory
            ), patch.object(complex_info, "_item", side_effect=[dict(basis, kaptdaCnt=total, hoCnt=fallback), {}]):
                profile = complex_info.find_complex_info("key", "12210", "푸른길 두산위브", address, "1815")
                self.assertEqual(profile.households, expected)

    def test_temporary_http_500_is_retried_once(self):
        failed = Mock(status_code=500)
        with patch.object(complex_info.requests, "get", side_effect=[failed, response({"items": []})]) as send:
            self.assertEqual(complex_info._get_body(complex_info.LIST_URL, "목록", "key", {}), {"items": []})
        self.assertEqual(send.call_count, 2)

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
