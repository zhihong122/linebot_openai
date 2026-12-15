"""Self-match evaluation of drug identity matching on the leaflet CSV.

Each leaflet with a parseable active-ingredient clause becomes a simulated bag
(active ingredients with strengths, optionally its own Chinese/English names),
then is matched against all leaflets. Outcomes:
  auto:self / auto:WRONG          matched (WRONG must stay 0)
  pick:self_listed / SELF_MISSING candidate list shown to the user
  refuse:<reason>                 no candidate; ask a pharmacist

Usage: python3 -m RAG.eval_identity_selfmatch [csv_path]
Limit: simulated bags are clean text, not OCR output; real photos need separate testing.
"""
import collections
import csv
import re
import sys

from medications.layered_identity import layered_match
from medications.medication_identity import generic_match

DEFAULT_CSV = 'RAG/data/drug_documents_20261021_083203.csv'


def load(path):
    rows = list(csv.DictReader(open(path, encoding='utf-8-sig')))
    candidates = [dict(drug_id=int(r['ID']), source_id=int(r['ID']), license_number=r['許可證字號'],
                       name_zh=r['中文品名'], name_en=r['英文品名'], ingredient=r['成分']) for r in rows]
    return rows, candidates


def simulated_bag(row, names):
    match = re.search(r'(?:含|每(?:錠|粒|膠囊|包))\s*([A-Za-z][^。\n]*?\d(?:\.\d+)?\s*(?:mg|g|mcg))\s*(?:[。\n]|$|\()',
                      row['成分'])
    if not match or '賦形劑' in match[1]:
        return None
    bag = dict(raw_name=row['中文品名'], ingredient=match[1])
    if names:
        bag.update(name_zh=row['中文品名'], trade_name=row['英文品名'])
    return bag


def evaluate(matcher, rows, candidates, names):
    out = collections.Counter()
    for row, own in zip(rows, candidates):
        bag = simulated_bag(row, names)
        if not bag:
            continue
        result = matcher(bag, candidates)
        if result['status'] == 'matched':
            out['auto:self' if result['drug_id'] == own['drug_id'] else 'auto:WRONG'] += 1
        elif result['status'] == 'ambiguous':
            out['pick:self_listed' if own['drug_id'] in result['candidate_ids'] else 'pick:SELF_MISSING'] += 1
        else:
            out['refuse:' + result.get('reason', '?')] += 1
    return out


def main(path=DEFAULT_CSV):
    rows, candidates = load(path)
    for label, matcher in (('generic_match (old)', generic_match), ('layered_match', layered_match)):
        for names in (True, False):
            out = evaluate(matcher, rows, candidates, names)
            total = sum(out.values())
            share = {k: f'{v} ({v / total:.0%})' for k, v in sorted(out.items())}
            print(f'{label:20} names={names!s:5} n={total}', share)


if __name__ == '__main__':
    main(*sys.argv[1:])
