"""Search and browse apartment complexes from the local transaction index."""

from dataclasses import dataclass
import re
import tkinter as tk
from tkinter import ttk
import unicodedata

from trade_dashboard import ACCENT, BG, BORDER, CARD, COMPLEX_FIELDS, FONT, MUTED, TEXT, cancelled_trade_mask, complex_value


ALL_FILTER = "전체"
PAGE_SIZE = 9


@dataclass(frozen=True)
class ComplexCard:
    key: tuple[str, ...]
    record: dict
    count: int
    address: str


def search_key(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def build_catalog(rows):
    if rows.empty:
        return []
    source = rows.copy()
    for field in COMPLEX_FIELDS:
        source[field] = source[field].map(complex_value)
    source = source.loc[source["아파트명"].ne("")].sort_values("거래일", ascending=False, kind="stable")
    source["유효"] = ~cancelled_trade_mask(source)
    cards = []
    for key, group in source.groupby(list(COMPLEX_FIELDS), sort=False):
        record = group.iloc[0].to_dict()
        road = complex_value(record.get("도로명"))
        number = complex_value(record.get("도로명본번"))
        sub = complex_value(record.get("도로명부번"))
        address = " ".join(filter(None, (key[0], key[1], key[3])))
        if road and number:
            address = f"{key[0]} {road} {number}" + (f"-{sub}" if sub not in ("", "0") else "")
        cards.append(ComplexCard(key, record, int(group["유효"].sum()), address))
    return sorted(cards, key=lambda card: (card.count, card.record["거래일"]), reverse=True)


def find_complexes(catalog, query, district, dong, verified_addresses):
    needle = search_key(query)
    road_query = bool(re.search(r"(?:로|길)\d", needle)) and needle[-1:].isdigit()
    matches = []
    for card in catalog:
        if (district != ALL_FILTER and card.key[0] != district) or (dong != ALL_FILTER and card.key[1] != dong):
            continue
        address = verified_addresses.get(card.key, card.address)
        searchable = search_key(" ".join((*card.key, address)))
        if road_query:
            found = re.search(re.escape(needle) + r"(?![\d-])", search_key(address))
        else:
            found = needle in searchable
        if found:
            matches.append(card)
    return matches


class ApartmentSearch:
    def __init__(self, parent, rows, districts, lookup_addresses, open_detail, open_trade_search):
        self.window = tk.Toplevel(parent)
        self.window.title("광주 아파트 검색")
        self.window.geometry("1110x720")
        self.window.minsize(940, 650)
        self.window.configure(bg=BG)
        self.catalog = build_catalog(rows)
        self.districts = tuple(districts)
        self.lookup_addresses = lookup_addresses
        self.open_detail = open_detail
        self.open_trade_search = open_trade_search
        self.selected_district = self.selected_dong = ALL_FILTER
        self.query = ""
        self.addresses = {}
        self.page = 0
        self.matches = []
        self.create_widgets()
        self.render()

    def label(self, parent, value, *, size=10, color=TEXT, bold=False, bg=BG, **options):
        return tk.Label(parent, text=value, bg=bg, fg=color,
                        font=(FONT, size, "bold" if bold else "normal"), **options)

    def chip(self, parent, text, selected, command):
        return tk.Button(parent, text=text, command=command, relief="flat", bd=0, padx=12, pady=4,
                         bg=ACCENT if selected else CARD, fg=BG if selected else TEXT,
                         activebackground=ACCENT, activeforeground=BG, font=(FONT, 10), cursor="hand2")

    def create_widgets(self):
        body = tk.Frame(self.window, bg=BG, padx=22, pady=14)
        body.pack(fill="both", expand=True)
        heading = tk.Frame(body, bg=BG)
        heading.pack(fill="x")
        self.label(heading, "광주 아파트 실거래가 검색", size=22, bold=True).pack(side="left")
        ttk.Button(heading, text="주소·거래 조회", command=self.open_trade_search).pack(side="right")
        search = tk.Frame(body, bg=BORDER, padx=1, pady=1, highlightthickness=1, highlightbackground=ACCENT)
        search.pack(fill="x", pady=(13, 4))
        self.keyword = tk.Entry(
            search, bg=CARD, fg=TEXT, insertbackground=TEXT, borderwidth=0,
            highlightthickness=0, font=(FONT, 13),
        )
        self.keyword.pack(side="left", fill="x", expand=True, padx=10, ipady=8)
        self.keyword.bind("<Return>", self.search)
        self.chip(search, "검색", True, self.search).pack(side="right", padx=4, pady=4)
        self.label(body, "아파트명, 법정동, 도로명 주소로 검색", color=MUTED).pack(anchor="w", pady=(0, 7))
        self.district_row = tk.Frame(body, bg=BG)
        self.district_row.pack(fill="x", pady=3)
        self.dong_row = tk.Frame(body, bg=BG)
        self.dong_row.pack(fill="x", pady=3)
        self.title = self.label(body, "", size=14, bold=True)
        self.title.pack(anchor="w", pady=(10, 6))
        self.grid = tk.Frame(body, bg=BG)
        self.grid.pack(fill="both", expand=True)
        for column in range(3):
            self.grid.columnconfigure(column, weight=1, uniform="complex")
            self.grid.rowconfigure(column, weight=1, uniform="complex")
        footer = tk.Frame(body, bg=BG)
        footer.pack(fill="x", pady=(8, 0))
        self.page_label = self.label(footer, "", color=MUTED)
        self.page_label.pack(side="left")
        self.next_button = ttk.Button(footer, text="다음", command=lambda: self.change_page(1))
        self.previous_button = ttk.Button(footer, text="이전", command=lambda: self.change_page(-1))
        self.keyword.focus_set()

    def update_catalog(self, rows):
        self.catalog = build_catalog(rows)
        self.page = 0
        self.render()

    def search(self, event=None):
        self.query = self.keyword.get().strip()
        self.addresses = self.lookup_addresses(self.query) if self.query else {}
        self.page = 0
        self.render()

    def select_district(self, district):
        self.selected_district, self.selected_dong = district, ALL_FILTER
        self.page = 0
        self.render()

    def select_dong(self, dong):
        self.selected_dong = dong
        self.page = 0
        self.render()

    def change_page(self, offset):
        self.page += offset
        self.render_results()

    def render(self):
        for widget in (*self.district_row.winfo_children(), *self.dong_row.winfo_children()):
            widget.destroy()
        self.label(self.district_row, "자치구", width=10, anchor="w").pack(side="left")
        for district in (ALL_FILTER, *self.districts):
            self.chip(self.district_row, district, district == self.selected_district,
                      lambda value=district: self.select_district(value)).pack(side="left", padx=(0, 6))
        dongs = {}
        for card in self.catalog:
            district, dong = card.key[:2]
            if dong and self.selected_district in (ALL_FILTER, district):
                dongs[dong] = dongs.get(dong, 0) + card.count
        quick_dongs = sorted(dongs, key=lambda value: (-dongs[value], value))[:5]
        if self.selected_dong in dongs and self.selected_dong not in quick_dongs:
            quick_dongs = [self.selected_dong, *quick_dongs[:4]]
        self.label(self.dong_row, "법정동", width=10, anchor="w").pack(side="left")
        for dong in (ALL_FILTER, *quick_dongs):
            self.chip(self.dong_row, dong, dong == self.selected_dong,
                      lambda value=dong: self.select_dong(value)).pack(side="left", padx=(0, 6))
        if len(dongs) > len(quick_dongs):
            more = ttk.Combobox(self.dong_row, values=sorted(dongs), width=12, state="readonly")
            more.set(self.selected_dong if self.selected_dong not in (ALL_FILTER, *quick_dongs) else "동 선택")
            more.bind("<<ComboboxSelected>>", lambda event: self.select_dong(more.get()))
            more.pack(side="left")
        self.matches = find_complexes(self.catalog, self.query, self.selected_district, self.selected_dong, self.addresses)
        self.render_results()

    def render_results(self):
        for widget in self.grid.winfo_children():
            widget.destroy()
        self.title.configure(text="검색 결과" if self.query else "거래 많은 단지")
        end = (self.page+1)*PAGE_SIZE
        for i, item in enumerate(self.matches[end-PAGE_SIZE:end]):
            panel = tk.Frame(self.grid, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=7)
            panel.grid(row=i//3, column=i%3, sticky="nsew", padx=4, pady=3)
            address = self.addresses.get(item.key, item.address)
            title = tk.Button(
                panel, text=item.key[2], command=lambda card=item: self.open_detail(card.record),
                bg=CARD, fg=TEXT, activebackground=BORDER, activeforeground=ACCENT, anchor="w",
                justify="left", relief="flat", bd=0, font=(FONT, 12, "bold"), wraplength=265, cursor="hand2",
            )
            title.pack(fill="x")
            place = self.label(panel, address, size=9, bg=CARD, color=MUTED, anchor="w", wraplength=265, justify="left")
            place.pack(fill="x")
            count = self.label(panel, f"유효 거래 {item.count:,}건", size=9, bg=CARD, color=ACCENT, anchor="w")
            count.pack(fill="x", pady=(3, 0))
            for target in (panel, place, count):
                target.bind("<Button-1>", lambda event, card=item: self.open_detail(card.record))
        if not self.matches:
            self.label(self.grid, "저장된 거래에서 일치하는 단지가 없습니다.", color=MUTED).grid(
                row=0, column=0, columnspan=3, sticky="w", padx=10
            )
        total = len(self.matches)
        start = end-PAGE_SIZE+1
        self.page_label.configure(text=f"{total:,}개 단지 · {start:,}–{min(end,total):,}번째" if total else "0개 단지")
        if total > PAGE_SIZE:
            self.next_button.pack(side="right")
            self.previous_button.pack(side="right", padx=(0, 6))
            self.previous_button.state(["!disabled" if self.page else "disabled"])
            self.next_button.state(["!disabled" if end < total else "disabled"])
        else:
            self.previous_button.pack_forget()
            self.next_button.pack_forget()
