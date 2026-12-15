import unittest
from unittest.mock import Mock

from medications.medication_identity import extract_identity, generic_match
from RAG.rag.ordered_identity import find_identity


class BagSearchTest(unittest.TestCase):
    def setUp(self):
        self.obs = extract_identity("商品名：Example FC Tab 100mg\n學名：Exampledrug\n"
                                    "中文名：範例膜衣錠100毫克\n廠牌：甲")
        self.row = dict(drug_id=1, name_en="Example Film-Coated Tablets 0.1g",
                        name_zh="範例膜衣錠100毫克", ingredient="EXAMPLEDRUG",
                        manufacturer="甲", strength="100mg", dosage_form="膜衣錠")

    def test_lookup(self):
        cur = Mock()
        cur.fetchall.return_value = [(1, 2, "test", self.row["name_zh"], self.row["name_en"],
                                      "甲", "100mg", "膜衣錠", None, "EXAMPLEDRUG", {})]
        self.assertEqual(find_identity(cur, self.obs)["status"], "matched")
        sql, params = cur.execute.call_args.args
        self.assertIn("ILIKE", sql)
        self.assertEqual(params[0], "%exampledrug%")

    def test_conflicts(self):
        obs = dict(self.obs, name_zh="誤讀膜衣錠100毫克")
        self.assertEqual(generic_match(obs, [self.row])["status"], "matched")
        obs["manufacturer"] = "乙"
        result = generic_match(obs, [self.row])
        self.assertEqual(result["reason"], "review_required")
        self.assertNotIn("drug_id", result)

    def test_multiple(self):
        rows = [self.row, dict(self.row, drug_id=2)]
        self.assertEqual(generic_match(self.obs, rows)["status"], "ambiguous")

    def test_reject(self):
        for changes in [dict(ingredient="Exampledrug + Other"), dict(ingredient="ExampledrugX"),
                        dict(strength="200mg"), dict(dosage_form="膠囊"),
                        dict(dosage_form="緩釋膜衣錠")]:
            with self.subTest(changes=changes):
                self.assertEqual(generic_match(self.obs, [dict(self.row, **changes)])["status"],
                                 "not_found")

    def test_no_product_or_conflicting_strength(self):
        for obs in [dict(self.obs, trade_name="", name_zh="", strength="100mg", dosage_form="膜衣錠"),
                    dict(self.obs, strength="200mg")]:
            self.assertEqual(generic_match(obs, [self.row])["status"], "not_found")

    def test_legacy_row(self):
        row = dict(self.row, name_zh="「甲」範例膜衣錠100毫克")
        del row["strength"], row["dosage_form"], row["manufacturer"]
        self.assertEqual(generic_match(self.obs, [row])["status"], "matched")
        self.assertEqual(generic_match(dict(self.obs, manufacturer="乙"), [row])["reason"],
                         "review_required")

    def test_per_tablet_ingredient(self):
        row = dict(self.row, ingredient='每錠 Exampledrug 100mg。')
        self.assertEqual(generic_match(self.obs, [row])['status'], 'matched')
