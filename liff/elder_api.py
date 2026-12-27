"""長者端 LIFF：頁面與 JSON API。

商業邏輯沿用 app.py 既有函式（由 svc 注入），這裡只負責驗證身分、整理資料、
建立聊天室回條。所有 API 都以 ID token 驗證後的 LINE user ID 找長者本人資料，
不接受前端指定 patient_id。
"""
import functools
import html
import os
import traceback
from datetime import datetime, timedelta
from pathlib import Path

from flask import jsonify, make_response, request, send_from_directory

from medications.medication_identity import dosage_form

from . import receipts
from .auth import LiffAuthError, verify_id_token

WEB_DIR = Path(__file__).resolve().parent / "web"
PAGES = {"today", "ask", "capture", "mine", "sick", "calendar"}
SLOTS = ["breakfast", "lunch", "dinner", "bedtime"]
SLOT_NAMES = {"breakfast": "早餐", "lunch": "午餐", "dinner": "晚餐", "bedtime": "睡前", "other": "其他時段"}
SYMPTOMS = ["頭暈", "頭痛", "想吐", "睡不好"]
STOP_REASONS = ["服用後不舒服", "醫師指示停用", "暫時沒有服用"]
MAX_BODY = 8192
MAX_PHOTO = 10 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def liff_id():
    return os.getenv("LIFF_ID", "").strip()


def liff_channel_id():
    return os.getenv("LIFF_CHANNEL_ID", "").strip()


def liff_url(page):
    """Rich Menu 用的 LIFF 網址；沒設定 LIFF_ID 時回傳 None。"""
    value = liff_id()
    if not value or page not in PAGES:
        return None
    return f"https://liff.line.me/{value}/{page}"


def _hhmm(value, tz):
    if not value:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(tz)
        return value.strftime("%H:%M")
    return value.strftime("%H:%M")


def _local_iso(value, tz):
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz)
    return value.astimezone(tz).strftime("%Y-%m-%dT%H:%M")


def _parse_local(value, tz):
    if not isinstance(value, str) or len(value) > 25:
        raise ApiError("日期時間格式不正確")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ApiError("日期時間格式不正確") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


def _text(value, limit, field):
    if not isinstance(value, str):
        raise ApiError(f"請填寫{field}")
    value = " ".join(value.split())
    if not value:
        raise ApiError(f"請填寫{field}")
    return value[:limit]


def medication_kind(medication, form_text=None):
    """依劑型決定圖示：先看藥袋辨識的劑型欄位，沒有才看藥名、含量與單位。

    判斷不出來時回傳 unknown，不猜。
    """
    candidates = [form_text, " ".join(filter(None, (
        medication.get("medication_name"), medication.get("dosage"), medication.get("quantity_unit"))))]
    for text in candidates:
        if not text:
            continue
        forms, _ = dosage_form(text)
        for kind, names in (
            ("capsule", {"capsule"}),
            ("liquid", {"liquid"}),
            ("injection", {"injection"}),
            ("topical", {"cream", "ointment"}),
            ("tablet", {"tablet", "film_tablet", "sugar_tablet"}),
        ):
            if forms & names:
                return kind
        if text is candidates[-1] and str(medication.get("quantity_unit") or "").strip().lower() in {"ml", "毫升", "c.c.", "cc"}:
            return "liquid"
    return "unknown"


def today_payload(svc, patient):
    tz = svc.tz
    medications = svc.today_meds(patient["patient_id"])
    reporters = svc.reporters(patient["patient_id"]) if medications else {}
    groups = {}
    for item in medications:
        groups.setdefault(item["meal_slot"] or "other", []).append(item)
    slots = []
    for slot in SLOTS + (["other"] if groups.get("other") else []):
        items = groups.get(slot, [])
        times = sorted(item["schedule_time"] for item in items if item.get("schedule_time"))
        rows = [{
            "name": item["medication_name"],
            "dose": item.get("dose_amount") or item.get("dosage") or "未標示",
            "relation": item.get("meal_relation") or "",
            "instructions": item.get("instructions") or "",
            "status": item.get("status") or "scheduled",
            "taken_at": _hhmm(item.get("taken_at"), tz) if item.get("status") == "taken" else None,
            # 由看護的帳號登記時，讓長者知道不用再吃一次。
            "by_caregiver": item.get("status") == "taken"
            and reporters.get(str(item["schedule_id"]), ("",))[0] == "caregiver",
            "by_family": item.get("status") == "taken"
            and reporters.get(str(item["schedule_id"]), ("",))[0] == "family",
        } for item in items]
        slots.append({
            "slot": slot,
            "name": SLOT_NAMES[slot],
            "time": times[0].strftime("%H:%M") if times else None,
            "items": rows,
            "taken": bool(rows) and all(row["status"] == "taken" for row in rows),
            # 長者只能改回自己登記的；看護或家屬登記的由他們改。
            "can_unset": bool(rows) and all(row["status"] == "taken" for row in rows) and all(
                reporters.get(str(item["schedule_id"]), ("elderly",))[0] in {"elderly", "elder", "patient"}
                for item in items),
        })
    return {
        "patient_name": patient["patient_name"],
        "date": svc.now().strftime("%Y-%m-%d"),
        "slots": slots,
    }


def medications_payload(svc, patient):
    today = svc.now().date()
    medications = svc.all_meds(patient["patient_id"])
    identities = svc.med_names(medications) if medications else {}
    forms = svc.dosage_forms(patient["patient_id"]) if medications else {}
    current, stopped = [], []
    for medication in medications:
        inventory = svc.inventory(medication, today)
        start = medication.get("start_date") or medication.get("dispense_date")
        unit = medication.get("quantity_unit") or "份"
        remaining = inventory.get("recorded_remaining")
        total = inventory["total_quantity"] if inventory.get("total_known") else None
        row = {
            "id": str(medication["id"]),
            "name": svc.med_display(medication, identities),
            "kind": medication_kind(medication, forms.get(str(medication["id"]))),
            "generic": medication.get("generic_name") or "",
            "dosage": medication.get("dosage") or "",
            "instructions": medication.get("instructions") or "",
            "dispense_date": str(inventory["dispense_date"]) if inventory.get("dispense_date") else None,
            "unit": unit,
            "total": svc.fmt_qty(total) if total is not None else None,
            "remaining": svc.fmt_qty(remaining) if remaining is not None else None,
            "percent": (
                max(0, min(100, round(float(remaining) / float(total) * 100)))
                if remaining is not None and total else None
            ),
            "expected_end": str(inventory["expected_end_date"]) if inventory.get("expected_end_date") else None,
            "days_left": (inventory["expected_end_date"] - today).days if inventory.get("expected_end_date") else None,
            "basis": inventory.get("basis") or "",
        }
        if svc.is_current(medication, today):
            current.append(row)
        elif medication.get("is_active") and start and start > today:
            current.append({**row, "upcoming": True})
        else:
            stopped.append(row)
    return {"patient_name": patient["patient_name"], "current": current, "stopped": stopped}


def calendar_payload(svc, patient):
    tz = svc.tz
    today = svc.now().date()
    events = []
    for item in svc.list_events(patient["patient_id"]):
        starts_at = item["starts_at"]
        if starts_at.tzinfo is None:
            starts_at = starts_at.replace(tzinfo=tz)
        local = starts_at.astimezone(tz)
        events.append({
            "id": str(item["id"]),
            "title": item.get("title") or "未命名行程",
            "location": item.get("location") or "",
            "starts_at": local.strftime("%Y-%m-%dT%H:%M"),
            "follow_up": item.get("event_type") == "follow_up",
            "days_left": (local.date() - today).days,
        })
    return {"patient_name": patient["patient_name"], "events": events,
            "locked": svc.calendar_locked(patient["patient_id"]), "min": svc.now().strftime("%Y-%m-%dT%H:%M")}


def register_liff(app, svc):
    """svc 提供 app.py 既有的資料函式，見 app.py 的 LIFF_SERVICES。"""

    def receipt(line_user_id, trigger, kind, body, payload=None):
        connection = svc.db()
        try:
            with connection:
                with connection.cursor() as cursor:
                    return receipts.create(cursor, line_user_id, trigger, kind, body, payload)
        finally:
            connection.close()

    def cancel_receipt(line_user_id, receipt_id):
        if not receipt_id:
            return
        connection = svc.db()
        try:
            with connection:
                with connection.cursor() as cursor:
                    receipts.cancel(cursor, line_user_id, receipt_id)
        finally:
            connection.close()

    def api(view, limit=MAX_BODY):
        @functools.wraps(view)
        def wrapper(*args, **kwargs):
            try:
                if request.content_length and request.content_length > limit:
                    raise ApiError("資料太大", 413)
                header = request.headers.get("Authorization", "")
                token = header[7:].strip() if header.startswith("Bearer ") else ""
                try:
                    line_user_id = verify_id_token(token, liff_channel_id())
                except LiffAuthError as error:
                    raise ApiError(str(error), 401) from error
                try:
                    patient = svc.get_patient(line_user_id)
                except RuntimeError as error:
                    raise ApiError(str(error), 403) from error
                body = request.get_json(silent=True) if request.method in {"POST", "PATCH"} else None
                if body is not None and not isinstance(body, dict):
                    raise ApiError("資料格式不正確")
                result = view(line_user_id, patient, body or {}, *args, **kwargs)
                response = jsonify(result)
            except ApiError as error:
                response = jsonify({"error": error.message})
                response.status_code = error.status
            except Exception:
                app.logger.error("LIFF API failed: %s", traceback.format_exc())
                response = jsonify({"error": "系統暫時無法完成，請稍後再試。"})
                response.status_code = 500
            response.headers["Cache-Control"] = "no-store"
            return response
        return wrapper

    # ---------- 頁面 ----------

    # LIFF 的 Endpoint URL 是 /liff/（結尾有斜線）。LINE 先開
    # /liff/?liff.state=%2Ftoday，liff.init() 再轉到 /liff/today。
    @app.route("/liff", methods=["GET"], strict_slashes=False)
    @app.route("/liff/<page>", methods=["GET"])
    def liff_page(page="today"):
        if page not in PAGES:
            return "Not found", 404
        template = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        page_html = template.replace("__LIFF_ID__", html.escape(liff_id(), quote=True))
        response = make_response(page_html)
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.route("/liff/static/<path:name>", methods=["GET"])
    def liff_static(name):
        allowed = name in {"app.js", "i18n.js", "app.css"} or (
            name.startswith("icons/") and name.count("/") == 1
            and name.endswith(".jpg") and name[6:-4].replace("_", "").isalnum()
        )
        if not allowed:
            return "Not found", 404
        response = send_from_directory(WEB_DIR, name, max_age=300)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    # ---------- 今日用藥／我已服藥 ----------

    @app.route("/liff/api/elder/today", methods=["GET"], endpoint="liff_elder_today")
    @api
    def elder_today(line_user_id, patient, body):
        return today_payload(svc, patient)

    @app.route("/liff/api/elder/today/<slot>/taken", methods=["POST"], endpoint="liff_elder_taken")
    @api
    def elder_taken(line_user_id, patient, body, slot):
        if slot not in SLOTS:
            raise ApiError("服藥時段不正確")
        try:
            result = svc.mark_taken(patient, slot, patient["user_id"])
        except RuntimeError as error:
            raise ApiError(str(error)) from error
        text = svc.taken_text(slot, result)
        ticket = receipt(line_user_id, f"我吃了{SLOT_NAMES[slot]}的藥", "text", text)
        return {
            "receipt": ticket,
            "undo": {
                "schedule_ids": result.get("updated_schedule_ids", []),
                "taken_at": result["taken_at"].isoformat(),
            },
            "today": today_payload(svc, patient),
        }

    @app.route("/liff/api/elder/today/<slot>/undo", methods=["POST"], endpoint="liff_elder_undo")
    @api
    def elder_undo(line_user_id, patient, body, slot):
        if slot not in SLOTS:
            raise ApiError("服藥時段不正確")
        ids = body.get("schedule_ids")
        if not isinstance(ids, list) or len(ids) > 50 or not all(isinstance(i, str) for i in ids):
            raise ApiError("復原資料不正確")
        try:
            taken_at = datetime.fromisoformat(str(body.get("taken_at")))
        except ValueError as error:
            raise ApiError("復原資料不正確") from error
        try:
            svc.undo_taken(patient, ids, taken_at)
        except RuntimeError as error:
            raise ApiError(str(error)) from error
        cancel_receipt(line_user_id, body.get("receipt_id"))
        return {"today": today_payload(svc, patient)}

    @app.route("/liff/api/elder/today/<slot>/unset", methods=["POST"], endpoint="liff_elder_unset")
    @api
    def elder_unset(line_user_id, patient, body, slot):
        """「其實還沒吃」：只能改本人登記的，會留紀錄給家屬看。"""
        if slot not in SLOTS:
            raise ApiError("服藥時段不正確")
        current = next(item for item in today_payload(svc, patient)["slots"] if item["slot"] == slot)
        if not current["can_unset"]:
            raise ApiError("這是看護登記的，請不要再吃一次。有錯請告訴看護或家屬。"
                           if any(item["by_caregiver"] for item in current["items"])
                           else "這是家屬登記的，請不要再吃一次。有錯請告訴家屬。"
                           if any(item["by_family"] for item in current["items"])
                           else "這個時段目前沒有已服藥紀錄")
        try:
            before = svc.unset_taken(patient, slot, patient["user_id"])
        except RuntimeError as error:
            raise ApiError(str(error)) from error
        svc.tell(patient["patient_id"], patient["user_id"], "dose_unset", item=svc.slot_label(slot),
                 before=before, after="還沒服藥")
        return {"today": today_payload(svc, patient)}

    # ---------- 我的藥物 ----------

    def current_medication(patient, medication_id):
        medication = svc.get_med(patient["patient_id"], medication_id)
        if not medication or not svc.is_current(medication, svc.now().date()):
            raise ApiError("找不到使用中的這顆藥", 404)
        return medication

    @app.route("/liff/api/elder/medications", methods=["GET"], endpoint="liff_elder_meds")
    @api
    def elder_medications(line_user_id, patient, body):
        return medications_payload(svc, patient)

    @app.route("/liff/api/elder/medications/<medication_id>/stop", methods=["POST"], endpoint="liff_elder_stop")
    @api
    def elder_stop(line_user_id, patient, body, medication_id):
        reason = body.get("reason")
        if reason not in STOP_REASONS:
            raise ApiError("請選擇停用原因")
        medication = current_medication(patient, medication_id)
        name = medication["medication_name"]
        text = svc.stop_med(patient, medication["id"], name, reason)
        ticket = receipt(line_user_id, f"停用藥物：{name}", "text", text)
        return {"receipt": ticket, "medications": medications_payload(svc, patient)}

    @app.route("/liff/api/elder/medications/<medication_id>/ask", methods=["POST"], endpoint="liff_elder_ask")
    @api
    def elder_ask(line_user_id, patient, body, medication_id):
        medication = current_medication(patient, medication_id)
        payload, prompt = svc.rag_selection(patient, medication)
        identities = svc.med_names([medication])
        name = svc.med_display(medication, identities)
        return {"receipt": receipt(line_user_id, f"我想問這顆藥：{name}", "rag", prompt, payload)}

    @app.route("/liff/api/elder/capture", methods=["POST"], endpoint="liff_elder_capture")
    @api
    def elder_capture(line_user_id, patient, body):
        payload = {"patient_id": str(patient["patient_id"])}
        return {"receipt": receipt(line_user_id, "我要拍藥袋", "capture", "", payload)}

    def photo_api(view):
        return api(view, MAX_PHOTO)

    @app.route("/liff/api/elder/capture/upload", methods=["POST"], endpoint="liff_elder_upload")
    @photo_api
    def elder_upload(line_user_id, patient, body):
        """頁面上選的藥袋照片。存好後由聊天室回條觸發辨識，結果照原本流程送到聊天室。"""
        if patient.get("simulated"):
            raise ApiError("模擬長者不能上傳藥袋照片", 403)
        photo = request.files.get("photo")
        if not photo:
            raise ApiError("請先拍照或選一張照片")
        data = photo.read(MAX_PHOTO + 1)
        if len(data) > MAX_PHOTO:
            raise ApiError("照片太大，請重新拍攝", 413)
        if data.startswith(b"\xff\xd8\xff"):
            suffix = ".jpg"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            suffix = ".png"
        else:
            raise ApiError("只能上傳 JPG 或 PNG 照片")
        path = svc.save_upload(data, suffix)
        payload = {"image_path": path, "patient_id": str(patient["patient_id"])}
        return {"receipt": receipt(line_user_id, "我拍好藥袋了", "photo", "", payload)}

    @app.route("/liff/api/elder/reminders", methods=["GET", "POST"], endpoint="liff_elder_reminders")
    @api
    def elder_reminders(line_user_id, patient, body):
        change = None
        if request.method == "POST":
            # 只能開關本人提醒；家屬和看護的未回報通知一律送出，長者端不能改。
            if not isinstance(body.get("enabled"), bool):
                raise ApiError("設定資料不正確")
            change = {"enabled": body["enabled"]}
        state = svc.reminders(line_user_id, patient, change)
        result = {"reminders": state}
        if change and "enabled" in change and state.get("available"):
            if change["enabled"]:
                text = "已開啟您本人的服藥提醒。滿 30 分鐘未回報會提醒您。"
                result["receipt"] = receipt(line_user_id, "服藥提醒：開啟", "text", text)
            else:
                text = "已關閉您本人的服藥提醒。未回報滿 30 分鐘，家屬和看護仍會收到通知。"
                result["receipt"] = receipt(line_user_id, "服藥提醒：關閉", "text", text)
        return result

    # ---------- 不舒服回報 ----------

    @app.route("/liff/api/elder/discomfort", methods=["POST"], endpoint="liff_elder_discomfort")
    @api
    def elder_discomfort(line_user_id, patient, body):
        symptoms = body.get("symptoms") or []
        if not isinstance(symptoms, list) or any(item not in SYMPTOMS for item in symptoms):
            raise ApiError("症狀資料不正確")
        symptoms = list(dict.fromkeys(symptoms))
        other = body.get("other")
        other = " ".join(other.split())[:100] if isinstance(other, str) else ""
        if not symptoms and not other:
            raise ApiError("請先選一項，或寫下其他狀況")
        occurred_at = None
        for symptom in symptoms:
            occurred_at = svc.save_discomfort(patient, patient["user_id"], symptom, symptom)
        if other:
            occurred_at = svc.save_discomfort(patient, patient["user_id"], "其他問題", other)
        summary = "、".join(symptoms + ([other] if other else []))
        sent = svc.tell_discomfort(patient, summary, occurred_at)
        text = svc.discomfort_text(summary, occurred_at, sent)
        return {"sent": sent, "receipt": receipt(line_user_id, f"我不舒服：{summary}"[:100], "text", text)}

    # ---------- 行事曆 ----------

    def own_event(patient, event_id):
        item = svc.get_event(patient["patient_id"], event_id)
        if not item:
            raise ApiError("找不到這筆行程", 404)
        return item

    def writable(patient):
        if svc.calendar_locked(patient["patient_id"]):
            raise ApiError("行事曆由看護和家屬安排。需要自己修改時，請家屬開放權限。", 403)

    def not_past(value):
        if value < svc.now() - timedelta(minutes=5):
            raise ApiError("請選擇現在以後的時間")
        return value

    @app.route("/liff/api/elder/calendar", methods=["GET", "POST"], endpoint="liff_elder_calendar")
    @api
    def elder_calendar(line_user_id, patient, body):
        if request.method == "GET":
            return calendar_payload(svc, patient)
        writable(patient)
        title = _text(body.get("title"), 40, "行程名稱")
        location = body.get("location")
        location = " ".join(location.split())[:100] if isinstance(location, str) else ""
        starts_at = not_past(_parse_local(body.get("starts_at"), svc.tz))
        svc.create_event(patient["patient_id"], title, None, location or None, starts_at, patient["user_id"])
        text = f"行程新增完成。\n{title}\n時間：{starts_at.strftime('%Y-%m-%d %H:%M')}"
        return {
            "receipt": receipt(line_user_id, f"新增行程：{title}", "text", text),
            "calendar": calendar_payload(svc, patient),
        }

    @app.route("/liff/api/elder/calendar/<event_id>", methods=["PATCH", "DELETE"], endpoint="liff_elder_event")
    @api
    def elder_event(line_user_id, patient, body, event_id):
        writable(patient)
        item = own_event(patient, event_id)
        title = item.get("title") or "未命名行程"
        if request.method == "DELETE":
            svc.delete_event(item["id"], patient["patient_id"], actor=patient["user_id"])
            ticket = receipt(line_user_id, f"刪除行程：{title}", "text", f"已刪除行程：{title}")
        else:
            changes = []
            if "title" in body:
                new_title = _text(body.get("title"), 40, "行程名稱")
                if new_title != title:
                    changes.append(("title", new_title))
                    title = new_title
            if "location" in body:
                location = body.get("location")
                location = " ".join(location.split())[:100] if isinstance(location, str) else ""
                if location != (item.get("location") or ""):
                    changes.append(("location", location or None))
            starts_at = None
            if "starts_at" in body:
                starts_at = _parse_local(body.get("starts_at"), svc.tz)
                old = item["starts_at"]
                old = (old if old.tzinfo else old.replace(tzinfo=svc.tz)).astimezone(svc.tz)
                if starts_at != old:
                    changes.append(("starts_at", not_past(starts_at)))
            if not changes:
                raise ApiError("沒有要修改的內容")
            for field, value in changes:
                svc.update_event(item["id"], patient["patient_id"], field, value, actor=patient["user_id"])
            when = (starts_at or item["starts_at"]).astimezone(svc.tz) if (starts_at or item["starts_at"]).tzinfo else (starts_at or item["starts_at"])
            text = f"行程修改完成。\n{title}\n時間：{when.strftime('%Y-%m-%d %H:%M')}"
            ticket = receipt(line_user_id, f"修改行程：{title}", "text", text)
        return {"receipt": ticket, "calendar": calendar_payload(svc, patient)}

    @app.route("/liff/api/elder/visit-report", methods=["POST"], endpoint="liff_elder_visit")
    @api
    def elder_visit_report(line_user_id, patient, body):
        url = svc.timeline_url(line_user_id, patient)
        if not url:
            raise ApiError("尚未設定 PUBLIC_BASE_URL，無法產生看診資料連結。", 503)
        return {"url": url, "hours": svc.timeline_hours}
