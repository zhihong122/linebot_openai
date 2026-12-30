"""看護問藥：判斷語言、逐句翻譯的核對與排版。不連模型。"""
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from medications import care_ask
from RAG.rag import service
from RAG.rag import translate as t


def model(*replies, finish="stop"):
    """依序回覆；每個 reply 是 {行號: 譯文}。記下送出的內容。"""
    sent, queue = [], list(replies)

    def create(**request):
        sent.append(request["messages"][1]["content"])
        reply = queue.pop(0) if queue else {}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(
            content="\n".join(f"{number}|{text}" for number, text in reply.items())))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    client.with_options = lambda **_: client
    return patch.object(t, "chat_client", lambda: client), sent


class Language(unittest.TestCase):
    def test_answer_follows_the_language_of_the_question(self):
        for question, expected in (
                ("Apa efek sampingnya?", "id"), ("Boleh diminum malam?", "id"), ("Can he drink wine?", "en"),
                ("Có uống rượu được không?", "vi"), ("uong thuoc nay truoc khi an", "vi"),
                ("Pwede ba uminom ng alak?", "tl"), ("กินกับเหล้าได้ไหม", "th"), ("可以喝酒嗎？", "zh"),
                ("Amlodipine 有什麼副作用", "zh"), ("脈優錠 boleh diminum malam?", "id")):
            self.assertEqual(care_ask.detect(question, "en" if expected != "en" else "id"), expected, question)

    def test_unclear_text_keeps_the_last_language(self):
        for question in ("ok", "Amlodipine?", "2?", "???"):
            self.assertEqual(care_ask.detect(question, "vi"), "vi")

    def test_foreign_question_still_reaches_chinese_sections(self):
        self.assertIn("酒", service.with_chinese_topics("Boleh minum alkohol?"))
        self.assertIn("副作用", service.context_query("Apa efek sampingnya?"))
        self.assertEqual(service.with_chinese_topics("可以喝酒嗎"), "可以喝酒嗎")


class Codes(unittest.TestCase):
    def test_numbers_units_and_names_are_hidden_from_the_model(self):
        text, values = t.encode("脈優錠5毫克：一天三次，每次半顆。", "en", {"脈優錠5毫克": "Amlodipine"})
        self.assertEqual(text, "[[1]]：[[2]][[3]]，每次[[4]]。")
        self.assertEqual(values, ["Amlodipine", "1 day", "3 times", "1/2 tablet"])
        text, values = t.encode("65歲以上每日不超過10mg，間隔4～6小時。", "id")
        self.assertEqual(values, ["65 tahun", "10 mg", "4–6 jam"])
        self.assertNotRegex(re.sub(r"\[\[\d+\]\]", "", text), r"\d")

    def test_words_that_only_look_like_numbers_stay(self):
        for sentence in ("第一次使用CYP3A4抑制劑", "十二指腸潰瘍", "一定要小心", "維生素B12"):
            self.assertEqual(t.encode(sentence, "en"), (sentence, []))


class Check(unittest.TestCase):
    def test_reasons(self):
        for source, translated, language, reason in (
                ("每次[[1]]。", "Take [[1]] each time.", "en", None),
                ("每次[[1]]。", "Take it each time.", "en", "codes"),
                ("每次[[1]]。", "Take [[1]] or [[1]].", "en", "codes"),
                ("每次[[1]]。", "Take [[1]] for 3 days.", "en", "numbers"),
                ("不可喝酒。", "Do not drink alcohol.", "en", None),
                ("不可喝酒。", "Drink alcohol.", "en", "negation_lost"),
                ("可能頭暈。", "This does not cause dizziness.", "en", "negation_added"),
                ("不可喝酒。", "Jangan minum alkohol.", "id", None),
                ("避免開車。", "Hãy tránh lái xe.", "vi", None),
                ("避免開車。", "Hãy lái xe.", "vi", "negation_lost"),
                ("可能頭暈。", "可能頭暈。", "id", "chinese"),
                ("請飯後吃這個藥。", "Take this medicine after food with water.", "id", "language"),
                ("避免喝酒。", "หลีกเลี่ยงเหล้า", "th", None),
                ("避免喝酒。", "Avoid wine", "th", "language")):
            self.assertEqual(t.check(source, translated, language), reason, translated)


class Translate(unittest.TestCase):
    answer = "・每次0.5錠，一天三次 [4]。\n・不可喝酒 [2]。"

    def test_numbers_are_filled_back_by_the_program(self):
        client, sent = model({1: "Take [[1]] each time, [[3]] in [[2]].", 2: "Do not drink alcohol."})
        with client:
            text = t.translate_answer(self.answer, "en")
        self.assertEqual(text, "・Take 0.5 tablets each time, 3 times in 1 day.\n・Do not drink alcohol.")
        self.assertEqual(len(sent), 1)
        self.assertNotIn("0.5錠", sent[0])

    def test_failed_sentence_is_retried_alone_then_replaced(self):
        client, sent = model({1: "Take [[1]], [[2]] [[3]].", 2: "Drink alcohol."}, {2: "You can drink."})
        with client, self.assertLogs(t.logger, "WARNING"):
            text = t.translate_answer(self.answer, "en")
        self.assertEqual(len(sent), 2)
        self.assertNotIn("每次", sent[1])  # 只重翻沒通過的那一句
        self.assertTrue(text.endswith("・Please ask a pharmacist about this point."))
        self.assertNotIn("drink", text.lower())

    def test_second_attempt_can_succeed(self):
        client, _ = model({1: "Take [[1]], [[2]] [[3]]."}, {2: "Never drink alcohol."})
        with client, self.assertLogs(t.logger, "WARNING"):
            self.assertIn("Never drink alcohol.", t.translate_answer(self.answer, "en"))

    def test_nothing_usable_returns_none(self):
        client, _ = model({1: "可能", 2: "不可"}, {})
        with client, self.assertLogs(t.logger, "WARNING"):
            self.assertIsNone(t.translate_answer(self.answer, "id"))

    def test_truncated_last_line_is_not_trusted(self):
        client, _ = model({1: "Take [[1]], [[2]] [[3]].", 2: "Do not"}, finish="length")
        with client, self.assertLogs(t.logger, "WARNING"):
            self.assertIn("Please ask a pharmacist", t.translate_answer(self.answer, "en"))


class Compose(unittest.TestCase):
    answer = "可能頭暈 [1]。\n\n資料來源：\n[1] 某藥｜副作用｜衛署\n\n⚠️ 本回答由 AI 產生。"

    def test_only_the_question_language_is_shown(self):
        self.assertEqual(care_ask.body_of(self.answer), "可能頭暈 [1]。")
        for language in ("en", "id", "vi", "th", "tl"):
            for text in (care_ask.compose(language, "Bisa pusing.", [{"license_number": "X1"}]),
                         care_ask.compose(language, None)):
                self.assertFalse(care_ask.is_chinese(text), text)
        self.assertIn("Jangan menghentikan obat", care_ask.compose("id", "Bisa pusing."))
        self.assertIn("apoteker", care_ask.compose("id", None))

    def test_every_language_is_complete(self):
        for code in ("id", "vi"):
            self.assertEqual(care_ask.TEXT[code].keys(), care_ask.TEXT["en"].keys())
        # 泰文、他加祿文沒有頁面，只缺頁面用的兩句。
        for code in ("th", "tl"):
            self.assertEqual(care_ask.TEXT["en"].keys() - care_ask.TEXT[code].keys(), {"prompt", "ask"})
        for code, item in care_ask.TEXT.items():
            self.assertLessEqual(max(len(item["end"]), len(item["other"])), 20, code)


class ReportToChinese(unittest.TestCase):
    def ask(self, text, *replies, finish="stop"):
        queue = list(replies)
        create = lambda **_: SimpleNamespace(choices=[SimpleNamespace(
            finish_reason=finish, message=SimpleNamespace(content=queue.pop(0)))])
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        client.with_options = lambda **_: client
        with patch.object(t, "chat_client", lambda: client):
            return t.report_to_chinese(text)

    def test_only_foreign_text_is_translated(self):
        for text in ("Muntah 2 kali", "nôn sau bữa trưa", "อาเจียน", "阿嬤 tidak mau makan dan muntah", "ဗိုက်နာတယ်"):
            self.assertTrue(t.needs_chinese(text), text)
        for text in ("午餐後吐了", "吃了 Panadol 後想吐", "", "38.5", "120/80"):
            self.assertFalse(t.needs_chinese(text), text)

    def test_wrong_numbers_or_lost_negation_are_rejected(self):
        source = "Muntah 2 kali, suhu 38,5, tidak pusing"
        self.assertEqual(self.ask(source, "吐了3次，體溫38.5，沒有頭暈", "吐了2次，體溫38.5，沒有頭暈"), "吐了2次，體溫38.5，沒有頭暈")
        self.assertIsNone(self.ask(source, "吐了2次，體溫38.5，頭暈", "vomited 2 times, 38.5"))
        self.assertIsNone(self.ask("pusing", "頭", "頭", finish="length"))


if __name__ == "__main__":
    unittest.main()


class RealModelFindings(unittest.TestCase):
    """2026-12-30 用真的 gpt-oss:20b 測到的情況。"""

    def test_good_reports_are_accepted_and_wrong_symptoms_rejected(self):
        for source, translated, reason in (
                ("Bà bị chóng mặt và đau ngực từ 3 giờ chiều, không ăn được", "長者於下午三點起出現頭暈與胸痛，已無法進食。", None),
                ("Nenek pusing, tidak mau makan, kaki kiri bengkak sejak kemarin", "長者頭暈，拒絕進食，左腳自昨日起腫脹。", None),
                ("Nahilo si lola at nagsuka 2 beses", "奶奶頭暈並且嘔吐兩次。", None),
                ("Nahilo si lola at nagsuka 2 beses", "奶奶拉肚子並且嘔吐兩次。", "symptom"),
                ("Jatuh dua kali, tidak berdarah", "跌倒2次，沒有流血", None),
                ("Jatuh dua kali, tidak berdarah", "跌倒3次，沒有流血", "numbers"),
                ("Muntah 2 kali, tidak demam", "吐了兩次，發燒", "negation_lost")):
            self.assertEqual(t.check_report(source, translated), reason, translated)

    def test_timing_line_is_not_shown_to_caregivers(self):
        self.assertEqual(care_ask.body_of("可能頭痛。\n\nRAG 處理耗時：2.11 秒\n\n資料來源：\nx"), "可能頭痛。")

    def test_grapefruit_uses_the_fixed_name(self):
        fake, sent = model({1: "Không dùng cùng [[1]]."})
        with fake:
            self.assertEqual(t.translate_answer("不可與葡萄柚汁併用。", "vi"), "Không dùng cùng nước ép bưởi chùm (grapefruit).")
