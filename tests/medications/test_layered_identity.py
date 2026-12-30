import unittest
from decimal import Decimal

from medications.layered_identity import layered_match, parse_components, recall_pattern, split_salt


def drug(drug_id, name_zh, name_en, ingredient, license_number='', **extra):
    return dict(drug_id=drug_id, source_id=drug_id, name_zh=name_zh, name_en=name_en,
                ingredient=ingredient, license_number=license_number, **extra)


ASCOFEN = drug(10, '「生達」炎立消膜衣錠100毫克', 'Ascofen F.C. Tablets 100mg "Standard"',
               '每錠Aceclofenac 100mg。', '衛署藥製字第057798號')
ACLOPAIN = drug(20, '剋炎痛膜衣錠100毫克', 'Aclopain F.C. Tablets 100mg', '每錠Aceclofenac 100 mg。')
METFORMIN_500 = drug(30, '甲糖錠500毫克', 'Glucoa Tablets 500mg',
                     '每錠含 Metformin Hydrochloride 500mg。賦形劑：Povidone、Magnesium stearate。')
METFORMIN_850 = drug(31, '甲糖錠850毫克', 'Glucoa Tablets 850mg', '每錠含 Metformin Hydrochloride 850mg。')
METFORMIN_XR = drug(32, '甲糖持續性藥效錠500毫克', 'Glucoa XR Tablets 500mg',
                    '每錠含 Metformin Hydrochloride 500mg。')
COMBO = drug(40, '複方膜衣錠', 'Combo F.C. Tablets',
             '每錠含Candesartan cilexetil 16mg及Hydrochlorothiazide 12.5mg。')
APAP = drug(50, '安痛錠500毫克', 'Antong Tablets 500mg', '每錠含 Acetaminophen 500mg。')
CAPSULE = drug(60, '甲膠囊500毫克', 'Alpha Capsules 500mg', '每膠囊含 Metformin Hydrochloride 500mg。')


class Normalization(unittest.TestCase):
    def test_salt_split_and_synonyms(self):
        self.assertEqual(split_salt('Metformin HCl'), ('metformin', 'hydrochloride'))
        self.assertEqual(split_salt('Losartan Potassium'), ('losartan', 'potassium'))
        self.assertEqual(split_salt('Sodium Chloride')[0], 'sodiumchloride')

    def test_leaflet_text_excludes_excipients(self):
        self.assertEqual([b for b, _, _ in parse_components(METFORMIN_500['ingredient'])], ['metformin'])

    def test_strength_units(self):
        mg = parse_components('Exampledrug 100.0 毫克')[0][2]
        self.assertEqual(mg, parse_components('Exampledrug 0.1g')[0][2])
        self.assertEqual(mg, (Decimal('100'), 'mg'))

    def test_alias(self):
        self.assertEqual(parse_components('APAP 500mg')[0][0], 'acetaminophen')
        self.assertEqual(recall_pattern({'ingredient': 'APAP'}), '%acetaminophen%')

    def test_equivalent_amount_is_not_a_component(self):
        parsed = parse_components('Erlotinib hydrochloride 163.9mg（相當於Erlotinib 150mg）')
        self.assertEqual([b for b, _, _ in parsed], ['erlotinib'])


class Layers(unittest.TestCase):
    def test_named_product_auto(self):
        bag = dict(trade_name='Ascofen FC Tab 100mg', name_zh='炎立消膜衣錠100毫克',
                   ingredient='Aceclofenac', strength='100mg', manufacturer='生達')
        result = layered_match(bag, [ASCOFEN, ACLOPAIN])
        self.assertEqual((result['status'], result['outcome'], result['drug_id']), ('matched', 'auto', 10))

    def test_same_generic_without_names_is_pick(self):
        result = layered_match(dict(ingredient='Aceclofenac 100mg', dosage_form='膜衣錠'),
                               [ASCOFEN, ACLOPAIN])
        self.assertEqual((result['status'], result['outcome']), ('ambiguous', 'pick'))
        self.assertEqual(result['candidate_ids'], [10, 20])

    def test_hospital_abbreviation_ranks_first(self):
        result = layered_match(dict(name_zh='"炎立"膜衣錠', ingredient='Aceclofenac 100mg'),
                               [ACLOPAIN, ASCOFEN])
        self.assertEqual(result['candidates'][0]['drug_id'], 10)

    def test_salt_written_differently(self):
        bag = dict(trade_name='Glucoa Tab', ingredient='Metformin HCl', strength='500 mg')
        result = layered_match(bag, [METFORMIN_500, METFORMIN_850])
        self.assertEqual((result['status'], result['drug_id']), ('matched', 30))

    def test_strength_conflict_excludes(self):
        bag = dict(trade_name='Glucoa Tab', ingredient='Metformin', strength='1000mg')
        result = layered_match(bag, [METFORMIN_500, METFORMIN_850])
        self.assertEqual((result['status'], result['reason']), ('not_found', 'contradiction'))

    def test_release_and_form_must_agree(self):
        bag = dict(trade_name='Glucoa Tab', ingredient='Metformin', strength='500mg', dosage_form='錠')
        result = layered_match(bag, [METFORMIN_XR, CAPSULE, METFORMIN_500])
        self.assertEqual(result['drug_id'], 30)
        bag['dosage_form'] = '持續性藥效錠'
        self.assertEqual(layered_match(bag, [METFORMIN_500])['status'], 'not_found')

    def test_combination_needs_every_component(self):
        bag = dict(trade_name='Combo FC', ingredient='Candesartan 16mg、Hydrochlorothiazide 12.5mg')
        self.assertEqual(layered_match(bag, [COMBO])['status'], 'matched')
        for partial in ('Candesartan 16mg', 'Candesartan 16mg、Hydrochlorothiazide 25mg'):
            self.assertEqual(layered_match(dict(bag, ingredient=partial), [COMBO])['status'], 'not_found')

    def test_alias_on_bag(self):
        result = layered_match(dict(trade_name='Antong Tab', ingredient='APAP', strength='500mg'), [APAP])
        self.assertEqual(result['drug_id'], 50)

    def test_single_survivor_without_product_evidence_is_pick(self):
        # The database is incomplete: being the only leaflet left is not proof of identity.
        result = layered_match(dict(trade_name='Unknown Brand', ingredient='Acetaminophen 500mg'), [APAP])
        self.assertEqual((result['outcome'], result['reason']), ('pick', 'product_unverified'))
        result = layered_match(dict(trade_name='Antong', ingredient='Acetaminophen'), [APAP])
        self.assertEqual((result['outcome'], result['reason']), ('pick', 'strength_unverified'))

    def test_license_decides(self):
        bag = dict(ingredient='Aceclofenac 100mg', license_number='衛署藥製字第057798號')
        self.assertEqual(layered_match(bag, [ASCOFEN, ACLOPAIN])['drug_id'], 10)

    def test_license_alone_decides(self):
        result = layered_match(dict(license_number='衛署藥製字第 057798 號'), [ASCOFEN, ACLOPAIN])
        self.assertEqual((result['status'], result['drug_id'], result['matched_fields']),
                         ('matched', 10, ['license_number']))

    def test_found_license_skips_every_other_layer(self):
        # 台灣同藥不同含量、劑型的字號不同，字號查得到就是唯一一款。
        for extra in (dict(ingredient='Metformin 500mg'), dict(ingredient='Aceclofenac', strength='200mg'),
                      dict(ingredient='Aceclofenac 100mg', dosage_form='膠囊'), dict(trade_name='Other')):
            result = layered_match(dict(license_number='衛署藥製字第057798號', **extra), [ACLOPAIN, ASCOFEN])
            self.assertEqual((result['status'], result['drug_id'], result['matched_fields']),
                             ('matched', 10, ['license_number']))

    def test_one_leaflet_with_several_licenses(self):
        verquvo = drug(70, '偉卡沃膜衣錠2.5、5、10毫克', 'Verquvo', 'Vericiguat',
                       '衛部藥輸字第028107號／第028108號／第028109號')
        for number in ('028107', '028108', '028109'):
            bag = dict(license_number=f'衛部藥輸字第{number}號')
            self.assertEqual(layered_match(bag, [ASCOFEN, verquvo])['drug_id'], 70)
        for wrong in ('衛部藥輸字第028106號', '衛署藥製字第028107號'):
            self.assertEqual(layered_match(dict(license_number=wrong), [verquvo])['reason'], 'license_not_found')

    def test_duplicate_rows_of_one_license_are_one_product(self):
        copy = dict(ASCOFEN, drug_id=11)
        self.assertEqual(layered_match(dict(license_number='衛署藥製字第057798號'), [copy, ASCOFEN])['drug_id'], 10)

    def test_missing_license_text_is_ignored(self):
        bag = dict(license_number='未標示', trade_name='Ascofen', ingredient='Aceclofenac 100mg')
        self.assertEqual(layered_match(bag, [ASCOFEN])['status'], 'matched')

    def test_combination_strength_field_in_order(self):
        bag = dict(trade_name='Combo FC', ingredient='Candesartan；Hydrochlorothiazide', strength='16mg; 12.5mg')
        self.assertEqual(layered_match(bag, [COMBO])['status'], 'matched')

    def test_printed_license_not_in_database_refuses(self):
        bag = dict(ingredient='Aceclofenac 100mg', license_number='衛部藥製字第000001號')
        self.assertEqual(layered_match(bag, [ASCOFEN])['reason'], 'license_not_found')

    def test_names_never_exclude(self):
        result = layered_match(dict(trade_name='Totally Different', ingredient='Aceclofenac 100mg'),
                               [ASCOFEN])
        self.assertEqual(result['candidate_ids'], [10])

    def test_no_ingredient_refuses(self):
        self.assertEqual(layered_match(dict(trade_name='Ascofen'), [ASCOFEN])['outcome'], 'refuse')


if __name__ == '__main__':
    unittest.main()
