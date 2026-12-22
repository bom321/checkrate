#!/usr/bin/env python3
"""
rate_monitor.py — Deposit Rate Monitor (orchestrator หลายธนาคาร)

Flow ร่วม (ไม่มี logic เฉพาะธนาคาร — อยู่ใน banks/<code>.py):
  โหลด config → (parallel) ต่อธนาคาร: download PDF → extract → เทียบ CSV → อัปเดต CSV → ส่งอีเมล

การเรียกใช้ (CLI):
  python -m app.monitor.rate_monitor                 รันทุกธนาคารที่ enabled แบบ parallel
  python -m app.monitor.rate_monitor --only SCB,KBANK รันเฉพาะบางธนาคาร (ใช้จากหน้าเว็บ/ดีบั๊ก)
  python -m app.monitor.rate_monitor --backfill       สร้าง CSV ใหม่จาก PDF ที่เก็บไว้
  python -m app.monitor.rate_monitor --discover-year  สแกนหาประกาศทั้งปีแบบละเอียด (เฉพาะ bank ที่รองรับ
                                                       เช่น KBANK) ดาวน์โหลดไฟล์ที่ยังไม่มี แล้ว backfill ให้
                                                       ใช้เวลานาน (~นาที) เหมาะกดด้วยมือเป็นครั้งคราว ไม่ใช่รันทุกวัน
  python -m app.monitor.rate_monitor --test-email     ส่งอีเมลทดสอบเพื่อ verify SMTP
  python -m app.monitor.rate_monitor --show-tiers SCB อ่าน PDF ล่าสุดของธนาคารนั้นแล้วพิมพ์ tier
                                                       วงเงินที่เก็บได้ต่อ target + ค่าทั้ง 4 โหมด
                                                       (cell เดิม, ①②③) — เครื่องมือตรวจตาก่อนติ๊กใช้จริง

ค่าทั้งหมด (path/SMTP) อ่านจาก environment variable — ดู common.py
"""

import csv, hashlib, json, os, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

from . import common
from .common import (
    log, load_config, get_bank_paths,
    download_pdf, get_latest_csv_row, get_prev_rates, append_to_csv,
    check_warnings, write_result, send_email, bank_log_context,
    file_log_context, error_tally_sink,
    build_new_rates_email, build_error_email, build_test_email,
)
from . import banks

# จำนวน worker สูงสุดตอนรัน parallel
MAX_WORKERS = int(os.environ.get("MONITOR_MAX_WORKERS", "5") or "5")
# backfill เซฟ parse cache ทุกกี่ไฟล์ที่อ่านใหม่ (กันงานยาวถูกฆ่ากลางคันแล้วผล OCR หายหมด)
CACHE_SAVE_EVERY = 5

# ─────────────────────────── Prev PDF Check ───────────────────────────
def ensure_prev_pdf_exists(bank: dict, pdf_dir: str, prev_date: str | None):
    """ถ้าไม่มี PDF ของประกาศก่อนหน้า → download จาก prev_pdf_url แล้วบันทึกไว้"""
    code = bank["code"]
    prev_url = bank.get("prev_pdf_url", "")
    if not prev_url:
        log.info(f"[{code}] ไม่มี prev_pdf_url — ข้ามการตรวจสอบ prev PDF")
        return

    if prev_date:
        expected_fname = f"{code.lower()}_deposit_{prev_date}.pdf"
        if os.path.isfile(os.path.join(pdf_dir, expected_fname)):
            log.info(f"[{code}] Prev PDF พบแล้ว: {expected_fname}")
            return
        log.info(f"[{code}] Prev PDF ไม่พบ ({expected_fname}) — กำลัง download...")
    else:
        log.info(f"[{code}] ไม่ทราบ prev_date — กำลัง download prev PDF เพื่อตรวจสอบ...")

    pdf_bytes = download_pdf(prev_url, bank["referer"], mode=bank.get("fetch_mode", "curl"))
    if pdf_bytes is None:
        log.warning(f"[{code}] ไม่สามารถ download prev PDF ได้ — ข้ามไป")
        return

    eff_date = banks.effective_date(pdf_bytes, bank)
    if eff_date is None:
        log.warning(f"[{code}] ไม่สามารถดึงวันที่จาก prev PDF — ข้ามไป")
        return

    fname = f"{code.lower()}_deposit_{eff_date}.pdf"
    fpath = os.path.join(pdf_dir, fname)
    if os.path.isfile(fpath):
        log.info(f"[{code}] Prev PDF มีอยู่แล้ว: {fname}")
        return

    with open(fpath, "wb") as f:
        f.write(pdf_bytes)
    log.info(f"[{code}] Prev PDF saved: {fname}")

# ─────────────────────────── First-Run Init ───────────────────────────
def initialize_if_needed(bank: dict, pdf_dir: str, csv_path: str):
    os.makedirs(pdf_dir, exist_ok=True)
    if [f for f in os.listdir(pdf_dir) if f.endswith(".pdf")]:
        return

    prev_url = bank.get("prev_pdf_url", "")
    if not prev_url:
        log.warning(f"[{bank['code']}] ไม่มี prev_pdf_url — ข้าม baseline download")
        return

    log.info(f"[{bank['code']}] No local PDFs — downloading previous announcement as baseline...")
    pdf_bytes = download_pdf(prev_url, bank["referer"], mode=bank.get("fetch_mode", "curl"))
    if pdf_bytes is None:
        log.warning(f"[{bank['code']}] Could not download baseline — continuing without")
        return

    eff_date = banks.effective_date(pdf_bytes, bank)
    if eff_date is None:
        log.warning(f"[{bank['code']}] Could not parse date from baseline PDF")
        return

    fname = f"{bank['code'].lower()}_deposit_{eff_date}.pdf"
    with open(os.path.join(pdf_dir, fname), "wb") as f:
        f.write(pdf_bytes)
    log.info(f"[{bank['code']}] Baseline PDF saved: {fname}")

    rates = banks.extract_rates(pdf_bytes, bank)
    if rates is None:
        log.warning(f"[{bank['code']}] Could not extract rates from baseline PDF")
        return

    append_to_csv(csv_path, eff_date, rates, prev_rates=None, rate_targets=bank["rate_targets"])
    summary = "  ".join(f"{t['key']}={rates[t['key']]:.2f}%" for t in bank["rate_targets"])
    log.info(f"[{bank['code']}] Baseline loaded: {eff_date}  {summary}")

# ─────────────────────────── สรุปปัญหาการอ่านต่อประกาศหนึ่งฉบับ ───────────────────────────
def _log_issue_line(code: str, date_iso: str, missing: list[str], applied: list[str],
                    errors: int, indent: str = "") -> bool:
    """พิมพ์บรรทัดสรุปของประกาศฉบับหนึ่ง — คืน True ถ้าพิมพ์จริง (มีปัญหา) · เงียบสนิทถ้าไม่มีปัญหาเลย

    ใช้ร่วมกันระหว่าง run_bank() (ฉบับเดียว) กับ backfill_bank() (สรุปท้ายรอบ) เพื่อให้ **ทุกธนาคาร
    ได้รูปแบบเดียวกันเป๊ะ** — เดิม ERROR ใน log ไม่บอกว่าเป็นประกาศฉบับไหน หาย้อนไม่ได้เวลาไล่หลายสิบไฟล์

    missing = key ที่ parser อ่านไม่ได้ (**ก่อน**ค่าที่กรอกเองเข้ามาทับ) · applied = key ที่ถูกทับด้วยค่าที่
    กรอกเอง · errors = จำนวน ERROR ที่เกิดระหว่างอ่านไฟล์นี้ (จาก common.error_tally_sink)
    ระดับ log: ✗ = WARNING, ✓ = INFO — **ห้ามใช้ ERROR กับบรรทัดสรุปเอง** ไม่งั้น tally นับตัวเองซ้ำ"""
    if missing:
        filled = [k for k in missing if k in applied]
        still  = [k for k in missing if k not in applied]
        if not still:
            tail = " → ใช้ค่าที่กรอกเองทับครบแล้ว"
        elif filled:
            tail = f" → กรอกเองทับ {len(filled)} · ยังว่าง: {', '.join(still)}"
        else:
            tail = " — ปล่อยว่างไว้ ไม่เดา"
        log.warning(f"[{code}] {indent}{date_iso} · ✗ parser อ่านไม่ได้ {len(missing)} ค่า: "
                    f"{', '.join(missing)}{tail}")
        return True
    if errors:
        log.info(f"[{code}] {indent}{date_iso} · ✓ อ่านได้ครบ แต่มีข้อผิดพลาดระหว่างทาง {errors} รายการ")
        return True
    return False


# ─────────────────────────── Per-Bank Workflow ───────────────────────────
def _with_bank(fn, bank: dict, *args):
    """เรียกงานของธนาคารหนึ่งภายใต้ bank_log_context — log ทุกบรรทัดที่เกิดข้างใน
    (รวมถึงใน common.py และ banks/*.py ที่ไม่ได้ใส่แท็กเอง) จะได้ [CODE] กำกับเสมอ"""
    with bank_log_context(bank["code"]):
        return fn(bank, *args)


# ─────────────────────────── ไฟล์เดิมที่มีในระบบแล้ว ───────────────────────────
def _find_saved_pdf_by_hash(pdf_dir: str, code: str, pdf_bytes: bytes) -> str | None:
    """คืนชื่อไฟล์ใน pdfs/<CODE>/ ที่เนื้อไบต์ตรงกับ pdf_bytes เป๊ะ (sha256) — ไม่มี → None

    ใช้ตอน effective_date() อ่านวันที่จาก PDF ไม่ได้: ถ้าไฟล์ที่เพิ่งโหลดมาตรงกับไฟล์ที่เก็บไว้แล้ว
    (เคสจริง BAY: ผู้ใช้อัปโหลดเองพร้อมระบุวันที่ เพราะ parser อ่านวันที่ไม่ออก) แปลว่า "ไม่มีประกาศใหม่"
    ไม่ใช่ error — ไม่งั้นจะได้อีเมล error ซ้ำทุกวันจนกว่าธนาคารออกประกาศใหม่
    เทียบ**ทุกไฟล์**ของธนาคารนั้น ไม่ใช่แค่ฉบับล่าสุด เพราะความหมายคือ "มีในระบบแล้ว" — ต้นทุนแฮช
    โฟลเดอร์ละไม่กี่สิบไฟล์อยู่ในหลักสิบมิลลิวินาที และเกิดเฉพาะรอบที่อ่านวันที่ไม่ได้อยู่แล้ว
    """
    if not os.path.isdir(pdf_dir):
        return None
    prefix = f"{code.lower()}_deposit_"
    target = hashlib.sha256(pdf_bytes).hexdigest()
    for fname in sorted(os.listdir(pdf_dir), reverse=True):   # ใหม่→เก่า: เคสปกติเจอไฟล์แรก
        if not (fname.startswith(prefix) and fname.endswith(".pdf")):
            continue
        try:
            with open(os.path.join(pdf_dir, fname), "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() == target:
                    return fname
        except OSError as e:
            log.warning(f"[{code}] เทียบไฟล์ {fname} ไม่ได้: {e}")
    return None


def _report_error(bank: dict, step: str, message: str, **extra) -> None:
    """จุดเดียวที่รายงาน error ของ run_bank(): log → บันทึก result (นับซ้ำ) → ส่งอีเมลถ้ายังไม่เกินโควตา

    ผู้เรียก return เองหลังเรียกฟังก์ชันนี้ (ไม่ raise) — พฤติกรรม log.error/write_result/send_email
    เดิมทั้ง 6 จุดใน run_bank() ย้ายมารวมที่นี่ ต่างจากเดิมแค่: นับซ้ำผ่าน common.record_error() แล้ว
    เรื่องเดิมที่เกิดติดต่อกันเกิน ERROR_EMAIL_MAX_REPEATS ครั้ง **ไม่ส่งอีเมล** (log.warning แทน)
    log.error ตัวปัญหายังยิงทุกรอบ — log ต้องครบ และ error_tally_sink นับตามเดิม
    """
    code = bank["code"]
    log.error(f"[{code}] {message}")
    res = common.record_error(code, step, message, **extra)
    n, first_seen = res["repeat_count"], res["first_seen"]
    max_repeats = common.error_email_max_repeats()
    if not common.should_email_error(n, max_repeats):
        log.warning(f"[{code}] error เดิมติดต่อกันครั้งที่ {n} (ตั้งแต่ {common._thai_datetime(first_seen)}) "
                    f"— ไม่ส่งอีเมลซ้ำ (ERROR_EMAIL_MAX_REPEATS={max_repeats})")
        return
    subject, body = build_error_email(bank, step, message, res["timestamp"],
                                      repeat_count=n, first_seen=first_seen, max_repeats=max_repeats)
    ok = send_email(subject, body, admins_only=True)  # error เชิงเทคนิค → ADMIN_EMAILS (ว่าง = ทุกคน)
    common.mark_error_email_sent(code, ok)


# ─────────────────────────── อีเมลประกาศใหม่: ส่งในวันที่มีผล ───────────────────────────
# ประกาศที่วันมีผลยังมาไม่ถึง: บันทึก PDF/CSV/result ทันทีตามปกติ แต่จดวันที่ไว้ใน <code>_pending_email.json
# แล้วรอบแรกที่ถึงวันมีผลค่อยส่ง — เนื้อความสร้างจาก CSV ตอนส่ง (ค่าที่แก้เอง/backfill ระหว่างรอจึงตามไปด้วย)
def _today() -> str:
    return date.today().isoformat()


def _pending_path(code: str) -> str:
    return os.path.join(common.OUTPUT_DIR, f"{code.lower()}_pending_email.json")


def _load_pending(code: str) -> list[str]:
    try:
        with open(_pending_path(code), encoding="utf-8") as f:
            return [str(d) for d in json.load(f)]
    except FileNotFoundError:
        return []
    except Exception as e:
        log.error(f"[{code}] อ่านรายการอีเมลค้างส่งไม่ได้: {e}")
        return []


def _save_pending(code: str, dates: list[str]) -> None:
    path = _pending_path(code)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(sorted(set(dates)), f)
    os.replace(path + ".tmp", path)


def _build_warnings(bank: dict, rates: dict, prev_rates: dict | None, pdf_bytes: bytes | None) -> list[str]:
    """รายการ "ข้อควรระวัง" ของอีเมล/result ของประกาศหนึ่งฉบับ"""
    code, targets = bank["code"], bank["rate_targets"]
    warnings = check_warnings(rates, prev_rates, targets)
    # target ที่ extract_rates() ข้ามไป (คืน dict แต่ไม่มี key นั้น) — ไม่ใช่ error ระดับไฟล์ (rates ยัง
    # ไม่ใช่ None) แต่ค่านั้นถูกปล่อยว่างไว้จริง ไม่ได้เดา — generic ทุกธนาคาร ไม่ใช่แค่ BBL (parser ไหน
    # ก็ข้าม target บางตัวได้เหมือนกัน)
    missing = [t for t in targets if t["key"] not in rates]
    if missing:
        labels = ", ".join(t.get("label", t["key"]) for t in missing)
        msg = f"อ่านค่าไม่ได้จากประกาศฉบับนี้ ({len(missing)} รายการ): {labels} — ช่องนี้ถูกปล่อยว่างไว้"
        warnings.insert(0, msg)
        log.warning(f"[{code}] {msg}")

    # คุณภาพไฟล์ต้นฉบับ (hook ทางเลือกของ bank module — ตอนนี้มี BBL) เตือนให้เทียบ PDF ซ้ำเมื่อสแกนคุณภาพต่ำ
    notice = banks.scan_notice(pdf_bytes, bank) if pdf_bytes else None
    if notice:
        warnings.insert(0, notice)
        log.warning(f"[{code}] {notice}")
    return warnings


def _send_new_rates_email(bank: dict, eff_date: str, prev_date: str | None, rates: dict,
                          prev_rates: dict | None, warnings: list[str], pdf_bytes: bytes | None) -> bool:
    pdf_fname = f"{bank['code'].lower()}_deposit_{eff_date}.pdf"
    # ต้องรู้ผลก่อนเขียนเนื้อความ: ไฟล์ที่ใหญ่เกิน EMAIL_ATTACH_MAX_MB จะไม่ถูกแนบ (แต่อีเมลยังส่งตามปกติ)
    # เนื้อความจึงต้องเปลี่ยนตามความจริงข้อนี้ ไม่ใช่เขียนว่า "แนบมาด้วยแล้ว" ไว้ก่อน
    attach_ok = pdf_bytes is not None and common.attachment_fits(pdf_fname, len(pdf_bytes))
    subject, html = build_new_rates_email(bank, eff_date, prev_date, rates, prev_rates,
                                          warnings, pdf_fname, attached=attach_ok)
    return send_email(subject, html, attachments=[(pdf_fname, pdf_bytes)] if attach_ok else None)


def _send_due_emails(bank: dict) -> None:
    """ส่งอีเมลประกาศที่ค้างไว้และถึงวันมีผลแล้ว — ส่งไม่สำเร็จจะค้างไว้ลองใหม่รอบถัดไป"""
    code, targets = bank["code"], bank["rate_targets"]
    pending = _load_pending(code)
    due = [d for d in pending if d <= _today()]
    if not due:
        return
    pdf_dir, csv_path = get_bank_paths(code)
    with open(csv_path, encoding="utf-8-sig") as f:
        rows = {r["effective_date"]: r for r in csv.DictReader(f)}
    for eff_date in due:
        row = rows.get(eff_date)
        if row is None:
            log.warning(f"[{code}] อีเมลค้างส่งของประกาศ {eff_date}: ไม่มีแถวนี้ใน CSV แล้ว — ยกเลิก")
        else:
            prev_date = max((d for d in rows if d < eff_date), default=None)
            prev_rates = get_prev_rates(rows.get(prev_date), targets)
            rates = {t["key"]: float(row[t["key"]]) for t in targets if row.get(t["key"])}
            try:
                with open(os.path.join(pdf_dir, f"{code.lower()}_deposit_{eff_date}.pdf"), "rb") as f:
                    pdf_bytes = f.read()
            except OSError as e:
                log.warning(f"[{code}] อ่าน PDF ของประกาศ {eff_date} ไม่ได้ ส่งอีเมลโดยไม่แนบ: {e}")
                pdf_bytes = None
            log.info(f"[{code}] ถึงวันมีผล {eff_date} — ส่งอีเมลประกาศใหม่ที่ค้างไว้")
            warnings = _build_warnings(bank, rates, prev_rates, pdf_bytes)
            if not _send_new_rates_email(bank, eff_date, prev_date, rates, prev_rates, warnings, pdf_bytes):
                continue
        pending.remove(eff_date)
        _save_pending(code, pending)


def run_bank(bank: dict):
    code     = bank["code"]
    targets  = bank["rate_targets"]
    pdf_dir, csv_path = get_bank_paths(code)

    log.info(f"[{code}] ── start ──")
    os.makedirs(pdf_dir, exist_ok=True)

    initialize_if_needed(bank, pdf_dir, csv_path)

    # 0. อีเมลค้างส่งที่ถึงวันมีผลแล้ว — ทำก่อนดาวน์โหลด จะได้ส่งแม้เว็บธนาคารล่มในวันนั้น
    try:
        _send_due_emails(bank)
    except Exception:
        log.exception(f"[{code}] ส่งอีเมลค้างส่งไม่สำเร็จ")

    # 1. Download — บาง bank (เช่น KBANK) URL ฝังวันที่ ไม่มี URL ล่าสุดคงที่ ต้อง resolve ก่อน
    try:
        latest_url = banks.resolve_latest_url(bank)
    except common.ResolveError as e:
        _report_error(bank, "resolve_url", str(e))
        return
    if not latest_url:
        # resolver หา "ประกาศใหม่กว่าที่มี" ไม่เจอ — ถ้ามีประวัติอยู่แล้วถือเป็น "ไม่มีอัปเดต" ปกติ
        # (เช่น KBANK ที่ probe วันที่ ส่วนมากจะไม่พบไฟล์ใหม่ในแต่ละรอบที่รัน ไม่ใช่ error)
        # เป็น error จริงเฉพาะตอนยังไม่มีประวัติเลย (resolve ครั้งแรกแล้วหาอะไรไม่เจอเลย)
        existing_row = get_latest_csv_row(csv_path)
        if existing_row is not None:
            eff = existing_row.get("effective_date")
            log.info(f"[{code}] ไม่พบประกาศใหม่กว่าที่มีอยู่ ({eff})")
            write_result("no_update", bank=code, effective_date=eff)
            return
        _report_error(bank, "resolve_url", "ไม่พบ URL ของประกาศล่าสุด")
        return

    log.info(f"[{code}] Downloading: {latest_url}")
    pdf_bytes = download_pdf(latest_url, bank["referer"], mode=bank.get("fetch_mode", "curl"))
    if pdf_bytes is None:
        _report_error(bank, "download", "PDF download failed")
        return

    log.info(f"[{code}] Downloaded {len(pdf_bytes):,} bytes")

    # 2. Date
    eff_date = banks.effective_date(pdf_bytes, bank)
    if eff_date is None:
        # อ่านวันที่ไม่ได้ ≠ ประกาศใหม่เสมอไป — ถ้าไบต์ตรงกับไฟล์ที่เก็บไว้แล้ว (ผู้ใช้อัปโหลดเองพร้อม
        # ระบุวันที่ เพราะ parser อ่านวันที่ไม่ออก) คือประกาศเดิม ต้องจบแบบ no_update ไม่ใช่ error
        # ไม่งั้นได้อีเมล error ซ้ำทุกวันจนกว่าธนาคารออกประกาศใหม่ (เคสจริง BAY ก.ย. 2569)
        # วันที่เอาจากชื่อไฟล์ = source of truth ของประวัติ เหมือน --backfill
        matched = _find_saved_pdf_by_hash(pdf_dir, code, pdf_bytes)
        if matched:
            eff = matched[len(f"{code.lower()}_deposit_"):-len(".pdf")]
            log.info(f"[{code}] อ่านวันที่จาก PDF ไม่ได้ แต่เนื้อไฟล์ตรงกับ {matched} ที่เก็บไว้แล้ว "
                     f"— ถือว่าไม่มีประกาศใหม่")
            write_result("no_update", bank=code, effective_date=eff, matched_pdf=matched)
            return
        _report_error(bank, "date_extraction", "ไม่สามารถดึงวันที่มีผลจาก PDF ได้")
        return

    log.info(f"[{code}] Effective date: {eff_date}")

    # ตั้งแต่จุดนี้เป็นต้นไป รู้ eff_date แล้ว — ครอบด้วย file_log_context ให้ log ทุกบรรทัดข้างในมีแท็ก
    # [YYYY-MM-DD] กำกับ (ช่วยหาว่า ERROR เกิดกับประกาศฉบับไหน) และ error_tally_sink เก็บสถิติ ERROR
    # ระหว่างทางไว้สรุปท้ายฟังก์ชัน (ดู "7. Warnings" ข้างล่าง)
    with file_log_context(eff_date), error_tally_sink() as tally:
        # 3. Compare
        latest_row  = get_latest_csv_row(csv_path)
        latest_date = latest_row["effective_date"] if latest_row else None
        if latest_date == eff_date:
            log.info(f"[{code}] No update. Latest: {eff_date}")
            write_result("no_update", bank=code, effective_date=eff_date)
            return

        log.info(f"[{code}] New announcement: {eff_date}  (prev: {latest_date})")

        # 3.5 ตรวจสอบว่ามี PDF ของประกาศก่อนหน้าหรือไม่ ถ้าไม่มีให้ download
        ensure_prev_pdf_exists(bank, pdf_dir, latest_date)

        # 4. Extract
        rates = banks.extract_rates(pdf_bytes, bank)
        if rates is None:
            _report_error(bank, "rate_extraction", "ไม่สามารถ extract อัตราดอกเบี้ยจาก PDF ได้",
                          effective_date=eff_date)
            return

        # 4.5 Manual override — ค่าที่ admin กรอกเองทับ (ถ้ามีของประกาศฉบับนี้) ต้องทำก่อนคำนวณ CSV/warnings
        # ข้างล่างเสมอ ไม่งั้น target ที่กรอกแก้ไปแล้วจะยังโดนนับเป็น "อ่านไม่ได้" ต่อในขั้นตอน 7
        # เก็บไว้ก่อนทับ — บรรทัดสรุปท้ายฟังก์ชันรายงาน "parser อ่านไม่ได้กี่ค่า" (ก่อนค่าที่กรอกเองเข้ามาช่วย)
        # ให้ความหมายตรงกับสรุปท้ายรอบของ backfill_bank() เป๊ะ
        parsed_missing = [t["key"] for t in targets if t["key"] not in rates]
        rates, manual_applied = common.apply_manual(code, eff_date, rates)
        if manual_applied:
            log.info(f"[{code}] ใช้ค่าที่กรอกเองทับ {len(manual_applied)} รายการ: {', '.join(manual_applied)}")

        # 5. Save PDF
        pdf_fname = f"{code.lower()}_deposit_{eff_date}.pdf"
        try:
            with open(os.path.join(pdf_dir, pdf_fname), "wb") as f:
                f.write(pdf_bytes)
            log.info(f"[{code}] PDF saved: {pdf_fname}")
        except Exception as e:
            _report_error(bank, "save_pdf", f"ไม่สามารถบันทึก PDF: {e}")
            return

        # 6. Update CSV
        prev_rates = get_prev_rates(latest_row, targets)
        try:
            changes = append_to_csv(csv_path, eff_date, rates, prev_rates, targets)
            log.info(f"[{code}] CSV updated: {csv_path}")
        except Exception as e:
            _report_error(bank, "csv_update", f"ไม่สามารถอัปเดต CSV: {e}")
            return

        # 7. Warnings
        warnings = _build_warnings(bank, rates, prev_rates, pdf_bytes)

        # สรุปปัญหาของประกาศฉบับนี้บรรทัดเดียว รูปแบบเดียวกับสรุปท้ายรอบของ backfill_bank() เป๊ะ
        _log_issue_line(code, eff_date, parsed_missing, manual_applied, tally.get(eff_date, 0))

        # 8. Write result + send email
        write_result("new_rates", bank=code, effective_date=eff_date, prev_date=latest_date,
                     rates={t["key"]: rates.get(t["key"]) for t in targets},
                     prev_rates=prev_rates, changes=changes, warnings=warnings,
                     pdf_filename=pdf_fname)

        # อีเมลส่งในวันที่มีผล — ฉบับล่วงหน้าจดค้างไว้ ให้ _send_due_emails() ส่งเมื่อถึงวัน
        if eff_date > _today():
            _save_pending(code, _load_pending(code) + [eff_date])
            log.info(f"[{code}] ประกาศมีผล {eff_date} — จะส่งอีเมลในวันนั้น")
        else:
            _send_new_rates_email(bank, eff_date, latest_date, rates, prev_rates, warnings, pdf_bytes)
        log.info(f"[{code}] Done.")

# ─────────────────────────── Backfill ───────────────────────────
def backfill_bank(bank: dict, year: int | None = None):
    """อ่าน PDF ทั้งหมดใน pdfs/{bank_code}/ แล้วสร้าง CSV ใหม่

    ใช้ parse cache (common.load_parse_cache) — ไฟล์ที่เนื้อหา/target/โค้ด parser ไม่เปลี่ยน
    จะข้าม extract_rates() ไปเลย (BBL ต้อง OCR ~3.5 วิ/ไฟล์ จึงคุ้มมาก)

    year — บังคับ re-parse เฉพาะไฟล์ของปีนั้น (ข้าม cache) ใช้ตอนแก้ parser แล้วอยากอ่านปีนั้นใหม่
           ปีอื่นยังใช้ cache ได้ตามปกติ → CSV ที่ได้ยังครบทุกปีเสมอ
    """
    import re
    code    = bank["code"]
    targets = bank["rate_targets"]
    pdf_dir, csv_path = get_bank_paths(code)

    if not os.path.isdir(pdf_dir):
        log.warning(f"[{code}] Backfill: ไม่พบโฟลเดอร์ {pdf_dir}")
        return

    prefix   = f"{code.lower()}_deposit_"
    pdf_files = sorted([f for f in os.listdir(pdf_dir)
                        if f.startswith(prefix) and f.endswith(".pdf")])
    scope = f" (บังคับอ่านใหม่เฉพาะปี {year})" if year else ""
    log.info(f"[{code}] Backfill: พบ {len(pdf_files)} ไฟล์{scope}")

    cache      = common.load_parse_cache(code)
    tgt_sig    = common.targets_signature(bank)
    parser_sig = banks.parser_signature(bank)
    new_cache: dict = {}
    fresh_since_save = 0

    rows: list[dict] = []
    prev_rates = None
    success = cached = 0
    problems: list[dict] = []   # สรุปปัญหาท้ายรอบ — เฉพาะไฟล์ที่ parse ใหม่จริงรอบนี้ (ดูข้างล่าง)
    with error_tally_sink() as tally:
        for fname in pdf_files:
            m = re.match(rf"{re.escape(prefix)}(\d{{4}}-\d{{2}}-\d{{2}})\.pdf", fname)
            if not m:
                continue
            date_iso = m.group(1)
            with open(os.path.join(pdf_dir, fname), "rb") as f:
                pdf_bytes = f.read()
            sha = hashlib.sha256(pdf_bytes).hexdigest()

            # ครอบด้วย file_log_context ให้ log ทุกบรรทัดของไฟล์นี้มีแท็ก [YYYY-MM-DD] กำกับ — ช่วยหาว่า
            # ERROR ที่โผล่มาระหว่าง backfill (วนหลายสิบไฟล์) เป็นของประกาศฉบับไหน
            with file_log_context(date_iso):
                force = bool(year) and date_iso.startswith(f"{year}-")
                hit = cache.get(fname)
                rates = None
                parsed_ok = False
                from_cache = False
                if not force and hit and hit.get("sha256") == sha \
                        and hit.get("targets_sig") == tgt_sig and hit.get("parser_sig") == parser_sig:
                    rates = hit.get("rates")
                    parsed_ok = True
                    from_cache = True
                    cached += 1
                    log.info(f"[{code}] Backfill: ประกาศ {date_iso} ({fname}) → ใช้ผลจาก cache")
                else:
                    t0 = time.monotonic()
                    rates = banks.extract_rates(pdf_bytes, bank)
                    took = time.monotonic() - t0
                    if rates is None:
                        # ไม่ continue ทันที — ไปเช็คค่าที่กรอกเอง (manual override) ก่อน เผื่อ admin กรอกทับไฟล์
                        # ที่ parser อ่านไม่ได้เลย (เช่น ฟอนต์ PDF พัง ไม่มี ToUnicode) rates={} ให้ apply_manual
                        # ข้างล่างมีของให้ทับ ถ้าไม่มี manual จริง ๆ ก็ยัง fail เหมือนเดิม (final_rates จะว่างแล้วข้าม)
                        log.warning(f"[{code}] Backfill: ประกาศ {date_iso} ({fname}) → ⚠ ไม่พบอัตรา ({took:.1f}s) "
                                    f"— เช็คค่าที่กรอกเอง (manual override) ก่อนข้าม")
                        rates = {}
                    else:
                        parsed_ok = True
                        summary = "  ".join(f"{t['key']}={rates[t['key']]:.2f}%"
                                            for t in targets if t["key"] in rates)
                        log.info(f"[{code}] Backfill: ประกาศ {date_iso} ({fname}) → {summary} [อ่านใหม่ {took:.1f}s]")

                if parsed_ok:
                    # cache เก็บ 'rates' ดิบ (ผล OCR ล้วน) — apply_manual ทีหลังเสมอ ไม่งั้น cache จะปนค่าที่คนกรอก
                    # เข้าไป แล้วสืบไม่ได้อีกว่าเลขไหนมาจากเครื่องอ่าน เลขไหนมาจากคน (ดู common.py หัวข้อ manual override)
                    # — ไม่ cache ไฟล์ที่ parser อ่านไม่ได้เลย กันรอบถัดไปนึกว่าพาร์สสำเร็จทั้งที่จริงมาจาก manual ล้วน ๆ
                    new_cache[fname] = {"sha256": sha, "targets_sig": tgt_sig,
                                        "parser_sig": parser_sig, "rates": rates}
                    # เซฟ cache ระหว่างทางทุก CACHE_SAVE_EVERY ไฟล์ที่ parse ใหม่ — เดิมเซฟทีเดียวตอนจบ ถูกฆ่ากลางคัน
                    # (เคสจริง 24 พ.ย. 2569: restart คอนเทนเนอร์ตอนอ่านไป ~35/50 ไฟล์ ไฟล์ละ 40 วิ) ผลทั้งหมดหาย
                    # ต้องเริ่ม OCR ใหม่ทุกไฟล์ · เซฟแบบ merge กับ cache เดิม ไม่งั้นรายการของไฟล์ที่ยังไม่ถึงคิว
                    # (ซึ่งยังใช้ได้) จะหายไปด้วย · CSV ยังเขียนตอนจบอย่างเดียวเหมือนเดิม
                    if not from_cache:
                        fresh_since_save += 1
                        if fresh_since_save >= CACHE_SAVE_EVERY:
                            common.save_parse_cache(code, {**cache, **new_cache})
                            fresh_since_save = 0

                final_rates, applied = common.apply_manual(code, date_iso, rates)
                if applied:
                    log.info(f"[{code}] Backfill: ประกาศ {date_iso} → ใช้ค่าที่กรอกเองทับ {len(applied)} รายการ: "
                             f"{', '.join(applied)}")

                # เก็บไว้สรุปท้ายรอบ — เฉพาะไฟล์ที่ parse ใหม่จริงรอบนี้ (cache hit ไม่มี log ระหว่างทาง
                # เกิดขึ้นเลยรอบนี้ จึงไม่มีอะไรให้สรุปซ้ำ) เงื่อนไข "มีปัญหา" = มี target ขาดค่า หรือมี ERROR
                # โผล่มาระหว่างทาง (นับจาก error_tally_sink — ดู common.py)
                if not from_cache:
                    missing_keys = sorted(t["key"] for t in targets if t["key"] not in (rates or {}))
                    err_count = tally.get(date_iso, 0)
                    if missing_keys or err_count:
                        problems.append({"date": date_iso, "missing": missing_keys,
                                         "applied": applied, "errors": err_count})

            if not final_rates:
                continue  # parser อ่านไม่ได้เลยและไม่มี manual มาช่วย — ไม่มีอะไรจะเขียนลง CSV จริง ๆ

            row, _ = common.build_csv_row(date_iso, final_rates, prev_rates, targets)
            rows.append(row)
            prev_rates = {t["key"]: final_rates[t["key"]] for t in targets if t["key"] in final_rates}
            success += 1

    # เขียนทีเดียวตอนจบ — ถูกฆ่ากลางคันแล้ว CSV เดิมไม่พัง (เดิม truncate ก่อน parse)
    common.write_csv_atomic(csv_path, rows, targets)
    common.save_parse_cache(code, new_cache)
    log.info(f"[{code}] Backfill: เสร็จสิ้น {success}/{len(pdf_files)} ไฟล์ "
             f"(จาก cache {cached}, อ่านใหม่ {success - cached}) → {os.path.basename(csv_path)}")

    # สรุปท้ายรอบ — ต่อจากบรรทัด "เสร็จสิ้น" ข้างบนเสมอ (ห้ามแก้บรรทัดนั้น) พิมพ์เฉพาะเมื่อมีปัญหาจริง
    # เรียงตามวันที่ · รูปแบบบรรทัดมาจาก _log_issue_line() ตัวเดียวกับที่ run_bank() ใช้ (ทุกธนาคารเหมือนกัน)
    if problems:
        log.info(f"[{code}] ── สรุปการอ่าน: มีปัญหา {len(problems)} ฉบับ จาก {len(pdf_files)} ไฟล์ ──")
        for p in sorted(problems, key=lambda x: x["date"]):
            _log_issue_line(code, p["date"], p["missing"], p["applied"], p["errors"], indent="  ")

# ─────────────────────────── Main (parallel) ───────────────────────────
def _filter_only(banks_list: list[dict], only: set[str] | None) -> list[dict]:
    if not only:
        return banks_list
    only_up = {c.strip().upper() for c in only}
    return [b for b in banks_list if b["code"].upper() in only_up]


def main(only: set[str] | None = None):
    log.info("═" * 60)
    log.info("Run started.")
    banks_list = _filter_only(load_config(enabled_only=True), only)
    log.info(f"Banks to run: {[b['code'] for b in banks_list]}  (parallel, max_workers={MAX_WORKERS})")
    if not banks_list:
        log.info("ไม่มีธนาคารที่ต้องรัน")
        return

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = {ex.submit(_with_bank, run_bank, bank): bank["code"] for bank in banks_list}
        for fut in as_completed(futures):
            code = futures[fut]
            try:
                fut.result()
            except Exception as e:
                log.error(f"[{code}] Unexpected error: {e}")
    log.info("Run finished.")


def _parse_only_arg(argv: list[str]) -> set[str] | None:
    for i, a in enumerate(argv):
        if a == "--only" and i + 1 < len(argv):
            return {c for c in argv[i + 1].split(",") if c.strip()}
        if a.startswith("--only="):
            return {c for c in a.split("=", 1)[1].split(",") if c.strip()}
    return None


def _parse_year_arg(argv: list[str]) -> int | None:
    """--year 2025 / --year=2025 — ปีที่ไม่สมเหตุผลถือว่าไม่ได้ระบุ (กันพิมพ์ผิดแล้วสแกนมั่ว)"""
    raw = None
    for i, a in enumerate(argv):
        if a == "--year" and i + 1 < len(argv):
            raw = argv[i + 1]
        elif a.startswith("--year="):
            raw = a.split("=", 1)[1]
    try:
        year = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if not (2000 <= year <= 2100):
        log.warning(f"--year {raw} อยู่นอกช่วงที่รองรับ (2000-2100) — ข้าม")
        return None
    return year


def _parse_show_tiers_arg(argv: list[str]) -> str | None:
    for i, a in enumerate(argv):
        if a == "--show-tiers" and i + 1 < len(argv):
            return argv[i + 1].strip().upper()
    return None


def _print_tiers_report(code: str, report: list[dict]) -> None:
    """พิมพ์ผล banks.debug_tiers() ให้อ่านง่าย — ใช้ตรวจตาเทียบกับ PDF ก่อนติ๊กใช้โหมด max จริง"""
    MODE_LABELS = (
        ("cell", "ค่าเดิม (amount_m)"),
        ("max_tier", "① สูงสุดทุก tier"),
        ("top_tier", "② tier วงเงินสูงสุด"),
        ("max_all", "③ สูงสุดทุกผู้ฝาก"),
    )
    print(f"\n=== {code} — tier ที่เก็บได้ต่อ target ({len(report)} target) ===\n")
    for item in report:
        print(f"[{item['key']}] {item.get('label', item['key'])}  (ผู้ฝาก: {item.get('depositor', '-')})")
        row_found = item.get("row_found")
        if row_found:
            print(f"    แถว: {row_found}")
        results = item.get("results") or {}
        for mode_key, mode_label in MODE_LABELS:
            val = results.get(mode_key)
            if not val or val[0] is None:
                print(f"    {mode_label}: -")
            else:
                rate, desc = val
                print(f"    {mode_label}: {rate:.2f}%  ← {desc}")
        tiers = item.get("tiers") or []
        if tiers:
            print(f"    tier ที่เก็บได้ ({len(tiers)}):")
            for t in tiers:
                cols = "  ".join(f"{k}={v}" for k, v in (t.get("col_values") or {}).items())
                print(f"      - {t.get('desc', '')}  [{cols}]")
        print()


def backfill_all(banks_list: list[dict], year: int | None = None):
    """backfill หลายธนาคารพร้อมกัน — แต่ละธนาคารเขียน CSV/cache คนละไฟล์ จึงไม่ชนกัน
    (ความช้าอยู่ที่การ parse ไม่ใช่ I/O — BBL ต้อง OCR, SCB/KBANK/KTB ต้องถอดข้อความ PDF)"""
    log.info(f"Backfill: {[b['code'] for b in banks_list]}  (parallel, max_workers={MAX_WORKERS})")
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = {ex.submit(_with_bank, backfill_bank, bank, year): bank["code"]
                   for bank in banks_list}
        for fut in as_completed(futures):
            code = futures[fut]
            try:
                fut.result()
            except Exception as e:
                log.error(f"[{code}] Backfill ล้มเหลว: {e}")


if __name__ == "__main__":
    common.enable_log_rotation()  # monitor เป็นโปรเซสเดียวที่หมุนไฟล์ log — ดู common._WeeklyLogHandler
    argv = sys.argv[1:]
    if "--test-email" in argv:
        ok = send_email(*build_test_email())
        sys.exit(0 if ok else 1)
    elif "--backfill" in argv:
        only = _parse_only_arg(argv)
        year = _parse_year_arg(argv)
        backfill_all(_filter_only(load_config(enabled_only=True), only), year)
    elif "--show-tiers" in argv:
        code = _parse_show_tiers_arg(argv)
        if not code:
            log.error("--show-tiers ต้องระบุรหัสธนาคาร เช่น --show-tiers SCB")
            sys.exit(1)
        bank = next((b for b in load_config(enabled_only=False) if b["code"].upper() == code), None)
        if bank is None:
            log.error(f"ไม่พบธนาคารรหัส '{code}' ใน banks_config.json")
            sys.exit(1)
        pdf_dir, _ = get_bank_paths(bank["code"])
        prefix = f"{bank['code'].lower()}_deposit_"
        pdf_files = sorted(f for f in os.listdir(pdf_dir) if f.startswith(prefix) and f.endswith(".pdf")) \
            if os.path.isdir(pdf_dir) else []
        if not pdf_files:
            log.error(f"[{code}] ไม่พบ PDF ใน {pdf_dir}")
            sys.exit(1)
        latest_fname = pdf_files[-1]  # ชื่อไฟล์มีวันที่ ISO ต่อท้าย เรียงแล้ว = ล่าสุดอยู่ท้ายสุด
        with open(os.path.join(pdf_dir, latest_fname), "rb") as f:
            pdf_bytes = f.read()
        log.info(f"[{code}] --show-tiers: อ่าน {latest_fname}")
        report = banks.debug_tiers(bank, pdf_bytes)
        if report is None:
            print(f"[{code}] parser นี้ยังไม่รองรับ --show-tiers (ยังไม่ได้แยก collect/pick)")
        else:
            _print_tiers_report(code, report)
    elif "--discover-year" in argv:
        only = _parse_only_arg(argv)
        year = _parse_year_arg(argv)
        for bank in _filter_only(load_config(enabled_only=True), only):
            code = bank["code"]
            with bank_log_context(code):
                saved = banks.discover_year(bank, year)
                if saved is None:
                    log.info("ไม่รองรับการค้นหาประวัติทั้งปีแบบละเอียด")
                    continue
                log.info(f"พบไฟล์ใหม่ {len(saved)} ไฟล์: {', '.join(saved) or '-'}")
                if saved:
                    backfill_bank(bank)  # rebuild CSV ให้รวมไฟล์ใหม่ที่เพิ่งดาวน์โหลดมา
    else:
        main(only=_parse_only_arg(argv))
