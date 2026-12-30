"""照護修改紀錄：誰、什麼時間、改前、改後。只能新增，不能修改或刪除。

服藥登記、行事曆、異常回報、SOS 和權限開關都寫在這裡，給家屬查看。
紀錄認的是 LINE 帳號，不能證明當時是誰拿著手機，所以畫面一律寫「某某的帳號」。
"""
import logging

ROLE_NAMES = {"caregiver": "看護", "family": "家屬", "elderly": "長者", "elder": "長者", "patient": "長者"}
ACTIONS = {
    "elder_report": "長者回報不舒服",
    "dose_given": "登記已服藥",
    "dose_late": "補登已服藥",
    "dose_unset": "改為還沒服藥",
    "dose_refused": "無法給藥",
    "calendar_add": "新增行程",
    "calendar_edit": "修改行程",
    "calendar_move": "修改行程時間",
    "calendar_delete": "刪除行程",
    "calendar_restore": "復原行程",
    "calendar_allow": "開放長者修改行事曆",
    "calendar_lock": "關閉長者修改行事曆",
    "medication_stop": "停用藥物",
    "report": "看護異常回報",
    "sos": "緊急 SOS",
    "stock_fix": "修正剩餘藥量",
    "elder_add": "加入長者",
    "elder_remove": "移除長者",
    "elder_rename": "修改長者姓名",
    "bag_name_confirm": "確認藥袋姓名",
    "invite_send": "送出邀請",
    "invite_cancel": "取消邀請",
    "followup_on": "開啟回診提醒",
    "followup_off": "關閉回診提醒",
    "caregiver_add": "指派看護",
    "caregiver_remove": "解除看護",
    "member_add": "加入家屬",
    "member_remove": "移除家屬",
    "contact_edit": "修改緊急聯絡人",
    "group_bind": "綁定家庭群組",
}
# 只有這些動作會立即私訊家屬，其他只留紀錄（LINE 推播有每月則數上限）。
TELL = {"dose_refused", "medication_stop", "report", "sos"}
# 家屬頁「重要紀錄」分頁：不一定有私訊，但家屬應該看得到。
IMPORTANT = TELL | {"dose_late", "dose_unset", "calendar_move", "calendar_delete",
                    "caregiver_add", "caregiver_remove", "member_add", "member_remove", "contact_edit",
                    "bag_name_confirm", "elder_rename"}

DDL = """
CREATE TABLE IF NOT EXISTS care_change_log (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id TEXT NOT NULL,
    actor_user_id TEXT,
    actor_role VARCHAR(20) NOT NULL,
    actor_name VARCHAR(120) NOT NULL,
    action VARCHAR(30) NOT NULL,
    target_id TEXT,
    item TEXT,
    before_text TEXT,
    after_text TEXT,
    notified BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_care_change_log_patient ON care_change_log (patient_id, id DESC);
CREATE OR REPLACE FUNCTION care_change_log_readonly() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'care_change_log is append-only';
END $$;
DROP TRIGGER IF EXISTS care_change_log_no_change ON care_change_log;
CREATE TRIGGER care_change_log_no_change BEFORE UPDATE OR DELETE ON care_change_log
    FOR EACH ROW EXECUTE FUNCTION care_change_log_readonly();
CREATE TABLE IF NOT EXISTS care_elder_calendar_permissions (
    patient_id TEXT PRIMARY KEY,
    allowed BOOLEAN NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def migrate(cursor):
    # 多個 worker 同時啟動時依序建立，避免互相衝突。
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext('care_change_log'))")
    cursor.execute(DDL)


def account(role, name):
    return f"{ROLE_NAMES.get(role, '系統')} {name} 的帳號".replace("  ", " ")


def add(cursor, patient_id, actor_user_id, action, *, item=None, before=None, after=None, target_id=None, notified=None):
    """和資料修改放在同一個 transaction。寫入失敗時只記錯誤，不擋下服藥登記或 SOS。"""
    if action not in ACTIONS:
        raise ValueError("unknown care action")
    cursor.execute("SAVEPOINT care_log")
    try:
        cursor.execute(
            """
            INSERT INTO care_change_log
                (patient_id,actor_user_id,actor_role,actor_name,action,target_id,item,before_text,after_text,notified)
            SELECT %s, a.id, COALESCE(a.role,'system'), COALESCE(a.name,'未命名'), %s,%s,%s,%s,%s,%s
            FROM (SELECT 1) one LEFT JOIN (
                SELECT u.id::text AS id, lower(r.code) AS role, NULLIF(u.display_name,'') AS name
                FROM app_users u JOIN roles r ON r.id=u.role_id WHERE u.id::text=%s
            ) a ON TRUE
            """,
            (str(patient_id), action, str(target_id) if target_id is not None else None,
             item, before, after, action in TELL if notified is None else notified, str(actor_user_id) if actor_user_id is not None else None),
        )
        cursor.execute("RELEASE SAVEPOINT care_log")
        return True
    except Exception as error:
        cursor.execute("ROLLBACK TO SAVEPOINT care_log")
        logging.getLogger(__name__).error("care change log failed: %s", type(error).__name__)
        return False


def recent(cursor, patient_id, limit=60):
    cursor.execute(
        """
        SELECT id,action,actor_role,actor_name,target_id,item,before_text,after_text,notified,created_at
        FROM care_change_log WHERE patient_id=%s ORDER BY id DESC LIMIT %s
        """,
        (str(patient_id), limit),
    )
    keys = ("id", "action", "actor_role", "actor_name", "target_id", "item", "before", "after", "notified", "at")
    return [dict(zip(keys, row)) for row in cursor.fetchall()]


def refused_slots(cursor, patient_id, day):
    """今天登記過「無法給藥」、之後沒有改成已服藥的時段。target_id 是 日期:時段。"""
    cursor.execute(
        """
        SELECT DISTINCT ON (target_id) target_id, action, after_text FROM care_change_log
        WHERE patient_id=%s AND target_id LIKE %s
          AND action IN ('dose_refused','dose_given','dose_late','dose_unset')
        ORDER BY target_id, id DESC
        """,
        (str(patient_id), f"{day}:%"),
    )
    return {row[0].split(":", 1)[1]: row[2] or "" for row in cursor.fetchall() if row[1] == "dose_refused"}


def last_event_changes(cursor, patient_id):
    """每個行程最後一次是誰改的。"""
    cursor.execute(
        """
        SELECT DISTINCT ON (target_id) target_id, actor_role, actor_name, created_at FROM care_change_log
        WHERE patient_id=%s AND action IN ('calendar_add','calendar_edit','calendar_move','calendar_restore')
        ORDER BY target_id, id DESC
        """,
        (str(patient_id),),
    )
    return {row[0]: {"role": row[1], "name": row[2], "at": row[3]} for row in cursor.fetchall()}


def elder_calendar_allowed(cursor, patient_id):
    """沒有指派看護：長者可以自己改。有看護：預設只能看，家屬打開才能改。"""
    cursor.execute("SELECT allowed FROM care_elder_calendar_permissions WHERE patient_id=%s", (str(patient_id),))
    row = cursor.fetchone()
    if row:
        return bool(row[0])
    cursor.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM patients p
            JOIN caregiver_patient_assignments c ON c.elder_user_id=p.linked_user_id AND c.is_active
            JOIN app_users u ON u.id=c.caregiver_user_id AND u.is_active
            WHERE p.id::text=%s)
        """,
        (str(patient_id),),
    )
    return not cursor.fetchone()[0]


def set_elder_calendar_allowed(cursor, patient_id, allowed, actor_user_id):
    cursor.execute(
        """
        INSERT INTO care_elder_calendar_permissions(patient_id,allowed) VALUES (%s,%s)
        ON CONFLICT(patient_id) DO UPDATE SET allowed=excluded.allowed, updated_at=CURRENT_TIMESTAMP
        """,
        (str(patient_id), bool(allowed)),
    )
    add(cursor, patient_id, actor_user_id, "calendar_allow" if allowed else "calendar_lock")
