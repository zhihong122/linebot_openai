"""看護問藥：譯文核對與排版。不連模型。"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from medications import care_ask
from RAG.rag import translate as t


def model(reply, finish="stop"):
    create = lambda **_: SimpleNamespace(choices=[SimpleNamespace(
        finish_reason=finish, message=SimpleNamespace(content=reply))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    client.with_options = lambda **_: client
    return patch.object(t, "chat_client", lambda: client)


class Translate(unittest.TestCase):
    def test_changed_dose_is_rejected(self):
        source = "每次 0.5 錠，一天三次 [4]。"
        with model("Take 0.5 tablet, 3 times a day [4]."):
            self.assertIn("0.5", t.translate(source, "en"))
        for bad in ("Take 5 tablets, 3 times a day [4].", "Take 0.5 tablet, 4 times a day [4].", "Take it 3 times a day [4]."):
            with model(bad):
                self.assertIsNone(t.translate(source, "en"), bad)

    def test_truncated_or_untranslated_is_rejected(self):
        with model("Do not", finish="length"):
            self.assertIsNone(t.translate("不可併用", "en"))
        with model("不可與酒併用。"):
            self.assertIsNone(t.translate("不可與酒併用。", "id"))

    def test_question_number_may_become_chinese(self):
        with model("可以吃兩顆嗎？"):
            self.assertEqual(t.translate("Can he take 2 pills?", "zh"), "可以吃兩顆嗎？")
        with model("可以吃嗎？"):
            self.assertIsNone(t.translate("Can he take 2 pills?", "zh"))


class Compose(unittest.TestCase):
    answer = "可能頭暈 [1]。\n\n資料來源：\n[1] 某藥｜副作用｜衛署\n\n⚠️ 本回答由 AI 產生。"

    def test_body_and_chinese_original(self):
        self.assertEqual(care_ask.body_of(self.answer), "可能頭暈 [1]。")
        text = care_ask.compose("id", self.answer, "Bisa pusing [1].", "有副作用嗎？")
        self.assertTrue(text.startswith("Bisa pusing"))
        self.assertIn(self.answer, text)
        self.assertIn("Jangan menghentikan obat", text)

    def test_failed_translation_says_so(self):
        text = care_ask.compose("vi", self.answer, None, "有副作用嗎？")
        self.assertIn(care_ask.text("vi", "untranslated"), text.split("\n")[0])
        self.assertIn(self.answer, text)

    def test_every_language_is_complete(self):
        for code in ("id", "vi"):
            self.assertEqual(care_ask.TEXT[code].keys(), care_ask.TEXT["en"].keys())
        for code, item in care_ask.TEXT.items():
            self.assertLessEqual(max(len(item["end"]), len(item["other"])), 20, code)


if __name__ == "__main__":
    unittest.main()
