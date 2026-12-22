"""อีเมลประกาศใหม่ส่งใน "วันที่มีผล" — ฉบับล่วงหน้าบันทึกทันทีแต่ค้างอีเมลไว้ (ไม่ยิงเน็ต/SMTP จริง)"""
import pytest

from app.monitor import common, rate_monitor

BANK = {"code": "BAY", "name": "กรุงศรี", "referer": "",
        "rate_targets": [{"key": "a", "label": "อัตรา ก"}]}


@pytest.fixture
def run(tmp_path, monkeypatch):
    """คืน (go, sent) — go(วันนี้, วันมีผลของประกาศบนเว็บ) รัน run_bank หนึ่งรอบ"""
    monkeypatch.setattr(common, "OUTPUT_DIR", str(tmp_path))
    state, sent = {"ok": True}, []
    monkeypatch.setattr(rate_monitor.banks, "resolve_latest_url", lambda bank: "https://x/a.pdf")
    monkeypatch.setattr(rate_monitor.banks, "effective_date", lambda pdf, bank: state["eff"])
    monkeypatch.setattr(rate_monitor.banks, "extract_rates", lambda pdf, bank: {"a": 0.5})
    monkeypatch.setattr(rate_monitor.banks, "scan_notice", lambda pdf, bank: None)
    monkeypatch.setattr(rate_monitor, "download_pdf", lambda *a, **k: b"%PDF x")
    monkeypatch.setattr(rate_monitor, "initialize_if_needed", lambda *a: None)
    monkeypatch.setattr(rate_monitor, "ensure_prev_pdf_exists", lambda *a: None)

    def fake_send(subject, html, **kw):
        sent.append((subject, kw.get("attachments")))
        return state["ok"]
    monkeypatch.setattr(rate_monitor, "send_email", fake_send)

    def go(today, eff, ok=True):
        state.update(eff=eff, ok=ok)
        monkeypatch.setattr(rate_monitor, "_today", lambda: today)
        rate_monitor.run_bank(BANK)

    return go, sent


def test_future_announcement_waits_for_effective_date(run):
    go, sent = run
    go("2026-12-22", "2027-01-21")
    go("2027-01-20", "2027-01-21")
    assert sent == []
    go("2027-01-21", "2027-01-21")
    assert len(sent) == 1
    assert sent[0][0].startswith("[BAY]") and "2027-01-21" in sent[0][0]
    assert sent[0][1] == [("bay_deposit_2027-01-21.pdf", b"%PDF x")]
    go("2027-01-22", "2027-01-21")
    assert len(sent) == 1


def test_already_effective_sends_immediately(run):
    go, sent = run
    go("2026-12-22", "2026-12-01")
    assert len(sent) == 1


def test_failed_send_is_retried_next_run(run):
    go, sent = run
    go("2026-12-22", "2027-01-21")
    go("2027-01-21", "2027-01-21", ok=False)
    go("2027-01-22", "2027-01-21")
    go("2027-01-23", "2027-01-21")
    assert len(sent) == 2
