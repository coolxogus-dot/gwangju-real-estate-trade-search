from datetime import date
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from apartment_complex_info import ComplexInfo, ComplexInfoError
from apartment_master import ApartmentMaster, area_values, master_identity
from trade_dashboard import analyze_trades


class ApartmentMasterTest(unittest.TestCase):
    def test_decimal_area_index_keeps_close_sizes_distinct(self):
        self.assertEqual(
            area_values(["84.9752","74.9651","84.97520","84.9753","nan","0"]),
            ("74.9651","84.9752","84.9753"),
        )

    def test_statistical_area_filter_uses_exact_size(self):
        rows=pd.DataFrame([
            ["서구","농성동","농성SKVIEWCentral","702","2026-04-29","74.9651",48700],
            ["서구","농성동","농성SKVIEWCentral","702","2026-04-11","84.9752",56800],
            ["서구","농성동","농성SKVIEWCentral","702","2026-04-10","84.9753",52000],
        ],columns=["자치구","법정동","아파트명","지번","거래일","전용면적","거래금액_만원"])
        result=analyze_trades(rows,{"서구":{"2026-04"}},("서구",),"2026-04","2026-04",date(2026,12,4),area_filter="84.9752")
        self.assertEqual(result.total,1)
        self.assertEqual(result.monthly[0].average_price,56800)
        self.assertEqual(result.areas,("74.9651","84.9752","84.9753"))

    def test_profile_and_observed_areas_are_reused_after_reopening(self):
        address={"road_name":"상무대로1147번길","building_main_no":"16","building_sub_no":"0"}
        key=master_identity("12240","농성 SK VIEW Central",address,"702")
        self.assertEqual(key,master_identity("12240","농성SKVIEWCentral",address,"702"))
        with TemporaryDirectory() as folder:
            path=Path(folder)/"master.db"
            profile=ComplexInfo("A-SAMPLE","시연 단지","시연로 16",100,3,"2019-09-01","개별난방",150)
            fetch=Mock(return_value=profile)
            first=ApartmentMaster(path).lookup(key,["84.9752"],fetch)
            second=ApartmentMaster(path).lookup(key,["74.9651"],fetch)
            fetch.assert_called_once()
            self.assertFalse(first.cached)
            self.assertTrue(second.cached)
            self.assertEqual(second.profile,profile)
            self.assertEqual(second.areas,("74.9651","84.9752"))

    def test_unauthorized_profile_is_not_cached_as_success(self):
        key=master_identity("12240","시연 단지",{"road_name":"시연로","building_main_no":"16"},"702")
        with TemporaryDirectory() as folder:
            master=ApartmentMaster(Path(folder)/"master.db")
            fail=Mock(side_effect=ComplexInfoError("HTTP 403"))
            self.assertIn("403",master.lookup(key,["74.9651"],fail).error)
            second=master.lookup(key,[],fail)
            self.assertEqual(second.areas,("74.9651",))
            self.assertIsNone(second.profile)
            self.assertEqual(fail.call_count,2)


if __name__=="__main__":
    unittest.main()
