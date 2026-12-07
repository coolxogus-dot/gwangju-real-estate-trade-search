"""Match a trade to an official K-apt complex and retrieve its public facts."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
import unicodedata
from urllib.parse import unquote

import requests


LIST_URL = "https://apis.data.go.kr/1613000/AptListService4/getSigunguAptList4"
DONG_LIST_URL = "https://apis.data.go.kr/1613000/AptListService4/getLegaldongAptList4"
BASIS_URL = "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusBassInfoV5"
DETAIL_URL = "https://apis.data.go.kr/1613000/AptBasisInfoServiceV5/getAphusDtlInfoV5"


class ComplexInfoError(RuntimeError):
    pass


@dataclass(frozen=True)
class ComplexInfo:
    code: str
    name: str
    address: str
    households: int | None
    buildings: int | None
    approval_date: str
    heating: str
    parking: int | None
    parking_error: str = ""
    match_basis: str = ""
    match_address: str = ""


def _get_body(url, service, key, params, key_param="serviceKey"):
    try:
        for _ in range(2):
            response = requests.get(
                url, params={key_param: unquote(key.strip()), **params},
                timeout=15, allow_redirects=False,
            )
            if response.status_code not in (500, 502, 503, 504):
                break
    except requests.RequestException as exc:
        raise ComplexInfoError(f"{service} 접속 실패 ({type(exc).__name__}).") from exc
    if response.status_code != 200:
        hint = " 공공데이터포털에서 해당 서비스의 활용 승인을 확인하세요." if response.status_code in (401, 403) else ""
        raise ComplexInfoError(f"{service} 요청 실패 (HTTP {response.status_code}).{hint}")
    try:
        payload = response.json()
        envelope = payload.get("response", payload)
        code = str(envelope["header"]["resultCode"])
        if code not in {"00", "000", "0"}:
            safe_code = code if re.fullmatch(r"[0-9]{1,4}", code) else "확인 불가"
            hint = " 활용 승인과 서비스키를 확인하세요." if code in {"20", "30", "31"} else ""
            raise ComplexInfoError(f"{service} 응답 오류 (코드 {safe_code}).{hint}")
        body = envelope["body"]
        if not isinstance(body, dict):
            raise TypeError
        return body
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ComplexInfoError(f"{service} 응답 형식을 확인할 수 없습니다.") from exc


def _district_complexes(key, district):
    yield from _complex_list(key, LIST_URL, {"sigunguCode": district})


def _complex_list(key, url, scope):
    page, page_size, received = 1, 100, 0
    expected_total = None
    while True:
        body = _get_body(url, "공동주택 단지 목록", key, {
            **scope, "pageNo": page, "numOfRows": page_size,
        })
        items = body.get("items") or []
        try:
            total = int(body["totalCount"])
            page_number = int(body["pageNo"])
            response_size = int(body["numOfRows"])
        except (KeyError, ValueError, TypeError) as exc:
            raise ComplexInfoError("공동주택 단지 목록의 페이지 정보를 확인할 수 없습니다.") from exc
        if expected_total is None:
            expected_total = total
        if (
            page_number != page or total != expected_total or total < 0
            or response_size <= 0 or not isinstance(items, list)
            or len(items) != min(response_size, total - received)
            or any(not isinstance(item, dict) for item in items)
        ):
            raise ComplexInfoError("공동주택 단지 목록에서 전체 페이지를 확인할 수 없습니다.")
        yield from items
        received += len(items)
        if received == total:
            return
        page += 1
        page_size = response_size


def _name(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = re.sub(r"[^0-9a-z가-힣]", "", text)
    text = text.replace("에스케이", "sk").replace("에스클래스", "s클래스")
    return text.replace("뷰", "view").replace("센트럴", "central").removesuffix("아파트")


def _number(value):
    text = str(value if value is not None else "").replace(",", "").strip()
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if number.is_finite() and number >= 0 and number == number.to_integral_value():
        return int(number)
    return None


def _address_numbers(text, label):
    # Keep the building number and subnumber separate from the street or dong.
    street = re.escape(str(label or "").strip())
    if not street:
        return None
    match = re.search(
        r"(?<![가-힣A-Za-z0-9])" + street + r"\s*(\d+)(?:\s*-\s*(\d+))?(?![\d-])",
        str(text or ""),
    )
    return (int(match[1]), int(match[2] or 0)) if match else None


def matches_road(actual, road, main, sub):
    number = _number(main)
    return number is not None and _address_numbers(actual, road) == (number, _number(sub) or 0)


def _road_match_address(info, address):
    road_address = str(info.get("doroJuso") or "").strip()
    if road_address and road_address != "-" and address.get("road_name") and _number(address.get("building_main_no")) is not None:
        return road_address
    return ""


def _matches_address(info, address, parcel):
    road_address = _road_match_address(info, address)
    if road_address:
        return matches_road(
            road_address, address.get("road_name"), address.get("building_main_no"),
            address.get("building_sub_no"),
        )
    return _matches_parcel(info, address, parcel)


def _matches_parcel(info, address, parcel):
    m = re.fullmatch(r"(\d+)(?:-(\d+))?", str(parcel or "").strip())
    if m is None:
        return False
    return _address_numbers(info.get("kaptAddr"), address.get("law_dong_name")) == (int(m[1]), int(m[2] or 0))


def _item(url, service, key, code, key_param="serviceKey"):
    body = _get_body(url, service, key, {"kaptCode": code}, key_param=key_param)
    item = body.get("item")
    if not isinstance(item, dict) or item.get("kaptCode") != code:
        raise ComplexInfoError(f"{service} 응답에서 일치하는 단지코드를 확인할 수 없습니다.")
    return item


def find_complex_info(list_service_key, district, name, address, parcel="", *, basic_service_key=None,
                      road_only=False):
    basic_key = basic_service_key if basic_service_key is not None else list_service_key
    expected = _name(name)
    local_code = str(address.get("law_dong_cd") or "")
    directory_rows = []
    if re.fullmatch(r"\d{10}", local_code):
        try:
            directory_rows = list(_complex_list(
                list_service_key, DONG_LIST_URL, {"bjdCode": district + local_code[5:]},
            ))
        except ComplexInfoError:
            pass  # The district list also supports accounts without the legal-dong operation.
    if not directory_rows:
        directory_rows = _district_complexes(list_service_key, district)
    directory = {row["kaptCode"]: row for row in directory_rows if row.get("kaptCode")}
    candidates = {code for code, row in directory.items() if expected and _name(row.get("kaptName")) == expected}
    dong = str(address.get("law_dong_name") or "").strip()
    if road_only:
        candidates = {
            code for code, row in directory.items()
            if dong and dong in (str(row.get("as3") or "").strip(), str(row.get("as4") or "").strip())
        }
    verified = []
    inspected = {}
    for code in sorted(candidates):
        info = _item(BASIS_URL, "공동주택 기본정보", basic_key, code)
        inspected[code] = info
        exact_name = _name(info.get("kaptName")) == expected
        if ((road_only and _road_match_address(info, address)) or (not road_only and exact_name)) and (
            _matches_address(info, address, parcel)
        ):
            verified.append(info)
    parcel_match = not verified
    if not road_only and not verified and dong and re.fullmatch(r"\d+(?:-\d+)?", str(parcel or "").strip()):
        # Trade names may be shortened or entirely different from the K-apt name.
        # In that case require a unique official match on the legal dong and full lot number.
        for code, row in directory.items():
            if dong not in (str(row.get("as3") or "").strip(), str(row.get("as4") or "").strip()):
                continue
            info = inspected.get(code) or _item(BASIS_URL, "공동주택 기본정보", basic_key, code)
            if _matches_parcel(info, address, parcel) and _matches_address(info, address, parcel):
                verified.append(info)
    if not verified:
        raise ComplexInfoError("K-apt에서 선택 단지와 일치하는 주소를 확인하지 못했습니다.")
    if len(verified) != 1:
        raise ComplexInfoError("같은 주소로 확인된 K-apt 단지가 여러 개입니다.")

    info = verified[0]
    matched_road = "" if parcel_match else _road_match_address(info, address)
    code = info["kaptCode"]
    parking, parking_error = None, ""
    try:
        detail = _item(DETAIL_URL, "공동주택 상세정보", basic_key, code, key_param="ServiceKey")
    except ComplexInfoError as exc:
        parking_error = str(exc)
    else:
        ground = _number(detail.get("kaptdPcnt"))
        underground = _number(detail.get("kaptdPcntu"))
        if ground is not None and underground is not None:
            parking = ground + underground

    approval = str(info.get("kaptUsedate") or "").strip()
    try:
        approval = datetime.strptime(approval, "%Y%m%d").date().isoformat()
    except ValueError:
        pass
    return ComplexInfo(
        code=code, name=info["kaptName"], address=info.get("doroJuso") or info.get("kaptAddr") or "",
        households=_number(info.get("kaptdaCnt")) or _number(info.get("hoCnt")) or None,
        buildings=_number(info.get("kaptDongCnt")),
        approval_date=approval, heating=str(info.get("codeHeatNm") or ""), parking=parking,
        parking_error=parking_error,
        match_basis="도로명주소" if matched_road else "법정동·지번",
        match_address=matched_road or f"{dong} {parcel}".strip(),
    )
