"""Exact observed floor areas and a local cache of K-apt complex profiles."""

from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import re
import sqlite3

from apartment_complex_info import ComplexInfo, ComplexInfoError


MASTER_DB_FILE = "gwangju_apartment_master.db"


def area_key(value):
    try:
        number = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation:
        return ""
    if not number.is_finite() or number <= 0:
        return ""
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def area_values(values):
    keys = {area_key(value) for value in values} - {""}
    return tuple(sorted(keys, key=Decimal))


def master_identity(district, name, address, parcel):
    def compact(value):
        return re.sub(r"\s+", "", str(value or "")).casefold()

    street = compact(address.get("road_name"))
    main = compact(address.get("building_main_no"))
    sub = compact(address.get("building_sub_no")) or "0"
    if street and main:
        location = [street, main, sub]
    else:
        location = [compact(address.get("law_dong_name")), compact(parcel)]
    if not all(location) or not compact(name):
        raise ComplexInfoError("단지 마스터를 구분할 주소 또는 아파트명이 부족합니다.")
    return json.dumps([district, compact(name), location], ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class MasterResult:
    profile: ComplexInfo | None
    areas: tuple[str, ...]
    cached: bool
    saved_at: str = ""
    error: str = ""


class ApartmentMaster:
    def __init__(self, path=MASTER_DB_FILE):
        self.path = path

    def lookup(self, identity, observed_areas, fetch_profile, *, refresh=False):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS complex_profile (
                    kapt_code TEXT PRIMARY KEY, payload_json TEXT NOT NULL, saved_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS complex_identity (
                    identity TEXT PRIMARY KEY, kapt_code TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS complex_area (
                    identity TEXT NOT NULL, area TEXT NOT NULL, PRIMARY KEY(identity, area)
                );
            """)
            with db:
                db.executemany("INSERT OR IGNORE INTO complex_area VALUES (?, ?)", (
                    (identity, area) for area in area_values(observed_areas)
                ))
            areas = area_values(area for area, in db.execute(
                "SELECT area FROM complex_area WHERE identity = ?", (identity,)
            ))
            existing = db.execute("""
                SELECT profile.payload_json, profile.saved_at
                FROM complex_identity AS matched
                JOIN complex_profile AS profile USING(kapt_code)
                WHERE matched.identity = ?
            """, (identity,)).fetchone()
            if existing and not refresh:
                return MasterResult(ComplexInfo(**json.loads(existing[0])), areas, True, existing[1])

            # A failed external request does not prevent local area lookup or replace prior info.
            try:
                profile = fetch_profile()
            except ComplexInfoError as exc:
                if existing:
                    return MasterResult(ComplexInfo(**json.loads(existing[0])), areas, True, existing[1], str(exc))
                return MasterResult(None, areas, False, error=str(exc))
            if existing and profile.parking_error:
                previous = ComplexInfo(**json.loads(existing[0]))
                if previous.parking is not None:
                    return MasterResult(previous, areas, True, existing[1], profile.parking_error)
            saved_at = datetime.now().strftime("%Y-%m-%d %H:%M")
            with db:
                db.execute("""
                    INSERT INTO complex_profile VALUES (?, ?, ?)
                    ON CONFLICT(kapt_code) DO UPDATE SET
                        payload_json = excluded.payload_json, saved_at = excluded.saved_at
                """, (profile.code, json.dumps(asdict(profile), ensure_ascii=False), saved_at))
                db.execute("""
                    INSERT INTO complex_identity VALUES (?, ?)
                    ON CONFLICT(identity) DO UPDATE SET kapt_code = excluded.kapt_code
                """, (identity, profile.code))
            return MasterResult(profile, areas, False, saved_at)
