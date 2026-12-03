# 광주 아파트 실거래가 검색

[GitHub Pages 소개](https://coolxogus-dot.github.io/gwangju-real-estate-trade-search/)

광주광역시 도로명주소를 검색하면 선택한 주소의 법정동코드에서 조회용 지역코드(LAWD_CD)를 추출합니다. 국토교통부 아파트 매매 신고자료를 조회해 단지별로 확인하고 Excel로 저장할 수 있는 Windows 데스크톱 앱입니다.

![합성 데이터로 실행한 거래 조회 화면](docs/screenshots/03-trades.png)

## 설치 및 오프라인 시연

Git, Python 3.10 이상, Tkinter가 설치된 Windows에서 PowerShell을 실행합니다.

```powershell
git clone https://github.com/coolxogus-dot/gwangju-real-estate-trade-search.git
cd gwangju-real-estate-trade-search
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe sample/run_demo.py
```

데모는 임시 폴더에 합성 주소 '시연로 10'과 합성 거래 2건을 준비합니다. 국토교통부 HTTP 응답은 예제 XML로 대체됩니다. 앱 화면에서 주소 및 거래를 다시 조회하고 엑셀 저장을 직접 눌러 볼 수 있습니다. 자동 검증은 마지막 명령에 `--verify`를 추가합니다.

## 실제 데이터 조회

1. 설치 후 `scripts/Run_Real_Price_Search.bat`를 실행합니다.
2. [주소기반산업지원서비스](https://business.juso.go.kr/jst/jstAddressDownload?menu=7)에서 건물정보의 광주광역시 TXT를 받습니다. 앱 오른쪽 상단의 **데이터 · API 설정**을 열고 **TXT 파일 불러오기 및 DB 생성**으로 등록합니다. 다시 등록하면 기존 주소 DB를 교체합니다.
3. 공공데이터포털에서 [아파트 매매 실거래가 일반자료 API](https://www.data.go.kr/data/15126469/openapi.do)를 신청하고 승인된 키를 화면의 **API 서비스키**에 입력합니다. 로컬 설정 구조는 [설정 예시](config/config.example.json)를 참고하세요.
4. 도로명과 건물번호로 검색하고 주소 행을 선택합니다. 최근 조회개월(1~36개월)을 지정한 뒤 **실거래가 조회**를 누릅니다.
5. 아파트명으로 결과를 좁혀 **엑셀 저장**을 누릅니다. 거래금액 단위는 만원이며, 해제 표시가 있는 행은 계약 해제 이력이 있는 자료입니다.

403이 발생하면 API 활용 승인, 인증키 유형, 네트워크의 HTTPS 접속을 확인하세요. 거래의 도로명과 건물번호가 일치할 때 표시합니다. 도로명 정보가 불완전한 경우에는 법정동과 단지명이 모두 일치해야 표시합니다. 엑셀 저장에는 화면에 표시된 검색 결과가 사용됩니다.

## 자동·수동 API 갱신

승인된 서비스키를 **데이터 · API 설정**에서 저장하면, 다음 실행부터 광주 5개 구의 실거래가 캐시를 자동으로 갱신합니다. 지금 갱신하려면 상단의 **API 자료 갱신**을 누릅니다.

2026년 7월 1일 통합 이후의 광주 5개 구 지역코드로 API를 요청합니다. 기존 주소 DB의 옛 코드는 조회할 때 현행 코드로 연결합니다. 옛 코드의 거래가 있는 캐시는 계속 조회할 수 있으며, 옛 코드의 0건 기록은 현행 코드로 재조회합니다. 새로 받은 월 전체 자료는 별도 캐시 테이블에 저장돼 같은 날짜·금액·층의 별도 거래도 보존됩니다.

각 구에서 거래가 저장된 마지막 월 이후 자료를 가져오고, 신고가 계속 들어오는 직전월과 이번 달은 다시 확인합니다. 처음 받는 구는 직전월과 이번 달부터 채웁니다. 먼저 저장된 거래는 유지하고, 같은 거래에 해제 정보가 추가되면 표시를 갱신합니다. 진행 결과는 하단 **처리 결과**에서 확인할 수 있습니다. 갱신 후 **실거래가 조회**를 누르면 새 자료가 표시됩니다. **API 처리 내역**에서 구·거래월별 접속, HTTP 응답, 데이터 수신 건수, 실패 이유와 캐시 사용 내역을 확인할 수 있습니다.

API 실수신을 한 건만 재검증하려면 실제 설정 파일이 있는 저장소 루트에서 아래 명령을 실행합니다. 월별 캐시에는 이 표본을 쓰지 않습니다. 응답이 0건이면 실수신 미완료로 표시합니다.

```powershell
.\.venv\Scripts\python.exe src/gwangju_trade_search.py --api-sample 12300 202603
```

광주 5개 구의 특정 계약일 거래만 받으려면 아래 명령을 사용합니다. 지역별 계약월의 전체 페이지를 조회한 뒤 지정일과 일치하는 거래를 CSV로 내보냅니다. 캐시에 쓰지 않으며 결과가 0건이거나 일부 구 요청이 실패하면 CSV를 만들지 않습니다.

```powershell
.\.venv\Scripts\python.exe src/gwangju_trade_search.py --api-day 2026-11-01
```

## 단지 기본정보

실거래 결과에서 거래 한 줄을 선택하고 **단지 기본정보**를 누르거나 해당 줄을 두 번 클릭합니다. 시군구 단지 목록에서 단지명이 일치하는 후보를 찾고 기본정보의 주소까지 대조한 후, 세대수·동수·사용승인일·난방방식·주차대수를 표시합니다. 주차대수는 지상과 지하의 합계입니다.

공공데이터포털에서 [공동주택 단지 목록](https://www.data.go.kr/data/15057332/openapi.do)과 [공동주택 기본·상세 정보](https://www.data.go.kr/data/15058453/openapi.do)의 활용 승인이 필요합니다. 앱에서 **데이터 · API 설정 → 공동주택 API 키 설정**을 열어 단지 목록 키와 기본·상세 정보 키를 각각 저장합니다. 두 서비스에 같은 키가 승인되어 있으면 두 항목에 같은 값을 입력할 수 있습니다. 빈 항목에는 실거래가 키가 사용됩니다. 주소와 단지명이 함께 일치하는 곳이 없거나 여러 곳이면 사유를 표시합니다.

## 처리 흐름과 기술

```mermaid
flowchart LR
  A["건물정보 TXT"] --> B["주소 SQLite"]
  B --> C["주소 검색·선택"]
  C --> D["LAWD_CD 및 조회월 결정"]
  D --> E["월별 캐시 확인"]
  E -->|"미저장 월"| F["국토부 API · XML"]
  F --> G["정제 · 필터링"]
  E -->|"저장된 월"| G
  G --> H["Tkinter 결과표 · XLSX"]
```

Python · Tkinter · SQLite · Requests · ElementTree · pandas · openpyxl

제출용 코드에서는 광주 5개 구의 아파트 매매 일반자료를 HTTPS로 조회하고, 리디렉션 응답을 거부합니다. 요청 예외에서는 인증키가 들어갈 수 있는 URL 대신 예외 유형을 표시합니다. 서비스키 설정 JSON, SQLite DB, 원본 결과 XLSX와 평가표는 Git 추적 대상에서 제외했습니다.

## 검증과 개선 방향

- **재현 가능한 시연** — 합성 주소 1건과 거래 2건을 사용해 주소 등록·검색, 지역코드 전달, XML 파싱, 주소 필터, 월별 캐시, API 사용 카운터, 취소 표시, XLSX 재열기를 확인했습니다.
- **개선 방향** — 도로명 누락 시 지번·법정동·아파트명 조합 매칭 개선, 지도 및 거래 추세 추가.

## 다른 컴퓨터에서 Codex로 열기

Windows에서 위 명령으로 저장소를 복제한 뒤, 같은 ChatGPT 계정으로 로그인한 Codex 데스크톱 앱에서 복제한 폴더를 프로젝트로 엽니다. Codex 웹으로 작업하려면 GitHub 계정을 연결하고 이 저장소를 선택합니다. Windows 데스크톱 화면은 Windows PC에서 실행할 수 있습니다.

공개 저장소에는 합성 데모만 포함됩니다. 실제 데이터를 사용할 PC에서는 건물정보 TXT를 등록하고 필요한 공공데이터포털 키를 해당 PC의 앱 설정에 저장합니다.

## GitHub Pages

[소개 페이지 원본](docs/index.html)은 저장소의 `main` 브랜치 `/docs` 폴더에서 배포할 수 있습니다. GitHub 저장소의 **Settings → Pages → Build and deployment**에서 브랜치 배포를 선택해 `main`과 `/docs`를 지정합니다. 배포 후 URL과 저장소 활동 화면은 제출 증빙에 사용합니다. [GitHub Pages 공식 설정 안내](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)
