import unittest
from unittest.mock import patch

from RAG.rag import service
from tests.stream_mock import empty, stream


def row(section, content, drug_id=7):
    return dict(drug_id=drug_id, name_zh='測試', name_en='', license_number='', section=section,
                content=content, candidate_count=1)


class FoodRouting(unittest.TestCase):
    def ask(self, current, *earlier):
        return '\n'.join([f'使用者本次問題：{current}'] + [f'前次問題：{e}' for e in earlier])

    def test_alcohol_follow_up_inherits_topic(self):
        q = self.ask('喝兩杯', '可以喝酒嗎？')
        self.assertTrue(service.food_query(q))
        self.assertEqual(service.wanted_sections(q)[0], service.FOOD_SECTION)
        self.assertIn('飲酒', service.retrieval_question(q))
        self.assertTrue(service.is_alcohol_question(service.food_query(q)))

    def test_bare_drink_amount_is_alcohol(self):
        self.assertTrue(service.is_alcohol_question(service.food_query('喝兩杯')))

    def test_drink_amount_after_coffee_is_not_alcohol(self):
        food = service.food_query(self.ask('喝兩杯呢', '可以喝咖啡嗎？'))
        self.assertTrue(food)
        self.assertFalse(service.is_alcohol_question(food))

    def test_only_most_recent_turn_is_inherited(self):
        self.assertFalse(service.food_query(self.ask('一點點呢', '可以喝酒嗎？', '腎不好')))

    def test_new_topic_is_not_food(self):
        for current in ('會頭暈嗎', '3天前開刀', '一次喝一匙藥水'):
            self.assertFalse(service.food_query(self.ask(current, '可以喝酒嗎？')), current)

    def test_surgery_still_inherits(self):
        self.assertTrue(service.surgery_query(self.ask('3天前', '心血管手術')))


class FoodAnswers(unittest.TestCase):
    def run_answer(self, rows, question, model):
        with patch.object(service, 'search_drugs', return_value=rows), \
                patch.object(service, 'chat_client') as client:
            create = client.return_value.with_options.return_value.chat.completions.create
            if isinstance(model, Exception):
                create.side_effect = model
            else:
                create.return_value = model
            return service.answer_drug_question(question, drug_id=7, memory=''), create

    def test_leaflet_without_alcohol_says_not_mentioned_without_model(self):
        rows = [row('禁忌', '●對本藥過敏者。'), row('用法用量', '一天兩次。')]
        result, create = self.run_answer(rows, '可以喝酒嗎？', stream('不應被呼叫'))
        self.assertIn('仿單未提及飲酒', result['answer'])
        self.assertEqual(result['answer_mode'], 'not_in_leaflet')
        self.assertTrue(result['unresolved'])
        create.assert_not_called()

    def test_leaflet_with_alcohol_goes_to_model(self):
        rows = [row('警語／注意事項', '●飲酒可能增加胃腸出血風險。')]
        result, create = self.run_answer(rows, '可以喝酒嗎？', stream('仿單提到飲酒風險 [1]'))
        self.assertIn('仿單提到飲酒風險', result['answer'])
        self.assertIn('仿單未提及', create.call_args.kwargs['messages'][0]['content'])

    def test_model_failure_quotes_alcohol_excerpt(self):
        rows = [row('禁忌', '●對本藥過敏者。'),
                row('警語／注意事項', '●飲酒可能增加胃腸出血風險。')]
        result, _ = self.run_answer(rows, '可以喝酒嗎？', TimeoutError())
        self.assertEqual(result['answer_mode'], 'excerpt')
        self.assertIn('飲酒可能增加胃腸出血風險。', result['answer'])
        self.assertNotIn('暫時無法可靠回答', result['answer'])

    def test_mixed_question_is_not_short_circuited(self):
        rows = [row('副作用', '頭暈。')]
        result, create = self.run_answer(rows, '喝酒會頭暈嗎', empty())
        create.assert_called()
        self.assertNotEqual(result.get('answer_mode'), 'not_in_leaflet')

    def test_ambiguous_drug_is_not_short_circuited(self):
        rows = [dict(row('禁忌', '●對本藥過敏者。'), candidate_count=2)]
        with patch.object(service, 'search_drugs', return_value=rows), \
                patch.object(service, 'chat_client') as client:
            client.return_value.with_options.return_value.chat.completions.create.return_value = empty()
            result = service.answer_drug_question('可以喝酒嗎？')
        self.assertNotIn('仿單未提及', result['answer'])


if __name__ == '__main__':
    unittest.main()
