"""看護／家屬 LIFF 端對端：真的 app.py ＋ 可丟棄的 PostgreSQL，不連 LINE。

設定 MED_TEST_DSN 才會執行。每次建立新的測試資料庫，結束後刪除，不碰原本的庫。
"""
import base64
import hashlib
import hmac
import importlib
import json
import os
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

DSN = os.getenv("MED_TEST_DSN")
TZ = ZoneInfo("Asia/Taipei")
NOON = datetime.now(TZ).replace(hour=12, minute=34, second=0, microsecond=0)


@unittest.skipUnless(DSN, "Set MED_TEST_DSN to a disposable PostgreSQL database")
class CareFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg2
        from psycopg2.extensions import make_dsn, parse_dsn
        cls.pg = psycopg2
        cls.name = "care_test_" + uuid.uuid4().hex[:12]
        cls.admin = psycopg2.connect(DSN)
        cls.admin.autocommit = True
        cls.admin.cursor().execute(f"CREATE DATABASE {cls.name}")
        cls.dsn = make_dsn(**{**parse_dsn(DSN), "dbname": cls.name})
        with psycopg2.connect(cls.dsn) as db:
            db.cursor().execute((Path(__file__).parent / "care_schema.sql").read_text(encoding="utf-8"))
        db.close()
        env = {"DATABASE_URL": cls.dsn, "CHANNEL_ACCESS_TOKEN": "test", "CHANNEL_SECRET": "test", "OPENAI_API_KEY": "test",
               "LIFF_ID": "1-test", "LIFF_CHANNEL_ID": "1", "CARE_LANGS": "en,zh"}
        cls.env = patch.dict(os.environ, env)
        cls.env.start()
        sys.modules.pop("app", None)
        cls.app = importlib.import_module("app")

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        sys.modules.pop("app", None)
        cls.admin.cursor().execute(f"DROP DATABASE IF EXISTS {cls.name} WITH (FORCE)")
        cls.admin.close()

    def setUp(self):
        self.now = NOON
        self.pushed, self.replies = [], []
        app = self.app
        api = SimpleNamespace(
            push_message=lambda request: self.pushed.append((request.to, getattr(request.messages[0], "text", "") or request.messages[0].alt_text)),
            reply_message=lambda request: self.replies.append(request.messages[0]))
        for target, name, value in (
            (app, "taipei_now", lambda: self.now), (app.LIFF_SERVICES, "now", lambda: self.now),
            (app, "get_messaging_api", lambda: (SimpleNamespace(close=lambda: None), api)),
        ):
            p = patch.object(target, name, value); p.start(); self.addCleanup(p.stop)
        p = patch("liff.care_api.verify_id_token", side_effect=lambda token, channel: token); p.start(); self.addCleanup(p.stop)
        p = patch("liff.elder_api.verify_id_token", side_effect=lambda token, channel: token); p.start(); self.addCleanup(p.stop)
        self.client = app.app.test_client()
        self.sql("DELETE FROM medication_logs; DELETE FROM calendar_events; DELETE FROM abnormal_reports; "
                 "TRUNCATE care_change_log; DELETE FROM care_elder_calendar_permissions; DELETE FROM caregiver_selected_patients")
        self.elder, self.elder2 = (self.sql("SELECT id::text FROM patients WHERE full_name=%s", (n,))[0][0] for n in ("王秀英", "林阿月"))

    def sql(self, text, args=None):
        with self.pg.connect(self.dsn) as db:
            cur = db.cursor()
            cur.execute(text, args)
            rows = cur.fetchall() if cur.description else None
        db.close()
        return rows

    def call(self, who, method, path, body=None, p=None, base="care"):
        query = f"{'&' if '?' in path else '?'}p={p or self.elder}" if base == "care" and path != "me" and p != "" else ""
        return self.client.open(f"/liff/api/{base}/{path}{query}", method=method, json=body, headers={"Authorization": "Bearer " + who})

    def slot(self, data, name):
        return next(s for s in data["slots"] if s["slot"] == name)

    def log(self):
        return self.sql("SELECT action,actor_name,before_text,after_text,notified FROM care_change_log ORDER BY id")

    # ---------- 權限 ----------

    def test_only_assigned_caregiver_and_own_family(self):
        self.assertEqual(self.call("U-care", "GET", "today").status_code, 200)
        self.assertEqual(self.call("U-daughter", "GET", "family").status_code, 200)
        for who, path in (("U-other", "today"), ("U-stranger", "family"), ("U-elder", "today"),
                          ("U-daughter", "report"), ("U-care", "family"), ("U-nobody", "today")):
            self.assertIn(self.call(who, "POST" if path == "report" else "GET", path, {} if path == "report" else None).status_code, (403,), (who, path))
        self.assertEqual(self.call("U-daughter", "GET", "family", p=self.elder2).status_code, 403)
        self.assertEqual(self.call("U-stranger", "POST", "today/lunch/given", {}).status_code, 403)
        self.assertEqual(self.call("U-daughter", "POST", "today/lunch/given", {}, p=self.elder2).status_code, 403)
        for path in ("bags", "summary", "settings"):
            self.assertEqual(self.call("U-care", "GET", path).status_code, 403, path)
            self.assertEqual(self.call("U-daughter", "GET", path, p=self.elder2).status_code, 403, path)

    def test_me_lists_patients_and_open_languages(self):
        data = self.call("U-care", "GET", "me").get_json()
        self.assertEqual(sorted(p["name"] for p in data["patients"]), ["林阿月", "王秀英"])
        self.assertEqual(data["languages"], ["en", "zh"])
        self.assertIsNone(data["selected"])
        self.call("U-care", "POST", "select", {})
        self.assertEqual(self.call("U-care", "GET", "me").get_json()["selected"], self.elder)

    # ---------- 服藥同步 ----------

    def test_first_reporter_is_kept_and_both_sides_see_it(self):
        before = self.slot(self.call("U-care", "GET", "today").get_json(), "lunch")
        self.assertEqual(before["state"], "now")
        first = self.call("U-care", "POST", "today/lunch/given", {}).get_json()
        self.assertTrue(first["recorded"])
        self.now += timedelta(minutes=3)
        elder = self.call("U-elder", "POST", "today/lunch/taken", {}, base="elder").get_json()
        lunch = self.slot(elder["today"], "lunch")
        self.assertEqual({(x["taken_at"], x["by_caregiver"]) for x in lunch["items"]}, {("12:34", True)})
        again = self.call("U-care", "POST", "today/lunch/given", {}).get_json()
        self.assertFalse(again["recorded"])
        self.assertEqual(self.slot(again["today"], "lunch")["by"], {"role": "caregiver", "name": "Siti"})
        self.assertEqual([row[:2] for row in self.log()], [("dose_given", "Siti")])
        self.assertEqual(self.pushed, [])

    def test_unset_restarts_reminders_and_is_only_recorded(self):
        self.call("U-elder", "POST", "today/lunch/taken", {}, base="elder")
        response = self.call("U-care", "POST", "today/lunch/unset", {})
        self.assertEqual(self.slot(response.get_json()["today"], "lunch")["state"], "now")
        self.assertEqual({r[0] for r in self.sql("SELECT status::text FROM medication_logs")}, {"scheduled"})
        self.assertEqual(self.pushed, [])
        feed = self.call("U-daughter", "GET", "family").get_json()["feed"]
        self.assertEqual((feed[0]["important"], feed[0]["notified"]), (True, False))
        self.assertIn("看護 Siti 的帳號", feed[0]["account"])
        self.assertIn("長者 王秀英 的帳號", self.log()[-1][2])
        self.assertEqual(self.call("U-care", "POST", "today/lunch/unset", {}).status_code, 400)

    def test_elder_can_undo_only_own_record(self):
        self.call("U-elder", "POST", "today/lunch/taken", {}, base="elder")
        today = self.call("U-elder", "GET", "today", base="elder").get_json()
        self.assertTrue(self.slot(today, "lunch")["can_unset"])
        response = self.call("U-elder", "POST", "today/lunch/unset", {}, base="elder")
        self.assertFalse(self.slot(response.get_json()["today"], "lunch")["taken"])
        self.assertEqual(self.log()[-1][:2], ("dose_unset", "王秀英"))
        self.assertEqual(self.pushed, [])
        self.assertEqual(self.call("U-elder", "POST", "today/lunch/unset", {}, base="elder").status_code, 400)
        self.call("U-care", "POST", "today/lunch/given", {})
        self.pushed.clear()
        response = self.call("U-elder", "POST", "today/lunch/unset", {}, base="elder")
        self.assertEqual(response.status_code, 400)
        self.assertIn("不要再吃一次", response.get_json()["error"])
        self.assertEqual(self.pushed, [])

    def say(self, text, source="user"):
        event = SimpleNamespace(reply_token="t", source=SimpleNamespace(type=source, user_id="U-care", group_id="C-group"),
                                message=SimpleNamespace(text=text, id="m"))
        self.app.handle_text_message(event)

    # ---------- LINE 訊息入口 ----------

    def webhook(self, message):
        """和 LINE 一樣從 /callback 送進來，確認訊息真的交給對的函式。"""
        body = json.dumps({"destination": "U-bot", "events": [{
            "type": "message", "message": message, "timestamp": 1, "replyToken": "t", "mode": "active",
            "webhookEventId": "w", "deliveryContext": {"isRedelivery": False}, "source": {"type": "user", "userId": "U-elder"}}]})
        sign = base64.b64encode(hmac.new(b"test", body.encode(), hashlib.sha256).digest()).decode()
        return self.client.post("/callback", data=body, headers={"X-Line-Signature": sign, "Content-Type": "application/json"})

    def test_text_from_line_is_answered(self):
        response = self.webhook({"type": "text", "id": "1", "text": "服藥時間", "quoteToken": "q"})
        self.assertEqual((response.status_code, len(self.replies)), (200, 1))

    def test_liff_receipt_from_line_is_answered(self):
        data = self.call("U-elder", "POST", "discomfort", {"symptoms": ["頭暈"]}, base="elder").get_json()
        self.webhook({"type": "text", "id": "2", "text": data["receipt"]["text"], "quoteToken": "q"})
        self.assertIn("已傳訊息通知家屬", self.replies[-1].text)

    def test_image_from_line_is_answered(self):
        blob = SimpleNamespace(get_message_content=lambda message_id: b"x")
        with tempfile.TemporaryDirectory() as folder, patch.object(self.app, "TMP_DIR", folder), \
                patch.object(self.app, "get_blob_api", lambda: (SimpleNamespace(close=lambda: None), blob)):
            response = self.webhook({"type": "image", "id": "3", "contentProvider": {"type": "line"}, "quoteToken": "q"})
        self.assertEqual((response.status_code, self.replies[-1].text), (200, "已收到圖片。"))

    # ---------- 長者回報不舒服 ----------

    def test_elder_discomfort_tells_every_family_member_once(self):
        data = self.call("U-elder", "POST", "discomfort", {"symptoms": ["頭暈", "想吐"], "other": "胸悶"}, base="elder").get_json()
        self.assertEqual(data["sent"], 2)
        self.assertEqual(sorted(who for who, _ in self.pushed), ["U-daughter", "U-son"])
        self.assertIn("頭暈、想吐、胸悶", self.pushed[0][1])
        self.assertEqual(len(self.sql("SELECT 1 FROM abnormal_reports")), 3)
        self.assertEqual(self.log(), [("elder_report", "王秀英", None, "頭暈、想吐、胸悶", True)])
        feed = self.call("U-daughter", "GET", "family").get_json()["feed"]
        self.assertEqual((feed[0]["title"], feed[0]["alert"]), ("長者回報不舒服", True))

    def test_elder_discomfort_is_kept_when_notice_fails(self):
        def broken(*_args, **_kwargs):
            raise RuntimeError("LINE down")
        with patch.object(self.app, "notify_family", broken):
            data = self.call("U-elder", "POST", "discomfort", {"symptoms": ["頭痛"]}, base="elder").get_json()
        self.assertEqual(data["sent"], 0)
        self.assertEqual(len(self.sql("SELECT 1 FROM abnormal_reports")), 1)
        self.assertFalse(self.log()[-1][4])

    def test_caregiver_asks_about_medicine_in_own_language(self):
        med = self.sql("SELECT id::text FROM medications WHERE medication_name='脈優錠'")[0][0]
        asked = []

        class Now:
            """讓背景執行緒立刻執行。"""
            def __init__(self, target, **_): self.target = target
            def start(self): self.target()

        def rag(scope, question, **options):
            asked.append((question, options["selected_id"]))
            return "可能頭暈 [1]。\n\n資料來源：\n[1] 脈優錠", {}

        def translate(text, language):
            return {"zh": "有副作用嗎？", "id": "Bisa pusing [1]."}[language]

        with patch.dict(os.environ, {"CARE_LANGS": "en,zh,id,vi", "RAG_ENABLED": "true"}), \
                patch.object(self.app, "_elder_rag_names", lambda meds: {med: {"drug_id": 5, "name_zh": "脈優錠"}}), \
                patch.object(self.app, "_memory_rag", rag), patch.object(self.app, "show_rag_loading", lambda source: None), \
                patch.object(self.app.threading, "Thread", Now), patch("RAG.rag.translate.translate", translate):
            self.assertEqual(self.call("U-other", "POST", f"medicines/{med}/ask", {"lang": "id"}).status_code, 403)
            self.assertEqual(self.call("U-care", "POST", f"medicines/{med}/ask", {"lang": "id"}, p=self.elder2).status_code, 404)
            ticket = self.call("U-care", "POST", f"medicines/{med}/ask", {"lang": "id"}).get_json()["receipt"]
            self.say(ticket["text"])
            self.assertIn("Tulis pertanyaan", self.replies[-1].text)
            self.say("Apa efek sampingnya?")
            self.assertEqual(asked, [("有副作用嗎？", 5)])
            who, answer = self.pushed[-1]
            self.assertEqual(who, "U-care")
            self.assertTrue(answer.startswith("Bisa pusing"))
            self.assertIn("可能頭暈", answer)
            # 群組裡的對話不能被當成提問。
            self.say("hello", source="group")
            self.assertEqual(len(asked), 1)
            # 換患者後不能再用舊的藥回答。
            self.call("U-care", "POST", "select", {}, p=self.elder2)
            self.say("Boleh diminum malam?")
            self.assertEqual(len(asked), 1)
            self.assertIn("Pasien yang dipilih sudah berubah", self.replies[-1].text)

    def test_time_window_and_late_record(self):
        self.assertEqual(self.call("U-care", "POST", "today/dinner/given", {}).status_code, 400)
        today = self.call("U-care", "GET", "today").get_json()
        self.assertEqual(self.slot(today, "breakfast")["state"], "past")
        self.assertEqual(self.slot(today, "dinner")["state"], "next")
        self.call("U-care", "POST", "today/breakfast/given", {})
        self.assertEqual(self.log()[-1][0], "dose_late")
        self.assertEqual(self.pushed, [])

    def test_refused_shows_until_given(self):
        response = self.call("U-care", "POST", "report", {"issues": ["refuse_service"], "text": "dia tidak mau", "slot": "lunch"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.slot(self.call("U-care", "GET", "today").get_json(), "lunch")["state"], "refused")
        self.call("U-care", "POST", "today/lunch/given", {})
        self.assertEqual(self.slot(self.call("U-care", "GET", "today").get_json(), "lunch")["state"], "given")

    # ---------- 異常回報與 SOS ----------

    def test_report_details_stay_private(self):
        data = self.call("U-care", "POST", "report", {"issues": ["vomiting"], "text": "after lunch"}).get_json()
        self.assertEqual(data["sent"], 2)
        self.assertEqual(data["contacts"], [{"name": "陳美玲", "phone": "0912345678"}])  # 119 沒有撥號按鈕
        messages = dict(self.pushed)
        self.assertEqual(set(messages), {"U-daughter", "U-son", "C-group"})
        self.assertIn("after lunch", messages["U-daughter"])
        self.assertIn("嘔吐", messages["C-group"])
        self.assertNotIn("after lunch", messages["C-group"])
        self.assertEqual(self.sql("SELECT report_type,severity FROM abnormal_reports"), [("嘔吐", "urgent")])
        self.assertEqual(self.call("U-care", "POST", "report", {"issues": []}).status_code, 400)
        self.assertEqual(self.call("U-care", "POST", "report", {"issues": ["x"]}).status_code, 400)

    def event(self, who, group="C-group", text=None):
        source = SimpleNamespace(type="group" if group else "user", user_id=who, group_id=group, room_id=None)
        return SimpleNamespace(source=source, reply_token="r", message=SimpleNamespace(text=text, id="m"))

    def test_group_card_needs_bound_group_and_permission(self):
        names = lambda who, group="C-group": [p["patient_name"] for p in self.app.group_care_patients(self.event(who, group), who)]
        self.assertEqual(names("U-care"), ["王秀英"])
        self.assertEqual(names("U-daughter"), ["王秀英"])
        self.assertEqual(names("U-elder"), ["王秀英"])
        self.assertEqual(names("U-other"), [])
        self.assertEqual(names("U-stranger"), [])
        self.assertEqual(names("U-care", "C-unbound"), [])
        self.app.handle_text_message(self.event("U-care", text="選單"))
        card = self.replies[-1].to_json()
        self.assertIn(f"https://liff.line.me/1-test/care/today?p={self.elder}", card)
        self.assertNotIn("脈優錠", card)

    def test_group_sos_asks_first_then_alerts_and_never_dials_short_numbers(self):
        event = self.event("U-care")
        self.app.handle_care_sos(event, "care_sos", {"p": [self.elder]})
        card = self.replies[-1].to_json()
        self.assertEqual(self.pushed, [])
        self.assertIn("tel:0912345678", card)
        self.assertNotIn("tel:119", card)
        self.app.handle_care_sos(event, "care_sos_all", {"p": [self.elder]})
        self.assertLessEqual({"U-daughter", "U-son", "C-group"}, {who for who, _ in self.pushed})
        self.pushed.clear()
        self.app.handle_care_sos(self.event("U-stranger"), "care_sos_all", {"p": [self.elder]})
        self.app.handle_care_sos(event, "care_sos_all", {"p": [self.elder2]})  # 不是這個群組的長者
        self.assertEqual(self.pushed, [])

    def test_private_sos_asks_who_when_nobody_is_selected(self):
        event = self.event("U-care", None)
        self.app.handle_caregiver_postback(event, "caregiver_sos_contact", {"contact": ["1"]})
        self.assertEqual(self.pushed, [])
        self.assertEqual(len(self.replies[-1].quick_reply.items), 2)
        self.app.handle_caregiver_postback(event, "caregiver_sos_contact", {"contact": ["1"], "p": [self.elder]})
        self.assertEqual([who for who, _ in self.pushed], ["U-daughter"])
        self.assertIn("tel:0912345678", self.replies[-1].to_json())
        for value in ("119", "110", "112", "", None, "1922"):
            self.assertIsNone(self.app.dialable_phone(value))

    # ---------- 行事曆與紀錄 ----------

    def test_calendar_changes_are_logged_and_restorable(self):
        day = (self.now + timedelta(days=3)).strftime("%Y-%m-%d")
        data = self.call("U-care", "POST", "calendar", {"title": "回診", "location": "心臟科", "starts_at": f"{day}T09:30"}).get_json()
        event = data["events"][0]
        self.assertEqual(event["changed"]["name"], "Siti")
        self.assertEqual(self.pushed, [])
        moved = self.call("U-care", "PATCH", f"calendar/{event['id']}", {"title": "回診", "starts_at": f"{day}T14:00"})
        self.assertEqual(moved.get_json()["events"][0]["starts_at"], f"{day}T14:00")
        self.call("U-daughter", "PATCH", f"calendar/{event['id']}", {"title": "看診"})
        self.call("U-care", "DELETE", f"calendar/{event['id']}")
        self.assertEqual([(r[0], r[1]) for r in self.log()],
                         [("calendar_add", "Siti"), ("calendar_move", "Siti"), ("calendar_edit", "陳美玲"), ("calendar_delete", "Siti")])
        self.assertIn("09:30", self.log()[1][2]); self.assertIn("14:00", self.log()[1][3])
        feed = self.call("U-daughter", "GET", "family").get_json()["feed"]
        self.assertEqual(feed[0]["restore"], event["id"])
        self.assertEqual([x["important"] for x in feed], [True, False, True, False])
        self.assertEqual(self.pushed, [])
        self.assertEqual(self.call("U-care", "POST", f"calendar/{event['id']}/restore", {}).status_code, 403)
        feed = self.call("U-daughter", "POST", f"calendar/{event['id']}/restore", {}).get_json()["feed"]
        self.assertEqual([x["restore"] for x in feed if x["restore"]], [])
        self.assertEqual(len(self.call("U-care", "GET", "calendar").get_json()["events"]), 1)
        past = (self.now - timedelta(days=1)).strftime("%Y-%m-%dT09:00")
        self.assertEqual(self.call("U-care", "POST", "calendar", {"title": "x", "starts_at": past}).status_code, 400)

    def test_log_cannot_be_changed_or_deleted(self):
        self.call("U-care", "POST", "today/lunch/given", {})
        for statement in ("UPDATE care_change_log SET actor_name='x'", "DELETE FROM care_change_log"):
            with self.assertRaises(self.pg.Error):
                self.sql(statement)
        self.assertEqual(len(self.log()), 1)

    def test_elder_calendar_is_read_only_until_family_allows(self):
        body = {"title": "領藥", "starts_at": (self.now + timedelta(days=2)).strftime("%Y-%m-%dT09:00")}
        self.assertTrue(self.call("U-elder", "GET", "calendar", base="elder").get_json()["locked"])
        self.assertEqual(self.call("U-elder", "POST", "calendar", body, base="elder").status_code, 403)
        self.assertEqual(self.call("U-care", "POST", "elder-calendar", {"allowed": True}).status_code, 403)
        self.assertTrue(self.call("U-daughter", "POST", "elder-calendar", {"allowed": True}).get_json()["elder_calendar"])
        self.assertEqual(self.call("U-elder", "POST", "calendar", body, base="elder").status_code, 200)
        self.assertEqual([(r[0], r[1]) for r in self.log()], [("calendar_allow", "陳美玲"), ("calendar_add", "王秀英")])
        self.sql("DELETE FROM care_elder_calendar_permissions; UPDATE caregiver_patient_assignments SET is_active=FALSE")
        try:
            self.assertFalse(self.call("U-elder", "GET", "calendar", base="elder").get_json()["locked"])
        finally:
            self.sql("UPDATE caregiver_patient_assignments SET is_active=TRUE")

    def test_history_medicines_and_photo(self):
        yesterday = self.now - timedelta(days=1)
        self.sql("""INSERT INTO medication_logs(schedule_id,medication_id,patient_id,scheduled_at,taken_at,status)
            SELECT ms.id,m.id,m.patient_id,(%s::date+ms.schedule_time) AT TIME ZONE 'Asia/Taipei',
              CASE WHEN ms.meal_slot='lunch' THEN (%s::date+ms.schedule_time+interval '45 minutes') AT TIME ZONE 'Asia/Taipei' END,
              CASE WHEN ms.meal_slot='lunch' THEN 'taken' ELSE 'scheduled' END::log_status
            FROM medication_schedules ms JOIN medications m ON m.id=ms.medication_id""", (yesterday.date(), yesterday.date()))
        days = self.call("U-care", "GET", "history").get_json()["days"]
        self.assertEqual({s["slot"]: s["state"] for s in days[0]["slots"]}, {"breakfast": "none", "lunch": "late", "dinner": "none"})
        self.assertEqual(days[0]["slots"][1]["minutes"], 45)
        self.assertEqual(len(self.call("U-care", "GET", "medicines").get_json()["current"]), 2)
        import io
        up = lambda data: self.client.post(f"/liff/api/care/photo?p={self.elder}", headers={"Authorization": "Bearer U-care"},
                                           data={"photo": (io.BytesIO(data), "p.jpg")}, content_type="multipart/form-data")
        self.assertEqual(up(b"GIF89a").status_code, 400)
        ticket = up(b"\xff\xd8\xff\xe0x").get_json()["receipt"]
        with patch.object(self.app, "start_medication_scan_reply") as scan:
            self.assertTrue(self.app.handle_liff_receipt(self.event("U-care", None, ticket["text"]), "U-care"))
        os.remove(scan.call_args.args[2])
        row = self.sql("SELECT s.patient_id::text,u.line_user_id FROM ai_medication_scans s JOIN app_users u ON u.id=s.uploaded_by")
        self.assertEqual(row, [(self.elder, "U-care")])

    # ---------- 家屬頁面 ----------

    def test_family_corrects_todays_record(self):
        self.call("U-care", "POST", "today/lunch/given", {})
        data = self.call("U-daughter", "POST", "today/lunch/unset", {}).get_json()
        self.assertEqual(self.slot(data["today"], "lunch")["state"], "now")
        data = self.call("U-daughter", "POST", "today/lunch/given", {}).get_json()
        self.assertEqual(self.slot(data["today"], "lunch")["by"], {"role": "family", "name": "陳美玲"})
        self.assertEqual([r[:2] for r in self.log()], [("dose_given", "Siti"), ("dose_unset", "陳美玲"), ("dose_given", "陳美玲")])
        self.assertEqual({r[0] for r in self.sql("SELECT note FROM medication_logs")}, {"家屬確認已服用午餐藥物"})
        self.assertEqual(self.call("U-daughter", "POST", "today/dinner/given", {}).status_code, 400)
        self.assertEqual(self.pushed, [])
        # 長者看得到是家屬登記的，不能自己改掉。
        today = self.call("U-elder", "GET", "today", base="elder").get_json()
        self.assertTrue(all(x["by_family"] for x in self.slot(today, "lunch")["items"]))
        response = self.call("U-elder", "POST", "today/lunch/unset", {}, base="elder")
        self.assertIn("這是家屬登記的", response.get_json()["error"])

    def test_family_history_can_show_30_days(self):
        self.assertEqual(len(self.call("U-daughter", "GET", "history").get_json()["days"]), 7)
        self.assertEqual(len(self.call("U-daughter", "GET", "history?days=30").get_json()["days"]), 30)

    def test_quantity_fix_is_recorded(self):
        medicine = self.call("U-daughter", "GET", "medicines").get_json()["current"][0]
        path = f"medicines/{medicine['id']}/quantity"
        try:
            data = self.call("U-daughter", "POST", path, {"quantity": "27"}).get_json()
            self.assertEqual(next(m for m in data["current"] if m["id"] == medicine["id"])["remaining"], "27")
            self.assertEqual(self.log()[-1][:4], ("stock_fix", "陳美玲", "60 顆", "27 顆"))
            for bad in ("", "abc", "-1", "99999"):
                self.assertEqual(self.call("U-daughter", "POST", path, {"quantity": bad}).status_code, 400, bad)
            self.assertEqual(self.call("U-care", "POST", path, {"quantity": "5"}).status_code, 403)
            self.assertEqual(self.call("U-stranger", "POST", path, {"quantity": "5"}).status_code, 403)
        finally:
            self.sql("DELETE FROM medication_inventory_adjustments")

    def test_bags_show_names_but_not_raw_text(self):
        self.sql("""INSERT INTO ai_medication_scans(patient_id,uploaded_by,processing_status,original_text,parsed_result,created_at)
            SELECT %s,id,'completed','病歷號 123',%s::jsonb,now() FROM app_users WHERE line_user_id='U-care'""",
                 (self.elder, json.dumps({"prescription": {"patient_name": "王秀英", "medications": [{"name": "脈優錠", "strength": "5 mg"}, "壞資料"]}})))
        try:
            response = self.call("U-daughter", "GET", "bags")
            bag = response.get_json()["bags"][0]
            self.assertEqual((bag["names"], bag["by"], bag["state"]), (["脈優錠 5 mg"], "看護 Siti", "done"))
            self.assertNotIn("病歷號", response.get_data(as_text=True))
        finally:
            self.sql("DELETE FROM ai_medication_scans")

    def test_summary_and_pdf(self):
        self.call("U-care", "POST", "today/lunch/given", {})
        self.call("U-care", "POST", "report", {"issues": ["refuse_service"], "text": ""})
        self.call("U-elder", "POST", "discomfort", {"symptoms": ["頭暈"]}, base="elder")
        self.now += timedelta(minutes=5)
        for days in (7, 30):
            data = self.call("U-daughter", "GET", f"summary?days={days}").get_json()
            self.assertEqual((data["registered"], data["expected"], len(data["grid"]["days"])), (1, 1, days))
            self.assertEqual({(r["type"], r["refused"]) for r in data["reports"]}, {("拒絕服藥", True), ("頭暈", False)})
            self.assertTrue(data["chart"].startswith("<svg"))
        self.assertEqual(self.call("U-daughter", "GET", "summary?days=999").status_code, 400)
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": "https://bot.test"}):
            link = self.call("U-daughter", "POST", "summary/link?days=30", {}).get_json()
            self.assertEqual(self.call("U-care", "POST", "summary/link", {}).status_code, 403)
        path = link["pdf"].removeprefix("https://bot.test")
        response = self.client.get(path)
        self.assertEqual((response.status_code, response.data[:4]), (200, b"%PDF"))
        page = self.client.get(path.removesuffix("/report.pdf")).get_data(as_text=True)
        for text in ("脈優錠", "5 mg", "看護 Siti", "下載 PDF"):
            self.assertIn(text, page)
        self.assertEqual(self.sql("SELECT days,pdf FROM health_timeline_links"), [(30, True)])
        self.sql("DELETE FROM health_timeline_links")

    def person(self, line_id):
        return self.sql("SELECT id::text FROM app_users WHERE line_user_id=%s", (line_id,))[0][0]

    def test_caregiver_assignment_from_settings(self):
        data = self.call("U-daughter", "GET", "settings").get_json()
        self.assertEqual([(c["name"], c["assigned"]) for c in data["caregivers"]], [("Siti", True)])
        self.assertEqual(self.call("U-daughter", "POST", "settings/add/caregiver", {"line_id": "U-elder"}).status_code, 400)
        self.assertEqual(self.call("U-daughter", "POST", "settings/add/caregiver", {"line_id": "U-none"}).status_code, 404)
        found = self.call("U-daughter", "POST", "settings/add/caregiver", {"line_id": " U-other "}).get_json()
        self.assertEqual(found, {"found": "Other caregiver"})
        self.assertEqual(self.call("U-other", "GET", "today").status_code, 403)
        try:
            self.call("U-daughter", "POST", "settings/add/caregiver", {"line_id": "U-other", "confirm": True})
            self.assertEqual(self.call("U-other", "GET", "today").status_code, 200)
            self.assertEqual(self.pushed, [("U-other", "You are now caring for 王秀英. Open the menu to start.")])
            data = self.call("U-daughter", "DELETE", f"settings/caregiver/{self.person('U-other')}").get_json()
            self.assertEqual(self.call("U-other", "GET", "today").status_code, 403)
            self.assertIn({"id": self.person("U-other"), "name": "Other caregiver", "assigned": False}, data["caregivers"])
            self.assertEqual(self.call("U-daughter", "POST", f"settings/assign/{self.person('U-other')}", {}).status_code, 200)
            self.assertEqual(self.call("U-other", "GET", "today").status_code, 200)
            self.assertEqual(self.call("U-daughter", "POST", f"settings/assign/{self.person('U-elder')}", {}).status_code, 404)
            self.assertEqual([r[0] for r in self.log()], ["caregiver_add", "caregiver_remove", "caregiver_add"])
            self.assertEqual(self.call("U-care", "DELETE", f"settings/caregiver/{self.person('U-other')}").status_code, 403)
        finally:
            self.sql("DELETE FROM caregiver_patient_assignments WHERE caregiver_user_id=%s", (self.person("U-other"),))
            self.sql("DELETE FROM family_members WHERE user_id=%s", (self.person("U-other"),))

    def test_second_family_member_shares_the_same_family(self):
        stranger = self.person("U-stranger")
        # 外人之前自己開過家庭，加入後仍要看得到、改得到這個家庭。
        self.assertEqual(self.call("U-stranger", "GET", "settings", p="").get_json()["elders"], [])
        try:
            self.call("U-daughter", "POST", "settings/add/family", {"line_id": "U-stranger", "confirm": True})
            data = self.call("U-stranger", "GET", "settings").get_json()
            self.assertEqual(({m["name"] for m in data["members"]}, data["admin"]), ({"陳美玲", "陳志明", "外人"}, False))
            self.assertEqual(self.call("U-stranger", "DELETE", f"settings/family/{self.person('U-son')}").status_code, 403)
            self.assertEqual(self.call("U-daughter", "DELETE", f"settings/family/{self.person('U-daughter')}").status_code, 403)
            self.assertEqual(self.call("U-daughter", "DELETE", f"settings/family/{stranger}").status_code, 200)
            self.assertEqual(self.call("U-stranger", "GET", "settings").status_code, 403)
        finally:
            self.sql("DELETE FROM family_members WHERE user_id=%s", (stranger,))
            self.sql("DELETE FROM families WHERE created_by=%s", (stranger,))

    def test_elder_add_and_remove(self):
        try:
            data = self.call("U-daughter", "POST", "settings/add/elder", {"line_id": "U-elder2", "confirm": True}).get_json()
            self.assertEqual({p["name"] for p in data["patients"]}, {"王秀英", "林阿月"})
            self.assertEqual(self.call("U-daughter", "GET", "family", p=self.elder2).status_code, 200)
            data = self.call("U-daughter", "DELETE", f"settings/elder/{self.person('U-elder2')}").get_json()
            self.assertEqual([p["name"] for p in data["patients"]], ["王秀英"])
            self.assertEqual(self.call("U-daughter", "GET", "family", p=self.elder2).status_code, 403)
        finally:
            self.sql("DELETE FROM family_members WHERE user_id=%s", (self.person("U-elder2"),))

    def test_contact_edit_keeps_line_account_only_for_same_person(self):
        line = lambda: self.sql("SELECT line_user_id FROM emergency_contacts WHERE patient_id=%s AND priority_order=1", (self.elder,))[0][0]
        body = {"name": "陳美玲", "relationship": "女兒", "phone": "0912-345-679"}
        try:
            self.assertEqual(self.call("U-daughter", "POST", "settings/contact/1", body).get_json()["contacts"][0]["phone"], "0912345679")
            self.assertEqual(line(), "U-daughter")
            self.call("U-daughter", "POST", "settings/contact/1", {**body, "name": "陳志明"})
            self.assertIsNone(line())
            self.assertEqual(self.call("U-daughter", "POST", "settings/contact/1", {**body, "phone": "119"}).status_code, 400)
            self.assertEqual(self.call("U-daughter", "POST", "settings/contact/3", body).status_code, 400)
        finally:
            self.sql("UPDATE emergency_contacts SET contact_name='陳美玲',phone_number='0912-345-678',line_user_id='U-daughter' "
                     "WHERE patient_id=%s AND priority_order=1", (self.elder,))

    def test_group_binding(self):
        self.assertEqual(self.call("U-daughter", "POST", "settings/group", {"group_id": "X"}).status_code, 400)
        try:
            data = self.call("U-daughter", "POST", "settings/group", {"group_id": "C" + "a" * 32})
            self.assertTrue(data.get_json()["group"])
        finally:
            self.sql("DELETE FROM family_line_groups WHERE line_group_id LIKE 'Caaa%'")

    def test_family_menu_falls_back_until_published(self):
        app = self.app
        reply = lambda code, body: SimpleNamespace(status_code=code, json=lambda: body)
        with patch.object(app, "get_role_rich_menu_id", return_value="old"), patch.object(app, "link_rich_menu") as link, \
                patch.object(app, "record_rich_menu_binding"), patch.object(app.requests, "get") as get:
            get.return_value = reply(404, {})
            self.assertEqual(app.bind_role_rich_menu("U-daughter", "family"), "old")
            get.return_value = reply(200, {"richMenuId": "new"})
            self.assertEqual(app.bind_role_rich_menu("U-daughter", "family"), "new")
            self.assertEqual(app.bind_role_rich_menu("U-elder", "elderly"), "old")
            self.assertEqual([c.args[1] for c in link.call_args_list], ["old", "new", "old"])


if __name__ == "__main__":
    unittest.main()
