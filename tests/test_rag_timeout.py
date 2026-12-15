import unittest
from types import SimpleNamespace
from unittest.mock import patch
from RAG.rag import service
from tests.stream_mock import stream


class InferenceBudgetTest(unittest.TestCase):
    def run_query(self, timeout, failure=False):
        row = dict(drug_id=5, name_zh='測試', section='禁忌', content='測試腎功能限制。', candidate_count=1)
        with patch.object(service, 'search_drugs', return_value=[row]), patch.object(
                service, 'chat_client') as client, patch.object(service.config, 'CHAT_TIMEOUT', timeout):
            call = client.return_value.with_options.return_value.chat.completions.create
            if failure:
                call.side_effect = TimeoutError()
            else:
                call.return_value = stream('測試答案 [1]')
            result = service.answer_drug_question('腎不好', drug_id=5, memory='')
            budget = client.return_value.with_options.call_args.kwargs['timeout']
            # service caps each streamed attempt at 90 s within CHAT_TIMEOUT
            expected = min(timeout, 90)
            self.assertTrue(expected - 1 < budget <= expected)
            return result

    def test_respect_configuration(self):
        for seconds in (10, 180):
            self.assertIn('測試答案', self.run_query(seconds)['answer'])

    def test_timeout_label(self):
        result = self.run_query(180, True)
        self.assertEqual(result['answer_mode'], 'excerpt')
        self.assertIn('逾時', result['answer'])
        self.assertIn('測試腎功能限制', result['answer'])
