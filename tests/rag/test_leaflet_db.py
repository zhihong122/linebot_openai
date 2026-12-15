"""Whole-leaflet retrieval against PostgreSQL (synthetic data only)."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

DSN = os.getenv('RAG_TEST_DSN')


@unittest.skipUnless(DSN, 'Set RAG_TEST_DSN to a disposable PostgreSQL database with pgvector')
class LeafletDB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from RAG.rag import config
        cls.patch = patch.object(config, 'DATABASE_URL', DSN)
        cls.patch.start()
        schema = (Path(__file__).resolve().parents[2] / 'RAG/rag/schema.sql').read_text(encoding='utf-8')
        with psycopg.connect(DSN, autocommit=True) as conn, conn.cursor() as cur:
            cur.execute('DROP TABLE IF EXISTS rag_chunks, rag_drugs CASCADE')
            cur.execute(schema)
            cur.execute("""INSERT INTO rag_drugs (source_id, name_zh, name_en, ingredient, license_number, content_hash) VALUES
                           (1,'甲測試膜衣錠100毫克','Alphatest F.C. Tablets 100mg','每錠含 Alphadrug 100mg。','測試藥製字第000001號','x'),
                           (2,'乙測試錠','Betatest Tablets','每錠含 Betadrug 250mg。','測試藥製字第000002號','y'),
                           (3,'乙測試錠500毫克','Betatest Tablets 500mg','每錠含 Betadrug 500mg。','測試藥製字第000003號','z') RETURNING id""")
            cls.alpha, cls.beta, cls.beta500 = [r[0] for r in cur.fetchall()]
            prefix = '藥品：甲測試；英文：Alphatest；許可證：未提供\n章節：{}\n'
            rows = [(cls.alpha, s, 0, prefix.format(s) + text) for s, text in (
                ('副作用', '腸胃不適。'), ('禁忌', '對本藥過敏者。'), ('適應症', '緩解疼痛。'),
                ('食物／酒精注意', '來源文件未顯示'), ('藥物交互作用', '與抗凝血劑併用可能增加出血。'))]
            rows.append((cls.beta, '副作用', 0, '藥品：乙\n章節：副作用\n頭暈。'))
            rows.append((cls.beta500, '副作用', 0, '藥品：乙\n章節：副作用\n頭暈。'))
            cur.executemany('INSERT INTO rag_chunks (drug_id, section, chunk_order, content) VALUES (%s,%s,%s,%s)', rows)

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()

    def test_whole_leaflet_in_reading_order(self):
        from RAG.rag import service
        rows = service.search_drugs('任何問題', drug_id=self.alpha)
        self.assertEqual([r['section'] for r in rows],
                         ['適應症', '禁忌', '藥物交互作用', '食物／酒精注意', '副作用'])
        self.assertTrue(all(r['candidate_count'] == 1 for r in rows))

    def test_name_lookup_unique_and_ambiguous(self):
        from RAG.rag import service
        self.assertEqual({r['drug_id'] for r in service.search_drugs('甲測試膜衣錠100毫克可以喝酒嗎')}, {self.alpha})
        ambiguous = service.search_drugs('Betatest 的副作用')
        self.assertEqual({r['candidate_count'] for r in ambiguous}, {2})
        self.assertEqual({r['drug_id'] for r in ambiguous}, {self.beta, self.beta500})

    def test_bag_with_license_only(self):
        from RAG.rag import service
        result = service.search_medication_sources({'license_number': '測試藥製字第 000001 號'})
        self.assertEqual(result['identity_match']['drug_id'], self.alpha)
        self.assertTrue(result['sources'])
        missing = service.search_medication_sources({'license_number': '測試藥製字第999999號'})
        self.assertEqual(missing['identity_match']['reason'], 'license_not_found')
        conflict = service.search_medication_sources(
            {'license_number': '測試藥製字第000001號', 'ingredient': 'Betadrug 250mg'})
        self.assertEqual(conflict['identity_match']['reason'], 'license_conflict')

    def test_bag_with_ingredient(self):
        from RAG.rag import service
        result = service.search_medication_sources(
            {'trade_name': 'Betatest Tab', 'ingredient': 'Betadrug', 'strength': '500 mg'})
        self.assertEqual(result['identity_match']['drug_id'], self.beta500)

    def test_elder_medication_names_use_layered_rules(self):
        from RAG.rag.consultation_names import resolve_medication_names
        resolved = resolve_medication_names([
            {'id': 1, 'medication_name': 'Alphadrug 100mg (Alphatest)', 'dosage': ''},
            {'id': 2, 'medication_name': 'Alphatest F.C. 100mg (Alphadrug)', 'dosage': '100 mg'},
            {'id': 3, 'medication_name': 'Betadrug', 'dosage': '500mg'},
            {'id': 4, 'medication_name': 'Alphadrug', 'dosage': '200mg'},
            {'id': 5, 'medication_name': '甲測試膜衣錠100毫克', 'dosage': ''},
        ])
        self.assertEqual(resolved['1']['drug_id'], self.alpha)
        self.assertEqual(resolved['2']['drug_id'], self.alpha)
        self.assertNotIn('3', resolved)  # generic name only: no product evidence, not guessed
        self.assertNotIn('4', resolved)  # strength contradicts the only leaflet
        self.assertEqual(resolved['5']['drug_id'], self.alpha)  # exact name, unchanged rule

    def test_answer_end_to_end_without_model_for_alcohol(self):
        from RAG.rag import service
        with patch.object(service, 'chat_client') as client:
            result = service.answer_drug_question('可以喝酒嗎', drug_id=self.alpha, memory='')
        client.assert_not_called()
        self.assertIn('仿單未提及飲酒', result['answer'])

    def test_answer_end_to_end_fallback_quotes_interactions(self):
        from RAG.rag import service
        with patch.object(service, 'chat_client') as client:
            client.side_effect = RuntimeError('model down')
            result = service.answer_drug_question('不可以和什麼藥物一起吃？', drug_id=self.alpha, memory='')
        self.assertEqual(result['answer_mode'], 'excerpt')
        self.assertIn('抗凝血劑', result['answer'])


if __name__ == '__main__':
    unittest.main()
