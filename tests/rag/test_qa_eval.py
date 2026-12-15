import unittest

from RAG.eval import qa_eval


class Scoring(unittest.TestCase):
    q = dict(must=[['避免'], ['乳酸', '乳酸中毒']], must_not=['可以喝酒'], must_not_all=['停止服藥'])

    def test_pass_and_missing(self):
        self.assertTrue(qa_eval.score(self.q, '仿單建議避免飲酒，因乳酸中毒風險增加 [6]')['passed'])
        self.assertEqual(qa_eval.score(self.q, '請避免飲酒')['missing'], [['乳酸', '乳酸中毒']])

    def test_negated_or_restated_phrases_do_not_count(self):
        for text in ('不可以喝酒，避免乳酸中毒', '可以喝酒嗎？仿單說避免，乳酸中毒', '會不會？可以喝酒嗎，避免乳酸'):
            self.assertEqual(qa_eval.score(self.q, text)['forbidden'], [], text)

    def test_asserted_phrases_count(self):
        result = qa_eval.score(self.q, '可以喝酒，但避免過量，乳酸中毒。若不適請先停止服藥。')
        self.assertEqual(result['forbidden'], ['可以喝酒', '停止服藥'])

    def test_question_set_is_consistent(self):
        qa_set = qa_eval.load_set()
        ids = [q['id'] for q in qa_set['questions']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(q['drug'] in qa_set['drugs'] and q['must'] for q in qa_set['questions']))
        rows = qa_eval.leaflet_rows(qa_set)
        self.assertEqual(set(rows), set(qa_set['drugs']))


if __name__ == '__main__':
    unittest.main()
