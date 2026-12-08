"""Statistics and Tk dashboard for apartment sale records in the local cache."""

from dataclasses import dataclass
from datetime import date
from math import ceil
import tkinter as tk
from tkinter import font as tkfont, ttk

import pandas as pd

from apartment_master import area_key, area_values


BG, CARD, BORDER = "#0d2029", "#142d38", "#254654"
TEXT, MUTED, ACCENT, PRICE = "#eef6f6", "#a9c4cc", "#70d2bc", "#f4b56d"
FONT = "맑은 고딕"
ALL = "5개 구 전체"
MULTIPLE_DISTRICTS = "복수 선택"
ALL_AREAS = "전체 면적"
SUMMARY_TITLES = ("최근 3개월 최다 거래 단지", "전월 대비 거래 증가 동")
COMMON_APARTMENT_SIZES = {39: 18, 49: 21, 59: 25, 74: 30, 84: 34, 99: 39, 114: 45, 134: 51}
LARGE_SIZE = "60평 이상"
COMPLEX_FIELDS = ("자치구", "법정동", "아파트명", "지번")


@dataclass(frozen=True)
class Monthly:
    month: str
    count: int | None
    average_price: float | None
    partial: bool = False


@dataclass(frozen=True)
class Statistics:
    total: int
    unit_price: float | None
    top_complex: tuple[str, int] | None
    growth: tuple[str, int] | None
    growth_period: str
    monthly: list[Monthly]
    districts: list[tuple[str, int | None, float | None]]
    recent: pd.DataFrame
    missing_pairs: int
    areas: tuple[str, ...]
    complexes: tuple[tuple[str, ...], ...]
    top_trades: list[tuple[int, dict]]
    valid_recent: pd.DataFrame
    price_range: tuple[float, float] | None
    price_names: tuple[str, str]


def preset_start(preset, current_start, end):
    if not preset:
        return current_start
    boundary = str(pd.Period(end, freq="M") - (int(preset) - 1))
    return max("2025-01", boundary)


def complex_value(value):
    return str(value).strip() if pd.notna(value) else ""


def common_size(key):
    area = int(key.split(".")[0]) if key else 0
    size = COMMON_APARTMENT_SIZES.get(area)
    return LARGE_SIZE if area >= 150 else f"{size}평" if size else "기타"


def area_display(value, *, include_size=True):
    if isinstance(value, str) and value == ALL_AREAS:
        return ALL_AREAS
    key = area_key(value)
    if not key:
        return "—"
    size = common_size(key)
    return f"{key}㎡({size})" if include_size and size != "기타" else f"{key}㎡"


def cancelled_trade_mask(data):
    flag = data.get("해제여부", pd.Series("", index=data.index)).fillna("").astype(str).str.strip().str.upper()
    cancel_day = data.get("해제사유발생일", pd.Series("", index=data.index)).fillna("").astype(str).str.strip()
    return flag.isin(("O", "Y", "1", "해제")) | cancel_day.str.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}")


def analyze_trades(rows, coverage, districts, start, end, today, *, apartment=None, area_filter="", sizes=()):
    months = list(pd.period_range(start, end, freq="M").astype(str))
    data = rows.copy()
    for column in ("자치구", "거래일", "법정동", "아파트명", "지번", "전용면적", "거래금액_만원", "해제여부", "해제사유발생일"):
        if column not in data:
            data[column] = ""
    data["거래일"] = pd.to_datetime(data["거래일"], errors="coerce")
    data["월"] = data["거래일"].dt.strftime("%Y-%m")
    data = data.loc[data["자치구"].isin(districts) & data["월"].isin(months) & (data["거래일"] <= pd.Timestamp(today))].copy()
    if apartment is not None:
        for column, value in zip(COMPLEX_FIELDS, apartment):
            data = data.loc[data[column].map(complex_value).eq(value)]
    data["면적코드"] = data["전용면적"].map(area_key)
    if sizes:
        data = data.loc[data["면적코드"].map(common_size).isin(sizes)].copy()
    observed = area_values(data["면적코드"].unique())
    identities = data.loc[data["아파트명"].fillna("").ne(""), list(COMPLEX_FIELDS)].drop_duplicates()
    complexes = tuple(sorted({tuple(map(complex_value, row)) for row in identities.itertuples(index=False, name=None)}))
    if area_filter:
        data = data.loc[data["면적코드"].eq(area_key(area_filter))].copy()
    data["해제"] = cancelled_trade_mask(data)
    data["거래금액_만원"] = pd.to_numeric(data["거래금액_만원"], errors="coerce")
    area = pd.to_numeric(data["전용면적"], errors="coerce")
    data["평당가격"] = data["거래금액_만원"].where(data["거래금액_만원"] > 0) * 3.3 / area.where(area > 0)
    active = data.loc[~data["해제"]]
    valid_prices = active.loc[active["거래금액_만원"].gt(0), "거래금액_만원"]
    price_names = tuple(
        complex_value(active.loc[active["거래금액_만원"].eq(price), "아파트명"].iloc[0])
        for price in (valid_prices.min(), valid_prices.max())
    ) if not valid_prices.empty else ("", "")

    def mean(values):
        value = values.mean()
        return float(value) if pd.notna(value) else None

    def available(district, month):
        return month in coverage.get(district, set())

    monthly = []
    for month in months:
        covered = sum(available(district, month) for district in districts)
        current = active.loc[active["월"].eq(month)]
        count = len(current) if covered or not current.empty else None
        monthly.append(Monthly(
            month, count, mean(current["거래금액_만원"].where(current["거래금액_만원"] > 0)),
            covered < len(districts),
        ))

    district_values = []
    for district in districts:
        current = active.loc[active["자치구"].eq(district)]
        known = any(available(district, month) for month in months)
        district_values.append((district, len(current) if known or not current.empty else None, mean(current["평당가격"])))

    named = active.loc[active["아파트명"].fillna("").ne("")]
    recent_months = named.loc[named["월"].isin(months[-3:])]
    ranking = recent_months.groupby(list(COMPLEX_FIELDS), dropna=False).size()
    top = None
    if not ranking.empty:
        first = ranking.sort_values(ascending=False, kind="stable")
        top = (" ".join(str(value) for value in first.index[0][:3]), int(first.iloc[0]))

    top_trades = []
    if apartment is None:
        ranked = named.sort_values("거래일", ascending=False, kind="stable").copy()
        fields = list(COMPLEX_FIELDS)
        for field in fields:
            ranked[field] = ranked[field].map(complex_value)
        ranked["순위거래건수"] = ranked.groupby(fields)["아파트명"].transform("size")
        ranked = ranked.sort_values(
            ["순위거래건수", *fields], ascending=[False, True, True, True, True], kind="stable",
        ).drop_duplicates(fields).head(10)
        top_trades = [(row.pop("순위거래건수"), row) for row in ranked.to_dict("records")]

    complete = [month for month in months if month < today.strftime("%Y-%m")]
    growth, growth_period = None, ""
    if len(complete) >= 2:
        previous, latest = complete[-2:]
        if all(available(district, month) for district in districts for month in (previous, latest)):
            growth_period = f"{previous} 대비 {latest}"
            by_dong = active.loc[active["월"].isin((previous, latest)) & active["법정동"].fillna("").ne("")]
            if not by_dong.empty:
                volumes = by_dong.groupby(["자치구", "법정동", "월"]).size().unstack(fill_value=0)
                diff = volumes.reindex(columns=[previous, latest], fill_value=0).diff(axis=1)[latest]
                if diff.max() > 0:
                    growth = (" ".join(diff.idxmax()), int(diff.max()))

    return Statistics(
        total=len(active), unit_price=mean(active["평당가격"]), top_complex=top, growth=growth,
        growth_period=growth_period, monthly=monthly, districts=district_values,
        recent=data.sort_values("거래일", ascending=False, kind="stable").head(40),
        missing_pairs=sum(not available(district, month) for district in districts for month in months),
        areas=observed, complexes=complexes, top_trades=top_trades,
        valid_recent=active.sort_values("거래일", ascending=False, kind="stable").head(10),
        price_range=(float(valid_prices.min()), float(valid_prices.max())) if not valid_prices.empty else None,
        price_names=price_names,
    )


class TradeDashboard:
    def __init__(self, parent, districts, load_data, *, main=False, actions=(), apartment=None,
                 area=ALL_AREAS, period=None, on_open_trade=None):
        self.window = parent if main else tk.Toplevel(parent)
        self.detail = apartment is not None
        self.actions = actions
        self.on_open_trade = on_open_trade
        self.selected_area = area
        self.initial_period = period
        self.master_areas = ()
        self.area_chips = {}
        self.window.title(apartment[2] + " · 단지 상세" if self.detail else "광주 아파트 실거래가 통계")
        self.window.geometry("1220x860" if self.detail else "1220x820")
        self.window.minsize(960, 700)
        self.window.configure(bg=BG)
        self.districts = tuple(districts)
        self.load_data = load_data
        self.today = date.today()
        self.rows, self.coverage = pd.DataFrame(), {}
        self.stats = None
        self.apartment_stats = None
        self.series_stats = None
        self.district_comparison = None
        self.apartment = apartment
        self.apartment_rows = {}
        self.trade_rows = {}
        self.create_widgets()
        self.reload()

    def text(self, parent, value="", *, size=10, color=TEXT, bold=False, bg=BG, **options):
        return tk.Label(parent, text=value, bg=bg, fg=color, font=(FONT, size, "bold" if bold else "normal"), **options)

    def panel(self, parent):
        return tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)

    def create_widgets(self):
        body = self.create_scrollable_body()
        header = tk.Frame(body, bg=BG)
        header.pack(fill="x")
        title = self.apartment[2] if self.detail else "광주 아파트 매매 실거래가"
        self.text(header, title, size=22, bold=True, wraplength=700, justify="left").pack(side="left")
        for label, command in self.actions:
            if label == "아파트 개별검색":
                ttk.Button(header, text=label, style="Accent.TButton", width=16, padding=(8, 4),
                           command=command).pack(side="left", padx=(12, 0))
            else:
                ttk.Button(header, text=label, command=command).pack(side="right")
        subtitle = " ".join(self.apartment[:2]) if self.detail else "광주 5개 구 · 2025년 이후 · 계약일 기준"
        self.text(body, subtitle, color=MUTED).pack(anchor="w", pady=(1, 8))
        self.api_status = self.text(body, color=MUTED, anchor="w")
        if self.actions:
            self.api_status.pack(fill="x", pady=(0, 7))
        if self.detail:
            self.create_master_cards(body)

        filter_panel = self.panel(body)
        filter_panel.pack(fill="x")
        filter_panel.columnconfigure(1, weight=1)
        filters = tk.Frame(filter_panel, bg=CARD)
        filters.grid(row=0, column=0, sticky="w")
        months = tuple(pd.period_range("2025-01", self.today.strftime("%Y-%m"), freq="M").astype(str))
        self.district = self.make_filter(filters, "자치구", (ALL, *self.districts),
                                         self.apartment[0] if self.detail else ALL, 13)
        if self.detail:
            self.district.state(["disabled"])
        self.start = self.make_filter(filters, "시작월", months, preset_start("12", months[0], months[-1]), 10)
        self.end = self.make_filter(filters, "종료월", months, months[-1], 10)
        if self.initial_period:
            self.start.set(self.initial_period[0])
            self.end.set(self.initial_period[1])
        self.preset = tk.StringVar(master=self.window, value="" if self.initial_period else "12")
        self.start.bind("<<ComboboxSelected>>", self.change_start)
        self.end.bind("<<ComboboxSelected>>", self.change_preset)
        style = ttk.Style(self.window)
        style.configure("TradeDashboard.TCheckbutton", background=CARD, foreground=TEXT, padding=2)
        style.map("TradeDashboard.TCheckbutton", background=[("active", BORDER)])
        for number, text in (("3", "최근 3개월"), ("6", "6개월"), ("12", "12개월")):
            ttk.Checkbutton(
                filters, text=text, variable=self.preset, onvalue=number, offvalue="",
                command=self.change_preset, style="TradeDashboard.TCheckbutton",
            ).pack(side="left", padx=(6, 0))
        if not self.actions and not self.detail:
            ttk.Button(filters, text="캐시 다시 읽기", command=self.reload).pack(side="right", padx=8)
        if not self.detail:
            self.create_district_checks(filter_panel, filters)
        self.coverage_label = self.text(body, color=MUTED, anchor="w")
        self.coverage_label.pack(fill="x", pady=(6, 1))
        self.size_checks = {}
        if not self.detail:
            sizes = tk.Frame(body, bg=CARD)
            sizes.pack(fill="x", pady=(2, 4))
            self.text(sizes, "통상 평형", bg=CARD, bold=True).pack(side="left", padx=6)
            for label in [*(f"{size}평" for size in COMMON_APARTMENT_SIZES.values()), LARGE_SIZE]:
                checked = self.size_checks[label] = tk.BooleanVar(master=self.window)
                ttk.Checkbutton(sizes, text=label, variable=checked, command=self.change_sizes,
                                style="TradeDashboard.TCheckbutton").pack(side="left", padx=3)
        scope = tk.Frame(body, bg=BG)
        scope.pack(fill="x", pady=(0, 6))
        self.scope_label = self.text(scope, color=ACCENT, anchor="w", justify="left")
        self.scope_label.pack(side="left", fill="x", expand=True)
        self.clear_apartment_button = ttk.Button(scope, text="단지 선택 해제", command=self.clear_apartment)

        indicators = tk.Frame(body, bg=BG)
        indicators.pack(fill="x", pady=(0, 9))
        self.metric_values = []
        self.metric_titles = []
        titles = ("유효 거래 건수", "평당 평균 거래가", "최고가", "최저가")
        if not self.detail:
            titles += SUMMARY_TITLES
        for column, title in enumerate(titles):
            indicators.columnconfigure(column, weight=1, uniform="metric")
            card = self.panel(indicators)
            card.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else 6, 0))
            heading = self.text(card, title, bg=CARD, color=MUTED, bold=True)
            heading.pack(anchor="w", padx=10, pady=(7, 0))
            self.metric_titles.append(heading)
            value = self.text(card, bg=CARD, size=14, bold=True, anchor="w", justify="left", wraplength=200)
            value.pack(fill="x", padx=10, pady=(2, 0))
            note = self.text(card, bg=CARD, color=ACCENT, size=9, anchor="w")
            note.pack(fill="x", padx=10, pady=(0, 7))
            def wrap_metric(event, labels=(heading, value, note)):
                for label in labels:
                    label.configure(wraplength=max(50, event.width - 20))

            card.bind("<Configure>", wrap_metric)
            self.metric_values.append((value, note))

        charts = tk.Frame(body, bg=BG)
        charts.pack(fill="both", expand=True, pady=(0, 9))
        charts.columnconfigure(0, weight=2, uniform="chart")
        if not self.detail:
            charts.columnconfigure(2, weight=1, uniform="chart")
            charts.columnconfigure(4, weight=1, uniform="chart")
            charts.columnconfigure((1, 3), minsize=7)
        charts.rowconfigure(0, weight=1)
        self.timeline, self.timeline_title = self.make_chart(charts, 0, "월별 거래 추이", self.draw_timeline)
        self.timeline.bind("<Motion>", self.show_timeline_hover)
        self.timeline.bind("<Leave>", lambda event: self.timeline.delete("timeline_hover"))
        self.comparison = None
        if not self.detail:
            self.comparison, self.comparison_title = self.make_chart(charts, 4, "자치구별 전체 면적 비교", self.draw_districts)
            self.comparison.bind("<Button-1>", self.select_district_bar)
        self.district_hitboxes = []

        self.ranking_table = None
        self.ranking_records = {}
        if not self.detail:
            self.create_ranking(charts)

        recent = self.panel(body)
        recent.pack(fill="x")
        recent_header = tk.Frame(recent, bg=CARD)
        recent_header.pack(fill="x", padx=8, pady=(5, 4))
        self.text(recent_header, "최근 거래 내역", bg=CARD, size=12, bold=True).pack(side="left")
        column_sizes = [("계약일", 105), ("자치구", 62), ("법정동", 90), ("아파트명", 260),
                        ("전용면적(㎡)", 110), ("통상 평형", 80), ("거래금액(만원)", 130), ("구분", 70)]
        column_sizes.insert(4, ("층", 50))
        style = ttk.Style(self.window)
        style.configure("TradeDashboard.Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                        rowheight=23, font=(FONT, 10))
        style.configure("TradeDashboard.Treeview.Heading", background=BORDER, foreground=TEXT, font=(FONT, 10, "bold"))
        self.table = ttk.Treeview(recent, columns=[name for name, _ in column_sizes], show="headings",
                                  height=8 if self.detail else 10, style="TradeDashboard.Treeview")
        for name, width in column_sizes:
            self.table.heading(name, text=name)
            self.table.column(name, width=width, minwidth=50, anchor="w" if name == "아파트명" else "center")
        scroll = ttk.Scrollbar(recent, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.tag_configure("cancelled", foreground=PRICE)
        if not self.detail:
            self.table.bind("<<TreeviewSelect>>", self.select_apartment)
            if self.on_open_trade:
                self.table.bind("<Double-1>", self.open_selected_trade)
                self.table.bind("<Return>", self.open_selected_trade)
        scroll.pack(side="right", fill="y", pady=(0, 6), padx=(0, 5))
        self.table.pack(fill="x", padx=(6, 0), pady=(0, 6))

    def create_ranking(self, charts):
        panel = self.panel(charts)
        panel.grid(row=0, column=2, sticky="nsew")
        header = tk.Frame(panel, bg=CARD)
        header.pack(fill="x", padx=8, pady=(5, 4))
        self.ranking_title = self.text(header, "거래 상위 10개 단지", bg=CARD, size=12, bold=True)
        self.ranking_title.pack(anchor="w")
        self.ranking_scope = self.text(header, bg=CARD, color=MUTED, size=8, wraplength=190,
                                       justify="left", height=2, anchor="nw")
        self.ranking_scope.pack(anchor="w")
        style = ttk.Style(self.window)
        style.configure("Ranking.Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                        rowheight=22, font=(FONT, 8))
        style.configure("Ranking.Treeview.Heading", font=(FONT, 8, "bold"), padding=0)
        self.ranking_table = ttk.Treeview(panel, show="headings", height=10,
                                          style="Ranking.Treeview", selectmode="browse")
        self.ranking_table.pack(fill="x", padx=3, pady=(0, 6))
        self.ranking_table.bind("<Motion>", self.show_ranked_name)
        self.ranking_table.bind("<Leave>", lambda event: self.ranking_scope.configure(text=self.ranking_caption))
        if self.on_open_trade:
            self.ranking_table.bind("<ButtonRelease-1>", self.open_ranked_complex)
            self.ranking_table.bind("<Return>", self.open_ranked_complex)

    def render_ranking(self, top_trades):
        if self.ranking_table is None:
            return
        self.ranking_table.delete(*self.ranking_table.get_children())
        self.ranking_records.clear()
        self.configure_ranking_columns((("순위", 24), ("구", 35), ("동", 38), ("아파트명", 39), ("유효거래건수", 66)),
                                       stretch="아파트명")
        self.ranking_title.configure(text="거래 상위 10개 단지")
        self.ranking_table.configure(height=max(1, len(top_trades)))
        district = self.district.get()
        label = "해제 거래 제외 · 전체 면적" if top_trades else "선택 기간에 순위를 집계할 거래가 없습니다"
        self.ranking_caption = f"{district} · {label}"
        self.ranking_scope.configure(text=self.ranking_caption)
        for rank, (count, record) in enumerate(top_trades, start=1):
            item = self.ranking_table.insert("", "end", values=(
                rank, record["자치구"], record["법정동"], record["아파트명"], f"{count:,}건",
            ))
            self.ranking_records[item] = {**record, "전용면적": ""}

    def configure_ranking_columns(self, columns, *, stretch):
        self.ranking_table.configure(columns=[name for name, _ in columns])
        for name, width in columns:
            self.ranking_table.heading(name, text=name)
            self.ranking_table.column(name, width=width, minwidth=width, stretch=name == stretch,
                                      anchor="w" if name == "아파트명" else "center")

    def render_selected_trades(self, stats, area):
        self.ranking_table.delete(*self.ranking_table.get_children())
        self.ranking_records.clear()
        self.configure_ranking_columns((("계약일", 84), ("층", 30), ("거래금액(만원)", 85)), stretch="거래금액(만원)")
        self.ranking_title.configure(text="선택 단지 최근 거래 10건")
        suffix = "해제 거래 제외" if not stats.valid_recent.empty else "유효 거래 없음"
        self.ranking_caption = f"{area_display(area)} · {suffix}"
        self.ranking_scope.configure(text=self.ranking_caption)
        self.ranking_table.configure(height=max(1, len(stats.valid_recent)))
        for row in stats.valid_recent.to_dict("records"):
            amount = row["거래금액_만원"]
            self.ranking_table.insert("", "end", values=(
                row["거래일"].strftime("%Y-%m-%d"), complex_value(row.get("층")) or "—",
                f"{amount:,.0f}" if pd.notna(amount) else "—",
            ))

    def show_ranked_name(self, event):
        record = self.ranking_records.get(self.ranking_table.identify_row(event.y))
        self.ranking_scope.configure(text=record["아파트명"] if record else self.ranking_caption)

    def open_ranked_complex(self, event):
        selected = self.ranking_table.selection()
        item = (self.ranking_table.identify_row(event.y) if event.type == tk.EventType.ButtonRelease
                else selected[0] if selected else "")
        record = self.ranking_records.get(item)
        if record:
            return self.on_open_trade(record, self)

    def create_scrollable_body(self):
        canvas = tk.Canvas(self.window, bg=BG, highlightthickness=0, yscrollincrement=24)
        self.body_canvas = canvas
        scrollbar = ttk.Scrollbar(self.window, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.configure(yscrollcommand=scrollbar.set)
        body = tk.Frame(canvas, bg=BG, padx=22, pady=14)
        content = canvas.create_window(0, 0, window=body, anchor="nw")
        body.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox(content)))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(content, width=event.width))

        def scroll(event):
            if canvas.yview() != (0.0, 1.0):
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        self.window.bind("<MouseWheel>", scroll)
        return body

    def make_filter(self, parent, label, values, initial, width):
        self.text(parent, label, bg=CARD, color=MUTED, bold=True).pack(side="left", padx=(12, 5))
        field = ttk.Combobox(parent, values=values, state="readonly", width=width)
        field.set(initial)
        field.pack(side="left", pady=7)
        field.bind("<<ComboboxSelected>>", self.render)
        return field

    def create_district_checks(self, panel, filters):
        checks = tk.Frame(panel, bg=CARD)
        self.district_checks = {}
        for name in (ALL, *self.districts):
            variable = self.district_checks[name] = tk.BooleanVar(self.window, value=name == ALL)
            ttk.Checkbutton(checks, text="전체" if name == ALL else name, variable=variable,
                            style="TradeDashboard.TCheckbutton",
                            command=lambda district=name: self.change_district_checks(district)).pack(side="left")
        checks.grid(row=0, column=1, sticky="e", padx=8)

        def place_checks(event):
            fits = event.width >= filters.winfo_reqwidth() + checks.winfo_reqwidth() + 20
            checks.grid_configure(row=0 if fits else 1, column=1 if fits else 0,
                                  columnspan=1 if fits else 2, pady=(0, 0 if fits else 5))

        panel.bind("<Configure>", place_checks)

    def change_district_checks(self, changed):
        selected = () if changed == ALL else tuple(
            name for name in self.districts if self.district_checks[name].get()
        )
        value = ALL if not selected or selected == self.districts else (
            selected[0] if len(selected) == 1 else MULTIPLE_DISTRICTS
        )
        self.district.set(value)
        self.render()

    def selected_districts(self):
        value = self.district.get()
        if value == ALL:
            return self.districts
        if value == MULTIPLE_DISTRICTS:
            return tuple(name for name in self.districts if self.district_checks[name].get())
        return (value,)

    def make_chart(self, parent, position, title, draw):
        card = self.panel(parent)
        card.grid(row=0, column=position, sticky="nsew")
        title_label = self.text(card, title, bg=CARD, size=12, bold=True)
        title_label.pack(anchor="w", padx=10, pady=(6, 2))
        canvas = tk.Canvas(card, bg=CARD, highlightthickness=0, height=190)
        canvas.pack(fill="both", expand=True, padx=6, pady=(0, 4))
        canvas.bind("<Configure>", lambda event: draw())
        return canvas, title_label

    def change_start(self, event=None):
        self.preset.set("")
        self.render()

    def change_preset(self, event=None):
        self.start.set(preset_start(self.preset.get(), self.start.get(), self.end.get()))
        self.render()

    def change_sizes(self):
        self.apartment = None
        self.selected_area = ALL_AREAS
        self.render()

    def reload(self):
        try:
            self.rows, self.coverage = self.load_data()
        except Exception:
            self.coverage_label.configure(text="거래 캐시를 읽지 못했습니다. 앱의 API 처리 내역과 데이터 폴더를 확인하세요.")
            return
        self.render()

    def render(self, event=None):
        districts = self.selected_districts()
        if not self.detail:
            is_all = self.district.get() == ALL
            self.district_checks[ALL].set(is_all)
            for district in self.districts:
                self.district_checks[district].set(not is_all and district in districts)
        start, end = self.start.get(), self.end.get()
        if start > end:
            self.coverage_label.configure(text="시작월을 종료월 이하로 선택하세요.")
            self.stats = self.apartment_stats = self.series_stats = None
            self.scope_label.configure(text="")
            self.selected_area = ALL_AREAS
            self.apartment_rows.clear()
            self.clear_apartment_button.pack_forget()
            for value, note in self.metric_values:
                value.configure(text="—")
                note.configure(text="")
            self.table.delete(*self.table.get_children())
            self.render_ranking([])
            self.draw_timeline()
            self.draw_districts()
            return
        sizes = tuple(label for label, checked in self.size_checks.items() if checked.get())
        stats = self.stats = analyze_trades(
            self.rows, self.coverage, districts, start, end, self.today,
            apartment=self.apartment if self.detail else None,
            sizes=sizes,
        )
        missing = f" · 미확인 자치구·월 {stats.missing_pairs:,}개" if stats.missing_pairs else ""
        partial = " · 이번 달 집계는 진행 중" if end == self.today.strftime("%Y-%m") else ""
        size_scope = (" · " + (", ".join(sizes) or "전체 평형")) if not self.detail else ""
        self.coverage_label.configure(text=f"{start} ~ {end} · {len(districts)}개 구{missing}{partial}{size_scope}")

        if self.apartment and self.apartment[0] not in districts:
            self.apartment = None
            self.selected_area = ALL_AREAS
        self.apartment_rows.clear()
        self.trade_rows.clear()
        self.table.delete(*self.table.get_children())
        selected_row = None
        for record in stats.recent.to_dict("records"):
            row = self.insert_recent_trade(record)
            apartment = tuple(complex_value(record[field]) for field in COMPLEX_FIELDS)
            self.apartment_rows[row] = apartment
            self.trade_rows[row] = record
            if self.apartment == apartment and area_key(record["전용면적"]) == self.selected_area and selected_row is None:
                selected_row = row
        if selected_row:
            self.table.selection_set(selected_row)
        self.render_apartment()

    def open_selected_trade(self, event=None):
        if event and event.type == tk.EventType.ButtonPress:
            row = self.table.identify_row(event.y)
        else:
            selection = self.table.selection()
            row = selection[0] if selection else ""
        record = self.trade_rows.get(row)
        if record is not None and self.on_open_trade:
            self.on_open_trade(record, self)
        return "break"

    def create_master_cards(self, body):
        identity = self.panel(body)
        identity.pack(fill="x", pady=(0, 8))
        self.text(identity, f"실거래 표기명  {self.apartment[2]}", bg=CARD,
                  bold=True, anchor="w").pack(fill="x", padx=12, pady=(6, 1))
        self.master_official_name = self.text(identity, "K-apt 공식 단지명  확인 중", bg=CARD, anchor="w")
        self.master_official_name.pack(fill="x", padx=12)
        self.master_match_address = self.text(identity, "매칭 주소  확인 중", bg=CARD, color=MUTED,
                                              anchor="w", justify="left", wraplength=810)
        self.master_match_address.pack(fill="x", padx=12, pady=(1, 6))

        address = tk.Frame(body, bg=BG)
        address.pack(fill="x", pady=(0, 8))
        self.master_address = self.text(address, "단지 주소 확인 중", color=MUTED, size=11)
        self.master_address.pack(side="left")
        self.copy_address_button = ttk.Button(address, text="주소 복사", command=self.copy_address)
        self.copy_address_button.pack(side="left", padx=8)
        self.copy_address_button.state(["disabled"])

        facts = tk.Frame(body, bg=BG)
        facts.pack(fill="x", pady=(0, 5))
        self.master_cards = []
        for index, title in enumerate(("단지 규모", "사용승인일", "주차 대수", "난방 방식")):
            facts.columnconfigure(index, weight=1, uniform="fact")
            card = self.panel(facts)
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 7, 0))
            self.text(card, title, bg=CARD, color=MUTED, bold=True).pack(anchor="w", padx=12, pady=(7, 4))
            value = self.text(card, "—", bg=CARD, size=17, bold=True)
            value.pack(anchor="w", padx=12)
            note = self.text(card, "", bg=CARD, color=MUTED, size=9)
            note.pack(anchor="w", padx=12, pady=(2, 6))
            self.master_cards.append((value, note))

        status = tk.Frame(body, bg=BG)
        status.pack(fill="x", pady=(0, 6))
        self.master_retry = ttk.Button(status, text="기본정보 다시 조회")
        self.master_road_search = ttk.Button(status, text="도로명주소로 조회")
        self.master_label = self.text(status, "저장된 단지 기본정보 확인 중…", color=MUTED, anchor="w",
                                      justify="left", wraplength=690)
        self.master_label.pack(side="left", fill="x", expand=True)
        self.text(body, "실거래 확인 전용면적", size=10, bold=True).pack(anchor="w", pady=(0, 4))
        self.area_chip_row = tk.Frame(body, bg=BG)
        self.area_chip_row.pack(fill="x", pady=(0, 8))

    def copy_address(self):
        value = self.master_address.cget("text")
        self.window.clipboard_clear()
        self.window.clipboard_append(value)
        self.master_label.configure(text="도로명주소를 복사했습니다.")

    def show_master(self, result, error="", fallback_address="", *, reference=False):
        profile = result.profile if result else None
        official_name = (profile.name if profile else "") or ("단지별 등록명 미확인" if reference else "미확인")
        self.master_official_name.configure(text=f"K-apt 공식 단지명  {official_name}")
        if profile and profile.match_address:
            match = f"{profile.match_address} ({profile.match_basis})"
        else:
            match = "다시 조회하면 확인할 수 있습니다" if profile else "미확인"
        self.master_match_address.configure(text=f"매칭 주소  {match}")
        address = (profile.address if profile else "") or fallback_address
        self.master_address.configure(text=address or "도로명주소 미확인")
        if address:
            self.copy_address_button.state(["!disabled"])
        if profile:
            households = profile.households or None
            parking = profile.parking
            parking_note = f"세대당 {parking/households:.2f}대" if parking is not None and households else ""
            values = (
                (f"{households:,}세대" if households is not None else "미확인",
                 f"총 {profile.buildings:,}개 동" if profile.buildings is not None else "동수 미확인"),
                (profile.approval_date.replace("-", ". ") if profile.approval_date else "미확인", ""),
                (f"{parking:,}대" if parking is not None else "미확인", parking_note),
                (profile.heating or "미확인", ""),
            )
            for (value_label, note_label), (value, note) in zip(self.master_cards, values):
                value_label.configure(text=value)
                note_label.configure(text=note)
        if result:
            self.master_areas = result.areas
        message = error or (result.error if result else "") or (profile.parking_error if profile else "")
        if reference:
            message = "제공 자료 기준 단지별 정보"
        elif not message:
            message = "저장된 공동주택 기본정보" if result and result.cached else "국토교통부 공동주택 기본정보"
        self.master_label.configure(text=message)
        if not reference and (
            not profile or not profile.households or None in (profile.buildings, profile.parking)
            or not (profile.approval_date and profile.heating and profile.match_address)
        ):
            self.master_retry.state(["!disabled"])
            self.master_retry.pack(side="right", padx=(6, 0))
        else:
            self.master_retry.pack_forget()
        if not profile and not reference:
            self.master_road_search.state(["!disabled"])
            self.master_road_search.pack(side="right", padx=(6, 0))
        else:
            self.master_road_search.pack_forget()
        self.render_apartment()

    def update_area_chips(self, selections, chosen):
        if list(self.area_chips) != selections:
            for widget in self.area_chip_row.winfo_children():
                widget.destroy()
            self.area_chips = {}
            for index, value in enumerate(selections):
                button = tk.Button(
                    self.area_chip_row, text=area_display(value),
                    command=lambda selected=value: self.select_area(selected), relief="flat",
                    bd=0, padx=12, pady=4, font=(FONT, 10, "bold"), cursor="hand2",
                    activebackground=ACCENT, activeforeground=BG,
                )
                button.grid(row=index//6, column=index%6, sticky="w", padx=(0, 6), pady=(0, 4))
                self.area_chips[value] = button
        for value, button in self.area_chips.items():
            button.configure(bg=ACCENT if value == chosen else CARD, fg=BG if value == chosen else TEXT)

    def select_area(self, value):
        self.selected_area = value
        self.render_apartment()

    def select_apartment(self, event=None):
        selected = self.table.selection()
        apartment = self.apartment_rows.get(selected[0]) if selected else None
        if not apartment or not apartment[2]:
            return
        area = area_key(self.trade_rows[selected[0]]["전용면적"])
        if not area:
            self.scope_label.configure(text="선택 거래의 전용면적을 확인할 수 없습니다.")
            return
        if (apartment, area) != (self.apartment, self.selected_area):
            self.apartment = apartment
            self.selected_area = area
            self.render_apartment()

    def clear_apartment(self):
        self.apartment = None
        self.selected_area = ALL_AREAS
        self.district.set(ALL)
        months = self.start["values"]
        self.start.set(preset_start("12", months[0], months[-1]))
        self.end.set(months[-1])
        self.preset.set("12")
        for checked in self.size_checks.values():
            checked.set(False)
        selected = self.table.selection()
        if selected:
            self.table.selection_remove(*selected)
        self.render()
        self.table.yview_moveto(0)
        self.body_canvas.yview_moveto(0)

    def render_apartment(self):
        general = self.stats
        if general is None:
            return

        current = self.apartment
        self.apartment_stats = None
        scope = "전체 보기 · 최근 거래에서 행을 클릭하면 단지별 통계를 볼 수 있습니다."
        if current:
            self.apartment_stats = analyze_trades(
                self.rows, self.coverage, (current[0],), self.start.get(), self.end.get(), self.today,
                apartment=current,
            )
            scope = f"선택 단지 · {' '.join(current[:3])}" + (f" (지번 {current[3]})" if current[3] else "")
        self.scope_label.configure(text=scope)
        if current and not self.detail:
            self.clear_apartment_button.pack(side="right")
        else:
            self.clear_apartment_button.pack_forget()
        base = self.apartment_stats or general
        chosen = self.selected_area if current else ALL_AREAS
        if self.detail:
            selections = [ALL_AREAS, *area_values((*base.areas, *self.master_areas))]
            if self.selected_area not in selections:
                self.selected_area = ALL_AREAS
            chosen = self.selected_area
            self.update_area_chips(selections, chosen)
        elif current and chosen != ALL_AREAS:
            self.scope_label.configure(text=f"{scope} · {area_display(chosen)}")
        title = "선택 단지 월별 거래 추이" if current else "월별 거래 추이"
        self.series_stats = base
        if chosen != ALL_AREAS:
            districts = (current[0],) if current else self.selected_districts()
            self.series_stats = analyze_trades(
                self.rows, self.coverage, districts, self.start.get(), self.end.get(), self.today,
                apartment=current, area_filter=chosen,
            )
            title += f" · {area_display(chosen)}"
        self.timeline_title.configure(text=title)
        stats = self.series_stats
        top, growth = general.top_complex, general.growth
        known = any(month.count is not None for month in stats.monthly)
        minimum, maximum = stats.price_range or (None, None)
        low_name, high_name = stats.price_names
        values = (
            (f"{stats.total:,}건" if known else "자료 없음", "선택 단지 · 해제 제외" if current else "해제 신고 제외"),
            (f"{stats.unit_price:,.0f}만원" if stats.unit_price is not None else "자료 없음", "전용면적 3.3㎡ 기준"),
            (f"{maximum:,.0f}만원" if maximum is not None else "자료 없음", high_name),
            (f"{minimum:,.0f}만원" if minimum is not None else "자료 없음", low_name),
            (top[0] if top else "자료 없음", f"{top[1]:,}건 · 선택 종료월까지" if top else "선택 기간 내 최근 3개월"),
            (growth[0] if growth else ("증가 없음" if general.growth_period else "비교 자료 부족"),
             (f"+{growth[1]:,}건 · " if growth else "") + (general.growth_period or "완료월 두 달 기준")),
        )
        if not self.detail:
            selected = current is not None and chosen != ALL_AREAS
            headings = ("선택 단지 최고 거래가", "선택 단지 최저 거래가") if selected else SUMMARY_TITLES
            for widget, heading in zip(self.metric_titles[4:], headings):
                widget.configure(text=heading)
            self.district_comparison = None
            self.comparison_title.configure(text="자치구별 전체 면적 비교")
            if selected:
                values = values[:4] + tuple(
                    (f"{price:,.0f}만원" if price is not None else "유효 거래 없음", f"{area_display(chosen)} · 선택 기간")
                    for price in (maximum, minimum)
                )
                self.render_selected_trades(stats, chosen)
                self.district_comparison = analyze_trades(
                    self.rows, self.coverage, self.districts, self.start.get(), self.end.get(), self.today,
                    area_filter=chosen,
                ).districts
                self.comparison_title.configure(text=f"자치구별 {area_display(chosen)}")
            else:
                self.render_ranking(general.top_trades)
            self.draw_districts()
        for widgets, pair in zip(self.metric_values, values):
            for widget, value in zip(widgets, pair):
                widget.configure(text=value)
        if self.detail:
            self.show_detail_trades(stats.recent)
        self.draw_timeline()

    def insert_recent_trade(self, record):
        amount = record["거래금액_만원"]
        floor = complex_value(record.get("층")) or "—"
        return self.table.insert("", "end", values=(
            record["거래일"].strftime("%Y-%m-%d"), record["자치구"], record["법정동"],
            record["아파트명"], floor, area_display(record["전용면적"], include_size=False),
            common_size(area_key(record["전용면적"])),
            f"{amount:,.0f}" if pd.notna(amount) else "—", "해제" if record["해제"] else "매매",
        ), tags=("cancelled",) if record["해제"] else ())

    def show_detail_trades(self, rows):
        self.table.delete(*self.table.get_children())
        for record in rows.to_dict("records"):
            self.insert_recent_trade(record)

    def show_timeline_hover(self, event):
        canvas = self.timeline
        canvas.delete("timeline_hover")
        if not self.stats:
            return
        w, h = canvas.winfo_width(), canvas.winfo_height()
        left, right = 64, w - 14
        points = (self.series_stats or self.stats).monthly
        if not points or not (left <= event.x < right and 20 <= event.y <= h - 22):
            return
        step = (right - left) / len(points)
        index = min(len(points) - 1, int((event.x - left) / step))
        point = points[index]
        year, month = point.month.split("-")
        count = "미확인" if point.count is None else f"{point.count:,}건"
        price = "자료 없음" if point.average_price is None else f"{point.average_price:,.0f}만원"
        note = "\n일부 자치구 자료 미확인" if point.partial else ""
        x = left + (index + .5) * step
        tag = "timeline_hover"
        canvas.create_line(x, 20, x, h - 22, fill=MUTED, dash=(3, 3), tags=tag)
        label = canvas.create_text(0, 0, anchor="nw", fill=TEXT, font=(FONT, 9),
                                   text=f"{year}년 {int(month)}월\n거래 건수  {count}\n평균 거래금액  {price}{note}",
                                   tags=tag)
        x1, y1, x2, y2 = canvas.bbox(label)
        label_x = max(8, min(event.x + 14, w - (x2 - x1) - 10))
        label_y = max(6, min(event.y + 14, h - (y2 - y1) - 9))
        canvas.coords(label, label_x, label_y)
        x1, y1, x2, y2 = canvas.bbox(label)
        box = canvas.create_rectangle(x1 - 6, y1 - 4, x2 + 6, y2 + 4,
                                      fill=BG, outline=ACCENT, tags=tag)
        canvas.tag_lower(box, label)

    def draw_timeline(self):
        canvas = self.timeline
        canvas.delete("all")
        if not self.stats or canvas.winfo_width() < 100:
            return
        w, h = canvas.winfo_width(), canvas.winfo_height()
        points = (self.series_stats or self.stats).monthly
        if not points:
            return
        left, right = 64, w - 14
        step = (right - left) / len(points)
        split, end = h * .48, h - 22
        volume_max = max((point.count or 0 for point in points), default=0) or 1
        price_max = max((point.average_price or 0 for point in points), default=0) or 1
        value_style = (FONT, 8, "bold")
        value_font = tkfont.Font(root=canvas, font=value_style)
        volume_stride = max(1, ceil((value_font.measure(f"{volume_max:,}") + 4) / step))
        price_stride = max(1, ceil((value_font.measure(f"{price_max:,.0f}") + 4) / step))
        price_plot_top = split + 24 + value_font.metrics("linespace") + 10
        for label, top, baseline, maximum, color in (
            ("거래량 (건)", 20, split - 5, volume_max, ACCENT),
            ("평균 거래금액 (만원)", split + 24, end, price_max, PRICE),
        ):
            canvas.create_text(left, top - 9, anchor="w", text=label, fill=color, font=(FONT, 8, "bold"))
            canvas.create_text(left - 5, top, anchor="e", text=f"{maximum:,.0f}", fill=MUTED, font=(FONT, 8))
            canvas.create_line(left, top, right, top, fill=BORDER)
            canvas.create_line(left, baseline, right, baseline, fill=BORDER)
            canvas.create_text(left - 5, baseline, anchor="e", text="0", fill=MUTED, font=(FONT, 8))
        if any(point.partial and point.count is not None for point in points):
            canvas.create_rectangle(right-104, 6, right-94, 13, fill="#538c83", outline="")
            canvas.create_text(right-90, 9, anchor="w", text="일부 구 미확인", fill=MUTED, font=(FONT, 8))
        previous = None
        for idx, point in enumerate(points):
            x = left + step * (idx + .5)
            y_price = None if point.average_price is None else end - point.average_price / price_max * max(0, end - price_plot_top)
            if point.count is not None:
                height = point.count / volume_max * max(0, split - 39)
                canvas.create_rectangle(x-step*.28, split-5-height, x+step*.28, split-5,
                                        fill="#538c83" if point.partial else ACCENT, outline="")
                if point.count and idx % volume_stride == 0:
                    canvas.create_text(x, split-7-height, text=f"{point.count:,}", anchor="s",
                                       fill=ACCENT, font=value_style, tags=("timeline_value",))
            if y_price is not None:
                if previous:
                    canvas.create_line(*previous, x, y_price, fill=PRICE, width=2)
                canvas.create_oval(x-2, y_price-2, x+2, y_price+2, fill=PRICE, outline="")
                if idx % price_stride == 0:
                    canvas.create_text(x, y_price-3, text=f"{point.average_price:,.0f}", anchor="s",
                                       fill=PRICE, font=value_style, tags=("timeline_value",))
                previous = (x, y_price)
            else:
                previous = None
            stride = max(1, (len(points) + 8) // 9)
            if idx % stride == 0 or (idx == len(points) - 1 and (idx % stride) * step >= 38):
                canvas.create_text(x, h - 9, text=point.month[2:], fill=MUTED, font=(FONT, 8))
        canvas.tag_raise("timeline_value")
        if not any(point.count is not None for point in points):
            canvas.create_text(w/2, h/2, text="선택 기간의 캐시가 없습니다", fill=MUTED, font=(FONT, 10))

    def draw_districts(self):
        canvas = self.comparison
        if canvas is None:
            return
        canvas.delete("all")
        self.district_hitboxes = []
        if not self.stats or canvas.winfo_width() < 100:
            return
        w, h = canvas.winfo_width(), canvas.winfo_height()
        data = self.district_comparison or self.stats.districts
        highest = max((count or 0 for _, count, _ in data), default=0) or 1
        gap = min(39, (h-24) / len(data))
        canvas.create_text(w-9, 9, anchor="e", text="거래 건수 / 평균 평당가", fill=MUTED, font=(FONT, 8))
        for i, (name, count, price) in enumerate(data):
            y = 24 + (i + .5) * gap
            canvas.create_text(8, y, anchor="w", text=name, fill=TEXT, font=(FONT, 9, "bold"))
            from_x, to_x = 8, w-9
            canvas.create_rectangle(from_x, y+9, to_x, y+15, fill=BORDER, outline="")
            if count:
                canvas.create_rectangle(from_x, y+9, from_x + (to_x-from_x)*count/highest, y+15, fill=ACCENT, outline="")
            count_label = f"{count:,}건" if count is not None else "미확인"
            unit = f"{price:,.0f}만원" if price is not None else "—"
            canvas.create_text(w-9, y, anchor="e", text=f"{count_label} · {unit}", fill=TEXT, font=(FONT, 9))
            self.district_hitboxes.append((y-gap/2, y+gap/2, name))

    def select_district_bar(self, event):
        for top, bottom, name in self.district_hitboxes:
            if top <= event.y < bottom:
                self.district.set(ALL if self.district.get() == name else name)
                self.render()
                return
