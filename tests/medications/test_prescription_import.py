import json
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from medications.medication_analyzer import PRESCRIPTION_SEPARATOR, split_prescription_output
from medications.prescription_import import import_prescription
from tests.integration.test_image_role_integration import load_function


class PrescriptionImportTests(unittest.TestCase):
    today = date(2026, 11, 29)

    def setUp(self):
        self.facts = {
            "patient_name": "王 小明", "prescribed_on": "民國115年11月27日",
            "medications": [{
                "name": "Example", "strength": "5 mg", "instructions": "每日早餐服用",
                "dose": "1 錠", "total_quantity": "7 錠", "course_days": 7, "daily": True,
                "as_needed": False, "times_per_day": 1, "times": ["breakfast"],
            }],
        }
        self.cursor = Mock()

    def test_ocr_metadata_stays_out_of_visible_result(self):
        output = "辨識結果" + PRESCRIPTION_SEPARATOR + json.dumps(self.facts)
        self.assertEqual(split_prescription_output(output), ("辨識結果", self.facts))
        self.assertEqual(split_prescription_output(output[:-2]), ("辨識結果", None))
        self.assertEqual(split_prescription_output("舊格式"), ("舊格式", None))

    def test_creates_records_for_scan_patient_and_inclusive_course(self):
        self.cursor.fetchone.side_effect = [("patient", "王小明"), None, ("med",)]
        summary = import_prescription(self.cursor, "scan", self.facts, self.today)
        self.assertEqual((summary["added"], summary["scheduled"]), (1, 1))
        calls = self.cursor.execute.call_args_list
        self.assertEqual(calls[0].args[1], ("scan",))
        self.assertEqual(calls[2].args[1][0], "patient")
        self.assertEqual(calls[2].args[1][-3:], (Decimal("7"), Decimal("1"), "錠"))
        self.assertEqual(calls[3].args[1], (
            "med", time(8), "breakfast", "1 錠", date(2026, 11, 27),
            date(2026, 12, 3), [1, 2, 3, 4, 5, 6, 7],
        ))

    def test_rejects_future_or_unreadable_prescription_dates(self):
        for value, expected in [
            ("2026-11-30", "future_prescription"),
            ("11/29", "missing_identity"), ("2026-02-29", "missing_identity"),
        ]:
            with self.subTest(value=value):
                self.facts["prescribed_on"] = value
                self.assertEqual(import_prescription(self.cursor, "scan", self.facts, self.today)["status"], expected)
        self.cursor.execute.assert_not_called()

    def test_older_prescription_imports_only_medications_still_in_course(self):
        item = self.facts["medications"][0]
        self.facts.update(prescribed_on="2026-11-20", medications=[
            dict(item, name="Last day", course_days=10),
            dict(item, name="Expired", course_days=9),
            dict(item, name="Unknown", course_days=None),
            dict(item, name="Explicit", course_days=None, course_ends_on="2026-12-03"),
            dict(item, name="Conflicting dates", course_days=10, course_ends_on="2026-12-03"),
        ])
        self.cursor.fetchone.side_effect = [("patient", "王小明"), None, ("med1",), None, ("med2",)]
        summary = import_prescription(self.cursor, "scan", self.facts, self.today)
        self.assertEqual((summary["added"], summary["expired"], summary["unknown_course"]), (2, 1, 2))
        writes = [call.args[1] for call in self.cursor.execute.call_args_list
                  if "INSERT INTO medications" in call.args[0]]
        self.assertEqual([(row[1], row[6]) for row in writes], [
            ("Last day", self.today), ("Explicit", date(2026, 12, 3)),
        ])

    def test_rejects_wrong_name_for_bound_patient(self):
        self.cursor.fetchone.return_value = ("patient", "王小美")
        self.assertEqual(import_prescription(self.cursor, "scan", self.facts, self.today)["status"], "name_mismatch")
        self.cursor.execute.assert_called_once()

    def test_uploader_confirmation_replaces_name_check(self):
        for printed in ("王大明", None):
            with self.subTest(printed=printed):
                self.facts["patient_name"] = printed
                self.cursor.fetchone.side_effect = [("patient", "王小明"), None, ("med",)]
                summary = import_prescription(self.cursor, "scan", self.facts, self.today, name_confirmed=True)
                self.assertEqual((summary["status"], summary["added"]), ("processed", 1))

    def test_does_not_reinsert_existing_medication(self):
        self.cursor.fetchone.side_effect = [("patient", "王小明"), ("existing",)]
        summary = import_prescription(self.cursor, "scan", self.facts, self.today)
        self.assertEqual((summary["added"], summary["duplicates"]), (0, 1))
        self.assertEqual(self.cursor.execute.call_count, 2)

    def test_as_needed_or_incomplete_timing_only_creates_medication(self):
        for changes in ({"as_needed": True}, {"times": []}):
            with self.subTest(changes=changes):
                cursor = Mock()
                cursor.fetchone.side_effect = [("patient", "王小明"), None, ("med",)]
                facts = dict(self.facts, medications=[dict(self.facts["medications"][0], **changes)])
                summary = import_prescription(cursor, "scan", facts, self.today)
                self.assertEqual((summary["added"], summary["scheduled"], summary["unscheduled"]), (1, 0, 1))
                self.assertEqual(cursor.execute.call_count, 3)

    def test_failed_import_rolls_back_and_retains_scan_result(self):
        self.cursor.fetchone.return_value = (None,)
        connection = Mock()
        connection.cursor.return_value = self.cursor
        save = load_function("save_medication_scan_analysis", {
            "get_db_connection": lambda: connection, "json": json,
            "taipei_now": lambda: datetime(2026, 11, 29),
            "app": SimpleNamespace(logger=Mock()),
            "import_prescription": Mock(side_effect=RuntimeError("write failed")),
        })
        result = {"display_text": "辨識結果", "prescription": self.facts}
        save("scan", result=result)
        self.cursor.execute.assert_any_call("ROLLBACK TO SAVEPOINT prescription_import")
        self.assertEqual(result["prescription_import"], {"status": "failed"})
        self.assertEqual(json.loads(self.cursor.execute.call_args.args[1][1]), result)
        connection.commit.assert_called_once()

    def test_elapsed_schedule_and_reported_balance_are_independent(self):
        namespace = dict(Decimal=Decimal, InvalidOperation=InvalidOperation, math=math)
        load_function("_to_decimal", namespace)
        inventory = load_function("_medication_inventory_values", namespace)
        row = dict(total_quantity=Decimal("7"), dose_per_time=Decimal("1"), times_per_day=1,
                   elapsed_schedule_slots=2, consumed_quantity=0)
        balance = inventory(row, self.today)
        self.assertEqual(balance["planned_remaining"], Decimal("5"))
        self.assertEqual(balance["recorded_remaining"], Decimal("7"))
        row.update(elapsed_schedule_slots=3, consumed_quantity=1)
        balance = inventory(row, self.today)
        self.assertEqual(balance["planned_remaining"], Decimal("4"))
        self.assertEqual(balance["recorded_remaining"], Decimal("6"))
