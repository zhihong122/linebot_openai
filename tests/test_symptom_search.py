import unittest
from unittest.mock import patch

from RAG.rag import service
from tests.stream_mock import empty, stream


class SymptomSearch(unittest.TestCase):
    def test_topic_switch(self):
        for question, term, section in [('消化不太好', '消化不良', '副作用'),
                                        ('胃不好', '胃腸', '副作用'),
                                        ('腎不好', '腎功能', '禁忌')]:
            query = f'使用者本次問題：{question}\n前次問題：心血管手術'
            self.assertFalse(service.surgery_query(query))
            self.assertIn(term, service.retrieval_question(query))
            self.assertIn(section, service.wanted_sections(query))

    def test_empty_or_failed_generation(self):
        for question, section, content in [('消化不太好', '副作用', '腸胃系統：消化不良。'),
                                           ('腎不好', '禁忌', '●特定腎功能限制。')]:
            row = dict(drug_id=7, name_zh='測試', section=section, content=content, candidate_count=1)
            for failed in (True, False):
                with patch.object(service, 'search_drugs', return_value=[row]), patch.object(service, 'chat_client') as client:
                    if failed:
                        client.side_effect = RuntimeError()
                    else:
                        client.return_value.with_options.return_value.chat.completions.create.return_value.choices = []
                    result = service.answer_drug_question(question, drug_id=7, memory='前次問題：心血管手術')
                    self.assertIn(content.strip('●'), result['answer'])
                    self.assertNotIn('手術', result['answer'])
                    self.assertEqual(result['sources'], [row])

    def test_unrelated_and_ambiguous(self):
        topics = service.symptom_topics('胃不好')
        row = dict(drug_id=1, candidate_count=1, section='禁忌', content='手術警語。')
        self.assertIsNone(service.symptom_excerpt([row], topics))
        self.assertIsNone(service.symptom_excerpt([dict(row, candidate_count=2, content='胃炎。')], topics))

    def test_selected_drug_overview_and_class(self):
        row = dict(drug_id=7, name_zh='測試', section='藥物交互作用',
                   content='●測試降血糖藥物段落。', candidate_count=1)
        for q in ['可以和別的藥一起用嗎？', '降血糖的藥物']:
            with patch.object(service, 'search_drugs', return_value=[row]) as search, patch.object(service, 'chat_client') as client:
                create = client.return_value.with_options.return_value.chat.completions.create
                create.return_value.choices = []
                result = service.answer_drug_question(q, drug_ids=[7], required_id=7, memory='')
                self.assertEqual(search.call_args.kwargs['drug_id'], 7)
                self.assertIn('藥物交互作用', service.wanted_sections(q))
                self.assertIn('測試降血糖藥物段落', create.call_args.kwargs['messages'][1]['content'])
                self.assertEqual(result['sources'], [row])
                self.assertTrue(result['unresolved'])

    def test_retry_generated_answer(self):
        from types import SimpleNamespace as NS
        row = dict(drug_id=7, name_zh='測試', section='禁忌', content='測試腎功能段落。', candidate_count=1)
        with patch.object(service, 'search_drugs', return_value=[row]), patch.object(service, 'chat_client') as client:
            create = client.return_value.with_options.return_value.chat.completions.create
            create.side_effect = [empty(), stream('測試回答 [1]')]
            result = service.answer_drug_question('腎不好', drug_ids=[7], memory='')
            self.assertIn('測試回答 [1]', result['answer'])
            # An empty stream is retried with the same request (no compatibility downgrade).
            self.assertEqual(create.call_count, 2)
