import json
import os
import time
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from RAG.rag import memory as rag_memory
from RAG.rag import service
from tests.integration.test_image_role_integration import load_function


SOURCED = {"sources": [{"drug_id": 1}], "memory": {"kind": "other", "summary": "舊摘要"}}


class SelectiveMemoryTests(unittest.TestCase):
    def test_allergy_negation_dose_and_correction_are_kept_verbatim(self):
        dose = "我每晚服半顆"
        current = "更正，我沒有藥物過敏"
        entries = []
        for question in ("我有藥物過敏", dose, current, *(f"一般提問 {i}" for i in range(14))):
            entries = rag_memory.remember(entries, question, SOURCED)
        self.assertEqual(len(entries), 13)
        context, _, _ = rag_memory.select(entries, "那我的情況呢")
        self.assertIn(dose, context)
        self.assertIn(current, context)
        self.assertLess(context.index("我有藥物過敏"), context.index(current))

    def test_discard_and_duplicate_merge(self):
        entries = rag_memory.remember([], "劑量呢？", SOURCED)
        entries = rag_memory.remember(entries, "劑量呢?", SOURCED)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries, rag_memory.remember(entries, "您好！", SOURCED))
        off_topic = dict(SOURCED, memory={"kind": "discard"})
        self.assertEqual(entries, rag_memory.remember(entries, "誰贏得比賽", off_topic))

    def test_unresolved_survives_recent_ordinary_turns(self):
        entries = rag_memory.remember([], "還缺什麼資訊", {"unresolved": True})
        for index in range(20):
            entries = rag_memory.remember(entries, f"一般問題 {index}", SOURCED)
        self.assertEqual(entries[0]["topic"], "open")
        selected, _, _ = rag_memory.select(entries, "請再說一次", budget=110)
        self.assertIn("還缺什麼資訊", selected)

    def test_budget_is_conservative_with_required_overflow(self):
        entries = rag_memory.remember([], "我過敏" + "原" * 3000, SOURCED)
        self.assertEqual(rag_memory.select(entries, "那怎麼辦"), (None, 0, 0))
        self.assertEqual(len(entries[0]["question"]), 3003)

    def test_model_format_fallback_drops_internal_metadata(self):
        self.assertEqual(service._memory_model_output("回答 [1]\n記憶JSON：{oops"), ("回答 [1]", {}))
        self.assertEqual(service._memory_model_output("回答 [1]\n記憶JSON：[]"), ("回答 [1]", {}))
        self.assertEqual(service._memory_model_output("回答 [1]"), ("回答 [1]", {}))

    def test_interaction_requires_full_identity_and_evidence(self):
        identity = {"0": {"drug_id": 1}, "1": {"drug_id": 2}}
        with patch("RAG.rag.consultation_names.resolve_medication_names", return_value=identity), \
                patch.object(service, "search_drugs", side_effect=[[{"drug_id": 1}], []]) as search:
            result = service.answer_drug_question("甲藥＋乙藥：交互作用？", memory="")
        self.assertEqual([call.kwargs["drug_id"] for call in search.call_args_list], [1, 2])
        self.assertFalse(result["sources"])
        self.assertTrue(result["unresolved"])

    def test_possible_medication_switch_is_not_answered_from_old_evidence(self):
        with patch.object(service, "search_drugs", return_value=[{"drug_id": 2, "candidate_count": 1}]):
            result = service.answer_drug_question("另一款藥的問題", drug_ids=[1], memory="舊資訊")
        self.assertTrue(result["unresolved"])
        self.assertFalse(result["sources"])

    def test_no_new_sources_skips_inference(self):
        with patch.object(service, "search_drugs", return_value=[]), patch.object(service, "chat_client") as llm:
            self.assertFalse(service.answer_drug_question("未知藥品", memory="舊 AI 回答")["sources"])
        llm.assert_not_called()


class MemoryWebhookIntegrationTests(unittest.TestCase):
    def test_disabled_rag_commands_finish_without_general_ai_fallback(self):
        reply = Mock()
        start = load_function("start_rag_reply", dict(
            rag_enabled=lambda: False, reply_text=reply,
        ))
        for text in ("藥物查詢 合成藥品", "藥物追問 副作用呢"):
            self.assertTrue(start(SimpleNamespace(reply_token="test-token"), text))
            self.assertIn("尚未啟用", reply.call_args.args[1])
        self.assertFalse(start(None, "一般訊息"))
        self.assertEqual(reply.call_count, 2)

    def test_scope_tracks_authorized_caregiver_patient(self):
        access = Mock(side_effect=[{"patient_id": "a"}, {"patient_id": "b"}, None])
        scope = load_function("_private_rag_scope", dict(
            get_app_user_by_line_id=lambda _: {"role": "caregiver"},
            get_selected_caregiver_patient=access,
        ))
        self.assertEqual(scope("test-user"), ("test-user", "caregiver", "a"))
        self.assertEqual(scope("test-user"), ("test-user", "caregiver", "b"))
        self.assertIsNone(scope("test-user"))

    def test_no_unscoped_answer_when_followup_database_fails(self):
        query = Mock()
        factory = Mock(side_effect=RuntimeError("test PostgreSQL unavailable"))
        turn = load_function("_memory_rag", dict(
            time=time, json=json, rag_memory=rag_memory, get_db_connection=factory,
            query_drug_rag=query, app=SimpleNamespace(logger=Mock()),
        ))
        answer, result = turn(("test-user", "caregiver", "a"), "那然後呢", follow_up=True)
        self.assertIn("無法載入", answer)
        self.assertEqual(result, {})
        query.assert_not_called()


@unittest.skipUnless(os.getenv("RAG_MEMORY_TEST_DSN"), "requires isolated test PostgreSQL")
class MemoryPostgresTests(unittest.TestCase):
    def test_migration_lock_post_restart_scope_and_expiration(self):
        import psycopg2

        dsn = os.environ["RAG_MEMORY_TEST_DSN"]
        schema = "test_rag_" + uuid4().hex

        def db():
            return psycopg2.connect(dsn, options=f"-c search_path={schema}")

        with closing(db()) as connection, connection, connection.cursor() as cursor:
            cursor.execute(f"CREATE SCHEMA {schema}")

        try:
            for _ in range(2):
                with closing(db()) as connection, connection, connection.cursor() as cursor:
                    rag_memory.migrate(cursor)
            patient_a = '["test-user","caregiver","patient-a"]'
            patient_b = '["test-user","caregiver","patient-b"]'
            entries = rag_memory.remember([], "合成資料：沒有過敏", SOURCED)
            with rag_memory.session(db, patient_a) as session:
                session.save([41, 42], entries)
                with rag_memory.session(db, patient_a) as busy:
                    self.assertIsNone(busy)
                with rag_memory.session(db, patient_b) as other:
                    self.assertEqual(other.load(), ([], []))
            # New connection and repository object, independent of former worker state.
            with rag_memory.session(db, patient_a) as restarted:
                self.assertEqual(restarted.load(), ([41, 42], entries))
            with closing(db()) as connection, connection, connection.cursor() as cursor:
                cursor.execute("UPDATE rag_memory_sessions SET expires_at = clock_timestamp()")
            with rag_memory.session(db, patient_a) as expired:
                self.assertEqual(expired.load(), ([], []))
            rag_memory.purge(db)
            with closing(db()) as connection, connection, connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM rag_memory_sessions")
                self.assertEqual(cursor.fetchone()[0], 0)
        finally:
            with closing(db()) as connection, connection, connection.cursor() as cursor:
                cursor.execute(f"DROP SCHEMA {schema} CASCADE")
