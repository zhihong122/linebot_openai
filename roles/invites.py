"""還沒有身份的使用者，以及家庭邀請。

關注 Bot 時只記住 LINE 帳號，不選身份，也不會看到任何資料。身份由家庭管理員在邀請時
指定，對方按同意才生效。還沒有身份的人放在 line_visitors，不寫進 app_users，
所以既有查詢都查不到他們，也不用改 app_users 的欄位限制。
"""
import uuid

EXPIRE_DAYS = 7
ROLES = {"elderly": "長者", "caregiver": "看護", "family": "家屬"}

DDL = """
CREATE TABLE IF NOT EXISTS line_visitors (
    line_user_id VARCHAR(64) PRIMARY KEY,
    display_name TEXT,
    picture_url TEXT,
    language VARCHAR(20),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS family_invites (
    id UUID PRIMARY KEY,
    family_id TEXT NOT NULL,
    invited_by TEXT NOT NULL,
    line_user_id VARCHAR(64) NOT NULL,
    display_name TEXT NOT NULL,
    member_role VARCHAR(20) NOT NULL,
    elder_name TEXT,
    elder_user_id TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    answered_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS family_invites_one_pending
    ON family_invites (family_id, line_user_id) WHERE status = 'pending';
"""

COLUMNS = ("id", "family_id", "invited_by", "line_user_id", "display_name", "member_role",
           "elder_name", "elder_user_id", "status")
_SELECT = "SELECT id::text," + ",".join(COLUMNS[1:]) + " FROM family_invites"
_LIVE = f"status='pending' AND created_at > CURRENT_TIMESTAMP - INTERVAL '{EXPIRE_DAYS} days'"


def migrate(cursor):
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext('family_invites'))")
    cursor.execute(DDL)


def save_visitor(cursor, line_user_id, profile):
    cursor.execute(
        """
        INSERT INTO line_visitors (line_user_id,display_name,picture_url,language) VALUES (%s,%s,%s,%s)
        ON CONFLICT (line_user_id) DO UPDATE SET display_name=EXCLUDED.display_name,
            picture_url=EXCLUDED.picture_url, language=EXCLUDED.language, updated_at=CURRENT_TIMESTAMP
        """,
        (line_user_id, profile.get("display_name"), profile.get("picture_url"), profile.get("language")),
    )


def visitor(cursor, line_user_id):
    cursor.execute("SELECT line_user_id,display_name,picture_url,language FROM line_visitors WHERE line_user_id=%s",
                   (line_user_id,))
    row = cursor.fetchone()
    return dict(zip(("line_user_id", "display_name", "picture_url", "language"), row)) if row else None


def drop_visitor(cursor, line_user_id):
    """已經有身份，不再需要暫存資料。"""
    cursor.execute("DELETE FROM line_visitors WHERE line_user_id=%s", (line_user_id,))


def only_empty_families(cursor, user_id):
    """這位家屬是不是只有自己建立的空家庭（可能是按錯「建立家庭」），可以改用被邀請的身份。"""
    cursor.execute(
        """
        SELECT NOT EXISTS (
            SELECT 1 FROM family_members me JOIN family_members other
              ON other.family_id=me.family_id AND other.user_id<>me.user_id AND other.is_active=TRUE
            WHERE me.user_id=%s AND me.is_active=TRUE)
        """,
        (user_id,),
    )
    return cursor.fetchone()[0]


def leave_families(cursor, user_id):
    cursor.execute(
        """
        UPDATE family_members SET is_active=FALSE, removed_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
        WHERE user_id=%s AND is_active=TRUE
        """,
        (user_id,),
    )


def create(cursor, family_id, invited_by, target, member_role, *, elder_name=None, elder_user_id=None):
    """同一個人只留最新的一張邀請。"""
    cursor.execute("UPDATE family_invites SET status='replaced', answered_at=CURRENT_TIMESTAMP "
                   "WHERE family_id=%s AND line_user_id=%s AND status='pending'",
                   (str(family_id), target["line_user_id"]))
    invite_id = str(uuid.uuid4())
    cursor.execute(
        """
        INSERT INTO family_invites (id,family_id,invited_by,line_user_id,display_name,member_role,elder_name,elder_user_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (invite_id, str(family_id), str(invited_by), target["line_user_id"], target["display_name"] or "未命名",
         member_role, elder_name, str(elder_user_id) if elder_user_id else None),
    )
    return invite_id


def pending(cursor, family_id):
    cursor.execute(_SELECT + f" WHERE family_id=%s AND {_LIVE} ORDER BY created_at", (str(family_id),))
    return [dict(zip(COLUMNS, row)) for row in cursor.fetchall()]


def cancel(cursor, family_id, invite_id):
    cursor.execute("UPDATE family_invites SET status='cancelled', answered_at=CURRENT_TIMESTAMP "
                   "WHERE id::text=%s AND family_id=%s AND status='pending'", (str(invite_id), str(family_id)))
    return cursor.rowcount > 0


def answer(cursor, invite_id, line_user_id, accepted):
    """本人回覆邀請。只有被邀請的帳號可以按，而且只能按一次。"""
    cursor.execute(
        f"""
        UPDATE family_invites SET status=%s, answered_at=CURRENT_TIMESTAMP
        WHERE id::text=%s AND line_user_id=%s AND {_LIVE}
        RETURNING id::text,{','.join(COLUMNS[1:])}
        """,
        ("accepted" if accepted else "declined", str(invite_id), line_user_id),
    )
    row = cursor.fetchone()
    return dict(zip(COLUMNS, row)) if row else None


def reopen(cursor, invite_id):
    """加入途中失敗時恢復邀請，讓對方可以再按一次。"""
    cursor.execute("UPDATE family_invites SET status='pending', answered_at=NULL WHERE id::text=%s "
                   "AND status='accepted'", (str(invite_id),))
