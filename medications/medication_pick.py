"""User choice among identity candidates stored with a medication-bag scan.

Only the uploader may choose, only once, and only a drug_id that the matcher stored
for that scan; a postback cannot introduce any other product.
"""
import json

from medications.medication_rag import candidate_label

ACTION = "med_pick"
NONE = "none"
MAX_ITEMS = 12  # LINE allows 13 quick-reply items; one is "都不是".


def choices(scan_id, identity):
    """(label, postback data, display text) for each stored candidate, then 都不是."""
    items = []
    for index, candidate in enumerate(identity.get("candidates", [])[:MAX_ITEMS], 1):
        name = candidate_label(candidate)
        items.append((f"{index}. {name}"[:20],
                      f"action={ACTION}&scan={int(scan_id)}&drug={int(candidate['drug_id'])}", name))
    if items:
        items.append(("都不是", f"action={ACTION}&scan={int(scan_id)}&drug={NONE}", "都不是"))
    return items


def parse(params):
    try:
        scan_id = int(params.get("scan", [""])[0])
    except ValueError:
        return None, None
    drug = params.get("drug", [""])[0]
    if drug == NONE:
        return scan_id, NONE
    try:
        return scan_id, int(drug)
    except ValueError:
        return None, None


def _update(cursor, scan_id, parsed):
    cursor.execute("UPDATE ai_medication_scans SET parsed_result=%s::jsonb WHERE id=%s",
                   (json.dumps(parsed, ensure_ascii=False), scan_id))


def claim(connection_factory, scan_id, app_user_id, choice):
    """Lock the scan and validate the choice.

    Returns (status, parsed_result): status is one of
    missing, forbidden, already, invalid, refused, claimed.
    """
    connection = connection_factory()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT parsed_result, uploaded_by FROM ai_medication_scans "
                       "WHERE id=%s FOR UPDATE", (scan_id,))
        row = cursor.fetchone()
        if not row or not isinstance(row[0], dict):
            connection.rollback()
            return "missing", None
        parsed, uploader = row
        if app_user_id is None or uploader != app_user_id:
            connection.rollback()
            return "forbidden", None
        rag = parsed.get("rag") or {}
        identity = rag.get("identity_match") or {}
        if rag.get("status") != "ambiguous":
            connection.rollback()
            return "already", None
        if choice == NONE:
            rag["status"] = "refused_by_user"
            identity["outcome"] = "refuse_by_user"
            _update(cursor, scan_id, parsed)
            connection.commit()
            return "refused", parsed
        if choice not in identity.get("candidate_ids", []):
            connection.rollback()
            return "invalid", None
        rag["status"] = "pick_in_progress"
        rag["picked_drug_id"] = choice
        _update(cursor, scan_id, parsed)
        connection.commit()
        return "claimed", parsed
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def release(connection_factory, scan_id):
    """Let the user choose again after a failed supplement."""
    connection = connection_factory()
    try:
        cursor = connection.cursor()
        cursor.execute("""
            UPDATE ai_medication_scans
            SET parsed_result = jsonb_set(parsed_result, '{rag,status}', '"ambiguous"')
            WHERE id=%s AND parsed_result #>> '{rag,status}' = 'pick_in_progress'
        """, (scan_id,))
        connection.commit()
    finally:
        connection.close()


def save(connection_factory, scan_id, result):
    connection = connection_factory()
    try:
        cursor = connection.cursor()
        cursor.execute("UPDATE ai_medication_scans SET parsed_result=%s::jsonb, original_text=%s "
                       "WHERE id=%s",
                       (json.dumps(result, ensure_ascii=False), result["display_text"], scan_id))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


REPLIES = {
    "missing": "找不到這筆藥袋紀錄，請重新上傳照片。",
    "forbidden": "只有上傳這張藥袋的人可以選擇藥品。",
    "already": "這張藥袋已經選過或已確認藥品，不需要再選。",
    "invalid": "這個選項已失效，請重新上傳藥袋照片。",
    "refused": "已記錄：選項中沒有藥袋上的藥品。請攜帶藥袋詢問藥師，未補充仿單資料。",
}
