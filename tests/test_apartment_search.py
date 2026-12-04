from pathlib import Path
import sys
import unittest

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "src"))
from apartment_search import build_catalog, find_complexes


class ApartmentSearchTest(unittest.TestCase):
    def test_name_dong_and_verified_road_narrow_distinct_complexes(self):
        rows = pd.DataFrame([
            ["서구","농성동","농성SKVIEWCentral","702","2026-12-01","O"],
            ["서구","농성동","농성SKVIEWCentral","702","2026-11-01",""],
            ["서구","농성동","농성SKVIEWCentral","703","2026-11-01",""],
            ["북구","시연동","동명단지","10","2026-11-01",""],
        ],columns=["자치구","법정동","아파트명","지번","거래일","해제여부"])
        catalog = build_catalog(rows)
        self.assertEqual(len(catalog),3)
        self.assertEqual(len(find_complexes(catalog,"농성sk", "서구", "농성동", {})),2)
        target = ("서구","농성동","농성SKVIEWCentral","702")
        matches = find_complexes(catalog,"상무대로1147번길 16","서구","농성동",{target:"서구 상무대로1147번길 16"})
        self.assertEqual([match.key for match in matches],[target])
        self.assertEqual(matches[0].count,1)
        self.assertEqual(matches[0].record["거래일"],"2026-12-01")


if __name__ == "__main__":
    unittest.main()
