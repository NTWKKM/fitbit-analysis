---
name: fitbit-report
description: ดึงและซิงก์ข้อมูล Fitbit Air ผ่าน Google Health API v4 เก็บใน SQLite (data/health.db) + raw archive รายเดือน วิเคราะห์แนวโน้มต่อเนื่องระยะสั้น (7/14 วัน) กลาง (30/90 วัน) และยาว (6 เดือน/1 ปี/ทั้งหมด) พร้อมสร้าง Generative UI dashboard + inline summary widget ภาษาไทยใน Antigravity พร้อมดัชนีความพร้อมรายวัน (readiness), สัญญาณล้า/ป่วยหลายตัว (illnessSignal), แผนวันนี้ (todayPlan), โหลดฝึก ACWR, วิเคราะห์โซนหัวใจ/กีฬา, หนี้การนอน/ความสม่ำเสมอ/social jetlag, lag correlation และตรวจการสวมใส่ (wear guard) ใช้เมื่อผู้ใช้ขอ "วิเคราะห์ fitbit", "รายงานสุขภาพ", "ซิงก์ fitbit", "backfill fitbit", "สรุปการนอน/ชีพจร/ก้าวเดิน", "ความพร้อมวันนี้", "ควรฝึกหนักไหม", "ACWR", "หนี้การนอน", "เทียบเดือน" หรือ "คืนที่ไม่ได้ใส่นาฬิกา"
---

# Fitbit Air Continuous Health Report (Google Health API v4)

## โครงสร้างข้อมูลในเครื่อง (`data/`)
- `data/health.db` — SQLite (WAL mode) เก็บ `daily_metrics`, `exercises`, `events`, `sync_state`, `sync_runs`, `insights_history`
- `data/raw/<type>/YYYY-MM.json.gz` — ข้อมูลดิบจาก API บีบอัดแยกรายเดือน
- `data/views/summary.json` — สรุป Multi-Horizon + `personal` (ตัด series ยาวออกเพื่อความกะทัดรัด)
- `data/views/daily.json` — ข้อมูลรายวัน 90 วันล่าสุด + `horizons` + `personal` สำหรับ render `fitbit_report.html`
- `data/insights/latest.json` + `data/insights/history/YYYY-MM-DD.json` + ตาราง `insights_history` — บทวิเคราะห์ของ Agent (บันทึกผ่าน `save-insight`)
- `data/goals.json` *(optional)* — เป้าหมายส่วนบุคคล (`stepsGoal`, `sleepTargetMin`, `azmWeeklyGoal`, `activeDayAzm`, `hardDayAzm`, `earlyBedMin`, `minValidSleepMin`) หากไม่มีจะใช้ค่าเริ่มต้น

---

## เลือกโหมดการทำงานตามคำขอผู้ใช้ (Execution Modes)

### โหมด A — Quick Check (คำถามสั้น: *"ความพร้อมวันนี้"*, *"ควรฝึกหนักไหม"*, *"เมื่อคืนนอนเป็นไง"*)
1. รัน `python3 -m fitbit_health brief` ก่อน — ถ้า `Sync` สด (<2 ชม.) ข้าม `sync` ได้เลย; ถ้าเก่ากว่า 2 ชม. ให้รัน `python3 -m fitbit_health sync && python3 -m fitbit_health brief`
2. รัน `python3 -m fitbit_health render --only summary --out-dir "<Artifact Directory Path>"` (ไฟล์ ~25 KB ไม่ต้องคัดลอกผ่าน `write_file`)
3. **ตอบสั้นและเข้าใจง่ายเป็นหลัก**: เปิดด้วยสรุปภาษาพูดที่คนทั่วไปเข้าใจทันที (วันนี้ร่างกายพร้อมแค่ไหน · เมื่อคืนนอนพอไหม · วันนี้ควรออกแรง/เดิน/เข้านอนอย่างไร) โดยเลี่ยงการพ่นตัวย่อเทคนิคติดกัน (เก็บค่าเทคนิคอย่าง `HRV`, `ACWR`, `SpO₂` ไว้ในวงเล็บสั้นๆ เฉพาะที่จำเป็น) พร้อมฝัง `<agent-embed src="file:///<Artifact Directory Path>/fitbit_summary.html"></agent-embed>` และ disclaimer

### โหมด B — Full Report (*"รายงานสุขภาพ"*, *"/fitbit-report"*, *"วิเคราะห์ fitbit"*)
1. **ซิงก์ข้อมูลล่าสุด (Incremental Daily Sync)**:
   ```bash
   python3 -m fitbit_health sync
   ```
   - ระบบดึงแบบ incremental (`--overlap-days 3`), merge raw archive, upsert ลง `data/health.db`, กรอง `NaN`/`Inf`, สร้าง `summary.json`/`daily.json` ใหม่ และเตือนอัตโนมัติถ้า OAuth refresh token เหลือ `< 2 วัน`
   - หากผู้ใช้ขอ **Backfill**: `python3 -m fitbit_health backfill --max-years 5 --empty-stop 6`
   - หาก token หมดอายุ (`ReauthRequired`, โหมด Testing 7 วัน) ให้แจ้งผู้ใช้รัน `python3 -m fitbit_health login`
   - หากไม่มี `.env` ให้แจ้งผู้ใช้คัดลอก `.env.example` เป็น `.env` เอง (ห้ามใส่ secret ใน tool arguments)
2. **อ่านข้อมูลกระชับผ่าน `brief`** (ประหยัด token กว่าอ่าน `summary.json` ทั้งไฟล์):
   ```bash
   python3 -m fitbit_health brief
   ```
   - ใช้ `python3 -m fitbit_health brief --json` หรืออ่าน `data/views/summary.json` เฉพาะเมื่อต้องการรายละเอียดรายเดือน (`horizons.monthly`) หรือ `lag` เพิ่มเติม
   - ตรวจ `previousInsight.watchListFollowUp` เพื่อติดตามผลจากรอบก่อนว่าเรื่องที่เฝ้าระวังดีขึ้น/ทรงตัว/แย่ลง
   - หมายเหตุ: `partialToday` คือวันนี้ซึ่งอาจยังเก็บข้อมูลไม่ครบวัน — อย่ารายงานก้าวเดิน/แคลอรีของวันนี้ว่าเป็นภาวะผิดปกติ
3. **วิเคราะห์ต่อเนื่อง 3 ระยะ และบันทึกผ่าน `save-insight`**:
   - ครอบคลุม **ระยะสั้น (7–14 วัน)**, **ระยะกลาง (30–90 วัน)**, **ระยะยาว (6 เดือน/1 ปี/รายเดือน)**
   - **ใช้ตัวเลขเฉพาะบุคคลที่คำนวณไว้แล้ว (ห้ามคำนวณซ้ำเอง)**:
     - `readiness` + `illnessSignal` (HRV/RHR/Temp/Resp Rate หลายตัวพร้อมกัน) + `todayPlan`
     - `trainingLoad` (ACWR, currentWeek) + `exerciseIntel` (โซนหัวใจ, recovery cost แยกชนิดกีฬา)
     - `sleep` (Deep+REM, หนี้นอน, Efficiency/Latency/Awake, Regularity SD, Social Jetlag) + `weightTrend`
     - `wear` (`missingNights` / `partialNights`): **ต้องแจ้งก่อน** ว่าคืนเหล่านี้ไม่ใช่วันพัก และห้ามรายงานว่า "นอน 0 ชม."
   - **แบ่งบทวิเคราะห์เป็น 2 ระดับความลึกเสมอ**:
     1. **`easySummary` + `easyBullets` (สำหรับโหมดสรุปเข้าใจง่าย & วิดเจ็ตแชท)**: ใช้ภาษาพูดเข้าใจง่าย ไม่ใช้คำย่อเทคนิค (`ACWR`, `RMSSD`, `z-score`, `SpO₂`, `AZM`) แปลความหมายให้เห็นภาพว่า สภาพร่างกายเป็นอย่างไร นอนพอไหม ขยับตัวสมดุลไหม และวันนี้ควรทำอะไร
     2. **`summary` + `items` (สำหรับโหมดข้อมูลเชิงลึก)**: ใส่รายละเอียด 3 ระยะพร้อมตัวเลขจริง อย่างน้อย 4 รายการ (`level`: `good|warn|alert|info`), `recommendations` 3–5 ข้อที่ทำตามได้ทันที และ `watchList` สำหรับติดตามรอบถัดไป
   - บันทึกลง `latest.json` + `history/YYYY-MM-DD.json` + `health.db (insights_history)` ในคำสั่งเดียว:
     ```bash
     python3 -m fitbit_health save-insight <<'JSON'
     {
       "easySummary": "สรุปภาษาพูดเข้าใจง่าย 1–2 ประโยค (ไร้ศัพท์เทคนิค เช่น วันนี้ร่างกายฟื้นตัวดี นอนใกล้เป้า พร้อมออกกำลังตามปกติ)",
       "easyBullets": [
         "สภาพร่างกาย: สดชื่น ชีพจรขณะพักนิ่งดีใกล้ค่าปกติของคุณ",
         "การนอน: เฉลี่ย 7 ชม. 10 นาที/คืน พักผ่อนเพียงพอ",
         "การขยับตัว: ออกกำลังสม่ำเสมอ 4 วันในสัปดาห์นี้ ความหนักกำลังพอดี"
       ],
       "summary": "สรุปภาพรวมเชิงลึก 2–3 ประโยคภาษาไทย (เชื่อมโยงระยะสั้น กลาง ยาว)",
       "items": [{"level": "good|warn|alert|info", "title": "หัวข้อสั้น", "text": "รายละเอียดพร้อมตัวเลขจริง"}],
       "recommendations": ["คำแนะนำเชิงปฏิบัติที่เข้าใจง่าย 3–5 ข้อ"],
       "watchList": [{"metric": "rhr", "label": "RHR 7d", "baseline": 72.4, "direction": "down", "reason": "ติดตามหลังโหลดเพิ่ม"}]
     }
     JSON
     ```
4. **Render Generative UI ตรงไปยัง `<Artifact Directory Path>`** (ไม่ต้องอ่าน/เขียนไฟล์ HTML ผ่าน LLM):
   ```bash
   python3 -m fitbit_health render --out-dir "<Artifact Directory Path>"
   ```
   - ในข้อความตอบกลับแชท: **สรุปสั้นแบบเข้าใจง่ายนำก่อน 3–4 บรรทัด** (ไม่ต้องคัดลอกตัวเลขทุกตัวซ้ำกับในรายงาน)
   - ฝัง `fitbit_summary.html` (~25 KB, ≤450px) ในแชทด้วย:
     ```html
     <agent-embed src="file:///<Artifact Directory Path>/fitbit_summary.html"></agent-embed>
     ```
   - แนบลิงก์ clickable `[fitbit_report.html](file:///<Artifact Directory Path>/fitbit_report.html)` (เปิดมาจะเจอหน้า **"สรุปเข้าใจง่าย"** เป็นค่าเริ่มต้น และมีปุ่มสลับไป **"ข้อมูลเชิงลึก"** ได้)
   - ระบุ disclaimer เสมอว่าเป็นข้อมูลเพื่อการดูแลสุขภาพทั่วไป (wellness) ไม่ใช่การวินิจฉัยทางการแพทย์

### โหมด C — Deep-Dive / Period Comparison (*"เทียบเดือนนี้กับเดือนก่อน"*, *"เทียบช่วงวันที่"*)
- รัน `python3 -m fitbit_health compare <period_a> <period_b>` (รองรับ `YYYY-MM` เช่น `2026-11 2026-12` หรือ `YYYY-MM-DD:YYYY-MM-DD`) แล้วสรุปความแตกต่างพร้อมบริบทจาก `brief`

---

## การตั้งเวลาอัตโนมัติ (Optional)
- ผู้ใช้สามารถใช้ `/schedule` เพื่อตั้งรัน `python3 -m fitbit_health sync` ทุกเช้า (กันข้อมูลหลุด 3-day overlap) หรือให้สรุปรายสัปดาห์อัตโนมัติทุกเย็นวันอาทิตย์

## ข้อควรระวังด้านความเป็นส่วนตัว (PHI / PDPA)
- ห้ามส่งข้อมูลจาก `data/` หรือ `.secrets/` ออกนอกเครื่อง
- ห้าม commit `.env`, `.secrets/`, หรือ `data/` ลง git
