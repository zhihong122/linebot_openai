"""Validate OCR prescription facts and write them under the upload's patient."""

from datetime import date, time, timedelta
from decimal import Decimal
import re
import unicodedata


# Local clock times used to display explicitly printed meal slots in the bot.
MEAL_TIMES = {
    "breakfast": time(8),
    "lunch": time(12),
    "dinner": time(18),
    "bedtime": time(22),
}


def normalized_name(value):
    if not isinstance(value, str):
        return ""
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def prescription_date(value):
    if not isinstance(value, str):
        return None
    value = unicodedata.normalize("NFKC", value).strip()
    match = re.fullmatch(
        r"(?:(民國)\s*)?([0-9]{2,4})\s*[-/.年]\s*([0-9]{1,2})\s*[-/.月]\s*([0-9]{1,2})日?",
        value,
    )
    if not match:
        return None
    era, year, month, day = match.groups()
    try:
        return date(int(year) + (1911 if era or len(year) < 4 else 0), int(month), int(day))
    except ValueError:
        return None


def printed_text(value, limit):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > limit or "\x00" in value:
        return None
    if value in {"未標示", "看不清楚", "不明", "未知", "-"}:
        return None
    return value


def daily_times(item, course_days, dose):
    """Only schedule a complete daily regimen transcribed from the image."""
    count = item.get("times_per_day")
    entries = item.get("times")
    if (item.get("daily") is not True or item.get("as_needed") is not False
            or not course_days or not dose or type(count) is not int
            or not 1 <= count <= 24 or not isinstance(entries, list) or len(entries) != count):
        return []
    slots = []
    for entry in entries:
        if not isinstance(entry, str):
            return []
        if entry in MEAL_TIMES:
            slots.append((MEAL_TIMES[entry], entry))
        elif re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", entry):
            slots.append((time.fromisoformat(entry), None))
        else:
            return []
    return slots if len({clock for clock, _ in slots}) == count else []


def printed_quantity(value):
    value = printed_text(value, 40)
    if value is None:
        return None, None
    match = re.fullmatch(
        r"([0-9]{1,7}(?:\.[0-9]{1,4})?)\s*(錠|粒|顆|包|袋|瓶|支|份|貼|mL|毫升)",
        unicodedata.normalize("NFKC", value), re.IGNORECASE,
    )
    if not match or Decimal(match[1]) <= 0:
        return None, None
    unit = "mL" if match[2].lower() in {"ml", "毫升"} else match[2]
    return Decimal(match[1]), unit


def import_prescription(cursor, scan_id, facts, today, *, name_confirmed=False):
    """Caller owns the transaction and has locked the scan row.

    name_confirmed：上傳者看過藥袋，確認是這位長者的，姓名讀錯或讀不到都照常匯入。
    """
    if not isinstance(facts, dict):
        return {"status": "missing_prescription"}
    name = normalized_name(facts.get("patient_name"))
    issued = prescription_date(facts.get("prescribed_on"))
    if (not name and not name_confirmed) or not issued:
        return {
            "status": "missing_identity",
            "missing_fields": [
                label for value, label in ((name or name_confirmed, "病患姓名"), (issued, "調劑／開藥日期"))
                if not value
            ],
        }
    if issued > today:
        return {"status": "future_prescription"}

    # Lock the patient so separate uploaded images cannot import the same rows concurrently.
    cursor.execute(
        """SELECT p.id, p.full_name FROM patients p
           JOIN ai_medication_scans s ON s.patient_id = p.id
           WHERE s.id = %s AND p.is_active = TRUE FOR UPDATE OF p""",
        (scan_id,),
    )
    patient = cursor.fetchone()
    if not patient or (normalized_name(patient[1]) != name and not name_confirmed):
        return {"status": "name_mismatch"}
    patient_id = patient[0]

    items = facts.get("medications")
    if not isinstance(items, list) or not items or len(items) > 50:
        return {"status": "missing_medications"}
    added = scheduled = duplicates = skipped = unscheduled = expired = unknown_course = 0
    for item in items:
        medication = printed_text(item.get("name"), 200) if isinstance(item, dict) else None
        if not medication:
            skipped += 1
            continue
        strength = printed_text(item.get("strength"), 100)
        instructions = printed_text(item.get("instructions"), 1000)
        dose = printed_text(item.get("dose"), 100)
        course_days = item.get("course_days")
        end_from_duration = None
        if type(course_days) is int and 1 <= course_days <= (date.max - issued).days + 1:
            end_from_duration = issued + timedelta(days=course_days - 1)
        printed_end = prescription_date(item.get("course_ends_on"))
        end = printed_end or end_from_duration
        if not end or end < issued or (printed_end and end_from_duration and printed_end != end_from_duration):
            unknown_course += 1
            continue
        if end < today:
            expired += 1
            continue
        course_days = (end - issued).days + 1
        slots = daily_times(item, course_days, dose)
        total_quantity, quantity_unit = printed_quantity(item.get("total_quantity"))
        dose_quantity, dose_unit = printed_quantity(dose)
        if dose_unit != quantity_unit:
            dose_quantity = None
        cursor.execute(
            """SELECT id FROM medications
               WHERE patient_id = %s AND COALESCE(dispense_date, start_date) = %s
                 AND lower(trim(medication_name)) = lower(trim(%s))
                 AND lower(trim(COALESCE(dosage, ''))) = lower(trim(COALESCE(%s, '')))
                 AND COALESCE(instructions, '') = COALESCE(%s, '') LIMIT 1""",
            (patient_id, issued, medication, strength, instructions),
        )
        if cursor.fetchone():
            duplicates += 1
            continue
        cursor.execute(
            """INSERT INTO medications (
                   patient_id, medication_name, dosage, instructions, dispense_date,
                   start_date, end_date, course_days, times_per_day, is_active,
                   total_quantity, dose_per_time, quantity_unit
               ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (patient_id, medication, strength, instructions, issued, issued, end,
             course_days, len(slots) or None, True,
             total_quantity, dose_quantity, quantity_unit),
        )
        medication_id = cursor.fetchone()[0]
        added += 1
        unscheduled += not bool(slots)
        for clock, slot in slots:
            cursor.execute(
                """INSERT INTO medication_schedules (
                       medication_id, schedule_time, meal_slot, dose_amount,
                       starts_on, ends_on, weekdays, is_active
                   ) VALUES (%s,%s,%s,%s,%s,%s,%s,TRUE)""",
                (medication_id, clock, slot, dose, issued, end, list(range(1, 8))),
            )
            scheduled += 1

    return {
        "status": "processed", "added": added, "scheduled": scheduled,
        "duplicates": duplicates, "skipped": skipped, "unscheduled": unscheduled,
        "expired": expired, "unknown_course": unknown_course,
    }


def import_message(summary):
    status = summary["status"]
    if status == "processed":
        return (
            f"開藥資訊新增 {summary['added']} 項藥物，建立 {summary['scheduled']} 個服藥時段。"
            f"已有紀錄 {summary['duplicates']} 項，藥名未確認 {summary['skipped']} 項，"
            f"新增藥物中未建立排程 {summary['unscheduled']} 項。"
            f"療程已結束 {summary.get('expired', 0)} 項，"
            f"療程無法確認 {summary.get('unknown_course', 0)} 項。"
        )
    if status == "missing_identity" and summary.get("missing_fields"):
        missing = "、".join(summary["missing_fields"])
        return f"無法確認藥單上的{missing}，已保留辨識紀錄。"
    return {
        "missing_prescription": "未取得可匯入的處方資訊，已保留辨識紀錄。",
        "missing_identity": "無法確認藥單上的病患姓名或開藥日期，已保留辨識紀錄。",
        "outside_date_window": "這筆掃描先前未匯入，已保留辨識紀錄。",
        "future_prescription": "開藥日期還沒到，已保留辨識紀錄。",
        "name_mismatch": "藥單上的病患姓名與所屬長者資料不符，已保留辨識紀錄。",
        "missing_medications": "未取得可匯入的藥品，已保留辨識紀錄。",
        "failed": "暫時無法寫入開藥資訊，已保留辨識紀錄。請稍後重新上傳。",
    }[status]
