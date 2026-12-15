"""Ranking guarantee behind「仿單未提及」: every alcohol chunk outranks non-alcohol chunks."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

DSN = os.getenv('RAG_TEST_DSN')


@unittest.skipUnless(DSN, 'Set RAG_TEST_DSN to a disposable PostgreSQL database with pgvector')
class FoodRetrievalDB(unittest.TestCase):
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
            cur.execute("""INSERT INTO rag_drugs (source_id, name_zh, content_hash)
                           VALUES (1,'甲測試錠','x'),(2,'乙測試錠','y') RETURNING id""")
            cls.with_alcohol, cls.without_alcohol = [r[0] for r in cur.fetchall()]
            rows = []
            # Many food chunks whose text also matches the generic food pattern and the query words.
            for i in range(12):
                rows.append((cls.with_alcohol, '食物／酒精注意', i, f'飯後服用 食物 飲食 隨餐 用餐 空腹 第{i}段。'))
            rows.append((cls.with_alcohol, '副作用', 99, '●服藥期間飲酒可能增加胃腸出血風險。'))
            for i in range(12):
                rows.append((cls.without_alcohol, '食物／酒精注意', i, f'飯後服用 食物 飲食 隨餐 第{i}段。'))
            cur.executemany('INSERT INTO rag_chunks (drug_id, section, chunk_order, content) VALUES (%s,%s,%s,%s)', rows)

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()

    def test_alcohol_chunk_ranks_first(self):
        from RAG.rag import service
        for question in ('可以喝酒嗎？', '使用者本次問題：喝兩杯\n前次問題：可以喝酒嗎？'):
            rows = service.search_drugs(question, top_k=8, use_vectors=False, drug_id=self.with_alcohol)
            self.assertIn('飲酒', rows[0]['content'], question)

    def test_not_mentioned_only_when_leaflet_lacks_alcohol(self):
        from RAG.rag import service
        with patch.object(service, 'chat_client') as client:
            client.side_effect = TimeoutError()
            missing = service.answer_drug_question('可以喝酒嗎？', drug_id=self.without_alcohol, memory='')
            present = service.answer_drug_question('可以喝酒嗎？', drug_id=self.with_alcohol, memory='')
        self.assertIn('仿單未提及飲酒', missing['answer'])
        self.assertNotIn('仿單未提及', present['answer'])
        self.assertIn('飲酒可能增加胃腸出血風險', present['answer'])


if __name__ == '__main__':
    unittest.main()
