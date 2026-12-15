import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from medications import medication_pick
from tests.integration.test_image_role_integration import load_function

DSN = os.getenv("MED_TEST_DSN")
IDENTITY = {"status": "ambiguous", "outcome": "pick", "candidate_ids": [10, 20],
            "candidates": [{"drug_id": 10, "name_zh": "炎立消膜衣錠100毫克"},
                           {"drug_id": 20, "name_zh": "剋炎痛膜衣錠100毫克非常長的名稱測試"}],
            "total_candidates": 2, "reason": "multiple_products"}


def scan_result(status="ambiguous"):
    return {"display_text": "OCR + 補充", "ocr_display_text": "OCR",
            "rag": {"status": status, "identity_match": dict(IDENTITY)}}


class Choices(unittest.TestCase):
    def test_items_and_parse(self):
        items = medication_pick.choices(7, IDENTITY)
        self.assertEqual([label for label, _, _ in items][-1], "都不是")
        self.assertTrue(all(len(label) <= 20 for label, _, _ in items))
        from urllib.parse import parse_qs
        self.assertEqual(medication_pick.parse(parse_qs(items[0][1])), (7, 10))
        self.assertEqual(medication_pick.parse(parse_qs(items[-1][1])), (7, "none"))
        self.assertEqual(medication_pick.parse(parse_qs("action=med_pick&scan=x&drug=1")), (None, None))

    def test_no_candidates_no_buttons(self):
        self.assertEqual(medication_pick.choices(7, {"status": "ambiguous"}), [])


@unittest.skipUnless(DSN, "Set MED_TEST_DSN to a disposable PostgreSQL database")
class ClaimDB(unittest.TestCase):
    def setUp(self):
        import psycopg2
        self.factory = lambda: psycopg2.connect(DSN)
        with self.factory() as conn, conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS ai_medication_scans")
            cur.execute("""CREATE TABLE ai_medication_scans (id serial PRIMARY KEY, uploaded_by int,
                           parsed_result jsonb, original_text text)""")
            cur.execute("INSERT INTO ai_medication_scans (uploaded_by, parsed_result) VALUES (1, %s) RETURNING id",
                        (json.dumps(scan_result()),))
            self.scan = cur.fetchone()[0]

    def stored(self):
        with self.factory() as conn, conn.cursor() as cur:
            cur.execute("SELECT parsed_result FROM ai_medication_scans WHERE id=%s", (self.scan,))
            return cur.fetchone()[0]

    def test_only_uploader(self):
        self.assertEqual(medication_pick.claim(self.factory, self.scan, 2, 10)[0], "forbidden")
        self.assertEqual(medication_pick.claim(self.factory, self.scan, None, 10)[0], "forbidden")
        self.assertEqual(self.stored()["rag"]["status"], "ambiguous")

    def test_only_stored_candidates(self):
        self.assertEqual(medication_pick.claim(self.factory, self.scan, 1, 99)[0], "invalid")

    def test_claim_once_release_and_save(self):
        status, parsed = medication_pick.claim(self.factory, self.scan, 1, 20)
        self.assertEqual(status, "claimed")
        self.assertEqual(parsed["rag"]["picked_drug_id"], 20)
        self.assertEqual(medication_pick.claim(self.factory, self.scan, 1, 10)[0], "already")
        medication_pick.release(self.factory, self.scan)
        self.assertEqual(medication_pick.claim(self.factory, self.scan, 1, 10)[0], "claimed")
        medication_pick.save(self.factory, self.scan, {"display_text": "新結果", "rag": {"status": "completed"}})
        self.assertEqual(self.stored()["rag"]["status"], "completed")

    def test_none_of_these(self):
        self.assertEqual(medication_pick.claim(self.factory, self.scan, 1, "none")[0], "refused")
        rag = self.stored()["rag"]
        self.assertEqual((rag["status"], rag["identity_match"]["outcome"]), ("refused_by_user", "refuse_by_user"))
        self.assertEqual(medication_pick.claim(self.factory, self.scan, 1, 10)[0], "already")


class AppHandler(unittest.TestCase):
    def load(self, claim_status):
        class SyncThread:
            def __init__(self, target, **_):
                self.target = target

            def start(self):
                self.target()

        enrich = Mock(side_effect=lambda result, selected_drug_id: dict(
            result, display_text=result["display_text"] + "\n補充", rag={"status": "completed"}))
        messaging = Mock()
        ns = dict(
            medication_pick=SimpleNamespace(
                parse=medication_pick.parse, REPLIES=medication_pick.REPLIES,
                claim=Mock(return_value=(claim_status, scan_result("pick_in_progress"))),
                release=Mock(), save=Mock()),
            get_user=Mock(return_value={"id": 1}), get_user_id=Mock(return_value="U1"),
            get_db_connection=Mock(), reply_text=Mock(), enrich_medication_result=enrich,
            _rag_slots=Mock(acquire=Mock(return_value=True)),
            get_messaging_api=Mock(return_value=(Mock(), messaging)),
            PushMessageRequest=lambda **kw: kw, TextMessage=lambda text: text,
            threading=SimpleNamespace(Thread=SyncThread), app=Mock())
        handler = load_function("handle_medication_pick", ns)
        event = SimpleNamespace(reply_token="t", source=SimpleNamespace(user_id="U1"))
        handler(event, {"scan": ["5"], "drug": ["10"]})
        return ns, enrich, messaging

    def test_claimed_choice_is_supplemented_from_ocr_text(self):
        ns, enrich, messaging = self.load("claimed")
        result = enrich.call_args.args[0]
        self.assertEqual(result["display_text"], "OCR")
        self.assertEqual(enrich.call_args.kwargs["selected_drug_id"], 10)
        ns["medication_pick"].save.assert_called_once()
        self.assertIn("OCR\n補充", messaging.push_message.call_args.args[0]["messages"][0])
        ns["_rag_slots"].release.assert_called_once()

    def test_rejected_choice_only_replies(self):
        ns, enrich, _ = self.load("forbidden")
        enrich.assert_not_called()
        ns["reply_text"].assert_called_once_with("t", medication_pick.REPLIES["forbidden"])


class EnrichSelected(unittest.TestCase):
    def test_selected_id_reaches_lookup(self):
        from medications import medication_rag
        lookup = Mock(return_value={"sources": [], "identity_match": {"status": "matched", "drug_id": 10}})
        result = {"display_text": "【藥名＋含量】\n炎立消膜衣錠100毫克\n【可能副作用】\n未標示"}
        with patch.dict(os.environ, {"RAG_MEDICATION_ENABLED": "true"}), \
                patch("RAG.rag.service.search_medication_sources", lookup):
            out = medication_rag.enrich_medication_result(result, selected_drug_id=10)
        self.assertEqual(lookup.call_args.kwargs["selected_drug_id"], 10)
        self.assertEqual(out["ocr_display_text"], result["ocr_display_text"])

    def test_ambiguous_lists_candidates(self):
        from medications.medication_rag import ambiguous_section
        text = ambiguous_section(IDENTITY)
        self.assertIn("1. 炎立消膜衣錠100毫克", text)
        self.assertIn("詢問藥師", text)


if __name__ == "__main__":
    unittest.main()
