import unittest

from RAG.rag.service import _memory_model_output


class ReplyFormatTest(unittest.TestCase):
    def test_metadata_variants(self):
        raw = '{"kind":"other","summary":"內部摘要","unresolved":true}'
        for tail in ('記憶JSON：' + raw, '記憶 JSON: ' + raw, raw,
                     '```json\n' + raw + '\n```', '記憶JSON：\n```JSON\n' + raw + '\n```'):
            with self.subTest(tail=tail):
                answer, data = _memory_model_output('1. **測試文字**[8]。\r\n' + tail)
                self.assertEqual(answer, '1. 測試文字[8]。')
                self.assertEqual(data, dict(kind='other', summary='內部摘要', unresolved=True))

    def test_invalid_metadata_stays_private(self):
        for tail in ('記憶JSON：壞資料', '```json\n{"kind":', '{"summary":"內部摘要"}',
                     '{"kind":"bad"}', '{"kind":[]}', '"kind": "other"'):
            self.assertEqual(_memory_model_output('測試[3]\n' + tail), ('測試[3]', {}))

    def test_no_visible_answer(self):
        self.assertEqual(_memory_model_output('```json\n{"kind":"other"}\n```')[0], '')

    def test_plain_answer(self):
        text = '1. 測試 2 × 3 [2]。\n2. 另見 [5]。'
        self.assertEqual(_memory_model_output(text), (text, {}))
