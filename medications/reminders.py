"""Opt-in medication reminders. All timestamps passed by callers are aware."""
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from contextlib import closing

import requests

TZ = timezone(timedelta(hours=8))
COMMANDS = {"服藥時間", "通知對象", "開啟服藥提醒", "關閉服藥提醒", "服藥提醒狀態", "開啟未回報通知", "關閉未回報通知"}
OWNER = """
 FROM patients p JOIN app_users u ON u.id=p.linked_user_id
 JOIN roles r ON r.id=u.role_id
 WHERE p.is_active AND u.is_active AND lower(r.code) IN ('elderly','elder','patient')
 AND u.line_user_id IS NOT NULL AND u.line_user_id <> ''
"""
CONTACTS = """
 SELECT DISTINCT a.id::text,a.line_user_id
 FROM app_users a JOIN roles r ON r.id=a.role_id
 WHERE a.is_active AND a.line_user_id IS NOT NULL AND a.line_user_id <> ''
 AND a.id::text<>%(owner)s AND (
 (lower(r.code)='family' AND EXISTS (
    SELECT 1 FROM family_members e JOIN families f ON f.id=e.family_id AND f.is_active
    JOIN family_members m ON m.family_id=f.id
    WHERE e.is_active AND m.is_active AND e.member_role='elderly' AND m.member_role='family'
    AND e.user_id::text=%(owner)s AND m.user_id=a.id))
 OR (lower(r.code)='caregiver' AND EXISTS (
    SELECT 1 FROM caregiver_patient_assignments c WHERE c.is_active
    AND c.elder_user_id::text=%(owner)s AND c.caregiver_user_id=a.id)))
"""
# Shared by materialization, delivery and private replies. Recheck course and weekday.
PLAN = """
 FROM med_reminder_settings s JOIN patients p ON p.id::text=s.patient
 JOIN app_users u ON u.id=p.linked_user_id AND u.id::text=s.owner_id
 JOIN roles r ON r.id=u.role_id
 JOIN medications m ON m.patient_id=p.id
 JOIN medication_schedules ms ON ms.medication_id=m.id
 CROSS JOIN (VALUES (%(day)s::date), (%(day)s::date-1)) days(d)
 CROSS JOIN LATERAL (SELECT (d+ms.schedule_time) AT TIME ZONE 'Asia/Taipei' AS moment) clock
 {logs}
 WHERE p.is_active AND u.is_active AND lower(r.code) IN ('elderly','elder','patient')
 AND u.line_user_id IS NOT NULL AND u.line_user_id <> ''
 AND m.is_active AND ms.is_active AND extract(isodow FROM d)::int=ANY(ms.weekdays)
 AND (ms.starts_on IS NULL OR d>=ms.starts_on) AND (ms.ends_on IS NULL OR d<=ms.ends_on)
 AND (m.start_date IS NULL OR d>=m.start_date) AND (m.end_date IS NULL OR d<=m.end_date)
 AND moment>=s.enabled_at AND moment<=%(now)s AND s.patient=%(patient)s
"""


def lock(cur, patient):
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("med:"+str(patient),))


def contacts(cur, owner):
    cur.execute(CONTACTS, {"owner": owner})
    return dict(cur.fetchall())


def contact_menu(cur, patient, owner, active, ids, data):
    if not active:
        return "目前沒有可通知的家屬或看護。", []
    cur.execute("""SELECT id::text,coalesce(nullif(display_name,''),'未命名')
                   FROM app_users WHERE id::text=ANY(%s) ORDER BY 2,1""", (list(active),))
    people = cur.fetchall()
    offset = min(max(0, int(data.get("page", ["0"])[0])), (len(people)-1)//9)*9
    visible = people[offset:offset+9]
    keys = {hashlib.sha256(f"{patient}:{owner}:{uid}:{active[uid]}".encode()).hexdigest()[:24]: uid
            for uid, name in visible}
    key = data.get("person", [""])[0]
    if key in keys and data.get("allow") in (["yes"], ["no"]):
        if data["allow"] == ["yes"]:
            ids.add(keys[key])
        else:
            ids.discard(keys[key])
        cur.execute("UPDATE med_reminder_settings SET contacts=%s WHERE patient=%s AND owner_id=%s",
                    (sorted(ids), patient, owner))
    lines = ["未回報滿 60 分鐘後，已授權的人會收到您的姓名和服藥時段。",
             f"目前授權 {len(ids)} 人，請點下方按鈕調整。"]
    buttons = []
    for i, (key, (uid, name)) in enumerate(zip(keys, visible), offset+1):
        enabled = uid in ids
        lines.append(f"{i}. {name[:40]}（{'已授權' if enabled else '未授權'}）")
        label = ("取消授權" if enabled else "授權")+f" {i} {name[:10]}"
        buttons.append((label, f"action=med_contacts&page={offset//9}&person={key}&allow={'no' if enabled else 'yes'}"))
    if offset:
        buttons.append(("上一頁", f"action=med_contacts&page={offset//9-1}"))
    if offset+9 < len(people):
        buttons.append(("下一頁", f"action=med_contacts&page={offset//9+1}"))
    buttons.append(("全部關閉", "action=med_contacts_off"))
    return "\n".join(lines), buttons


def settings(cur, line, command, now, data=None, *, person=None):
    cur.execute("SELECT p.id::text,u.id::text"+OWNER+" AND u.line_user_id=%s", (line,))
    rows = cur.fetchall()
    if len(rows) != 1:
        return "無法確認您的本人資料，請聯絡管理員協助核對。", []
    patient, owner = rows[0]
    if person and (patient, owner) != (str(person["patient_id"]), str(person["user_id"])):
        return "本人資料已變更，請重新查詢。", []
    lock(cur, patient)
    cur.execute("SELECT contacts FROM med_reminder_settings WHERE patient=%s AND owner_id=%s",
                (patient, owner))
    row = cur.fetchone()
    if command == "確認關閉" and not row:
        return "您的服藥提醒已關閉，原有用藥排程保留。", [("服藥時間", "action=med_times")]
    if command == "確認關閉":
        return "關閉後，本人及照護人員都不再收到服藥通知。原有排程與紀錄會保留。", [
            ("確認關閉", "action=med_disable_yes"), ("取消", "action=med_status")]
    if command == "關閉服藥提醒":
        cur.execute("DELETE FROM med_reminder_settings WHERE patient=%s", (patient,))
        return "服藥提醒及未回報通知已關閉。", []
    if command == "開啟服藥提醒":
        if not row:
            cur.execute("""INSERT INTO med_reminder_settings(patient,owner_id,enabled_at)
                VALUES (%s,%s,%s) ON CONFLICT(patient) DO UPDATE SET
                owner_id=excluded.owner_id,enabled_at=excluded.enabled_at,contacts='{}'""",
                        (patient, owner, now))
        return ("已儲存個人提醒偏好（開啟）。排程運作時，滿 30 分鐘未回報會再提醒一次。\n"
                "輸入「服藥提醒狀態」查看通知設定。"), [("通知對象", "action=med_contacts")]
    if not row:
        return "目前未開啟服藥提醒。請先啟用個人提醒，再選擇通知對象。", [("開啟提醒", "action=med_enable")]
    active = contacts(cur, owner)
    ids = set(row[0]).intersection(active)
    if command == "通知對象":
        return contact_menu(cur, patient, owner, active, ids, data or {})
    if command in {"開啟未回報通知", "關閉未回報通知"}:
        ids = set(active) if command.startswith("開啟") else set()
        cur.execute("UPDATE med_reminder_settings SET contacts=%s WHERE patient=%s",
                    (sorted(ids), patient))
    return (f"個人提醒偏好：開啟。未回報通知對象共 {len(ids)} 人。\n"
            "「開啟未回報通知」會授權目前所有已綁定家屬和看護在逾時 60 分鐘後收到姓名與時段。"
            "可輸入「關閉未回報通知」或「關閉服藥提醒」。"), []


def liff_settings(cur, line, now, *, person=None, change=None):
    """LIFF 頁面用的提醒設定：讀取並視 change 更新。

    change：None、{"enabled": True/False}，或 {"contact": key, "allow": True/False}。
    key 與聊天室版相同，由 patient、owner、聯絡人雜湊而成，不把內部 ID 交給前端。
    """
    if person and person.get("simulated"):
        return {"available": False, "message": "目前為模擬長者，請退出模擬後再管理本人通知。"}
    cur.execute("SELECT to_regclass('med_reminder_settings') IS NOT NULL")
    if not cur.fetchone()[0]:
        return {"available": False, "message": "系統提醒設定尚未就緒，請聯絡管理員。"}
    cur.execute("SELECT p.id::text,u.id::text"+OWNER+" AND u.line_user_id=%s", (line,))
    rows = cur.fetchall()
    if len(rows) != 1:
        return {"available": False, "message": "無法確認您的本人資料，請聯絡管理員協助核對。"}
    patient, owner = rows[0]
    if person and (patient, owner) != (str(person["patient_id"]), str(person["user_id"])):
        return {"available": False, "message": "本人資料已變更，請重新開啟頁面。"}
    lock(cur, patient)
    cur.execute("SELECT contacts FROM med_reminder_settings WHERE patient=%s AND owner_id=%s",
                (patient, owner))
    row = cur.fetchone()
    change = change or {}
    if change.get("enabled") is True and not row:
        cur.execute("""INSERT INTO med_reminder_settings(patient,owner_id,enabled_at)
            VALUES (%s,%s,%s) ON CONFLICT(patient) DO UPDATE SET
            owner_id=excluded.owner_id,enabled_at=excluded.enabled_at,contacts='{}'""",
                    (patient, owner, now))
        row = ([],)
    elif change.get("enabled") is False and row:
        cur.execute("DELETE FROM med_reminder_settings WHERE patient=%s", (patient,))
        row = None
    if not row:
        return {"available": True, "enabled": False, "contacts": []}
    active = contacts(cur, owner)
    ids = set(row[0] or []).intersection(active)
    people = []
    if active:
        cur.execute("""SELECT id::text,coalesce(nullif(display_name,''),'未命名')
                       FROM app_users WHERE id::text=ANY(%s) ORDER BY 2,1""", (list(active),))
        people = cur.fetchall()
    keys = {hashlib.sha256(f"{patient}:{owner}:{uid}:{active[uid]}".encode()).hexdigest()[:24]: uid
            for uid, _ in people}
    key = change.get("contact")
    if key in keys and isinstance(change.get("allow"), bool):
        if change["allow"]:
            ids.add(keys[key])
        else:
            ids.discard(keys[key])
        cur.execute("UPDATE med_reminder_settings SET contacts=%s WHERE patient=%s AND owner_id=%s",
                    (sorted(ids), patient, owner))
    names = dict(people)
    return {
        "available": True,
        "enabled": True,
        "contacts": [{"key": k, "name": names[uid][:40], "allowed": uid in ids}
                     for k, uid in keys.items()],
        "worker": worker_status(cur, now),
    }


def params(patient, now):
    return dict(patient=patient, now=now, day=now.astimezone(TZ).date())


def prepare(cur, patient, now):
    lock(cur, patient)
    args = params(patient, now)
    cur.execute("""INSERT INTO medication_logs
        (schedule_id,medication_id,patient_id,scheduled_at,status,created_at,updated_at)
        SELECT ms.id,m.id,p.id,moment,'scheduled',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP"""
        + PLAN.format(logs="") + """ AND NOT EXISTS (SELECT 1 FROM medication_logs l WHERE
        l.patient_id=p.id AND l.schedule_id=ms.id AND l.scheduled_local_date=d)""", args)
    cur.execute("SELECT DISTINCT moment"+PLAN.format(logs="")+" AND moment>%(now)s-interval '90 minutes'", args)
    for (due,) in cur.fetchall():
        cur.execute("""INSERT INTO med_reminder_slots(token,patient,due)
            VALUES (%s,%s,%s) ON CONFLICT(patient,due) DO NOTHING""",
                    (str(uuid.uuid4()), patient, due))


def pending(cur, token, now):
    cur.execute("SELECT patient,due,snoozed_until FROM med_reminder_slots WHERE token=%s", (token,))
    slot = cur.fetchone()
    if not slot:
        return []
    patient, due, snooze = slot
    lock(cur, patient)
    args = dict(params(patient, now), due=due)
    cur.execute("""SELECT l.id::text,m.medication_name,s.owner_id,u.line_user_id,
        coalesce(nullif(p.full_name,''),'長者'),s.contacts,l.scheduled_at"""
        + PLAN.format(logs="""
        JOIN medication_logs l ON l.patient_id=p.id AND l.schedule_id=ms.id
        AND l.medication_id=m.id AND l.scheduled_at=moment AND l.scheduled_local_date=d
        """) + """
        AND moment=%(due)s AND l.status::text='scheduled'
        AND NOT EXISTS (SELECT 1 FROM medication_logs x WHERE x.schedule_id=ms.id
            AND x.patient_id=p.id AND x.scheduled_local_date=d AND x.id<>l.id)
        ORDER BY l.id FOR UPDATE OF l""", args)
    return cur.fetchall()


def action(cur, line, data, now):
    token = str(uuid.UUID(data.get("token", [""])[0]))
    rows = pending(cur, token, now)
    if not rows or rows[0][3] != line or now-rows[0][6] >= timedelta(hours=3):
        return "此時段已處理、已逾時或無法操作，請查看服藥紀錄。", []
    due = rows[0][6]
    op = data.get("op", [""])[0]
    if op == "later":
        if now-due >= timedelta(minutes=45):
            return "此時段已超過稍後提醒期限。", []
        cur.execute("""UPDATE med_reminder_slots SET snoozed_until=%s
            WHERE token=%s AND snoozed_until IS NULL AND NOT EXISTS (
            SELECT 1 FROM med_reminder_delivery WHERE slot=%s AND stage='repeat')""",
                    (now+timedelta(minutes=10), token, token))
        return ("將在約 10 分鐘後提醒，取代原定第二次提醒。" if cur.rowcount
                else "此時段已安排或已送出第二次提醒。"), []
    stamp = due.astimezone(TZ).strftime("%m/%d %H:%M")
    items = [(r[0], r[1]) for r in rows]
    digest = hashlib.sha256(repr(items).encode()).hexdigest()[:24]
    if op == "confirm" and data.get("check", [""])[0] == digest:
        cur.execute("""UPDATE medication_logs SET status='taken',taken_at=%s,
            reported_by=%s,note='長者確認此時段已服用',updated_at=CURRENT_TIMESTAMP
            WHERE id::text=ANY(%s) AND status::text='scheduled'""",
                    (now, rows[0][2], [r[0] for r in rows]))
        return f"已記錄 {stamp} 的 {cur.rowcount} 項服藥回報。", []
    names = "\n".join("・"+(name or "未命名")[:90] for _, name in items[:30])
    if len(items)>30 or any(not name or len(name)>90 for _,name in items):
        return "清單過長或缺少藥名，請另行核對用藥紀錄。", []
    return (f"{stamp} 尚未回報\n{names}\n僅在以上項目均已服用時確認。"
            "若已服用請勿重複服用。"), [
                ("確認以上均已服用", f"action=med_slot&op=confirm&token={token}&check={digest}")]


def timeline(cur, line, now, person=None):
    """Read-only. Works before any reminder migration or opt-in."""
    if person and person.get("simulated"):
        cur.execute("""
            SELECT p.id::text FROM master_role_sessions s
            JOIN app_users u ON u.id=s.user_id JOIN roles r ON r.id=u.role_id
            JOIN patients p ON p.id=s.test_patient_id
            WHERE s.active AND NOT s.disabled AND u.is_active AND p.is_active
              AND p.linked_user_id IS NULL AND r.code='elderly'
              AND u.line_user_id=%s AND u.id::text=%s AND p.id::text=%s
        """, (line, str(person["user_id"]), str(person["patient_id"])))
    elif person:
        cur.execute("SELECT p.id::text"+OWNER+
                    " AND u.line_user_id=%s AND u.id::text=%s AND p.id::text=%s",
                    (line, str(person["user_id"]), str(person["patient_id"])))
    else:
        cur.execute("SELECT p.id::text"+OWNER+" AND u.line_user_id=%s", (line,))
    patients = cur.fetchall()
    if len(patients) != 1:
        return "無法確認您的本人資料，請聯絡管理員協助核對。", []
    today = now.astimezone(TZ).date()
    cur.execute("""
        WITH days AS (SELECT %s::date+i AS d FROM generate_series(0,7) i)
        SELECT d, ms.schedule_time, count(*),
               count(*) FILTER (WHERE last_log.status IN ('taken','late')),
               count(*) FILTER (WHERE last_log.status IS NULL OR last_log.status='scheduled')
        FROM days CROSS JOIN medications m
        JOIN medication_schedules ms ON ms.medication_id=m.id
        LEFT JOIN LATERAL (
            SELECT l.status::text AS status FROM medication_logs l
            WHERE l.patient_id=m.patient_id AND l.schedule_id=ms.id
              AND l.scheduled_at >= (d::timestamp AT TIME ZONE 'Asia/Taipei')
              AND l.scheduled_at < ((d+1)::timestamp AT TIME ZONE 'Asia/Taipei')
            ORDER BY l.updated_at DESC NULLS LAST,l.id DESC LIMIT 1
        ) last_log ON true
        WHERE m.patient_id::text=%s AND m.is_active AND ms.is_active
          AND ms.schedule_time IS NOT NULL AND extract(isodow FROM d)::int=ANY(ms.weekdays)
          AND (ms.starts_on IS NULL OR ms.starts_on<=d) AND (ms.ends_on IS NULL OR ms.ends_on>=d)
          AND (m.start_date IS NULL OR m.start_date<=d) AND (m.end_date IS NULL OR m.end_date>=d)
        GROUP BY d,ms.schedule_time ORDER BY d,ms.schedule_time
    """, (today, patients[0][0]))
    lines = []
    upcoming = None
    for day, at, total, taken, pending in cur.fetchall():
        moment = datetime.combine(day, at, tzinfo=TZ)
        if moment >= now.replace(second=0, microsecond=0) and pending and upcoming is None:
            upcoming = moment.strftime("今天 %H:%M" if day == today else "%m/%d %H:%M")
        if day != today:
            continue
        status = []
        if taken:
            status.append(f"已服 {taken} 項")
        if pending:
            label = "未到時間" if moment > now else "尚未回報"
            status.append(f"{label} {pending} 項")
        if total > taken+pending:
            status.append(f"其他紀錄 {total-taken-pending} 項")
        lines.append(f"{at:%H:%M}　" + "、".join(status))
    heading = f"服藥時間　{today:%m/%d}（台北時間）"
    next_time = ("下一個時段：" + upcoming if upcoming else "今天剩餘時間及未來 7 天沒有待回報的排程。")
    if len(lines)>65:
        lines = lines[:65] + ["時段較多，請分餐次查詢。"]
    return "\n".join([heading, next_time, ""] + (lines or ["今天沒有服藥排程。"]) +
                     ["", "未回報不代表漏服。"]), [
        ("今日全部", "action=elder_today_all"), ("提醒狀態", "action=med_status"),
        ("開啟提醒", "action=med_enable"), ("關閉提醒", "action=med_disable"),
        ("通知對象", "action=med_contacts")]


def worker_status(cur, now):
    cur.execute("SELECT to_regclass('med_reminder_worker') IS NOT NULL")
    if cur.fetchone()[0]:
        cur.execute("SELECT checked_at, failures FROM med_reminder_worker WHERE singleton")
        row = cur.fetchone()
        if row and timedelta(0) <= now-row[0] <= timedelta(minutes=15):
            if row[1]:
                return "排程近期有傳送失敗，請勿只依賴推播。"
            return f"排程最近執行：{row[0].astimezone(TZ):%m/%d %H:%M}。"
    return "尚未確認排程運作，請勿只依賴推播。"


def dispatch(cur, line, command, now, data=None, *, person=None):
    if command == "服藥時間":
        return timeline(cur, line, now, person)
    if person and person.get("simulated"):
        return "目前為模擬長者，可查看測試時段。請退出模擬後再管理本人通知。", [
            ("服藥時間", "action=med_times")]
    cur.execute("SELECT to_regclass('med_reminder_settings') IS NOT NULL")
    if not cur.fetchone()[0]:
        return "系統提醒設定尚未就緒，本次未變更通知。請聯絡管理員，無需重新綁定。", [
            ("服藥時間", "action=med_times")]
    if not command:
        return action(cur, line, data, now)
    text, buttons = settings(cur, line, command, now, data, person=person)
    if command in {"開啟服藥提醒", "服藥提醒狀態", "通知對象", "開啟未回報通知", "關閉未回報通知"}:
        text += "\n" + worker_status(cur, now)
    if not buttons:
        buttons = [("服藥時間", "action=med_times")]
    return text, buttons


def handle(connect, line, command=None, data=None, *, person=None):
    now = datetime.now(TZ)
    with closing(connect()) as db, db, db.cursor() as cur:
        return dispatch(cur, line, command, now, data, person=person)


def liff_settings_with(connect, line, *, person=None, change=None):
    now = datetime.now(TZ)
    with closing(connect()) as db, db, db.cursor() as cur:
        return liff_settings(cur, line, now, person=person, change=change)


def targets(cur, token, now):
    rows = pending(cur, token, now)
    if not rows:
        return []
    _, _, owner, line, name, allowed, due = rows[0]
    age = (now-due).total_seconds()/60
    stamp = due.astimezone(TZ).strftime("%m/%d %H:%M")
    if age >= 90:
        return []
    if age >= 60:
        msg = {"type": "text", "text": f"【服藥尚未回報】{name[:40]} {stamp} 尚未確認，"
               "請協助核對。未回報不代表漏服。"}
        return [("contact", uid, dest, msg) for uid, dest in contacts(cur, owner).items()
                if uid in allowed and dest != line]
    cur.execute("SELECT snoozed_until FROM med_reminder_slots WHERE token=%s", (token,))
    later = cur.fetchone()[0]
    if later and later > now:
        return []
    stage = "repeat" if later or age >= 30 else "first"
    buttons = [("查看並回報", "review")]
    if stage == "first":
        buttons.append(("10 分鐘後提醒", "later"))
    title = "服藥提醒" if stage == "first" else "服藥尚未回報"
    msg = {"type": "text", "text": f"【{title}】{stamp} 有 {len(rows)} 項待確認。"
           "請按處方核對，已服用請勿重複服用。",
           "quickReply": {"items": [
               {"type": "action", "action": {"type": "postback", "label": label,
                "data": f"action=med_slot&op={op}&token={token}"}} for label, op in buttons]}}
    return [(stage, owner, line, msg)]


def push(dest, message, key):
    response = requests.post("https://api.line.me/v2/bot/message/push",
        headers={"Authorization": "Bearer "+os.environ["CHANNEL_ACCESS_TOKEN"],
                 "X-Line-Retry-Key": key},
        json={"to": dest, "messages": [message]}, timeout=(3, 8))
    return response.status_code == 200 or (
        response.status_code == 409 and bool(response.headers.get("x-line-accepted-request-id")))


def run(db, send=push, clock=lambda: datetime.now(TZ)):
    # Persist the retry key BEFORE network I/O. Concurrent workers serialize per patient.
    stats = dict(accepted=0, failed=0)
    with db.cursor() as cur:
        with db:
            cur.execute("DELETE FROM med_reminder_slots WHERE due < %s", (clock()-timedelta(days=30),))
            cur.execute("SELECT patient FROM med_reminder_settings ORDER BY patient")
            patients = cur.fetchall()
        for (patient,) in patients:
            with db:
                prepare(cur, patient, clock())
        with db:
            cur.execute("""SELECT token::text FROM med_reminder_slots
                WHERE due>%s AND due<=%s ORDER BY due""", (clock()-timedelta(minutes=90), clock()))
            slots = cur.fetchall()
        for (token,) in slots:
            with db:
                for stage, uid, _, _ in targets(cur, token, clock()):
                    cur.execute("""INSERT INTO med_reminder_delivery(slot,stage,recipient,retry_key)
                        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                                (token, stage, uid, str(uuid.uuid4())))
                cur.execute("""SELECT stage,recipient FROM med_reminder_delivery
                    WHERE slot=%s AND accepted_at IS NULL AND attempts<3""", (token,))
                jobs = cur.fetchall()
            for stage, uid in jobs:
                with db:
                    current = {(s, u): (dest, msg) for s, u, dest, msg in targets(cur, token, clock())}
                    if (stage, uid) not in current:
                        continue
                    cur.execute("""UPDATE med_reminder_delivery SET attempts=attempts+1
                        WHERE slot=%s AND stage=%s AND recipient=%s AND accepted_at IS NULL
                        AND attempts<3 RETURNING retry_key::text""", (token, stage, uid))
                    job = cur.fetchone()
                    if not job:
                        continue
                    try:
                        accepted = send(*current[stage, uid], job[0])
                    except requests.RequestException:
                        accepted = False
                    if accepted:
                        cur.execute("UPDATE med_reminder_delivery SET accepted_at=%s WHERE retry_key=%s",
                                    (clock(), job[0]))
                    stats["accepted" if accepted else "failed"] += 1
        with db:
            cur.execute("SELECT to_regclass('med_reminder_worker') IS NOT NULL")
            if cur.fetchone()[0]:
                cur.execute("""INSERT INTO med_reminder_worker(singleton,checked_at,failures)
                    VALUES (TRUE,%s,%s) ON CONFLICT(singleton) DO UPDATE SET
                    checked_at=excluded.checked_at, failures=excluded.failures
                    WHERE med_reminder_worker.checked_at<=excluded.checked_at""",
                    (clock(), stats["failed"]))
    return stats


def main():
    if os.getenv("MED_REMINDERS_ENABLED", "").strip().lower() != "true":
        print("Medication reminders disabled")
        return 0
    import psycopg2
    if not os.getenv("CHANNEL_ACCESS_TOKEN"):
        raise RuntimeError("Missing CHANNEL_ACCESS_TOKEN")
    with closing(psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=10)) as db:
        result = run(db)
    print(result)
    return int(bool(result["failed"]))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print("Medication reminder job failed:", type(error).__name__)
        raise SystemExit(1) from None

