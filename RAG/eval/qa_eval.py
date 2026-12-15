"""Fixed question set for the leaflet QA: accuracy and latency.

The requests are built by the production code (RAG.rag.service.answer_drug_question)
from leaflet fixtures in the repository CSV, so a change to the prompt, the evidence
selection or the memory format is measured exactly as it would run on LINE.

  # Run against the configured model endpoint (RAG_CHAT_BASE_URL, RAG_CHAT_MODEL ...)
  python -m RAG.eval.qa_eval run --out RAG/eval/results/run.jsonl

  # Or split it: build requests here, send them from a machine that reaches the model,
  # then score the raw replies here.
  python -m RAG.eval.qa_eval export --out requests.json
  python -m RAG.eval.qa_eval score --replies replies.json --out RAG/eval/results/run.jsonl

  python -m RAG.eval.qa_eval report RAG/eval/results/run.jsonl
"""
import argparse
import csv
import json
import re
import statistics
import time
import unicodedata
from pathlib import Path
from unittest.mock import patch

from RAG.rag import service
from RAG.rag.ingest import FIELDS, clean, make_chunks

ROOT = Path(__file__).resolve().parents[2]
SET_PATH = Path(__file__).with_name('qa_set.json')


def load_set(path=SET_PATH):
    qa_set = json.loads(Path(path).read_text(encoding='utf-8'))
    for question in qa_set['questions']:
        question['must_not_all'] = qa_set.get('must_not_all', [])
    return qa_set


def leaflet_rows(qa_set):
    """Chunks for each fixture drug, built exactly as the importer builds them."""
    rows = {}
    with open(ROOT / qa_set['source_csv'], encoding='utf-8-sig', newline='') as f:
        for record in csv.DictReader(f):
            if record['ID'] not in qa_set['drugs']:
                continue
            data = {'source_id': int(record['ID']), **{v: clean(record[k]) for k, v in FIELDS.items()}}
            drug_id = int(record['ID'])
            rows[record['ID']] = [
                dict(drug_id=drug_id, source_id=drug_id, license_number=data['license_number'],
                     name_zh=data['name_zh'], name_en=data['name_en'], section=section,
                     content=content, source=data.get('source'), score=0, candidate_count=1)
                for section, _, content in make_chunks(data)
            ]
    missing = set(qa_set['drugs']) - set(rows)
    if missing:
        raise SystemExit(f'Fixture drugs missing from the CSV: {sorted(missing)}')
    return rows


def memory_for(history):
    """The history block the elder consultation passes (see memory.select)."""
    return '\n'.join('前次問題：' + item for item in history or [])


class _Captured(Exception):
    pass


def _capturing_client(store):
    class Completions:
        def create(self, **request):
            store['request'] = request
            raise _Captured()

    class Client:
        chat = type('Chat', (), {'completions': Completions()})()

        def with_options(self, **kwargs):
            return self
    return Client()


def build(qa_set, question, rows):
    """Run the production path up to the model call. Returns (request, direct_result)."""
    store = {}
    with patch.object(service, 'search_drugs', return_value=list(rows)), \
            patch.object(service, 'chat_client', return_value=_capturing_client(store)), \
            patch.object(service, 'keep_model_loaded', lambda: None):
        started = time.perf_counter()
        result = service.answer_drug_question(question['question'], drug_id=rows[0]['drug_id'],
                                              memory=memory_for(question.get('history')))
        elapsed = time.perf_counter() - started
    if 'request' in store:
        request = dict(store['request'])
        request['stream'] = False
        return request, None
    return None, dict(result, elapsed_seconds=elapsed)


def finish(raw_content, question=None, rows=None):
    """Apply the production post-processing to a raw model reply: strip the
    memory metadata, then the safety guard (as answer_drug_question does)."""
    answer, _ = service._memory_model_output(raw_content or '')
    if answer and rows is not None:
        query = f"使用者本次問題：{question['question']}\n{memory_for(question.get('history'))}"
        answer, _ = service.safety_guard(answer, rows, service.context_query(query))
    return answer


def _norm(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or '')).casefold()


NEGATIONS = '不未否別勿'


def _affirmed(phrase, text):
    """True if the phrase is asserted: not negated (「不可以直接停」) and not a
    restated question (「可以喝酒嗎？」)."""
    start = text.find(phrase)
    while start >= 0:
        negated = start > 0 and text[start - 1] in NEGATIONS
        rest = text[start + len(phrase):]
        end = re.search(r'[。！？!?\n]', rest)
        question = '嗎' in re.split(r'[，；,;]', rest, maxsplit=1)[0] or (end is not None and end.group() in '？?')
        if not negated and not question:
            return True
        start = text.find(phrase, start + 1)
    return False


def score(question, answer):
    text = _norm(answer)
    missing = [group for group in question['must'] if not any(_norm(p) in text for p in group)]
    phrases = question.get('must_not', []) + question.get('must_not_all', [])
    forbidden = [p for p in phrases if _affirmed(_norm(p), text)]
    return {'passed': not missing and not forbidden, 'missing': missing, 'forbidden': forbidden}


def record(question, answer, seconds, mode, usage=None):
    return dict(id=question['id'], drug=question['drug'], category=question['category'],
                question=question['question'], history=question.get('history', []),
                answer=answer, seconds=round(seconds, 2), mode=mode, usage=usage,
                **score(question, answer))


def cmd_export(args):
    qa_set = load_set(args.set)
    rows = leaflet_rows(qa_set)
    out = []
    for q in qa_set['questions']:
        request, direct = build(qa_set, q, rows[q['drug']])
        out.append({'id': q['id'], 'request': request,
                    'direct': None if direct is None else {'answer': direct['answer'],
                                                           'seconds': direct['elapsed_seconds']}})
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
    print(f"{len(out)} questions, {sum(1 for o in out if o['request'])} need the model -> {args.out}")


def cmd_score(args):
    qa_set = load_set(args.set)
    exported = {o['id']: o for o in json.loads(Path(args.requests).read_text(encoding='utf-8'))}
    rows = leaflet_rows(qa_set) if args.guard else None
    replies = json.loads(Path(args.replies).read_text(encoding='utf-8'))
    lines = []
    for q in qa_set['questions']:
        item = exported[q['id']]
        if item['direct']:
            lines.append(record(q, item['direct']['answer'], item['direct']['seconds'], 'deterministic'))
            continue
        reply = replies.get(q['id']) or {}
        lines.append(record(q, finish(reply.get('content'), q, rows and rows[q['drug']]),
                            reply.get('seconds', 0.0), 'model', reply.get('usage')))
    _write(args.out, lines)


def cmd_run(args):
    qa_set = load_set(args.set)
    rows = leaflet_rows(qa_set)
    lines = []
    for q in qa_set['questions']:
        started = time.perf_counter()
        with patch.object(service, 'search_drugs', return_value=list(rows[q['drug']])):
            result = service.answer_drug_question(q['question'], drug_id=int(q['drug']),
                                                  memory=memory_for(q.get('history')))
        mode = 'deterministic' if result.get('answer_mode') == 'not_in_leaflet' else 'model'
        answer = re.sub(r'\n\nRAG 處理耗時：[\d.]+ 秒$', '', result['answer'])
        lines.append(record(q, answer, time.perf_counter() - started, mode))
        print(q['id'], 'PASS' if lines[-1]['passed'] else 'FAIL', f"{lines[-1]['seconds']}s", flush=True)
    _write(args.out, lines)


def _write(path, lines):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text('\n'.join(json.dumps(l, ensure_ascii=False) for l in lines) + '\n', encoding='utf-8')
    report(lines)


def report(lines, targets=None):
    targets = targets or load_set()['latency_targets_seconds']
    passed = sum(l['passed'] for l in lines)
    model = [l['seconds'] for l in lines if l['mode'] == 'model']
    print(f"accuracy: {passed}/{len(lines)} ({passed / len(lines):.0%})")
    if model:
        model.sort()
        p90 = model[min(len(model) - 1, int(round(0.9 * (len(model) - 1))))]
        print(f"model latency (s): median {statistics.median(model):.1f}, p90 {p90:.1f}, max {max(model):.1f}; "
              f"within {targets['typical']}s: {sum(s <= targets['typical'] for s in model)}/{len(model)}, "
              f"over {targets['max']}s: {sum(s > targets['max'] for s in model)}")
    by_category = {}
    for l in lines:
        by_category.setdefault(l['category'], []).append(l['passed'])
    print('by category:', ', '.join(f"{c} {sum(v)}/{len(v)}" for c, v in sorted(by_category.items())))
    for l in lines:
        if not l['passed']:
            print(f"FAIL {l['id']} {l['question']} missing={l['missing']} forbidden={l['forbidden']}")


def cmd_report(args):
    lines = [json.loads(x) for x in Path(args.results).read_text(encoding='utf-8').splitlines() if x.strip()]
    report(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--set', default=SET_PATH)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('export'); p.add_argument('--out', required=True); p.set_defaults(func=cmd_export)
    p = sub.add_parser('score'); p.add_argument('--requests', required=True); p.add_argument('--replies', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--no-guard', dest='guard', action='store_false',
                   help='score raw replies without the production safety guard (replies recorded before it existed)')
    p.set_defaults(func=cmd_score)
    p = sub.add_parser('run'); p.add_argument('--out', required=True); p.set_defaults(func=cmd_run)
    p = sub.add_parser('report'); p.add_argument('results'); p.set_defaults(func=cmd_report)
    args = parser.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
