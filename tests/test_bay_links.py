"""ลิงก์ประกาศบนหน้า deposit rates ของกรุงศรี — ธ.ค. 2569 เว็บเปลี่ยนจาก getmedia/ เป็น getContentAsset/"""
from app.monitor.banks import bay

_ENV = "dfc3d011-8f63-43f6-9ed8-4b444333a1d0"


def test_links_getcontentasset():
    # GUID ตัวแรกขึ้นต้นด้วยเลข 8 ตัว — ต้องไม่ถูกอ่านเป็นวันที่แทนชื่อไฟล์
    guid = "81612195-bd9c-4709-a2a2-15e79f656e3a"
    path = f"/getContentAsset/{guid}/{_ENV}/deposit-rates-24072026-th.pdf"
    logo = f"/getContentAsset/164850f7-e068-415a-b7d6-2a34bf71f595/{_ENV}/logo-krungsri.jpg"
    html = (f"<div onclick=\"window.open('{path}?language=th&amp;kic_inline=1')\">"
            f"<img src=\"{logo}\">")

    assert bay._links_in_html(html) == [
        (f"https://www.krungsri.com{path}?language=th&kic_inline=1", "2026-07-24")
    ]


def test_links_getmedia_เดิมยังใช้ได้():
    path = "/getmedia/a0324635-ea30-46cb-a721-bde1326b0970/Deposit-Rates-01122569-th"
    assert bay._links_in_html(f'<a href="{path}">') == [
        (f"https://www.krungsri.com{path}", "2026-12-01")
    ]
