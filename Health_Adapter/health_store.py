"""健康量測資料的共用儲存層。

Apple Health（HealthWear App 或 iOS 捷徑）、Google Health API 與 LINE 手動輸入
都寫進同一張 health_measurements，時間線匯出只讀這張表。

這裡只做格式檢查與儲存，不判斷數值是否異常：異常門檻屬於臨床判斷，
系統不提供。
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")


class HealthDataError(ValueError):
    """可安全回給上傳端的格式錯誤訊息。"""


# 統一指標名稱、單位與合理範圍。範圍只用來擋掉明顯的單位或格式錯誤
# （例如 0.97 被當成 97%），不是臨床正常值。
METRICS = {
    "heart_rate": ("bpm", 20, 250),
    "resting_heart_rate": ("bpm", 20, 200),
    "hrv_sdnn": ("ms", 1, 400),
    "hrv_rmssd": ("ms", 1, 400),
    "spo2": ("%", 50, 100),
    "respiratory_rate": ("breaths/min", 3, 70),
    "wrist_temperature": ("°C", 25, 45),
    "steps": ("count", 0, 100000),
    "bp_systolic": ("mmHg", 50, 260),
    "bp_diastolic": ("mmHg", 25, 160),
    "blood_glucose": ("mg/dL", 20, 700),
}

METRIC_ALIASES = {
    "heartrate": "heart_rate",
    "hkquantitytypeidentifierheartrate": "heart_rate",
    "restingheartrate": "resting_heart_rate",
    "hkquantitytypeidentifierrestingheartrate": "resting_heart_rate",
    "hrv": "hrv_sdnn",
    "heart_rate_variability": "hrv_sdnn",
    "hkquantitytypeidentifierheartratevariabilitysdnn": "hrv_sdnn",
    "oxygen_saturation": "spo2",
    "hkquantitytypeidentifieroxygensaturation": "spo2",
    "hkquantitytypeidentifierrespiratoryrate": "respiratory_rate",
    "hkquantitytypeidentifierapplesleepingwristtemperature": "wrist_temperature",
    "step_count": "steps",
    "hkquantitytypeidentifierstepcount": "steps",
    "blood_pressure_systolic": "bp_systolic",
    "hkquantitytypeidentifierbloodpressuresystolic": "bp_systolic",
    "blood_pressure_diastolic": "bp_diastolic",
    "hkquantitytypeidentifierbloodpressurediastolic": "bp_diastolic",
    "hkquantitytypeidentifierbloodglucose": "blood_glucose",
}

SOURCES = {"apple_healthkit", "google_health_api", "manual"}


def normalize_metric(metric):
    text = str(metric or "").strip()
    if not text:
        raise HealthDataError("缺少 metric")
    lowered = text.lower()
    name = lowered if lowered in METRICS else METRIC_ALIASES.get(lowered)
    if not name:
        raise HealthDataError("不支援的 metric")
    return name


def parse_time(value, now=None):
    """接受 ISO 8601；未帶時區時視為台灣時間。拒絕超過現在 10 分鐘的未來時間。"""
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value or "").strip()
        if not text:
            raise HealthDataError("缺少 measured_at")
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise HealthDataError("measured_at 格式錯誤，請使用 ISO 8601") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TAIPEI_TZ)
    moment = moment.astimezone(timezone.utc)
    now = now or datetime.now(timezone.utc)
    if moment > now + timedelta(minutes=10):
        raise HealthDataError("measured_at 不可晚於現在")
    if moment < now - timedelta(days=400):
        raise HealthDataError("measured_at 過舊")
    return moment


def parse_value(metric, value, unit=None):
    if isinstance(value, bool):
        raise HealthDataError("value 必須是數字")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise HealthDataError("value 必須是數字") from None
    if not number.is_finite():
        raise HealthDataError("value 必須是數字")
    # HealthKit 的血氧常以 0–1 的比例輸出。
    if metric == "spo2" and Decimal("0") < number <= Decimal("1") and unit != "%":
        number *= 100
    _, low, high = METRICS[metric]
    if not (low <= number <= high):
        raise HealthDataError(f"{metric} 數值超出可接受範圍（{low}–{high}）")
    return number


def dedupe_key(source, metric, measured_at, external_id=None):
    base = f"{source}|{metric}|{measured_at.isoformat()}|{external_id or ''}"
    return hashlib.sha256(base.encode()).hexdigest()


def make_record(patient_id, source, metric, value, measured_at, *, unit=None,
                manufacturer=None, model=None, raw=None, external_id=None,
                now=None):
    if source not in SOURCES:
        raise HealthDataError("不支援的資料來源")
    metric = normalize_metric(metric)
    moment = parse_time(measured_at, now=now)
    number = parse_value(metric, value, unit)
    return {
        "patient_id": patient_id,
        "source": source,
        "metric": metric,
        "value": number,
        "unit": METRICS[metric][0],
        "measured_at": moment,
        "device_manufacturer": (str(manufacturer)[:100] if manufacturer else None),
        "device_model": (str(model)[:100] if model else None),
        "raw_data": raw,
        "dedupe_key": dedupe_key(source, metric, moment, external_id),
    }


# =========================================================
# Schema
# =========================================================

MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS health_measurements (
    id BIGSERIAL PRIMARY KEY,
    patient_id UUID NOT NULL REFERENCES patients(id),
    source TEXT NOT NULL,
    device_manufacturer TEXT,
    device_model TEXT,
    metric TEXT NOT NULL,
    value NUMERIC NOT NULL,
    unit TEXT,
    measured_at TIMESTAMPTZ NOT NULL,
    raw_data JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE health_measurements ADD COLUMN IF NOT EXISTS dedupe_key TEXT;
ALTER TABLE health_measurements ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE health_measurements ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;
CREATE UNIQUE INDEX IF NOT EXISTS uq_health_measurements_dedupe
    ON health_measurements (patient_id, dedupe_key);
CREATE INDEX IF NOT EXISTS idx_health_measurements_patient_metric_time
    ON health_measurements (patient_id, metric, measured_at);

ALTER TABLE patients ADD COLUMN IF NOT EXISTS health_api_key TEXT;
ALTER TABLE patients ADD COLUMN IF NOT EXISTS health_api_key_hash TEXT;
UPDATE patients
   SET health_api_key_hash = encode(sha256(convert_to(health_api_key, 'UTF8')), 'hex'),
       health_api_key = NULL
 WHERE health_api_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_patients_health_api_key_hash
    ON patients (health_api_key_hash) WHERE health_api_key_hash IS NOT NULL;

CREATE TABLE IF NOT EXISTS health_timeline_links (
    token_hash TEXT PRIMARY KEY,
    patient_id UUID NOT NULL REFERENCES patients(id),
    created_by UUID REFERENCES app_users(id),
    days INTEGER NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_health_timeline_links_expiry
    ON health_timeline_links (expires_at);
"""


def migrate(cursor):
    """冪等；啟動時由 init_database() 呼叫。既有明文金鑰會改存雜湊並清除明文。"""
    cursor.execute(MIGRATION_SQL)


# =========================================================
# 上傳金鑰
# =========================================================

def hash_secret(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def issue_api_key(cursor, patient_id):
    """產生新金鑰，只存雜湊；舊金鑰立即失效。明文只回傳這一次。"""
    key = "hw_" + secrets.token_urlsafe(32)
    cursor.execute(
        "UPDATE patients SET health_api_key_hash=%s, health_api_key=NULL "
        "WHERE id=%s AND is_active=TRUE",
        (hash_secret(key), patient_id),
    )
    if cursor.rowcount != 1:
        raise HealthDataError("找不到這位長者")
    return key


def patient_for_api_key(cursor, api_key):
    if not api_key or len(api_key) > 200:
        return None
    cursor.execute(
        """
        SELECT p.id
        FROM patients p
        JOIN app_users u ON u.id = p.linked_user_id
        WHERE p.health_api_key_hash = %s
          AND p.is_active = TRUE
          AND u.is_active = TRUE
        LIMIT 1
        """,
        (hash_secret(api_key),),
    )
    row = cursor.fetchone()
    return row[0] if row else None


# =========================================================
# 寫入
# =========================================================

def save_records(cursor, records):
    """同一筆（同來源、指標、時間、外部 ID）重送時覆蓋數值，不會重複。"""
    ids = []
    for record in records:
        cursor.execute(
            """
            INSERT INTO health_measurements (
                patient_id, source, device_manufacturer, device_model,
                metric, value, unit, measured_at, raw_data, dedupe_key
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
            ON CONFLICT (patient_id, dedupe_key) DO UPDATE SET
                value = EXCLUDED.value,
                unit = EXCLUDED.unit,
                device_manufacturer = EXCLUDED.device_manufacturer,
                device_model = EXCLUDED.device_model,
                raw_data = EXCLUDED.raw_data,
                updated_at = now()
            RETURNING id
            """,
            (
                record["patient_id"], record["source"],
                record["device_manufacturer"], record["device_model"],
                record["metric"], record["value"], record["unit"],
                record["measured_at"],
                json.dumps(record["raw_data"], ensure_ascii=False, default=str)
                if record["raw_data"] is not None else None,
                record["dedupe_key"],
            ),
        )
        ids.append(cursor.fetchone()[0])
    return ids


# =========================================================
# LINE 手動輸入
# =========================================================

def parse_manual_entry(text):
    """解析「血壓 130/80」「血壓 130/80 72」「血糖 110」，可在最後加長者姓名。

    回傳 (readings, patient_name) 或 None（不是這類指令）。
    readings 為 [(metric, Decimal)]；格式或範圍錯誤時拋 HealthDataError。
    """
    import re

    text = (text or "").strip().replace("／", "/").replace("　", " ")
    match = re.fullmatch(
        r"血壓\s*(\d{2,3})\s*/\s*(\d{2,3})(?:\s+(\d{2,3}))?(?:\s+(\S.{0,30}))?", text)
    if match:
        sys_v = parse_value("bp_systolic", match.group(1))
        dia_v = parse_value("bp_diastolic", match.group(2))
        if dia_v >= sys_v:
            raise HealthDataError("收縮壓應大於舒張壓，請確認輸入順序，例如：血壓 130/80")
        readings = [("bp_systolic", sys_v), ("bp_diastolic", dia_v)]
        if match.group(3):
            readings.append(("heart_rate", parse_value("heart_rate", match.group(3))))
        return readings, (match.group(4) or "").strip() or None
    match = re.fullmatch(r"血糖\s*(\d{2,3})(?:\s+(\S.{0,30}))?", text)
    if match:
        return ([("blood_glucose", parse_value("blood_glucose", match.group(1)))],
                (match.group(2) or "").strip() or None)
    if re.match(r"^(血壓|血糖)(\s|\d|$)", text):
        raise HealthDataError(
            "格式：血壓 130/80（可加脈搏：血壓 130/80 72）或 血糖 110（mg/dL）")
    return None


def save_manual_entry(cursor, patient_id, readings, entered_by=None, now=None):
    moment = now or datetime.now(timezone.utc)
    entry_id = secrets.token_hex(8)
    records = [
        make_record(patient_id, "manual", metric, value, moment,
                    raw={"entered_by": str(entered_by) if entered_by else None},
                    external_id=entry_id, now=moment)
        for metric, value in readings
    ]
    save_records(cursor, records)
    return moment
