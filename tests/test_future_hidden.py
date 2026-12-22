"""หน้าเว็บแสดงเฉพาะประกาศที่ถึงวันมีผลแล้ว — ฉบับล่วงหน้ายังอยู่ใน CSV/หน้ากรอกค่าเอง"""
from datetime import date

from app.monitor import common
from app.web import data_access as da


def test_future_rows_hidden_until_effective(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_DIR", str(tmp_path))
    (tmp_path / "bay_deposit_rate.csv").write_text(
        "effective_date,a\n2026-12-01,0.60\n2027-01-21,0.50\n", encoding="utf-8-sig")
    pdf_dir = tmp_path / "pdfs" / "BAY"
    pdf_dir.mkdir(parents=True)
    for d in ("2026-12-01", "2027-01-21"):
        (pdf_dir / f"bay_deposit_{d}.pdf").write_bytes(b"%PDF")

    def shown():
        return ([r["effective_date"] for r in da.read_history("BAY")],
                [f["date"] for g in da.list_pdfs_by_year("BAY") for f in g["files"]])

    monkeypatch.setattr(da, "_today", lambda: date(2027, 1, 20))
    assert shown() == (["2026-12-01"], ["2026-12-01"])
    assert da.latest_two_rows("BAY")[0]["effective_date"] == "2026-12-01"
    assert len(da.read_history("BAY", include_future=True)) == 2

    monkeypatch.setattr(da, "_today", lambda: date(2027, 1, 21))
    assert shown() == (["2026-12-01", "2027-01-21"], ["2027-01-21", "2026-12-01"])
