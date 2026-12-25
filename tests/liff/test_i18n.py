"""LIFF 翻譯表：每個介面字串都有英、印尼、越南三種翻譯，變數不能漏。"""
import json
import re
import unittest
from pathlib import Path

from liff import elder_api

WEB = Path(elder_api.WEB_DIR)
CJK = re.compile(r"[\u4e00-\u9fff]")
# 不經過 t() 的中文：日期格式、送回後端的原值、語言名稱、判斷後端訊息或單位的樣式。
RAW = {"日一二三四五六", "週", "中文", "Language / 語言"}


def table():
    text = (WEB / "i18n.js").read_text(encoding="utf-8")
    return json.loads(text[text.index("window.LIFF_I18N = ") + 19:].rstrip().rstrip(";"))


class I18n(unittest.TestCase):
    def setUp(self):
        self.table = table()
        self.source = (WEB / "app.js").read_text(encoding="utf-8")

    def test_every_entry_has_three_languages_and_same_variables(self):
        for key, values in self.table.items():
            self.assertEqual(len(values), 3, key)
            names = sorted(re.findall(r"\{\w+\}", key))
            for value in values:
                self.assertTrue(value.strip(), key)
                self.assertFalse(CJK.search(value), key)
                self.assertNotRegex(value, r'[<>"]', key)
                self.assertEqual(sorted(re.findall(r"\{\w+\}", value)), names, key)

    def test_every_chinese_string_in_page_is_translated(self):
        code = re.sub(r"/\*.*?\*/", "", self.source, flags=re.S)
        code = re.sub(r"(^|\s)//.*", "", code)
        literals = {x for x in re.findall(r"'([^'\n]*)'", code) if CJK.search(x)}
        missing = {x for x in literals if x not in self.table and x not in RAW and "<" not in x and "$" not in x}
        self.assertEqual(missing, set())

    def test_no_bare_chinese_in_markup(self):
        code = re.sub(r"/\*.*?\*/", "", self.source, flags=re.S)
        code = re.sub(r"(^|\s)//.*", "", code)
        bare = re.findall(r">[^<>$'`]*[\u4e00-\u9fff][^<>$'`]*<", code)
        self.assertEqual(bare, [])

    def test_backend_values_and_messages_are_translated(self):
        wanted = [*elder_api.SLOT_NAMES.values(), *elder_api.SYMPTOMS, *elder_api.STOP_REASONS]
        self.assertEqual([x for x in wanted if x not in self.table], [])


if __name__ == "__main__":
    unittest.main()
