import argparse
import os
import re
import sqlite3
import requests
import pandas as pd
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from datetime import date, datetime
from urllib.parse import unquote
import xml.etree.ElementTree as ET
import warnings
import json
from collections import deque
from contextlib import closing
from pathlib import Path
from queue import Empty, SimpleQueue
from tempfile import NamedTemporaryFile
from threading import Thread


from apartment_complex_info import ComplexInfoError, find_complex_info
from apartment_master import ApartmentMaster, MasterResult, area_key, area_values, master_identity, trade_complex_reference
from trade_dashboard import ALL_AREAS, COMPLEX_FIELDS, TradeDashboard, complex_value
from apartment_search import ApartmentSearch

warnings.filterwarnings(
    "ignore",
    message="urllib3 .* or chardet .* doesn't match a supported version",
    category=Warning
)

DB_FILE = "gwangju_road_address.db"
TRADE_CACHE_DB_FILE = "gwangju_molit_trade_cache.db"
CONFIG_FILE = "gwangju_molit_trade_config.json"
DAILY_API_LIMIT = 10000
GWANGJU_DISTRICTS = {
    "12210": "동구", "12240": "서구", "12270": "남구", "12300": "북구", "12330": "광산구",
}
GWANGJU_DISTRICT_CODES = tuple(GWANGJU_DISTRICTS)
LEGACY_DISTRICTS = {
    "12210": "29110", "12240": "29140", "12270": "29155", "12300": "29170", "12330": "29200",
}
CURRENT_DISTRICTS = {legacy: current for current, legacy in LEGACY_DISTRICTS.items()}

MOLIT_APT_TRADE_URL = (
    "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"
)


def current_district_code(lawd_cd: str) -> str:
    return CURRENT_DISTRICTS.get(lawd_cd, lawd_cd)


def require_gwangju_district(lawd_cd: str) -> str:
    current = current_district_code(lawd_cd)
    if current not in GWANGJU_DISTRICTS:
        raise ValueError("광주 5개 구의 아파트 매매 실거래가만 조회할 수 있습니다.")
    return current


def normalize_text(value: str) -> str:
    if value is None:
        return ""
    value = str(value).strip()
    value = re.sub(r"\s+", "", value)
    return value


def normalize_number(value: str) -> str:
    if value is None:
        return ""
    value = str(value).strip()
    value = re.sub(r"[^0-9]", "", value)
    if value == "":
        return ""
    try:
        return str(int(value))
    except ValueError:
        return value


def split_building_search_keyword(keyword: str) -> dict:
    """
    건물DB 검색어를 도로명, 건물본번, 건물부번으로 분리한다.

    예시
    - 상무대로1147번길16  -> 도로명 상무대로1147번길 / 본번 16
    - 상무대로1147번길 16 -> 도로명 상무대로1147번길 / 본번 16
    - 구성로 200          -> 도로명 구성로 / 본번 200
    - 구성로 194-1        -> 도로명 구성로 / 본번 194 / 부번 1
    """
    compact = normalize_text(keyword)

    road_name = ""
    main_no = ""
    sub_no = ""

    road_match = re.search(r"([가-힣A-Za-z0-9]+(?:대로|로|길)\d*(?:번길|길)?)", compact)
    if road_match:
        road_name = road_match.group(1)

    remain = compact
    if road_name:
        remain = remain.replace(road_name, "", 1)

    nums = re.findall(r"\d+", remain)

    if nums:
        main_no = normalize_number(nums[0])
    if len(nums) >= 2:
        sub_no = normalize_number(nums[1])

    tokens = re.findall(r"[가-힣A-Za-z]+|\d+", compact)

    return {
        "compact": compact,
        "road_name": road_name,
        "main_no": main_no,
        "sub_no": sub_no,
        "tokens": tokens,
    }


def detect_encoding(file_path: str) -> str:
    for enc in ["utf-8-sig", "cp949", "euc-kr", "utf-8"]:
        try:
            with open(file_path, "r", encoding=enc) as f:
                f.readline()
            return enc
        except UnicodeDecodeError:
            continue
    return "cp949"


def months_back_list(months: int) -> list[str]:
    today = datetime.today()
    y = today.year
    m = today.month
    result = []

    for _ in range(months):
        result.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y -= 1
            m = 12

    return result


def safe_get(row: dict, *names: str) -> str:
    for name in names:
        if name in row and row[name] not in [None, ""]:
            return str(row[name]).strip()
    return ""


# ============================================================
# 실거래가 로컬 캐시 DB
# ============================================================

def init_trade_cache_db():
    """
    국토교통부 실거래가 API 조회 결과를 로컬 SQLite DB에 저장한다.
    같은 LAWD_CD + 계약년월 자료는 다음 조회 시 API를 다시 호출하지 않고 즉시 조회한다.
    """
    conn = sqlite3.connect(TRADE_CACHE_DB_FILE)
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS trade_cache_month (
            lawd_cd TEXT NOT NULL,
            deal_ymd TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            row_count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (lawd_cd, deal_ymd)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS apartment_trade (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lawd_cd TEXT,
            deal_ymd TEXT,
            deal_date TEXT,
            apt_name TEXT,
            law_dong TEXT,
            road_name TEXT,
            road_main_no TEXT,
            road_sub_no TEXT,
            jibun TEXT,
            exclu_area TEXT,
            deal_amount TEXT,
            deal_amount_num INTEGER,
            floor TEXT,
            build_year TEXT,
            region_code TEXT,
            dealing_gbn TEXT,
            estate_agent TEXT,
            cancel_yn TEXT,
            cancel_date TEXT,
            raw_json TEXT,
            created_at TEXT,
            UNIQUE (
                lawd_cd,
                deal_ymd,
                deal_date,
                apt_name,
                law_dong,
                road_name,
                road_main_no,
                road_sub_no,
                exclu_area,
                deal_amount,
                floor
            )
        )
    """)

    cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_lawd_month ON apartment_trade(lawd_cd, deal_ymd)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_apt ON apartment_trade(apt_name)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_law_dong ON apartment_trade(law_dong)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_road ON apartment_trade(road_name, road_main_no, road_sub_no)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_date ON apartment_trade(deal_date)")

    cur.execute("CREATE TABLE IF NOT EXISTS apartment_trade_snapshot AS SELECT * FROM apartment_trade WHERE 0")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_snapshot_month ON apartment_trade_snapshot(lawd_cd, deal_ymd)")
    cur.execute("CREATE TABLE IF NOT EXISTS apartment_trade_excel AS SELECT * FROM apartment_trade WHERE 0")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_trade_excel_month ON apartment_trade_excel(lawd_cd, deal_ymd)")

    cur.execute("""CREATE INDEX IF NOT EXISTS idx_trade_complex_area
                   ON apartment_trade(lawd_cd, law_dong, apt_name, jibun, exclu_area)""")
    cur.execute("""CREATE INDEX IF NOT EXISTS idx_trade_snapshot_complex_area
                   ON apartment_trade_snapshot(lawd_cd, law_dong, apt_name, jibun, exclu_area)""")

    conn.commit()
    conn.close()


def is_trade_month_cached(lawd_cd: str, deal_ymd: str) -> bool:
    current = require_gwangju_district(lawd_cd)
    init_trade_cache_db()
    with closing(sqlite3.connect(TRADE_CACHE_DB_FILE)) as conn:
        return conn.execute(
            """SELECT EXISTS(
                   SELECT 1 FROM trade_cache_month WHERE lawd_cd = ? AND deal_ymd = ? AND row_count = 0
                   UNION ALL
                   SELECT 1 FROM apartment_trade_snapshot WHERE lawd_cd = ? AND deal_ymd = ?
                   UNION ALL
                   SELECT 1 FROM apartment_trade WHERE lawd_cd = ? AND deal_ymd = ?
                   UNION ALL
                   SELECT 1 FROM apartment_trade_excel WHERE lawd_cd = ? AND deal_ymd = ?
               )""",
            (current, deal_ymd, current, deal_ymd, LEGACY_DISTRICTS[current], deal_ymd, current, deal_ymd),
        ).fetchone()[0] == 1


def save_trade_month_cache(lawd_cd: str, deal_ymd: str, rows: list[dict], report=None):
    """
    API 원자료를 로컬 DB에 저장한다.
    월별 조회 완료 여부도 함께 저장하여, 거래가 0건인 월도 재호출하지 않도록 한다.
    """
    init_trade_cache_db()

    df = pd.DataFrame(rows)
    if df.empty:
        std_df = pd.DataFrame()
    else:
        for row in rows:
            row["_조회년월"] = deal_ymd
        std_df = standardize_trade_dataframe(pd.DataFrame(rows))

    is_snapshot = lawd_cd in GWANGJU_DISTRICTS
    table = "apartment_trade_snapshot" if is_snapshot else "apartment_trade"
    with closing(sqlite3.connect(TRADE_CACHE_DB_FILE)) as conn, conn:
        if std_df.empty:
            current = require_gwangju_district(lawd_cd)
            existing = conn.execute(
                """SELECT COUNT(*) FROM apartment_trade_snapshot WHERE lawd_cd = ? AND deal_ymd = ?
                   UNION ALL
                   SELECT COUNT(*) FROM apartment_trade WHERE lawd_cd IN (?, ?) AND deal_ymd = ?
                """,
                (current, deal_ymd, current, LEGACY_DISTRICTS[current], deal_ymd),
            ).fetchall()
            preserved = existing[0][0] or existing[1][0]
            if preserved:
                if report:
                    report(f"{lawd_cd} / {deal_ymd} | API 0건과 기존 자료 불일치 · 캐시 {preserved:,}건 유지")
                return

        cur = conn.cursor()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not std_df.empty:
            if is_snapshot:
                # The complete API month is replaced atomically, preserving identical rows.
                cur.execute(f"DELETE FROM {table} WHERE lawd_cd = ? AND deal_ymd = ?",
                            (lawd_cd, deal_ymd))
            insert_sql = f"""
                INSERT INTO {table} (
                    lawd_cd, deal_ymd, deal_date, apt_name, law_dong,
                    road_name, road_main_no, road_sub_no, jibun,
                    exclu_area, deal_amount, deal_amount_num, floor,
                    build_year, region_code, dealing_gbn, estate_agent,
                    cancel_yn, cancel_date, raw_json, created_at
                )
                VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?
                )
            """
            if not is_snapshot:
                insert_sql += """
                    ON CONFLICT (
                        lawd_cd, deal_ymd, deal_date, apt_name, law_dong, road_name,
                        road_main_no, road_sub_no, exclu_area, deal_amount, floor
                    ) DO UPDATE SET
                        cancel_yn = COALESCE(NULLIF(excluded.cancel_yn, ''), apartment_trade.cancel_yn),
                        cancel_date = COALESCE(NULLIF(excluded.cancel_date, ''), apartment_trade.cancel_date)
                """
            for _, r in std_df.iterrows():
                raw_json = str(r.get("원자료", {}))
                cur.execute(insert_sql, (
                    lawd_cd,
                    deal_ymd,
                    r.get("거래일", ""),
                    r.get("아파트명", ""),
                    r.get("법정동", ""),
                    r.get("도로명", ""),
                    r.get("도로명본번", ""),
                    r.get("도로명부번", ""),
                    r.get("지번", ""),
                    r.get("전용면적", ""),
                    r.get("거래금액", ""),
                    r.get("거래금액_만원", None),
                    r.get("층", ""),
                    r.get("건축년도", ""),
                    r.get("지역코드", ""),
                    r.get("거래유형", ""),
                    r.get("중개사소재지", ""),
                    r.get("해제여부", ""),
                    r.get("해제사유발생일", ""),
                    raw_json,
                    now,
                ))

        cur.execute(f"""
            INSERT OR REPLACE INTO trade_cache_month (
                lawd_cd, deal_ymd, fetched_at, row_count
            )
            VALUES (?, ?, ?, (
                SELECT COUNT(*) FROM {table} WHERE lawd_cd = ? AND deal_ymd = ?
            ))
        """, (lawd_cd, deal_ymd, now, lawd_cd, deal_ymd))


def load_trade_cache(lawd_cd: str, deal_ymd_list: list[str]) -> pd.DataFrame:
    """
    로컬 DB에 저장된 실거래가 자료를 조회한다.
    """
    init_trade_cache_db()

    with closing(sqlite3.connect(TRADE_CACHE_DB_FILE)) as conn:
        return read_trade_cache(conn, lawd_cd, deal_ymd_list)


def read_trade_cache(conn, lawd_cd: str, deal_ymd_list: list[str]) -> pd.DataFrame:
    if not deal_ymd_list:
        return pd.DataFrame()

    placeholders = ",".join("(?)" for _ in deal_ymd_list)
    current = require_gwangju_district(lawd_cd)
    params = [*deal_ymd_list, current, current, LEGACY_DISTRICTS[current]]
    has_excel = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'apartment_trade_excel'").fetchone()
    excel_rows = """
            SELECT e.*, -1 AS priority FROM apartment_trade_excel e
              WHERE e.lawd_cd = ? AND e.deal_ymd IN (SELECT ym FROM months)
                AND NOT EXISTS (
                    SELECT 1 FROM trade_cache_month m WHERE m.lawd_cd = e.lawd_cd AND m.deal_ymd = e.deal_ymd
                        AND m.row_count > 0 AND m.fetched_at > e.created_at
                )
            UNION ALL
    """ if has_excel else ""
    if has_excel:
        params.insert(len(deal_ymd_list), current)

    query = f"""
        WITH months(ym) AS (VALUES {placeholders}),
        candidates AS (
            {excel_rows}
            SELECT s.*, 0 AS priority FROM apartment_trade_snapshot s
              WHERE s.lawd_cd = ? AND s.deal_ymd IN (SELECT ym FROM months)
            UNION ALL
            SELECT a.*, 1 AS priority FROM apartment_trade a
              WHERE a.lawd_cd = ? AND a.deal_ymd IN (SELECT ym FROM months)
            UNION ALL
            SELECT a.*, 2 AS priority FROM apartment_trade a
              WHERE a.lawd_cd = ? AND a.deal_ymd IN (SELECT ym FROM months)
        ),
        ranked AS (
            SELECT *, MIN(priority) OVER (PARTITION BY deal_ymd) AS best FROM candidates
        )
        SELECT
            deal_date AS 거래일,
            apt_name AS 아파트명,
            law_dong AS 법정동,
            road_name AS 도로명,
            road_main_no AS 도로명본번,
            road_sub_no AS 도로명부번,
            jibun AS 지번,
            exclu_area AS 전용면적,
            deal_amount AS 거래금액,
            deal_amount_num AS 거래금액_만원,
            floor AS 층,
            build_year AS 건축년도,
            region_code AS 지역코드,
            dealing_gbn AS 거래유형,
            estate_agent AS 중개사소재지,
            cancel_yn AS 해제여부,
            cancel_date AS 해제사유발생일,
            deal_ymd AS 조회년월
        FROM ranked
        WHERE priority = best
        ORDER BY 거래일 DESC
    """

    return pd.read_sql_query(query, conn, params=params)


def load_dashboard_data():
    path = Path(TRADE_CACHE_DB_FILE).resolve()
    if not path.is_file():
        return pd.DataFrame(), {}
    today = date.today()
    months = months_back_list((today.year - 2025) * 12 + today.month)
    frames, coverage = [], {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        for code, name in GWANGJU_DISTRICTS.items():
            data = read_trade_cache(conn, code, months)
            frames.append(data.assign(자치구=name))
            observed = set(data["조회년월"].tolist())
            observed.update(month for month, in conn.execute(
                "SELECT deal_ymd FROM trade_cache_month WHERE lawd_cd = ? AND row_count = 0",
                (code,),
            ))
            coverage[name] = {f"{month[:4]}-{month[4:]}" for month in observed if month in months}
    return pd.concat(frames, ignore_index=True), coverage


def get_missing_trade_months(lawd_cd: str, months: int) -> tuple[list[str], list[str]]:
    """
    최근 N개월 중 캐시가 있는 월과 API 호출이 필요한 월을 구분한다.
    """
    ymds = months_back_list(months)
    cached = []
    missing = []

    for ymd in ymds:
        if is_trade_month_cached(lawd_cd, ymd):
            cached.append(ymd)
        else:
            missing.append(ymd)

    return cached, missing


def fetch_recent_trades_with_cache(service_key: str, lawd_cd: str, months: int, report=None) -> tuple[pd.DataFrame, dict]:
    """
    로컬 캐시를 우선 조회하고, 없는 월만 국토부 API를 호출한다.
    """
    lawd_cd = require_gwangju_district(lawd_cd)
    target_ymds = months_back_list(months)
    cached_months, missing_months = get_missing_trade_months(lawd_cd, months)

    api_called_months = []
    failed_month = None
    if report and cached_months:
        report(f"{lawd_cd} | 로컬 캐시 {len(cached_months)}개월 사용 · {', '.join(cached_months)}")

    for deal_ymd in missing_months:
        try:
            rows = fetch_molit_month(service_key, lawd_cd, deal_ymd, report=report)
            save_trade_month_cache(lawd_cd, deal_ymd, rows, report=report)
        except Exception as exc:
            if report is None:
                raise
            failed_month = deal_ymd
            report(f"{lawd_cd} / {deal_ymd} | 조회 중단 · {exc}")
            break
        api_called_months.append(deal_ymd)

    df = load_trade_cache(lawd_cd, target_ymds)

    info = {
        "target_months": target_ymds,
        "cached_months": cached_months,
        "api_called_months": api_called_months,
        "missing_months": missing_months,
        "failed_month": failed_month,
        "cache_db": TRADE_CACHE_DB_FILE,
    }

    return df, info


def refresh_trade_cache(service_key: str, district_codes=GWANGJU_DISTRICT_CODES, today=None, report=None) -> int:
    """Append pending months and recheck the previous and current month."""
    district_codes = tuple(dict.fromkeys(require_gwangju_district(code) for code in district_codes))
    today = today or datetime.today()
    current = today.year * 12 + today.month - 1
    init_trade_cache_db()
    with closing(sqlite3.connect(TRADE_CACHE_DB_FILE)) as conn:
        last_with_data = dict(conn.execute(
            """SELECT lawd_cd, MAX(deal_ymd) FROM trade_cache_month
               WHERE row_count > 0 AND deal_ymd <= ? GROUP BY lawd_cd""",
            (today.strftime("%Y%m"),),
        ))

    completed = 0
    for district in district_codes:
        start = current - 1
        last = max(last_with_data.get(district, ""), last_with_data.get(LEGACY_DISTRICTS[district], ""))
        if last:
            next_after_last = int(last[:4]) * 12 + int(last[4:])
            start = min(start, next_after_last)
        for month_index in range(start, current + 1):
            year, month = divmod(month_index, 12)
            ym = f"{year:04d}{month + 1:02d}"
            try:
                rows = fetch_molit_month(service_key, district, ym, report=report)
                save_trade_month_cache(district, ym, rows, report=report)
            except Exception as exc:
                raise RuntimeError(f"{district} / {ym} 갱신 실패 (앞서 저장한 대상 {completed}건)\n{exc}") from exc
            completed += 1
    return completed


def backfill_2025_trade_cache(service_key, report=None):
    completed = 0
    failures = []
    for district, name in GWANGJU_DISTRICTS.items():
        for month in range(1, 13):
            ym = f"2025{month:02d}"
            if is_trade_month_cached(district, ym):
                continue
            try:
                rows = fetch_molit_month(service_key, district, ym, report=report)
                save_trade_month_cache(district, ym, rows, report=report)
                completed += 1
            except Exception as exc:
                failures.append(f"{name} {ym}")
                if report:
                    report(f"{name} {ym} 과거 자료 수집 실패 · {exc}")
    if failures:
        raise RuntimeError(f"2025년 월 자료 {completed}개 저장 · 실패 {', '.join(failures)}")
    return completed


def reset_trade_cache_db():
    """
    저장된 실거래가 캐시 DB를 삭제한다.
    """
    if os.path.exists(TRADE_CACHE_DB_FILE):
        os.remove(TRADE_CACHE_DB_FILE)



def extract_apartment_name_from_building_address(address: dict) -> str:
    """
    건물DB 선택 주소에서 실거래가 aptNm 필터에 사용할 아파트명만 추출한다.

    건물DB 도로명주소는 예를 들어 아래처럼 표기될 수 있다.
    - 광주광역시 서구 상무대로1147번길 16 (농성동, 농성 SK VIEW Central)

    이 경우 괄호 안 첫 번째 값은 법정동이고, 두 번째 값이 공동주택명이다.
    실거래가 조회 시에는 '농성동'을 제외하고 '농성 SK VIEW Central'만 사용해야 한다.
    """
    if not address:
        return ""

    law_dong_name = normalize_text(address.get("law_dong_name", ""))
    building_name = str(address.get("building_name", "") or "").strip()
    sigungu_building_name = str(address.get("sigungu_building_name", "") or "").strip()
    road_addr = str(address.get("road_addr", "") or "").strip()

    # 1. 건물DB의 건물명 컬럼이 있으면 우선 사용한다.
    for candidate in [building_name, sigungu_building_name]:
        candidate = candidate.strip()
        if candidate and normalize_text(candidate) != law_dong_name:
            return candidate

    # 2. 도로명주소 괄호 안 참고항목에서 법정동을 제외하고 공동주택명을 추출한다.
    match = re.search(r"\((.*?)\)", road_addr)
    if match:
        inside = match.group(1)
        parts = [p.strip() for p in inside.split(",") if p.strip()]

        for part in parts:
            if normalize_text(part) != law_dong_name:
                return part

    return ""



def load_saved_config() -> dict:
    """저장된 사용자 설정을 불러온다. 현재는 국토부 API 서비스키를 저장한다."""
    if not os.path.exists(CONFIG_FILE):
        return {}

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(config: dict):
    """Write settings atomically so closing during a refresh cannot truncate the key."""
    destination = Path(CONFIG_FILE).resolve()
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=destination.parent, prefix=".env.", delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(config, file, ensure_ascii=False, indent=2)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_service_key(service_key: str):
    """국토교통부 실거래가 API 서비스키를 저장한다."""
    config = load_saved_config()
    config["molit_service_key"] = service_key.strip()
    config["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_config(config)


def save_apartment_service_keys(list_key: str, basic_key: str):
    config = load_saved_config()
    config["apartment_list_service_key"] = list_key.strip()
    config["apartment_basic_service_key"] = basic_key.strip()
    save_config(config)


def get_apartment_service_keys(trade_key: str) -> tuple[str, str]:
    config = load_saved_config()
    return (
        (config.get("apartment_list_service_key") or "").strip() or trade_key,
        (config.get("apartment_basic_service_key") or "").strip() or trade_key,
    )


def get_api_usage_info() -> dict:
    """일일 API 사용량 정보를 반환한다."""
    config = load_saved_config()
    today = datetime.now().strftime("%Y-%m-%d")

    usage_date = config.get("api_usage_date", today)
    usage_count = int(config.get("api_usage_count", 0))

    if usage_date != today:
        usage_date = today
        usage_count = 0
        config["api_usage_date"] = usage_date
        config["api_usage_count"] = usage_count
        save_config(config)

    remaining = max(DAILY_API_LIMIT - usage_count, 0)

    return {
        "date": usage_date,
        "used": usage_count,
        "limit": DAILY_API_LIMIT,
        "remaining": remaining,
    }


def increase_api_usage_count(amount: int = 1):
    """API 호출 성공 또는 호출 시도 기준으로 사용량을 증가시킨다."""
    config = load_saved_config()
    today = datetime.now().strftime("%Y-%m-%d")

    if config.get("api_usage_date") != today:
        config["api_usage_date"] = today
        config["api_usage_count"] = 0

    config["api_usage_count"] = int(config.get("api_usage_count", 0)) + amount
    save_config(config)


def reset_api_usage_count():
    """수동으로 일일 API 사용량 카운터를 0으로 초기화한다."""
    config = load_saved_config()
    config["api_usage_date"] = datetime.now().strftime("%Y-%m-%d")
    config["api_usage_count"] = 0
    save_config(config)



def import_gwangju_road_txt_to_db(txt_path: str) -> int:
    """
    행정안전부 건물DB TXT 파일을 SQLite로 변환한다.

    공식 건물정보 레이아웃 기준:
    0  법정동코드
    1  시도명
    2  시군구명
    3  법정읍면동명
    4  법정리명
    5  산여부
    6  지번본번
    7  지번부번
    8  도로명코드
    9  도로명
    10 지하여부
    11 건물본번
    12 건물부번
    13 건축물대장 건물명
    14 상세건물명
    15 건물관리번호
    16 읍면동일련번호
    17 행정동코드
    18 행정동명
    19 우편번호
    23 고시일자
    25 시군구용 건물명
    26 공동주택여부
    """
    enc = detect_encoding(txt_path)

    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()

    cur.execute("DROP TABLE IF EXISTS road_address")
    cur.execute("""
        CREATE TABLE road_address (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raw_line TEXT,
            manage_no TEXT,
            law_dong_cd TEXT,
            sido TEXT,
            sigungu TEXT,
            law_dong_name TEXT,
            road_cd TEXT,
            road_name TEXT,
            building_main_no TEXT,
            building_sub_no TEXT,
            adm_dong_cd TEXT,
            adm_dong_name TEXT,
            zip_code TEXT,
            notice_date TEXT,
            road_addr TEXT,
            search_text TEXT
        )
    """)

    insert_sql = """
        INSERT INTO road_address (
            raw_line, manage_no, law_dong_cd, sido, sigungu, law_dong_name,
            road_cd, road_name, building_main_no, building_sub_no,
            adm_dong_cd, adm_dong_name, zip_code, notice_date,
            road_addr, search_text
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    count = 0

    with open(txt_path, "r", encoding=enc, errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue

            cols = line.split("|")

            if len(cols) < 20:
                continue
            if not cols[0][:1].isdigit():
                continue

            law_dong_cd = cols[0].strip()
            sido = cols[1].strip() if len(cols) > 1 else ""
            sigungu = cols[2].strip() if len(cols) > 2 else ""
            law_dong_name = cols[3].strip() if len(cols) > 3 else ""
            road_cd = cols[8].strip() if len(cols) > 8 else ""
            road_name = cols[9].strip() if len(cols) > 9 else ""
            underground = cols[10].strip() if len(cols) > 10 else "0"
            building_main_no = normalize_number(cols[11] if len(cols) > 11 else "")
            building_sub_no = normalize_number(cols[12] if len(cols) > 12 else "")
            building_name = cols[13].strip() if len(cols) > 13 else ""
            detail_building_name = cols[14].strip() if len(cols) > 14 else ""
            manage_no = cols[15].strip().replace(" ", "") if len(cols) > 15 else ""
            adm_dong_cd = cols[17].strip() if len(cols) > 17 else ""
            adm_dong_name = cols[18].strip() if len(cols) > 18 else ""
            zip_code = cols[19].strip() if len(cols) > 19 else ""
            notice_date = cols[23].strip() if len(cols) > 23 else ""
            sigungu_building_name = cols[25].strip() if len(cols) > 25 else ""
            apartment_yn = cols[26].strip() if len(cols) > 26 else ""

            if not building_name and sigungu_building_name:
                building_name = sigungu_building_name

            if not road_name or not building_main_no:
                continue

            under_text = "지하" if underground == "1" else ""

            if building_sub_no and building_sub_no != "0":
                road_addr = f"{sido} {sigungu} {road_name} {under_text}{building_main_no}-{building_sub_no}"
            else:
                road_addr = f"{sido} {sigungu} {road_name} {under_text}{building_main_no}"

            ref_parts = []
            if law_dong_name:
                ref_parts.append(law_dong_name)
            if apartment_yn == "1" and building_name:
                ref_parts.append(building_name)

            if ref_parts:
                road_addr = f"{road_addr} ({', '.join(ref_parts)})"

            search_text = normalize_text(
                f"{road_addr} {sido} {sigungu} {law_dong_name} {adm_dong_name} "
                f"{road_name} {building_main_no} {building_sub_no} "
                f"{building_name} {detail_building_name} {sigungu_building_name} "
                f"{law_dong_cd} {manage_no}"
            )

            cur.execute(insert_sql, (
                line, manage_no, law_dong_cd, sido, sigungu, law_dong_name,
                road_cd, road_name, building_main_no, building_sub_no,
                adm_dong_cd, adm_dong_name, zip_code, notice_date,
                road_addr, search_text
            ))

            count += 1

    cur.execute("CREATE INDEX IF NOT EXISTS idx_road_search ON road_address(search_text)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_road_name_main ON road_address(road_name, building_main_no, building_sub_no)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_lawd ON road_address(law_dong_cd)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sigungu ON road_address(sigungu)")

    conn.commit()
    conn.close()

    return count


def search_local_road_address(keyword: str, limit: int = 500) -> list[tuple]:
    """
    건물DB 공식 검색 방식에 맞춰 도로명 + 건물번호를 분리하여 검색한다.
    1차: 도로명 + 건물본번 + 건물부번
    2차: 토큰 AND 검색
    3차: 전체 문자열 검색
    """
    parsed = split_building_search_keyword(keyword)
    compact = parsed["compact"]
    road_name = parsed["road_name"]
    main_no = parsed["main_no"]
    sub_no = parsed["sub_no"]
    tokens = parsed["tokens"]

    if not compact:
        return []

    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()

    base_select = """
        SELECT
            id,
            road_addr,
            sido,
            sigungu,
            law_dong_name,
            road_name,
            building_main_no,
            building_sub_no,
            law_dong_cd,
            adm_dong_cd,
            adm_dong_name,
            zip_code
        FROM road_address
    """

    rows = []

    conditions = []
    params = []

    if road_name:
        conditions.append("REPLACE(road_name, ' ', '') LIKE ?")
        params.append(f"%{road_name}%")

    if main_no:
        conditions.append("CAST(building_main_no AS INTEGER) = CAST(? AS INTEGER)")
        params.append(main_no)

    if sub_no:
        conditions.append("CAST(building_sub_no AS INTEGER) = CAST(? AS INTEGER)")
        params.append(sub_no)

    if conditions:
        sql = base_select + " WHERE " + " AND ".join(conditions)
        sql += """
            ORDER BY sigungu, road_name, CAST(building_main_no AS INTEGER), CAST(building_sub_no AS INTEGER)
            LIMIT ?
        """
        cur.execute(sql, params + [limit])
        rows = cur.fetchall()

    if not rows:
        token_conditions = []
        token_params = []

        for token in tokens:
            token = normalize_text(token)
            if len(token) < 2 and not token.isdigit():
                continue
            token_conditions.append("search_text LIKE ?")
            token_params.append(f"%{token}%")

        if token_conditions:
            sql = base_select + " WHERE " + " AND ".join(token_conditions)
            sql += """
                ORDER BY sigungu, road_name, CAST(building_main_no AS INTEGER), CAST(building_sub_no AS INTEGER)
                LIMIT ?
            """
            cur.execute(sql, token_params + [limit])
            rows = cur.fetchall()

    if not rows:
        sql = base_select + """
            WHERE search_text LIKE ?
            ORDER BY sigungu, road_name, CAST(building_main_no AS INTEGER), CAST(building_sub_no AS INTEGER)
            LIMIT ?
        """
        cur.execute(sql, (f"%{compact}%", limit))
        rows = cur.fetchall()

    conn.close()

    return rows


def get_address_by_id(row_id: int) -> dict | None:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cur.execute("SELECT * FROM road_address WHERE id = ?", (row_id,))
    row = cur.fetchone()

    conn.close()

    if row is None:
        return None

    return dict(row)


def parse_molit_xml(xml_text: str):
    rows = []
    result_code = ""
    result_msg = ""

    root = ET.fromstring(xml_text)

    code_node = root.find(".//resultCode")
    msg_node = root.find(".//resultMsg")

    if code_node is not None and code_node.text:
        result_code = code_node.text.strip()

    if msg_node is not None and msg_node.text:
        result_msg = msg_node.text.strip()

    for item in root.findall(".//item"):
        row = {}
        for child in list(item):
            tag = child.tag.strip()
            text = child.text.strip() if child.text else ""
            row[tag] = text
        if row:
            rows.append(row)

    pagination = {}
    for field in ("totalCount", "numOfRows", "pageNo"):
        value = (root.findtext(f".//{field}") or "").strip()
        if value.isdecimal():
            pagination[field] = int(value)
    return rows, result_code, result_msg, pagination


def request_molit_apt_trade(
    service_key: str,
    lawd_cd: str,
    deal_ymd: str,
    page_no: int = 1,
    num_rows: int = 1000,
    report=None,
) -> tuple[list[dict], str, str]:
    rows, code, message, _, _ = request_molit_trade_page(
        service_key, lawd_cd, deal_ymd, page_no, num_rows, report
    )
    return rows, code, message


def request_molit_trade_page(
    service_key: str,
    lawd_cd: str,
    deal_ymd: str,
    page_no: int = 1,
    num_rows: int = 1000,
    report=None,
) -> tuple[list[dict], str, str, dict[str, int], int]:
    """Request a transaction page and report each HTTPS attempt without credentials."""
    lawd_cd = require_gwangju_district(lawd_cd)
    raw_key = service_key.strip()
    key_candidates = tuple(dict.fromkeys(key for key in (raw_key, unquote(raw_key)) if key))
    headers = {
        "User-Agent": "Mozilla/5.0 Python requests real-estate-trade-search",
        "Accept": "application/xml,text/xml,*/*",
    }
    errors = []
    label = f"{lawd_cd} / {deal_ymd} / 일반자료 HTTPS"
    for key in key_candidates:
        usage = get_api_usage_info()
        if usage["remaining"] <= 0:
            raise RuntimeError("일일 API 사용 가능 건수를 모두 사용했습니다.")
        increase_api_usage_count(1)
        try:
            response = requests.get(
                MOLIT_APT_TRADE_URL,
                params={
                    "serviceKey": key, "LAWD_CD": lawd_cd, "DEAL_YMD": deal_ymd,
                    "pageNo": page_no, "numOfRows": num_rows,
                },
                headers=headers,
                timeout=25,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            error = f"접속 실패 · {type(exc).__name__}"
        else:
            status = response.status_code
            if report:
                report(f"{label} | 접속 성공 · HTTP {status} 응답")
            if status != 200:
                error = f"데이터 수신 실패 · HTTP {status}"
                if status == 403:
                    error += " (일반자료 API 활용 승인과 서비스키를 확인하세요)"
            else:
                try:
                    rows, code, message, pagination = parse_molit_xml(response.text)
                except ET.ParseError:
                    error = "데이터 수신 실패 · XML 형식 오류"
                else:
                    if code in {"00", "000", "0", "NORMAL_SERVICE"}:
                        matched_rows = [
                            row for row in rows if row.get("sggCd") in (None, "", lawd_cd)
                        ]
                        if report:
                            summary = f"데이터 수신 성공 · {len(matched_rows):,}건"
                            total = pagination.get("totalCount")
                            if total is not None:
                                summary += f" (API 전체 건수 {total:,}건)"
                            report(f"{label} | {summary}")
                            outside = len(rows) - len(matched_rows)
                            if outside:
                                report(f"{label} | 요청 지역과 다른 거래 {outside:,}건 제외")
                        return matched_rows, code, message, pagination, len(rows)
                    safe_code = code if re.fullmatch(r"[0-9]{1,4}", code) else "확인 불가"
                    error = f"데이터 수신 실패 · API 응답코드 {safe_code}"
                    response_text = response.text.upper()
                    if "SERVICE_KEY_IS_NOT_REGISTERED_ERROR" in response_text:
                        error += " (등록되지 않은 서비스키)"
                    elif "SERVICE_ACCESS_DENIED_ERROR" in response_text:
                        error += " (활용 승인 확인)"
        errors.append(f"{label} | {error}")
        if report:
            report(errors[-1])

    raise RuntimeError("\n".join(errors) or "서비스키가 입력되지 않았습니다.")


def fetch_recent_trades(service_key: str, lawd_cd: str, months: int) -> pd.DataFrame:
    all_rows = []

    for deal_ymd in months_back_list(months):
        rows = fetch_molit_month(service_key, lawd_cd, deal_ymd)
        for row in rows:
            row["_조회년월"] = deal_ymd
            all_rows.append(row)

    if not all_rows:
        return pd.DataFrame()

    df = pd.DataFrame(all_rows)
    df = standardize_trade_dataframe(df)

    return df


def standardize_trade_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df

    records = []

    for _, r in df.iterrows():
        row = r.to_dict()

        deal_year = safe_get(row, "dealYear", "년")
        deal_month = safe_get(row, "dealMonth", "월")
        deal_day = safe_get(row, "dealDay", "일")

        if deal_year and deal_month and deal_day:
            deal_date = f"{deal_year}-{int(deal_month):02d}-{int(deal_day):02d}"
        else:
            deal_date = safe_get(row, "_조회년월")

        apt_name = safe_get(row, "aptNm", "아파트", "aptName")
        law_dong = safe_get(row, "umdNm", "법정동", "dong")
        road_name = safe_get(row, "roadNm", "도로명")
        road_main = safe_get(row, "roadNmBonbun", "도로명건물본번호코드")
        road_sub = safe_get(row, "roadNmBubun", "도로명건물부번호코드")
        jibun = safe_get(row, "jibun", "지번")
        exclu_area = safe_get(row, "excluUseAr", "전용면적")
        deal_amount = safe_get(row, "dealAmount", "거래금액")
        floor = safe_get(row, "floor", "층")
        build_year = safe_get(row, "buildYear", "건축년도")
        sgg_cd = safe_get(row, "sggCd", "지역코드")
        cancel_yn = safe_get(row, "cdealType", "해제여부")
        cancel_date = safe_get(row, "cdealDay", "해제사유발생일")
        dealing_gbn = safe_get(row, "dealingGbn", "거래유형")
        estate_agent = safe_get(row, "estateAgentSggNm", "중개사소재지")

        amount_num = None
        if deal_amount:
            try:
                amount_num = int(re.sub(r"[^0-9]", "", deal_amount))
            except ValueError:
                amount_num = None

        records.append({
            "거래일": deal_date,
            "아파트명": apt_name,
            "법정동": law_dong,
            "도로명": road_name,
            "도로명본번": normalize_number(road_main),
            "도로명부번": normalize_number(road_sub),
            "지번": jibun,
            "전용면적": exclu_area,
            "거래금액": deal_amount,
            "거래금액_만원": amount_num,
            "층": floor,
            "건축년도": build_year,
            "지역코드": sgg_cd,
            "거래유형": dealing_gbn,
            "중개사소재지": estate_agent,
            "해제여부": cancel_yn,
            "해제사유발생일": cancel_date,
            "조회년월": safe_get(row, "_조회년월"),
            "원자료": row
        })

    out = pd.DataFrame(records)

    if "거래일" in out.columns:
        out = out.sort_values(by=["거래일"], ascending=False)

    return out.reset_index(drop=True)


def normalize_apartment_name(value) -> str:
    return normalize_text(value).casefold()


def filter_trade_by_selected_address(
    df: pd.DataFrame,
    address: dict,
    apt_keyword: str = "",
) -> pd.DataFrame:
    if df.empty:
        return df

    road = normalize_text(address.get("road_name"))
    main_no = normalize_number(address.get("building_main_no"))
    sub_no = normalize_number(address.get("building_sub_no")) or "0"
    dong = normalize_text(address.get("law_dong_name"))
    names = df["아파트명"].fillna("").map(normalize_apartment_name)
    roads = df["도로명"].fillna("").map(normalize_text).replace({"nan": "", "None": ""})
    main_numbers = df["도로명본번"].fillna("").map(normalize_number)
    sub_numbers = df["도로명부번"].fillna("").map(normalize_number).replace("", "0")
    complete_road = roads.ne("") & main_numbers.ne("")

    exact_road = complete_road & roads.eq(road) & main_numbers.eq(main_no) & sub_numbers.eq(sub_no)
    building = normalize_apartment_name(extract_apartment_name_from_building_address(address))
    same_dong = df["법정동"].fillna("").map(normalize_text).eq(dong)
    fallback = ~complete_road & same_dong & names.eq(building) & bool(building and dong)
    matched = exact_road | fallback
    if apt_keyword:
        matched &= names.eq(normalize_apartment_name(apt_keyword))
    return df.loc[matched].reset_index(drop=True)


def collect_complex_areas(district, name, address, parcel, selected_area):
    today = date.today()
    months = months_back_list((today.year - 2025) * 12 + today.month)
    path = Path(TRADE_CACHE_DB_FILE).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        history = read_trade_cache(conn, district, months)
    matched = filter_trade_by_selected_address(history, address, name)
    lot = str(parcel or "").strip()
    if lot and lot not in {"nan", "-"}:
        matched = matched.loc[matched["지번"].fillna("").astype(str).str.strip().eq(lot)]
    return area_values([selected_area, *matched["전용면적"].tolist()])


def trade_master_key(row, district):
    dong = complex_value(row.get("법정동"))
    parcel = complex_value(row.get("지번"))
    name = complex_value(row.get("아파트명"))
    if dong and name and re.fullmatch(r"\d+(?:-\d+)?", parcel):
        return master_identity(district, name, {"law_dong_name": dong}, parcel)
    return None


def read_complex_master(row, address, list_key, basic_key, *, refresh=False, road_only=False):
    district = require_gwangju_district(address["law_dong_cd"][:5])
    name = row["아파트명"]
    parcel = complex_value(row.get("지번"))
    identity = master_identity(district, name, address, parcel)
    areas = collect_complex_areas(district, name, address, parcel, row.get("전용면적"))

    def fetch_profile():
        if not list_key or not basic_key:
            raise ComplexInfoError("API 관리에서 승인된 공동주택 키를 입력하세요.")
        return find_complex_info(list_key, district, name, address, parcel,
                                 basic_service_key=basic_key, road_only=road_only)

    alias = trade_master_key(row, district)
    return ApartmentMaster().lookup(identity, areas, fetch_profile, refresh=refresh,
                                    alias=alias if alias != identity else None)


class GwangjuTradeSearchApp:
    def __init__(self, root, *, manage_api=None, open_detail=None, on_api_state=None, auto_refresh=True):
        self.root = root
        self.manage_api = manage_api
        self.open_detail = open_detail
        self.on_api_state = on_api_state
        self.root.title("광주 건물DB 기반 국토교통부 아파트 실거래가 조회")
        self.root.geometry("1400x850")
        self.root.minsize(960, 720)

        self.address_rows = []
        self.selected_address = None
        self.trade_df = pd.DataFrame()
        self.filtered_trade_df = pd.DataFrame()
        self.apt_name_list = []
        self.saved_config = load_saved_config()
        self.auto_selected_apt_name = ""
        self.last_cache_info = {}
        self.cache_refresh_running = False
        self.api_history = deque(maxlen=1000)
        self.api_log_window = None
        self.apartment_settings_window = None
        self.dashboard = None

        init_trade_cache_db()

        self.create_widgets()
        if auto_refresh and self.saved_config.get("molit_service_key", "").strip():
            self.root.after(150, self.start_api_refresh)

    def create_widgets(self):
        self.configure_styles()
        self.create_search_frame()
        self.body = ttk.Frame(self.root, style="Page.TFrame", padding=(28, 9))
        self.body.pack(fill="both", expand=True)
        self.create_file_frame()
        self.create_address_result_frame()
        self.create_trade_condition_frame()
        self.create_detail_frame()
        self.create_trade_result_frame()

    def configure_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        font = ("맑은 고딕", 10)
        style.configure(".", font=font, foreground="#17323b")
        style.configure("Page.TFrame", background="#f2f6f6")
        style.configure("Hero.TFrame", background="#12383e")
        style.configure("Hero.TLabel", background="#12383e", foreground="#d5e8e7")
        style.configure(
            "HeroTitle.TLabel", background="#12383e", foreground="#ffffff",
            font=("맑은 고딕", 25, "bold")
        )
        style.configure(
            "Card.TLabelframe", background="#ffffff", bordercolor="#cbdadf",
            lightcolor="#ffffff", darkcolor="#ffffff", relief="solid"
        )
        style.configure(
            "Card.TLabelframe.Label", background="#ffffff", foreground="#17323b",
            font=("맑은 고딕", 11, "bold")
        )
        for widget in ("TFrame", "TLabel", "TCheckbutton"):
            style.configure(widget, background="#ffffff")
        style.configure("TButton", padding=(9, 5), background="#f4f8f9", bordercolor="#bacdd2")
        style.configure("Accent.TButton", background="#a8e4d1", font=("맑은 고딕", 10, "bold"))
        style.map("Accent.TButton", background=[("pressed", "#7fceb6"), ("active", "#beefdf")])
        style.configure("TEntry", padding=5, fieldbackground="#ffffff")
        style.configure("TCombobox", padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", "#ffffff")])
        style.configure("Treeview", rowheight=25, background="#ffffff", fieldbackground="#ffffff")
        style.configure("Treeview.Heading", background="#e8f1f2", font=("맑은 고딕", 10, "bold"))
        style.map("Treeview", background=[("selected", "#c6e9df")], foreground=[("selected", "#12383e")])

    def create_file_frame(self):
        self.settings_frame = ttk.LabelFrame(
            self.body, text="데이터 및 API 설정", style="Card.TLabelframe", padding=(10, 4)
        )
        frame = ttk.Frame(self.settings_frame)
        frame.pack(fill="x", pady=2)

        ttk.Button(
            frame,
            text="TXT 파일 불러오기 및 DB 생성",
            command=self.load_txt_file
        ).pack(side="left", padx=5, pady=5)

        self.lbl_db_status = ttk.Label(frame, text=self.get_db_status())
        self.lbl_db_status.pack(side="left", padx=10)

        frame = ttk.Frame(self.settings_frame)
        frame.pack(fill="x", pady=2)
        ttk.Label(frame, text="국토부 서비스키").pack(side="left", padx=5)

        self.entry_api_key = ttk.Entry(frame, width=28, show="*")
        self.entry_api_key.pack(side="left", padx=5)

        saved_key = self.saved_config.get("molit_service_key", "")
        if saved_key:
            self.entry_api_key.insert(0, saved_key)

        ttk.Button(
            frame,
            text="API 키 저장",
            command=self.save_api_key
        ).pack(side="left", padx=5)

        self.var_show_key = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame,
            text="키 표시",
            variable=self.var_show_key,
            command=self.toggle_api_key
        ).pack(side="left", padx=5)

        ttk.Button(frame, text="공동주택 API 키 설정", command=self.show_apartment_api_settings).pack(
            side="left", padx=5
        )

        frame = ttk.Frame(self.settings_frame)
        frame.pack(fill="x", pady=2)
        self.lbl_api_usage = ttk.Label(frame, text=self.get_api_usage_status_text())
        self.lbl_api_usage.pack(side="left", padx=12)

        ttk.Button(
            frame,
            text="API 카운터 초기화",
            command=self.reset_api_counter
        ).pack(side="left", padx=5)

        ttk.Button(
            frame,
            text="실거래가 캐시 삭제",
            command=self.reset_trade_cache
        ).pack(side="left", padx=5)

    def show_apartment_api_settings(self):
        if self.apartment_settings_window is not None and self.apartment_settings_window.winfo_exists():
            self.apartment_settings_window.lift()
            return

        window = tk.Toplevel(self.root)
        self.apartment_settings_window = window
        window.title("공동주택 API 키 설정")
        window.transient(self.root)
        form = ttk.Frame(window, padding=16)
        form.pack(fill="both", expand=True)
        config = load_saved_config()

        ttk.Label(form, text="단지 목록 API 키").pack(anchor="w")
        list_key = ttk.Entry(form, width=44, show="*")
        list_key.insert(0, config.get("apartment_list_service_key") or "")
        list_key.pack(fill="x", pady=(3, 8))
        ttk.Label(form, text="기본·상세 정보 API 키").pack(anchor="w")
        basic_key = ttk.Entry(form, width=44, show="*")
        basic_key.insert(0, config.get("apartment_basic_service_key") or "")
        basic_key.pack(fill="x", pady=(3, 8))
        ttk.Label(form, text="빈 항목에는 실거래가 API 키를 사용합니다.").pack(anchor="w", pady=(0, 10))

        def save(event=None):
            if self.api_refresh_in_progress():
                messagebox.showinfo("공동주택 API 키 설정", "실거래가 API 갱신이 완료된 뒤 저장하세요.", parent=window)
                return
            try:
                save_apartment_service_keys(list_key.get(), basic_key.get())
            except OSError:
                messagebox.showerror("공동주택 API 키 설정", "로컬 설정 파일에 키를 저장하지 못했습니다.", parent=window)
                return
            self.write_detail("공동주택 API 키 설정을 저장했습니다.")
            window.destroy()

        ttk.Button(form, text="저장", style="Accent.TButton", command=save).pack(anchor="e")
        window.bind("<Return>", save)
        list_key.focus_set()

    def create_search_frame(self):
        hero = ttk.Frame(self.root, style="Hero.TFrame", padding=(20, 12, 20, 8))
        hero.pack(fill="x")
        ttk.Label(hero, text="광주 아파트 실거래가 검색", style="HeroTitle.TLabel").pack()
        ttk.Label(
            hero, text="도로명주소를 선택하고 기간과 단지를 지정해 매매 신고자료를 조회하세요.",
            style="Hero.TLabel"
        ).pack(pady=(3, 6))

        search = ttk.Frame(hero, style="Hero.TFrame")
        search.pack()
        ttk.Label(search, text="도로명주소 또는 건물명", style="Hero.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        self.entry_keyword = ttk.Entry(search, width=47)
        self.entry_keyword.grid(row=1, column=0, sticky="ew", pady=4)
        self.entry_keyword.bind("<Return>", lambda event: self.run_address_search())
        ttk.Button(
            search, text="주소 검색", style="Accent.TButton", command=self.run_address_search
        ).grid(row=1, column=1, padx=8)
        if not self.manage_api:
            ttk.Button(search, text="전체 초기화", command=self.reset_all_results).grid(row=1, column=2)
        ttk.Label(search, text="예: 구성로 200", style="Hero.TLabel").grid(row=2, column=0, sticky="w")
        if self.manage_api:
            ttk.Button(hero, text="주소 DB 등록", command=self.load_txt_file).place(relx=1, anchor="ne")
            return
        self.api_refresh_button = ttk.Button(
            hero, text="API 자료 갱신", style="Accent.TButton", command=self.start_api_refresh
        )
        self.api_refresh_button.place(x=0, y=0)
        ttk.Button(hero, text="API 처리 내역", command=self.show_api_history).place(x=0, y=37)
        ttk.Button(hero, text="데이터 · API 설정", command=self.toggle_settings).place(relx=1, x=0, y=0, anchor="ne")
        ttk.Button(hero, text="통계 대시보드", style="Accent.TButton", command=self.show_dashboard).place(
            relx=1, y=37, anchor="ne"
        )

    def show_dashboard(self):
        if self.dashboard is not None and self.dashboard.window.winfo_exists():
            self.dashboard.window.lift()
            return
        self.dashboard = TradeDashboard(
            self.root, GWANGJU_DISTRICTS.values(), load_dashboard_data, on_open_trade=self.open_detail,
        )

    def toggle_settings(self):
        if self.settings_frame.winfo_ismapped():
            self.settings_frame.pack_forget()
        else:
            self.settings_frame.pack(fill="x", pady=(0, 8), before=self.address_result_frame)

    def create_trade_condition_frame(self):
        card = ttk.LabelFrame(self.body, text="조회 조건", style="Card.TLabelframe", padding=(8, 4))
        card.pack(fill="x", pady=(0, 8))
        frame = ttk.Frame(card)
        frame.pack(fill="x")

        ttk.Label(frame, text="최근 조회개월").pack(side="left", padx=5)

        self.combo_months = ttk.Combobox(
            frame,
            width=8,
            state="readonly",
            values=["1", "3", "6", "12", "24", "36"]
        )
        self.combo_months.set("1")
        self.combo_months.bind("<<ComboboxSelected>>", lambda event: self.clear_trade_selection())
        self.combo_months.pack(side="left", padx=5)

        ttk.Label(frame, text="아파트명 선택").pack(side="left", padx=10)

        self.combo_apt_keyword = ttk.Combobox(frame, width=23, state="readonly", values=["전체"])
        self.combo_apt_keyword.set("전체")
        self.combo_apt_keyword.pack(side="left", padx=5)
        self.combo_apt_keyword.bind("<<ComboboxSelected>>", self.on_select_apt_name)

        if not self.manage_api:
            ttk.Button(frame, text="아파트목록 생성", command=self.build_apt_name_filter).pack(side="left", padx=5)

            ttk.Button(frame, text="자동 단지검색", command=self.auto_select_apartment_name).pack(side="left", padx=5)

        frame = ttk.Frame(card)
        frame.pack(fill="x", pady=(4, 0))
        ttk.Label(frame, text="선택한 주소와 일치하는 거래만 표시").pack(side="left", padx=5)
        ttk.Button(
            frame, text="실거래가 조회", style="Accent.TButton", command=self.run_trade_search
        ).pack(side="right", padx=5)

    def create_address_result_frame(self):
        frame = ttk.LabelFrame(
            self.body, text="주소 검색 결과", style="Card.TLabelframe", padding=(8, 4)
        )
        self.address_result_frame = frame
        frame.pack(fill="x", pady=(0, 8))

        columns = (
            "id", "road_addr", "sido", "sigungu", "law_dong_name",
            "road_name", "main_no", "sub_no", "law_dong_cd",
            "lawd_cd", "adm_dong_name", "zip_code"
        )

        self.tree_addr = ttk.Treeview(frame, columns=columns, show="headings", height=2)

        headings = {
            "id": "ID",
            "road_addr": "도로명주소",
            "sido": "시도",
            "sigungu": "시군구",
            "law_dong_name": "법정동",
            "road_name": "도로명",
            "main_no": "본번",
            "sub_no": "부번",
            "law_dong_cd": "법정동코드",
            "lawd_cd": "LAWD_CD",
            "adm_dong_name": "행정동",
            "zip_code": "우편번호"
        }

        widths = {
            "id": 55,
            "road_addr": 330,
            "sido": 90,
            "sigungu": 80,
            "law_dong_name": 90,
            "road_name": 170,
            "main_no": 60,
            "sub_no": 60,
            "law_dong_cd": 105,
            "lawd_cd": 80,
            "adm_dong_name": 90,
            "zip_code": 80
        }

        for col in columns:
            self.tree_addr.heading(col, text=headings[col])
            self.tree_addr.column(col, width=widths[col], anchor="center")

        self.layout_result_table(frame, self.tree_addr)


        self.tree_addr.bind("<<TreeviewSelect>>", self.on_select_address)

    def create_trade_result_frame(self):
        card = ttk.LabelFrame(
            self.body, text="아파트 매매 실거래가", style="Card.TLabelframe", padding=(8, 4)
        )
        card.pack(fill="both", expand=True, pady=(0, 8))
        actions = ttk.Frame(card)
        actions.pack(fill="x", pady=(0, 4))
        ttk.Button(actions, text="엑셀 저장", command=self.save_trade_excel).pack(side="right")
        self.complex_info_button = ttk.Button(actions, text="단지 기본정보", command=self.show_complex_info)
        self.complex_info_button.pack(side="right", padx=(0, 8))
        frame = ttk.Frame(card)
        frame.pack(fill="both", expand=True)

        columns = (
            "거래일", "아파트명", "법정동", "도로명", "도로명본번", "도로명부번",
            "전용면적", "거래금액", "층", "건축년도", "거래유형", "중개사소재지", "해제여부"
        )

        self.tree_trade = ttk.Treeview(frame, columns=columns, show="headings", height=5)
        self.tree_trade.bind("<Return>", self.show_complex_info)
        self.tree_trade.bind("<Double-1>", self.open_complex_info_row)

        widths = {
            "거래일": 95,
            "아파트명": 180,
            "법정동": 90,
            "도로명": 140,
            "도로명본번": 80,
            "도로명부번": 80,
            "전용면적": 90,
            "거래금액": 95,
            "층": 60,
            "건축년도": 80,
            "거래유형": 90,
            "중개사소재지": 150,
            "해제여부": 80
        }

        for col in columns:
            self.tree_trade.heading(col, text=col)
            self.tree_trade.column(col, width=widths.get(col, 100), anchor="center")

        self.layout_result_table(frame, self.tree_trade)


    def layout_result_table(self, frame, tree):
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)

    def create_detail_frame(self):
        frame = ttk.LabelFrame(self.body, text="처리 결과", style="Card.TLabelframe", padding=(8, 4))
        frame.pack(side="bottom", fill="x")

        self.txt_detail = tk.Text(
            frame, height=2, wrap="word", relief="flat", padx=5, pady=3,
            foreground="#17323b", background="#ffffff", font=("맑은 고딕", 10)
        )
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.txt_detail.yview)
        scrollbar.pack(side="right", fill="y")
        self.txt_detail.configure(yscrollcommand=scrollbar.set)
        self.txt_detail.pack(side="left", fill="x", expand=True)

    def record_api_history(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.api_history.append(f"[{timestamp}] {message}")
        if self.api_log_window is not None and self.api_log_window.winfo_exists():
            self.render_api_history()

    def render_api_history(self):
        self.api_log_text.configure(state="normal")
        self.api_log_text.delete("1.0", tk.END)
        self.api_log_text.insert("1.0", "\n".join(self.api_history) or "기록된 API 작업이 없습니다.")
        self.api_log_text.configure(state="disabled")
        self.api_log_text.see(tk.END)

    def show_api_history(self):
        if self.api_log_window is not None and self.api_log_window.winfo_exists():
            self.api_log_window.lift()
            return

        self.api_log_window = tk.Toplevel(self.root)
        self.api_log_window.title("국토교통부 API 처리 내역")
        self.api_log_window.geometry("850x420")
        frame = ttk.Frame(self.api_log_window, padding=10)
        frame.pack(fill="both", expand=True)
        self.api_log_text = tk.Text(frame, wrap="word", font=("맑은 고딕", 10))
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.api_log_text.yview)
        self.api_log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.api_log_text.pack(side="left", fill="both", expand=True)
        self.render_api_history()

    def start_api_refresh(self, *, history=False):
        if self.api_refresh_in_progress():
            return
        service_key = self.entry_api_key.get().strip()
        if not service_key:
            if self.manage_api:
                self.manage_api()
            else:
                if not self.settings_frame.winfo_ismapped():
                    self.toggle_settings()
                self.entry_api_key.focus_set()
            self.write_detail("API 관리에서 승인된 실거래가 API 키를 입력하세요.")
            return

        self.cache_refresh_running = True
        if hasattr(self, "api_refresh_button"):
            self.api_refresh_button.configure(text="API 갱신 중…")
        if self.on_api_state:
            self.on_api_state("running", "API 자료 갱신 중 · 저장된 통계를 먼저 표시합니다.")
        scope = "2025년 1~12월 누락 거래" if history else "누락·최근 거래월"
        self.write_detail(f"국토교통부 API에서 광주 5개 구의 {scope} 자료를 갱신하고 있습니다.")
        self.record_api_history(f"광주 5개 구 API 갱신 시작 · {scope}")
        outcome = SimpleQueue()

        def report(message):
            outcome.put(("log", message))

        def refresh():
            try:
                task = backfill_2025_trade_cache if history else refresh_trade_cache
                completed = task(service_key, report=report)
            except Exception as exc:
                outcome.put(("error", str(exc)))
            else:
                outcome.put(("done", completed))

        Thread(target=refresh, daemon=True).start()
        self.root.after(150, self.finish_api_refresh, outcome)

    def finish_api_refresh(self, outcome):
        while True:
            try:
                status, result = outcome.get_nowait()
            except Empty:
                self.root.after(150, self.finish_api_refresh, outcome)
                return
            if status != "log":
                break
            self.record_api_history(result)

        self.cache_refresh_running = False
        if hasattr(self, "api_refresh_button"):
            self.api_refresh_button.configure(text="API 자료 갱신")
        self.refresh_api_usage_label()
        if status == "done":
            self.record_api_history(f"API 갱신 완료 · 지역·거래월 {result}개 처리")
            self.write_detail(
                f"API 자료 갱신 완료 · 지역·거래월 {result}건 확인\n"
                "실거래가 조회를 누르면 갱신한 캐시 내용을 볼 수 있습니다."
            )
        else:
            self.record_api_history(f"API 갱신 중단 · {result}")
            self.write_detail("API 자료 갱신이 중단되었습니다. API 처리 내역을 확인하세요.")
        if self.on_api_state:
            summary = f"API 갱신 완료 · 지역·월 {result}개 확인" if status == "done" else "API 갱신 중단 · API 관리에서 내역 확인"
            self.on_api_state(status, summary)

    def api_refresh_in_progress(self):
        if not self.cache_refresh_running:
            return False
        self.write_detail("국토교통부 API에서 자료를 가져오는 중입니다. 완료되면 이곳에 결과가 표시됩니다.")
        return True

    def get_api_usage_status_text(self):
        usage = get_api_usage_info()
        return f"API 사용량: {usage['used']:,}/{usage['limit']:,}건, 잔여 {usage['remaining']:,}건"

    def refresh_api_usage_label(self):
        if hasattr(self, "lbl_api_usage"):
            self.lbl_api_usage.config(text=self.get_api_usage_status_text())

    def reset_api_counter(self):
        if self.api_refresh_in_progress():
            return

        if not messagebox.askyesno(
            "확인",
            "일일 API 사용량 카운터를 0으로 초기화하시겠습니까?\\n"
            "공공데이터포털의 실제 서버 사용량이 초기화되는 것은 아니며, 본 프로그램의 내부 카운터만 초기화됩니다."
        ):
            return

        reset_api_usage_count()
        self.refresh_api_usage_label()
        messagebox.showinfo("완료", "프로그램 내부 API 사용량 카운터를 초기화했습니다.")



    def reset_trade_cache(self):
        """
        저장된 실거래가 캐시 DB를 삭제한다.
        주소DB, API키, API 사용량 카운터는 유지한다.
        """
        if self.api_refresh_in_progress():
            return

        if not messagebox.askyesno(
            "확인",
            "저장된 실거래가 캐시 DB를 삭제하시겠습니까?\n"
            "삭제 후 같은 지역·월 조회 시 API를 다시 호출합니다."
        ):
            return

        try:
            reset_trade_cache_db()
            init_trade_cache_db()

            self.trade_df = pd.DataFrame()
            self.filtered_trade_df = pd.DataFrame()
            self.apt_name_list = []
            self.last_cache_info = {}

            self.clear_trade_results()
            self.combo_apt_keyword["values"] = ["전체"]
            self.combo_apt_keyword.set("전체")

            self.write_detail(
                "[실거래가 캐시 삭제 완료]\n"
                "저장된 실거래가 조회 결과를 삭제했습니다.\n"
                "주소 DB, API 키, API 사용량 카운터는 유지됩니다."
            )
            messagebox.showinfo("완료", "실거래가 캐시 DB를 삭제했습니다.")
        except Exception as e:
            messagebox.showerror("캐시 삭제 오류", str(e))


    def save_api_key(self):
        """입력한 국토부 실거래가 API 서비스키를 저장하여 다음 실행 시에도 계속 사용한다."""
        service_key = self.entry_api_key.get().strip()

        if not service_key:
            messagebox.showwarning("확인", "저장할 국토교통부 실거래가 API 서비스키를 입력하십시오.")
            return

        try:
            save_service_key(service_key)
            self.saved_config = load_saved_config()
            messagebox.showinfo("저장 완료", "국토부 실거래가 API 서비스키가 저장되었습니다. 다음 실행 시에도 자동으로 불러옵니다.")
        except Exception as e:
            messagebox.showerror("저장 오류", str(e))


    def toggle_api_key(self):
        self.entry_api_key.config(show="" if self.var_show_key.get() else "*")

    def get_db_status(self):
        if os.path.exists(DB_FILE):
            try:
                conn = sqlite3.connect(DB_FILE)
                cur = conn.cursor()
                cur.execute("SELECT COUNT(*) FROM road_address")
                cnt = cur.fetchone()[0]
                conn.close()
                return f"DB 상태: 생성됨 / {cnt:,}건 / {DB_FILE}"
            except Exception:
                return f"DB 상태: 생성됨 / {DB_FILE}"
        return "DB 상태: 미생성"

    def load_txt_file(self):
        txt_path = filedialog.askopenfilename(
            title="광주광역시 건물DB TXT 파일 선택",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")]
        )

        if not txt_path:
            return

        try:
            count = import_gwangju_road_txt_to_db(txt_path)
            self.lbl_db_status.config(text=self.get_db_status())
            messagebox.showinfo(
                "완료",
                f"건물DB 생성이 완료되었습니다.\n등록 건수: {count:,}건"
            )
        except Exception as e:
            messagebox.showerror("DB 생성 오류", str(e))

    def run_address_search(self):
        if not os.path.exists(DB_FILE):
            messagebox.showwarning(
                "확인",
                "먼저 광주 건물DB TXT 파일을 불러와 DB를 생성해야 합니다."
            )
            return

        keyword = self.entry_keyword.get().strip()
        if not keyword:
            messagebox.showwarning("확인", "검색어를 입력하십시오.")
            return

        try:
            rows = search_local_road_address(keyword)
            self.address_rows = rows

            self.clear_address_results()
            self.clear_trade_selection()

            for row in rows:
                row_id = row[0]
                law_cd = row[8] or ""
                lawd_cd = current_district_code(law_cd[:5]) if len(law_cd) >= 5 else ""

                self.tree_addr.insert(
                    "",
                    "end",
                    iid=str(row_id),
                    values=(
                        row_id, row[1], row[2], row[3], row[4], row[5],
                        row[6], row[7], law_cd, lawd_cd, row[10], row[11]
                    )
                )

            self.write_detail(f"주소 검색 완료: {len(rows):,}건 조회")

            if not rows:
                messagebox.showinfo("검색 결과", "검색 결과가 없습니다.")

        except Exception as e:
            messagebox.showerror("주소 검색 오류", str(e))


    def reset_all_results(self):
        """
        화면의 조회 결과 전체를 초기화한다.
        단, 저장된 API 키와 이미 생성된 건물DB 파일은 유지한다.
        """
        self.address_rows = []
        self.entry_keyword.delete(0, tk.END)
        self.combo_months.set("1")
        self.clear_address_results()
        self.clear_trade_selection()
        self.write_detail(
            "[전체 초기화 완료]\\n"
            "주소 검색 결과, 실거래가 조회 결과, 아파트명 선택 목록을 모두 초기화했습니다.\\n"
            "저장된 국토부 API 서비스키와 생성된 건물DB는 유지됩니다."
        )


    def clear_address_results(self):
        for item in self.tree_addr.get_children():
            self.tree_addr.delete(item)
        self.selected_address = None

    def clear_trade_results(self):
        for item in self.tree_trade.get_children():
            self.tree_trade.delete(item)

    def clear_trade_selection(self):
        self.trade_df = pd.DataFrame()
        self.filtered_trade_df = pd.DataFrame()
        self.apt_name_list = []
        self.auto_selected_apt_name = extract_apartment_name_from_building_address(self.selected_address)
        self.last_cache_info = {}
        self.combo_apt_keyword["values"] = ["전체"]
        self.combo_apt_keyword.set("전체")
        self.clear_trade_results()

    def on_select_address(self, event):
        selected = self.tree_addr.selection()
        if not selected:
            return

        row_id = int(selected[0])
        addr = get_address_by_id(row_id)
        if not addr or addr == self.selected_address:
            return
        self.selected_address = addr
        self.clear_trade_selection()

        law_dong_cd = addr.get("law_dong_cd", "")
        lawd_cd = current_district_code(law_dong_cd[:5]) if len(law_dong_cd) >= 5 else ""

        detail = f"""[선택 주소]
도로명주소: {addr.get("road_addr", "")}
법정동: {addr.get("sido", "")} {addr.get("sigungu", "")} {addr.get("law_dong_name", "")}
행정동: {addr.get("adm_dong_name", "")}
법정동코드: {law_dong_cd}
실거래가 조회용 LAWD_CD: {lawd_cd}
도로명/건물번호: {addr.get("road_name", "")} {addr.get("building_main_no", "")}-{addr.get("building_sub_no", "")}

[안내]
실거래가 API는 LAWD_CD 기준으로 시군구 전체 자료를 조회한 뒤, 선택한 도로명 및 건물번호로 필터링합니다.
도로명 정보가 없는 거래는 법정동과 단지명이 모두 일치할 때 표시합니다.
"""
        self.write_detail(detail)

    def run_trade_search(self):
        if self.api_refresh_in_progress():
            return

        if self.selected_address is None:
            messagebox.showwarning(
                "확인",
                "먼저 도로명주소 검색 결과 중 1건을 선택하십시오."
            )
            return

        service_key = self.entry_api_key.get().strip()
        if not service_key:
            if self.manage_api:
                self.manage_api()
            else:
                messagebox.showwarning("확인", "국토교통부 실거래가 API 서비스키를 입력하십시오.")
            return

        # 서비스키는 한 번 입력하면 계속 사용할 수 있도록 자동 저장한다.
        try:
            save_service_key(service_key)
            self.saved_config = load_saved_config()
        except Exception:
            pass

        law_dong_cd = self.selected_address.get("law_dong_cd", "")
        if len(law_dong_cd) < 5:
            messagebox.showwarning(
                "확인",
                "선택 주소의 법정동코드가 올바르지 않습니다."
            )
            return

        lawd_cd = current_district_code(law_dong_cd[:5])
        if lawd_cd not in GWANGJU_DISTRICT_CODES:
            self.clear_trade_selection()
            self.write_detail("광주광역시 5개 구의 주소를 선택하세요.")
            return
        months = int(self.combo_months.get())
        apt_keyword = self.combo_apt_keyword.get().strip()
        if apt_keyword == "전체":
            apt_keyword = ""

        self.filtered_trade_df = pd.DataFrame()
        self.trade_df = pd.DataFrame()
        self.clear_trade_results()
        self.record_api_history(f"{lawd_cd} | 실거래가 검색 · 최근 {months}개월")
        self.write_detail("선택 주소의 실거래가를 조회하고 있습니다.")
        self.root.update_idletasks()

        try:
            df, cache_info = fetch_recent_trades_with_cache(
                service_key, lawd_cd, months, report=self.record_api_history
            )
            self.last_cache_info = cache_info
            self.trade_df = filter_trade_by_selected_address(df, self.selected_address)
            self.update_apt_name_combo(self.trade_df)
            current_names = self.combo_apt_keyword["values"]
            if apt_keyword and apt_keyword in current_names:
                self.combo_apt_keyword.set(apt_keyword)
            self.on_select_apt_name()
            status = f"검색 결과 {len(self.filtered_trade_df):,}건"
            failure = cache_info["failed_month"]
            if failure:
                status += f" · {failure}부터 API 조회 중단, 저장된 자료 표시"
            self.write_detail(
                f"{status}\n로컬 캐시 {len(cache_info['cached_months'])}개월 · "
                f"API 신규 수신 성공 {len(cache_info['api_called_months'])}개월 · 자세한 내용은 API 처리 내역"
            )
        except Exception as exc:
            self.record_api_history(f"{lawd_cd} | 실거래가 검색 실패 · {exc}")
            self.write_detail("실거래가 검색에 실패했습니다. API 처리 내역을 확인하세요.")
        finally:
            self.refresh_api_usage_label()

    def update_apt_name_combo(self, df: pd.DataFrame):
        """
        조회된 실거래가 원자료에서 아파트명 목록을 생성한다.
        추가 API 호출 없이 현재 조회 데이터만 사용하므로 API 호출을 최소화한다.
        """
        if df is None or df.empty or "아파트명" not in df.columns:
            self.apt_name_list = []
            fallback = ["전체"]
            if self.auto_selected_apt_name:
                fallback.append(self.auto_selected_apt_name)
            self.combo_apt_keyword["values"] = fallback
            self.combo_apt_keyword.set(self.auto_selected_apt_name if self.auto_selected_apt_name else "전체")
            return

        names = []
        for name in df["아파트명"].dropna().astype(str).tolist():
            name = name.strip()
            if name and name not in names:
                names.append(name)

        names = sorted(names)
        self.apt_name_list = names

        combo_values = ["전체"] + names

        # 건물DB에 건물명이 있으나 실거래가 API의 aptNm과 완전히 일치하지 않을 수 있어,
        # 건물DB 건물명도 선택 후보로 유지한다.
        if self.auto_selected_apt_name and self.auto_selected_apt_name not in combo_values:
            combo_values.append(self.auto_selected_apt_name)

        self.combo_apt_keyword["values"] = combo_values

        auto_name = self.find_best_apartment_name(names)

        if auto_name:
            self.combo_apt_keyword.set(auto_name)
        else:
            current = self.combo_apt_keyword.get().strip()
            if current not in combo_values:
                self.combo_apt_keyword.set("전체")



    def find_best_apartment_name(self, names: list[str]) -> str:
        """
        건물DB의 건물명과 실거래가 API의 아파트명 목록을 비교하여 가장 적합한 단지명을 찾는다.
        일치하지 않으면 빈 문자열을 반환한다.
        """
        building_name = normalize_apartment_name(self.auto_selected_apt_name)
        return next((name for name in names if normalize_apartment_name(name) == building_name), "")

    def auto_select_apartment_name(self):
        """
        현재 조회된 실거래가 목록에서 건물DB 건물명과 가장 가까운 아파트명을 자동 선택한다.
        조회 자료가 없으면 API 호출 없이 안내만 한다.
        """
        if self.trade_df is None or self.trade_df.empty:
            messagebox.showwarning(
                "확인",
                "먼저 실거래가 조회를 실행해야 자동 단지검색을 할 수 있습니다."
            )
            return

        names = self.apt_name_list
        if not names:
            self.update_apt_name_combo(self.trade_df)
            names = self.apt_name_list

        best_name = self.find_best_apartment_name(names)

        if not best_name:
            messagebox.showinfo(
                "자동 단지검색",
                "건물DB 건물명과 일치하는 아파트명을 찾지 못했습니다.\\n"
                "선택 주소의 조회 결과에서 아파트명을 직접 선택하세요."
            )
            return

        self.combo_apt_keyword.set(best_name)
        self.on_select_apt_name()
        messagebox.showinfo("자동 단지검색", f"자동 선택된 아파트명: {best_name}")


    def build_apt_name_filter(self):
        """
        사용자가 수동으로 아파트명 목록 생성을 누를 때 사용한다.
        이미 조회된 실거래가 원자료를 기준으로 목록을 생성하며 API를 재호출하지 않는다.
        """
        if self.trade_df is None or self.trade_df.empty:
            messagebox.showwarning(
                "확인",
                "먼저 실거래가 조회를 실행해야 아파트명 목록을 생성할 수 있습니다."
            )
            return

        self.update_apt_name_combo(self.trade_df)
        messagebox.showinfo(
            "완료",
            f"아파트명 목록이 생성되었습니다.\\n생성 건수: {len(self.apt_name_list):,}개"
        )

    def on_select_apt_name(self, event=None):
        """
        콤보박스에서 아파트명을 선택하면 기존 조회자료를 다시 필터링한다.
        API를 다시 호출하지 않는다.
        """
        if self.trade_df is None or self.trade_df.empty:
            return

        if self.selected_address is None:
            return

        apt_keyword = self.combo_apt_keyword.get().strip()
        if apt_keyword == "전체":
            apt_keyword = ""

        filtered = self.trade_df
        if apt_keyword:
            names = filtered["아파트명"].fillna("").map(normalize_apartment_name)
            filtered = filtered.loc[names.eq(normalize_apartment_name(apt_keyword))]

        self.filtered_trade_df = filtered.reset_index(drop=True)
        self.display_trade_results(self.filtered_trade_df)
        self.write_detail(f"선택 주소 검색 결과 {len(self.filtered_trade_df):,}건")

    def display_trade_results(self, df: pd.DataFrame):
        self.clear_trade_results()

        if df.empty:
            return

        display_cols = [
            "거래일", "아파트명", "법정동", "도로명", "도로명본번", "도로명부번",
            "전용면적", "거래금액", "층", "건축년도", "거래유형", "중개사소재지", "해제여부"
        ]

        for idx, row in df.iterrows():
            values = []
            for col in display_cols:
                value = row.get(col, "")
                values.append("" if pd.isna(value) or value == "nan" else value)
            self.tree_trade.insert("", "end", iid=str(idx), values=values)

    def open_complex_info_row(self, event):
        row = self.tree_trade.identify_row(event.y)
        if row:
            self.tree_trade.selection_set(row)
            self.show_complex_info()

    def show_complex_info(self, event=None):
        selection = self.tree_trade.selection()
        if not selection or not self.selected_address or self.filtered_trade_df.empty:
            messagebox.showinfo("단지 기본정보", "실거래 결과에서 아파트를 먼저 선택하세요.")
            return
        row = self.filtered_trade_df.loc[int(selection[0])]
        address = self.selected_address.copy()
        if self.open_detail:
            self.open_detail(row.to_dict(), address=address)
        else:
            self.request_complex_master(row, address)

    def request_complex_master(self, row, address, *, refresh=False):
        if self.complex_info_button.instate(["disabled"]):
            return
        name = row["아파트명"]
        list_key, basic_key = get_apartment_service_keys(self.entry_api_key.get().strip())
        self.complex_info_button.state(["disabled"])
        self.write_detail(f"{name}의 단지 마스터를 확인하고 있습니다.")
        outcome = SimpleQueue()

        def fetch():
            try:
                detail = read_complex_master(row, address, list_key, basic_key, refresh=refresh)
                outcome.put((True, detail))
            except (ComplexInfoError, sqlite3.Error, OSError) as exc:
                outcome.put((False, str(exc)))
            except Exception:
                outcome.put((False, "단지 마스터를 처리하는 중 오류가 발생했습니다."))

        Thread(target=fetch, daemon=True).start()
        self.root.after(100, self.finish_complex_info, outcome, row, address)

    def finish_complex_info(self, outcome, row, address):
        try:
            success, result = outcome.get_nowait()
        except Empty:
            self.root.after(100, self.finish_complex_info, outcome, row, address)
            return

        self.complex_info_button.state(["!disabled"])
        name = row["아파트명"]
        if not success:
            self.record_api_history(f"{name} | {result}")
            self.write_detail(f"{name} · {result}")
            messagebox.showwarning("단지 기본정보", result)
            return

        profile = result.profile
        status = "저장된 단지 기본정보" if result.cached else "API 조회 후 마스터 저장" if profile else "실거래 기반 면적만 확인"
        self.write_detail(f"{name} · {status}")
        self.record_api_history(f"{name} | {status}")
        if result.error or (profile and profile.parking_error):
            self.record_api_history(f"{name} | {result.error or profile.parking_error}")

        window = tk.Toplevel(self.root)
        window.title("단지 기본정보")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=profile.name if profile else name, font=("맑은 고딕", 15, "bold")).pack(anchor="w")
        location = profile.address if profile else address.get("road_addr", "")
        ttk.Label(frame, text=location, wraplength=440).pack(anchor="w", pady=(3, 10))
        if profile:
            fields = (
                ("세대수", profile.households or None, "세대"),
                ("동수", profile.buildings, "동"),
                ("사용승인일", profile.approval_date, ""),
                ("난방방식", profile.heating, ""),
                ("주차대수", profile.parking, "대"),
            )
            for label, value, unit in fields:
                text = f"{value:,}{unit}" if isinstance(value, int) else value or "정보 없음"
                ttk.Label(frame, text=f"{label}   {text}").pack(anchor="w", pady=2)
            ttk.Label(frame, text=f"국토교통부 공동주택 정보 · {profile.code} · 저장 {result.saved_at}").pack(
                anchor="w", pady=(8, 3)
            )
        warning = result.error or (profile.parking_error if profile else "")
        if warning:
            ttk.Label(frame, text=warning, wraplength=440).pack(anchor="w", pady=(3, 7))
        ttk.Label(frame, text="실거래에서 확인된 전용면적", font=("맑은 고딕", 10, "bold")).pack(anchor="w", pady=(6, 3))
        areas = " · ".join(f"{area}㎡" for area in result.areas) if result.areas else "확인된 면적이 없습니다."
        ttk.Label(frame, text=areas, wraplength=440).pack(anchor="w")
        ttk.Label(frame, text="출처 · 2025년 이후 로컬 거래 캐시").pack(anchor="w", pady=(4, 0))

        def refresh():
            window.destroy()
            self.request_complex_master(row, address, refresh=True)

        ttk.Button(frame, text="기본정보 다시 받기", command=refresh).pack(anchor="e", pady=(12, 0))

    def save_trade_excel(self):
        if self.filtered_trade_df is None or self.filtered_trade_df.empty:
            messagebox.showwarning("확인", "저장할 실거래가 조회 결과가 없습니다.")
            return

        default_name = f"광주_국토부_아파트실거래가_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"

        file_path = filedialog.asksaveasfilename(
            title="실거래가 조회 결과 저장",
            defaultextension=".xlsx",
            initialfile=default_name,
            filetypes=[("Excel files", "*.xlsx")]
        )

        if not file_path:
            return

        try:
            export_df = self.filtered_trade_df.drop(columns=["원자료"], errors="ignore")
            export_df.to_excel(file_path, index=False)
            messagebox.showinfo("저장 완료", f"엑셀 저장이 완료되었습니다.\n{file_path}")
        except Exception as e:
            messagebox.showerror("저장 오류", str(e))

    def write_detail(self, text: str):
        self.txt_detail.delete("1.0", tk.END)
        self.txt_detail.insert(tk.END, text)


def resolve_dashboard_address(record, district):
    if not Path(DB_FILE).is_file():
        return None
    road = complex_value(record.get("도로명"))
    number = complex_value(record.get("도로명본번"))
    sub = normalize_number(record.get("도로명부번")) or "0"
    name = normalize_apartment_name(record.get("아파트명"))
    dong = complex_value(record.get("법정동"))
    parcel = complex_value(record.get("지번"))
    if road and number:
        with closing(sqlite3.connect(DB_FILE)) as conn:
            conn.row_factory = sqlite3.Row
            addresses = [dict(row) for row in conn.execute(
                "SELECT * FROM road_address WHERE road_name = ? "
                "AND CAST(building_main_no AS INTEGER) = CAST(? AS INTEGER) "
                "AND CAST(building_sub_no AS INTEGER) = CAST(? AS INTEGER) "
                "AND (? = '' OR law_dong_name = ?)",
                (road, normalize_number(number), sub, dong, dong),
            )]
    elif name and parcel:
        # Apartment names containing a block number must bypass the road-number parser.
        with closing(sqlite3.connect(DB_FILE)) as conn:
            conn.row_factory = sqlite3.Row
            addresses = [dict(row) for row in conn.execute(
                "SELECT * FROM road_address WHERE instr(lower(search_text), ?) > 0 "
                "AND (? = '' OR law_dong_name = ?)",
                (name, dong, dong),
            )]
    else:
        return None
    candidates = {}
    for item in addresses:
        if not item or current_district_code(item["law_dong_cd"][:5]) != district:
            continue
        if dong and item.get("law_dong_name") != dong:
            continue
        if road and number:
            if (item["road_name"], normalize_number(item["building_main_no"]), normalize_number(item["building_sub_no"]) or "0") != (
                road, normalize_number(number), sub,
            ):
                continue
        else:
            if not parcel or normalize_apartment_name(extract_apartment_name_from_building_address(item)) != name:
                continue
            raw = (item.get("raw_line") or "").split("|")
            if len(raw) < 8:
                continue
            expected = normalize_number(raw[6])
            lot_sub = normalize_number(raw[7])
            if lot_sub and lot_sub != "0":
                expected += "-" + lot_sub
            if expected != parcel:
                continue
        key = (item["road_name"], normalize_number(item["building_main_no"]),
               normalize_number(item["building_sub_no"]) or "0")
        candidates[key] = item
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def resolve_entered_complex_address(record, district, query):
    query = query.split("(", 1)[0].strip()
    match = re.search(r"(?:^|\s)(\S+(?:로|길))\s*(\d+)(?:\s*-\s*(\d+))?$", query)
    if not match:
        raise ComplexInfoError("도로명과 건물번호를 입력하세요. 예: 금봉로 106")
    districts = set(query[:match.start()].split()) & set(GWANGJU_DISTRICTS.values())
    if districts and districts != {GWANGJU_DISTRICTS[district]}:
        raise ComplexInfoError("입력 주소의 자치구가 선택한 단지와 다릅니다.")
    road, number, sub = match.groups()
    entered = (road, normalize_number(number), normalize_number(sub) or "0")
    saved_road = (
        complex_value(record.get("도로명")), normalize_number(record.get("도로명본번")),
        normalize_number(record.get("도로명부번")) or "0",
    )
    address = resolve_dashboard_address(
        {**record, "도로명": road, "도로명본번": number, "도로명부번": sub or "0"}, district,
    )
    if address:
        raw = (address.get("raw_line") or "").split("|")
        lot = normalize_number(raw[6]) if len(raw) >= 8 else ""
        lot_sub = normalize_number(raw[7]) if len(raw) >= 8 else ""
        if lot_sub not in ("", "0"):
            lot += f"-{lot_sub}"
        same_lot = bool(lot and lot == complex_value(record.get("지번")))
        building_name = normalize_apartment_name(extract_apartment_name_from_building_address(address))
        same_name = building_name == normalize_apartment_name(record.get("아파트명"))
        if entered == saved_road or (same_lot and (same_name or not building_name)):
            return address
    if entered == saved_road and record.get("법정동"):
        return {
            "law_dong_cd": district, "law_dong_name": record["법정동"], "building_name": record["아파트명"],
            "road_name": road, "building_main_no": entered[1], "building_sub_no": entered[2],
            "road_addr": query,
        }
    raise ComplexInfoError("입력 주소가 선택한 단지의 거래 주소 또는 법정동·지번과 일치하지 않습니다.")


def find_catalog_addresses(keyword, catalog):
    if not keyword or not Path(DB_FILE).is_file():
        return {}
    by_location = {}
    for card in catalog:
        district, dong, name, parcel = card.key
        by_location.setdefault((district, dong, normalize_apartment_name(name), parcel), []).append(card.key)

    matches = {}
    seen = set()
    for row in search_local_road_address(keyword, limit=160):
        location = tuple(row[3:8])
        if location in seen:
            continue
        seen.add(location)
        address = get_address_by_id(row[0])
        if not address:
            continue
        raw = (address.get("raw_line") or "").split("|")
        if len(raw) < 8:
            continue
        lot = normalize_number(raw[6])
        sublot = normalize_number(raw[7])
        if sublot and sublot != "0":
            lot += "-" + sublot
        identity = (
            address.get("sigungu"), address.get("law_dong_name"),
            normalize_apartment_name(extract_apartment_name_from_building_address(address)), lot,
        )
        for key in by_location.get(identity, ()):
            matches[key] = f"{key[0]} {address['road_name']} {address['building_main_no']}"
            sub = normalize_number(address.get("building_sub_no"))
            if sub and sub != "0":
                matches[key] += "-" + sub
    return matches


class DashboardApplication:
    def __init__(self, root, *, auto_refresh=True):
        self.root = root
        self.search_window = tk.Toplevel(root)
        self.search_window.withdraw()
        self.search_window.protocol("WM_DELETE_WINDOW", self.search_window.withdraw)
        self.search = GwangjuTradeSearchApp(
            self.search_window, manage_api=self.show_api, open_detail=self.show_detail,
            on_api_state=self.on_api_state, auto_refresh=False,
        )
        self.search_window.title("주소·실거래 검색")
        self.api_status = "저장된 거래를 표시합니다."
        self.api_refresh_control = None
        self.catalog_window = None
        self.home = TradeDashboard(
            root, GWANGJU_DISTRICTS.values(), load_dashboard_data, main=True,
            actions=(("아파트 개별검색", self.show_search), ("API 관리", self.show_api)), on_open_trade=self.show_detail,
        )
        if not self.search.entry_api_key.get().strip():
            self.api_status = "API 관리에서 실거래가 키를 저장하면 실행 시 갱신됩니다."
        self.home.api_status.configure(text=self.api_status)
        if auto_refresh and self.search.entry_api_key.get().strip():
            root.after(150, self.search.start_api_refresh)

    def show_search(self):
        if self.catalog_window is not None and self.catalog_window.window.winfo_exists():
            self.catalog_window.window.lift()
            self.catalog_window.keyword.focus_set()
            return
        self.catalog_window = ApartmentSearch(
            self.root, self.home.rows, GWANGJU_DISTRICTS.values(),
            lambda query: find_catalog_addresses(query, self.catalog_window.catalog),
            lambda record: self.show_detail(record, all_months=True), self.show_legacy_search,
        )

    def show_legacy_search(self):
        self.search_window.deiconify()
        self.search_window.lift()
        self.search.entry_keyword.focus_set()

    def on_api_state(self, state, text):
        self.api_status = text
        self.home.api_status.configure(text=text)
        if self.api_refresh_control is not None and self.api_refresh_control.winfo_exists():
            self.api_refresh_control.state(["disabled" if state == "running" else "!disabled"])
            self.api_status_label.configure(text=text)
        if state != "running":
            self.home.reload()
            if self.catalog_window is not None and self.catalog_window.window.winfo_exists():
                self.catalog_window.update_catalog(self.home.rows)

    def show_api(self):
        app = self.search
        if app.api_log_window is not None and app.api_log_window.winfo_exists():
            app.api_log_window.lift()
            return
        window = tk.Toplevel(self.root)
        app.api_log_window = window
        window.title("API 관리")
        window.transient(self.root)
        window.geometry("790x480")
        panel = ttk.Frame(window, padding=14)
        panel.pack(fill="both", expand=True)
        settings = load_saved_config()
        entries = {}
        form = ttk.Frame(panel)
        form.pack(fill="x", pady=(0, 8))
        form.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate((
            ("molit_service_key", "실거래가 API 키"),
            ("apartment_list_service_key", "공동주택 목록 API 키"),
            ("apartment_basic_service_key", "공동주택 기본·상세 API 키"),
        )):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=3)
            entry = ttk.Entry(form, show="*")
            entry.insert(0, settings.get(key) or "")
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            entries[key] = entry

        def save():
            if app.cache_refresh_running:
                self.api_status_label.configure(text="현재 API 갱신이 끝난 뒤 키를 저장하세요.")
                return
            config = load_saved_config()
            config.update({key: entry.get().strip() for key, entry in entries.items()})
            try:
                save_config(config)
            except OSError:
                self.api_status_label.configure(text="API 키를 로컬 파일에 저장하지 못했습니다.")
                return
            app.entry_api_key.delete(0, tk.END)
            app.entry_api_key.insert(0, config["molit_service_key"])
            self.api_status_label.configure(text="API 키 저장 완료")
            self.home.api_status.configure(text="API 키 저장 완료")

        controls = ttk.Frame(panel)
        controls.pack(fill="x", pady=(0, 9))
        ttk.Button(controls, text="키 저장", command=save).pack(side="left", padx=(0, 7))
        self.api_refresh_control = ttk.Button(controls, text="자료 갱신", style="Accent.TButton", command=app.start_api_refresh)
        self.api_refresh_control.pack(side="left")
        ttk.Button(controls, text="2025년 누락 자료 받기",
                   command=lambda: app.start_api_refresh(history=True)).pack(side="left", padx=8)
        if app.cache_refresh_running:
            self.api_refresh_control.state(["disabled"])
        self.api_status_label = ttk.Label(panel, text=self.api_status, wraplength=720)
        self.api_status_label.pack(anchor="w", pady=(0, 6))
        ttk.Label(panel, text="API 처리 내역").pack(anchor="w", pady=(0, 3))
        logs = ttk.Frame(panel)
        logs.pack(fill="both", expand=True)
        app.api_log_text = tk.Text(logs, wrap="word", height=9, font=("맑은 고딕", 10))
        scroll = ttk.Scrollbar(logs, orient="vertical", command=app.api_log_text.yview)
        app.api_log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        app.api_log_text.pack(side="left", fill="both", expand=True)
        app.render_api_history()

    def show_detail(self, record, dashboard=None, *, address=None, all_months=False):
        source = dashboard or self.home
        record = record.copy()
        if address:
            code = require_gwangju_district(address["law_dong_cd"][:5])
            record["자치구"] = GWANGJU_DISTRICTS[code]
        else:
            code = next(code for code, name in GWANGJU_DISTRICTS.items() if name == record.get("자치구"))
        key = tuple(complex_value(record.get(field)) for field in COMPLEX_FIELDS)
        if not key[2]:
            return
        detail = TradeDashboard(
            self.root, GWANGJU_DISTRICTS.values(), lambda: (self.home.rows, self.home.coverage),
            apartment=key, area=area_key(record.get("전용면적")) or ALL_AREAS,
            period=(source.start["values"][0], source.end["values"][-1])
            if all_months else (source.start.get(), source.end.get()),
        )
        detail.window.lift()
        detail.master_retry.configure(command=lambda: self.load_detail_master(detail, record, address, code, refresh=True))
        detail.master_road_search.configure(command=lambda: self.search_detail_road(detail, record, code))
        self.load_detail_master(detail, record, address, code)
        return detail

    def search_detail_road(self, detail, record, code):
        current = detail.master_address.cget("text")
        value = simpledialog.askstring(
            "도로명주소로 기본정보 조회", "도로명과 건물번호를 입력하세요. 예: 금봉로 106",
            initialvalue=current if current != "도로명주소 미확인" else "", parent=detail.window,
        )
        if value:
            self.load_detail_master(detail, record, None, code, refresh=True, road_query=value)

    def load_detail_master(self, detail, record, address, code, *, refresh=False, road_query=None):
        if not detail.window.winfo_exists():
            return
        reference = trade_complex_reference(detail.apartment)
        if reference:
            detail.show_master(MasterResult(reference, (), True), reference=True)
            return
        detail.master_retry.state(["disabled"])
        detail.master_road_search.state(["disabled"])
        detail.master_label.configure(text="단지 기본정보를 확인하고 있습니다…")
        keys = get_apartment_service_keys(self.search.entry_api_key.get().strip())
        outcome = SimpleQueue()

        def load():
            road_address = ""
            try:
                identity = trade_master_key(record, code)
                if identity and not refresh:
                    saved = ApartmentMaster().cached(identity)
                    if saved:
                        outcome.put((saved, "", ""))
                        return
                if road_query is not None:
                    verified = resolve_entered_complex_address(record, code, road_query)
                else:
                    verified = (resolve_dashboard_address(record, code) if refresh or not address else None) or address
                if verified:
                    if road_query is None and normalize_number(verified.get("building_sub_no")) not in ("", "0"):
                        # A trade can cite a building subnumber instead of the complex entrance.
                        # Use a primary address only if the address DB links it to this exact name and lot.
                        primary = resolve_dashboard_address({**record, "도로명": "", "도로명본번": ""}, code)
                        if primary and all(
                            primary.get(field) == verified.get(field) for field in ("road_name", "building_main_no")
                        ):
                            verified = primary
                    road_address = verified.get("road_addr", "")
                else:
                    # Directory lookup can verify the official lot even if the local road DB has no match.
                    dong = complex_value(record.get("법정동"))
                    parcel = complex_value(record.get("지번"))
                    road = complex_value(record.get("도로명"))
                    number = normalize_number(record.get("도로명본번"))
                    if not (dong and re.fullmatch(r"\d+(?:-\d+)?", parcel)) and not (road and number):
                        raise ComplexInfoError("단지와 대조할 도로명주소 또는 법정동·지번이 거래 자료에 없습니다.")
                    verified = {
                        "law_dong_cd": code, "law_dong_name": dong,
                        "building_name": record["아파트명"],
                        "road_name": road if road and number else "",
                        "building_main_no": number if road else "",
                        "building_sub_no": normalize_number(record.get("도로명부번")) or "0",
                    }
                result = read_complex_master(record, verified, *keys, refresh=refresh, road_only=road_query is not None)
                outcome.put((result, "", road_address))
            except (ComplexInfoError, sqlite3.Error, OSError) as exc:
                outcome.put((None, str(exc), road_address))
            except Exception:
                outcome.put((None, "단지 기본정보를 확인하는 중 오류가 발생했습니다.", ""))

        def display():
            if not detail.window.winfo_exists():
                return
            try:
                master, error, road = outcome.get_nowait()
            except Empty:
                self.root.after(100, display)
                return
            detail.show_master(master, error, road or (address or {}).get("road_addr", ""))
            status = error or (master.error if master else "")
            if status:
                self.search.record_api_history(f"{record['아파트명']} | {status}")
            elif master and master.profile:
                source = "로컬 마스터" if master.cached else "공동주택 API"
                self.search.record_api_history(f"{record['아파트명']} | 기본정보 확인 · {source}")

        Thread(target=load, daemon=True).start()
        self.root.after(100, display)


def fetch_molit_month(service_key: str, lawd_cd: str, month: str, report=None):
    rows, _, _, pagination, count = request_molit_trade_page(
        service_key, lawd_cd, month, num_rows=1000, report=report,
    )
    total = pagination.get("totalCount")
    page_size = pagination.get("numOfRows")
    if total is None or pagination.get("pageNo", 1) != 1:
        raise RuntimeError("API 응답에서 월 전체 건수 또는 첫 페이지를 확인할 수 없습니다.")
    if total > count:
        if not page_size or count != page_size:
            raise RuntimeError(f"첫 페이지가 불완전합니다 (월 전체 {total:,}건, 수신 {count:,}건).")
        last_page = (total + page_size - 1) // page_size
        for number in range(2, last_page + 1):
            batch, _, _, meta, received = request_molit_trade_page(
                service_key, lawd_cd, month, page_no=number, num_rows=page_size, report=report,
            )
            expected = min(page_size, total - count)
            if meta.get("pageNo") != number or meta.get("totalCount") != total or received != expected:
                raise RuntimeError(f"{number}페이지의 거래 건수가 월 전체 건수와 일치하지 않습니다.")
            rows.extend(batch)
            count += received
    if count != total or len(rows) != total:
        raise RuntimeError(f"월 전체 {total:,}건 중 요청 지역의 유효 거래 {len(rows):,}건만 확인되었습니다.")
    return rows

def fetch_gwangju_district_day(service_key: str, lawd_cd: str, contract_date: date, report=None):
    lawd_cd = require_gwangju_district(lawd_cd)
    rows = fetch_molit_month(service_key, lawd_cd, contract_date.strftime("%Y%m"), report=report)
    year, calendar_month, day = str(contract_date.year), f"{contract_date.month:02d}", f"{contract_date.day:02d}"
    matched = [
        row for row in rows
        if row.get("dealYear") == year
        and row.get("dealMonth", "").zfill(2) == calendar_month
        and row.get("dealDay", "").zfill(2) == day
    ]
    if report:
        report(f"{GWANGJU_DISTRICTS[lawd_cd]}({lawd_cd}) · 월 자료 {len(rows):,}건 · {contract_date} 계약 {len(matched):,}건")
    return matched


def run_api_day(contract_date: date, output_path: Path) -> int:
    service_key = load_saved_config().get("molit_service_key", "").strip()
    if not service_key:
        print("광주 실거래 앱에서 일반자료 API 서비스키를 먼저 저장하세요.")
        return 1

    records = []
    failures = []
    for district, name in GWANGJU_DISTRICTS.items():
        try:
            rows = fetch_gwangju_district_day(service_key, district, contract_date, report=print)
        except (ValueError, RuntimeError) as exc:
            failures.append(name)
            print(f"{name}({district}) · 조회 실패: {exc}")
            continue
        for row in rows:
            records.append({"계약일": contract_date.isoformat(), "자치구": name, "지역코드": district, **row})

    if failures:
        print(f"광주 5개 구 전체 조회 미완료 · 실패: {', '.join(failures)} (결과 파일 미생성)")
        return 1
    if not records:
        print(f"{contract_date} 광주 5개 구 조회 완료 · API 실수신 거래 0건 (결과 파일 미생성)")
        return 2

    try:
        with output_path.open("x", encoding="utf-8-sig", newline="") as file:
            pd.DataFrame.from_records(records).to_csv(file, index=False)
    except OSError as exc:
        print(f"실수신 {len(records):,}건 · 결과 파일 저장 실패: {exc}")
        return 1
    print(f"{contract_date} 광주 5개 구 실수신 {len(records):,}건 · {output_path.resolve()}")
    return 0


def run_api_sample(lawd_cd: str, deal_ymd: str) -> int:
    service_key = load_saved_config().get("molit_service_key", "").strip()
    if not service_key:
        print("광주 실거래 앱에서 일반자료 API 서비스키를 먼저 저장하세요.")
        return 1

    if not re.fullmatch(r"[0-9]{4}(0[1-9]|1[0-2])", deal_ymd):
        print("계약년월은 YYYYMM 형식으로 입력하세요.")
        return 1
    try:
        rows, _, _ = request_molit_apt_trade(service_key, lawd_cd, deal_ymd, num_rows=1, report=print)
    except (ValueError, RuntimeError) as exc:
        print(f"실수신 확인 실패: {exc}")
        return 1

    if not rows:
        print("실수신 확인 미완료: API에서 거래 항목을 반환하지 않았습니다.")
        return 2
    row = rows[0]
    if not all(row.get(field) for field in ("aptNm", "dealYear", "dealMonth", "dealDay", "dealAmount")):
        print("실수신 확인 미완료: 응답에 아파트명, 거래일 또는 거래금액이 빠져 있습니다.")
        return 2
    date = f"{row['dealYear']}-{row['dealMonth'].zfill(2)}-{row['dealDay'].zfill(2)}"
    print(f"실수신 확인: {row['aptNm']} · {date} · {row['dealAmount']}만원")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--api-sample", nargs=2, metavar=("LAWD_CD", "YYYYMM"))
    mode.add_argument("--api-day", type=date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--output", type=Path, metavar="CSV")
    args = parser.parse_args()
    if args.output and not args.api_day:
        parser.error("--output은 --api-day와 함께 사용하세요.")
    if args.api_sample:
        raise SystemExit(run_api_sample(*args.api_sample))
    if args.api_day:
        output = args.output or Path(f"광주_아파트매매_{args.api_day:%Y%m%d}_API.csv")
        raise SystemExit(run_api_day(args.api_day, output))
    root = tk.Tk()
    root.withdraw()
    app = DashboardApplication(root)
    root.deiconify()
    root.mainloop()
