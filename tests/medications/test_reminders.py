"""Use a disposable PostgreSQL database only. All tables live in a fresh schema."""
import os
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs
from unittest.mock import patch

from medications import reminders as r


class PushTests(unittest.TestCase):
    @patch("medications.reminders.requests.post")
    @patch.dict(os.environ, CHANNEL_ACCESS_TOKEN="test")
    def test_retry_receipt(self, post):
        post.return_value.status_code = 409
        post.return_value.headers = {}
        self.assertFalse(r.push("fake", {}, "key"))
        post.return_value.headers["x-line-accepted-request-id"] = "ok"
        self.assertTrue(r.push("fake", {}, "key"))
        self.assertEqual(post.call_args.kwargs["headers"]["X-Line-Retry-Key"], "key")

    @patch("medications.reminders.requests.get")
    @patch.dict(os.environ, CHANNEL_ACCESS_TOKEN="test", LINE_QUOTA_RESERVE="40")
    def test_quota(self, get):
        def answer(kind, value, used):
            get.side_effect = lambda url, **_: unittest.mock.Mock(
                json=lambda: {"totalUsage": used} if url.endswith("consumption") else {"type": kind, "value": value})
        answer("limited", 200, 160)
        self.assertFalse(r.quota_low())
        answer("limited", 200, 161)
        self.assertTrue(r.quota_low())
        answer("none", None, 9999)
        self.assertFalse(r.quota_low())
        get.side_effect = r.requests.ConnectionError()
        self.assertFalse(r.quota_low())


@unittest.skipUnless(os.getenv("MED_TEST_DSN"), "Set MED_TEST_DSN to a disposable PostgreSQL database")
class Flow(unittest.TestCase):
    def setUp(self):
        import psycopg2
        self.db = psycopg2.connect(os.environ["MED_TEST_DSN"])
        self.cur = self.db.cursor()
        self.schema = "med_test_"+uuid.uuid4().hex
        self.addCleanup(self.cleanup)
        self.sql("CREATE SCHEMA "+self.schema+"; SET search_path TO "+self.schema)
        self.sql("""
        CREATE TABLE roles(id int,code text);
        CREATE TABLE app_users(id int,role_id int,line_user_id text,is_active boolean default true,display_name text,language_id int);
        CREATE TABLE languages(id int,code text);
        CREATE TABLE patients(id int,linked_user_id int,full_name text,is_active boolean default true);
        CREATE TABLE families(id int,is_active boolean);
        CREATE TABLE family_members(user_id int,family_id int,member_role text,is_active boolean);
        CREATE TABLE caregiver_patient_assignments(elder_user_id int,caregiver_user_id int,is_active boolean);
        CREATE TABLE medications(id int,patient_id int,medication_name text,start_date date,
            end_date date,is_active boolean default true);
        CREATE TABLE medication_schedules(id int,medication_id int,schedule_time time,
            starts_on date,ends_on date,is_active boolean default true,weekdays int[] default '{1,2,3,4,5,6,7}');
        CREATE TABLE medication_logs(id serial primary key,patient_id int,schedule_id int,
            medication_id int,scheduled_at timestamptz,status text,created_at timestamptz,
            updated_at timestamptz,taken_at timestamptz,reported_by int,note text,
            scheduled_local_date date generated always as ((scheduled_at at time zone 'Asia/Taipei')::date) stored);
        INSERT INTO roles VALUES(1,'elderly'),(2,'family'),(3,'caregiver');
        INSERT INTO app_users VALUES(1,1,'E'),(2,2,'F'),(3,3,'C'),(4,2,'X');
        UPDATE app_users SET display_name=line_user_id;
        INSERT INTO languages VALUES(1,'zh-TW'),(2,'en'),(3,'id');
        UPDATE app_users SET language_id=3 WHERE id=3;
        INSERT INTO patients VALUES(7,1,'Test');
        INSERT INTO families VALUES(1,true);
        INSERT INTO family_members VALUES(1,1,'elderly',true),(2,1,'family',true);
        INSERT INTO caregiver_patient_assignments VALUES(1,3,true);
        INSERT INTO medications VALUES(1,7,'A',NULL,NULL),(2,7,'B',NULL,NULL),(3,7,'D',NULL,'2026-12-13');
        INSERT INTO medication_schedules VALUES(1,1,'23:45'),(2,2,'23:45'),(3,3,'23:45'),(4,1,'23:55');
        """)
        self.db.commit()
        self.sql(Path(r.__file__).with_suffix(".sql").read_text(encoding="utf-8-sig"))
        self.now = datetime(2026, 12, 14, 23, 45, tzinfo=r.TZ)
        self.sent = []
        self.setting("開啟服藥提醒")

    def cleanup(self):
        self.db.rollback()
        self.sql("DROP SCHEMA IF EXISTS "+self.schema+" CASCADE")
        self.db.commit()
        self.db.close()

    def sql(self, q):
        self.cur.execute(q)

    def setting(self, cmd):
        with self.db:
            return r.settings(self.cur, "E", cmd, self.now-timedelta(minutes=1))

    def tick(self, minutes, ok=True):
        return r.run(self.db, lambda *args: self.sent.append(args) or ok,
                     lambda: self.now+timedelta(minutes=minutes))

    def no_caregiver(self):
        """沒有看護時，服藥時間到才會提醒長者。"""
        self.sql("UPDATE caregiver_patient_assignments SET is_active=false")

    def button(self, n=0):
        return parse_qs(self.sent[0][1]["quickReply"]["items"][n]["action"]["data"])

    def click(self, data, who="E", minutes=1):
        with self.db:
            return r.action(self.cur, who, data, self.now+timedelta(minutes=minutes))

    def test_exact_slot_and_owner(self):
        self.no_caregiver()
        self.tick(-1)
        self.assertFalse(self.sent)
        self.tick(0)
        self.tick(5)
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.click(self.button(), "X")[1])
        text, buttons = self.click(self.button())
        self.assertIn("・A", text)
        self.assertIn("・B", text)
        confirm = parse_qs(buttons[0][1])
        self.assertFalse(self.click(confirm, "F")[1])
        self.tick(10)
        self.assertIn("2 項", self.click(confirm, minutes=20)[0])
        self.assertFalse(self.click(confirm, minutes=21)[1])
        self.tick(30)
        self.sql("SELECT schedule_id,status FROM medication_logs ORDER BY 1")
        self.assertEqual(self.cur.fetchall(), [(1,"taken"),(2,"taken"),(4,"scheduled")])
        # 23:45 已確認，不再提醒也不通知家屬；另一則是 23:55 的首次提醒。
        self.assertEqual([x[0] for x in self.sent], ["E", "E"])

    def test_repeat_and_contacts_across_midnight(self):
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        for n in (0, 29, 30, 35, 59, 60, 65, 95):
            self.tick(n)
        # 0 分鐘：只有看護；30 分鐘：長者、看護、家屬各一次；之後不再送。
        self.assertEqual(self.sent[0][0], "C")
        self.assertEqual(sorted(x[0] for x in self.sent[1:]), ["C","E","F"])
        self.sql("SELECT DISTINCT status FROM medication_logs")
        self.assertEqual(self.cur.fetchall(), [("scheduled",)])

    def test_revoked_and_new_connections(self):
        # 通知對象跟著目前的綁定走：解除的人不再收到，新綁定的人不用授權就會收到。
        self.sql("UPDATE caregiver_patient_assignments SET is_active=false; UPDATE families SET is_active=false")
        self.sql("INSERT INTO families VALUES(2,true); INSERT INTO family_members VALUES(1,2,'elderly',true),(4,2,'family',true)")
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        self.tick(60)
        self.assertEqual(sorted(x[0] for x in self.sent if x[0] != "E"), ["X"])

    def test_nothing_after_the_30_minute_notice(self):
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        self.tick(30)
        count = len(self.sent)
        for n in (45, 60, 75, 89, 90):
            self.tick(n)
        self.assertEqual((count, len(self.sent)), (3, 3))

    def test_low_quota_keeps_only_the_30_minute_notice(self):
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        checks = []
        def tick(n, low):
            return r.run(self.db, lambda *args: self.sent.append(args) or True,
                         lambda: self.now+timedelta(minutes=n), lambda: checks.append(n) or low)
        self.assertEqual(tick(0, True)["held"], 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(tick(30, True)["held"], 0)
        self.assertEqual(sorted(x[0] for x in self.sent), ["C", "E", "F"])
        self.assertEqual(checks, [0])

    def test_held_reminder_is_sent_when_quota_returns(self):
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        send = lambda *args: self.sent.append(args) or True
        for n, low in ((0, True), (5, False), (10, False)):
            r.run(self.db, send, lambda: self.now+timedelta(minutes=n), lambda: low)
        self.assertEqual([x[0] for x in self.sent], ["C"])

    def test_retry_and_disable(self):
        self.no_caregiver()
        self.assertEqual(self.tick(0, False)["failed"], 1)
        self.tick(5)
        self.assertEqual(self.sent[0][2], self.sent[1][2])
        self.setting("關閉服藥提醒")
        self.tick(30)
        self.assertEqual([x[0] for x in self.sent], ["E", "E", "F"])
        # 本人提醒關了，舊的按鈕仍可用來回報。
        self.assertIn("・A", self.click(self.button())[0])

    def test_snooze(self):
        self.no_caregiver()
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        self.tick(0)
        self.click(self.button(1))
        self.tick(10)
        self.assertEqual(len(self.sent), 1)
        for n in (11,30,60):
            self.tick(n)
        self.assertEqual(sorted(x[0] for x in self.sent), ["E", "E", "F"])

    def test_caregiver_reminded_in_own_language(self):
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        with patch.dict(os.environ, {"LIFF_ID": "1-test"}):
            self.tick(0)
            self.tick(29)
            self.assertEqual([x[0] for x in self.sent], ["C"])
            self.tick(30)
            self.tick(35)
        texts = [x[1]["text"] for x in self.sent if x[0] == "C"]
        self.assertEqual(len(texts), 2)
        self.assertIn("mohon dicatat", texts[0])
        self.assertIn("jangan berikan lagi", texts[1])
        for text in texts:
            self.assertIn("/care/today?p=7", text)

    def test_no_later_reminder_once_recorded(self):
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        self.tick(0)
        self.sql("UPDATE medication_logs SET status='taken', reported_by=3")
        for n in (30, 60):
            self.tick(n)
        self.assertEqual([x[0] for x in self.sent], ["C"])

    def test_caregiver_reminded_even_if_elder_muted_or_snoozed(self):
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        self.setting("關閉服藥提醒")
        self.tick(30)
        self.assertEqual(sorted(x[0] for x in self.sent), ["C", "F"])

    def test_stale_confirmation(self):
        self.no_caregiver()
        self.tick(0)
        data = parse_qs(self.click(self.button())[1][0][1])
        self.sql("UPDATE medications SET is_active=false WHERE id=1")
        self.assertIn("・B", self.click(data)[0])
        self.sql("SELECT count(*) FROM medication_logs WHERE status='taken'")
        self.assertEqual(self.cur.fetchone()[0], 0)

    def test_contacts_are_always_notified(self):
        with self.db:
            text, buttons = r.settings(self.cur, "E", "通知對象", self.now)
        self.assertIn("C、F", text)
        self.assertIn("不能關閉", text)
        self.assertEqual(buttons, [])
        self.sql("DELETE FROM medication_schedules WHERE id=4")
        self.tick(60)
        self.assertEqual(sorted(x[0] for x in self.sent if x[0] != "E"), ["C", "F"])

    def test_worker_enrolls_every_elder(self):
        self.sql("DELETE FROM med_reminder_settings; DELETE FROM medication_schedules WHERE id=4")
        self.tick(-1)
        self.sql("SELECT patient, muted FROM med_reminder_settings")
        self.assertEqual(self.cur.fetchall(), [("7", False)])
        self.tick(60)
        self.assertEqual(sorted(x[0] for x in self.sent if x[0] != "E"), ["C", "F"])

    def test_disable_requires_confirmation(self):
        _, buttons = self.setting("確認關閉")
        self.assertEqual(buttons[0][1], "action=med_disable_yes")
        self.no_caregiver()
        self.tick(0)
        self.assertEqual(len(self.sent), 1)
        self.setting("關閉服藥提醒")
        self.tick(30)
        self.assertEqual([x[0] for x in self.sent], ["E", "F"])
        self.tick(60)
        # 23:45 和 23:55 各在滿 30 分鐘時通知家屬一次。
        self.assertEqual([x[0] for x in self.sent], ["E", "F", "F"])

    def test_resolved_owner(self):
        person = dict(user_id=1, patient_id=7)
        self.assertIn("23:45", r.dispatch(self.cur, "E", "服藥時間", self.now, person=person)[0])
        self.assertNotIn("23:45", r.dispatch(self.cur, "X", "服藥時間", self.now, person=person)[0])
        self.assertIn("已變更", r.dispatch(self.cur, "E", "關閉服藥提醒", self.now,
                                         person=dict(user_id=1, patient_id=8))[0])

    def test_simulated_timeline_and_no_real_writes(self):
        self.sql("""CREATE TABLE master_role_sessions(user_id int, test_patient_id int,
                     active boolean, disabled boolean);
                    INSERT INTO master_role_sessions VALUES(1,7,true,false);
                    UPDATE patients SET linked_user_id=NULL;
                    INSERT INTO patients VALUES(8,1,'Other')""")
        person = dict(user_id=1, patient_id=7, simulated=True)
        def call(command):
            return r.dispatch(self.cur, "E", command, self.now, person=person)[0]
        self.assertIn("23:45", call("服藥時間"))
        self.assertIn("模擬", call("開啟服藥提醒"))
        self.sql("SELECT patient FROM med_reminder_settings")
        self.assertEqual(self.cur.fetchall(), [("7",)])
        self.sql("UPDATE master_role_sessions SET active=false")
        self.assertNotIn("23:45", call("服藥時間"))

    def test_timeline_without_reminder_tables(self):
        self.sql("DROP TABLE med_reminder_worker,med_reminder_settings")
        self.sql("UPDATE medications SET medication_name='PRIVATE_NAME'")
        text, buttons = r.dispatch(self.cur, "E", "服藥時間", self.now-timedelta(hours=1))
        self.assertIn("下一個時段：今天 23:45", text)
        self.assertIn("未到時間 2 項", text)
        self.assertNotIn("PRIVATE_NAME", text)
        self.assertIn(("今日全部", "action=elder_today_all"), buttons)
        self.assertIn("尚未就緒", r.dispatch(self.cur, "E", "開啟服藥提醒", self.now)[0])
        self.assertNotIn("23:45", r.dispatch(self.cur, "X", "服藥時間", self.now)[0])

    def test_timeline_after_confirmation_and_midnight(self):
        self.tick(0)
        self.sql("UPDATE medication_logs SET status='taken' WHERE schedule_id=1")
        text, _ = r.timeline(self.cur, "E", self.now+timedelta(minutes=3))
        self.assertIn("下一個時段：今天 23:55", text)
        self.assertIn("已服 1 項、尚未回報 1 項", text)
        text, _ = r.timeline(self.cur, "E", self.now+timedelta(minutes=14))
        self.assertIn("下一個時段：12/15 23:45", text)
        self.sql("UPDATE medication_schedules SET is_active=false")
        self.assertIn("今天沒有服藥排程", r.timeline(self.cur, "E", self.now)[0])

    def test_worker_status_and_opt_out(self):
        self.assertIn("尚未確認", r.worker_status(self.cur, self.now))
        self.tick(0, False)
        self.assertIn("失敗", r.worker_status(self.cur, self.now))
        self.tick(5)
        self.assertIn("最近執行", r.worker_status(self.cur, self.now+timedelta(minutes=6)))
        self.assertIn("尚未確認", r.worker_status(self.cur, self.now+timedelta(minutes=21)))
        self.sql("DROP TABLE med_reminder_worker")
        self.assertIn("已關閉", r.dispatch(self.cur, "E", "關閉服藥提醒", self.now)[0])
        self.assertIn("尚未確認", r.dispatch(self.cur, "E", "開啟服藥提醒", self.now)[0])


class MenuTest(unittest.TestCase):
    def test_regular_user_routes(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from tests.integration.test_image_role_integration import load_function
        route = Mock()
        env = dict(get_user_id=lambda event: "E", get_user=lambda uid: {"role": "elderly"},
                   reminders=r, reply_med_reminder=route, parse_qs=parse_qs,
                   master_roles=SimpleNamespace(handle_text=lambda e: False),
                   phone_calendar=SimpleNamespace(handle_text=lambda e, uid, reply: False), reply_text=Mock(),
                   handle_liff_receipt=lambda event, user_id: False)
        text = load_function("handle_text_message", env)
        postback = load_function("handle_postback", env)
        event = SimpleNamespace(source=SimpleNamespace(type="user"), message=SimpleNamespace(text="服藥時間"),
                                postback=SimpleNamespace(data="action=med_times"), reply_token="test")
        text(event)
        route.assert_called_with(event, command="服藥時間")
        postback(event)
        route.assert_called_with(event, command="服藥時間", data={"action":["med_times"]})
        event.source.type = "group"
        reply = Mock()
        load_function("reply_med_reminder", dict(reply_text=reply))(event, command="服藥時間")
        reply.assert_called_once()

    def test_medication_png_navigation(self):
        import importlib.util
        import sys
        from unittest.mock import Mock
        spec = importlib.util.spec_from_file_location(
            "Richmenu.menu_test", Path(__file__).resolve().parents[2]/"Richmenu"/"patient_richmenu.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"Richmenu.richmenu_common": Mock()}):
            spec.loader.exec_module(module)
        menus = module.MENU_DEFINITIONS
        self.assertEqual(menus["my_medication"]["image"], "elder_my_medication_menu.png")
        self.assertEqual(menus["med_manage"]["image"], "elder_med_manage.png")
        first = menus["my_medication"]["menu"]["areas"]
        second = menus["med_manage"]["menu"]["areas"]
        self.assertEqual(first[4]["action"]["richMenuAliasId"], menus["med_manage"]["alias"])
        self.assertEqual(second[5]["action"]["richMenuAliasId"], menus["my_medication"]["alias"])
        self.assertEqual([x["action"]["data"] for x in second[:5]], [
            "action=med_times", "action=med_enable", "action=med_disable",
            "action=elder_medicine_stop", "action=med_contacts"])
        for areas in (first,second):
            self.assertEqual(len(areas), 6)
            for i,a in enumerate(areas):
                self.assertEqual(a["bounds"]["y"], 244 if i<3 else 925)
