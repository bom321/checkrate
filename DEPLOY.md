# คู่มือ Deploy CheckRate บน Synology DS916+

ระบบนี้ประกอบด้วย 2 ส่วนที่รันในคอนเทนเนอร์เดียวกัน:
- **Monitor** (`app/monitor/rate_monitor.py`) — ดาวน์โหลด PDF ประกาศดอกเบี้ย → extract → อัปเดต CSV → ส่งอีเมล (SMTP)
- **เว็บ Dashboard** (`app/web`, FastAPI) — ดูภาพรวม/รายละเอียด/จัดการ config/log ผ่านเบราว์เซอร์

---

## ขั้นตอนที่ 1 — สร้าง Gmail App Password (ถ้าใช้ Gmail ส่งอีเมล)

1. เปิดใช้งาน **2-Step Verification** ในบัญชี Google ก่อน (จำเป็น ถ้ายังไม่เปิดจะสร้าง App Password ไม่ได้)
2. ไปที่ https://myaccount.google.com/apppasswords แล้วสร้างรหัสผ่านแอปใหม่ (ตั้งชื่อเช่น "CheckRate")
3. คัดลอกรหัส 16 หลักที่ได้ (รูปแบบ `xxxx xxxx xxxx xxxx`) — จะใช้เป็นค่า `SMTP_PASSWORD`

> ถ้าใช้ผู้ให้บริการอีเมลอื่น (เช่น Outlook/Office365) ให้ปรับ `SMTP_HOST`/`SMTP_PORT` ตามผู้ให้บริการนั้น — ไม่จำเป็นต้องเป็น Gmail

### ทางเลือก — ใช้ Synology MailPlus เป็นช่องทางสำรอง

ถ้ามี MailPlus Server รันอยู่บน NAS ตัวเดียวกัน (หรือเครื่องอื่นในเครือข่าย) ตั้งเป็นชุด SMTP สำรองได้
โดยไม่ต้องเลิกใช้ Gmail — ใส่ค่าใน `.env` ชุด `SMTP2_*` (host/port/user/password ของกล่อง MailPlus เอง
ไม่ใช่ของปลายทางที่ MailPlus รีเลย์ไปอีกที เช่น Brevo) แล้วสลับไปใช้จากหน้า `/email` → "ช่องทางส่งอีเมล (SMTP)"
เลือก "MailPlus (Synology)" — สลับกลับมา Gmail ได้ทุกเมื่อโดยไม่ต้องแก้ env

**ใบรับรอง TLS**: ถ้ากล่อง MailPlus ใช้ใบรับรอง self-signed หรือ hostname ไม่ตรงกับที่ต่อ (เช่น ต่อผ่าน LAN IP)
จะเจอ `SSLCertVerificationError` ตอนกดปุ่มทดสอบ — แก้โดยตั้ง `SMTP2_INSECURE=1` ใน `.env` (ลอง `0` ก่อนเสมอ
ถ้าใบรับรองถูกต้องอยู่แล้วไม่ต้องตั้ง)

### หน้าตาและวิธีส่งของอีเมลแจ้งเตือน

อีเมลทุกฉบับที่ระบบส่งใช้ภาษาไทยแบบ **สุภาพแต่อ่านง่าย ไม่ใช่สำนวนหนังสือราชการ** — ขึ้นต้นด้วยหัวข้อ
ตัวหนาบรรทัดเดียวว่าเกิดอะไรขึ้น แล้วเข้าเนื้อหา/ตารางเลย ปิดท้ายด้วยลงชื่อสั้น ๆ
"— ระบบติดตามอัตราดอกเบี้ยเงินฝาก (CheckRate)" (ไม่มี เรื่อง/เรียน/จึงเรียนมาเพื่อโปรดทราบ)
หัวข้ออีเมลยังขึ้นต้นด้วย **รหัสธนาคารในวงเล็บเหลี่ยม** และมีวันที่แบบ ISO เหมือนเดิม
(`[BBL] อัตราดอกเบี้ยเงินฝากใหม่ มีผล 2026-06-18`) ตั้ง filter ในกล่องจดหมายจากตรงนี้ได้เหมือนเดิม

- **ส่งในวันที่มีผล** — ประกาศที่ธนาคารลงล่วงหน้าจะบันทึกลง CSV ทันทีที่ตรวจเจอ แต่หน้าเว็บ (ยกเว้นหน้ากรอกค่าเองของ admin)
  จะแสดงเมื่อถึงวันมีผล และอีเมลแจ้งประกาศใหม่จะส่งในรอบตรวจแรกของวันที่มีผล (ปกติ 09:00) ส่งไม่สำเร็จจะลองใหม่รอบถัดไป รายการที่รออยู่เก็บใน
  `<code>_pending_email.json` ใน `DATA_DIR` (ลบไฟล์ = ยกเลิกอีเมลที่ค้าง) ส่วนประกาศที่มีผลแล้วส่งทันที
- **แนบไฟล์ประกาศ** — อีเมลแจ้ง "ประกาศฉบับใหม่" แนบไฟล์ PDF ประกาศฉบับเต็มมาด้วย (เฉพาะอีเมลชนิดนี้
  เท่านั้น อีเมลแจ้งข้อผิดพลาด / ทดสอบ / รหัส OTP ไม่มีไฟล์แนบ) ไฟล์ที่ใหญ่เกิน `EMAIL_ATTACH_MAX_MB`
  (ค่าเริ่มต้น 15 MB) **จะไม่ถูกแนบ แต่อีเมลยังส่งตามปกติ** และเนื้อความจะเปลี่ยนไปบอกชื่อไฟล์ที่ระบบ
  จัดเก็บไว้แทน พร้อมบันทึกเหตุผลลง log — ตั้งค่านี้ให้ต่ำกว่าเพดานของผู้ให้บริการอีเมลที่ใช้อยู่
- **อีเมลแจ้งข้อผิดพลาด (`[CODE ERROR]`) ส่งถึงผู้ดูแลเท่านั้น** — ไปที่ `ADMIN_EMAILS` ใน `.env` (ชุดเดียวกับ
  ที่มีสิทธิ์ login) ไม่ใช่รายชื่อผู้รับแจ้งเตือนทั่วไป เพราะเป็นเรื่องเทคนิคที่ผู้รับทั่วไปแก้อะไรไม่ได้ · ถ้า
  `ADMIN_EMAILS` ว่างจะส่งถึงผู้รับทั่วไปแทน (กัน error หายเงียบ) · แจ้งประกาศใหม่และทดสอบยังส่งถึงทุกคนเหมือนเดิม
- **ส่งแบบ BCC** — อีเมลที่ส่งหาผู้รับหลายคน (แจ้งประกาศใหม่และทดสอบตาม `EMAIL_TO`/`email_to`,
  แจ้งข้อผิดพลาดตาม `ADMIN_EMAILS`) จ่าหน้า `To:` เป็นที่อยู่ผู้ส่งเอง ผู้รับจึงไม่เห็นอีเมลของกันและกัน (ดูรายชื่อผู้รับจริงได้จาก log
  ของระบบ) **ยกเว้นอีเมลรหัส OTP เข้าสู่ระบบ** ที่จ่าหน้าถึงผู้ขอรหัสคนนั้นโดยตรงเหมือนเดิม
- **อีเมลแจ้งข้อผิดพลาดไม่ส่งซ้ำทุกวัน** — ปัญหาเดิมที่เกิดติดต่อกัน (เช่น อ่านวันที่จากประกาศไม่ได้
  ทุกเช้า) ส่งอีเมลแค่ `ERROR_EMAIL_MAX_REPEATS` ฉบับ (ค่าเริ่มต้น 2; ตั้ง `0` ถ้าอยากได้ทุกวันแบบเดิม)
  ฉบับที่สองจะบอกว่า "จะไม่ส่งซ้ำอีก" หลังจากนั้นดูได้ที่หน้าเว็บ: การ์ดธนาคารบนหน้าแรกมีป้าย
  "⚠ ตรวจสอบล้มเหลว N วัน" และหน้าธนาคารมีแถบแดงบอกขั้นตอนที่พัง · พอปัญหาเปลี่ยนหรือรอบไหนสำเร็จ
  ตัวนับเริ่มใหม่ · **ถ้าอัปโหลดประกาศเองแล้ว** (ปุ่ม ⬆) ระบบจะรู้ว่าไฟล์ที่โหลดมาทุกเช้าเป็นไฟล์เดิม
  และเลิกแจ้ง error ไปเลย — มีเงื่อนไขว่าไฟล์ที่อัปโหลดต้องเป็นไฟล์เดียวกับที่เว็บธนาคารส่งเป๊ะ
  (เซฟจากลิงก์ประกาศตรง ๆ อย่าเปิดในโปรแกรมแล้วบันทึกใหม่)

---

## ขั้นตอนที่ 2 — เตรียมข้อมูลบน NAS

1. สร้างโฟลเดอร์เก็บข้อมูล — ที่ใช้จริงตอนนี้คือ `data/` **ในโฟลเดอร์โปรเจกต์เอง**:
   `/volume1/bom321/Work/deposit-rate/docker/checkrate/data/`
   (ตำแหน่งปรับได้ — จะตั้งค่าจริงใน `.env` ด้วย `HOST_DATA_DIR` ในขั้นตอนถัดไป · วางไว้ในโปรเจกต์ได้
   อย่างปลอดภัยเพราะ `data/` ติดทั้ง `.gitignore` (git pull ไม่แตะ) และ `.dockerignore` (ไม่เข้า build context))
2. คัดลอกไฟล์ข้อมูลเดิมจาก Mac (โฟลเดอร์ `data/` ในโปรเจกต์นี้ ซึ่ง seed มาจาก
   `/Users/bom321/Desktop/Learn Claude/Deposit Rate/SCB/` แล้ว) เข้าไปในโฟลเดอร์นั้น:
   - `banks_config.json`
   - `settings.json`
   - `scb_deposit_rate.csv` (และ CSV อื่น ๆ ถ้ามี)
   - โฟลเดอร์ `pdfs/SCB/` (และของธนาคารอื่นถ้ามี)
   - (ไม่บังคับ) log เดิม → เปลี่ยนชื่อเป็น `rate_monitor.log`
3. โครงสร้างที่ควรได้บน NAS:
   ```
   /volume1/bom321/Work/deposit-rate/docker/checkrate/data/
   ├── banks_config.json
   ├── settings.json
   ├── scb_deposit_rate.csv
   └── pdfs/SCB/*.pdf
   ```
4. **คอนเทนเนอร์รันเป็น non-root** — ต้องให้ uid ที่คอนเทนเนอร์ใช้เขียนโฟลเดอร์นี้ได้จริง ไม่งั้น
   คอนเทนเนอร์จะพังตอนบูต (ดู `entrypoint.sh` — แจ้ง error ชัดเจนถ้าเขียนไม่ได้ ไม่ crash เงียบ ๆ)
   ดูเจ้าของโฟลเดอร์ก่อนเสมอ:
   ```
   cd /volume1/bom321/Work/deposit-rate/docker/checkrate
   ls -nd data      # ดูคอลัมน์ uid/gid (ตัวเลข ไม่ใช่ชื่อ) และดูว่ามี + ท้าย mode ไหม
   ```

   **ถ้ามี `+` ท้าย mode (เช่น `drwxrwxrwx+`) → โฟลเดอร์เปิด Synology ACL — ข้ามไปทำข้อ (ก) เลย**
   ACL บังคับใช้ทับ POSIX bits (bits ที่ `ls` โชว์เป็นแค่ค่าประมาณ) และให้สิทธิ์เป็นราย "ผู้ใช้ DSM"
   ซึ่ง uid เริ่มที่ 1024 — uid 1000 ไม่ใช่ผู้ใช้ที่ DSM รู้จัก **`chown` จึงไม่ช่วยเลย**
   (เจอจริง ส.ค. 2569: โฟลเดอร์เป็น `drwxrwxrwx+ 1000 1000` ครบทุกอย่างแล้ว แต่ uid 1000 ยังเขียนไม่ได้
   `chown` ไป 2 รอบก็เหมือนเดิม — เว็บดับข้ามคืนเพราะไล่ผิดทางอยู่ที่ POSIX bits)

   **(ก) โฟลเดอร์เปิด ACL — ตั้ง `PUID`/`PGID`** ให้คอนเทนเนอร์รันด้วย uid/gid ของผู้ใช้ DSM
   ที่ ACL รู้จักแทน (ดู `user:` ใน `docker-compose.yml`):
   ```
   id bom321                       # เช่นได้ uid=1027(bom321) gid=100(users)
   sudo synoacltool -get data      # ดู ACL จริงว่ามี entry ของใครบ้าง
   ```
   แล้วใส่ค่าที่ได้ลงใน `.env`:
   ```
   PUID=1027
   PGID=100
   ```

   **(ข) โฟลเดอร์ไม่มี ACL (POSIX ล้วน)** — `chown` ให้ตรงกับ uid ที่จะใช้รันได้ตามปกติ:
   ```
   sudo chown -R 1000:1000 data
   ```

   ตรวจว่าได้ผลจริงก่อน start (ไม่ต้อง rebuild — ไฟล์ใน image เปิด `a+rX` ไว้แล้ว):
   ```
   docker run --rm --user "$(id -u):$(id -g)" -v "$HOST_DATA_DIR:/data" \
       --entrypoint /bin/sh checkrate-checkrate -c 'touch /data/.wtest && echo WRITE_OK'
   ```
   (`scripts/update.sh` รันการทดสอบนี้ให้เองทุกครั้งก่อน deploy — ดูหัวข้อ "อัปเดตเวอร์ชันใหม่")

   อาการเมื่อลืมทำ: คอนเทนเนอร์ restart วนแล้ว `docker logs checkrate` ขึ้น
   `[entrypoint] ❌ เขียน /data ไม่ได้ ...`

---

## ขั้นตอนที่ 3 — Copy โปรเจกต์ขึ้น NAS และตั้งค่า `.env`

1. คัดลอกโฟลเดอร์โปรเจกต์นี้ทั้งหมด (`CheckRate/`) ขึ้น NAS ไปที่ `/volume1/bom321/Work/deposit-rate/docker/checkrate/`
   (ผ่าน File Station, `scp`, หรือ Git — **ไม่ต้อง** copy โฟลเดอร์ `data/` ที่ใช้ dev บน Mac ขึ้นไปด้วยก็ได้
   เพราะข้อมูลจริงจะอยู่ที่ `HOST_DATA_DIR` ตามขั้นตอนที่ 2)
2. สร้างไฟล์ `.env` จาก `.env.example`:
   ```
   cp .env.example .env
   ```
3. แก้ `.env` ใส่ค่าจริง:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=465
   SMTP_USER=your_email@gmail.com
   SMTP_PASSWORD=xxxx xxxx xxxx xxxx      # App Password จากขั้นตอนที่ 1
   EMAIL_FROM=your_email@gmail.com
   EMAIL_TO=bom321@hotmail.com            # ผู้รับเริ่มต้น (แก้ภายหลังผ่านหน้าเว็บได้ · ส่งแบบ BCC)
   # EMAIL_ATTACH_MAX_MB=15               # เพดานไฟล์ PDF ที่แนบไปกับอีเมล (ไม่ตั้ง = 15, เกินแล้วไม่แนบ)
   # ต้องตรงกับโฟลเดอร์ที่สร้างในขั้นตอนที่ 2 (path เต็มของโฟลเดอร์ข้อมูล ไม่ใช่โฟลเดอร์โปรเจกต์)
   HOST_DATA_DIR=/volume1/bom321/Work/deposit-rate/docker/checkrate/data
   WEB_PORT=8080
   ADMIN_EMAILS=bom321@hotmail.com        # อีเมลที่มีสิทธิ์เข้า /config, /email, /logs และกดปุ่มรันตรวจสอบ
   ```
   **ห้าม commit ไฟล์ `.env` เข้า git** (มี `.gitignore` กันไว้ให้แล้ว)

---

## ขั้นตอนที่ 4 — Build & Run

### วิธี A: ผ่าน Container Manager (GUI)
1. เปิด **Container Manager** → แท็บ **Project** → **Create**
2. เลือกโฟลเดอร์โปรเจกต์ (`/volume1/bom321/Work/deposit-rate/docker/checkrate/`) ที่มี `docker-compose.yml` อยู่
3. กด **Build** แล้ว **Run** — DSM จะอ่าน `docker-compose.yml` และ `.env` ในโฟลเดอร์เดียวกันให้อัตโนมัติ

### วิธี B: ผ่าน SSH
```bash
cd /volume1/bom321/Work/deposit-rate/docker/checkrate
docker-compose up -d --build
```

ตรวจสอบว่าคอนเทนเนอร์รันอยู่:
```bash
docker ps        # ต้องขึ้น (healthy) ภายใน ~90 วิ — ไม่ใช่แค่ Up
docker logs -f checkrate
```

> **`Up` เฉย ๆ ยังไม่พอ** — คอนเทนเนอร์ที่ restart วนอยู่ก็ขึ้น `Up` ได้เหมือนกัน (เจอจริง ส.ค. 2569:
> restart ไป 26 รอบโดย `docker ps` ดูปกติทุกอย่าง) เช็คให้ชัดด้วย:
> ```bash
> docker inspect checkrate --format '{{if .State.Health}}health={{.State.Health.Status}} {{end}}restarts={{.RestartCount}} user={{.Config.User}}'
> # ที่ถูกต้อง: health=healthy restarts=0 user=<PUID>:<PGID>
> ```
> ต้องมี `{{if .State.Health}}` ครอบเสมอ — ถ้าอ่าน `.State.Health.Status` ตรง ๆ กับคอนเทนเนอร์ที่
> **ไม่มี** healthcheck จะได้ `template parsing error: map has no entry for key "Health"` แทนที่จะเป็น
> ค่าว่าง และนั่นเองคือสัญญาณว่าคอนเทนเนอร์ตัวนี้ยังเป็นตัวเก่าที่สร้างก่อนมี healthcheck —
> สั่ง `docker-compose up -d --build --force-recreate` เพื่อสร้างใหม่

---

## ขั้นตอนที่ 5 — เข้าเว็บ

เปิดเบราว์เซอร์ไปที่ `http://<NAS-IP>:8080` (พอร์ตฝั่ง host ปรับได้ผ่าน `HOST_WEB_PORT` ใน `.env` —
`WEB_PORT` คือพอร์ตข้างในคอนเทนเนอร์ ปกติไม่ต้องแตะ)

- **ภาพรวม** / **รายละเอียดธนาคาร** — เปิดดูได้ทุกคนโดยไม่ต้อง login
- **จัดการอัตรา**, **Log & รัน** และปุ่มรันตรวจสอบ — ต้อง login ก่อน (ปุ่ม "เข้าสู่ระบบ" มุมขวาบน)
  กรอกอีเมลที่อยู่ใน `ADMIN_EMAILS` → รับรหัส OTP 6 หลักทางอีเมล (หมดอายุ 5 นาที) → กรอกรหัสเพื่อเข้าสู่ระบบ
  session ค้างไว้ 7 วัน (ปรับได้ด้วย `SESSION_MAX_AGE_DAYS` ใน `.env`), ออกจากระบบได้ที่ปุ่ม "ออกจากระบบ"

---

## ขั้นตอนที่ 6 — ตั้งเวลารันอัตโนมัติ

มี 2 ทางเลือก:

### (ก) supercronic ในคอนเทนเนอร์ — ค่าเริ่มต้นของระบบนี้
คอนเทนเนอร์รัน `supercronic` อ่านตาราง `crontab` ในโปรเจกต์อัตโนมัติเมื่อ start (ดูไฟล์ `crontab`)
ค่าเริ่มต้น: รันทุกวันเวลา 09:00 (Asia/Bangkok)

**ข้อดี:** self-contained, ไม่ต้องพึ่ง DSM, ทำงานได้แม้ย้ายไปรันเครื่องอื่น
**ข้อเสีย:** แก้เวลาต้องแก้ไฟล์ `crontab` แล้ว rebuild/restart คอนเทนเนอร์:
```bash
# แก้ไฟล์ crontab แล้ว
docker-compose up -d --build
```

### (ข) DSM Task Scheduler เรียก `docker exec`
ปิด/ลบบรรทัดใน `crontab` ไม่ให้ supercronic รันซ้ำ แล้วตั้งใน DSM แทน:

1. **Control Panel** → **Task Scheduler** → **Create** → **Scheduled Task** → **User-defined script**
2. ตั้งเวลาตามต้องการ (เช่น ทุกวัน 09:00)
3. ใส่ script:
   ```bash
   docker exec checkrate python -m app.monitor.rate_monitor
   ```

**ข้อดี:** จัดการเวลาผ่าน UI ของ DSM ได้ง่าย ไม่ต้อง rebuild image
**ข้อเสีย:** ผูกกับ DSM Task Scheduler โดยเฉพาะ, ต้องจำไว้ปิด cron ในคอนเทนเนอร์ไม่ให้ทำงานซ้อนกัน

---

## อัปเดตเวอร์ชันใหม่ — `scripts/update.sh`

เมื่อโค้ดบน GitHub มี commit ใหม่ ใช้สคริปต์นี้อัปเดตให้จบในคำสั่งเดียว — **ใช้ได้เฉพาะกรณีที่โค้ดบน NAS
เป็น git clone** ไม่ใช่ไฟล์ที่ copy ผ่าน File Station:

ลำดับที่สคริปต์ทำ (ตั้งใจให้ "ของที่รันอยู่" รอดไว้ให้นานที่สุด):

| ขั้น | ทำอะไร | ถ้าพังตรงนี้ |
|---|---|---|
| 1 | `git fetch` | หยุด — ไม่แตะคอนเทนเนอร์ |
| 2 | **ประตู CI**: commit นี้เคยพังไหม + GitHub Actions เขียวหรือยัง | หยุดก่อน merge — ทุกอย่างยังอยู่สถานะเดิมครบ |
| 3 | `merge --ff-only` | หยุด — ไม่แตะคอนเทนเนอร์ |
| 4 | tag image เดิมเป็น `checkrate:previous` | — (ทางถอย) |
| 5 | `build` **อย่างเดียว** ยังไม่ recreate | หยุด — ของเดิมยังรันอยู่ |
| 6 | **preflight**: ทดสอบเขียน `HOST_DATA_DIR` ด้วย `PUID:PGID` จริง | หยุด + บอกวิธีดู ACL — ของเดิมยังรันอยู่ |
| 7 | `up -d` แล้วรอเว็บตอบที่ `/api/health` (สูงสุด 90 วิ) | ไปขั้น 8 |
| 8 | **ถอยกลับอัตโนมัติ** ไป commit ก่อนหน้า แล้วรอเว็บอีกรอบ | dump `docker logs` + บอกคำสั่งกู้ด้วยมือ |

ขั้นที่ 6 คือด่านที่เพิ่มมาหลังเหตุการณ์ ส.ค. 2569 — deploy แล้วคอนเทนเนอร์เขียน `/data` ไม่ได้เพราะ
Synology ACL กลายเป็น restart loop และเว็บดับยาว ตอนนี้เคสเดียวกันจะถูกจับตั้งแต่ก่อนแตะของที่รันอยู่

### ประตู CI และการถอยกลับอัตโนมัติ

**ประตู CI (ขั้น 2)** — ทุก push ขึ้น GitHub จะมี workflow `.github/workflows/ci.yml` รัน
`pytest` แล้ว build image + บูตคอนเทนเนอร์จริงเช็ค `/api/health` + `/api/version` ให้บนเครื่องของ GitHub
`update.sh` ถาม GitHub ว่า commit ที่กำลังจะ deploy ผ่านหรือยัง แล้วตัดสินตามนี้ — **ดูผลของ
`ci.yml` ตัวเดียวเท่านั้น** ไม่สนใจ check อื่นที่ผูกกับ commit เดียวกัน (เช่นของ Dependabot ซึ่งรัน
คนละจังหวะและพังด้วยเรื่องที่ไม่ใช่โค้ดเราได้ ถ้าเอามานับด้วยจะบล็อก deploy โดยไม่มีเหตุผล):

| GitHub ตอบว่า | สคริปต์ทำ |
|---|---|
| เขียว | deploy ต่อตามปกติ |
| ยังรันไม่จบ | **หยุด** — รอสักครู่แล้วกด Run ใหม่ |
| ไม่ผ่าน | **หยุด** — ไปดูสาเหตุที่ [แท็บ Actions](https://github.com/bom321/checkrate/actions) |
| ถามไม่ได้ (เน็ต/rate limit) | ⚠️ เตือนแล้ว **ไปต่อ** — การเช็ค CI ไม่ควรทำให้ deploy หยุดทั้งกระบวน |
| ยังไม่มีผล (commit เก่ากว่าตอนเพิ่ม workflow) | ⚠️ เตือนแล้ว **ไปต่อ** |

จำเป็นต้อง deploy ทั้งที่ CI ไม่เขียวจริง ๆ (เช่น CI พังเองเพราะเรื่องที่ไม่เกี่ยวกับโค้ด):

```bash
SKIP_CI_CHECK=1 sh /volume1/bom321/Work/deposit-rate/docker/checkrate/scripts/update.sh
```

**ถอยกลับอัตโนมัติ (ขั้น 8)** — ถ้า `up -d` แล้วเว็บไม่ตอบภายใน 90 วิ สคริปต์จะ `git reset --hard`
กลับไป commit ก่อนหน้าแล้ว build/รันใหม่ให้เอง (เร็ว เพราะ layer cache ของ commit เก่ายังอยู่ครบ)
เมื่อเว็บกลับมาแล้วจะ **จบด้วยสถานะ error เสมอ** เพื่อให้ Task Scheduler ส่งอีเมลแจ้ง —
เว็บกลับมาก็จริง แต่ของใหม่ยังไม่ได้ขึ้นและต้องมีคนไปแก้

commit ที่พังจะถูกจดไว้ในไฟล์ `.deploy_failed` ในโฟลเดอร์โปรเจกต์ และ **จะไม่ถูก deploy ซ้ำอีก**
(ไม่งั้น task รายสัปดาห์จะเดินเข้าไปลอง commit เดิมทุกวันจันทร์) — push commit ใหม่ที่แก้แล้วได้ตามปกติ
ไม่ติดล็อก ถ้าจะลอง commit เดิมซ้ำให้ลบไฟล์นั้นทิ้งก่อน · ปิดการถอยกลับอัตโนมัติชั่วคราวด้วย
`AUTO_ROLLBACK=0` (จะกลับไปพิมพ์คำสั่งกู้ด้วยมือแบบเดิม) · `checkrate:previous` ยัง tag ค้างไว้
เป็นตาข่ายชั้นสุดท้ายเหมือนเดิมทุกกรณี

> **ถ้าเปลี่ยน repo เป็น private ในอนาคต** ต้องทำเพิ่มสองอย่าง ไม่งั้น deploy พังทันที:
> (1) `git fetch` บน NAS ต้องมี credential แล้ว (PAT ใน git credential store หรือย้ายไป SSH deploy key)
> (2) ประตู CI จะได้ 404 ต้องใส่ `GITHUB_TOKEN` ใน `.env` (fine-grained PAT สิทธิ์ `Contents: read` +
> `Checks: read` ผูกกับ repo นี้พอ) — `update.sh` รองรับไว้แล้ว ไม่ต้องแก้สคริปต์

### ป้ายเวอร์ชัน — ตรวจว่าเว็บที่รันอยู่เป็นโค้ดชุดไหน

ตอน build สคริปต์จะ bake commit + วันที่ commit เข้า image (build args `APP_COMMIT`/`APP_BUILD_DATE`)
แล้วหลัง deploy จะเทียบให้เองว่า (อ่านจากบรรทัดแรกของ `docker logs` เพราะ `/api/version` ต้อง login) commit ที่เว็บรายงานตรงกับที่เพิ่ง build ไหม —
ถ้าไม่ตรง จะขึ้น ⚠️ ใน log (อาการ "คอนเทนเนอร์เก่ายังรันอยู่โดยไม่มีใครรู้" เพราะ health check ผ่านเหมือนกัน)

ดูเองได้ 3 ทาง:

```bash
curl -s http://<NAS-IP>:8080/api/version     # ต้อง login ก่อน (ไม่มี session = 401) ·  /api/health ตอบแค่ {"status":"ok"}
docker logs checkrate | head -5              # บรรทัดแรกตอนบูต: CheckRate v1.0.0 (a437a075) · แก้ไขล่าสุด …
```

ทางที่สาม: **footer ของทุกหน้าเว็บ** — `CheckRate v1.0.0 a437a075` + `ปรับปรุงล่าสุด <วันที่>`

`source` บอกที่มาของเลข commit: `build` = ค่าที่ bake ตอน build (ถูกต้องเสมอบนเครื่องจริง) ·
`git` = อ่านจาก `.git/` ตอนรันจากซอร์ส · `mtime` = ไม่มีทั้งสองอย่าง เหลือแค่วันที่แก้ไขไฟล์ล่าสุด
(เจอ `mtime` บน NAS = build มาโดยไม่ผ่าน `scripts/update.sh` — build เองต้องส่งค่าให้ด้วย:
`APP_COMMIT=$(git rev-parse --short=8 HEAD) APP_BUILD_DATE=$(git log -1 --format=%cI) docker-compose up -d --build`)

เลข `version` (`1.0.0`) ตั้งด้วยมือที่ `VERSION` ใน `app/version.py` — bump ตอนออกเวอร์ชันใหม่ ส่วน
commit/วันที่มาให้เองอัตโนมัติ ไม่ต้องแก้อะไร (ตัวเลขในตัวอย่างข้างบนเป็นแค่ตัวอย่าง ของจริงดูจากเว็บ)

เลขสามท่อนอ่านแบบ semver: ท่อนท้าย (**patch**) = แก้บั๊ก/ปรับหน้าตา · ท่อนกลาง (**minor**) = ของใหม่
ที่ใช้เพิ่มได้ เช่น ธนาคารใหม่หรือหน้าใหม่ · ท่อนแรก (**major**) = ต้องทำอะไรเพิ่มก่อนถึงใช้ต่อได้
(เช่น เปลี่ยนโครงไฟล์ใน `DATA_DIR` แล้วต้อง backfill) — คอมเมนต์เหนือ `VERSION` ในไฟล์บอกว่าแต่ละรุ่น
เปลี่ยนอะไร

```bash
# ครั้งแรก (ถ้ายังไม่ได้ clone) — ติดตั้ง Git Server จาก Package Center ก่อนให้มีคำสั่ง git
cd /volume1/bom321/Work/deposit-rate/docker
git clone https://github.com/bom321/checkrate.git checkrate
cd checkrate && cp .env.example .env    # แล้วแก้ .env ตามขั้นตอนที่ 3
```

### ตั้งใน DSM Task Scheduler

**Control Panel** → **Task Scheduler** → **Create** → **Scheduled Task** → **User-defined script**

ตั้งค่าที่ใช้เหมือนกันทั้งสอง task:

| ช่อง | ค่า | ทำไม |
|---|---|---|
| **User** | `bom321` — **ไม่ใช่ `root`** | ⭐ สคริปต์นี้ไม่ต้องใช้สิทธิ์ root เลย (`bom321` อยู่ในกลุ่ม `docker` แล้ว) การรันเป็น root ทำให้ไฟล์ที่ถูกสร้างใหม่บนโฟลเดอร์ ACL กลายเป็นของ root ที่ผู้ใช้ปกติแตะไม่ได้ — **นี่คือสาเหตุที่ git repo บน NAS พังมาแล้วครั้งหนึ่ง** |
| **Settings → Send run details by email** | ✅ เปิด | ไม่เปิด = deploy พังแล้วไม่มีใครรู้ สคริปต์ `exit 1` เงียบ ๆ ส่วนเว็บก็ยังรันเวอร์ชันเก่าต่อไปเหมือนไม่มีอะไรเกิดขึ้น |
| **Send run details only when the script terminates abnormally** | ✅ เปิด | ได้เมลเฉพาะตอนอัปเดตสำเร็จหรือล้มเหลว — ไม่มี commit ใหม่จบด้วย `0` (เงียบ) · มี commit ใหม่ขึ้นสำเร็จจบด้วย `10` (DSM แสดงเป็น Interrupted แต่ **ไม่ใช่ error**) · ล้มเหลวจบด้วย `1` |
| **Run command** | `sh /volume1/bom321/Work/deposit-rate/docker/checkrate/scripts/update.sh` | |

**สร้าง 2 task:**

1. **`CheckRate update (manual)`** — ไม่ตั้งเวลา (Schedule → uncheck "Enable"): กด **Run** เองเมื่อจะอัปเดต
   ใช้ตอนเพิ่ง push ของใหม่แล้วอยากเห็นผลทันที
2. **`CheckRate update (weekly)`** — Schedule: **ทุกวันจันทร์ 07:00**
   เผื่อกรณีลืมกดเอง และเป็นการยืนยันสัปดาห์ละครั้งว่าคอนเทนเนอร์ที่รันอยู่ยังตรงกับโค้ดใน repo

> **เรื่องเวลา**: 07:00 มาก่อน cron ในคอนเทนเนอร์ที่รันตรวจอัตราตอน **09:00** อยู่ 2 ชั่วโมง —
> ห่างพอให้ build/restart เสร็จสบาย ๆ **อย่าตั้งให้ชน 09:00** เพราะคอนเทนเนอร์จะถูก recreate
> กลางคันแล้วงาน scrape รอบนั้นตายกลางทาง (ไม่ถึงกับเสียหาย — CSV เขียนแบบ atomic และรันใหม่ได้เร็ว
> เพราะมี parse cache — แต่ก็ไม่มีเหตุให้ไปชนกัน) และเลือกวันที่ตัวเองจะได้เห็นอีเมลแจ้งผลด้วย

สคริปต์ปลอดภัยเมื่อรันซ้ำ — รันตอนไม่มี commit ใหม่ก็ไม่เสียหาย (build ใช้ layer cache, `up -d`
ไม่ recreate ถ้า config ไม่เปลี่ยน) ผลลัพธ์ออกทั้ง stdout (เข้าอีเมลของ Task Scheduler)
และไฟล์ `update.log` ในโฟลเดอร์โปรเจกต์

> **ถ้าเคยรัน task นี้ด้วย `root` มาก่อน** ให้ลบ log เก่าทิ้งหนึ่งครั้งตอนเปลี่ยนมาเป็น `bom321`:
> `sudo rm -f /volume1/.../checkrate/update.log` — ไฟล์เดิมเป็นของ root ผู้ใช้ปกติเขียนทับไม่ได้
> (สคริปต์ตรวจให้เองแล้ว: เขียนไม่ได้จะเตือนแล้วรันต่อโดยไม่บันทึกไฟล์ ไม่ทำให้ deploy ล้ม)

**พฤติกรรมที่ควรรู้:**
- ข้อมูลจริง (CSV/PDF/config ใน `HOST_DATA_DIR`) อยู่ในโฟลเดอร์ `data/` ของโปรเจกต์ แต่ `git pull`
  ไม่แตะเพราะ `data/` อยู่ใน `.gitignore` (และไม่มีไฟล์ไหนใน `data/` ถูก track ไว้เลย)
- ถ้ามีไฟล์ที่ถูกแก้ค้างไว้บน NAS (`git status` ไม่สะอาด) หรือโค้ดแตกสายจาก `origin/main` สคริปต์จะ
  **หยุดพร้อมบอกเหตุผล ไม่ทับของเดิม** ต้องเข้าไปเก็บกวาดเองก่อน — รวมถึงไฟล์อย่าง
  `docker-compose.override.yml` ที่เคยสร้างไว้แก้ปัญหาเฉพาะหน้า ต้องลบทิ้งเมื่อทางแก้เข้า git แล้ว
- ถ้า Docker ยังไม่พร้อม (task รันตอน NAS เพิ่งบูต) สคริปต์จะรอสูงสุด 15 นาทีก่อนเริ่ม ปรับได้ด้วย env
  `DOCKER_WAIT_SEC` — เกินแล้วจึงจบด้วย error พร้อมข้อความจาก docker
- ถ้าเว็บไม่ตอบใน 90 วิ จะ dump `docker logs` 30 บรรทัดล่าสุด + พิมพ์คำสั่ง rollback ให้ แล้ว exit code 1
  (สคริปต์เลิกรอทันทีถ้าเห็นว่า `RestartCount` เกิน 2 = บูตแล้วตายซ้ำ ๆ ไม่ใช่แค่บูตช้า)
- image ของเวอร์ชันก่อนหน้าถูก tag ไว้เป็น `checkrate:previous` และ **ไม่ถูก `docker image prune` ลบทิ้ง**
- เปลี่ยน branch ได้ด้วย env: `BRANCH=dev sh scripts/update.sh`
- `scripts/` อยู่ใน git แล้ว (ตั้งแต่ ส.ค. 2569) — แก้บน Mac แล้ว `git pull` บน NAS ได้ของใหม่เลย
  ไม่ต้อง copy มือเหมือนเดิม

### แจ้งเตือน stopped unexpectedly

ทุกครั้งที่ deploy DSM จะส่งอีเมล/แจ้งเตือนว่า:

> Container checkrate stopped unexpectedly. Go to Container Manager for more information.

**เป็นสัญญาณเท็จ ไม่ใช่ของพัง** — Container Manager เฝ้าดู event ของ docker เองและเก็บ "สถานะที่ควรเป็น"
ไว้ในฐานข้อมูลของตัวเอง คอนเทนเนอร์ที่ดับโดยที่ DSM ไม่ได้เป็นคนสั่ง (`docker-compose up -d` ตอน
recreate = `docker stop` + `rm`) จึงถูกตีเป็นดับเอง **ไม่เกี่ยวกับ exit code และไม่เกี่ยวกับว่า deploy
สำเร็จหรือไม่** (`entrypoint.sh` ใช้ `exec uvicorn` → uvicorn เป็น PID 1 รับ SIGTERM เอง ออกด้วย code 0
อยู่แล้ว) ปล่อยไว้แล้วปัญหาคือวันที่คอนเทนเนอร์ตายเองจริง ๆ อีเมลจะหน้าตาเหมือนกันเป๊ะ จนแยกไม่ออก

**ทางแก้: ปิด event นี้ทิ้ง** — Control Panel → **Notification** → แท็บ **Rules** (DSM รุ่นเก่าเรียก
**Advanced**) → หา **Container Manager** ในรายการ → เอาติ๊กของ event ที่ว่าด้วยคอนเทนเนอร์หยุดทำงานออก

ยอมเสียการแจ้งเตือนของเคสที่คอนเทนเนอร์ตายเองจริงไป แต่ถึงเปิดไว้ก็แยกจากสัญญาณเท็จไม่ออกอยู่แล้ว
ส่วนที่ยังเหลือเป็นตาข่ายรับ: `update.sh` เช็ค `/api/health` + `RestartCount` ทุกรอบ deploy และถอยกลับ
อัตโนมัติถ้าเว็บไม่ขึ้น · `healthcheck` ใน `docker-compose.yml` ทำให้ `docker ps` บอกสถานะจริง

#### ⛔ ห้ามลองแก้ด้วย `synowebapi` (ลองแล้ว เจ็บแล้ว — ส.ค. 2569)

ทางที่ดูน่าจะสวยกว่าคือให้ `update.sh` สั่งหยุดผ่าน API ของ DSM เอง (`synowebapi --exec
api=SYNO.Docker.Container version=1 method=stop name=checkrate`) เพื่อให้ DSM บันทึกว่า "ผู้ใช้สั่งหยุด"
แล้วไม่แจ้งเตือน โดยยังเก็บแจ้งเตือนของเคสตายเองจริงไว้ **ทำจริงแล้วใช้ไม่ได้ และอันตราย** —
ทดสอบบนเครื่องจริง (v1.1.6 แล้วถอนออกใน v1.1.7):

```
[Line 265] Not a json value: checkrate
{ "error" : { "code" : 1301, "errors" : { "errors" :
  "{\"message\":\"No such container: a35f3b1546e5…\"}", "name" : "checkrate" } },
  "success" : false }
```

**เหตุผลที่ตัดสิน — Container Manager แปลชื่อคอนเทนเนอร์เป็น container ID จากฐานข้อมูลของตัวเอง
และไม่ sync ฐานข้อมูลนั้นเองเลย** ขณะที่ compose สร้าง container ID ใหม่ทุกครั้งที่ recreate:

| วัดอะไร | ผล |
|---|---|
| ยิง `method=stop` 2 นาทีหลัง deploy จบ | `No such container: a35f3b…` (ID ก่อน recreate) |
| ยิงซ้ำ **หลังเปิดหน้า Container Manager** ทิ้งไว้ครู่หนึ่ง | `success: true` ← sync แล้วจึงเล็งถูก |
| `docker-compose up -d --force-recreate` แล้วยิงทันที **โดยไม่เปิด UI** | `No such container: 1a0ed30a…` |

แถวสุดท้ายคือคำตัดสิน: **ไม่มีคนเปิด UI ให้ = ฐานข้อมูลค้างตลอด** ซึ่งตรงกับสถานการณ์ของ `update.sh`
ที่รันจาก Task Scheduler เสมอ → API เล็งคอนเทนเนอร์จริงไม่เจอทุกรอบ ไม่มีทางกันแจ้งเตือนได้เลย

สองข้อที่ **ไม่ใช่** เหตุผล (บันทึกไว้กันเข้าใจผิดซ้ำ):

- `Not a json value: checkrate` เป็นเสียงรบกวนเฉย ๆ — บรรทัดถัดไปโชว์ `param={"name":"checkrate"}`
  แปลว่ามันตีเป็นสตริงถูกแล้ว
- **การยิง API ตอน ID ค้างไม่ได้เตะคอนเทนเนอร์ที่รันอยู่ทิ้ง** — เทสต์แบบคุมตัวแปรแล้วคอนเทนเนอร์อยู่
  `Up (healthy)` เฉย ๆ · เคยเจอคอนเทนเนอร์ไปค้างสถานะ `Created` (เว็บดับ) ในช่วงเวลาใกล้กันครั้งหนึ่ง
  แต่**สาเหตุยังไม่ทราบ** ผู้ต้องสงสัยที่เหลือคือกลไก sync ของ DSM เอง/การเปิดหน้า Container Manager
  ไม่ใช่ตัวคำสั่ง — ถ้าวันหลังเจอคอนเทนเนอร์อยู่สถานะ `Created` เฉย ๆ ให้นึกถึงเรื่องนี้ก่อน
  แล้วกู้ด้วย `docker-compose up -d` (`update.sh` ก็กู้ให้เองเพราะ `up -d` อยู่ในเส้นทางปกติแล้ว)
- ถ้าเคยตั้งกฎ sudo ไว้ตามคู่มือรุ่นก่อน ลบทิ้งได้เลย ไม่มีอะไรใช้มันแล้ว:
  `sudo rm -f /etc/sudoers.d/checkrate-synowebapi`

---

## ขั้นตอนที่ 7 — ทดสอบ

1. เข้าเว็บ → หน้า **ตั้งค่าอีเมล** → กด **"✉️ ทดสอบส่งอีเมล"** เพื่อยืนยันว่าตั้งค่า SMTP ถูกต้อง
2. กด **"▶ รันตรวจสอบทันที (ทุกธนาคาร)"** เพื่อทดสอบ pipeline แบบเต็ม
3. ดูผลใน Log console และหน้าภาพรวม (ควรเห็นวันที่/อัตราล่าสุดอัปเดต)

---

## แก้ปัญหาที่เคยเจอจริง

### เว็บเข้าไม่ได้ — แยกอาการก่อน

| อาการจาก `curl` | แปลว่า | ไปดูที่ |
|---|---|---|
| `Connection refused` | ไม่มีใคร publish พอร์ตนี้เลย | `docker ps` คอนเทนเนอร์ตายสนิท / `HOST_WEB_PORT` ผิด |
| `Connection reset by peer` | docker-proxy รับสายแล้ว **แต่ข้างในคอนเทนเนอร์ไม่มีใครฟัง** | `docker logs checkrate` — คอนเทนเนอร์ตายหรือ `WEB_PORT` ไม่ตรงกับฝั่งขวาของ `ports:` |
| `405` จาก `curl -I` | **ปกติ ไม่ใช่ปัญหา** | `-I` ส่ง HEAD แต่ route รับแค่ GET — ดูหัว `server: uvicorn` ก็พอ (= แอปตอบเอง ไม่ใช่ docker-proxy) |

### คอนเทนเนอร์ restart วน

```bash
docker logs checkrate | tail -30
docker inspect checkrate --format '{{if .State.Health}}health={{.State.Health.Status}} {{end}}restarts={{.RestartCount}}'
```
- `[entrypoint] ❌ เขียน /data ไม่ได้` → เรื่องสิทธิ์ ดูขั้นตอนที่ 2 ข้อ 4 (ACL → ตั้ง `PUID`/`PGID`)
- **การ "กลับไปรันเป็น root" ไม่ช่วย** — `cap_drop: ALL` ตัด `DAC_OVERRIDE` ทิ้ง uid 0 ที่ไม่มี
  capability นี้ก็เขียนโฟลเดอร์ของ uid อื่นไม่ได้เหมือนกัน (และ `entrypoint.sh` ใช้แค่ `mkdir -p`/`test -w`
  ไม่มีคำสั่งไหนต้องใช้ capability เลย) แก้ที่ `PUID`/`PGID` หรือสิทธิ์ฝั่ง host เท่านั้น
- **อย่าลืมอ่าน log ให้จบ** — error อาจเปลี่ยนไปแล้วระหว่างที่ไล่แก้ (เจอจริง: ยังไล่ตาม
  "เปิดไฟล์ไม่ได้" อยู่ทั้งที่ error กลายเป็น "เขียน /data ไม่ได้" ไปแล้ว เสียเวลาไปหนึ่งรอบเต็ม)

### `git pull` บน NAS พังด้วย `packfile ... index unavailable`

พร้อมกับ `invalid reflog entry`, `missing blob`, `broken link from ...` เป็นร้อยบรรทัด —
**ทั้งหมดมาจากสาเหตุเดียว และไม่ใช่ repo เสีย** เช็คก่อน:

```bash
cd /volume1/bom321/Work/deposit-rate/docker/checkrate
ls -la .git/objects/pack/
```

ถ้าเห็นแบบนี้ (mode `000`, เจ้าของ `root`) แปลว่าไฟล์อยู่ครบแต่**อ่านไม่ได้**:
```
-rwxrwxrwx+ 1 root root  16400  multi-pack-index
----------  1 root root  16304  pack-22bc1f18....idx      ← อ่านไม่ได้
----------  1 root root 865079  pack-22bc1f18....pack
```

**สาเหตุ**: `update.sh` ถูกรันเป็น `root` จาก DSM Task Scheduler → git สร้าง packfile ใหม่ตอน
fetch/repack → ไฟล์ที่ root สร้างบนโฟลเดอร์แชร์ที่เปิด Synology ACL ได้ POSIX mode `000`
(เรื่องเดียวกับที่ `Dockerfile` เตือนไว้เรื่องไฟล์ที่ COPY เข้า image) → รอบถัดไปที่รัน git
ด้วยผู้ใช้ปกติจึงอ่าน pack ไม่ได้ทั้งก้อน **`git index-pack` ไม่ช่วย เพราะ index ไม่ได้หาย**

```bash
sudo chown -R bom321:users .git
sudo chmod -R u+rwX,go+rX .git     # ← ตัวสำคัญ mode 000 บล็อกแม้แต่เจ้าของ
git fsck                           # ต้องเงียบ
```

กันไม่ให้เกิดอีก (ตั้งครั้งเดียวต่อ repo — `update.sh` ตั้งให้เองด้วยแล้ว):
```bash
git config core.sharedRepository 0644    # ให้ git สร้างไฟล์ที่อ่านได้เสมอ ไม่ขึ้นกับ umask ของ root
```

ถ้ายังไม่หาย: `git clone` ใหม่ลงโฟลเดอร์ข้าง ๆ แล้วย้าย `.env` + `data/` ไปใส่ (ทั้งสองอย่างไม่ได้อยู่ใน git)

---

## หมายเหตุสำคัญ

- **ไม่มีการ hardcode path หรือรหัสผ่าน** — ทุกอย่างอ่านจาก environment variable (`.env`) และ `DATA_DIR`
- Path บน Mac เดิม (`/Users/bom321/...`) **ไม่ถูกใช้ในระบบนี้เลย** — เปลี่ยนเป็น `DATA_DIR=/data` (ใน container)
  ที่ map มาจาก `HOST_DATA_DIR` บน NAS ตามที่ตั้งใน `.env`
- ผู้รับอีเมลที่แก้ผ่านหน้าเว็บจะถูกเก็บใน `settings.json` (ใน `HOST_DATA_DIR`) และ override ค่า `EMAIL_TO` ใน `.env`
- เพิ่มธนาคารใหม่ในอนาคต: เพิ่มไฟล์ตัวอ่าน PDF ที่ `app/monitor/banks/<code>.py` แล้วลงทะเบียนใน
  `app/monitor/banks/__init__.py` — ไม่ต้องแก้โค้ดส่วนอื่น
- รายชื่อผู้ดูแล (`ADMIN_EMAILS`) ตั้งใน `.env` เท่านั้น — ไม่มีทางแก้จากหน้าเว็บ (กันไม่ให้ยกระดับสิทธิ์ตัวเองผ่าน API)
  ต้องแก้ `.env` แล้ว restart container ถ้าจะเพิ่ม/ลดผู้ดูแล
- session cookie เซ็นด้วย secret ที่ generate เก็บไว้ที่ `{HOST_DATA_DIR}/.session_secret` ให้อัตโนมัติ (คงอยู่ข้าม restart)
  **แนะนำให้ตั้ง `SESSION_SECRET` ใน `.env` เองแทน** — `{HOST_DATA_DIR}` มักเข้าถึงได้ผ่าน SMB/File Station
  บนบัญชี DSM อื่น ใครอ่านไฟล์ `.session_secret` ได้ก็ปลอม session cookie เป็น admin ได้ทันทีโดยไม่ต้อง
  ผ่าน OTP เลย — ถ้าไม่ได้ตั้ง env จะมี log warning เตือนตอนคอนเทนเนอร์บูตทุกครั้ง อย่าง `HOST_DATA_DIR`
  เองก็ไม่ควรแชร์ผ่าน SMB ให้ทุกคนเข้าถึงได้ตามหลักการเดียวกัน
  เว็บนี้ไม่มี HTTPS ในสแตกนี้ (ไม่มี reverse proxy) — ถ้าเปิดใช้งานนอก LAN ที่เชื่อถือได้ ควรเพิ่ม HTTPS/reverse proxy เอง
  **ถ้าเปิดผ่าน reverse proxy หรือ Cloudflare Tunnel ที่มี HTTPS จริงแล้ว ต้องตั้ง `COOKIE_SECURE=1`
  ใน `.env` เสมอ** ไม่งั้น session cookie จะไม่มี flag `Secure` (วิ่ง plaintext ได้ถ้ามีใครดักที่ต้นทาง
  ก่อนถึง proxy) — ค่าเริ่มต้น `COOKIE_SECURE=0` เจตนาให้ใช้งานบน LAN ธรรมดาได้โดยไม่ต้องตั้งอะไรเพิ่ม
  (ตั้ง `1` ทั้งที่ยังไม่มี HTTPS จริง จะทำให้ login ไม่ได้เลยเพราะเบราว์เซอร์ไม่ส่ง cookie ที่มี flag
  `Secure` ผ่าน HTTP)
