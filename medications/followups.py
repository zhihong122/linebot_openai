"""回診提醒：回診前 3 天的早上 9 點起，通知長者和開啟提醒的家屬，每人一次。

由服藥提醒的排程（python -m medications.reminders，每 5 分鐘）順便執行，不用另外建立排程。
預設關閉，家屬在行事曆頁面開啟後才會通知，因為推播會用掉 LINE 每月則數。
"""
import uuid
from datetime import timedelta, timezone

import requests

TZ = timezone(timedelta(hours=8))
DAYS_BEFORE = 3
REMINDER_TIME = "09:00"
MAX_ATTEMPTS = 3
# 行程沒有獨立的回診類型：頁面新增的一律是 hospital_visit，所以用名稱分辨，領藥等行程不提醒。
VISIT_WORDS = ("回診", "看診", "複診", "覆診", "門診", "就診")

DDL = """
CREATE TABLE IF NOT EXISTS followup_reminder_settings (
    patient_id UUID NOT NULL,
    family_user_id UUID NOT NULL,
    is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    days_before INTEGER NOT NULL DEFAULT 3,
    reminder_time TIME NOT NULL DEFAULT '09:00',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (patient_id, family_user_id)
);
CREATE TABLE IF NOT EXISTS followup_reminder_delivery (
    event_id TEXT NOT NULL,
    recipient TEXT NOT NULL,
    remind_on DATE NOT NULL,
    retry_key UUID NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    accepted_at TIMESTAMPTZ,
    PRIMARY KEY (event_id, recipient, remind_on)
);
"""

DUE = """
SELECT ce.id::text, ce.title, ce.location, ce.starts_at, frs.days_before,
       COALESCE(NULLIF(p.full_name,''),'長者'), elder.line_user_id, family.line_user_id
FROM followup_reminder_settings frs
JOIN calendar_events ce ON ce.patient_id=frs.patient_id AND COALESCE(ce.is_active,TRUE)=TRUE
JOIN patients p ON p.id=ce.patient_id AND p.is_active=TRUE
LEFT JOIN app_users elder ON elder.id=p.linked_user_id AND elder.is_active=TRUE
JOIN app_users family ON family.id=frs.family_user_id AND family.is_active=TRUE
WHERE frs.is_enabled=TRUE
  AND (ce.event_type::text='follow_up' OR ce.title ~ %(words)s)
  AND (ce.starts_at AT TIME ZONE 'Asia/Taipei')::date = %(today)s + frs.days_before
  AND frs.reminder_time <= %(time)s
  -- 已經離開這個家庭的家屬不再通知。
  AND EXISTS (
      SELECT 1 FROM family_members e JOIN family_members m ON m.family_id=e.family_id
      WHERE e.user_id=p.linked_user_id AND e.member_role='elderly' AND e.is_active=TRUE
        AND m.user_id=family.id AND m.member_role='family' AND m.is_active=TRUE)
ORDER BY ce.starts_at, ce.id
"""


def migrate(cursor):
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext('followup_reminders'))")
    cursor.execute(DDL)


def is_visit(item):
    return item.get("event_type") == "follow_up" or any(word in (item.get("title") or "") for word in VISIT_WORDS)


def setting(cursor, patient_id, family_user_id):
    cursor.execute("SELECT is_enabled,days_before,reminder_time FROM followup_reminder_settings "
                   "WHERE patient_id=%s AND family_user_id=%s", (patient_id, family_user_id))
    row = cursor.fetchone()
    if not row:
        return {"is_enabled": False, "days_before": DAYS_BEFORE, "reminder_time": REMINDER_TIME}
    return {"is_enabled": bool(row[0]), "days_before": row[1], "reminder_time": str(row[2])[:5]}


def save_setting(cursor, patient_id, family_user_id, enabled):
    cursor.execute(
        """
        INSERT INTO followup_reminder_settings (patient_id,family_user_id,is_enabled,days_before,reminder_time,updated_at)
        VALUES (%s,%s,%s,%s,%s,CURRENT_TIMESTAMP)
        ON CONFLICT (patient_id,family_user_id) DO UPDATE SET is_enabled=EXCLUDED.is_enabled,
            days_before=EXCLUDED.days_before, reminder_time=EXCLUDED.reminder_time, updated_at=CURRENT_TIMESTAMP
        """,
        (patient_id, family_user_id, bool(enabled), DAYS_BEFORE, REMINDER_TIME),
    )


def message(title, location, starts_at, days, patient_name):
    when = starts_at.astimezone(TZ).strftime("%Y-%m-%d %H:%M")
    return {"type": "text", "text": "\n".join((
        "【回診提醒】", f"長者：{patient_name[:40]}", f"行程：{(title or '回診')[:60]}", f"時間：{when}",
        f"地點：{(location or '未填寫')[:100]}", f"距離回診還有 {days} 天，請預先準備。"))}


def run(db, send, clock, low=lambda: False):
    """先記下要通知誰，再逐一傳送。傳送失敗下一輪重試，最多三次，LINE 用同一個 key 不會重複送。"""
    stats = dict(accepted=0, failed=0, held=0)
    now = clock().astimezone(TZ)
    today = now.date()
    with db.cursor() as cur:
        with db:
            cur.execute("SELECT to_regclass('followup_reminder_settings') IS NOT NULL "
                        "AND to_regclass('followup_reminder_delivery') IS NOT NULL")
            if not cur.fetchone()[0]:
                return stats
            cur.execute("DELETE FROM followup_reminder_delivery WHERE remind_on < %s", (today - timedelta(days=90),))
            cur.execute(DUE, {"today": today, "time": now.time().replace(tzinfo=None), "words": "|".join(VISIT_WORDS)})
            jobs = {}
            for event_id, title, location, starts_at, days, name, elder, family in cur.fetchall():
                for recipient in filter(None, (elder, family)):
                    jobs.setdefault((event_id, recipient), message(title, location, starts_at, days, name))
            for event_id, recipient in jobs:
                cur.execute("INSERT INTO followup_reminder_delivery (event_id,recipient,remind_on,retry_key) "
                            "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                            (event_id, recipient, today, str(uuid.uuid4())))
        held = None
        for (event_id, recipient), body in jobs.items():
            with db:
                # 同時有兩個排程在跑時，鎖住的那一筆由先拿到的處理。
                cur.execute("SELECT retry_key::text FROM followup_reminder_delivery WHERE event_id=%s AND recipient=%s "
                            "AND remind_on=%s AND accepted_at IS NULL AND attempts<%s FOR UPDATE SKIP LOCKED",
                            (event_id, recipient, today, MAX_ATTEMPTS))
                row = cur.fetchone()
                if not row:
                    continue
                held = low() if held is None else held
                if held:
                    stats["held"] += 1
                    continue
                try:
                    accepted = send(recipient, body, row[0])
                except requests.RequestException:
                    accepted = False
                cur.execute("UPDATE followup_reminder_delivery SET attempts=attempts+1, accepted_at=%s "
                            "WHERE event_id=%s AND recipient=%s AND remind_on=%s",
                            (now if accepted else None, event_id, recipient, today))
                stats["accepted" if accepted else "failed"] += 1
    return stats
