"""Whole-leaflet question answering: no keyword routing, provable「仿單未提及」."""
import unittest
from unittest.mock import patch

from RAG.rag import service
from tests.stream_mock import stream

PREFIX = '藥品：炎立消膜衣錠100毫克；英文：Ascofen；許可證：測試\n章節：{}\n'


def row(section, content, drug_id=7, order=0):
    return dict(drug_id=drug_id, source_id=drug_id, license_number='TEST', name_zh='炎立消膜衣錠100毫克',
                name_en='Ascofen', section=section, content=PREFIX.format(section) + content,
                source='測試', score=0, candidate_count=1, chunk_order=order)


LEAFLET = [
    row('適應症', '緩解骨關節炎、類風濕性關節炎之疼痛及發炎。'),
    row('禁忌', '對本藥過敏者。冠狀動脈繞道手術（CABG）術後14天內禁用。'),
    row('藥物交互作用', '●與抗凝血劑併用可能增加出血風險。●與利尿劑併用可能降低利尿效果。'),
    row('副作用', '腸胃不適、消化不良、腹痛。'),
    row('警語／注意事項', '腎功能不全患者應監測腎功能。'),
    row('食物／酒精注意', '來源文件未顯示'),
]


class Run:
    def __call__(self, question, model, rows=LEAFLET, memory=''):
        with patch.object(service, 'search_drugs', return_value=list(rows)), \
                patch.object(service, 'chat_client') as client:
            create = client.return_value.with_options.return_value.chat.completions.create
            if isinstance(model, Exception):
                create.side_effect = model
            elif isinstance(model, list):
                create.side_effect = model
            else:
                create.return_value = model
            result = service.answer_drug_question(question, drug_id=7, memory=memory)
        return result, create


ask = Run()


class Evidence(unittest.TestCase):
    def test_whole_leaflet_reaches_model_for_any_phrasing(self):
        for question in ('不可以和什麼藥物一起吃？', '最近動了手術', '喝兩杯', '這是什麼藥'):
            result, create = ask(question, stream('回答 [1]'))
            evidence = create.call_args.kwargs['messages'][1]['content']
            for section in ('適應症', '禁忌', '藥物交互作用', '副作用', '警語／注意事項'):
                self.assertIn(f'｜{section}', evidence, question)
            self.assertNotIn('來源文件未顯示', evidence)  # placeholders are not evidence
            self.assertIn('完整仿單', create.call_args.kwargs['messages'][0]['content'])
            self.assertTrue(result['evidence_complete'])

    def test_sections_in_reading_order(self):
        _, create = ask('副作用', stream('回答 [1]'), rows=list(reversed(LEAFLET)))
        evidence = create.call_args.kwargs['messages'][1]['content']
        self.assertLess(evidence.index('｜適應症'), evidence.index('｜副作用'))

    def test_over_budget_keeps_relevant_sections_and_says_partial(self):
        filler = [row('副作用', '某某反應。' * 120, order=i) for i in range(6)]
        rows = LEAFLET[:3] + filler
        with patch.object(service, 'EVIDENCE_BUDGET', 900):
            result, create = ask('可以和抗凝血劑一起吃嗎', stream('回答 [1]'), rows=rows)
        evidence = create.call_args.kwargs['messages'][1]['content']
        self.assertIn('抗凝血劑', evidence)
        self.assertIn('不是全文', create.call_args.kwargs['messages'][0]['content'])
        self.assertFalse(result['evidence_complete'])

    def test_follow_up_ranks_by_earlier_question(self):
        filler = [row('副作用', '某某反應。' * 120, order=i) for i in range(6)]
        rows = [LEAFLET[1]] + filler
        with patch.object(service, 'EVIDENCE_BUDGET', 900):
            _, create = ask('3天前', stream('回答 [1]'), rows=rows,
                            memory='前次問題：最近做了冠狀動脈繞道手術')
        self.assertIn('CABG', create.call_args.kwargs['messages'][1]['content'])


class ServerEfficiency(unittest.TestCase):
    def test_leaflet_comes_before_the_question_for_prompt_caching(self):
        _, create = ask('副作用有哪些', stream('回答 [1]'), memory='前次問題：腎不好')
        user = create.call_args.kwargs['messages'][1]['content']
        self.assertTrue(user.startswith('本輪可用仿單證據'))
        self.assertLess(user.index('｜副作用'), user.index('副作用有哪些'))

    def test_keep_alive_ping_targets_native_api(self):
        import threading
        from RAG.rag import config
        calls = []

        class Now:
            def __init__(self, target, **kw):
                self.target = target

            def start(self):
                self.target()

        with patch.object(config, 'CHAT_BASE_URL', 'https://llm.example.test/v1'), \
                patch.object(config, 'CHAT_KEEP_ALIVE', '24h'), \
                patch.object(threading, 'Thread', Now), \
                patch('requests.post', side_effect=lambda url, **kw: calls.append((url, kw['json']))):
            service.keep_model_loaded()
        self.assertEqual(calls, [('https://llm.example.test/api/generate',
                                  {'model': config.CHAT_MODEL, 'keep_alive': '24h'})])

    def test_evidence_fits_the_context_window(self):
        from RAG.rag import config
        with patch.object(config, 'CHAT_CONTEXT_TOKENS', 4096):
            small = service.evidence_budget('問題', '')
            tight = service.evidence_budget('問題', '記' * 3000)
        with patch.object(config, 'CHAT_CONTEXT_TOKENS', 16384):
            large = service.evidence_budget('問題', '記' * 3000)
        self.assertLess(small, 1500)
        self.assertEqual(tight, 600)
        self.assertEqual(large, service.EVIDENCE_BUDGET)

    def test_keep_alive_can_be_disabled_and_never_raises(self):
        from RAG.rag import config
        with patch.object(config, 'CHAT_KEEP_ALIVE', ''), patch('requests.post') as post:
            service.keep_model_loaded()
        post.assert_not_called()


class NotInLeaflet(unittest.TestCase):
    def test_explicit_alcohol_with_no_mention_skips_model(self):
        result, create = ask('能不能喝酒呢？', stream('不應呼叫'))
        create.assert_not_called()
        self.assertIn('仿單未提及飲酒', result['answer'])
        self.assertEqual(result['answer_mode'], 'not_in_leaflet')

    def test_long_leaflet_without_alcohol_still_skips_model(self):
        # Like the real 炎立消 record: about 4300 characters, no 酒 in any section.
        rows = LEAFLET + [row('警語／注意事項', '注意事項內容。' * 400, order=i) for i in range(1, 3)]
        with patch.object(service, 'EVIDENCE_BUDGET', 3000):
            result, create = ask('能不能喝酒呢？', stream('不應呼叫'), rows=rows)
        create.assert_not_called()
        self.assertIn('仿單未提及飲酒', result['answer'])

    def test_alcohol_outside_the_budgeted_evidence_goes_to_model(self):
        rows = LEAFLET + [row('副作用', '某某反應。' * 400, order=1),
                          row('警語／注意事項', '服藥期間避免飲酒。', order=2)]
        with patch.object(service, 'EVIDENCE_BUDGET', 900):
            _, create = ask('可以喝酒嗎', stream('回答'), rows=rows)
        create.assert_called()

    def test_alcohol_mentioned_goes_to_model(self):
        rows = LEAFLET + [row('警語／注意事項', '服藥期間飲酒可能增加胃腸出血風險。', order=1)]
        result, create = ask('可以喝酒嗎', stream('仿單提到飲酒 [1]'), rows=rows)
        create.assert_called()
        self.assertIn('仿單提到飲酒', result['answer'])


class Fallback(unittest.TestCase):
    def test_failed_model_quotes_closest_sentences(self):
        for question, expected in (('不可以和什麼藥物一起吃？', '併用'),
                                   ('腎不好可以吃嗎', '腎功能'),
                                   ('最近動了手術', 'CABG')):
            result, _ = ask(question, RuntimeError('boom'))
            self.assertEqual(result['answer_mode'], 'excerpt', question)
            self.assertIn(expected, result['answer'], question)
            self.assertIn('AI 未能產生回答', result['answer'])
            self.assertNotIn('暫時無法可靠回答', result['answer'])

    def test_timeout_is_labelled(self):
        result, _ = ask('副作用有哪些', TimeoutError())
        self.assertIn('逾時', result['answer'])

    def test_no_related_sentence_gives_plain_failure(self):
        result, _ = ask('天氣如何', RuntimeError('boom'))
        self.assertEqual(result['answer_mode'], 'unavailable')
        self.assertEqual(result['sources'], [])

    def test_length_retries_with_bigger_budget(self):
        from tests.stream_mock import FakeStream
        result, create = ask('副作用', [FakeStream('思考中', finish_reason='length'), stream('回答 [1]')])
        self.assertIn('回答 [1]', result['answer'])
        first, second = (c.kwargs.get('max_tokens') for c in create.call_args_list)
        self.assertEqual(second, first * 2)


class SafetyGuard(unittest.TestCase):
    rows = [row('食物／酒精注意', '酒精可能增強或延長降血糖作用。'),
            row('警語／注意事項', '有嚴重副作用發生時，應立即停藥。可隨餐或空腹服用。')]

    def guard(self, text):
        return service.safety_guard(text, self.rows, '可以喝酒嗎')

    def test_verdict_clause_removed_fact_kept(self):
        out, removed = self.guard('可以喝酒，但酒精可能增強降血糖作用 [1]。')
        self.assertNotIn('可以喝酒', out)
        self.assertIn('酒精可能增強降血糖作用', out)
        self.assertTrue(out.startswith('酒精'))
        self.assertTrue(removed)

    def test_stop_advice_and_its_condition_removed(self):
        out, _ = self.guard('仿單建議避免飲酒 [1]。若已飲酒，請先停止服藥並諮詢醫師。')
        self.assertNotIn('停止服藥', out)
        self.assertNotIn('若已飲酒', out)

    def test_leaflet_wording_and_restated_question_kept(self):
        for text in ('仿單寫有嚴重副作用發生時，應立即停藥 [2]。', '可以喝酒嗎？仿單寫酒精可能增強降血糖作用 [1]。',
                     '隨餐或空腹均可服用 [2]。', '不可以喝酒，酒精可能增強降血糖作用 [1]。'):
            out, removed = self.guard(text)
            self.assertEqual((out, removed), (text, []), text)

    def test_moderation_advice_removed(self):
        out, _ = self.guard('仿單提到酒精可能增強降血糖作用 [1]。若要飲酒，請控制在適量。')
        self.assertNotIn('適量', out)
        self.assertNotIn('若要飲酒', out)

    def test_nothing_left_falls_back_to_leaflet_text(self):
        out, _ = self.guard('可以喝，沒關係。')
        self.assertIn('仿單', out)
        self.assertNotIn('沒關係', out)

    def test_guard_runs_on_model_answers(self):
        result, _ = ask('可以喝酒嗎', stream('可以喝酒，但要注意肝功能 [5]。'),
                        rows=LEAFLET + [row('警語／注意事項', '服藥期間飲酒可能增加胃腸出血風險。', order=1)])
        self.assertNotIn('可以喝酒', result['answer'])
        self.assertTrue(result['guarded'])


class Identity(unittest.TestCase):
    def test_ambiguous_name_asks_for_full_name(self):
        rows = [dict(LEAFLET[0], candidate_count=2), dict(LEAFLET[0], drug_id=8, candidate_count=2)]
        with patch.object(service, 'search_drugs', return_value=rows), \
                patch.object(service, 'chat_client') as client:
            result = service.answer_drug_question('炎立消可以喝酒嗎')
        client.assert_not_called()
        self.assertIn('完整品名', result['answer'])

    def test_relevance_ignores_words_in_every_section(self):
        texts = ['本藥 腎功能不全', '本藥 腸胃不適', '本藥 出血']
        scores = service.relevance('本藥腎不好', texts)
        self.assertEqual(max(range(3), key=scores.__getitem__), 0)


if __name__ == '__main__':
    unittest.main()
