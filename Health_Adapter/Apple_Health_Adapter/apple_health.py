"""Apple Health 上傳端點。

iPhone 端由 HealthWear App 或 iOS 內建「捷徑」讀取 Apple Health 後 POST 上來，
以 X-Health-API-Key 識別長者。金鑰在資料庫只存 SHA-256 雜湊。

單筆：POST /api/health/apple
    {"metric": "heart_rate", "value": 72, "measured_at": "2026-12-16T08:30:00+08:00",
     "unit": "bpm", "id": "<HealthKit sample UUID，可省略>",
     "device": {"manufacturer": "Apple", "model": "Watch"}}
批次：POST /api/health/apple/batch  {"records": [ ... 最多 500 筆 ... ]}
"""
from flask import jsonify, request

from Health_Adapter import health_store
from Health_Adapter.health_store import HealthDataError

MAX_BATCH = 500
TIME_KEYS = ("measured_at", "measuredAt", "timestamp", "date", "startDate", "start_date",
             "start_time", "endDate", "end_date", "recorded_at", "time")
MAX_BODY_BYTES = 1024 * 1024


class AppleHealthError(Exception):
    """保留舊名稱供外部匯入。"""


def normalize_health_record(patient_id, data, now=None):
    """把上傳的一筆資料轉成 health_store 的紀錄格式。"""
    if not isinstance(data, dict):
        raise HealthDataError("每筆資料必須是 JSON 物件")
    device = dict(data.get("device")) if isinstance(data.get("device"), dict) else {}
    # HealthWear 的統一 JSON 把裝置欄位放在最外層。
    for key, target in (("manufacturer", "manufacturer"), ("model", "model"), ("deviceName", "name"),
                        ("device_name", "name")):
        if data.get(key) and not device.get(target):
            device[target] = data.get(key)
    measured_at = next((data.get(key) for key in TIME_KEYS if data.get(key)), None)
    raw = {key: data.get(key) for key in (
        "metric", "type", "value", "unit", *TIME_KEYS, "id", "deviceName",
        "source_name", "bundle_identifier") if data.get(key) is not None}
    if device:
        raw["device"] = {key: device.get(key) for key in (
            "manufacturer", "model", "name", "hardware_version", "software_version")
            if device.get(key) is not None}
    external_id = data.get("id") or data.get("uuid")
    return health_store.make_record(
        patient_id,
        "apple_healthkit",
        data.get("metric") or data.get("type"),
        data.get("value"),
        measured_at,
        unit=data.get("unit"),
        manufacturer=device.get("manufacturer") or "Apple",
        model=device.get("model"),
        raw=raw,
        external_id=str(external_id)[:200] if external_id else None,
        now=now,
    )


def register_apple_health(app, get_db_connection):

    def error(message, status):
        return jsonify({"success": False, "error": message}), status

    def authenticate(cursor):
        return health_store.patient_for_api_key(
            cursor, request.headers.get("X-Health-API-Key", ""))

    def read_json():
        if request.content_length and request.content_length > MAX_BODY_BYTES:
            return None, error("資料過大，請分批上傳", 413)
        data = request.get_json(silent=True)
        if data is None:
            return None, error("沒有收到 JSON 資料", 400)
        return data, None

    def handle(records_of):
        if not request.headers.get("X-Health-API-Key"):
            app.logger.warning("Apple Health rejected: missing X-Health-API-Key")
            return error("缺少 X-Health-API-Key", 401)
        data, failure = read_json()
        if failure:
            return failure
        connection = get_db_connection()
        try:
            with connection:
                with connection.cursor() as cursor:
                    patient_id = authenticate(cursor)
                    if not patient_id:
                        app.logger.warning("Apple Health rejected: invalid API key")
                        return error("Health API Key 無效", 401)
                    items, failure = records_of(data)
                    if failure:
                        return failure
                    saved, failed = [], []
                    for index, item in enumerate(items):
                        try:
                            record = normalize_health_record(patient_id, item)
                        except HealthDataError as exc:
                            failed.append({"index": index, "error": str(exc)})
                            continue
                        cursor.execute("SAVEPOINT health_item")
                        try:
                            measurement_id = health_store.save_records(cursor, [record])[0]
                        except Exception:
                            cursor.execute("ROLLBACK TO SAVEPOINT health_item")
                            failed.append({"index": index, "error": "儲存失敗"})
                            continue
                        cursor.execute("RELEASE SAVEPOINT health_item")
                        saved.append({"index": index,
                                      "measurement_id": str(measurement_id),
                                      "metric": record["metric"]})
            reasons = {}
            for item in failed:
                reasons[item["error"]] = reasons.get(item["error"], 0) + 1
            app.logger.warning("Apple Health received: saved=%s failed=%s reasons=%s",
                               len(saved), len(failed), reasons)
            return jsonify({"success": True, "received": len(items),
                            "saved": len(saved), "failed": len(failed),
                            "saved_records": saved, "failed_records": failed}), 200
        except Exception:
            app.logger.error("Apple Health 接收資料失敗")
            return error("資料處理失敗", 500)
        finally:
            connection.close()

    def single(data):
        if isinstance(data, list):
            return batch(data)
        if not isinstance(data, dict):
            return None, error("資料必須是 JSON 物件", 400)
        if isinstance(data.get("records"), list):
            return batch(data)
        return [data], None

    def batch(data):
        if isinstance(data, list):
            records = data
        else:
            records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, list):
            return None, error("records 必須為陣列", 400)
        if len(records) > MAX_BATCH:
            return None, error(f"單次最多上傳 {MAX_BATCH} 筆資料", 400)
        return records, None

    @app.route("/api/health/apple", methods=["POST"])
    def receive_apple_health():
        response, status = handle(single)
        body = response.get_json()
        # 單筆格式錯誤時維持 400，讓上傳端知道要修正。
        if status == 200 and body.get("received") == 1 and body.get("failed"):
            return error(body["failed_records"][0]["error"], 400)
        return response, status

    @app.route("/api/health/apple/batch", methods=["POST"])
    def receive_apple_health_batch():
        return handle(batch)

    @app.route("/api/health/apple/status", methods=["GET"])
    def apple_health_status():
        return jsonify({"success": True, "service": "apple_health_adapter",
                        "status": "running"}), 200

    return {"enabled": True, "name": "apple_health"}
