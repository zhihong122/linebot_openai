"""看護用自己語言寫的狀況：家屬看中文，原文另外保存，翻譯有疑問時可以核對。"""
import logging

logger = logging.getLogger(__name__)
UNTRANSLATED = "（外語原文，尚未翻譯）"

DDL = """
CREATE TABLE IF NOT EXISTS report_originals (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id TEXT NOT NULL,
    reported_by TEXT NOT NULL,
    original_text TEXT NOT NULL,
    chinese_text TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS report_originals_patient ON report_originals (patient_id, id DESC);
"""


def migrate(cursor):
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext('report_originals'))")
    cursor.execute(DDL)


def for_family(text):
    """回傳 (給家屬看的文字, 中文譯文或 None, 是否為外語)。翻不了時照給原文並註明，不擋下回報。"""
    try:
        from RAG.rag.translate import needs_chinese, report_to_chinese
        if not needs_chinese(text):
            return text, None, False
        chinese = report_to_chinese(text)
    except Exception as error:
        logger.warning("Report translation unavailable: %s", type(error).__name__)
        return f"{text}{UNTRANSLATED}", None, True
    return (chinese or f"{text}{UNTRANSLATED}"), chinese, True


def keep_original(cursor, patient_id, reported_by, original, chinese):
    """和回報放在同一個 transaction；保存原文失敗時不影響回報。"""
    cursor.execute("SAVEPOINT report_original")
    try:
        cursor.execute(
            "INSERT INTO report_originals (patient_id,reported_by,original_text,chinese_text) VALUES (%s,%s,%s,%s)",
            (str(patient_id), str(reported_by), original, chinese))
        cursor.execute("RELEASE SAVEPOINT report_original")
    except Exception as error:
        cursor.execute("ROLLBACK TO SAVEPOINT report_original")
        logger.error("Report original not saved: %s", type(error).__name__)
