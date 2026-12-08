"""Run the Tkinter portfolio demo with synthetic data and no network access."""

import argparse
from datetime import datetime
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import gwangju_trade_search as trade
from apartment_complex_info import ComplexInfo


def run_demo(verify, screenshots):
    with TemporaryDirectory(prefix="gwangju-demo-") as folder:
        previous = Path.cwd()
        os.chdir(folder)
        try:
            show_demo(verify, screenshots)
        finally:
            os.chdir(previous)


def show_demo(verify, screenshots):
    building = Path("demo-building.txt")
    fields = [""] * 27
    fields[:4] = ["2914010100", "광주광역시", "서구", "시연동"]
    fields[8:14] = ["291400000000", "시연로", "0", "10", "0", "시연아파트"]
    fields[15] = "DEMO-1"
    fields[26] = "1"
    building.write_text("|".join(fields), encoding="utf-8")
    assert trade.import_gwangju_road_txt_to_db(str(building)) == 1

    ym = datetime.now().strftime("%Y%m")
    shared = (
        f"<dealYear>{ym[:4]}</dealYear><dealMonth>{ym[4:]}</dealMonth>"
        "<aptNm>시연아파트</aptNm><umdNm>시연동</umdNm><roadNm>시연로</roadNm>"
        "<roadNmBonbun>10</roadNmBonbun><roadNmBubun>0</roadNmBubun>"
        "<excluUseAr>84.95</excluUseAr><floor>8</floor><sggCd>12240</sggCd>"
    )
    xml = (
        "<response><header><resultCode>00</resultCode></header><body><items>"
        f"<item>{shared}<dealDay>1</dealDay><dealAmount>50,000</dealAmount></item>"
        f"<item>{shared}<dealDay>2</dealDay><dealAmount>51,000</dealAmount>"
        "<cdealType>O</cdealType></item></items><pageNo>1</pageNo><numOfRows>1000</numOfRows><totalCount>2</totalCount></body></response>"
    )
    response = Mock(status_code=200, text=xml)
    root = trade.tk.Tk()
    if screenshots is None:
        root.withdraw()
    try:
        root.geometry(f"{min(1400, root.winfo_screenwidth() - 42)}x{min(850, root.winfo_screenheight() - 100)}+18+20")
        app = trade.GwangjuTradeSearchApp(root)
        root.protocol("WM_DELETE_WINDOW", root.quit)
        root.title("광주 아파트 실거래가 조회 | 오프라인 데모 · 합성 데이터")
        app.entry_api_key.delete(0, trade.tk.END)
        app.entry_api_key.insert(0, "offline-demo")
        app.combo_months.set("1")
        root.update()

        def capture(name, window=root):
            if screenshots is None:
                return
            from PIL import ImageGrab
            window.attributes("-topmost", True)
            root.update()
            root.after(250)
            root.update()
            x, y = window.winfo_rootx(), window.winfo_rooty()
            ImageGrab.grab(bbox=(x, y, x + window.winfo_width(), y + window.winfo_height())).save(screenshots / name)
            window.attributes("-topmost", False)

        capture("01-app.png")
        with patch.object(trade.requests, "get", return_value=response) as api:
            app.entry_keyword.insert(0, "시연로 10")
            app.run_address_search()
            rows = app.tree_addr.get_children()
            assert len(rows) == 1
            app.tree_addr.selection_set(rows[0])
            app.on_select_address(None)
            capture("02-address.png")
            app.run_trade_search()
            assert len(app.tree_trade.get_children()) == 2
            assert api.call_count == 1
            assert api.call_args.kwargs["params"]["LAWD_CD"] == "12240"
            assert api.call_args.kwargs["params"]["DEAL_YMD"] == ym
            app.run_trade_search()
            assert api.call_count == 1
            assert app.last_cache_info["cached_months"] == [ym]
            assert trade.get_api_usage_info()["used"] == 1
            capture("03-trades.png")

            if verify:
                target = Path("demo-result.xlsx").resolve()
                with patch.object(trade.filedialog, "asksaveasfilename", return_value=str(target)), patch.object(trade.messagebox, "showinfo"):
                    app.save_trade_excel()
                result = pd.read_excel(target)
                assert list(result["거래금액_만원"]) == [51000, 50000]
                assert list(result["해제여부"].dropna()) == ["O"]
                print("PASS: address import/search, XML, filter, cache, API counter, cancellation and XLSX")

        demo_dashboard(root, ym, xml, verify, capture, capture_detail=screenshots is not None)
    finally:
        root.destroy()


def demo_dashboard(root, ym, xml, verify, capture, *, capture_detail):
    month = pd.Period(ym, freq="M")
    for offset, amount in ((1, "49,000"), (2, "48,000"), (3, "47,000")):
        previous = month - offset
        old_xml = xml.replace(f"<dealYear>{month.year}</dealYear>", f"<dealYear>{previous.year}</dealYear>")
        old_xml = old_xml.replace(f"<dealMonth>{ym[4:]}</dealMonth>", f"<dealMonth>{previous.month}</dealMonth>")
        rows, *_ = trade.parse_molit_xml(old_xml.replace("50,000", amount))
        trade.save_trade_month_cache("12240", previous.strftime("%Y%m"), rows[:1])

    # All service responses and identifiers in this portfolio demo are synthetic.
    trade.save_apartment_service_keys("offline-demo", "offline-demo")
    profile = ComplexInfo(
        code="DEMO-1", name="시연아파트", address="광주광역시 서구 시연로 10",
        households=320, buildings=4, approval_date="2019-05-10", heating="개별난방", parking=400,
    )
    root.withdraw()
    window = trade.tk.Toplevel(root)
    window.withdraw()
    window.protocol("WM_DELETE_WINDOW", root.quit)
    with patch.object(trade, "find_complex_info", return_value=profile):
        app = trade.DashboardApplication(window, auto_refresh=False)
        window.title("광주 실거래가 대시보드 | 합성 오프라인 데모")
        home = app.home
        if verify:
            assert home.start.get() == str(max(month - 11, pd.Period("2025-01")))
            assert home.preset.get() == "12"
            baseline = home.stats.total
            home.size_checks["25평"].set(True)
            home.change_sizes()
            assert home.stats.total == 0
            home.clear_apartment()
            assert home.stats.total == baseline
            assert "통상 평형" in home.table["columns"]
        window.deiconify()
        root.update()
        capture("04-dashboard.png", window)

        if not verify and not capture_detail:
            root.mainloop()
            return

        rank = home.ranking_table.get_children()[0]
        home.ranking_table.selection_set(rank)
        detail = home.open_ranked_complex(Mock(type=trade.tk.EventType.KeyPress))
        deadline = monotonic() + 8
        while detail.master_cards[0][0].cget("text") == "—" and monotonic() < deadline:
            root.update()
            sleep(.025)
        assert detail.master_cards[0][0].cget("text") == "320세대"
        detail.area_chips["84.95"].invoke()
        detail.master_label.configure(text="합성 오프라인 데모용 단지 기본정보")
        root.update()
        assert detail.series_stats.total == home.stats.total
        capture("05-complex-detail.png", detail.window)
        if verify:
            print("PASS: dashboard, district ranking, detail navigation, area filter and simulated complex profile")
        else:
            detail.window.destroy()
            root.mainloop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--screenshots", type=Path, help="Output directory (requires Pillow and a visible desktop)")
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots = args.screenshots.resolve()
        args.screenshots.mkdir(parents=True, exist_ok=True)
    run_demo(args.verify, args.screenshots)


