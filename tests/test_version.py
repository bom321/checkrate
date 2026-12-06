"""
test_version.py — ป้ายเวอร์ชัน (app/version.py) ที่ใช้ตอบว่า "เครื่องนี้รันโค้ดชุดไหนอยู่"

จุดที่ต้องไม่พังคือลำดับการหาค่า: env ที่ bake ตอน build ต้องชนะ git เสมอ เพราะในคอนเทนเนอร์จริง
ไม่มี `.git/` ให้ถาม (อยู่ใน .dockerignore) — ถ้าลำดับสลับ คนดู footer จะเห็น commit ของเครื่องที่ build
แทนที่จะเป็นของโค้ดใน image (หรือไม่เห็นอะไรเลย)
"""
import pytest

from app import version


@pytest.fixture(autouse=True)
def clear_cache():
    version.build_info(refresh=True)
    yield
    version._cache = None


def test_env_ชนะ_git(monkeypatch):
    monkeypatch.setenv("APP_COMMIT", "deadbeef1234567")
    monkeypatch.setenv("APP_BUILD_DATE", "2026-08-02T09:15:00+07:00")
    info = version.build_info(refresh=True)
    assert info["source"] == "build"
    assert info["commit"] == "deadbeef1234"          # ตัดเหลือ 12 ตัว
    assert info["date"] == "2026-08-02T09:15:00+07:00"
    assert info["label"] == f"v{version.VERSION} (deadbeef1234)"


def test_ไม่มี_env_ถอยไปใช้_git_หรือ_mtime(monkeypatch):
    monkeypatch.delenv("APP_COMMIT", raising=False)
    monkeypatch.delenv("APP_BUILD_DATE", raising=False)
    info = version.build_info(refresh=True)
    assert info["source"] in ("git", "mtime")
    assert info["version"] == version.VERSION
    assert info["date"]                              # ต้องบอกวันที่แก้ไขล่าสุดได้เสมอ


def test_mtime_เป็นทางสุดท้ายเมื่อ_git_ใช้ไม่ได้(monkeypatch):
    monkeypatch.delenv("APP_COMMIT", raising=False)
    monkeypatch.setattr(version, "_git", lambda *a: None)
    info = version.build_info(refresh=True)
    assert info["source"] == "mtime"
    assert info["commit"] == ""
    assert info["label"] == f"v{version.VERSION}"


def test_api_version_ต้อง_login(client, admin_client):
    # client กับ admin_client ใช้ instance เดียวกัน — ทดสอบแบบไม่ login ด้วย client ใหม่
    from fastapi.testclient import TestClient
    assert TestClient(client.app).get("/api/version").status_code == 401
    v = admin_client.get("/api/version").json()
    assert v["version"] == version.VERSION
    assert set(v) >= {"version", "commit", "date", "dirty", "source", "label"}


def test_health_ไม่รั่วข้อมูล(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_docs_ปิดเป็นค่าเริ่มต้น(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_docs_เปิดได้ด้วย_ENABLE_DOCS():
    from app.web.main import _docs_enabled
    assert _docs_enabled({}) is False
    assert _docs_enabled({"ENABLE_DOCS": "1"}) is True


def test_footer_ซ่อนเวอร์ชันจากคนทั่วไป(client):
    from fastapi.testclient import TestClient
    anon = TestClient(client.app)
    for path in ("/", "/login"):
        html = anon.get(path).text
        assert f"v{version.VERSION}" not in html
        assert "ปรับปรุงล่าสุด" not in html
        assert "ver-pill" not in html


def test_footer_แสดงเวอร์ชันให้_admin(admin_client):
    html = admin_client.get("/").text
    assert f"v{version.VERSION}" in html
    assert "ปรับปรุงล่าสุด" in html
