"""家屬 LIFF「家庭與設定」用到的資料庫查詢。呼叫端負責權限檢查和 transaction。"""


def family_of(cursor, user_id, elder_user_id):
    """本人和這位長者共同的家庭。本人可能加入別人建立的家庭，所以不能只看自己建立的那個。"""
    cursor.execute(
        """
        SELECT f.id, COALESCE(me.is_admin,FALSE) FROM families f
        JOIN family_members me ON me.family_id=f.id AND me.member_role='family' AND me.is_active=TRUE
        JOIN family_members e ON e.family_id=f.id AND e.member_role='elderly' AND e.is_active=TRUE
        WHERE f.is_active=TRUE AND me.user_id=%s AND e.user_id=%s
        ORDER BY 2 DESC, me.created_at LIMIT 1
        """,
        (user_id, elder_user_id),
    )
    row = cursor.fetchone()
    return {"id": row[0], "admin": bool(row[1])} if row else None


def assigned_caregivers(cursor, elder_user_id):
    cursor.execute(
        """
        SELECT DISTINCT u.id::text, COALESCE(NULLIF(u.display_name,''),'未命名')
        FROM caregiver_patient_assignments c JOIN app_users u ON u.id=c.caregiver_user_id AND u.is_active=TRUE
        WHERE c.elder_user_id=%s AND c.is_active=TRUE ORDER BY 2
        """,
        (elder_user_id,),
    )
    return [{"id": row[0], "name": row[1]} for row in cursor.fetchall()]


def unassign_caregiver(cursor, caregiver_user_id, elder_user_id):
    cursor.execute(
        """
        UPDATE caregiver_patient_assignments SET is_active=FALSE, ended_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
        WHERE caregiver_user_id=%s AND elder_user_id=%s AND is_active=TRUE
        """,
        (caregiver_user_id, elder_user_id),
    )


def remove_family_member(cursor, family_id, user_id):
    cursor.execute(
        """
        UPDATE family_members SET is_active=FALSE, removed_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
        WHERE family_id=%s AND user_id=%s AND member_role='family' AND is_active=TRUE
        """,
        (family_id, user_id),
    )


def emergency_contacts(cursor, patient_id):
    """只列家屬自己填的聯絡人，不含沒有填時的備援名單。"""
    cursor.execute(
        """
        SELECT priority_order, contact_name, relationship, phone_number, line_user_id FROM emergency_contacts
        WHERE patient_id=%s AND is_active=TRUE AND priority_order IN (1,2) ORDER BY priority_order
        """,
        (patient_id,),
    )
    return [{"priority": r[0], "name": r[1], "relationship": r[2] or "", "phone": r[3] or "", "line": r[4]}
            for r in cursor.fetchall()]


def has_group(cursor, family_id):
    cursor.execute("SELECT EXISTS(SELECT 1 FROM family_line_groups WHERE family_id=%s AND is_active=TRUE)", (family_id,))
    return cursor.fetchone()[0]


def elder_names(cursor, elder_user_ids):
    """長者姓名（藥袋比對用）和是否需要家屬確認。

    以前的姓名是用 LINE 暱稱建立的，沒有人改過或確認過時，提醒家屬填藥袋上的姓名。
    """
    cursor.execute(
        """
        SELECT p.linked_user_id::text, COALESCE(NULLIF(p.full_name,''),NULLIF(u.display_name,''),'長者'),
               p.full_name IS NOT DISTINCT FROM u.display_name AND NOT EXISTS (
                   SELECT 1 FROM care_change_log c WHERE c.patient_id=p.id::text AND c.action='elder_rename')
        FROM patients p JOIN app_users u ON u.id=p.linked_user_id
        WHERE p.is_active=TRUE AND p.linked_user_id::text=ANY(%s)
        """,
        ([str(item) for item in elder_user_ids],),
    )
    return {row[0]: {"name": row[1], "check": bool(row[2])} for row in cursor.fetchall()}
