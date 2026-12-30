"""看護與家屬 LIFF：頁面 /liff/care/<page> 與 API /liff/api/care/*。

每個 API 都用 ID token 找出本人，再檢查「這個人能不能看這位長者」。
前端會帶 patient_id，但後端只接受本人被指派（看護）或同家庭（家屬）的長者。
"""
import functools
import html
import os
import traceback
import urllib.parse
from datetime import datetime, timedelta

from flask import jsonify, make_response, request, send_from_directory

from medications import care_ask, care_log

from . import receipts
from .auth import LiffAuthError, verify_id_token
from .elder_api import (
    MAX_BODY, MAX_PHOTO, SLOTS, WEB_DIR, ApiError, _parse_local, _text,
    calendar_payload, liff_channel_id, liff_id, medications_payload, today_payload,
)
from .family_api import recent_reports, register_family

PAGES = {"today", "history", "medicines", "photo", "report", "calendar", "patients", "family",
         "summary", "settings", "sos"}
LANGS = ("en", "zh", "id", "vi")
ISSUES = ("refuse_service", "body_discomfort", "vomiting", "missing_medication")
GIVE_BEFORE = timedelta(minutes=60)
GIVE_AFTER = timedelta(minutes=120)


def care_languages():
    """開放給看護的語言。要關掉某個語言時，用環境變數 CARE_LANGS 列出要留的。"""
    wanted = [item.strip().lower() for item in os.getenv("CARE_LANGS", "en,zh,id,vi").split(",")]
    return [item for item in LANGS if item in wanted] or ["en"]


def care_language(code):
    """LINE 或資料庫的語言代碼 → 看護頁面語言；沒開放的語言用英文。"""
    short = str(code or "").lower().replace("_", "-").split("-")[0]
    return short if short in care_languages() else "en"


def care_url(page, patient_id=None):
    value = liff_id()
    if not value or page not in PAGES:
        return None
    query = "?p=" + urllib.parse.quote(str(patient_id), safe="") if patient_id else ""
    return f"https://liff.line.me/{value}/care/{page}{query}"


def slot_state(now, slot, scheduled):
    """now：現在給藥；past：已過時間、沒有紀錄；next：還沒到。

    超過預定時間 2 小時就不再顯示「現在給藥」，避免太接近下一次服藥。
    """
    if slot["taken"]:
        return "given"
    if not scheduled:
        return "next"
    if now < scheduled - GIVE_BEFORE:
        return "next"
    return "now" if now <= scheduled + GIVE_AFTER else "past"


def care_today(svc, patient):
    now = svc.now()
    payload = today_payload(svc, patient)
    reporters = svc.reporters(patient["patient_id"])
    ids, generics = {}, {}
    for item in svc.today_meds(patient["patient_id"]):
        generics[item["medication_name"]] = item.get("generic_name") or ""
        ids.setdefault(item["meal_slot"] or "other", []).append(str(item["schedule_id"]))
    refused = with_cursor(svc, lambda cur: care_log.refused_slots(cur, patient["patient_id"], now.date()), {})
    slots = []
    for slot in payload["slots"]:
        if not slot["items"]:
            continue
        scheduled = None
        if slot["time"]:
            hour, minute = map(int, slot["time"].split(":"))
            scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        state = slot_state(now, slot, scheduled)
        who = next((reporters[i] for i in ids.get(slot["slot"], []) if i in reporters), None)
        times = [item["taken_at"] for item in slot["items"] if item["taken_at"]]
        if state in {"now", "past"} and slot["slot"] in refused:
            state = "refused"
        slots.append({
            "slot": slot["slot"], "time": slot["time"], "state": state,
            "taken_at": min(times) if times else None,
            "by": {"role": who[0], "name": who[1]} if state == "given" and who else None,
            "items": [{**{key: item[key] for key in ("name", "dose", "relation", "instructions")},
                       "generic": generics.get(item["name"], "")} for item in slot["items"]],
        })
    # 兩個時段的時間重疊時，只把最晚的一個當成「現在」。
    current = [slot for slot in slots if slot["state"] == "now"]
    for slot in current[:-1]:
        slot["state"] = "past"
    return {"date": payload["date"], "now": now.strftime("%H:%M"), "slots": slots}


def with_cursor(svc, work, fallback=None):
    """讀取修改紀錄相關資料；資料表還沒建好時回傳 fallback，不讓整頁壞掉。"""
    connection = svc.db()
    try:
        with connection:
            with connection.cursor() as cursor:
                return work(cursor)
    except Exception:
        if fallback is None:
            raise
        return fallback
    finally:
        connection.close()


def care_history(svc, patient, days=7):
    """最近幾天（不含今天）每天每個時段：given、late、none。沒有紀錄不等於漏服。"""
    today = svc.now().date()

    def work(cursor):
        cursor.execute(
            """
            SELECT ml.scheduled_local_date, ms.meal_slot, ms.schedule_time,
                   bool_and(ml.status::text IN ('taken','late')), max(ml.taken_at - ml.scheduled_at)
            FROM medication_logs ml JOIN medication_schedules ms ON ms.id=ml.schedule_id
            WHERE ml.patient_id::text=%s AND ml.scheduled_local_date >= %s AND ml.scheduled_local_date < %s
            GROUP BY 1,2,3 ORDER BY 1 DESC,3
            """,
            (str(patient["patient_id"]), today - timedelta(days=days), today),
        )
        return cursor.fetchall()

    rows = with_cursor(svc, work)
    result = []
    for offset in range(1, days + 1):
        day = today - timedelta(days=offset)
        slots = {}
        for when, slot, at, taken, delay in rows:
            if when != day:
                continue
            name = svc.normalize_slot(slot, at)
            minutes = int(delay.total_seconds() // 60) if taken and delay is not None else 0
            state = "none" if not taken else "late" if minutes > 30 else "given"
            old = slots.get(name)
            if not old or ("given", "late", "none").index(state) > ("given", "late", "none").index(old["state"]):
                slots[name] = {"slot": name, "time": at.strftime("%H:%M") if at else None, "state": state, "minutes": minutes}
        result.append({"date": day.isoformat(), "slots": [slots[name] for name in SLOTS if name in slots]})
    return result


def care_calendar(svc, actor, patient):
    data = calendar_payload(svc, patient)
    changed = with_cursor(svc, lambda cur: care_log.last_event_changes(cur, patient["patient_id"]), {})
    for event in data["events"]:
        last = changed.get(event["id"])
        event["changed"] = {
            "role": last["role"], "name": last["name"],
            "at": last["at"].astimezone(svc.tz).strftime("%m/%d %H:%M"),
        } if last else None
    data["elder_calendar"] = not svc.calendar_locked(patient["patient_id"])
    if actor["role"] == "family":
        data["followup"] = svc.followup(patient["patient_id"], actor["id"])["is_enabled"]
    return data


def care_feed(svc, patient):
    """家屬看的紀錄。刪除而且還沒復原的行程可以復原。"""
    deleted = svc.deleted_events(patient["patient_id"])
    rows = with_cursor(svc, lambda cur: care_log.recent(cur, patient["patient_id"]))
    seen, feed = set(), []
    for row in rows:
        restorable = row["action"] == "calendar_delete" and row["target_id"] in deleted and row["target_id"] not in seen
        if restorable:
            seen.add(row["target_id"])
        feed.append({
            "title": care_log.ACTIONS.get(row["action"], row["action"]),
            "alert": row["action"] in {"report", "elder_report", "sos", "dose_refused"},
            "account": care_log.account(row["actor_role"], row["actor_name"]),
            "item": row["item"], "before": row["before"], "after": row["after"], "notified": row["notified"],
            "important": row["notified"] or row["action"] in care_log.IMPORTANT,
            "at": row["at"].astimezone(svc.tz).strftime("%m/%d %H:%M"),
            "restore": row["target_id"] if restorable else None,
        })
    return feed


def register_care(app, svc):
    def api(*roles, limit=MAX_BODY):
        """驗證本人、角色與長者。view(actor, patient, body) 的 patient 一定是本人有權限的。"""
        def decorate(view):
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
                        user, role, patients = svc.people(line_user_id)
                    except RuntimeError as error:
                        raise ApiError(str(error), 403) from error
                    if role not in roles:
                        raise ApiError("這個身份不能使用這項功能", 403)
                    actor = {"id": user["id"], "name": user.get("display_name") or "未命名",
                             "role": role, "line": line_user_id, "patients": patients}
                    patient = None
                    if kwargs.pop("needs_patient", True):
                        wanted = request.args.get("p", "")
                        patient = next((item for item in patients if str(item["patient_id"]) == wanted), None)
                        if not patient:
                            raise ApiError("您沒有這位長者的權限", 403)
                    body = request.get_json(silent=True) if request.method in {"POST", "PATCH"} else None
                    if body is not None and not isinstance(body, dict):
                        raise ApiError("資料格式不正確")
                    try:
                        response = jsonify(view(actor, patient, body or {}, *args, **kwargs))
                    except RuntimeError as error:
                        raise ApiError(str(error)) from error
                except ApiError as error:
                    response = jsonify({"error": error.message})
                    response.status_code = error.status
                except Exception:
                    app.logger.error("Care LIFF API failed: %s", traceback.format_exc())
                    response = jsonify({"error": "系統暫時無法完成，請稍後再試。"})
                    response.status_code = 500
                response.headers["Cache-Control"] = "no-store"
                return response
            return wrapper
        return decorate

    def route(path, endpoint, view, methods=("GET",), needs_patient=True):
        app.add_url_rule("/liff/api/care/" + path, "care_" + endpoint, view, methods=list(methods),
                         defaults=None if needs_patient else {"needs_patient": False})

    # ---------- 頁面 ----------

    @app.route("/liff/care/<page>", methods=["GET"])
    def care_page(page):
        if page not in PAGES:
            return "Not found", 404
        template = (WEB_DIR / "care.html").read_text(encoding="utf-8")
        response = make_response(template.replace("__LIFF_ID__", html.escape(liff_id(), quote=True)))
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.route("/liff/care-static/<path:name>", methods=["GET"])
    def care_static(name):
        icon = name.startswith("icons/") and name.count("/") == 1 and name.endswith(".jpg") \
            and name[6:-4].replace("_", "").isalnum()
        if name not in {"care.js", "care-text.js", "care.css", "family.js"} and not icon:
            return "Not found", 404
        response = send_from_directory(WEB_DIR / "care", name, max_age=300)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    # ---------- 我是誰、照顧誰 ----------

    @api("caregiver", "family", "elderly")
    def me(actor, _patient, _body):
        selected = None
        if actor["role"] == "caregiver":
            current = svc.selected(actor["line"])
            selected = str(current["patient_id"]) if current else None
        patients = []
        for item in actor["patients"]:
            row = {"id": str(item["patient_id"]), "name": item["patient_name"]}
            if actor["role"] == "caregiver":
                row["slots"] = [{key: slot[key] for key in ("slot", "time", "state")}
                                for slot in care_today(svc, item)["slots"]]
            patients.append(row)
        return {"role": actor["role"], "languages": care_languages() if actor["role"] == "caregiver" else ["zh"],
                "patients": patients, "selected": selected}

    route("me", "me", me, needs_patient=False)

    @api("caregiver")
    def select(actor, patient, _body):
        """記住目前照顧的患者，主選單的 SOS 會用這一位。"""
        svc.select(actor["id"], patient["patient_id"])
        return {"selected": str(patient["patient_id"])}

    route("select", "select", select, ("POST",))

    # ---------- 服藥 ----------

    def slot_name(slot):
        if slot not in SLOTS:
            raise ApiError("服藥時段不正確")
        return slot

    @api("caregiver", "family")
    def today(_actor, patient, _body):
        return care_today(svc, patient)

    route("today", "today", today)

    @api("caregiver", "family")
    def given(actor, patient, _body, slot):
        current = next((item for item in care_today(svc, patient)["slots"] if item["slot"] == slot_name(slot)), None)
        if current and current["state"] == "next":
            raise ApiError("還沒到這個時段的服藥時間")
        result = svc.mark_taken(patient, slot, actor["id"], by_caregiver=True, who=care_log.ROLE_NAMES[actor["role"]])
        if result.get("late"):
            svc.tell(patient["patient_id"], actor["id"], "dose_late", item=svc.slot_label(slot),
                     after=f"已服藥（{result['taken_at'].strftime('%H:%M')} 補登）")
        # updated 是空的，代表長者或別人已經先登記過，沒有重複寫入。
        return {"recorded": bool(result["updated"]), "today": care_today(svc, patient)}

    route("today/<slot>/given", "given", given, ("POST",))

    @api("caregiver", "family")
    def unset(actor, patient, _body, slot):
        before = svc.unset_taken(patient, slot_name(slot), actor["id"])
        svc.tell(patient["patient_id"], actor["id"], "dose_unset", item=svc.slot_label(slot),
                 before=before, after="還沒服藥")
        return {"today": care_today(svc, patient)}

    route("today/<slot>/unset", "unset", unset, ("POST",))

    @api("caregiver", "family")
    def history(_actor, patient, _body):
        days = 30 if request.args.get("days") == "30" else 7
        return {"days": care_history(svc, patient, days)}

    route("history", "history", history)

    @api("caregiver", "family")
    def medicines(_actor, patient, _body):
        return medications_payload(svc, patient)

    route("medicines", "medicines", medicines)

    @api("caregiver")
    def ask(actor, patient, body, medication_id):
        """選好藥後回聊天室問；回條被取用時才開始問答。"""
        medication = svc.get_med(patient["patient_id"], medication_id)
        if not medication or not svc.is_current(medication, svc.now().date()):
            raise ApiError("找不到使用中的這顆藥", 404)
        language = body.get("lang")
        language = language if language in care_languages() else "en"
        payload, _ = svc.rag_selection(patient, medication)
        name = svc.med_display(medication, svc.med_names([medication]))
        generic = medication.get("generic_name") or ""
        drug = name if language == "zh" or not generic or generic == name else f"{generic}（{name}）"
        payload.update(role="caregiver", lang=language, started=svc.now().isoformat())
        prompt = care_ask.text(language, "prompt", drug=drug, patient=patient["patient_name"])
        svc.select(actor["id"], patient["patient_id"])
        return {"receipt": with_cursor(svc, lambda cur: receipts.create(
            cur, actor["line"], care_ask.text(language, "ask", drug=drug), "rag", prompt, payload))}

    route("medicines/<medication_id>/ask", "ask", ask, ("POST",))

    # ---------- 異常回報、無法給藥 ----------

    @api("caregiver")
    def report(actor, patient, body):
        issues = body.get("issues") or []
        if not isinstance(issues, list) or any(item not in ISSUES for item in issues):
            raise ApiError("回報資料不正確")
        issues = [item for item in ISSUES if item in issues]
        text = body.get("text")
        text = " ".join(text.split())[:300] if isinstance(text, str) else ""
        if not issues and not text:
            raise ApiError("請先選一項，或寫下狀況")
        slot = body.get("slot")
        if slot is not None:
            current = next((item for item in care_today(svc, patient)["slots"] if item["slot"] == slot_name(slot)), None)
            if not current or current["state"] == "given":
                raise ApiError("這個時段已經登記服藥")
        result = svc.report(patient, actor["id"], issues or ["other"], text, slot)
        return {"at": result["at"].strftime("%H:%M")}

    route("report", "report", report, ("POST",))

    # ---------- SOS ----------

    @api("caregiver", "family", "elderly")
    def sos(actor, patient, body):
        """GET：可以通知的人。POST：通知全部或其中一位。只能選這位長者的家庭成員與緊急聯絡人。

        119 不經過這裡，按鈕寫在頁面裡，API 失敗時仍然可以撥打。
        """
        people = svc.sos_people(patient, actor["line"])
        if request.method == "GET":
            return {"people": [{key: item.get(key) for key in ("id", "name", "role", "relationship", "phone")}
                               | {"line": bool(item["line"])} for item in people]}
        if patient.get("simulated"):
            raise ApiError("測試身份不發送緊急通知。", 403)
        wanted = body.get("to")
        target = next((item for item in people if item["id"] == wanted), None)
        if wanted != "all" and not target:
            raise ApiError("找不到這位聯絡人，請重新開啟頁面。", 404)
        if target and not target["line"]:
            raise ApiError("這位聯絡人沒有 LINE，請直接撥打電話。")
        sent, failed = svc.send_sos(patient, {"id": actor["id"], "display_name": actor["name"]}, target,
                                    exclude=actor["line"])
        return {"sent": sent, "failed": failed}

    route("sos", "sos", sos, ("GET", "POST"))

    # ---------- 行事曆 ----------

    def not_past(value):
        if value < svc.now() - timedelta(minutes=5):
            raise ApiError("請選擇現在以後的時間")
        return value

    def place(body):
        value = body.get("location")
        return " ".join(value.split())[:100] if isinstance(value, str) else ""

    @api("caregiver", "family")
    def calendar(actor, patient, body):
        if request.method == "POST":
            title = _text(body.get("title"), 40, "行程名稱")
            starts_at = not_past(_parse_local(body.get("starts_at"), svc.tz))
            svc.create_event(patient["patient_id"], title, None, place(body) or None, starts_at, actor["id"])
        return care_calendar(svc, actor, patient)

    route("calendar", "calendar", calendar, ("GET", "POST"))

    @api("caregiver", "family")
    def event(actor, patient, body, event_id):
        item = svc.get_event(patient["patient_id"], event_id)
        if not item:
            raise ApiError("找不到這筆行程", 404)
        if request.method == "DELETE":
            svc.delete_event(item["id"], patient["patient_id"], actor=actor["id"])
            return care_calendar(svc, actor, patient)
        changes = []
        if "title" in body:
            title = _text(body.get("title"), 40, "行程名稱")
            if title != (item.get("title") or ""):
                changes.append(("title", title))
        if "location" in body and place(body) != (item.get("location") or ""):
            changes.append(("location", place(body) or None))
        if "starts_at" in body:
            starts_at = _parse_local(body.get("starts_at"), svc.tz)
            old = item["starts_at"]
            old = (old if old.tzinfo else old.replace(tzinfo=svc.tz)).astimezone(svc.tz)
            if starts_at != old:
                changes.append(("starts_at", not_past(starts_at)))
        for field, value in changes:
            svc.update_event(item["id"], patient["patient_id"], field, value, actor=actor["id"])
        return care_calendar(svc, actor, patient)

    route("calendar/<event_id>", "event", event, ("PATCH", "DELETE"))

    # ---------- 家屬：狀況、修改紀錄、權限 ----------

    @api("family")
    def family(_actor, patient, _body):
        return {
            "today": care_today(svc, patient), "feed": care_feed(svc, patient),
            "reports": recent_reports(svc, patient),
            "elder_calendar": not svc.calendar_locked(patient["patient_id"]),
        }

    route("family", "family", family)

    @api("family")
    def restore(actor, patient, _body, event_id):
        svc.restore_event(event_id, patient["patient_id"], actor["id"])
        return {"feed": care_feed(svc, patient)}

    route("calendar/<event_id>/restore", "restore", restore, ("POST",))

    @api("family")
    def permission(actor, patient, body):
        if not isinstance(body.get("allowed"), bool):
            raise ApiError("設定資料不正確")
        with_cursor(svc, lambda cur: care_log.set_elder_calendar_allowed(
            cur, patient["patient_id"], body["allowed"], actor["id"]))
        return {"elder_calendar": not svc.calendar_locked(patient["patient_id"]), "feed": care_feed(svc, patient)}

    route("elder-calendar", "permission", permission, ("POST",))

    register_family(route, api, svc, with_cursor)

    # ---------- 拍藥袋 ----------

    @api("caregiver", limit=MAX_PHOTO + 65536)
    def photo(actor, patient, _body):
        upload = request.files.get("photo")
        if not upload:
            raise ApiError("請先拍照或選一張照片")
        data = upload.read(MAX_PHOTO + 1)
        if len(data) > MAX_PHOTO:
            raise ApiError("照片太大，請重新拍攝", 413)
        if data.startswith(b"\xff\xd8\xff"):
            suffix = ".jpg"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            suffix = ".png"
        else:
            raise ApiError("只能上傳 JPG 或 PNG 照片")
        path = svc.save_upload(data, suffix)
        payload = {"image_path": path, "patient_id": str(patient["patient_id"]), "role": "caregiver"}
        text = f"Medicine bag photo: {patient['patient_name']}"
        return {"receipt": with_cursor(svc, lambda cur: receipts.create(
            cur, actor["line"], text, "photo", "", payload))}

    route("photo", "photo", photo, ("POST",))
