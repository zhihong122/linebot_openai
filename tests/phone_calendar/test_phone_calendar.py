"""手機行事曆：檔案格式、簽章連結、權限。不連 LINE、不連資料庫。"""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask

from phone_calendar import ics, links, register_phone_calendar

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 31, 8, 0, 20, tzinfo=TZ)


class Ics(unittest.TestCase):
    def test_time_is_utc_and_alarm_at_start(self):
        text = ics.calendar(ics.daily_event("a@b", "早餐, 確認", datetime(2027, 1, 1, 8, tzinfo=TZ), 5, NOW))
        for line in ("DTSTART:20270101T000000Z", "RRULE:FREQ=DAILY;COUNT=5", "TRIGGER:PT0M", "SUMMARY:早餐\\, 確認"):
            self.assertIn(line + "\r\n", text)
        self.assertEqual(text.count("\n"), text.count("\r\n"))

    def test_long_chinese_lines_are_folded(self):
        title = "請確認用藥" * 20
        text = ics.calendar(ics.daily_event("a@b", title, NOW, 1, NOW))
        self.assertTrue(all(len(line.encode()) <= 75 for line in text.split("\r\n")))
        self.assertIn("SUMMARY:" + title, text.replace("\r\n ", ""))

    def test_rejects_naive_time_and_zero_days(self):
        with self.assertRaises(ValueError):
            ics.daily_event("a", "t", datetime(2027, 1, 1), 1, NOW)
        with self.assertRaises(ValueError):
            ics.daily_event("a", "t", NOW, 0, NOW)


class Links(unittest.TestCase):
    def test_valid_expired_and_tampered(self):
        token = links.sign("k", {"at": 1}, 1000)
        self.assertEqual(links.verify("k", token, 1299)["at"], 1)
        self.assertIsNone(links.verify("k", token, 1300))
        self.assertIsNone(links.verify("other", token, 1000))
        other = links.sign("k", {"at": 2}, 1000)
        self.assertIsNone(links.verify("k", other.split(".")[0] + "." + token.split(".")[1], 1000))
        for bad in ("", ".", "a.b.c", "中文.x", "x" * 5000):
            self.assertIsNone(links.verify("k", bad, 1000))


class Routes(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        app = Flask(__name__)

        @app.route("/liff/<page>")
        def other(page):
            return "other", 404
        self.module = register_phone_calendar(app, secret="k", now=lambda: self.now, allowed=lambda uid: uid == "Uok")
        self.client = app.test_client()
        env = patch.dict("os.environ", {"LIFF_ID": "1-x", "LIFF_CHANNEL_ID": "1"})
        env.start()
        self.addCleanup(env.stop)

    def post(self, user):
        with patch("phone_calendar.routes.verify_id_token", return_value=user):
            return self.client.post("/liff/api/phone-calendar/test", headers={"Authorization": "Bearer t"})

    def test_page_wins_over_generic_liff_route(self):
        response = self.client.get("/liff/phone-calendar")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-liff-id="1-x"', response.get_data(as_text=True))
        with self.client.get("/liff/phone-calendar/page.js") as script:
            self.assertEqual(script.status_code, 200)

    def test_allowed_user_gets_file_at_least_five_minutes_later(self):
        data = self.post("Uok").get_json()
        self.assertEqual(data["at"], "08:06")
        response = self.client.get(data["path"])
        self.assertEqual(response.headers["Content-Type"], "text/calendar; charset=utf-8")
        self.assertIn("DTSTART:20261231T000600Z", response.get_data(as_text=True))
        self.now += timedelta(minutes=6)
        self.assertEqual(self.client.get(data["path"]).status_code, 410)

    def test_others_are_refused(self):
        self.assertEqual(self.post("Uno").status_code, 403)
        self.assertEqual(self.client.post("/liff/api/phone-calendar/test").status_code, 401)
        self.assertEqual(self.client.get("/liff/phone-calendar/bad.token/reminder.ics").status_code, 410)

    def test_command_only_for_allowed_private_chat(self):
        def event(text="測試行事曆", kind="user"):
            return SimpleNamespace(message=SimpleNamespace(text=text), source=SimpleNamespace(type=kind), reply_token="r")
        reply = Mock()
        self.assertFalse(self.module.handle_text(event(), "Uno", reply))
        self.assertFalse(self.module.handle_text(event(kind="group"), "Uok", reply))
        self.assertFalse(self.module.handle_text(event("你好"), "Uok", reply))
        reply.assert_not_called()
        self.assertTrue(self.module.handle_text(event(), "Uok", reply))
        self.assertIn("https://liff.line.me/1-x/phone-calendar", reply.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
