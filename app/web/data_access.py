#!/usr/bin/env python3
"""
data_access.py — ชั้นอ่านข้อมูลสำหรับเว็บ Dashboard

อ่าน config / CSV / PDF / log / result / settings จาก DATA_DIR (env เดียวกับ monitor)
ออกแบบให้ **ทนไฟล์หาย** — ธนาคารที่ยังไม่มี CSV/PDF จะไม่ทำให้เว็บพัง
ใช้ helper ร่วมจาก app.monitor.common เพื่อไม่ให้ path/logic ซ้ำซ้อน
"""

import os, csv, json, re, secrets, threading
from datetime import datetime

from ..monitor import common
from ..monitor import banks as monitor_banks

DATA_DIR = common.OUTPUT_DIR
LOG_PATH = common.LOG_PATH


# ─────────────────────────── Config / banks ───────────────────────────
def load_banks() -> list[dict]:
    """คืน bank ทั้งหมด (รวมที่ disabled). ทนกรณีไฟล์หาย → []"""
    try:
        return common.load_config(enabled_only=False)
    except FileNotFoundError:
        return []
    except Exception:
        return []


def get_bank(code: str) -> dict | None:
    for b in load_banks():
        if b["code"].upper() == code.upper():
            return b
    return None


def supports_discover_year(bank: dict) -> bool:
    """True ถ้าธนาคารนี้รองรับการสแกนหาประวัติทั้งปีแบบละเอียด (เช่น KBANK)"""
    return monitor_banks.supports_discover_year(bank)


def save_banks(banks: list[dict]) -> None:
    """เขียน banks_config.json แบบ atomic (temp → replace)"""
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = common.CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"banks": banks}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, common.CONFIG_PATH)


# ─────────────────────────── CSV history ───────────────────────────
def _csv_path(code: str) -> str:
    _, csv_path = common.get_bank_paths(code)
    return csv_path


def bank_has_csv(code: str) -> bool:
    return os.path.isfile(_csv_path(code))


def read_history(code: str, include_future: bool = False) -> list[dict]:
    """คืนแถวของ CSV (list ของ dict) เรียงตาม effective_date + กันแถวซ้ำ.
    ประกาศที่วันมีผลยังมาไม่ถึงถูกซ่อน (include_future=True = เอาด้วย ใช้หน้ากรอกค่าเองของ admin)
    ถ้าไม่มีไฟล์ → []. ทนกรณี CSV สลับลำดับ/มีวันที่ซ้ำ (เก็บแถวหลังสุดของแต่ละวันที่)"""
    path = _csv_path(code)
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        return []
    except Exception:
        return []
    by_date: dict[str, dict] = {}
    for r in rows:
        d = (r.get("effective_date") or "").strip()
        if d:
            by_date[d] = r          # วันที่ซ้ำ → เก็บแถวหลังสุด
    today = _today().isoformat()
    return [by_date[d] for d in sorted(by_date) if include_future or d <= today]


def latest_two_rows(code: str) -> tuple[dict | None, dict | None]:
    """คืน (current, previous) = 2 แถวท้ายสุด (previous = None ถ้ามีแถวเดียว)"""
    rows = read_history(code)
    if not rows:
        return None, None
    if len(rows) == 1:
        return rows[-1], None
    return rows[-1], rows[-2]


def csv_mtime(code: str) -> str | None:
    """เวลาแก้ไขไฟล์ CSV ล่าสุด (ISO) — ใช้เป็น 'ตรวจสอบล่าสุด' สำรอง"""
    path = _csv_path(code)
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="seconds")
    except OSError:
        return None


# ─────────────────────────── PDFs ───────────────────────────
def list_pdfs(code: str) -> list[str]:
    """รายชื่อไฟล์ PDF ใน pdfs/{CODE}/ (ใหม่สุดก่อน). ข้าม .DS_Store"""
    pdf_dir, _ = common.get_bank_paths(code)
    try:
        files = [f for f in os.listdir(pdf_dir) if f.lower().endswith(".pdf")]
    except FileNotFoundError:
        return []
    return sorted(files, reverse=True)


def pdf_for_date(code: str, effective_date: str) -> str | None:
    """หาไฟล์ PDF ที่ตรงกับวันที่ (เช่นในตารางประวัติ)"""
    fname = f"{code.lower()}_deposit_{effective_date}.pdf"
    return fname if fname in list_pdfs(code) else None


def pdf_abspath(code: str, filename: str) -> str:
    pdf_dir, _ = common.get_bank_paths(code)
    return os.path.join(pdf_dir, filename)


# ─────────────────────────── Upload ประกาศเอง (admin) ───────────────────────────
def effective_date_from_pdf(bank: dict, pdf_bytes: bytes) -> str | None:
    """อ่านวันที่มีผลจากเนื้อ PDF ด้วย dispatcher เดียวกับ monitor — คืน YYYY-MM-DD หรือ None ถ้าอ่านไม่ได้"""
    try:
        return monitor_banks.effective_date(pdf_bytes, bank)
    except Exception:
        return None


def uploaded_pdf_exists(code: str, effective_date: str) -> bool:
    return pdf_for_date(code, effective_date) is not None


def save_uploaded_pdf(code: str, effective_date: str, pdf_bytes: bytes) -> str:
    """เซฟไฟล์ที่อัปโหลดลง pdfs/{CODE}/{code}_deposit_{date}.pdf แบบ atomic (เขียนทับไฟล์เดิมถ้ามี)
    — คืนชื่อไฟล์. ชื่อไฟล์ = source of truth ของประวัติ (--backfill เอาวันที่จากชื่อไฟล์)"""
    pdf_dir, _ = common.get_bank_paths(code)
    os.makedirs(pdf_dir, exist_ok=True)
    fname = f"{code.lower()}_deposit_{effective_date}.pdf"
    tmp = os.path.join(pdf_dir, fname + ".tmp")
    with open(tmp, "wb") as f:
        f.write(pdf_bytes)
    os.replace(tmp, os.path.join(pdf_dir, fname))
    return fname


_PDF_DATE_RE = re.compile(r"_deposit_(\d{4})-(\d{2})-(\d{2})\.pdf$")


def list_pdfs_by_year(code: str) -> list[dict]:
    """จัดกลุ่มไฟล์ PDF ทั้งหมดที่เก็บไว้ (จาก list_pdfs — ของจริงบนดิสก์ ไม่ใช่แถว CSV เพราะ
    แถว/ไฟล์ไม่การันตี 1:1) แยกตามปี (ใหม่→เก่า, ไฟล์ในแต่ละปีก็ใหม่→เก่า) เพื่อให้ดาวน์โหลดสอบทานได้ครบ
    ไฟล์ที่ชื่อไม่ตรง pattern วันที่มาตรฐาน (ถ้ามี) จะถูกจัดเข้ากลุ่ม 'อื่น ๆ' ท้ายสุด ไม่ทิ้งไฟล์ไหน"""
    groups: dict[str, list[dict]] = {}
    others: list[dict] = []
    for fname in list_pdfs(code):
        m = _PDF_DATE_RE.search(fname)
        try:
            size_kb = round(os.path.getsize(pdf_abspath(code, fname)) / 1024, 1)
        except OSError:
            size_kb = None
        if m and f"{m.group(1)}-{m.group(2)}-{m.group(3)}" > _today().isoformat():
            continue            # ยังไม่ถึงวันมีผล — ไฟล์ยังอยู่บนดิสก์ แค่ไม่แสดง
        if m:
            year = m.group(1)
            groups.setdefault(year, []).append(
                {"name": fname, "date": f"{m.group(1)}-{m.group(2)}-{m.group(3)}", "size_kb": size_kb})
        else:
            others.append({"name": fname, "date": None, "size_kb": size_kb})

    result = [{"year": y, "files": groups[y]} for y in sorted(groups, reverse=True)]
    if others:
        result.append({"year": "อื่น ๆ", "files": others})
    return result


# ─────────────────────────── Result JSON (per-bank) ───────────────────────────
def load_result(code: str) -> dict | None:
    path = os.path.join(DATA_DIR, f"{code.lower()}_result.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    except Exception:
        return None


def last_checked(code: str) -> str | None:
    """เวลาตรวจสอบล่าสุด: จาก result.json (timestamp) ก่อน ไม่งั้นใช้ mtime CSV"""
    res = load_result(code)
    if res and res.get("timestamp"):
        return res["timestamp"]
    return csv_mtime(code)


# ─────────────────────────── สถานะ error ค้าง (จาก result.json) ───────────────────────────
# ชื่อขั้นตอนที่ run_bank() ใช้ใน result.json → คำไทยสำหรับหน้าเว็บ (step ที่ไม่รู้จักแสดงชื่อดิบ)
STEP_LABELS = {
    "resolve_url":     "หา URL ประกาศล่าสุด",
    "download":        "ดาวน์โหลด PDF",
    "date_extraction": "อ่านวันที่มีผลจาก PDF",
    "rate_extraction": "อ่านอัตราดอกเบี้ยจาก PDF",
    "save_pdf":        "บันทึกไฟล์ PDF",
    "csv_update":      "อัปเดต CSV",
}

# step ที่ผู้ใช้แก้เองได้ด้วยการอัปโหลดประกาศ (หน้าเว็บโชว์ลิงก์เปิด #upload-dialog ให้ admin)
UPLOAD_FIXABLE_STEPS = {"date_extraction", "rate_extraction"}


def _today():
    """แยกไว้ให้เทสต์ monkeypatch วันที่ได้"""
    return datetime.now().date()


def error_status(code: str) -> dict | None:
    """สถานะ error ที่ค้างอยู่ของธนาคาร (result.json ล่าสุดเป็น error) — ไม่ใช่ error → None

    คืน {step, step_label, message, first_seen, repeat_count, days, emails_paused, upload_fixable}
    days = ผลต่างของวันที่ปฏิทินจาก first_seen ถึงวันนี้ (ไม่ใช่ช่วง 24 ชม.; 0 = เริ่มวันนี้)
    emails_paused = monitor หยุดส่งอีเมลเรื่องนี้แล้ว (repeat_count ถึง ERROR_EMAIL_MAX_REPEATS)
    result เก่าจากโค้ดรุ่นก่อนไม่มี first_seen/repeat_count → ใช้ timestamp และนับ 1
    """
    res = load_result(code)
    if not res or res.get("type") != "error":
        return None
    first_seen = res.get("first_seen") or res.get("timestamp") or ""
    try:
        repeat_count = max(int(res.get("repeat_count", 1)), 1)
    except (TypeError, ValueError):
        repeat_count = 1
    try:
        days = (_today() - datetime.fromisoformat(str(first_seen)).date()).days
    except (TypeError, ValueError):
        days = 0
    max_repeats = common.error_email_max_repeats()
    step = str(res.get("step") or "")
    return {
        "step": step,
        "step_label": STEP_LABELS.get(step, step),
        "message": str(res.get("message") or ""),
        "first_seen": first_seen,
        "repeat_count": repeat_count,
        "days": max(days, 0),
        "emails_paused": max_repeats > 0 and repeat_count >= max_repeats,
        "upload_fixable": step in UPLOAD_FIXABLE_STEPS,
    }


# ─────────────────────────── Manual override (admin กรอกค่าเอง) ───────────────────────────
MANUAL_RATE_MIN = common.MANUAL_RATE_MIN
MANUAL_RATE_MAX = common.MANUAL_RATE_MAX


def load_manual(code: str) -> dict:
    return common.load_manual(code)


def save_manual(code: str, data: dict) -> None:
    common.save_manual(code, data)


# ─────────────────────────── Settings ───────────────────────────
def load_settings() -> dict:
    return common.load_settings()


def save_settings(settings: dict) -> None:
    common.save_settings(settings)


def get_recipients() -> list[str]:
    return common.get_recipients()


# ─────────────────────────── คำขอจากผู้ใช้ทั่วไป (requests.json) ───────────────────────────
# ไฟล์นี้ฝั่งเว็บ *เขียนเอง* (ต่างจาก config/manual ที่เป็น config) — monitor ไม่เคยอ่าน จึงไม่ผิด
# หลักแยก monitor/web (ดู CLAUDE.md) เป็น state ของฝั่งเว็บล้วน public POST ตัวเดียวที่ไม่ต้อง login
# จึงต้องกันสแปมเองในชั้น endpoint (main.py) ส่วนที่นี่รับผิดชอบแค่อ่าน/เขียน atomic + คุมขนาดไฟล์
REQUESTS_PATH = os.path.join(DATA_DIR, "requests.json")
MAX_REQUESTS_STORED = 500          # เกินนี้ตัดตัวเก่าสุดทิ้งตอนบันทึก (กันไฟล์โตไม่จำกัด)
REQUEST_MESSAGE_MAX = 1000         # ความยาวข้อความสูงสุด (ตัดที่ endpoint ก่อนถึงที่นี่)
REQUEST_TYPES = {"update", "wrong", "newbank"}     # ตรงกับดีไซน์ claude design
REQUEST_STATUSES = {"new", "done", "closed"}

_requests_lock = threading.Lock()   # กัน public POST หลายคำขอเขียนชนกัน (โปรเซสเดียว ไม่มี --workers)


def load_requests() -> list[dict]:
    """คืนคำขอทั้งหมด (เก่า→ใหม่ ตามลำดับที่บันทึก). ทนไฟล์หาย/พัง → []"""
    try:
        with open(REQUESTS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    except Exception:
        return []
    items = data.get("requests") if isinstance(data, dict) else data
    return items if isinstance(items, list) else []


def _save_requests(items: list[dict]) -> None:
    """เขียน requests.json แบบ atomic (temp → replace) เหมือน save_banks — ตัดเหลือ MAX ตัวล่าสุด"""
    os.makedirs(DATA_DIR, exist_ok=True)
    if len(items) > MAX_REQUESTS_STORED:
        items = items[-MAX_REQUESTS_STORED:]
    tmp = REQUESTS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"requests": items}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, REQUESTS_PATH)


def add_request(rec: dict) -> dict:
    """เติม id/created_at/status แล้ว append+save ภายใต้ lock — คืน record ที่บันทึกจริง"""
    rec = dict(rec)
    rec.setdefault("id", secrets.token_hex(4))
    rec.setdefault("created_at", datetime.now().isoformat(timespec="seconds"))
    rec.setdefault("status", "new")
    rec.setdefault("handled_by", None)
    rec.setdefault("handled_at", None)
    with _requests_lock:
        items = load_requests()
        items.append(rec)
        _save_requests(items)
    return rec


def set_request_status(req_id: str, status: str, admin_email: str | None) -> bool:
    """อัปเดตสถานะคำขอ (admin) — คืน True ถ้าเจอและแก้แล้ว"""
    if status not in REQUEST_STATUSES:
        return False
    with _requests_lock:
        items = load_requests()
        for r in items:
            if r.get("id") == req_id:
                r["status"] = status
                # กลับมาเป็น new = เปิดใหม่ ล้างผู้จัดการ; ปิดงาน/ทำแล้ว = บันทึกคนกด+เวลา
                if status == "new":
                    r["handled_by"], r["handled_at"] = None, None
                else:
                    r["handled_by"] = admin_email
                    r["handled_at"] = datetime.now().isoformat(timespec="seconds")
                _save_requests(items)
                return True
    return False


def count_new_requests() -> int:
    """จำนวนคำขอสถานะ new — สำหรับ badge บนเมนู admin"""
    return sum(1 for r in load_requests() if r.get("status") == "new")


# ────────────────── ลำดับแสดงผลหน้า /config (config_view.json) ──────────────────
# เก็บแค่ "ลำดับการแสดงผล" ของรายการอัตราในหน้า /config ต่อธนาคาร — เป็น view preference
# ล้วน ๆ ไม่ใช่ config จริง และ **ไม่กระทบ rate_targets ใน banks_config.json เลย** monitor ไม่เคย
# อ่านไฟล์นี้ จึงไม่ผิดหลักแยก monitor/web (ดู CLAUDE.md) — เป็น state ของฝั่งเว็บล้วน เหมือน requests.json
CONFIG_VIEW_PATH = os.path.join(DATA_DIR, "config_view.json")

_config_view_lock = threading.Lock()   # กันบันทึกชนกันจากหลายแท็บ/แอดมิน (โปรเซสเดียว ไม่มี --workers)


def load_config_view() -> dict:
    """คืน {"target_order": {code: [key,...]}, "sort_mode": {code: mode}} เสมอ
    ทนไฟล์หาย/JSON พัง/รูปแบบผิด → คืน dict ว่างที่มีสองคีย์นั้น"""
    default = {"target_order": {}, "sort_mode": {}}
    try:
        with open(CONFIG_VIEW_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default
    except Exception:
        return default
    if not isinstance(data, dict):
        return default
    order = data.get("target_order")
    sort_mode = data.get("sort_mode")
    return {
        "target_order": order if isinstance(order, dict) else {},
        "sort_mode": sort_mode if isinstance(sort_mode, dict) else {},
    }


def save_config_view_for_bank(code: str, order: list[str] | None, sort_mode: str | None) -> None:
    """merge ค่าของธนาคารเดียวเข้ากับของเดิม (ธนาคารอื่นไม่ถูกแตะ) แล้วเขียน config_view.json
    แบบ atomic (temp → replace) เหมือน save_banks()/_save_requests() — พารามิเตอร์ที่เป็น None = ไม่แก้ส่วนนั้น"""
    with _config_view_lock:
        data = load_config_view()
        if order is not None:
            data["target_order"][code] = order
        if sort_mode is not None:
            data["sort_mode"][code] = sort_mode
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = CONFIG_VIEW_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_VIEW_PATH)


# ─────────────────────────── Log tail ───────────────────────────
def _parse_log_line(line: str) -> dict:
    """แยก 'YYYY-MM-DD HH:MM:SS | LEVEL | message' → dict. ทน format แปลก"""
    parts = line.split("|", 2)
    if len(parts) == 3:
        ts, level, msg = parts[0].strip(), parts[1].strip(), parts[2].strip()
        return {"ts": ts, "level": level, "msg": msg, "raw": line}
    return {"ts": "", "level": "", "msg": line.strip(), "raw": line}


def tail_log(level: str | None = None, bank: str | None = None, lines: int = 500) -> list[dict]:
    """อ่าน log จากท้ายไฟล์ แล้ว filter ตาม level/bank — ถ้าไฟล์ปัจจุบันได้ไม่ถึง `lines` บรรทัด (เช่น monitor
    เพิ่งหมุนไฟล์ตอนรันรอบเช้า) เติมด้วยไฟล์ที่หมุนล่าสุดหนึ่งไฟล์ หน้า /logs จะไม่ว่างหลังขึ้นสัปดาห์ใหม่ (หมุนรายสัปดาห์)"""
    parsed = _filter_log(_read_log_file(LOG_PATH), level, bank)
    if len(parsed) < lines:
        backups = common.log_backup_paths()
        if backups:
            parsed = _filter_log(_read_log_file(backups[0]), level, bank) + parsed
    return parsed[-lines:]


def _read_log_file(path: str) -> list[dict]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
    except Exception:
        return []
    return [_parse_log_line(l.rstrip("\n")) for l in all_lines if l.strip()]


def _filter_log(parsed: list[dict], level: str | None, bank: str | None) -> list[dict]:
    if level:
        lv = level.strip().upper()
        parsed = [p for p in parsed if p["level"].upper() == lv]
    if bank:
        tag = f"[{bank.strip().upper()}]"
        parsed = [p for p in parsed if tag in p["msg"].upper()]
    return parsed
