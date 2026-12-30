"""藥袋姓名和長者不同時，先請上傳者核對，核對前不顯示也不正式保存藥品內容。

辨識可能讀錯名字，所以不直接拒絕，由上傳者決定：本人、重新拍照、不是本人。
等待期間的辨識結果放在 bag_name_checks，選擇後或逾時就刪除，藥袋紀錄裡不會有藥品內容。
"""
import json
import uuid

from medications.prescription_import import normalized_name, printed_text

ACTION = "bag_name"
EXPIRE_MINUTES = 30

DDL = """
CREATE TABLE IF NOT EXISTS bag_name_checks (
    token UUID PRIMARY KEY,
    scan_id TEXT NOT NULL UNIQUE,
    uploaded_by TEXT NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS bag_name_checks_expiry ON bag_name_checks (expires_at);
"""

# 印尼文、越南文是機器翻譯，尚未經母語者校對。
TEXT = {
    "zh": {
        "ask": "藥袋上的姓名和長者資料不同，還沒有顯示藥品內容。\n\n藥袋上讀到：{bag}\n長者姓名：{patient}\n\n"
               "文字辨識可能會看錯，請看一下手上的藥袋。這是{patient}的藥袋嗎？",
        "unread": "讀不清楚", "yes": "是本人的藥袋", "retake": "重新拍照", "no": "不是本人",
        "working": "已確認是{patient}的藥袋，正在比對藥品資料。",
        "retaken": "這次的內容沒有保存。請重新拍攝藥袋。",
        "rejected": "已停止。這張藥袋不是{patient}的，內容沒有保存。",
        "gone": "這張藥袋已經處理過，或超過 {minutes} 分鐘沒有選擇。需要時請重新拍照。",
        "forbidden": "只有上傳這張藥袋的人可以選擇。",
    },
    "en": {
        "ask": "The name on the bag is different from the patient. The medicines are not shown yet.\n\nRead from the bag: {bag}\n"
               "Patient: {patient}\n\nThe reading may be wrong. Please look at the bag. Is this {patient}'s bag?",
        "unread": "not readable", "yes": "Yes, same person", "retake": "Take again", "no": "No, not the patient",
        "working": "Confirmed as {patient}'s bag. Checking the medicines now.",
        "retaken": "This photo was not saved. Please take a new photo of the bag.",
        "rejected": "Stopped. This is not {patient}'s bag. Nothing was saved.",
        "gone": "This bag was already handled, or no choice was made within {minutes} minutes. Please take a new photo if needed.",
        "forbidden": "Only the person who sent this photo can choose.",
    },
    "id": {
        "ask": "Nama di kantong obat berbeda dengan pasien. Isi obat belum ditampilkan.\n\nTerbaca di kantong: {bag}\n"
               "Pasien: {patient}\n\nPembacaan bisa salah. Silakan lihat kantongnya. Apakah ini kantong obat {patient}?",
        "unread": "tidak terbaca", "yes": "Ya, orang yang sama", "retake": "Foto ulang", "no": "Bukan pasien ini",
        "working": "Sudah dipastikan kantong obat {patient}. Data obat sedang diperiksa.",
        "retaken": "Foto ini tidak disimpan. Silakan foto ulang kantong obat.",
        "rejected": "Dihentikan. Ini bukan kantong obat {patient}. Tidak ada yang disimpan.",
        "gone": "Kantong ini sudah diproses, atau tidak dipilih dalam {minutes} menit. Foto ulang jika perlu.",
        "forbidden": "Hanya pengirim foto ini yang bisa memilih.",
    },
    "vi": {
        "ask": "Tên trên túi thuốc khác với bệnh nhân. Nội dung thuốc chưa được hiển thị.\n\nĐọc được trên túi: {bag}\n"
               "Bệnh nhân: {patient}\n\nMáy có thể đọc sai. Hãy xem lại túi thuốc. Đây có phải túi thuốc của {patient} không?",
        "unread": "không đọc được", "yes": "Đúng người này", "retake": "Chụp lại", "no": "Không phải",
        "working": "Đã xác nhận là túi thuốc của {patient}. Đang kiểm tra dữ liệu thuốc.",
        "retaken": "Ảnh này không được lưu. Hãy chụp lại túi thuốc.",
        "rejected": "Đã dừng. Đây không phải túi thuốc của {patient}. Không lưu gì cả.",
        "gone": "Túi thuốc này đã được xử lý, hoặc quá {minutes} phút chưa chọn. Hãy chụp lại nếu cần.",
        "forbidden": "Chỉ người gửi ảnh này mới được chọn.",
    },
}


def migrate(cursor):
    cursor.execute("SELECT pg_advisory_xact_lock(hashtext('bag_name_checks'))")
    cursor.execute(DDL)


def text(language, key, **values):
    return TEXT.get(language, TEXT["en"])[key].format(minutes=EXPIRE_MINUTES, **values)


def bag_name(result):
    """藥袋上讀到的姓名；讀不到時回傳 None。"""
    facts = result.get("prescription")
    return printed_text(facts.get("patient_name"), 60) if isinstance(facts, dict) else None


def matches(result, patient_name):
    """只有完全相同才算符合。遮字（王○英）、讀不到、不同都要請上傳者核對。"""
    name = normalized_name(bag_name(result))
    return bool(name) and name == normalized_name(patient_name)


def hold(cursor, scan_id, uploaded_by, payload):
    token = str(uuid.uuid4())
    cursor.execute(
        """
        INSERT INTO bag_name_checks (token,scan_id,uploaded_by,payload,expires_at)
        VALUES (%s,%s,%s,%s::jsonb,CURRENT_TIMESTAMP + make_interval(mins => %s))
        ON CONFLICT (scan_id) DO UPDATE SET token=EXCLUDED.token, payload=EXCLUDED.payload,
            uploaded_by=EXCLUDED.uploaded_by, created_at=CURRENT_TIMESTAMP, expires_at=EXCLUDED.expires_at
        """,
        (token, str(scan_id), str(uploaded_by), json.dumps(payload, ensure_ascii=False), EXPIRE_MINUTES),
    )
    return token


def take(cursor, token, app_user_id):
    """取出並刪除暫存，所以只會處理一次。回傳 (狀態, scan_id, payload)。"""
    cursor.execute("SELECT scan_id,uploaded_by,payload,expires_at > CURRENT_TIMESTAMP FROM bag_name_checks "
                   "WHERE token::text=%s FOR UPDATE", (str(token),))
    row = cursor.fetchone()
    if not row or not row[3]:
        return "gone", None, None
    if app_user_id is None or row[1] != str(app_user_id):
        return "forbidden", None, None
    cursor.execute("DELETE FROM bag_name_checks WHERE token::text=%s", (str(token),))
    return "taken", row[0], row[2]


def expired(cursor):
    """刪除逾時沒有選擇的暫存，回傳 [(scan_id, payload)] 讓呼叫端收尾。"""
    cursor.execute("DELETE FROM bag_name_checks WHERE expires_at <= CURRENT_TIMESTAMP RETURNING scan_id,payload")
    return cursor.fetchall()
