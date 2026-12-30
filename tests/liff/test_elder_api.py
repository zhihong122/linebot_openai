"""長者 LIFF API：用假的 svc 與合成資料，不連 LINE、不連正式資料庫。"""
import io
import unittest
from datetime import datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from zoneinfo import ZoneInfo

from flask import Flask

from liff import elder_api

TZ = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 12, 17, 20, 3, tzinfo=TZ)
ELDER = {"user_id": "u-elder", "patient_id": "p-1", "patient_name": "林美華"}


def med(schedule_id, name, slot, at, status=None, taken_at=None):
    return dict(schedule_id=schedule_id, medication_id="m-" + name, schedule_time=at, dose_amount="1 顆",
                meal_relation="飯後", meal_slot=slot, medication_name=name, dosage="5 mg",
                instructions="", status=status, taken_at=taken_at)


class ElderApi(unittest.TestCase):
    def setUp(self):
        self.today = [
            med("s1", "胃藥", "lunch", time(12, 30), "taken", NOW.replace(hour=12, minute=40)),
            med("s2", "脈優錠", "dinner", time(20, 0)),
        ]
        self.events = {"e1": {"id": "e1", "title": "心臟內科回診", "location": "", "event_type": "follow_up",
                              "starts_at": datetime(2026, 12, 24, 9, 30, tzinfo=TZ)}}
        current = {"id": "m1", "medication_name": "脈優錠", "generic_name": "Amlodipine", "dosage": "5 mg",
                   "instructions": "每日一次", "is_active": True, "start_date": None, "dispense_date": None,
                   "quantity_unit": "顆"}
        self.meds = [current, {**current, "id": "m2", "medication_name": "安眠藥", "is_active": False}]
        self.svc = SimpleNamespace(
            tz=TZ, now=lambda: NOW, db=MagicMock(),
            get_patient=Mock(return_value=ELDER),
            today_meds=lambda pid: self.today,
            mark_taken=Mock(return_value={"updated": ["脈優錠"], "already_taken": [],
                                          "updated_schedule_ids": ["s2"], "taken_at": NOW}),
            undo_taken=Mock(return_value=1),
            taken_text=lambda slot, result: "晚餐藥物服藥紀錄已完成。",
            all_meds=lambda pid: self.meds,
            dosage_forms=lambda pid: {"m1": "膜衣錠"},
            get_med=lambda pid, mid: next((m for m in self.meds if m["id"] == mid), None),
            is_current=lambda m, today: m["is_active"],
            inventory=lambda m, today: dict(dispense_date=None, total_quantity=Decimal(28), total_known=True,
                                            recorded_remaining=Decimal(13), expected_end_date=None, basis="x"),
            fmt_qty=lambda q: str(int(q)),
            med_names=lambda meds: {},
            med_display=lambda m, ids: m["medication_name"],
            rag_selection=Mock(return_value=({"medication_id": "m1"}, "已選擇：脈優錠")),
            stop_med=Mock(return_value="已將「脈優錠」標記為停用。"),
            save_discomfort=Mock(return_value=NOW),
            tell_discomfort=Mock(return_value=1),
            discomfort_text=lambda summary, at: f"回報已送出：{summary}",
            list_events=lambda pid: list(self.events.values()),
            get_event=lambda pid, eid: self.events.get(eid),
            create_event=Mock(), update_event=Mock(), delete_event=Mock(),
            timeline_url=Mock(return_value="https://example.test/health/timeline/abc"),
            timeline_hours=24, is_visit=lambda item: item["event_type"] == "follow_up",
            calendar_locked=Mock(return_value=False), reporters=lambda pid: {},
            save_upload=Mock(return_value="/tmp/liff_x.jpg"),
            reminders=Mock(return_value={"available": True, "enabled": True, "contacts": []}),
        )
        app = Flask(__name__)
        elder_api.register_liff(app, self.svc)
        self.client = app.test_client()
        self.verify = patch.object(elder_api, "verify_id_token", return_value="U-elder").start()
        self.receipts = patch.object(elder_api, "receipts").start()
        self.receipts.create.side_effect = lambda cur, line, text, kind, body, payload=None: {"id": "r1", "text": text}
        self.addCleanup(patch.stopall)

    def call(self, method, path, json=None, token="tok"):
        headers = {"Authorization": "Bearer " + token} if token else {}
        return self.client.open("/liff/api/elder/" + path, method=method, json=json, headers=headers)

    def test_requires_verified_token_and_elder_role(self):
        self.verify.side_effect = elder_api.LiffAuthError("登入已失效")
        self.assertEqual(self.call("GET", "today", token=None).status_code, 401)
        self.verify.side_effect = None
        self.svc.get_patient.side_effect = RuntimeError("目前身份為「family」")
        response = self.call("GET", "today")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_today_slots_show_taken_and_pending(self):
        data = self.call("GET", "today").get_json()
        slots = {s["slot"]: s for s in data["slots"]}
        self.assertEqual([s["slot"] for s in data["slots"]], ["breakfast", "lunch", "dinner", "bedtime"])
        self.assertTrue(slots["lunch"]["taken"])
        self.assertEqual(slots["lunch"]["items"][0]["taken_at"], "12:40")
        self.assertFalse(slots["dinner"]["taken"])
        self.assertEqual(slots["dinner"]["time"], "20:00")
        self.assertEqual(slots["breakfast"]["items"], [])

    def test_taken_creates_chat_receipt_and_undo_cancels_it(self):
        data = self.call("POST", "today/dinner/taken").get_json()
        self.svc.mark_taken.assert_called_once_with(ELDER, "dinner", "u-elder")
        self.assertEqual(data["receipt"]["text"], "我吃了晚餐的藥")
        self.assertEqual(data["undo"]["schedule_ids"], ["s2"])
        body = {"schedule_ids": ["s2"], "taken_at": data["undo"]["taken_at"], "receipt_id": "r1"}
        self.assertEqual(self.call("POST", "today/dinner/undo", body).status_code, 200)
        self.svc.undo_taken.assert_called_once()
        self.receipts.cancel.assert_called_once()
        self.assertEqual(self.call("POST", "today/brunch/taken").status_code, 400)
        self.assertEqual(self.call("POST", "today/dinner/undo", {"schedule_ids": "s2"}).status_code, 400)

    def test_medications_split_current_and_stopped(self):
        data = self.call("GET", "medications").get_json()
        self.assertEqual([m["name"] for m in data["current"]], ["脈優錠"])
        self.assertEqual(data["current"][0]["remaining"], "13")
        self.assertEqual(data["current"][0]["percent"], 46)
        self.assertEqual([m["name"] for m in data["stopped"]], ["安眠藥"])
        self.assertEqual(data["current"][0]["kind"], "tablet")
        self.assertEqual(data["stopped"][0]["kind"], "unknown")

    def test_medication_kind_uses_form_then_names_and_never_guesses(self):
        kind = elder_api.medication_kind
        self.assertEqual(kind({"medication_name": "胃藥"}, "膠囊"), "capsule")
        self.assertEqual(kind({"medication_name": "Panadol Tablets 500mg"}), "tablet")
        self.assertEqual(kind({"medication_name": "咳嗽糖漿"}), "liquid")
        self.assertEqual(kind({"medication_name": "止咳藥", "quantity_unit": "ml"}), "liquid")
        self.assertEqual(kind({"medication_name": "皮膚藥膏 乳膏"}), "topical")
        self.assertEqual(kind({"medication_name": "胃藥", "quantity_unit": "包"}), "unknown")

    def test_stop_needs_reason_and_current_medication(self):
        self.assertEqual(self.call("POST", "medications/m1/stop", {"reason": "隨便"}).status_code, 400)
        self.assertEqual(self.call("POST", "medications/m2/stop", {"reason": "醫師指示停用"}).status_code, 404)
        self.assertEqual(self.call("POST", "medications/zz/stop", {"reason": "醫師指示停用"}).status_code, 404)
        response = self.call("POST", "medications/m1/stop", {"reason": "醫師指示停用"})
        self.assertEqual(response.status_code, 200)
        self.svc.stop_med.assert_called_once_with(ELDER, "m1", "脈優錠", "醫師指示停用")

    def test_ask_and_capture_hand_off_to_chat(self):
        data = self.call("POST", "medications/m1/ask").get_json()
        self.assertEqual(data["receipt"]["text"], "我想問這顆藥：脈優錠")
        args = self.receipts.create.call_args.args
        self.assertEqual((args[3], args[5]), ("rag", {"medication_id": "m1"}))
        self.call("POST", "capture")
        self.assertEqual(self.receipts.create.call_args.args[3], "capture")

    def test_discomfort_saves_each_symptom_and_validates(self):
        self.assertEqual(self.call("POST", "discomfort", {"symptoms": []}).status_code, 400)
        self.assertEqual(self.call("POST", "discomfort", {"symptoms": ["drop table"]}).status_code, 400)
        data = self.call("POST", "discomfort", {"symptoms": ["頭暈", "睡不好", "頭暈"], "other": " 胸悶 "}).get_json()
        saved = [c.args[2:] for c in self.svc.save_discomfort.call_args_list]
        self.assertEqual(saved, [("頭暈", "頭暈"), ("睡不好", "睡不好"), ("其他問題", "胸悶")])
        self.assertEqual(data["receipt"]["text"], "我不舒服：頭暈、睡不好、胸悶")
        self.assertNotIn("sent", data)  # 不向長者保證家屬已收到
        self.assertEqual([c.args[1] for c in self.svc.tell_discomfort.call_args_list], ["頭暈、睡不好、胸悶"])

    def test_calendar_rules(self):
        events = self.call("GET", "calendar").get_json()["events"]
        self.assertEqual(events[0]["days_left"], 7)
        self.assertTrue(events[0]["follow_up"])
        past = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        self.assertEqual(self.call("POST", "calendar", {"title": "領藥", "starts_at": past}).status_code, 400)
        self.assertEqual(self.call("POST", "calendar", {"title": " ", "starts_at": "2027-01-07T09:00"}).status_code, 400)
        self.assertEqual(self.call("POST", "calendar", {"title": "領藥", "starts_at": "2027-01-07T09:00"}).status_code, 200)
        created = self.svc.create_event.call_args.args
        self.assertEqual((created[0], created[1], created[4].isoformat()), ("p-1", "領藥", "2027-01-07T09:00:00+08:00"))
        self.assertEqual(self.call("DELETE", "calendar/other-family-event").status_code, 404)
        self.assertEqual(self.call("PATCH", "calendar/e1", {"starts_at": "2027-01-08T10:00"}).status_code, 200)
        self.svc.update_event.assert_called_once()
        self.svc.update_event.reset_mock()
        response = self.call("PATCH", "calendar/e1", {"title": "心臟科回診", "starts_at": "2026-12-24T09:30"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c.args[2] for c in self.svc.update_event.call_args_list], ["title"])
        self.assertEqual(self.call("PATCH", "calendar/e1", {"starts_at": "2026-12-24T09:30"}).status_code, 400)
        self.assertEqual(self.call("DELETE", "calendar/e1").status_code, 200)

    def test_calendar_is_read_only_when_caregiver_manages_it(self):
        self.svc.calendar_locked.return_value = True
        self.assertTrue(self.call("GET", "calendar").get_json()["locked"])
        self.assertEqual(self.call("POST", "calendar", {"title": "領藥", "starts_at": "2027-01-07T09:00"}).status_code, 403)
        self.assertEqual(self.call("DELETE", "calendar/e1").status_code, 403)
        self.svc.create_event.assert_not_called()

    def test_reminder_toggle_validates_change(self):
        self.assertEqual(self.call("POST", "reminders", {"enabled": "yes"}).status_code, 400)
        data = self.call("POST", "reminders", {"enabled": False}).get_json()
        self.svc.reminders.assert_called_with("U-elder", ELDER, {"enabled": False})
        self.assertEqual(data["receipt"]["text"], "服藥提醒：關閉")
        self.assertEqual(self.call("POST", "reminders", {"contact": "abc", "allow": False}).status_code, 400)

    def test_simulated_elder_can_upload_to_test_patient(self):
        self.svc.get_patient.return_value = {**ELDER, "patient_id": "p-test", "simulated": True}
        response = self.client.post(
            "/liff/api/elder/capture/upload", headers={"Authorization": "Bearer t"},
            data={"photo": (io.BytesIO(b"\xff\xd8\xff\xe0rest"), "photo.jpg")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.receipts.create.call_args.args[5]["patient_id"], "p-test")

    def test_photo_upload_checks_type_and_size(self):
        import io
        def up(data):
            return self.client.post("/liff/api/elder/capture/upload", headers={"Authorization": "Bearer t"},
                                    data={"photo": (io.BytesIO(data), "p.jpg")}, content_type="multipart/form-data")
        self.assertEqual(up(b"GIF89a....").status_code, 400)
        self.assertEqual(up(b"\xff\xd8\xff" + b"0" * (elder_api.MAX_PHOTO + 10)).status_code, 413)
        response = up(b"\xff\xd8\xff\xe0rest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["receipt"]["text"], "我拍好藥袋了")
        args = self.receipts.create.call_args.args
        self.assertEqual((args[3], args[5]), ("photo", {"image_path": "/tmp/liff_x.jpg", "patient_id": "p-1"}))
        self.svc.save_upload.assert_called_once_with(b"\xff\xd8\xff\xe0rest", ".jpg")

    def test_pages_inject_escaped_liff_id(self):
        with patch.dict("os.environ", {"LIFF_ID": '123-abc"><script>'}):
            page = self.client.get("/liff/today").get_data(as_text=True)
        self.assertIn('data-liff-id="123-abc&quot;&gt;&lt;script&gt;"', page)
        self.assertEqual(self.client.get("/liff/admin").status_code, 404)
        self.assertEqual(self.client.get("/liff/static/../elder_api.py").status_code, 404)
        self.assertEqual(self.client.get("/liff/static/icons/main_ask.jpg").status_code, 200)
        self.assertEqual(self.client.get("/liff/static/icons/../app.js").status_code, 404)
        self.assertEqual(self.client.get("/liff/ask").status_code, 200)
        # LIFF Endpoint URL 是 /liff/：LINE 先開 /liff/?liff.state=%2Ftoday
        self.assertEqual(self.client.get("/liff/?liff.state=%2Ftoday").status_code, 200)
        self.assertEqual(self.client.get("/liff").status_code, 200)

    def test_liff_url(self):
        with patch.dict("os.environ", {"LIFF_ID": "123-abc"}):
            self.assertEqual(elder_api.liff_url("mine"), "https://liff.line.me/123-abc/mine")
            self.assertIsNone(elder_api.liff_url("admin"))
        with patch.dict("os.environ", {"LIFF_ID": ""}):
            self.assertIsNone(elder_api.liff_url("mine"))


if __name__ == "__main__":
    unittest.main()
