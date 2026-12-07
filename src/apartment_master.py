"""Exact observed floor areas and a local cache of K-apt complex profiles."""

from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3

from apartment_complex_info import ComplexInfo, ComplexInfoError


MASTER_DB_FILE = "gwangju_apartment_master.db"

# Verified per-phase figures from the supplied 1·2단지 table. K-apt's shared
# profile reports the combined size and cannot supply the phase-level figures.
TRADE_COMPLEX_REFERENCES = {
    ("북구", "우산동", "무등산자이앤어울림1단지", "835"): ("서양로 155", 2382, 22),
    ("북구", "우산동", "무등산자이앤어울림2단지", "831"): ("동문대로65번길 20", 182, 3),
}


def trade_complex_reference(identity):
    reference = TRADE_COMPLEX_REFERENCES.get(identity)
    if reference is None:
        return None
    district, dong, _, parcel = identity
    road, households, buildings = reference
    return ComplexInfo(
        code="", name="", address=f"{district} {road}", households=households,
        buildings=buildings, approval_date="", heating="", parking=None,
        match_basis="제공 자료의 법정동·지번", match_address=f"{dong} {parcel}",
    )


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

    @staticmethod
    def _profile_row(db, identity):
        return db.execute("""
            SELECT kapt_code, profile.payload_json, profile.saved_at
            FROM complex_identity AS matched
            JOIN complex_profile AS profile USING(kapt_code)
            WHERE matched.identity = ?
        """, (identity,)).fetchone()

    def cached(self, identity):
        path = Path(self.path).resolve()
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'complex_identity'").fetchone():
                return None
            row = self._profile_row(db, identity)
            if row:
                areas = area_values(area for area, in db.execute(
                    "SELECT area FROM complex_area WHERE identity = ?", (identity,),
                ))
                return MasterResult(ComplexInfo(**json.loads(row[1])), areas, True, row[2])
        return None

    def lookup(self, identity, observed_areas, fetch_profile, *, refresh=False, alias=None):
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
            existing = self._profile_row(db, identity)
            if existing and not refresh:
                with db:
                    self._save_alias(db, alias, existing[0], areas)
                return MasterResult(ComplexInfo(**json.loads(existing[1])), areas, True, existing[2])

            # A failed external request does not prevent local area lookup or replace prior info.
            try:
                profile = fetch_profile()
            except ComplexInfoError as exc:
                if existing:
                    return MasterResult(ComplexInfo(**json.loads(existing[1])), areas, True, existing[2], str(exc))
                return MasterResult(None, areas, False, error=str(exc))
            if existing and profile.parking_error:
                previous = ComplexInfo(**json.loads(existing[1]))
                if previous.parking is not None:
                    return MasterResult(previous, areas, True, existing[2], profile.parking_error)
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
                self._save_alias(db, alias, profile.code, areas)
            return MasterResult(profile, areas, False, saved_at)

    @staticmethod
    def _save_alias(db, alias, code, areas):
        if alias:
            db.execute("INSERT OR IGNORE INTO complex_identity VALUES (?, ?)", (alias, code))
            db.executemany("INSERT OR IGNORE INTO complex_area VALUES (?, ?)", ((alias, area) for area in areas))
