#!/usr/bin/env python3
"""
main.py — FastAPI backend สำหรับเว็บ Dashboard ติดตามอัตราดอกเบี้ยเงินฝาก

หน้า (สาธารณะ — ไม่ต้อง login):
  /?month=YYYY-MM  Overview — สรุปรายเดือน: ประกาศกี่ครั้ง · อัตราไหนเปลี่ยน · รายการที่ประกาศซ้ำในเดือนเดียว
  /bank/{code}     รายละเอียด — กราฟแนวโน้ม (Chart.js) + ตารางประวัติ + ลิงก์ PDF

หน้า/API (เฉพาะผู้ดูแลที่ login แล้ว — ดู auth.py, ยืนยันตัวตนด้วย OTP ทางอีเมล):
  /config          จัดการ rate_targets / enabled / ลิงก์ดาวน์โหลด
  /email           ตั้งค่าผู้รับอีเมลแจ้งเตือน + ช่องทางส่ง (SMTP provider) + ทดสอบส่งอีเมล
  /logs            ดู log + ปุ่มรันตรวจสอบ
  /api/config, /api/config/view, /api/settings, /api/logs, /api/run, /api/run/status, /api/test-email
"""

import os, sys, re, subprocess, threading, time
from datetime import datetime

from fastapi import FastAPI, Request, HTTPException, Depends, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import data_access as da
from . import thaidate
from . import auth
from .. import version
from ..monitor import common

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")
LOCK_PATH = os.path.join(da.DATA_DIR, "run.lock")

# path ของ python + module ที่ใช้ trigger monitor เป็น subprocess
PY = sys.executable
MONITOR_MODULE = "app.monitor.rate_monitor"
PROJECT_ROOT = os.path.dirname(os.path.dirname(BASE_DIR))  # .../CheckRate

# เพดานเวลาของงานที่ spawn จากหน้าเว็บ — discover-year ของทั้งปีใช้เวลาหลายสิบนาทีได้
# (SCB/KTB หน่วง 6-8 วิ/request, KBANK probe รายวัน) เดิมตั้งไว้ 600 วิตายตัว จึงถูกฆ่ากลางคันบ่อย
JOB_TIMEOUT_SEC = int(os.environ.get("MONITOR_JOB_TIMEOUT", "3600") or "3600")

def _cookie_kwargs(env: dict | None = None) -> dict:
    """แปลง env COOKIE_SECURE/SESSION_MAX_AGE_DAYS เป็น kwargs ของ SessionMiddleware — แยกเป็นฟังก์ชัน
    บริสุทธิ์ (รับ env dict ได้ ไม่ใช่แค่ os.environ) เพื่อ unit test ได้โดยไม่ต้องสร้าง FastAPI app ใหม่
    ทั้งตัว (ค่าที่ได้ถูก bake เข้า SessionMiddleware ตอน construct ครั้งเดียว เปลี่ยน env ทีหลังไม่มีผล)

    COOKIE_SECURE ค่าเริ่มต้น 0 (dev/LAN ที่ไม่มี HTTPS พังทันทีถ้าบังคับ Secure — cookie จะไม่ถูกส่งเลย)
    ต้องตั้งเป็น 1 เองถ้าเปิดผ่าน reverse proxy/Cloudflare Tunnel ที่มี HTTPS จริง ไม่งั้น session cookie
    วิ่ง plaintext บน LAN ได้ตลอดอายุ cookie (เดิม 30 วัน — ลดเหลือ 7 วันเป็นค่าเริ่มต้นด้วย ปรับได้ผ่าน
    SESSION_MAX_AGE_DAYS)"""
    env = os.environ if env is None else env
    secure = (env.get("COOKIE_SECURE", "0") or "0").strip().lower() in ("1", "true", "yes")
    max_age_days = int(env.get("SESSION_MAX_AGE_DAYS", "7") or "7")
    return {"max_age": max_age_days * 24 * 3600, "same_site": "lax", "https_only": secure}


def _docs_enabled(env=None) -> bool:
    """/docs /redoc /openapi.json เปิดเฉพาะตอนพัฒนา (ENABLE_DOCS=1) — ค่าเริ่มต้นปิด
    เพราะ openapi.json แจกแจง endpoint แอดมินทั้งหมดให้คนนอกเห็น"""
    env = os.environ if env is None else env
    return (env.get("ENABLE_DOCS", "") or "").strip().lower() in ("1", "true", "yes")


_docs = _docs_enabled()
app = FastAPI(title="CheckRate — Deposit Rate Dashboard",
              docs_url="/docs" if _docs else None,
              redoc_url="/redoc" if _docs else None,
              openapi_url="/openapi.json" if _docs else None)

# บรรทัดแรกของ log ทุกครั้งที่เว็บบูต — ตอบ "คอนเทนเนอร์ที่รันอยู่เป็นโค้ดชุดไหน" ได้จาก log อย่างเดียว
# โดยไม่ต้องเปิดเว็บ (deploy บน NAS แล้ว restart loop จะเห็นตรงนี้ก่อนใครเพื่อน)
_build = version.build_info()
common.log.info("CheckRate %s · แก้ไขล่าสุด %s · ที่มาของข้อมูลเวอร์ชัน: %s",
                _build["label"], _build["date"] or "ไม่ทราบ", _build["source"])

_cookie_kw = _cookie_kwargs()
if not _cookie_kw["https_only"]:
    common.log.warning(
        "COOKIE_SECURE ไม่ได้เปิด — session cookie ไม่มี flag Secure วิ่ง plaintext ได้ถ้าเข้าเว็บผ่าน "
        "HTTP ถ้าเปิดใช้งานผ่าน reverse proxy/Cloudflare Tunnel ที่มี HTTPS จริง ให้ตั้ง COOKIE_SECURE=1"
    )
app.add_middleware(SessionMiddleware, secret_key=auth.session_secret(), **_cookie_kw)

# CSP: script-src รัดเป็น 'self' ล้วนแล้ว (SEC-15) — inline <script> ทั้งหมด (base.html นาฬิกา footer,
# bank_detail.html อัปโหลด PDF) ย้ายออกไปเป็น static/js/clock.js กับ static/js/upload.js หมดแล้ว
# ยืนยันด้วย grep ว่าไม่มี <script> ไม่มี src เหลือ และไม่มี inline event handler (onclick= ฯลฯ) เลย
# ทั้ง repo — ถ้าจะเพิ่ม inline script ใหม่ในอนาคต ต้องย้ายไปไฟล์ static แทนเสมอ ไม่งั้นโดน CSP บล็อก
# style-src ยังคง 'unsafe-inline' ไว้ก่อน (inline style="" ~10 จุดในหลาย template ยังไม่ได้ย้าย —
# ผลกระทบต่ำกว่า script-src มากเพราะเปลี่ยนแค่หน้าตา ไม่รันโค้ดได้) img-src เผื่อ data: ให้
# background-image แบบ inline SVG ใน style.css, ไม่มี CDN ไหนเลย (ฟอนต์/โลโก้ self-host หมด)
_CSP = ("default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'")


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = _CSP
    return response


app.add_exception_handler(auth.LoginRequired, auth.login_required_handler)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
def _is_safe_link(url: str | None) -> bool:
    """True เฉพาะ http(s) URL — ใช้ในเทมเพลตกันแสดงปุ่มลิงก์ที่ scheme อันตราย (javascript:/data:)
    เป็นชั้นสำรองของการตรวจตอนรับเข้าใน api_request — กันข้อมูลเก่าที่หลุดเข้ามาก่อนแก้ด้วย"""
    return bool(url) and url.strip().lower().startswith(("http://", "https://"))


def _version_context(request: Request) -> dict:
    """ส่ง build info เข้าทุก template — footer ของ base.html แสดงเวอร์ชัน + วันที่แก้ไขล่าสุด
    (build_info() cache ไว้ทั้ง process แล้ว จึงไม่ยิง git ซ้ำทุก request)"""
    return {"build": version.build_info()}


templates = Jinja2Templates(directory=TEMPLATES_DIR,
                            context_processors=[auth.auth_context, _version_context])
templates.env.filters.update(thaidate.FILTERS)   # thai_date / thai_month / thai_datetime ...
templates.env.tests["safe_link"] = _is_safe_link
auth.configure(templates)
app.include_router(auth.router)


# ─────────────────────────── Job manager (run monitor) ───────────────────────────
_job_lock = threading.Lock()
_job: dict = {
    "running": False, "kind": None, "only": None,
    "started": None, "finished": None, "returncode": None, "output": "",
}


def _fmt_rate(v):
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return None


def _run_monitor_thread(args: list[str], kind: str, only: str | None):
    """รัน monitor เป็น subprocess, เก็บ output ลง _job"""
    try:
        with open(LOCK_PATH, "w") as f:
            f.write(f"{kind} {datetime.now().isoformat(timespec='seconds')}\n")
    except OSError:
        pass

    env = dict(os.environ)
    env["DATA_DIR"] = da.DATA_DIR
    env["PYTHONPATH"] = PROJECT_ROOT + os.pathsep + env.get("PYTHONPATH", "")
    try:
        proc = subprocess.run(
            [PY, "-m", MONITOR_MODULE, *args],
            cwd=PROJECT_ROOT, env=env,
            capture_output=True, text=True, timeout=JOB_TIMEOUT_SEC,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        # แยก code ให้ต่างจาก error อื่น — เดิมเป็น -1 ทั้งคู่ ทำให้แยกไม่ออกว่า "งานยาวเกิน"
        # หรือ "พังจริง" (อาการเดิม: backfill ทุกธนาคารเกิน 600 วิ → ถูกฆ่าก่อนถึง BBL)
        out, rc = (f"หมดเวลา (timeout {JOB_TIMEOUT_SEC}s) — งานถูกยกเลิกกลางคัน "
                   f"ปรับเพิ่มได้ด้วย env MONITOR_JOB_TIMEOUT"), -2
    except Exception as e:
        out, rc = f"error: {e}", -1

    with _job_lock:
        _job.update(running=False, finished=datetime.now().isoformat(timespec="seconds"),
                    returncode=rc, output=out)
    try:
        os.remove(LOCK_PATH)
    except OSError:
        pass


def _start_job(args: list[str], kind: str, only: str | None) -> bool:
    with _job_lock:
        if _job["running"]:
            return False
        _job.update(running=True, kind=kind, only=only,
                    started=datetime.now().isoformat(timespec="seconds"),
                    finished=None, returncode=None, output="")
    t = threading.Thread(target=_run_monitor_thread, args=(args, kind, only), daemon=True)
    t.start()
    return True


# ─────────────────────────── Overview (สรุปรายเดือน) ───────────────────────────
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _logo_url(code: str) -> str | None:
    """โลโก้ธนาคารที่ดึงมาด้วย tools/fetch_logos.py — ไม่มีไฟล์ → None (template ใช้ monogram แทน)"""
    fname = f"{code.lower()}.png"
    if os.path.isfile(os.path.join(STATIC_DIR, "img", "logos", fname)):
        return f"/static/img/logos/{fname}"
    return None


def _month_options(code: str | None = None) -> list[str]:
    """ทุกเดือนแบบต่อเนื่องของทุกธนาคารรวมกัน — ใหม่ → เก่า (ระบุ code = เฉพาะธนาคารนั้น)

    ช่วง = เดือนของประกาศแรกสุด → เดือนล่าสุดที่มีประกาศ **หรือเดือนปัจจุบัน แล้วแต่อันไหนใหม่กว่า**
    (กฎเดียวกับ `_month_options_counted`) — เดิมคืนเฉพาะเดือนที่มีประกาศ พอขึ้นเดือนใหม่แล้วยังไม่มี
    ธนาคารไหนออกประกาศ เดือนปัจจุบันจะไม่อยู่ในลิสต์เลย หน้า overview จึงค้างอยู่ที่เดือนก่อนหน้า
    """
    codes = [code] if code else [b["code"] for b in da.load_banks()]
    months = {m for c in codes for r in da.read_history(c)
              if _MONTH_RE.match(m := (r.get("effective_date") or "")[:7])}
    if not months:
        return []

    first, last = min(months), max(max(months), datetime.now().strftime("%Y-%m"))
    y, m = int(first[:4]), int(first[5:7])
    ly, lm = int(last[:4]), int(last[5:7])

    out = []
    while (y, m) <= (ly, lm):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return list(reversed(out))


def _month_options_counted(code: str, include_future: bool = False) -> list[dict]:
    """ทุกเดือนแบบต่อเนื่อง (ไม่ข้ามเดือนที่ไม่มีประกาศ) พร้อมจำนวนประกาศ — ใหม่ → เก่า

    ช่วง = เดือนของประกาศแรกสุด → เดือนล่าสุดที่มีประกาศ หรือเดือนปัจจุบัน (แล้วแต่อันไหนใหม่กว่า)
    เดือนที่ไม่มีประกาศได้ count = 0 แต่ยังต้องเลือกได้ เพราะหน้า bank ยังแสดงอัตราที่ยกมาจากเดือนก่อนได้
    """
    counts: dict[str, int] = {}
    for r in da.read_history(code, include_future):
        m = (r.get("effective_date") or "")[:7]
        if _MONTH_RE.match(m):
            counts[m] = counts.get(m, 0) + 1
    if not counts:
        return []

    now = datetime.now()
    first = min(counts)
    last = max(max(counts), now.strftime("%Y-%m"))
    y, m = int(first[:4]), int(first[5:7])
    ly, lm = int(last[:4]), int(last[5:7])

    out = []
    while (y, m) <= (ly, lm):
        key = f"{y:04d}-{m:02d}"
        out.append({"value": key, "count": counts.get(key, 0)})
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return list(reversed(out))


# ประเภทลูกค้า (depositor) ใน banks_config.json สะกดไม่ตรงกันข้ามธนาคาร
# (KBANK ใช้ "หน่วยงาน ราชการ" ส่วน SCB/KTB/BBL ใช้ "ราชการ") — normalize ตอนแสดงผลเท่านั้น
# ไม่แตะ config เพราะค่านั้นเป็นข้อความอิสระที่ผู้ใช้พิมพ์เองได้จากหน้า /config
def _depositor_pill(value: str | None) -> dict:
    """คืน {slug, label} สำหรับ pill ประเภทลูกค้า — ค่าที่ไม่รู้จักได้ slug 'other' แต่ยังแสดงข้อความเดิม"""
    label = (value or "").strip() or "บุคคลธรรมดา"
    if "ราชการ" in label:
        return {"slug": "gov", "label": "ราชการ"}
    if "กองทุน" in label:
        return {"slug": "fund", "label": "กองทุน"}
    if "บุคคลธรรมดา" in label:
        return {"slug": "person", "label": "บุคคลธรรมดา"}
    if "นิติบุคคล" in label:
        return {"slug": "corp", "label": label}
    return {"slug": "other", "label": label}


def _target_label(t: dict) -> str:
    return t.get("alias") or t.get("label") or t["key"]


def _bank_month_summary(bank: dict, month: str) -> dict:
    """สรุปของธนาคารหนึ่งในเดือนหนึ่ง: ประกาศกี่ครั้ง · อัตราไหนเปลี่ยนบ้าง · เปลี่ยนกี่ครั้ง

    1 แถวใน CSV = ประกาศ 1 ฉบับ (dedupe ด้วย effective_date มาแล้วจาก monitor)
    'ครั้งก่อน' = อัตราจากประกาศฉบับสุดท้าย **ก่อน** เดือนนี้ (baseline) ไม่ใช่แถวก่อนหน้าใน CSV
    จึงคำนวณ net จากค่า rate_* เอง ไม่ใช้คอลัมน์ change_* (นั่นเทียบแถวต่อแถว)
    """
    code = bank["code"]
    rows = da.read_history(code)
    base = {"bank": bank, "logo": _logo_url(code), "has_data": bool(rows),
            # error ที่ค้างอยู่จาก monitor รอบล่าสุด (None = ปกติ) — การ์ดหน้า / โชว์ป้าย, หน้า /bank โชว์แถบ
            "error_status": da.error_status(code)}
    if not rows:
        return base | {"announce_count": 0, "products": [], "products_all": [],
                       "changed_items": 0, "total_times": 0, "net_sum": 0.0, "up": 0, "down": 0,
                       "last_announce": None, "tracked_since": None, "no_prev": False,
                       "unreadable": []}

    before = [r for r in rows if (r.get("effective_date") or "")[:7] < month]
    in_month = [r for r in rows if (r.get("effective_date") or "")[:7] == month]
    baseline = before[-1] if before else None       # ไม่มีประกาศก่อนหน้าเลย → ไม่มีอะไรให้เทียบ
    latest_in_month = in_month[-1] if in_month else None

    products_all = []
    unreadable = []   # target ที่ประกาศล่าสุดของเดือนนี้อ่านค่าไม่ได้ (ช่องว่างใน CSV) — ไม่ใช่ "ไม่มีประกาศ"
    for t in bank.get("rate_targets", []):
        key = t["key"]
        prev = _fmt_rate(baseline.get(key)) if baseline else None
        last, timeline = prev, []
        for r in in_month:
            v = _fmt_rate(r.get(key))
            if v is None:
                continue
            if last is not None and float(v) != float(last):
                timeline.append({"date": r.get("effective_date"), "before": last, "after": v,
                                 "delta": round(float(v) - float(last), 2)})
            last = v
        net = round(float(last) - float(prev), 2) if (last and prev) else None
        # ระวัง: loop ข้างบนข้ามค่าว่างไปเงียบ ๆ (v is None: continue) ทำให้ 'last' ถูกยกมาจากประกาศ
        # ก่อนหน้าโดยผู้ใช้ไม่รู้ตัว — เช็คตรงนี้แยกจากค่า 'last' ว่าแถวล่าสุดจริง ๆ ของเดือนว่างหรือไม่
        if latest_in_month is not None and _fmt_rate(latest_in_month.get(key)) is None:
            unreadable.append(_target_label(t))
        products_all.append({
            "label": _target_label(t),
            "depositor": t.get("depositor") or "บุคคลธรรมดา",   # ไม่ระบุใน config = อัตราของบุคคลธรรมดา
            "dep": _depositor_pill(t.get("depositor")),
            "key": key, "previous": prev, "current": last,
            "net": net, "times": len(timeline), "timeline": timeline,
        })

    changed = [p for p in products_all if p["times"]]   # 2a/5a: สถิติทั้งหมดนับจากรายการที่เปลี่ยนจริง
    last_row = in_month[-1] if in_month else baseline   # เดือนที่ไม่มีประกาศ → อ้างฉบับสุดท้ายก่อนหน้า
    # "เปลี่ยนกี่ครั้ง" ของธนาคาร = นับตามวันที่ประกาศ ไม่ใช่ผลรวม times รายผลิตภัณฑ์ —
    # ประกาศฉบับเดียวที่ทำให้หลายผลิตภัณฑ์ขยับพร้อมกัน คือการเปลี่ยนแปลง 1 ครั้ง
    change_dates = {e["date"] for p in changed for e in p["timeline"]}
    return base | {
        "announce_count": len(in_month),
        # วันที่ของประกาศที่คอลัมน์ "ครั้งก่อน"/"ปัจจุบัน" อ้างถึง — หัวตารางเอาไปแสดงใต้ชื่อคอลัมน์
        # เดือนที่ไม่มีประกาศ: ค่าปัจจุบันคือค่าที่ยกมาจาก baseline ทั้งคู่จึงเป็นวันเดียวกัน
        "prev_date": baseline.get("effective_date") if baseline else None,
        "cur_date": last_row.get("effective_date") if last_row else None,
        "last_announce": last_row.get("effective_date") if last_row else None,
        "tracked_since": rows[0].get("effective_date"),
        "products": changed,          # overview — เฉพาะที่เปลี่ยน
        "products_all": products_all,  # bank detail — ทุกระยะ รวมที่คงเดิม
        "changed_items": len(changed),
        "total_times": len(change_dates),
        "net_sum": round(sum(p["net"] for p in changed if p["net"] is not None), 2),
        "up": sum(1 for p in changed if p["net"] and p["net"] > 0),
        "down": sum(1 for p in changed if p["net"] and p["net"] < 0),
        "no_prev": bool(in_month and baseline is None),   # เดือนที่มีประกาศแรกสุดในประวัติ
        "unreadable": unreadable,
    }


def _build_overview(month: str, options: list[str]) -> dict:
    """ประกอบ context ของหน้า overview ทั้งหน้า (การ์ดธนาคาร + ตารางกลุ่ม + KPI หัวหน้า)"""
    summaries = [_bank_month_summary(b, month) for b in da.load_banks()]
    active = [s for s in summaries if s["has_data"] and s["bank"].get("enabled")]
    checked = [da.last_checked(s["bank"]["code"]) for s in summaries if s["has_data"]]

    return {
        "month": month,
        "month_options": options,
        "banks": active,               # other (ปิดใช้งาน/ยังไม่มีข้อมูล) ถูกกรองทิ้ง — ไม่แสดงในหน้า overview
        "kpi": {
            "announcements": sum(s["announce_count"] for s in active),
            "changed_items": sum(s["changed_items"] for s in active),
            "up": sum(s["up"] for s in active),
            "down": sum(s["down"] for s in active),
            "banks_announced": sum(1 for s in active if s["announce_count"]),
            "banks_total": len(active),
            "last_checked": max((c for c in checked if c), default=None),
        },
    }


@app.get("/", response_class=HTMLResponse)
def overview(request: Request, month: str | None = None):
    options = _month_options()
    if not (month and _MONTH_RE.match(month)):
        month = options[0] if options else datetime.now().strftime("%Y-%m")
    ctx = _build_overview(month, options)
    return templates.TemplateResponse(request, "overview.html", ctx | {"active": "overview"})


# ─────────────────────────── Bank detail ───────────────────────────
@app.get("/bank/{code}", response_class=HTMLResponse)
def bank_detail(request: Request, code: str, month: str | None = None):
    bank = da.get_bank(code)
    if bank is None:
        raise HTTPException(404, f"ไม่พบธนาคาร {code}")

    history = da.read_history(code)
    targets = bank.get("rate_targets", [])

    pdf_years = da.list_pdfs_by_year(code)

    options = _month_options_counted(bank["code"])
    values = [o["value"] for o in options]
    if not (month and _MONTH_RE.match(month)):
        month = values[0] if values else datetime.now().strftime("%Y-%m")
    summary = _bank_month_summary(bank, month)

    # ข้อมูลกราฟ: labels = วันที่ไทย (โชว์), dates = ISO (ให้ JS คำนวณช่วงเวลา) — ส่งประวัติทั้งหมด
    # ไม่ slice เพราะปุ่มช่วงเวลา "ทั้งหมด" ต้องมีข้อมูลครบ การกรองตามช่วงทำใน detail.js แทน
    dates = [r.get("effective_date", "") for r in history]
    labels = [thaidate.thai_date(d) for d in dates]
    datasets = []
    for t in targets:
        key = t["key"]
        series = []
        for r in history:
            v = _fmt_rate(r.get(key))
            series.append(float(v) if v is not None else None)
        # tenor ส่งไปให้แผงเลือกเส้น (10b) เรียงตาม "ระยะฝาก" ได้ — อีก 2 แบบ (เปลี่ยนแปลงล่าสุด /
        # อัตราสูง→ต่ำ) คำนวณจาก data ใน detail.js เองได้ ไม่ต้องส่งเพิ่ม
        datasets.append({"key": key, "label": _target_label(t),
                         "tenor": t.get("tenor_months"),
                         "dep": _depositor_pill(t.get("depositor")), "data": series})

    return templates.TemplateResponse(request, "bank_detail.html", {
        "active": "overview", "bank": bank, "targets": targets,
        "item": summary, "month": month, "month_options": options,
        "chart_labels": labels, "chart_dates": dates, "chart_datasets": datasets, "has_data": bool(history),
        "last_checked": da.last_checked(code),
        "supports_discover_year": da.supports_discover_year(bank),
        "pdf_years": pdf_years,
        "pdf_count": sum(len(g["files"]) for g in pdf_years),
        "year_options": _year_options(),
    })


# ─────────────────────────── PDF serving ───────────────────────────
@app.get("/pdf/{code}/{filename}")
def serve_pdf(code: str, filename: str):
    # กัน path traversal
    if "/" in filename or "\\" in filename or ".." in filename or not filename.lower().endswith(".pdf"):
        raise HTTPException(400, "ชื่อไฟล์ไม่ถูกต้อง")
    bank = da.get_bank(code)
    if bank is None:
        raise HTTPException(404, "ไม่พบธนาคาร")
    path = da.pdf_abspath(bank["code"], filename)
    if not os.path.isfile(path):
        raise HTTPException(404, "ไม่พบไฟล์ PDF")
    # content_disposition_type="inline" สำคัญ: ค่าเริ่มต้นของ Starlette คือ "attachment" ซึ่งสั่งให้
    # เบราว์เซอร์ "ดาวน์โหลด" แม้ลิงก์จะเป็น target="_blank" (แท็บใหม่เปิดแล้วปิดทันที)
    # inline = เปิดดูใน PDF viewer ของเบราว์เซอร์ — filename ยังคงไว้เพื่อให้ชื่อไฟล์ถูกต้องตอนกดเซฟ
    return FileResponse(path, media_type="application/pdf", filename=filename,
                        content_disposition_type="inline")


# ─────────────────────────── Manual override (admin กรอกค่าเอง) ───────────────────────────
# สำหรับค่าที่ OCR/parser อ่านไม่ได้จริง ๆ (ปล่อยว่างไว้ในเดือน ๆ นั้น — ดู _bank_month_summary
# คีย์ 'unreadable') หรืออ่านผิด (เช่น '1.25' → 'L25') — เก็บแยกไฟล์จาก parse cache โดยเจตนา
# (ดูรายละเอียดใน common.py) แก้แล้วสั่ง backfill รอบเดียวผ่าน _start_job เดิม (เร็วมาก เพราะ cache hit)
_MANUAL_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@app.get("/bank/{code}/manual", response_class=HTMLResponse, dependencies=[Depends(auth.require_admin_page)])
def bank_manual_page(request: Request, code: str, month: str | None = None):
    bank = da.get_bank(code)
    if bank is None:
        raise HTTPException(404, f"ไม่พบธนาคาร {code}")

    targets = bank.get("rate_targets", [])
    history = da.read_history(code, include_future=True)   # เก่า → ใหม่ · admin แก้ฉบับล่วงหน้าได้ก่อนส่งอีเมล
    manual = da.load_manual(code)

    # เดือนที่แก้ได้จริง = เดือนที่มีแถวใน CSV เท่านั้น (ต่างจาก bank_detail ที่โชว์เดือนว่างได้
    # เพราะยกค่าจากเดือนก่อนมา — หน้านี้ไม่มีอะไรให้แก้ถ้าเดือนนั้นไม่มีประกาศ)
    month_options = [o for o in _month_options_counted(bank["code"], include_future=True) if o["count"] > 0]
    month_values = [o["value"] for o in month_options]
    if month != "all" and not (month and _MONTH_RE.match(month) and month in month_values):
        month = month_values[0] if month_values else "all"

    rows = []
    for r in reversed(history):       # ใหม่ → เก่า อ่านง่ายกว่าตอนไล่หาประกาศล่าสุด
        date = r.get("effective_date") or ""
        if month != "all" and not date.startswith(month):
            continue
        overrides = manual.get(date) or {}
        cells = {}
        for t in targets:
            key = t["key"]
            raw = (r.get(key) or "").strip()
            # ค่าที่กรอกเองชนะค่าใน CSV เสมอ — CSV ตามหลังอยู่หนึ่งจังหวะ (backfill เพิ่งถูก trigger
            # ตอนบันทึก ยังไม่เขียนไฟล์เสร็จ หรือไม่ได้เริ่มเลยเพราะ _start_job มีสล็อตเดียว)
            # ถ้าอ่านจาก CSV อย่างเดียว หน้าจอหลังบันทึกจะเด้งกลับไปโชว์ค่าเดิมที่เพิ่งแก้ทิ้ง
            ov = overrides.get(key)
            if ov is not None:
                val = ov.get("value") if isinstance(ov, dict) else ov
                try:
                    raw = f"{float(val):.2f}"     # ให้ตรงรูปแบบเดียวกับที่ append_to_csv เขียน
                except (TypeError, ValueError):
                    pass
            cells[key] = {"value": raw, "empty": not raw, "manual": key in overrides}
        rows.append({"date": date, "cells": cells,
                     "pdf_name": f"{code.lower()}_deposit_{date}.pdf"})

    return templates.TemplateResponse(request, "manual.html", {
        "active": "overview", "bank": bank, "targets": targets, "rows": rows,
        "rate_min": da.MANUAL_RATE_MIN, "rate_max": da.MANUAL_RATE_MAX,
        "month": month, "month_options": month_options, "total_rows": len(history),
    })


@app.post("/api/manual/{code}", dependencies=[Depends(auth.require_admin_api)])
async def api_manual_save(code: str, request: Request):
    bank = da.get_bank(code)
    if bank is None:
        raise HTTPException(404, f"ไม่พบธนาคาร {code}")
    try:
        body = await request.json() or {}
    except Exception:
        raise HTTPException(400, "รูปแบบข้อมูลไม่ถูกต้อง")
    if not isinstance(body, dict):
        raise HTTPException(400, "รูปแบบข้อมูลไม่ถูกต้อง")

    valid_keys = {t["key"] for t in bank.get("rate_targets", [])}
    admin_email = request.session.get("admin_email")
    now = datetime.now().isoformat(timespec="seconds")

    data = da.load_manual(code)
    changed = 0
    for date_iso, fields in body.items():
        if not _MANUAL_DATE_RE.match(str(date_iso)) or not isinstance(fields, dict):
            continue
        for key, raw_value in fields.items():
            if key not in valid_keys:
                continue
            if raw_value is None or raw_value == "":
                # ค่าว่าง = ลบ override (กลับไปใช้ผล OCR ดิบตามเดิม) — ไม่ใช่ error
                if date_iso in data and key in data[date_iso]:
                    del data[date_iso][key]
                    if not data[date_iso]:
                        del data[date_iso]
                    changed += 1
                continue
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                raise HTTPException(400, f"ค่า '{raw_value}' ของ {date_iso}/{key} ไม่ใช่ตัวเลข")
            if not (da.MANUAL_RATE_MIN <= value <= da.MANUAL_RATE_MAX):
                raise HTTPException(400, f"ค่า {value} ของ {date_iso}/{key} อยู่นอกช่วงที่รับได้ "
                                        f"({da.MANUAL_RATE_MIN:g}-{da.MANUAL_RATE_MAX:g})")
            data.setdefault(date_iso, {})[key] = {"value": value, "by": admin_email, "at": now}
            changed += 1

    da.save_manual(code, data)

    backfill_started = False
    if changed:
        # rebuild CSV ให้ค่าที่เพิ่งกรอกมีผลทันที — ใช้ job queue เดิม (เร็วมากเพราะ parse cache hit,
        # apply_manual ทับค่าตอนอ่านจาก cache อยู่แล้ว ไม่ต้อง OCR ใหม่)
        backfill_started = _start_job(["--backfill", "--only", code], kind="backfill", only=code)

    return {"ok": True, "changed": changed, "backfill_started": backfill_started}


# ─────────────────────────── Upload ประกาศเอง (admin) ───────────────────────────
# กรณีดาวน์โหลดจากเว็บธนาคารอัตโนมัติไม่ได้ (bot-protection/URL เปลี่ยน) หรือมีไฟล์ประกาศย้อนหลังที่
# discover-year หาไม่เจอ — แนวทางเดียวกับ manual override: เซฟไฟล์ลง pdfs/{CODE}/ แล้ว trigger
# --backfill --only CODE (ไฟล์อื่น cache hit จึงเร็ว) ชื่อไฟล์ = source of truth ของประวัติ
# (--backfill เอาวันที่จากชื่อไฟล์) จึง "ห้ามเขียนทับเงียบ ๆ" — ถ้าซ้ำต้องให้ผู้ใช้ยืนยันก่อน
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@app.post("/api/upload/{code}", dependencies=[Depends(auth.require_admin_api)])
async def api_upload_pdf(code: str,
                         file: UploadFile = File(...),
                         date: str = Form(""),
                         overwrite: str = Form("")):
    bank = da.get_bank(code)
    if bank is None:
        raise HTTPException(404, f"ไม่พบธนาคาร {code}")
    if not bank.get("enabled", False):
        raise HTTPException(400, f"ธนาคาร {code} ปิดใช้งานอยู่ (enabled=false) — เปิดใช้งานก่อนจึงจะ "
                                 f"อัปโหลด/backfill ได้")

    content = await file.read(_MAX_UPLOAD_BYTES + 1)
    if len(content) > _MAX_UPLOAD_BYTES:
        raise HTTPException(400, f"ไฟล์ใหญ่เกิน {_MAX_UPLOAD_BYTES // (1024 * 1024)}MB")
    if content[:4] != b"%PDF":
        raise HTTPException(400, "ไฟล์ที่อัปโหลดไม่ใช่ PDF (ไม่ขึ้นต้นด้วย %PDF)")

    date = (date or "").strip()
    if date:
        if not _MANUAL_DATE_RE.match(date):
            raise HTTPException(400, "รูปแบบวันที่ต้องเป็น YYYY-MM-DD")
        eff = date
    else:
        eff = da.effective_date_from_pdf(bank, content)
        if not eff or not _MANUAL_DATE_RE.match(eff):
            raise HTTPException(400, "อ่านวันที่มีผลจากไฟล์อัตโนมัติไม่ได้ — กรุณาระบุวันที่เอง (YYYY-MM-DD)")

    # ไฟล์ซ้ำวันเดิม + ยังไม่ยืนยันเขียนทับ → ตอบให้หน้าเว็บถาม confirm ก่อน (ไม่เขียนทับเงียบ ๆ)
    if da.uploaded_pdf_exists(bank["code"], eff) and not overwrite:
        return {"ok": False, "exists": True, "date": eff,
                "message": f"มีไฟล์ประกาศวันที่ {eff} อยู่แล้ว — ยืนยันเพื่อเขียนทับ"}

    fname = da.save_uploaded_pdf(bank["code"], eff, content)
    # rebuild CSV ให้ไฟล์ที่เพิ่งอัปโหลดมีผล (สล็อตเดียว: งานอื่นค้างอยู่จะได้ backfill_started=false
    # ไฟล์เซฟแล้วแต่ CSV อัปเดตรอบถัดไป — เหมือนกับดักของ manual override)
    backfill_started = _start_job(["--backfill", "--only", bank["code"]], kind="backfill", only=bank["code"])
    return {"ok": True, "date": eff, "filename": fname, "backfill_started": backfill_started}


# ─────────────────────────── คำขอจากผู้ใช้ทั่วไป (public → admin รีวิว) ───────────────────────────
# public POST ตัวเดียวที่ไม่ต้อง login — กันสแปม 3 ชั้น: (1) rate limit ต่อ IP (in-memory เลียนแบบ
# OTP store ใน auth.py) (2) honeypot field 'website' (บอตกรอก คนไม่เห็น) (3) บังคับอีเมลผู้แจ้ง
# ไม่ส่งอีเมลแจ้ง admin (เลือก "หน้ารีวิวอย่างเดียว") — admin เห็นที่ /requests + badge บนเมนู
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
REQUEST_MAX_PER_HOUR = int(os.environ.get("REQUEST_MAX_PER_HOUR", "5") or "5")
_TRUST_PROXY = os.environ.get("TRUST_PROXY", "").strip().lower() in ("1", "true", "yes")
TRUSTED_PROXY_HOPS = int(os.environ.get("TRUSTED_PROXY_HOPS", "1") or "1")

_req_rl_lock = threading.Lock()
_req_rl: dict[str, list[float]] = {}   # ip → timestamps ภายใน 1 ชม.


def _client_ip(request: Request) -> str:
    """IP ผู้เรียก — หลัง reverse proxy/Docker ต้องตั้ง env TRUST_PROXY เพื่ออ่าน X-Forwarded-For
    (ไม่งั้นทุกคำขอจะเห็นเป็น IP ของ proxy ตัวเดียว rate limit จะเหมารวมทั้งเว็บ)

    เดิมอ่านตัวซ้ายสุดของ XFF — นั่นคือค่าที่ client ต้นทางใส่มาเอง ปลอมได้ตรง ๆ ถ้า proxy
    ข้างหน้าไม่ล้าง header เดิมทิ้งก่อน ทำให้ rate limit ไร้ผล เปลี่ยนเป็นนับจากขวา:
    TRUSTED_PROXY_HOPS (ค่าเริ่มต้น 1) = จำนวน proxy ที่เชื่อถือได้ระหว่างเรากับอินเทอร์เน็ต
    (ปกติมีแค่ 1 ตัวคือ reverse proxy ของเราเอง) เลือก element ที่ตำแหน่ง -(hops) จาก XFF —
    เป็นค่าที่ proxy ตัวที่เชื่อถือได้ตัวสุดท้ายเห็น "จริง ๆ" จาก peer ที่ต่อเข้ามา ไม่ใช่ค่าที่
    ใครก็ใส่เองได้ ถ้ารายการสั้นกว่าที่คาด (ตั้ง hops ผิด/proxy เดิมพัง) fallback ไป
    request.client.host — fail-closed ดีกว่าเชื่อค่าที่แก้ไขได้"""
    if _TRUST_PROXY:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            parts = [p.strip() for p in fwd.split(",") if p.strip()]
            if len(parts) >= TRUSTED_PROXY_HOPS:
                return parts[-TRUSTED_PROXY_HOPS]
    return request.client.host if request.client else "unknown"


def _rate_limited(ip: str) -> bool:
    """True ถ้า IP นี้ยิงเกิน REQUEST_MAX_PER_HOUR ในชั่วโมงที่ผ่านมา (นับรวมครั้งนี้ด้วย)"""
    now = time.time()
    with _req_rl_lock:
        if len(_req_rl) > 500:                       # กัน dict โตไม่จำกัด — ล้าง IP ที่หมดอายุแล้ว
            for k in [k for k, v in _req_rl.items() if not any(now - t < 3600 for t in v)]:
                del _req_rl[k]
        recent = [t for t in _req_rl.get(ip, []) if now - t < 3600]
        if len(recent) >= REQUEST_MAX_PER_HOUR:
            _req_rl[ip] = recent
            return True
        _req_rl[ip] = recent + [now]
        return False


@app.post("/api/request")
async def api_request(request: Request):
    """รับคำขอจากคนทั่วไป (ไม่ต้อง login) — แจ้งขออัปเดต/ค่าผิดของธนาคาร หรือเสนอธนาคารใหม่"""
    try:
        body = await request.json() or {}
    except Exception:
        raise HTTPException(400, "รูปแบบข้อมูลไม่ถูกต้อง")
    if not isinstance(body, dict):
        raise HTTPException(400, "รูปแบบข้อมูลไม่ถูกต้อง")

    # (2) honeypot: บอตกรอกช่องซ่อน → ตอบสำเร็จเหมือนกันแต่ไม่บันทึก (ไม่บอกบอตว่าโดนจับ)
    if (body.get("website") or "").strip():
        return {"ok": True}

    req_type = (body.get("type") or "").strip()
    if req_type not in da.REQUEST_TYPES:
        raise HTTPException(400, "ประเภทคำขอไม่ถูกต้อง")

    # (3) บังคับอีเมลผู้แจ้ง + ตรวจรูปแบบอย่างง่าย
    email = (body.get("email") or "").strip()
    if not _EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "กรุณากรอกอีเมลให้ถูกต้อง")

    detail = (body.get("detail") or "").strip()[:da.REQUEST_MESSAGE_MAX]
    rec = {"type": req_type, "email": email, "detail": detail}

    if req_type in ("update", "wrong"):
        bank = da.get_bank((body.get("bank_code") or "").strip())
        if bank is None:
            raise HTTPException(400, "ไม่พบธนาคารที่ระบุ")
        rec["bank_code"] = bank["code"]
    else:   # newbank
        bank_name = (body.get("bank_name") or "").strip()[:120]
        if not bank_name:
            raise HTTPException(400, "กรุณากรอกชื่อธนาคาร")
        rec["bank_name"] = bank_name
        link = (body.get("link") or "").strip()[:500]
        if link:
            # scheme ต้องเป็น http(s) เท่านั้น — กัน javascript:/data: URI ที่ฝังผ่านคำขอสาธารณะนี้
            # (endpoint นี้ไม่ต้อง login) แล้วรอ admin กด "ลิงก์อ้างอิง" ที่หน้า /requests
            if not link.lower().startswith(("http://", "https://")):
                raise HTTPException(400, "ลิงก์ต้องขึ้นต้นด้วย http:// หรือ https://")
            rec["link"] = link

    # (1) rate limit ต่อ IP — เช็คหลัง validate ผ่าน (ไม่ให้คำขอที่ผิดรูปมากินโควตา)
    if _rate_limited(_client_ip(request)):
        raise HTTPException(429, "ส่งคำขอบ่อยเกินไป กรุณาลองใหม่ภายหลัง")

    da.add_request(rec)
    return {"ok": True}


# ─────────────────────────── หน้า admin รีวิวคำขอ ───────────────────────────
_REQ_FILTERS = [("new", "ใหม่"), ("done", "ทำแล้ว"), ("closed", "ปิดงาน"), ("all", "ทั้งหมด")]


def _decorate_request(r: dict) -> dict:
    """เติมชื่อธนาคารสำหรับแสดงผล — update/wrong ดึงจาก banks_config ตาม code, newbank ใช้ชื่อที่ผู้ใช้กรอก"""
    if r.get("type") in ("update", "wrong"):
        bank = da.get_bank(r.get("bank_code") or "")
        display = bank["name"] if bank else (r.get("bank_code") or "—")
    else:
        display = r.get("bank_name") or "—"
    return {**r, "bank_display": display.replace("ธนาคาร", "") if display else display}


@app.get("/requests", response_class=HTMLResponse, dependencies=[Depends(auth.require_admin_page)])
def requests_page(request: Request, status: str | None = None):
    if status not in {"new", "done", "closed", "all"}:
        status = "new"
    items = da.load_requests()
    counts = {"new": 0, "done": 0, "closed": 0}
    for r in items:
        st = r.get("status")
        if st in counts:
            counts[st] += 1
    counts["all"] = len(items)

    shown = items if status == "all" else [r for r in items if r.get("status") == status]
    shown = [_decorate_request(r) for r in reversed(shown)]   # ใหม่→เก่า
    return templates.TemplateResponse(request, "requests.html", {
        "active": "requests", "requests": shown, "filter": status,
        "filters": _REQ_FILTERS, "counts": counts,
    })


@app.post("/api/requests/{req_id}", dependencies=[Depends(auth.require_admin_api)])
async def api_request_status(req_id: str, request: Request):
    try:
        body = await request.json() or {}
    except Exception:
        raise HTTPException(400, "รูปแบบข้อมูลไม่ถูกต้อง")
    status = (body.get("status") or "").strip()
    if status not in da.REQUEST_STATUSES:
        raise HTTPException(400, "สถานะไม่ถูกต้อง")
    if not da.set_request_status(req_id, status, request.session.get("admin_email")):
        raise HTTPException(404, "ไม่พบคำขอนี้")
    return {"ok": True, "status": status, "new_count": da.count_new_requests()}


# ─────────────────────────── Config page + API ───────────────────────────
@app.get("/config", response_class=HTMLResponse, dependencies=[Depends(auth.require_admin_page)])
def config_page(request: Request):
    return templates.TemplateResponse(request, "config.html", {
        "active": "config",
    })


@app.get("/email", response_class=HTMLResponse, dependencies=[Depends(auth.require_admin_page)])
def email_page(request: Request):
    return templates.TemplateResponse(request, "email.html", {
        "active": "email",
    })


@app.get("/api/config", dependencies=[Depends(auth.require_admin_api)])
def api_get_config():
    banks = da.load_banks()
    # โลโก้แยกออกมาต่างหาก ไม่ยัดใส่ dict ของ bank — ไม่งั้นตอนบันทึกจะถูกเขียนกลับลง banks_config.json
    logos = {b["code"]: _logo_url(b["code"]) for b in banks if b.get("code")}
    return {"banks": banks, "settings": da.load_settings(), "logos": logos, "view": da.load_config_view()}


_VALID_TARGET_MODES = {"cell", "max_tier", "top_tier", "max_all"}  # ดู CLAUDE.md หัวข้อ "อัตราสูงสุด"

# parser ที่ยังไม่รองรับโหมด max_tier/top_tier/max_all — ว่างอยู่ตอนนี้ (SCB/KTB/BAY/KBANK/BBL รองรับ
# ครบแล้ว) ธนาคารใหม่ที่ parser ยังไม่รองรับให้ใส่ parser id ที่นี่ (BBL เคยอยู่ในเซ็ตนี้เพราะเป็น OCR
# เสี่ยงอ่านค่าสูงสุดผิด — แก้แล้วด้วยกลไกโหวตข้าม OCR variant ดู bbl.py/CLAUDE.md)
# ต้องตรงกับ MAX_MODE_UNSUPPORTED_PARSERS ใน config.js เสมอ — ที่นี่กันกรณียิง POST /api/config ตรง ๆ
# ข้ามหน้าเว็บ (dropdown โหมดฝั่ง JS แค่ disable ไว้ ไม่ใช่การบังคับจริง)
_MAX_MODE_UNSUPPORTED_PARSERS = set()


def _validate_banks(banks) -> str | None:
    if not isinstance(banks, list):
        return "รูปแบบข้อมูลไม่ถูกต้อง (ต้องเป็น list ของธนาคาร)"
    for b in banks:
        code = b.get("code")
        if not code:
            return "มีธนาคารที่ไม่มี code"
        # latest_pdf_url/prev_pdf_url ปล่อยเป็น "" ได้ (ธนาคารที่มี resolve_latest_url hook) แต่ถ้ากรอก
        # มาต้องเป็น http(s) เท่านั้น — เช็คซ้ำที่นี่ (นอกจาก download_pdf() เช็คตอนรันจริง) เพื่อให้ผู้ใช้
        # เห็น error ทันทีตอนบันทึกหน้า /config ไม่ต้องรอไปเจอตอน cron รัน (กัน argument injection/SSRF
        # เข้า curl — ดู common.validate_source_url)
        for url_field in ("latest_pdf_url", "prev_pdf_url", "referer"):
            url_value = b.get(url_field)
            if url_value:
                try:
                    common.validate_source_url(url_value)
                except ValueError as e:
                    return f"[{code}] {url_field}: {e}"
        keys = []
        for t in b.get("rate_targets", []):
            k = t.get("key")
            if not k:
                return f"[{code}] มี rate target ที่ไม่มี key"
            if k == "tiers_used":
                return f"[{code}] key 'tiers_used' เป็นคีย์สงวน (ใช้ภายในผล extract_rates) ห้ามใช้"
            if k in keys:
                return f"[{code}] key ซ้ำ: {k}"
            keys.append(k)
            mode = t.get("mode", "cell")
            if mode not in _VALID_TARGET_MODES:
                return f"[{code}] target '{k}': mode '{mode}' ไม่รู้จัก"
            if mode != "cell" and b.get("parser") in _MAX_MODE_UNSUPPORTED_PARSERS:
                return f"[{code}] target '{k}': parser '{b.get('parser')}' ยังไม่รองรับโหมดอัตราสูงสุด"
            # ต้องมี row_keyword หรือ tenor_months อย่างน้อยหนึ่งอย่าง ไม่งั้นจะหาแถวไม่เจอ
            if not t.get("row_keyword") and not t.get("tenor_months"):
                return (f"[{code}] target '{k}': ต้องระบุ 'Row (ผลิตภัณฑ์/ระยะเวลา)' "
                        f"หรือ 'เดือน' อย่างน้อยหนึ่งอย่าง")
    return None


@app.post("/api/config", dependencies=[Depends(auth.require_admin_api)])
async def api_save_config(request: Request):
    payload = await request.json()
    banks = payload.get("banks")
    err = _validate_banks(banks)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    try:
        da.save_banks(banks)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return {"ok": True}


# ลำดับ/โหมดเรียงที่ยอมรับสำหรับ config_view.json (view preference ล้วน ๆ ดู data_access.py)
_VALID_CONFIG_VIEW_SORT_MODES = {"custom", "tenor", "amount", "name", "mode"}
_CONFIG_VIEW_ORDER_MAX_ITEMS = 200
_CONFIG_VIEW_ORDER_ITEM_MAX_LEN = 128


@app.post("/api/config/view", dependencies=[Depends(auth.require_admin_api)])
async def api_save_config_view(request: Request):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "รูปแบบข้อมูลไม่ถูกต้อง"}, status_code=400)

    code = payload.get("code")
    if not isinstance(code, str) or not code:
        return JSONResponse({"ok": False, "error": "ต้องระบุ code ของธนาคาร"}, status_code=400)
    bank = next((b for b in da.load_banks() if str(b.get("code", "")).upper() == code.upper()), None)
    if bank is None:
        return JSONResponse({"ok": False, "error": f"ไม่พบธนาคาร '{code}'"}, status_code=400)
    canon_code = bank["code"]   # เก็บลงไฟล์ด้วย code ตามที่อยู่ใน config จริง (กัน case ไม่ตรงกัน)

    order = payload.get("order")
    sort_mode = payload.get("sort_mode")
    if order is None and sort_mode is None:
        return JSONResponse(
            {"ok": False, "error": "ไม่มีข้อมูลให้บันทึก (ต้องระบุ order หรือ sort_mode อย่างน้อยหนึ่งอย่าง)"},
            status_code=400,
        )

    if order is not None:
        if not isinstance(order, list) or not all(isinstance(k, str) for k in order):
            return JSONResponse({"ok": False, "error": "order ต้องเป็น list ของ string"}, status_code=400)
        if len(order) > _CONFIG_VIEW_ORDER_MAX_ITEMS or any(
            len(k) > _CONFIG_VIEW_ORDER_ITEM_MAX_LEN for k in order
        ):
            return JSONResponse({"ok": False, "error": "order มีขนาดใหญ่เกินกำหนด"}, status_code=400)
        # กรองเหลือเฉพาะ key ที่มีอยู่จริงใน rate_targets ของธนาคารนั้น + ตัดตัวซ้ำ (กันไฟล์บวม/ขยะสะสม)
        valid_keys = {t.get("key") for t in bank.get("rate_targets", [])}
        seen = set()
        filtered_order = []
        for k in order:
            if k in valid_keys and k not in seen:
                seen.add(k)
                filtered_order.append(k)
        order = filtered_order

    if sort_mode is not None and sort_mode not in _VALID_CONFIG_VIEW_SORT_MODES:
        return JSONResponse({"ok": False, "error": f"sort_mode '{sort_mode}' ไม่รู้จัก"}, status_code=400)

    try:
        da.save_config_view_for_bank(canon_code, order, sort_mode)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return {"ok": True}


# ─────────────────────────── Settings (email recipients) ───────────────────────────
@app.get("/api/settings", dependencies=[Depends(auth.require_admin_api)])
def api_get_settings():
    return {"settings": da.load_settings(), "recipients": da.get_recipients()}


@app.post("/api/settings", dependencies=[Depends(auth.require_admin_api)])
async def api_save_settings(request: Request):
    payload = await request.json()
    settings = da.load_settings()
    if "email_to" in payload:
        settings["email_to"] = payload["email_to"]
    if "email_provider" in payload:
        provider = payload["email_provider"]
        if provider not in ("gmail", "mailplus"):
            return JSONResponse({"ok": False, "error": "email_provider ต้องเป็น gmail หรือ mailplus"}, status_code=400)
        settings["email_provider"] = provider
    try:
        da.save_settings(settings)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return {"ok": True, "recipients": da.get_recipients()}


def _year_options(code: str | None = None) -> list[int]:
    """ปีที่เลือกได้สำหรับ backfill/discover-year — ปีปัจจุบันย้อนไปถึงปีที่เก่าที่สุดที่มี PDF (อย่างน้อย 12 ปี)
    ใช้ร่วมกันในทุกหน้า (Logs + bank detail) เพื่อให้ dropdown ปีตรงกันทุกธนาคาร — รวมทุกธนาคารเสมอ
    (parametr code สำรองไว้สำหรับใช้ future แต่ตอนนี้ไม่มีใครเรียกด้วย code)
    floor อย่างน้อย 12 ปีไว้เสมอ (เดิม 3 ปี) เพราะ discover-year ต้องเลือกปีที่ *ยังไม่มี* PDF ในเครื่อง
    ได้ด้วย — ยืนยันแล้วว่าต้นทางธนาคาร (เช่น SCB) มีประกาศย้อนหลังในเว็บถึงปี 2016 แต่ dropdown เดิม
    floor แค่ now-2 ทำให้กดเลือกปีเก่ากว่านั้นไม่ได้เลยแม้ต้นทางจะมีไฟล์อยู่จริง (chicken-and-egg: ปีจะ
    โผล่ก็ต่อเมื่อมี PDF ปีนั้นในเครื่องแล้ว) discover-year ใช้เลือกปีที่จะไปดาวน์โหลด ส่วน backfill ใช้
    เลือกปีที่จะบังคับอ่านใหม่"""
    now = datetime.now().year
    codes = [b["code"] for b in da.load_banks()]
    years = {int(g["year"]) for c in codes
             for g in da.list_pdfs_by_year(c) if str(g["year"]).isdigit()}
    oldest = min(years | {now - 12})
    return list(range(now, oldest - 1, -1))


# ─────────────────────────── Logs page + API ───────────────────────────
@app.get("/logs", response_class=HTMLResponse, dependencies=[Depends(auth.require_admin_page)])
def logs_page(request: Request):
    return templates.TemplateResponse(request, "logs.html", {
        "active": "logs",
        "banks": [b["code"] for b in da.load_banks()],
        "year_options": _year_options(),
        "current_year": datetime.now().year,
    })


@app.get("/api/logs", dependencies=[Depends(auth.require_admin_api)])
def api_logs(level: str | None = None, bank: str | None = None, lines: int = 500):
    return {"lines": da.tail_log(level=level, bank=bank, lines=min(max(lines, 1), 5000))}


# ─────────────────────────── Run trigger + status ───────────────────────────
def _normalize_only(raw_only) -> tuple[list[str] | None, str | None]:
    """แปลง only (str คั่นด้วย , / list / ค่าอื่น ๆ ที่หลวม) เป็น list[str] ของ code ที่มีอยู่จริงใน
    banks_config.json เท่านั้น — ใช้ร่วมกันทุก endpoint ที่รับ only กัน 2 ปัญหาเดิม: (1) ",".join(only)
    โยน TypeError ออกมาเป็น 500 ถ้า only ไม่ใช่ str และไม่ใช่ list (2) ไม่เคยเช็คว่า code ที่สั่งมามีจริง
    ไหม เรียก rate_monitor --only ธนาคารที่ไม่มีอยู่แบบเงียบ ๆ

    คืน (only_list, error) — only_list เป็น None ถ้าไม่ได้ระบุ only เลย (ความหมายเดิม: รันทุกธนาคาร)
    error ไม่ใช่ None ถ้า client ส่ง only มาแต่ไม่เหลือ code ที่มีจริงสักตัวหลังกรอง (ผู้เรียกต้องตอบ 400)"""
    if not raw_only:
        return None, None
    if isinstance(raw_only, str):
        codes = [c.strip() for c in raw_only.split(",") if c.strip()]
    elif isinstance(raw_only, list):
        codes = [str(c).strip() for c in raw_only if str(c).strip()]
    else:
        codes = []
    # เก็บ code ตามที่ config สะกดจริง (ไม่ใช่ตามที่ client ส่งมา) — da.get_bank() เทียบแบบ
    # case-insensitive กันพลาดถ้า client ส่งตัวพิมพ์เล็ก/ใหญ่ปนกัน
    valid = []
    for c in codes:
        bank = da.get_bank(c)
        if bank is not None:
            valid.append(bank["code"])
    if not valid:
        return None, "ไม่พบธนาคารที่ระบุใน only (ตรวจสอบว่า code สะกดถูกและมีอยู่ใน config)"
    return valid, None


@app.post("/api/run", dependencies=[Depends(auth.require_admin_api)])
async def api_run(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    only, err = _normalize_only((body or {}).get("only"))
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)

    args = ["--only", ",".join(only)] if only else []
    if not _start_job(args, kind="run", only=only):
        return JSONResponse({"ok": False, "error": "มีงานกำลังรันอยู่แล้ว"}, status_code=409)
    return {"ok": True, "started": True}


async def _read_only_year(request: Request) -> tuple[str | list | None, int | None]:
    """อ่าน {"only": ..., "year": ...} จาก body — ค่าที่ไม่ถูกต้องถือว่าไม่ได้ระบุ (ไม่ใช่ error)"""
    try:
        body = await request.json() or {}
    except Exception:
        return None, None
    only = body.get("only")
    try:
        year = int(body.get("year"))
    except (TypeError, ValueError):
        return only, None
    return only, (year if 2000 <= year <= 2100 else None)


def _job_args(flag: str, only: list[str] | None, year: int | None) -> list[str]:
    args = [flag]
    if only:
        args += ["--only", ",".join(only)]
    if year:
        args += ["--year", str(year)]
    return args


@app.post("/api/backfill", dependencies=[Depends(auth.require_admin_api)])
async def api_backfill(request: Request):
    """สร้าง CSV ใหม่จาก PDF ที่เก็บไว้ — ใช้เติมค่าของ rate_target ที่เพิ่งเพิ่มย้อนหลัง

    year (ไม่บังคับ) = บังคับอ่าน PDF ของปีนั้นใหม่ ข้าม parse cache — ปีอื่นยังใช้ cache
    CSV ที่ได้ยังครบทุกปีเสมอ
    """
    only, year = await _read_only_year(request)
    only, err = _normalize_only(only)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    if not _start_job(_job_args("--backfill", only, year), kind="backfill", only=only):
        return JSONResponse({"ok": False, "error": "มีงานกำลังรันอยู่แล้ว"}, status_code=409)
    return {"ok": True, "started": True}


@app.post("/api/discover-year", dependencies=[Depends(auth.require_admin_api)])
async def api_discover_year(request: Request):
    """สแกนหาประกาศทั้งปีแบบละเอียด (เฉพาะธนาคารที่รองรับ เช่น KBANK) — ใช้นานกว่าปกติ กดด้วยมือเป็นครั้งคราว

    year (ไม่บังคับ) = ปีที่จะสแกน (ค่าเริ่มต้น = ปีปัจจุบัน)
    """
    only, year = await _read_only_year(request)
    only, err = _normalize_only(only)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    if not _start_job(_job_args("--discover-year", only, year), kind="discover-year", only=only):
        return JSONResponse({"ok": False, "error": "มีงานกำลังรันอยู่แล้ว"}, status_code=409)
    return {"ok": True, "started": True}


@app.get("/api/run/status", dependencies=[Depends(auth.require_admin_api)])
def api_run_status():
    with _job_lock:
        return dict(_job)


@app.post("/api/test-email", dependencies=[Depends(auth.require_admin_api)])
def api_test_email():
    env = dict(os.environ)
    env["DATA_DIR"] = da.DATA_DIR
    env["PYTHONPATH"] = PROJECT_ROOT + os.pathsep + env.get("PYTHONPATH", "")
    try:
        proc = subprocess.run(
            [PY, "-m", MONITOR_MODULE, "--test-email"],
            cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=90,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        ok = proc.returncode == 0
    except Exception as e:
        out, ok = f"error: {e}", False
    return {"ok": ok, "output": out, "recipients": da.get_recipients()}


# สาธารณะ แต่ตอบแค่ status — ห้ามใส่เวอร์ชัน/commit/เวลา (docker healthcheck, update.sh, CI ดูแค่ status code)
@app.get("/api/health")
def health():
    return {"status": "ok"}


# ต้อง login — update.sh/CI ตรวจ commit จากบรรทัดแรกของ log ตอนบูตแทน (docker logs)
@app.get("/api/version", dependencies=[Depends(auth.require_admin_api)])
def api_version():
    return version.build_info()
