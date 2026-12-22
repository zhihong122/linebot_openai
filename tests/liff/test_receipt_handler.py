"""app.py 的 handle_liff_receipt：聊天室回條觸發藥袋辨識（假資料、不連 LINE）。"""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from tests.integration.test_image_role_integration import load_function


class PhotoReceipt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.photo = os.path.join(self.tmp, "liff_a.jpg")
        open(self.photo, "wb").write(b"\xff\xd8\xff")
        self.found = {"kind": "photo", "body": "", "payload": {"image_path": self.photo, "patient_id": "7"}}
        self.ns = dict(
            os=os, time=SimpleNamespace(perf_counter=lambda: 0.0), sys=Mock(), TMP_DIR=self.tmp,
            is_private_chat=lambda event: True, get_db_connection=MagicMock(),
            liff_receipts=SimpleNamespace(consume=lambda cur, uid, text: self.found),
            get_elder_patient_by_line_user_id=lambda uid: {"patient_id": 7, "user_id": 1},
            create_elder_scan=Mock(return_value=99), clear_operation_state=Mock(),
            start_medication_scan_reply=Mock(), reply_text=Mock(), app=SimpleNamespace(logger=Mock()),
        )
        load_function("handle_liff_receipt", self.ns)
        self.event = SimpleNamespace(message=SimpleNamespace(text="我拍好藥袋了", id="m1"), reply_token="r")

    def test_starts_scan_with_uploaded_photo(self):
        self.assertTrue(self.ns["handle_liff_receipt"](self.event, "U"))
        self.ns["create_elder_scan"].assert_called_once_with({"patient_id": 7, "user_id": 1}, "m1", os.path.realpath(self.photo))
        self.assertEqual(self.ns["start_medication_scan_reply"].call_args.args[1], 99)

    def test_rejects_path_outside_tmp_or_other_patient(self):
        for payload in ({"image_path": "/etc/passwd", "patient_id": "7"},
                        {"image_path": self.photo, "patient_id": "8"},
                        {"image_path": os.path.join(self.tmp, "missing.jpg"), "patient_id": "7"}):
            self.found["payload"] = payload
            self.assertTrue(self.ns["handle_liff_receipt"](self.event, "U"))
        self.ns["create_elder_scan"].assert_not_called()
        self.assertEqual(self.ns["reply_text"].call_count, 3)


if __name__ == "__main__":
    unittest.main()
