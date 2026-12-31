#!/usr/bin/env python3
"""
version.py — เวอร์ชันของแอป + "วันที่แก้ไขล่าสุด" ของโค้ดชุดที่กำลังรันอยู่จริง

ใช้ตอบคำถามเดียว: **เครื่องนี้รันโค้ดชุดไหนอยู่** (หลัง deploy บน NAS แล้วสงสัยว่า git pull ติดจริงไหม)
โผล่ 3 ที่: footer ของหน้าเว็บ (เฉพาะ admin ที่ login) · `GET /api/version` (ต้อง login — `/api/health`
สาธารณะแต่ตอบแค่ status ไม่มีเวอร์ชัน) · บรรทัด log ตอนเว็บบูต (`scripts/update.sh` กับ CI ตรวจ commit
จากบรรทัดนี้ผ่าน `docker logs`)

`VERSION` เป็นเลขที่ **ตั้งด้วยมือ** — bump ตอนออกเวอร์ชันใหม่ (semantic: major.minor.patch)
ส่วน commit/วันที่ หามาให้เองตามลำดับนี้ (ตัวแรกที่ได้ผลชนะ):

1. env `APP_COMMIT` / `APP_BUILD_DATE` — ค่าที่ bake เข้า image ตอน `docker build` (Dockerfile ARG→ENV,
   `scripts/update.sh` ส่งค่าจาก git ของ repo บน NAS ให้) **ทางนี้คือทางหลักของเครื่องจริง** เพราะ
   `.git/` ไม่ได้ถูก COPY เข้า image (อยู่ใน .dockerignore) ในคอนเทนเนอร์จึงไม่มี git ให้ถามอยู่แล้ว
2. `git log -1` ของ repo — ใช้ตอนรันจากซอร์สบนเครื่องพัฒนา (มี `.git/` และมีคำสั่ง git)
3. mtime ล่าสุดของไฟล์ใน `app/` — ทางสุดท้ายเมื่อไม่มีทั้งสองอย่าง (เช่น unzip ไฟล์มาวางเฉย ๆ)
   ไม่มี commit ให้อ้าง แต่ยัง**บอกวันที่แก้ไขล่าสุดได้ถูกต้อง** ซึ่งเป็นสิ่งที่ผู้ใช้ถามหาจริง ๆ

ผลลัพธ์ cache ไว้ทั้ง process (เรียกทุก request แต่ไม่ยิง git ซ้ำ) — ค่าพวกนี้เปลี่ยนได้ก็ต่อเมื่อ
โค้ดเปลี่ยน ซึ่งต้องรีสตาร์ทเว็บอยู่แล้ว
"""

import os
import subprocess
from datetime import datetime

# ── เลขเวอร์ชันของแอป — แก้ที่นี่ที่เดียวตอนออกเวอร์ชันใหม่ ──
# 1.0.0 = เวอร์ชันแรกที่เริ่มติดป้ายเวอร์ชัน (ส.ค. 2569) ระบบใช้งานจริงมาก่อนหน้านั้นแล้ว
# 1.0.1 = ปรับหน้าตา footer (ข้อความ "ปรับปรุงล่าสุด" + ป้ายเวอร์ชันเป็นสีเทา ฟอนต์ sans)
# 1.1.0 = อีเมลแจ้งเตือนเป็นหนังสือแจ้งแบบเป็นทางการ + แนบไฟล์ PDF ประกาศมาด้วย (env ใหม่
#         EMAIL_ATTACH_MAX_MB) + ส่งหาผู้รับหลายคนแบบ BCC · ตัวอักษรหน้า /bank/{code} เป็นบันไดเดียวทุกจอ
# 1.1.1 = นาฬิกาบน footer ใช้รูปแบบวันที่ไทยชุดเดียวกับ "ปรับปรุงล่าสุด" (เดิมเป็น toLocaleString)
# 1.1.2 = BBL: เพิ่ม OCR variant ที่ 5 (median filter + 500dpi) กู้ค่าที่อ่านไม่ได้ในไฟล์สแกน 1 บิต
#         ครบทั้ง 8 ช่อง (ประกาศ 24/29 ก.ค. และ 4 ก.ย. 2568) — ไม่ต้องกรอกมืออีก
# 1.1.3 = /bank/{code} ช่วงแท็บเล็ต: ตัวเลข KPI/หัวการ์ด/แถวผลิตภัณฑ์ที่ยืมคลาสมาจากหน้าภาพรวม และ
#         ข้อความในกราฟ SVG ย่อตามบันไดขนาดตัวอักษรของหน้าแล้ว (เดิมค้างขนาดเดสก์ท็อปจนดูโดด)
# 1.1.4 = log บอกได้แล้วว่าปัญหาเกิดกับประกาศฉบับไหน: ทุกบรรทัดมีแท็ก [CODE] [YYYY-MM-DD] + สรุปท้ายรอบ
#         ว่าฉบับไหนอ่านไม่ครบ (ทุกธนาคาร) · BBL: ตัดเสียงรบกวนจากการไล่ OCR variant ออกจากระดับ ERROR
#         และปฏิเสธค่าที่ OCR อ่านหลักเกิน/หลุดหาย (>5.00 หรือ 0.00) กู้ประกาศ 30 ก.ค. 2568 ได้เอง
# 1.1.5 = responsive ทั้งเว็บ (ตรวจ 190 เคส = 10 หน้า × 19 ขนาดจอ ด้วย WebKit): กัน Safari บน iOS
#         ขยายตัวอักษรเองตอนหมุนแนวนอน (-webkit-text-size-adjust) · footer ไม่จมใต้แถบเมนูล่างอีก
#         (ที่จองไว้เดิมอยู่ผิด element ทำให้ป้ายเวอร์ชัน/ปรับปรุงล่าสุดถูกทับ 100% ทุกหน้า) ·
#         เมนูบนไม่ตกสองบรรทัดบน iPhone แนวนอน/iPad แนวตั้ง (ซ่อน subtitle ตั้งแต่ ≤1080) ·
#         กล่องความสูงคงที่ (กราฟ/log/แผงอีเมล) ย่อบนจอเตี้ยด้วย @media (max-height: 500px)
# 1.1.6 = deploy: update.sh สั่งหยุดคอนเทนเนอร์ผ่าน API ของ DSM (synowebapi) ก่อน recreate — DSM เลิกส่ง
#         "Container checkrate stopped unexpectedly" ทุกครั้งที่อัปเดต โดยยังเก็บแจ้งเตือนของเคสที่
#         คอนเทนเนอร์ตายเองจริงไว้ครบ (ต้องตั้งกฎ sudo หนึ่งบรรทัดบน NAS — ดู DEPLOY.md)
# 1.1.7 = ถอนวิธีของ 1.1.6 ออก (update.sh กลับเป็นพฤติกรรมเดิมทุกบรรทัด) — Container Manager แปลชื่อ
#         คอนเทนเนอร์เป็น container ID จากฐานข้อมูลของตัวเอง และไม่ sync ให้เองถ้าไม่มีคนเปิดหน้า
#         Container Manager ขณะที่ compose สร้าง ID ใหม่ทุกครั้งที่ recreate → ยิงจาก Task Scheduler
#         ได้ "No such container" ทุกรอบ · ทางแก้จริงคือปิด event แจ้งเตือนใน DSM (ไม่ต้องแตะโค้ด)
#         ผลที่วัดได้ทั้งชุด + สองข้อที่ไม่ใช่เหตุผล บันทึกไว้ใน DEPLOY.md แล้ว
# 1.2.0 = อีเมล error เรื่องเดิมส่งไม่เกิน ERROR_EMAIL_MAX_REPEATS ฉบับ (env ใหม่ ค่าเริ่มต้น 2) + ไฟล์ที่มีในระบบ
#         แล้วไม่นับเป็น error แม้อ่านวันที่ไม่ได้ (BAY ส่ง error ทุกวันทั้งที่อัปโหลดเองแล้ว) + แถบ/ป้าย
#         "ตรวจสอบล้มเหลว N วัน" บนหน้า / และ /bank/{code}
# 1.2.1 = หน้า /logs ไม่ว่างหลัง login อีก: monitor เป็นโปรเซสเดียวที่หมุนไฟล์ log (ตามวันปฏิทิน) ส่วนเว็บเขียน
#         ต่อท้ายอย่างเดียว (เดิมการส่งอีเมล OTP ทำให้เว็บหมุนไฟล์ ย้าย log รอบเช้าไปไฟล์เก่า) + /logs เติมจาก
#         ไฟล์ที่หมุนล่าสุดเมื่อไฟล์ปัจจุบันยังสั้น
# 1.2.2 = BBL: รองรับเว็บใหม่ (ลิงก์ /content/dam/ · ย้อนหลังอยู่ใน fragment) + resolver ที่หาลิงก์ไม่เจอได้อีเมล
#         error แทน no_update เงียบ ๆ (ResolveError · BBL/BAY/KTB) + อีเมล [CODE ERROR] ส่งถึง ADMIN_EMAILS เท่านั้น
#         + curl ได้ข้อมูลที่ไม่ใช่ PDF → ลอง impersonate ต่อเสมอ (เว็บใหม่ BBL ตอบ curl ธรรมดา 0 ไบต์)
#         + หมุนไฟล์ log รายสัปดาห์ (จันทร์-อาทิตย์) แทนรายวัน หน้า /logs เห็นทั้งสัปดาห์ · ลบไฟล์เก่าตามอายุ 90 วัน
#   1.2.3 BBL: สแกน 1 บิตทำให้ OCR อ่านเลขข้อหัวหมวด "9. ประจำ" เป็น "อ ." — ตัดขยะนั้นก่อนเทียบ skeleton (ประกาศ 19 พ.ย. 2569)
#   1.2.4 backfill เซฟ parse cache ระหว่างรอบ (ทุก 5 ไฟล์ที่อ่านใหม่ · merge กับ cache เดิม) — ถูกฆ่ากลางคันแล้วผล OCR ไม่หายหมด
#   1.2.5 อีเมลแจ้งประกาศใหม่ของ BBL เตือนให้เทียบ PDF ซ้ำเมื่อไฟล์สแกนเป็นขาว-ดำ 1 บิต/ความละเอียดต่ำ (hook scan_notice)
#   1.2.6 ความปลอดภัย: ปิด /docs /redoc /openapi.json (เปิดด้วย ENABLE_DOCS=1) · /api/health ตอบแค่ status · /api/version ต้อง login · footer โชว์เวอร์ชันเฉพาะ admin
#   1.2.7 BAY: เว็บกรุงศรีเปลี่ยนลิงก์ประกาศจาก getmedia/ เป็น getContentAsset/ — resolver/discover-year กลับมาหาลิงก์เจอ
#   1.3.0 อีเมลแจ้งประกาศใหม่ส่งในวันที่มีผล — ฉบับล่วงหน้าค้างไว้ใน <code>_pending_email.json (ทุกธนาคาร) · หน้าเว็บแสดงเฉพาะประกาศที่ถึงวันมีผลแล้ว
# 1.3.1 = deploy: update.sh รอ Docker พร้อมก่อนเริ่ม — เดิม task ที่รันตอน NAS บูตล้มด้วย "build ไม่สำเร็จ"
#         แล้วส่งอีเมล error เกือบทุกเช้า · อัปเดตสำเร็จจบด้วยรหัส 10 ให้ DSM ส่งเมลเฉพาะวันที่มีการอัปเดต
VERSION = "1.3.1"

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(APP_DIR)          # .../CheckRate

_cache: dict | None = None


def _git(*args: str) -> str | None:
    """รัน git ใน PROJECT_ROOT — คืน None ถ้าไม่มี git / ไม่ใช่ repo / ช้าเกิน 5 วิ

    `safe.directory` ตั้งไว้เหมือนใน scripts/update.sh: บน NAS ไฟล์ repo เป็นของผู้ใช้คนหนึ่ง
    แต่ process อาจรันด้วย uid อื่น (PUID/PGID) git จะปฏิเสธด้วย "dubious ownership"
    """
    try:
        p = subprocess.run(
            ["git", "-c", f"safe.directory={PROJECT_ROOT}", "-C", PROJECT_ROOT, *args],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = (p.stdout or "").strip()
    return out if p.returncode == 0 and out else None


def _from_env() -> dict | None:
    """ค่าที่ bake เข้า image ตอน build — ต้องมี commit อย่างน้อย ไม่งั้นถือว่าไม่ได้ตั้ง"""
    commit = (os.environ.get("APP_COMMIT") or "").strip()
    if not commit:
        return None
    return {
        "commit": commit[:12],
        "date": (os.environ.get("APP_BUILD_DATE") or "").strip() or None,
        "dirty": False,
        "source": "build",
    }


def _from_git() -> dict | None:
    commit = _git("rev-parse", "--short=8", "HEAD")
    if not commit:
        return None
    return {
        "commit": commit,
        "date": _git("log", "-1", "--format=%cI"),
        # ไฟล์ที่แก้ค้างไว้ยังไม่ commit — เห็นบน footer ตอน dev ว่าที่รันอยู่ไม่ตรงกับ commit ไหนเป๊ะ ๆ
        "dirty": bool(_git("status", "--porcelain")),
        "source": "git",
    }


def _from_mtime() -> dict:
    """วันที่แก้ไขล่าสุดของซอร์สใน app/ — ทางสุดท้ายเมื่อไม่มีทั้ง env และ git"""
    newest = 0.0
    for root, dirs, files in os.walk(APP_DIR):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if f.endswith(".pyc"):
                continue
            try:
                newest = max(newest, os.path.getmtime(os.path.join(root, f)))
            except OSError:
                continue
    date = datetime.fromtimestamp(newest).isoformat(timespec="seconds") if newest else None
    return {"commit": "", "date": date, "dirty": False, "source": "mtime"}


def build_info(refresh: bool = False) -> dict:
    """{version, commit, date, dirty, source, label} — cache ทั้ง process (refresh=True เพื่อทดสอบ)

    `date` เป็น ISO string (หรือ None) ให้ template ส่งต่อเข้า filter `thai_datetime` ได้ตรง ๆ
    `label` = สตริงพร้อมแสดง/พร้อม log เช่น `v1.0.0 (a437a07)` — ที่เดียวที่ประกอบรูปแบบนี้
    """
    global _cache
    if _cache is None or refresh:
        info = _from_env() or _from_git() or _from_mtime()
        label = f"v{VERSION}"
        if info["commit"]:
            label += f" ({info['commit']})"
        if info["dirty"]:
            label += " +แก้ค้าง"
        _cache = {"version": VERSION, "label": label, **info}
    return _cache


if __name__ == "__main__":   # python -m app.version — ใช้ตรวจเร็ว ๆ ว่าเครื่องนี้รันโค้ดชุดไหน
    for k, v in build_info().items():
        print(f"{k:8} {v}")
