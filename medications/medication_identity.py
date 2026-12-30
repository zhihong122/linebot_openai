"""Conservative drug identity matching using existing names/ingredient/license fields.

No database writes, learned aliases, or model-invented spelling corrections.
"""
import re
import unicodedata
from decimal import Decimal

MISSING = {'', '未標示', '看不清楚', '無法確認', '未提供'}
LABELS = {
    '商品名': 'trade_name', '商品名稱': 'trade_name', '中文名': 'name_zh',
    '中文名稱': 'name_zh', '學名': 'ingredient', '成分': 'ingredient',
    '含量': 'strength', '包裝量': 'package_size', '劑型': 'dosage_form', '廠牌': 'manufacturer',
    '製造廠': 'manufacturer', '許可證字號': 'license_number',
}
STRENGTH_RE = re.compile(
    r'(?<![\d.])(\d+(?:\.\d+)?)\s*(mcg|μg|ug|mg|g|微克|毫克|公克|%)'
    r'(?![a-z])(?:\s*/\s*(\d+(?:\.\d+)?)?\s*(ml|毫升|l|公升)(?![a-z]))?', re.I)


def clean(value):
    return unicodedata.normalize('NFKC', str(value or '')).strip().casefold()


def present(value):
    return str(value or '').strip() not in MISSING


def name_pattern(value):
    key = clean(value)
    if not present(key):
        return None
    return "%" + key.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def extract_identity(name_block):
    """Parse new labeled OCR output; keep legacy combined names readable."""
    result = {'raw_name': name_block.strip()}
    conflicts = []
    for line in name_block.splitlines():
        match = re.match(r'^\s*[・•*\-]?\s*([^：:]+)[：:]\s*(.*)$', line)
        if not match:
            continue
        key = LABELS.get(match.group(1).strip())
        value = match.group(2).strip()
        if key and present(value):
            if key in result and result[key] != value:
                conflicts.append(key)
            result[key] = value
    if conflicts:
        result['conflicting_fields'] = conflicts
    if len(result) == 1:
        # Some OCR responses join brand, generic and Chinese product name with 、.
        parts = [part.strip() for part in name_block.split('、')]
        if (len(parts) == 3 and all(parts)
                and re.search(r'[A-Za-z]', parts[0])
                and re.fullmatch(r'[A-Za-z][A-Za-z0-9 ().,+/-]*', parts[1])
                and re.search(r'[\u3400-\u9fff]', parts[2])):
            result.update(trade_name=parts[0], ingredient=parts[1], name_zh=parts[2])
            return result
        # Old output often joins brand and generic with a semicolon.
        parts = re.split(r'[;；\n]', name_block, maxsplit=1)
        result['trade_name'] = parts[0].strip()
        if len(parts) == 2 and present(parts[1]):
            result['ingredient'] = parts[1].strip()
    return result


def strengths(text):
    """Normalize mass units while preserving concentration denominators."""
    found = set()
    for match in STRENGTH_RE.finditer(clean(text)):
        number, unit, denominator, volume = match.groups()
        amount = Decimal(number)
        if unit in ('g', '公克'):
            amount *= 1000
        elif unit in ('mcg', 'μg', 'ug', '微克'):
            amount /= 1000
        if volume:
            divisor = Decimal(denominator or '1')
            if volume in ('l', '公升'):
                divisor *= 1000
            if divisor == 0:
                found.add(('invalid', 'invalid'))
                continue
            amount /= divisor
        dimension = 'percent' if unit == '%' else 'mg/ml' if volume else 'mg'
        found.add((format(amount.normalize(), 'f'), dimension))
    return found


def dosage_form(text):
    text = clean(text)
    releases = set()
    for name, pattern in (
        ('extended', r'緩釋|持續性|長效|\b(?:sr|xr|er|cr|mr)\b|extended[ -]release|sustained[ -]release'),
        ('enteric', r'腸溶|腸衣|\be\.?\s*c\.?\b|enteric'),
    ):
        if re.search(pattern, text):
            releases.add(name)
    forms = set()
    for name, pattern in (
        ('film_tablet', r'膜衣錠|\bf\.?\s*c\.?\b|film[ -]coated'),
        ('sugar_tablet', r'糖衣錠|\bs\.?\s*c\.?\b|sugar[ -]coated'),
        ('capsule', r'膠囊|\bcaps?(?:ules?)?\b'),
        ('tablet', r'錠|\btabs?(?:lets?)?\b'),
        ('injection', r'注射|\binj(?:ection)?\b'),
        ('liquid', r'口服液|糖漿|\bsyrup\b|\bsolution\b'),
        ('cream', r'乳膏|\bcream\b'),
        ('ointment', r'軟膏|\bointment\b'),
    ):
        if re.search(pattern, text):
            forms.add(name)
    if 'film_tablet' in forms or 'sugar_tablet' in forms:
        forms.discard('tablet')
    return forms, releases


def product_name(text):
    """Separate brand identity from generic annotations, manufacturer and form."""
    text = clean(text)
    text = re.sub(r'「[^」]+」|『[^』]+』|"[^"]+"', ' ', text)
    text = re.sub(r'\([^)]*\)', ' ', text)
    text = STRENGTH_RE.sub(' ', text)
    text = re.sub(r'\b(?:film[ -]coated|sugar[ -]coated|tablets?|tabs?|capsules?|caps?|standard)\b', ' ', text)
    text = re.sub(r'\b[fse]\.?\s*c\.?\b', ' ', text)
    text = re.sub(r'膜衣錠|糖衣錠|腸溶錠|緩釋錠|膠囊|錠劑|錠|片', ' ', text)
    return re.sub(r'[^a-z0-9\u3400-\u9fff]+', '', text)


def license_key(text):
    return re.sub(r'\s+', '', clean(text))


_LICENSE = re.compile(r'([\u3400-\u9fff]*?字)?第?(\d{4,6})號?')


def license_numbers(text):
    """一格裡的所有許可證字號。「衛部藥輸字第028107號／第028108號」是兩個，字別沿用前一個。

    一份仿單涵蓋多個含量時，資料的同一格會寫多個字號，藥袋只印其中一個。
    """
    found, prefix = [], ''
    for match in _LICENSE.finditer(license_key(text)):
        prefix = match.group(1) or prefix
        found.append(f'{prefix}第{int(match.group(2)):06d}號')
    return found


def license_digits(text):
    """給 SQL 縮小範圍用的 LIKE 樣式；讀不出號碼時用整串。"""
    if not license_key(text):
        return None
    numbers = license_numbers(text)
    return f"%{int(numbers[0][-7:-1])}%" if len(numbers) == 1 else license_key(text)


def same_license(printed, official):
    """藥袋印的字號是不是這筆資料的字號。讀不出號碼格式時，退回整串比對。"""
    wanted = license_numbers(printed)
    if len(wanted) != 1:
        return bool(license_key(printed)) and license_key(printed) == license_key(official)
    return wanted[0] in license_numbers(official)


def _ingredient_tokens(text):
    text = STRENGTH_RE.sub(' ', clean(text))
    ignored = {'each', 'contains', 'contain', 'tablet', 'tablets', 'capsule',
               'capsules', 'per', 'equivalent', 'to', 'as', 'and', 'of', 'in'}
    return {token for token in re.findall(r'[a-z][a-z0-9-]*', text) if token not in ignored}


def match_candidate(observed, candidate, *, allow_partial=False):
    """Return evidence only when supplied identity fields do not conflict."""
    if observed.get('conflicting_fields'):
        return None
    trade = observed.get('trade_name', '')
    chinese = observed.get('name_zh', '')
    raw = observed.get('raw_name', '')
    names = ' '.join(str(candidate.get(k) or '') for k in ('name_en', 'name_zh'))
    observed_names = ' '.join(filter(None, (trade, chinese, observed.get('strength'), observed.get('dosage_form'))))
    expected_strength = strengths(names)
    if not expected_strength:
        expected_strength = strengths(candidate.get('ingredient', ''))
    actual_strength = strengths(observed_names + ' ' + observed.get('ingredient', ''))
    # Multiple unequal component strengths need a component-to-strength mapping;
    # do not collapse a combination product into a single dose set.
    if len(actual_strength) > 1 or len(expected_strength) > 1:
        return None
    if actual_strength and expected_strength and actual_strength != expected_strength:
        return None
    actual_forms, actual_release = dosage_form(observed_names)
    expected_forms, expected_release = dosage_form(names)
    # Do not equate SR/ER/enteric formulations with ordinary products.
    if actual_release != expected_release and (actual_release or expected_release):
        return None
    if len(actual_forms) > 1 or len(expected_forms) > 1:
        return None
    if actual_forms and expected_forms and actual_forms != expected_forms:
        # A plain "Tab" may omit a coating; it must not mean a different base form.
        tablets = {'tablet', 'film_tablet', 'sugar_tablet'}
        if not (actual_forms == {'tablet'} and expected_forms <= tablets):
            return None
    manufacturer = clean(observed.get('manufacturer'))
    makers = re.findall(r'[「『"]([^」』"]+)[」』"]', candidate.get('name_zh') or '')
    if manufacturer and makers and manufacturer not in {clean(m) for m in makers}:
        return None
    actual_license = license_key(observed.get('license_number'))
    expected_license = license_key(candidate.get('license_number'))
    if actual_license and actual_license != expected_license:
        return None
    matched = []
    partial = []
    for key, value, expected in (
        ('trade_name', trade, candidate.get('name_en')),
        ('name_zh', chinese, candidate.get('name_zh')),
    ):
        if not present(value) or not expected:
            continue
        left, right = product_name(value), product_name(expected)
        if left and left == right:
            matched.append(key)
        elif (
            allow_partial and candidate.get("name_hit") and len(left or "") >= 3
            and (left in right or clean(value) in clean(expected))
        ):
            partial.append(key)
        else:
            return None
    if not matched and not trade and not chinese and raw:
        return None
    observed_ingredient = observed.get('ingredient', '')
    actual_ingredients = _ingredient_tokens(observed_ingredient)
    expected_ingredients = _ingredient_tokens(candidate.get('ingredient', ''))
    if actual_ingredients and expected_ingredients and actual_ingredients != expected_ingredients:
        return None
    if present(observed_ingredient) and not actual_ingredients:
        compact = re.sub(r'\W', '', clean(observed_ingredient))
        if compact and compact not in re.sub(r'\W', '', clean(candidate.get('ingredient'))):
            return None
    corroboration = []
    if actual_strength and expected_strength:
        corroboration.append('strength')
    if actual_ingredients and expected_ingredients:
        corroboration.append('ingredient')
    if manufacturer and makers:
        corroboration.append('manufacturer')
    if actual_forms and expected_forms:
        corroboration.append('dosage_form')
    if actual_license and expected_license:
        return ['license_number', *matched, *corroboration]
    # A generic ingredient alone is never a product identity.
    if partial and not matched:
        required = {'strength', 'ingredient'}
        if not required.issubset(corroboration) or not (
            {'manufacturer', 'dosage_form'}.intersection(corroboration)
        ):
            return None
        return partial + corroboration
    if not matched or not corroboration:
        return None
    return matched + corroboration


def resolve_medication(observed, candidates, *, allow_partial=False):
    matches = []
    for candidate in candidates:
        evidence = match_candidate(observed, candidate, allow_partial=allow_partial)
        if evidence:
            matches.append((candidate, evidence))
    ids = {candidate['drug_id'] for candidate, _ in matches}
    if len(ids) != 1:
        return {'status': 'ambiguous' if len(ids) > 1 else 'not_found',
                'candidate_ids': sorted(ids)}
    candidate, evidence = matches[0]
    return {'status': 'matched', 'drug_id': candidate['drug_id'],
            'source_id': candidate.get('source_id'), 'matched_fields': evidence,
            'license_number': candidate.get('license_number'),
            'name_zh': candidate.get('name_zh'), 'name_en': candidate.get('name_en')}



def _bag_ingredients(value):
    text = STRENGTH_RE.sub(' ', clean(value))
    text = re.sub(r'^每(?:錠|粒|膠囊|片)\s*(?:含有|含)?', '', text)
    return _ingredient_tokens(value) | set(re.findall(r'[\u3400-\u9fff]+', text))


def ingredient_pattern(observed):
    """Use one selective token for recall. Validate ALL ingredients in Python."""
    tokens = _bag_ingredients(observed.get('ingredient'))
    return name_pattern(max(tokens, key=lambda t: (len(t), t))) if tokens else None


def bag_identity(observed):
    """Recover omitted labels without overwriting explicit evidence."""
    result = dict(observed)
    names = ' '.join(str(result.get(k) or '') for k in ('trade_name', 'name_zh'))
    values = strengths(names)
    explicit = strengths(result.get('strength'))
    conflicts = list(result.get('conflicting_fields', []))
    if ';' in clean(result.get('strength')):
        return result
    if len(values) > 1 or (values and explicit and values != explicit):
        conflicts.append('strength')
    elif values and not present(result.get('strength')):
        match = STRENGTH_RE.search(clean(names))
        # Do not turn an unsupported concentration or combination into a mass.
        if match and not clean(names)[match.end():].lstrip().startswith('/'):
            result['strength'] = match[0]
    forms, release = dosage_form(names)
    given, modifiers = dosage_form(result.get('dosage_form'))
    if len(forms | given) > 1 or (release and modifiers and release != modifiers):
        conflicts.append('dosage_form')
    if (forms or release) and not present(result.get('dosage_form')):
        result['dosage_form'] = names
    if conflicts:
        result['conflicting_fields'] = conflicts
    return result


def generic_match(observed, candidates):
    """Only a unique product may supply a leaflet. Never use SQL rank as proof."""
    observed = bag_identity(observed)
    wanted = _bag_ingredients(observed.get('ingredient'))
    dose = strengths(observed.get('strength'))
    form = dosage_form(observed.get('dosage_form'))
    license_no = license_key(observed.get('license_number'))
    hits = {}
    if observed.get('conflicting_fields'):
        return dict(status='not_found', candidate_ids=[], reason='conflicting_fields')
    for c in candidates:
        if not wanted or wanted != _bag_ingredients(c.get('ingredient')):
            continue
        if license_no and license_no != license_key(c.get('license_number')):
            continue
        if present(observed.get('package_size')) and present(c.get('package_size')) and (
                clean(observed['package_size']) != clean(c['package_size'])):
            continue
        names = ' '.join(str(c.get(k) or '') for k in ('name_en', 'name_zh'))
        source = c.get('strength') or (names if strengths(names) else c.get('ingredient'))
        expected = strengths(source)
        if any('/' in STRENGTH_RE.sub('', clean(v)) for v in (source, observed.get('strength'))):
            continue
        expected_form = dosage_form(c.get('dosage_form') or names)
        if dosage_form(names)[1] - form[1]:
            continue
        if len(dose) != 1 or dose != expected or any(n in ('0', 'invalid') for n, _ in dose):
            continue
        if any(dosage_form(observed.get(k))[1] - form[1] for k in ('trade_name', 'name_zh')):
            continue
        if len(form[0]) != 1 or form != expected_form:
            continue
        aliases = dict(c.get('aliases') or {})
        if not c.get('manufacturer'):
            aliases['manufacturer'] = re.findall(r'[「『"]([^」』"]+)[」』"]', c.get('name_zh') or '')
        evidence = ['ingredient', 'strength', 'dosage_form']
        conflicts = []
        for key, field in [('trade_name', 'name_en'), ('name_zh', 'name_zh'),
                           ('manufacturer', 'manufacturer')]:
            value = observed.get(key)
            options = [c.get(field), *aliases.get(key, [])]
            if not present(value) or not any(map(present, options)):
                continue
            normalize = license_key if key == 'manufacturer' else product_name
            if normalize(value) and normalize(value) in {normalize(x) for x in options}:
                evidence.append(key)
            else:
                conflicts.append(key)
        if license_no:
            evidence.append('license_number')
        if not {'trade_name', 'name_zh', 'license_number'}.intersection(evidence):
            continue
        hits[c['drug_id']] = (c, evidence, conflicts)
    if len(hits) != 1:
        return dict(status='ambiguous' if hits else 'not_found', candidate_ids=sorted(hits),
                    reason='multiple_products' if hits else 'insufficient_evidence')
    c, evidence, conflicts = next(iter(hits.values()))
    if conflicts and not (conflicts == ['name_zh'] and 'manufacturer' in evidence
                          and 'trade_name' in evidence):
        return dict(status='not_found', candidate_ids=list(hits),
                    reason='review_required', conflicting_fields=conflicts)
    return dict(status='matched', matched_fields=evidence, **{
        key: c.get(key) for key in ('drug_id', 'source_id', 'license_number', 'name_zh', 'name_en')
    })
