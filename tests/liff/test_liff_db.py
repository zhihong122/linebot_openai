"""LIFF 相關 SQL：只用可丟棄的 PostgreSQL（MED_TEST_DSN），每次建新 schema。"""
import os
import unittest
import uuid
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from liff import receipts
from medications import reminders
from tests.integration.test_image_role_integration import load_function

TZ = ZoneInfo("Asia/Taipei")
DSN = os.getenv("MED_TEST_DSN")


@unittest.skipUnless(DSN, "Set MED_TEST_DSN to a disposable PostgreSQL database")
class DbCase(unittest.TestCase):
    def setUp(self):
        import psycopg2
        self.psycopg2 = psycopg2
        self.schema = "liff_test_" + uuid.uuid4().hex
        self.db = psycopg2.connect(DSN)
        self.cur = self.db.cursor()
        self.cur.execute(f"CREATE SCHEMA {self.schema}; SET search_path TO {self.schema}")
        self.db.commit()
        self.addCleanup(self.cleanup)

    def connect(self):
        return self.psycopg2.connect(DSN, options=f"-c search_path={self.schema}")

    def cleanup(self):
        self.db.rollback()
        self.cur.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")
        self.db.commit()
        self.db.close()


class Receipts(DbCase):
    def test_consume_once_per_user_and_text(self):
        receipts.migrate(self.cur)
        first = receipts.create(self.cur, "U1", "我吃了晚餐的藥", "text", "晚餐藥物服藥紀錄已完成。")
        receipts.create(self.cur, "U1", "我想問這顆藥：脈優錠", "rag", "已選擇", {"medication_id": "m1"})
        self.assertIsNone(receipts.consume(self.cur, "U2", "我吃了晚餐的藥"))
        self.assertIsNone(receipts.consume(self.cur, "U1", "我吃了午餐的藥"))
        self.assertEqual(receipts.consume(self.cur, "U1", "我吃了晚餐的藥")["body"], "晚餐藥物服藥紀錄已完成。")
        self.assertIsNone(receipts.consume(self.cur, "U1", "我吃了晚餐的藥"))
        self.assertEqual(receipts.consume(self.cur, "U1", "我想問這顆藥：脈優錠")["payload"], {"medication_id": "m1"})
        self.assertFalse(receipts.cancel(self.cur, "U1", first["id"]))

    def test_expired_and_cancelled_are_ignored(self):
        receipts.migrate(self.cur)
        old = receipts.create(self.cur, "U1", "新增行程：領藥", "text", "ok")
        self.cur.execute("UPDATE liff_chat_receipts SET created_at=now()-interval '11 minutes' WHERE id=%s", (old["id"],))
        self.assertIsNone(receipts.consume(self.cur, "U1", "新增行程：領藥"))
        fresh = receipts.create(self.cur, "U1", "新增行程：領藥", "text", "ok")
        self.assertFalse(receipts.cancel(self.cur, "U2", fresh["id"]))
        self.assertFalse(receipts.cancel(self.cur, "U1", "not-a-uuid"))
        self.assertTrue(receipts.cancel(self.cur, "U1", fresh["id"]))
        self.assertIsNone(receipts.consume(self.cur, "U1", "新增行程：領藥"))


class TakenUndo(DbCase):
    def setUp(self):
        super().setUp()
        self.cur.execute("""
            CREATE TABLE medication_logs(id serial primary key,patient_id int,schedule_id int,
              medication_id int,scheduled_at timestamptz,status text,created_at timestamptz,
              updated_at timestamptz,taken_at timestamptz,reported_by int,note text,
              scheduled_local_date date generated always as ((scheduled_at at time zone 'Asia/Taipei')::date) stored)""")
        self.db.commit()
        self.now = datetime.now(TZ).replace(microsecond=0)
        meds = [
            dict(schedule_id=1, medication_id=10, schedule_time=time(20, 0), medication_name="A", status=None),
            dict(schedule_id=2, medication_id=11, schedule_time=time(20, 0), medication_name="B", status="taken"),
        ]
        ns = dict(
            get_db_connection=self.connect, reminders=reminders, datetime=datetime, timedelta=timedelta,
            TAIPEI_TZ=TZ, taipei_now=lambda: self.now,
            ELDER_MEAL_LABELS={"dinner": "晚餐藥物"},
            list_elder_today_medications=lambda patient_id, meal_slot=None: meds,
        )
        self.mark = load_function("mark_elder_meal_taken", ns)
        self.undo = load_function("undo_elder_meal_taken", ns)
        self.patient = {"patient_id": 7}
        # B 先前已由別人回報
        self.cur.execute("""INSERT INTO medication_logs(schedule_id,medication_id,patient_id,scheduled_at,status,taken_at,reported_by)
            VALUES (2,11,7,%s,'taken',%s,99)""", (datetime.combine(self.now.date(), time(20), tzinfo=TZ), self.now - timedelta(minutes=30)))
        self.db.commit()

    def rows(self):
        self.cur.execute("SELECT schedule_id,status,taken_at IS NOT NULL FROM medication_logs ORDER BY schedule_id")
        return self.cur.fetchall()

    def test_undo_reverts_only_this_action(self):
        result = self.mark(self.patient, "dinner", 5)
        self.assertEqual(result["updated_schedule_ids"], ["1"])
        self.assertEqual(self.rows(), [(1, "taken", True), (2, "taken", True)])
        # B 的 taken_at 是先前的時間，所以即使傳入 B 也不會被復原。
        self.assertEqual(self.undo(self.patient, ["1", "2"], result["taken_at"]), 1)
        self.assertEqual(self.rows(), [(1, "scheduled", False), (2, "taken", True)])

    def test_undo_refuses_other_timestamp_or_late(self):
        result = self.mark(self.patient, "dinner", 5)
        self.assertEqual(self.undo(self.patient, ["1"], result["taken_at"] - timedelta(seconds=1)), 0)
        self.now += timedelta(minutes=3)
        with self.assertRaises(RuntimeError):
            self.undo(self.patient, ["1"], result["taken_at"])
        self.assertEqual(self.rows()[0][1], "taken")


class ReminderSettings(DbCase):
    def setUp(self):
        super().setUp()
        self.cur.execute("""
        CREATE TABLE roles(id int,code text);
        CREATE TABLE app_users(id int,role_id int,line_user_id text,is_active boolean default true,display_name text);
        CREATE TABLE patients(id int,linked_user_id int,full_name text,is_active boolean default true);
        CREATE TABLE families(id int,is_active boolean);
        CREATE TABLE family_members(user_id int,family_id int,member_role text,is_active boolean);
        CREATE TABLE caregiver_patient_assignments(elder_user_id int,caregiver_user_id int,is_active boolean);
        CREATE TABLE medication_logs(id serial primary key,patient_id int,schedule_id int,scheduled_local_date date);
        INSERT INTO roles VALUES(1,'elderly'),(2,'family'),(3,'caregiver');
        INSERT INTO app_users VALUES(1,1,'E',true,'長者'),(2,2,'F',true,'女兒'),(3,3,'C',true,'Siti');
        INSERT INTO patients VALUES(7,1,'Test');
        INSERT INTO families VALUES(1,true);
        INSERT INTO family_members VALUES(1,1,'elderly',true),(2,1,'family',true);
        INSERT INTO caregiver_patient_assignments VALUES(1,3,true);
        """)
        self.cur.execute(Path(reminders.__file__).with_suffix(".sql").read_text(encoding="utf-8-sig"))
        self.db.commit()
        self.now = datetime(2026, 12, 17, 20, 0, tzinfo=reminders.TZ)
        self.person = {"patient_id": 7, "user_id": 1}

    def settings(self, change=None, line="E", person=None):
        with self.db:
            return reminders.liff_settings(self.cur, line, self.now, person=person or self.person, change=change)

    def test_enable_toggle_contacts_and_disable(self):
        self.assertEqual(self.settings(), {"available": True, "enabled": False, "contacts": []})
        state = self.settings({"enabled": True})
        self.assertTrue(state["enabled"])
        self.assertEqual(sorted(c["name"] for c in state["contacts"]), ["Siti", "女兒"])
        self.assertFalse(any(c["allowed"] for c in state["contacts"]))
        daughter = next(c for c in state["contacts"] if c["name"] == "女兒")
        state = self.settings({"contact": daughter["key"], "allow": True})
        self.assertEqual({c["name"]: c["allowed"] for c in state["contacts"]}, {"女兒": True, "Siti": False})
        self.assertEqual(self.settings({"contact": "forged", "allow": True})["contacts"], state["contacts"])
        self.assertFalse(self.settings({"enabled": False})["enabled"])

    def test_refuses_simulated_or_mismatched_person(self):
        self.assertFalse(self.settings(person={"simulated": True})["available"])
        self.assertFalse(self.settings(person={"patient_id": 8, "user_id": 1})["available"])
        self.assertFalse(self.settings(line="F")["available"])


if __name__ == "__main__":
    unittest.main()
