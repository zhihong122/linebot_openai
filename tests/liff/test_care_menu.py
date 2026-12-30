"""看護新選單：點擊區完整、不重疊，沒有緊急短號；頁面文字與語言開關。"""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from liff import care_api
from Richmenu.caregiver_liff_menus import SIZE, definitions

ROOT = Path(__file__).resolve().parents[2]


class Menu(unittest.TestCase):
    def setUp(self):
        p = patch.dict("os.environ", {"LIFF_ID": "1-test"}); p.start(); self.addCleanup(p.stop)

    def test_areas_tile_without_overlap(self):
        for key, item in definitions("en").items():
            boxes = [a["bounds"] for a in item["menu"]["areas"]]
            for i, a in enumerate(boxes):
                self.assertLessEqual(a["x"] + a["width"], SIZE["width"])
                self.assertLessEqual(a["y"] + a["height"], SIZE["height"])
                for b in boxes[i + 1:]:
                    apart = a["x"] + a["width"] <= b["x"] or b["x"] + b["width"] <= a["x"] \
                        or a["y"] + a["height"] <= b["y"] or b["y"] + b["height"] <= a["y"]
                    self.assertTrue(apart, key)
            grid = sum(b["width"] * b["height"] for b in boxes if b["y"] > 0)
            self.assertEqual(grid, 2500 * (1686 - 254), key)

    def test_sos_opens_page_and_images_exist(self):
        for language in care_api.LANGS:
            items = definitions(language)
            self.assertNotIn("tel:", json.dumps(items))
            self.assertIn("https://liff.line.me/1-test/care/sos", json.dumps(items))
            for item in items.values():
                image = ROOT / "static/caregiver/liff" / item["image"]
                self.assertLess(image.stat().st_size, 1024 * 1024)
                self.assertLessEqual(len(item["menu"]["chatBarText"]), 14)

    def test_languages_can_be_limited(self):
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("CARE_LANGS", None)
            self.assertEqual(care_api.care_languages(), ["en", "zh", "id", "vi"])
            self.assertEqual(care_api.care_language("vi"), "vi")
            self.assertEqual(care_api.care_language("tl"), "en")
            self.assertEqual(care_api.care_language("zh-TW"), "zh")
        with patch.dict("os.environ", {"CARE_LANGS": "en,id"}):
            self.assertEqual(care_api.care_language("id-ID"), "id")
            self.assertEqual(care_api.care_language("vi"), "en")

    def test_page_text_is_complete(self):
        source = (ROOT / "liff/web/care/care-text.js").read_text(encoding="utf-8")
        table = json.loads(source[source.index("{"):source.rindex("}") + 1])
        for key, values in table.items():
            self.assertEqual(len(values), 4, key)
            slots = [sorted(re.findall(r"\{\w+\}", v)) for v in values]
            self.assertTrue(all(s == slots[0] for s in slots), key)
        script = (ROOT / "liff/web/care/care.js").read_text(encoding="utf-8")
        for key in re.findall(r"\bt\('(\w+)'\s*[,)]", script):
            self.assertTrue(key in table, key)

    def test_family_menu_opens_six_pages(self):
        from Richmenu import family_liff_menu as family
        item = family.definitions()["main"]
        areas = item["menu"]["areas"]
        self.assertEqual([a["action"]["uri"].rsplit("/", 1)[1] for a in areas],
                         ["family", "history", "medicines", "calendar", "summary", "settings"])
        self.assertEqual(sum(a["bounds"]["width"] * a["bounds"]["height"] for a in areas), 2500 * (1686 - 254))
        self.assertLess((ROOT / "static/family/liff" / item["image"]).stat().st_size, 1024 * 1024)

    def test_family_publish_plan_apply_and_rollback(self):
        import sys
        from types import SimpleNamespace
        with patch.dict("os.environ", {"CHANNEL_ACCESS_TOKEN": "test", "DATABASE_URL": "x"}):
            from Richmenu import publish_family_liff as pub
        calls = []
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value.fetchall.return_value = [("U-1",), ("U-2",)]
        ok = lambda *a, **k: calls.append(("delete", a[0].rsplit("/", 1)[1])) or SimpleNamespace(status_code=200)
        with patch.dict("os.environ", {"DATABASE_URL": "x"}), patch("psycopg2.connect", return_value=connection), \
                patch.object(pub, "alias_menu", return_value="old"), patch.object(pub.requests, "delete", ok), \
                patch.object(pub, "bulk_link", lambda menu, users: calls.append((menu, users))), \
                patch.object(pub, "create_rich_menu_set", lambda *a: calls.append("create") or {"main": "new"}), patch("builtins.print"):
            for flag, expected in ((None, []), ("--apply", ["create", ("new", ["U-1", "U-2"])]),
                                   ("--rollback", [("delete", "faml_main"), ("old", ["U-1", "U-2"])])):
                calls.clear()
                with patch.object(sys, "argv", ["x"] + ([flag] if flag else [])):
                    pub.main()
                self.assertEqual(calls, expected)

    def test_bulk_link_skips_malformed_ids(self):
        from types import SimpleNamespace
        with patch.dict("os.environ", {"CHANNEL_ACCESS_TOKEN": "test"}):
            from Richmenu import publish_caregiver_liff as pub
        good, sent = "U" + "0a" * 16, []
        post = lambda *a, **k: sent.append(k["json"]["userIds"]) or SimpleNamespace(status_code=202)
        with patch.object(pub.requests, "post", post), patch("builtins.print"):
            self.assertEqual(pub.bulk_link("menu", ["U-test", good, ""]), 1)
            self.assertEqual(pub.bulk_link("menu", ["U-test"]), 0)
        self.assertEqual(sent, [[good]])


if __name__ == "__main__":
    unittest.main()
