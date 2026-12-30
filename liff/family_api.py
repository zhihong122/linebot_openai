"""家屬 LIFF 專用 API：更正服藥紀錄、藥量與藥袋、看診摘要、家庭與設定。

權限檢查沿用 care_api 的 api()：每個請求都用 ID token 找出本人，再確認長者在他的家庭裡。
"""
from datetime import timedelta

from flask import request

from medications import care_log

from .elder_api import ApiError

ELDER_ROLES = {"elderly", "elder", "patient"}
DAYS = (7, 30)
ROLE_NAMES = {"elderly": "長者", "caregiver": "看護", "family": "家屬"}


def _line(value, limit, label):
    text = " ".join(value.split())[:limit] if isinstance(value, str) else ""
    if not text:
        raise ApiError(f"請填寫{label}")
    return text


def bag_names(parsed):
    """藥袋辨識結果裡的藥名；格式不對時回傳空的，不讓整頁壞掉。"""
    facts = parsed.get("prescription") if isinstance(parsed, dict) else None
    items = facts.get("medications") if isinstance(facts, dict) else None
    if not isinstance(items, list):
        return []
    return [" ".join(filter(None, (item.get("name"), item.get("strength"))))
            for item in items if isinstance(item, dict) and isinstance(item.get("name"), str)][:20]


def name_state(parsed):
    """藥袋姓名核對的結果，給家屬看是誰確認的；相符或舊紀錄回傳 None。"""
    check = parsed.get("name_check") if isinstance(parsed, dict) else None
    if not isinstance(check, dict) or check.get("status") in {None, "matched"}:
        return None
    if check["status"] != "confirmed":
        return {"status": check["status"]}
    return {"status": "confirmed", "printed": check.get("printed") or "",
            "by": care_log.account(check.get("by_role"), check.get("by") or "未命名")}


def register_family(route, api, svc, with_cursor):
    def days():
        value = request.args.get("days", "7")
        if value not in {"7", "30"}:
            raise ApiError("天數不正確")
        return int(value)

    def log(actor, patient_id, action, **values):
        with_cursor(svc, lambda cur: care_log.add(cur, patient_id, actor["id"], action, **values))

    # ---------- 藥量、藥袋 ----------

    @api("family")
    def quantity(actor, patient, body, medication_id):
        medication = svc.get_med(patient["patient_id"], medication_id)
        if not medication or not svc.is_current(medication, svc.now().date()):
            raise ApiError("找不到使用中的這顆藥", 404)
        actual = svc.parse_qty(str(body.get("quantity", "")).strip())
        if actual > 9999:
            raise ApiError("數量太大，請重新輸入")
        before = svc.inventory(medication)["remaining"]
        svc.fix_quantity(medication["id"], patient["patient_id"], actor["id"], before, actual)
        unit = medication["quantity_unit"]
        log(actor, patient["patient_id"], "stock_fix", item=svc.med_display(medication, svc.med_names([medication])),
            before=f"{svc.fmt_qty(before)} {unit}", after=f"{svc.fmt_qty(actual)} {unit}")
        return svc.medicines(patient)

    route("medicines/<medication_id>/quantity", "quantity", quantity, ("POST",))

    @api("family")
    def bags(_actor, patient, _body):
        """只列時間、藥名、上傳者。照片和原文可能有病歷資料，不送到前端。"""
        return {"bags": [{
            "at": row["created_at"].astimezone(svc.tz).strftime("%Y/%m/%d %H:%M"),
            "state": "done" if row["status"] == "completed" else "failed" if row["status"] == "failed" else "waiting",
            "name_check": name_state(row["parsed_result"]),
            "names": bag_names(row["parsed_result"]), "by": f"{row['uploader_role']} {row['uploader_name']}",
        } for row in svc.bags(patient["patient_id"], 30)]}

    route("bags", "bags", bags)

    # ---------- 看診摘要 ----------

    @api("family")
    def summary(_actor, patient, _body):
        return svc.summary(patient, days())

    route("summary", "summary", summary)

    @api("family")
    def summary_link(actor, patient, _body):
        """24 小時的看診連結，和同一份報告的 PDF。"""
        url = svc.timeline_url(actor["line"], patient, days=days(), pdf=True)
        if not url:
            raise ApiError("伺服器尚未設定公開網址，暫時無法產生。")
        return {"url": url, "pdf": f"{url}/report.pdf", "hours": svc.timeline_hours}

    route("summary/link", "summary_link", summary_link, ("POST",))

    # ---------- 家庭與設定 ----------

    def context(actor):
        """目前選的長者和他的家庭。還沒有長者時，用本人的家庭。"""
        wanted = request.args.get("p", "")
        patient = next((p for p in actor["patients"] if str(p["patient_id"]) == wanted), None)
        if wanted and not patient:
            raise ApiError("您沒有這位長者的權限", 403)
        family = svc.family_for(actor["line"], actor["id"], patient)
        return patient, family

    def need(patient):
        if not patient:
            raise ApiError("請先新增長者")
        return patient

    def payload(actor, patient, family):
        everyone = {role: svc.members(family["id"], role) for role in ("elderly", "caregiver", "family")}
        patients = {str(p["user_id"]): str(p["patient_id"]) for p in actor["patients"]}
        assigned = svc.assigned(patient["user_id"]) if patient else []
        ids = {row["id"] for row in assigned}
        names = svc.names([m["id"] for m in everyone["elderly"]])
        return {
            "elders": [{"id": str(m["id"]), "patient": patients.get(str(m["id"])),
                        **names.get(str(m["id"]), {"name": m["display_name"], "check": False})}
                       for m in everyone["elderly"]],
            "invites": [{"id": row["id"], "name": row["display_name"], "role": ROLE_NAMES[row["member_role"]]}
                        for row in svc.invites(family["id"])],
            "caregivers": [{**row, "assigned": True} for row in assigned] + [
                {"id": str(m["id"]), "name": m["display_name"], "assigned": False}
                for m in everyone["caregiver"] if str(m["id"]) not in ids],
            "members": [{"id": str(m["id"]), "name": m["display_name"], "me": str(m["id"]) == str(actor["id"])}
                        for m in everyone["family"]],
            "admin": family["admin"],
            "contacts": svc.emergency(patient["patient_id"]) if patient else [],
            "group": svc.has_group(family["id"]),
        }

    def fresh(actor, patient, family):
        """長者名單可能剛改過，重新讀取。"""
        _user, _role, actor["patients"] = svc.people(actor["line"])
        if patient and not any(str(p["patient_id"]) == str(patient["patient_id"]) for p in actor["patients"]):
            patient = None
        return {**payload(actor, patient, family),
                "patients": [{"id": str(p["patient_id"]), "name": p["patient_name"]} for p in actor["patients"]]}

    @api("family")
    def settings(actor, _patient, _body):
        return payload(actor, *context(actor))

    route("settings", "settings", settings, needs_patient=False)

    @api("family")
    def member_add(actor, _patient, body, kind):
        """先回傳找到的名字讓家屬核對，confirm 後送出邀請；對方按同意才會加入。"""
        labels = {"elder": "elderly", "caregiver": "caregiver", "family": "family"}
        if kind not in labels:
            raise ApiError("找不到這項功能", 404)
        role = labels[kind]
        patient, family = context(actor)
        if not family["admin"]:
            raise ApiError("只有家庭管理員可以邀請成員", 403)
        if kind == "caregiver":
            need(patient)
        target = svc.find_user(_line(body.get("line_id"), 64, "LINE User ID"))
        if not target:
            raise ApiError("找不到這個 LINE User ID。請對方先關注 Bot，再複製聊天室顯示的 ID。", 404)
        if target["line_user_id"] == actor["line"]:
            raise ApiError("這是您自己的帳號")
        problem = svc.invite_problem(target, role)
        if problem:
            raise ApiError(problem)
        if kind != "caregiver" and any(str(m["id"]) == str(target["id"]) for m in svc.members(family["id"], role)):
            raise ApiError("這個人已經在家庭裡")
        if kind == "caregiver" and any(row["id"] == str(target["id"]) for row in svc.assigned(patient["user_id"])):
            raise ApiError("這位看護已經在照顧這位長者")
        elder_name = _line(body.get("elder_name"), 40, "藥袋上的姓名") if kind == "elder" else None
        name = target["display_name"] or "未命名"
        if body.get("confirm") is not True:
            return {"found": name}
        svc.invite(actor, family["id"], target, role, elder_name=elder_name,
                   patient=patient if kind == "caregiver" else None)
        if patient:
            log(actor, patient["patient_id"], "invite_send", after=f"{name}（{ROLE_NAMES[role]}）")
        return fresh(actor, patient, family)

    route("settings/add/<kind>", "member_add", member_add, ("POST",), needs_patient=False)

    @api("family")
    def member_remove(actor, _patient, _body, kind, user_id):
        patient, family = context(actor)
        roles = {"elder": "elderly", "family": "family"}
        if kind == "caregiver":
            target = next((row for row in svc.assigned(need(patient)["user_id"]) if row["id"] == user_id), None)
        elif kind in roles:
            found = next((m for m in svc.members(family["id"], roles[kind]) if str(m["id"]) == user_id), None)
            target = {"id": str(found["id"]), "name": found["display_name"]} if found else None
        else:
            target = None
        if not target:
            raise ApiError("找不到這個人", 404)
        if kind == "caregiver":
            line_id = next((m["line_user_id"] for m in svc.members(family["id"], "caregiver")
                            if str(m["id"]) == target["id"]), None)
            svc.unassign(target["id"], patient["user_id"])
            if line_id:
                svc.forget_memory(patient["patient_id"], line_id)
            log(actor, patient["patient_id"], "caregiver_remove", before=target["name"])
            svc.tell_caregiver(target["id"], patient, False)
        elif kind == "elder":
            removed = svc.ensure_patient(found["id"])
            svc.remove_elder(family["id"], found["id"], actor["id"])
            svc.forget_memory(removed)
            log(actor, removed, "elder_remove", before=target["name"])
        else:
            if not family["admin"] or target["id"] == str(actor["id"]):
                raise ApiError("只有建立家庭的家屬可以移除其他家屬", 403)
            svc.remove_family(family["id"], found["id"])
            if patient:
                log(actor, patient["patient_id"], "member_remove", before=target["name"])
        return fresh(actor, patient, family)

    @api("family")
    def invite_cancel(actor, _patient, _body, invite_id):
        patient, family = context(actor)
        if not family["admin"]:
            raise ApiError("只有家庭管理員可以取消邀請", 403)
        if not svc.cancel_invite(family["id"], invite_id):
            raise ApiError("這個邀請已經回覆過了", 404)
        if patient:
            log(actor, patient["patient_id"], "invite_cancel")
        return fresh(actor, patient, family)

    route("settings/invite/<invite_id>", "invite_cancel", invite_cancel, ("DELETE",), needs_patient=False)

    @api("family")
    def elder_name(actor, patient, body):
        """藥袋上的真實姓名。姓名不同時，藥袋會先請上傳者核對。"""
        svc.rename_patient(patient["patient_id"], _line(body.get("name"), 40, "藥袋上的姓名"), actor["id"])
        return fresh(actor, patient, context(actor)[1])

    route("settings/elder-name", "elder_name", elder_name, ("POST",))

    @api("family")
    def followup(actor, patient, body):
        """回診提醒：開啟後，回診前 3 天通知長者和這位家屬。"""
        if not isinstance(body.get("enabled"), bool):
            raise ApiError("設定資料不正確")
        svc.save_followup(patient["patient_id"], actor["id"], body["enabled"])
        log(actor, patient["patient_id"], "followup_on" if body["enabled"] else "followup_off")
        return {"followup": svc.followup(patient["patient_id"], actor["id"])["is_enabled"]}

    route("followup", "followup", followup, ("POST",))

    route("settings/<kind>/<user_id>", "member_remove", member_remove, ("DELETE",), needs_patient=False)

    @api("family")
    def assign(actor, _patient, _body, user_id):
        """指派已經在家庭裡的看護給目前這位長者。"""
        patient, family = context(actor)
        need(patient)
        found = next((m for m in svc.members(family["id"], "caregiver") if str(m["id"]) == user_id), None)
        if not found:
            raise ApiError("找不到這位看護", 404)
        svc.assign(family["id"], found["id"], patient["user_id"], actor["id"])
        log(actor, patient["patient_id"], "caregiver_add", after=found["display_name"])
        svc.tell_caregiver(found["id"], patient, True)
        return fresh(actor, patient, family)

    route("settings/assign/<user_id>", "assign", assign, ("POST",), needs_patient=False)

    @api("family")
    def contact(actor, patient, body, priority):
        if priority not in {"1", "2"}:
            raise ApiError("順位不正確")
        name = _line(body.get("name"), 40, "姓名")
        relation = _line(body.get("relationship"), 20, "關係")
        phone = svc.phone(body.get("phone"))
        if not phone or len(phone) > 16:
            raise ApiError("電話格式不正確，請填 8 碼以上")
        old = next((c for c in svc.emergency(patient["patient_id"]) if c["priority"] == int(priority)), None)
        svc.save_contact(patient["patient_id"], int(priority), name, relation, phone)
        text = lambda c: f"{c['name']}（{c['relationship']}）{c['phone'] or ''}"
        log(actor, patient["patient_id"], "contact_edit", item=f"第 {priority} 位", before=text(old) if old else None,
            after=text({"name": name, "relationship": relation, "phone": phone}))
        return {"contacts": svc.emergency(patient["patient_id"])}

    route("settings/contact/<priority>", "contact", contact, ("POST",))

    @api("family")
    def group(actor, _patient, body):
        patient, family = context(actor)
        svc.bind_group(family["id"], _line(body.get("group_id"), 64, "群組 ID"), actor["id"])
        if patient:
            log(actor, patient["patient_id"], "group_bind", after="已綁定")
        return payload(actor, patient, family)

    route("settings/group", "group", group, ("POST",), needs_patient=False)


def recent_reports(svc, patient):
    """最近 7 天長者和看護的回報，放在今日狀況。"""
    since = svc.now() - timedelta(days=7)
    return [{
        "at": row["occurred_at"].astimezone(svc.tz).strftime("%m/%d %H:%M"), "type": row["report_type"] or "不舒服",
        "text": row["description"] if row["description"] != row["report_type"] else "",
        "by": f"{row['reporter_role']} {row['reporter_name']}",
    } for row in svc.abnormal(patient["patient_id"]) if row["occurred_at"] >= since][:10]
