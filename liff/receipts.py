"""LIFF 操作完成後，在聊天室留下同格式紀錄，而且不用推播額度。

流程：API 完成操作時存一張「回條」；LIFF 用 liff.sendMessages 以使用者身分送出
觸發文字；webhook 收到後找到對應回條，用 reply token 回覆紀錄（reply 不計入推播額度）。
只有 10 分鐘內、同一位使用者、文字完全相同且未用過的回條才會被取用，
所以使用者自己打同樣的字不會誤觸發。
"""
import json
import uuid

TTL_MINUTES = 10

DDL = """
CREATE TABLE IF NOT EXISTS liff_chat_receipts (
    id UUID PRIMARY KEY,
    line_user_id VARCHAR(64) NOT NULL,
    trigger_text VARCHAR(200) NOT NULL,
    kind VARCHAR(20) NOT NULL,
    body TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    consumed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_liff_chat_receipts_user
    ON liff_chat_receipts (line_user_id, created_at);
"""

KINDS = {"text", "rag", "capture", "photo"}


def migrate(cursor):
    cursor.execute(DDL)


def create(cursor, line_user_id, trigger_text, kind, body, payload=None):
    if kind not in KINDS:
        raise ValueError("unknown receipt kind")
    trigger_text = trigger_text[:200]
    receipt_id = str(uuid.uuid4())
    cursor.execute(
        "DELETE FROM liff_chat_receipts WHERE line_user_id=%s "
        "AND created_at < CURRENT_TIMESTAMP - INTERVAL '1 day'",
        (line_user_id,),
    )
    cursor.execute(
        """
        INSERT INTO liff_chat_receipts (id,line_user_id,trigger_text,kind,body,payload)
        VALUES (%s,%s,%s,%s,%s,%s::jsonb)
        """,
        (receipt_id, line_user_id, trigger_text, kind, body,
         json.dumps(payload or {}, ensure_ascii=False)),
    )
    return {"id": receipt_id, "text": trigger_text}


def consume(cursor, line_user_id, text):
    """找到並標記一張回條；沒有就回傳 None。"""
    if not text or len(text) > 200:
        return None
    cursor.execute(
        f"""
        UPDATE liff_chat_receipts SET consumed_at=CURRENT_TIMESTAMP
        WHERE id = (
            SELECT id FROM liff_chat_receipts
            WHERE line_user_id=%s AND trigger_text=%s AND consumed_at IS NULL
              AND created_at > CURRENT_TIMESTAMP - INTERVAL '{TTL_MINUTES} minutes'
            ORDER BY created_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        )
        RETURNING kind, body, payload
        """,
        (line_user_id, text),
    )
    row = cursor.fetchone()
    if not row:
        return None
    payload = row[2] if isinstance(row[2], dict) else json.loads(row[2] or "{}")
    return {"kind": row[0], "body": row[1], "payload": payload}


def cancel(cursor, line_user_id, receipt_id):
    """操作被復原時刪掉還沒用過的回條。"""
    try:
        receipt_id = str(uuid.UUID(str(receipt_id)))
    except ValueError:
        return False
    cursor.execute(
        "DELETE FROM liff_chat_receipts WHERE id=%s AND line_user_id=%s AND consumed_at IS NULL",
        (receipt_id, line_user_id),
    )
    return cursor.rowcount > 0
