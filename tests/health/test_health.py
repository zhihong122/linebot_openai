"""健康資料與就診時間線。單元測試離線執行；資料庫測試需 HEALTH_TEST_DSN（可清空的測試庫，只放合成資料）。"""
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from Health_Adapter import health_store as hs
from Health_Adapter import timeline as tl
from Health_Adapter.Google_Health_Adapter import google_health as gh

NOW = datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc)
PID = uuid.uuid4()


class Normalize(unittest.TestCase):
    def test_aliases_and_units(self):
        self.assertEqual(hs.normalize_metric("HKQuantityTypeIdentifierHeartRate"), "heart_rate")
        self.assertEqual(hs.normalize_metric("step_count"), "steps")
        with self.assertRaises(hs.HealthDataError):
            hs.normalize_metric("anything_else")

    def test_spo2_fraction_becomes_percent(self):
        self.assertEqual(hs.parse_value("spo2", 0.97), Decimal("97.00"))
        self.assertEqual(hs.parse_value("spo2", "97"), Decimal("97"))

    def test_rejects_out_of_range_and_non_numbers(self):
        for metric, value in [("heart_rate", 400), ("heart_rate", True), ("spo2", "NaN"),
                              ("heart_rate", "abc")]:
            with self.assertRaises(hs.HealthDataError):
                hs.parse_value(metric, value)

    def test_time_rules(self):
        naive = hs.parse_time("2026-12-16T08:00:00", now=NOW)
        self.assertEqual(naive, datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc))
        with self.assertRaises(hs.HealthDataError):
            hs.parse_time("2026-12-16T05:00:00Z", now=NOW)
        with self.assertRaises(hs.HealthDataError):
            hs.parse_time("yesterday", now=NOW)

    def test_dedupe_key_stable(self):
        a = hs.make_record(PID, "apple_healthkit", "heart_rate", 70, "2026-12-16T01:00:00Z", now=NOW)
        b = hs.make_record(PID, "apple_healthkit", "heartrate", 75, "2026-12-16T09:00:00+08:00", now=NOW)
        self.assertEqual(a["dedupe_key"], b["dedupe_key"])


def m(metric_points, source="apple_healthkit"):
    return [(at, float(v), source) for at, v in metric_points]


class Timeline(unittest.TestCase):
    def data(self):
        t0 = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)  # 台灣 08:00
        heart = [(t0 - timedelta(minutes=30), 70), (t0 + timedelta(minutes=60), 60),
                 (t0 + timedelta(minutes=62), 56), (t0 + timedelta(hours=5), 90)]
        return t0, {
            "name": "<b>王</b>",
            "doses": [
                {"scheduled_at": t0, "taken_at": t0 + timedelta(seconds=20), "status": "taken", "medication": "A"},
                {"scheduled_at": t0, "taken_at": t0 + timedelta(seconds=40), "status": "taken", "medication": "B"},
                {"scheduled_at": t0 + timedelta(hours=12), "taken_at": None, "status": "missed", "medication": "A"},
                {"scheduled_at": t0 + timedelta(hours=20), "taken_at": None, "status": "scheduled", "medication": "A"},
            ],
            "symptoms": [{"at": t0 + timedelta(hours=1), "type": "頭暈", "severity": "moderate",
                          "description": "<script>alert(1)</script>"}],
            "measurements": {
                "heart_rate": m(heart),
                "spo2": m([(t0 + timedelta(hours=3), 93), (t0 + timedelta(hours=6), 90)]),
                "bp_systolic": m([(t0 + timedelta(hours=2), 100)]),
                "bp_diastolic": m([(t0 + timedelta(hours=2), 60)]),
            },
        }

    def test_windows(self):
        t0, data = self.data()
        report = tl.build(data, t0 - timedelta(days=1), t0 + timedelta(days=1))
        self.assertEqual(len(report["events"]), 1)
        row = report["rows"][0]
        self.assertEqual(row["medications"], ["A", "B"])
        self.assertEqual(row["hr_before"], 70)
        self.assertEqual((row["hr_after_min"], row["hr_after_max"]), (56, 60))
        self.assertEqual(row["spo2_after_min"], 93)
        self.assertEqual([s["type"] for s in row["symptoms"]], ["頭暈"])
        self.assertEqual(row["pressures"][0]["systolic"], 100)
        # 08:00 有登記、20:00 漏服、隔天 04:00 沒有紀錄；同時段兩種藥只算一次。
        self.assertEqual((report["registered"], report["expected"]), (1, 3))
        cells = {(day.day, row["slot"]): mark for row in report["grid"]["rows"]
                 for day, mark in zip(report["grid"]["days"], row["cells"]) if mark}
        self.assertEqual(cells, {(15, "breakfast"): "given", (15, "dinner"): "missed", (16, "breakfast"): "none"})

    def test_refusals_are_not_symptoms(self):
        t0, data = self.data()
        data["symptoms"].append({"at": t0 + timedelta(hours=2), "type": "拒絕服藥", "severity": "moderate", "description": "", "by": "看護 A"})
        report = tl.build(data, t0 - timedelta(days=1), t0 + timedelta(days=1))
        self.assertEqual([s["type"] for s in report["symptoms"]], ["頭暈"])
        self.assertEqual([s["type"] for s in report["refusals"]], ["拒絕服藥"])
        self.assertEqual([s["type"] for s in report["rows"][0]["symptoms"]], ["頭暈"])

    def test_period_starts_at_taipei_midnight(self):
        start, end = tl.period(7, NOW)
        self.assertEqual((start.isoformat(), end), ("2026-12-10T00:00:00+08:00", NOW))

    def test_pdf_has_chinese_text(self):
        from Health_Adapter.timeline_pdf import render_pdf
        t0, data = self.data()
        for days in (1, 29):
            body = render_pdf(tl.build(data, t0 - timedelta(days=days), t0 + timedelta(days=1)), NOW)
            self.assertTrue(body.startswith(b"%PDF"))
            self.assertIn(b"NotoSansTC", body)
            self.assertLess(len(body), 400_000)

    def test_render_escapes(self):
        t0, data = self.data()
        page = tl.render(tl.build(data, t0 - timedelta(days=1), t0 + timedelta(days=1)), NOW)
        self.assertNotIn("<script>", page)
        self.assertNotIn("<b>王</b>", page)
        self.assertIn("&lt;b&gt;", page)
        self.assertIn("不代表藥物與症狀之間有因果關係", page)
        self.assertIn("服藥登記：1／3 次", page)
        self.assertIn("漏服", page)
        self.assertNotIn("下載 PDF", page)

    def test_empty(self):
        page = tl.render(tl.build({"name": "X", "doses": [], "symptoms": [], "measurements": {}},
                                  NOW - timedelta(days=7), NOW), NOW)
        self.assertIn("沒有已登記的服藥紀錄", page)
        self.assertIn("沒有服藥排程或登記紀錄", page)
        self.assertIn("這段期間沒有心率資料", page)


class GoogleNormalizers(unittest.TestCase):
    def test_heart_rate_rollup(self):
        rows = gh.heart_rate_records([
            {"startTime": "2026-12-15T00:00:00Z", "endTime": "2026-12-15T00:05:00Z",
             "heartRate": {"beatsPerMinuteAvg": 71.26, "beatsPerMinuteMin": 65, "beatsPerMinuteMax": 80}},
            {"startTime": "2026-12-15T00:05:00Z", "endTime": "2026-12-15T00:10:00Z"},
        ], PID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["value"], Decimal("71.3"))
        self.assertEqual(rows[0]["raw_data"]["min"], 65)

    def test_spo2(self):
        rows = gh.spo2_records([{"name": "users/me/dataTypes/oxygen-saturation/dataPoints/x",
                                 "oxygenSaturation": {"sampleTime": {"physicalTime": "2026-12-15T03:00:00Z"},
                                                      "percentage": 98.2}}], PID)
        self.assertEqual(rows[0]["value"], Decimal("98.2"))
        with self.assertRaises(gh.HealthError):
            gh.spo2_records([{"oxygenSaturation": {"percentage": 98}}], PID)


@unittest.skipUnless(os.getenv("HEALTH_TEST_DSN"), "Set HEALTH_TEST_DSN to a disposable PostgreSQL database")
class Database(unittest.TestCase):
    def setUp(self):
        import psycopg2
        from psycopg2.extras import register_uuid
        register_uuid()
        self.schema = "health_test_" + uuid.uuid4().hex
        self.connect = lambda: self._connect(psycopg2)
        db = self.connect()
        with db, db.cursor() as cur:
            cur.execute(f"""
            CREATE SCHEMA {self.schema}; SET search_path TO {self.schema};
            CREATE TABLE roles(id int primary key, code text);
            CREATE TABLE app_users(id uuid primary key, display_name text, is_active boolean default true, role_id int);
            CREATE TABLE medication_schedules(id uuid primary key, meal_slot text);
            CREATE TABLE patients(id uuid primary key, linked_user_id uuid references app_users(id),
                full_name text, is_active boolean default true, updated_at timestamptz,
                health_api_key text);
            CREATE TABLE medications(id uuid primary key, medication_name text);
            CREATE TABLE medication_logs(id serial primary key, patient_id uuid, medication_id uuid,
                scheduled_at timestamptz, taken_at timestamptz, status text, schedule_id uuid, reported_by uuid);
            CREATE TABLE abnormal_reports(id serial primary key, patient_id uuid, report_type text,
                severity text, description text, occurred_at timestamptz, is_active boolean default true, reported_by uuid);
            """)
            self.user, self.patient, self.med = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            cur.execute("INSERT INTO app_users VALUES (%s,'長者A')", (self.user,))
            cur.execute("INSERT INTO patients(id,linked_user_id,full_name,health_api_key) VALUES (%s,%s,'長者A','legacy-key')",
                        (self.patient, self.user))
            cur.execute("INSERT INTO medications VALUES (%s,'測試藥')", (self.med,))
        db.close()
        self.addCleanup(self.cleanup)

    def _connect(self, psycopg2):
        db = psycopg2.connect(os.environ["HEALTH_TEST_DSN"])
        with db.cursor() as cur:
            cur.execute(f"SET search_path TO {self.schema}")
        db.commit()
        return db

    def cleanup(self):
        db = self.connect()
        with db, db.cursor() as cur:
            cur.execute(f"DROP SCHEMA {self.schema} CASCADE")
        db.close()

    def migrate(self):
        db = self.connect()
        with db, db.cursor() as cur:
            hs.migrate(cur)
            hs.migrate(cur)  # 冪等
        db.close()

    def app(self):
        from flask import Flask
        from Health_Adapter.Apple_Health_Adapter.apple_health import register_apple_health
        app = Flask(__name__)
        register_apple_health(app, self.connect)
        tl.register_timeline(app, self.connect)
        return app.test_client()

    def test_legacy_key_hashed_and_uploads(self):
        self.migrate()
        db = self.connect()
        with db.cursor() as cur:
            cur.execute("SELECT health_api_key, health_api_key_hash FROM patients")
            plain, hashed = cur.fetchone()
        db.close()
        self.assertIsNone(plain)
        self.assertEqual(hashed, hs.hash_secret("legacy-key"))

        client = self.app()
        self.assertEqual(client.post("/api/health/apple/batch", json={"records": []}).status_code, 401)
        self.assertEqual(client.post("/api/health/apple/batch", json={"records": []},
                                     headers={"X-Health-API-Key": "wrong"}).status_code, 401)
        at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        body = {"records": [
            {"metric": "heart_rate", "value": 72, "measured_at": at, "id": "s1"},
            {"metric": "heart_rate", "value": 74, "measured_at": at, "id": "s1"},  # 重送同一筆
            {"metric": "oxygen_saturation", "value": 0.95, "measured_at": at},
            {"metric": "unknown", "value": 1, "measured_at": at},
            {"metric": "heart_rate", "value": 900, "measured_at": at},
        ]}
        response = client.post("/api/health/apple/batch", json=body,
                               headers={"X-Health-API-Key": "legacy-key"})
        result = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual((result["saved"], result["failed"]), (3, 2))
        self.assertNotIn("detail", result)
        single = client.post("/api/health/apple", json={"metric": "heart_rate", "value": "x",
                                                         "measured_at": at},
                             headers={"X-Health-API-Key": "legacy-key"})
        self.assertEqual(single.status_code, 400)
        db = self.connect()
        with db.cursor() as cur:
            cur.execute("SELECT metric, value FROM health_measurements ORDER BY metric")
            rows = [(r[0], float(r[1])) for r in cur.fetchall()]
        db.close()
        self.assertEqual(rows, [("heart_rate", 74.0), ("spo2", 95.0)])

    def test_healthwear_unified_json_array(self):
        self.migrate()
        client = self.app()
        at = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        base = {"deviceName": "Apple Watch", "manufacturer": "Apple Inc.", "model": "Watch"}
        records = [dict(base, id=f"id-{n}", metric=m, value=v, unit=u, startDate=at)
                   for n, (m, v, u) in enumerate([
                       ("heart_rate", 71, "bpm"), ("restingHeartRate", 71, "bpm"), ("hrv", 56.5, "ms"),
                       ("blood_oxygen", 95.0, "%"), ("respiratory_rate", 14.5, "次/min"),
                       ("wrist_temperature", 35.02, "°C"), ("steps", 6, "步"),
                       ("active_energy", 0.0, "kcal"), ("vo2Max", 32.5, "mL/kg/min")])]
        for path in ("/api/health/apple/batch", "/api/health/apple"):
            response = client.post(path, json=records, headers={"X-Health-API-Key": "legacy-key"})
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json()["saved"], 9, response.get_json())
        db = self.connect()
        with db.cursor() as cur:
            cur.execute("SELECT count(*), count(DISTINCT metric), min(device_manufacturer) FROM health_measurements")
            self.assertEqual(cur.fetchone(), (9, 9, "Apple Inc."))
        db.close()

    def test_new_key_replaces_old_and_timeline_link(self):
        self.migrate()
        db = self.connect()
        with db, db.cursor() as cur:
            key = hs.issue_api_key(cur, self.patient)
            self.assertEqual(hs.patient_for_api_key(cur, key), self.patient)
            self.assertIsNone(hs.patient_for_api_key(cur, "legacy-key"))
            now = datetime.now(timezone.utc)
            cur.execute("INSERT INTO medication_logs(patient_id,medication_id,scheduled_at,taken_at,status) "
                        "VALUES (%s,%s,%s,%s,'taken')", (self.patient, self.med, now - timedelta(hours=3),
                                                          now - timedelta(hours=3)))
            hs.save_records(cur, [
                hs.make_record(self.patient, "apple_healthkit", metric, value, now - timedelta(hours=2))
                for metric, value in [("HKQuantityTypeIdentifierBloodPressureSystolic", 128),
                                      ("HKQuantityTypeIdentifierBloodPressureDiastolic", 82)]])
            token = tl.create_link(cur, self.patient, self.user)
            expired = tl.create_link(cur, self.patient, self.user, hours=-1, pdf=True)
            family = tl.create_link(cur, self.patient, self.user, days=30, pdf=True)
        db.close()
        client = self.app()
        page = client.get(f"/health/timeline/{token}")
        text = page.get_data(as_text=True)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        self.assertIn("測試藥", text)
        self.assertIn("128/82", text)
        self.assertEqual(client.get(f"/health/timeline/{expired}").status_code, 404)
        self.assertEqual(client.get("/health/timeline/short").status_code, 404)
        # PDF 只有家屬的連結能下載。
        for bad in (token, expired, "short"):
            self.assertEqual(client.get(f"/health/timeline/{bad}/report.pdf").status_code, 404)
        self.assertNotIn("report.pdf", text)
        self.assertIn("report.pdf", client.get(f"/health/timeline/{family}").get_data(as_text=True))
        pdf = client.get(f"/health/timeline/{family}/report.pdf")
        self.assertEqual((pdf.status_code, pdf.headers["Content-Type"], pdf.headers["Cache-Control"]), (200, "application/pdf", "no-store"))
        self.assertTrue(pdf.data.startswith(b"%PDF"))

    def test_google_sync_writes_measurements(self):
        from pathlib import Path
        from flask import Flask
        from cryptography.fernet import Fernet
        self.migrate()
        db = self.connect()
        with db, db.cursor() as cur:
            sql = Path(gh.__file__).with_name("google_health_schema.sql").read_text()
            cur.execute(sql.replace("BEGIN;", "").replace("COMMIT;", ""))
        db.close()
        env = {"GOOGLE_HEALTH_PUBLIC_URL": "https://example.test", "GOOGLE_HEALTH_CLIENT_ID": "id",
               "GOOGLE_HEALTH_CLIENT_SECRET": "secret", "GOOGLE_HEALTH_TOKEN_KEY": Fernet.generate_key().decode()}
        with patch.dict(os.environ, env):
            google = gh.GoogleHealth(Flask(__name__), self.connect)
        db = self.connect()
        with db, db.cursor() as cur:
            cur.execute("""INSERT INTO google_health_accounts VALUES (%s,'h1',%s,%s,now()+interval '1 hour',%s)""",
                        (self.user, google.encrypt("r"), google.encrypt("a"), " ".join(gh.SCOPES)))
        db.close()
        calls = []

        def fake_get(path, token, params=None, body=None):
            calls.append((path, params, body))
            if "steps" in path:
                return {"dataPoints": [{"steps": {"count": "120", "interval": {
                    "startTime": "2026-12-15T00:00:00Z", "endTime": "2026-12-15T00:01:00Z"}}}]}
            if "oxygen" in path:
                return {"dataPoints": [{"name": "p1", "oxygenSaturation": {
                    "sampleTime": {"physicalTime": "2026-12-15T03:00:00Z"}, "percentage": 97}}]}
            return {"rollupDataPoints": [{"startTime": "2026-12-15T00:00:00Z", "endTime": "2026-12-15T00:05:00Z",
                                          "heartRate": {"beatsPerMinuteAvg": 70, "beatsPerMinuteMin": 60,
                                                        "beatsPerMinuteMax": 80}}]}

        google.get = fake_get
        self.assertIn("心率（5 分鐘平均） 1 筆", google.sync(self.user))
        google.sync(self.user)  # 重複同步不會重複寫入
        self.assertIn("oxygen_saturation.sample_time.physical_time >=", calls[1][1]["filter"])
        self.assertEqual(calls[2][2]["windowSize"], "300s")
        db = self.connect()
        with db.cursor() as cur:
            cur.execute("SELECT metric, count(*) FROM health_measurements GROUP BY metric ORDER BY metric")
            self.assertEqual(cur.fetchall(), [("heart_rate", 1), ("spo2", 1), ("steps", 1)])
        db.close()
        with patch.object(gh.requests, "post") as post:
            post.return_value.status_code = 200
            self.assertIn("同步來的健康資料", google.disconnect(self.user))
        db = self.connect()
        with db.cursor() as cur:
            cur.execute("SELECT count(*) FROM health_measurements")
            self.assertEqual(cur.fetchone()[0], 0)
        db.close()


if __name__ == "__main__":
    unittest.main()
