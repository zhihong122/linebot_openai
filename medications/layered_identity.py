"""Layered drug identity matching for medication-bag photos.

Each layer narrows the candidates produced by a recall query; it never widens them.

1. Ingredient (generic name): normalized; salts and hydrates are split off.
   Every active component must match, and no extra component may remain.
2. Strength: number and unit are compared per component (mg == 毫克, 100 == 100.0).
3. Dosage form: tablet / film-coated / capsule / ointment ...; release type
   (extended, enteric) must agree.
4. Trade name and Chinese name: similarity ranking only, never a hard condition.
5. Manufacturer: ranking bonus only.
6. License number: when printed and found, it decides the product directly.

Outcome:
  matched   (outcome=auto)    one candidate left and strength or license verified
  ambiguous (outcome=pick)    several left, or one left without verified strength;
                              the user picks from `candidates`
  not_found (outcome=refuse)  none left; ask a pharmacist

A layer whose field is missing on the bag is skipped, not failed.
"""
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

from medications.medication_identity import (
    STRENGTH_RE, bag_identity, clean, dosage_form, license_key, present, product_name,
)

# Counter-ions and hydration words removed from the END of an ingredient name.
SALT_WORDS = (
    'hydrochloride', 'hcl', 'dihydrochloride', 'hydrobromide', 'hbr',
    'sulfate', 'sulphate', 'bisulfate', 'methylsulfate', 'maleate', 'besylate', 'besilate',
    'mesylate', 'mesilate', 'citrate', 'tartrate', 'bitartrate', 'fumarate', 'hemifumarate',
    'succinate', 'acetate', 'phosphate', 'diphosphate', 'bromide', 'hyclate', 'nitrate',
    'sodium', 'disodium', 'potassium', 'calcium', 'magnesium', 'medoxomil', 'cilexetil',
    'monohydrate', 'dihydrate', 'trihydrate', 'sesquihydrate', 'hemihydrate', 'hydrate', 'anhydrous',
)
SALT_SYNONYMS = {'hcl': 'hydrochloride', 'hbr': 'hydrobromide', 'sulphate': 'sulfate',
                 'besilate': 'besylate', 'mesilate': 'mesylate'}
_SALT = re.compile(r'(?:\s+(?:' + '|'.join(SALT_WORDS) + r'))+\s*$')

# Abbreviations and international names from the handoff examples. Item 5 replaces
# this with a table generated from the government Chinese/English product data.
ALIASES = {
    'apap': 'acetaminophen',
    'paracetamol': 'acetaminophen',
}

_PER_UNIT = re.compile(r'每[^。含\n]{0,16}?(?:含有|含)\s*[：:]?|每\s*(?:錠|粒|顆|膠囊|片|包|劑|支|瓶|公克|mL|ml)\s*(?=[A-Za-z])')
_EXCIPIENT = re.compile(r'賦形劑|excipients?|inactive ingredients?', re.I)
_SPLIT = re.compile(r'[、，,；;+＋/]|及|與|\band\b', re.I)
_LEAD = re.compile(r'^(?:本品)?.*?規格')
_DECIMAL = Decimal('0.0001')
TABLETS = {'tablet', 'film_tablet', 'sugar_tablet'}
MAX_CHOICES = 10
# Auto-confirm needs the product itself corroborated, because the leaflet database
# covers only part of the market: "one product left" may just mean the real one is missing.
NAME_CONFIRM = 0.6
EXTRA_FORMS = (
    ('gel', r'凝膠|\bgel\b'),
    ('granule', r'顆粒|\bgranules?\b'),
    ('powder', r'散劑|粉劑|(?<![乳軟])散$|\bpowder\b'),
    ('eye_drops', r'點眼|眼藥水|\beye drops?\b|ophthalmic solution'),
    ('injection', r'注射|凍晶|\binj(?:ection)?\b|\bvials?\b'),
    ('cream', r'乳膏|\bcream\b'),
    ('ointment', r'軟膏|\bointment\b'),
)


def _quantity(number, unit):
    """Return (amount in mg, 'mg') or a non-mass dimension; None if unusable."""
    try:
        amount = Decimal(number)
    except InvalidOperation:
        return None
    unit = clean(unit)
    if unit in ('g', '公克'):
        amount *= 1000
    elif unit in ('mcg', 'μg', 'ug', '微克'):
        amount /= 1000
    elif unit == '%':
        return (amount.quantize(_DECIMAL).normalize(), 'percent')
    elif unit not in ('mg', '毫克'):
        return None
    if amount <= 0:
        return None
    return (amount.quantize(_DECIMAL).normalize(), 'mg')


def split_salt(name):
    """'Metformin HCl' -> ('metformin', 'hcl'); 'Sodium Chloride' stays whole."""
    text = re.sub(r'\([^)]*\)|（[^）]*）|相當於.*$', ' ', clean(name))
    text = re.sub(r'[^a-z0-9㐀-鿿\s-]', ' ', text)
    text = ' '.join(text.split())
    match = _SALT.search(text)
    base = text[:match.start()].strip() if match else text
    if not base:  # the whole name is a salt word, e.g. "Potassium"
        return text, ''
    salt = ' '.join(SALT_SYNONYMS.get(w, w) for w in match.group(0).split()) if match else ''
    base = ALIASES.get(base.replace(' ', ''), base)
    return base.replace(' ', '').replace('-', ''), salt


def _active_text(text):
    text = unicodedata.normalize('NFKC', str(text or ''))
    excipient = _EXCIPIENT.search(text)
    if excipient:
        text = text[:excipient.start()]
    return text


def parse_components(text, strength=None):
    """Active components as [(base, salt, strength_or_None)], or [] if unparseable.

    Accepts leaflet text ("每錠含 A 25mg、B 1mg。賦形劑：…"), bag text
    ("Metformin HCl 500mg"), and semicolon profiles ("A 8mg; B 12.5mg").
    A separate `strength` value applies only to a single component.
    """
    text = _active_text(text)
    clauses = [c for c in re.split(r'[。\n]', text) if c.strip()]
    if any(_PER_UNIT.search(c) for c in clauses):
        clauses = [c for c in clauses if _PER_UNIT.search(c)]
    components = []
    for clause in clauses[:1]:  # several "每錠含" clauses = several products in one leaflet
        clause = _PER_UNIT.split(clause, 1)[-1]
        for part in _SPLIT.split(clause):
            part = part.strip(' ：:')
            if part.startswith(('相當於', 'eq', 'equivalent', '(', '（')):
                continue  # an equivalent amount of the same ingredient, not a component
            if not part or '每' in part or re.match(r'\d', part) or not re.search(r'[A-Za-z㐀-鿿]', part):
                continue
            match = STRENGTH_RE.search(part)
            dose = None
            name = part
            if match and not match.group(4):
                dose = _quantity(match.group(1), match.group(2))
                name = part[:match.start()]
            name = re.sub(r'\b(?:eq\.?|equivalent)\b.*$', '', name, flags=re.I)
            base, salt = split_salt(name)
            if base and re.search(r'[a-z㐀-鿿]', base):
                components.append((base, salt, dose))
    if len(components) > 1 and all(d is None for _, _, d in components) and present(strength):
        # "A；B" with strength "8mg; 12.5mg" or "A 8mg; B 12.5mg": map in order or by name.
        named = {b: d for b, _, d in parse_components(strength)}
        if all(named.get(b) for b, _, _ in components):
            return [(b, salt, named[b]) for b, salt, _ in components]
        doses = [STRENGTH_RE.search(clean(part)) for part in re.split(r'[;；,，+＋/]', str(strength))]
        doses = [_quantity(m.group(1), m.group(2)) for m in doses if m and not m.group(4)]
        if len(doses) == len(components) and all(doses):
            return [(b, salt, d) for (b, salt, _), d in zip(components, doses)]
    if len(components) == 1 and components[0][2] is None and present(strength):
        match = STRENGTH_RE.search(clean(strength))
        if match and not match.group(4):
            base, salt, _ = components[0]
            components = [(base, salt, _quantity(match.group(1), match.group(2)))]
    return components


def all_profiles(text):
    """Leaflets covering several strengths ("本PDF涵蓋兩種規格") yield several profiles."""
    text = _active_text(text)
    clauses = [c for c in re.split(r'[。\n]', text) if _PER_UNIT.search(c)]
    if len(clauses) < 2:
        return [parse_components(text)]
    return [parse_components(c) for c in clauses]


def _name_strength(candidate):
    names = ' '.join(str(candidate.get(k) or '') for k in ('name_en', 'name_zh'))
    found = set()
    for match in STRENGTH_RE.finditer(clean(names)):
        if not match.group(4):
            dose = _quantity(match.group(1), match.group(2))
            if dose:
                found.add(dose)
    return found


GENERIC_WORDS = {'tablet', 'tablets', 'tab', 'tabs', 'capsule', 'capsules', 'cap', 'caps', 'coated',
                 'film', 'sugar', 'injection', 'solution', 'syrup', 'cream', 'ointment', 'standard'}


def _brand_words(text, ingredients):
    words = set(re.findall(r'[a-z][a-z0-9-]{3,}', clean(text)))
    return {w for w in words if w not in GENERIC_WORDS and w.replace('-', '') not in ingredients}


def _similarity(observed, candidate):
    # A brand word shared by both names (not an ingredient) is strong product evidence,
    # wherever it sits: 「Aceclofenac 100mg (Ascofen)」 vs 「Ascofen F.C. Tablets」.
    ingredients = {b for profile in all_profiles(candidate.get('ingredient')) for b, _, _ in profile}
    ingredients |= {b for b, _, _ in parse_components(observed.get('ingredient'))}
    printed = ' '.join(str(observed.get(k) or '') for k in ('trade_name', 'name_zh', 'raw_name'))
    official = ' '.join(str(candidate.get(k) or '') for k in ('name_en', 'name_zh'))
    if _brand_words(printed, ingredients) & _brand_words(official, ingredients):
        return 0.95
    def without_ingredients(text):
        for base in sorted(ingredients, key=len, reverse=True):
            if len(base) >= 4:
                text = text.replace(base, '')
        return text

    best = 0.0
    for key, field in (('trade_name', 'name_en'), ('name_zh', 'name_zh')):
        left = without_ingredients(product_name(observed.get(key))) if present(observed.get(key)) else ''
        right = without_ingredients(product_name(candidate.get(field)))
        if left and right:
            ratio = 1.0 if left == right else SequenceMatcher(None, left, right).ratio()
            if len(left) >= 3 and (left in right or right in left):
                ratio = max(ratio, 0.9)
            best = max(best, ratio)
    return best


def _maker_hit(observed, candidate):
    maker = license_key(observed.get('manufacturer'))
    if not maker or not present(observed.get('manufacturer')):
        return False
    options = [candidate.get('manufacturer'), *(candidate.get('aliases') or {}).get('manufacturer', [])]
    options += re.findall(r'[「『"]([^」』"]+)[」』"]', ' '.join(
        str(candidate.get(k) or '') for k in ('name_zh', 'name_en')))
    return any(license_key(o) and license_key(o) == maker for o in options if present(o))


def forms_of(text):
    forms, release = dosage_form(text)
    text = clean(text)
    extra = {name for name, pattern in EXTRA_FORMS if re.search(pattern, text)}
    if extra - {'injection', 'cream', 'ointment'}:
        forms = {f for f in forms if f not in TABLETS}
    return forms | extra, release


def _form_conflict(observed_form, candidate):
    names = ' '.join(str(candidate.get(k) or '') for k in ('name_en', 'name_zh'))
    forms, release = observed_form
    expected_forms, expected_release = forms_of(candidate.get('dosage_form') or names)
    if release != expected_release and (release or dosage_form(names)[1]):
        return True
    if len(forms) == 1 and len(expected_forms) == 1 and forms != expected_forms:
        # A plain "錠/Tab" on a bag may omit the coating, but never another base form.
        return not (forms == {'tablet'} and expected_forms <= TABLETS)
    return False


def _strength_check(wanted, candidate):
    """Return 'verified', 'unknown' or 'conflict' for the strength layer."""
    observed = {base: dose for base, _, dose in wanted}
    if not any(observed.values()):
        return 'unknown'
    profiles = []
    if present(candidate.get('strength')):
        profile = parse_components(candidate['strength'])
        match = STRENGTH_RE.search(clean(candidate['strength']))
        if not profile and len(wanted) == 1 and match and not match.group(4):
            profile = [(wanted[0][0], '', _quantity(match.group(1), match.group(2)))]
        profiles.append(profile)
    profiles += all_profiles(candidate.get('ingredient'))
    name_doses = _name_strength(candidate)
    verified = False
    for profile in profiles:
        expected = {base: dose for base, _, dose in profile if dose}
        if not expected:
            continue
        if len(wanted) == 1 and len(expected) == 1:
            expected = {wanted[0][0]: next(iter(expected.values()))}
        if all(observed[b] is None or expected.get(b) in (None, observed[b]) for b in observed):
            if any(observed[b] and expected.get(b) == observed[b] for b in observed):
                verified = True
                break
        else:
            continue
    if verified:
        return 'verified'
    if any(p for p in profiles if any(d for _, _, d in p)):
        return 'conflict'
    if len(wanted) == 1 and name_doses:
        return 'verified' if observed[wanted[0][0]] in name_doses else 'conflict'
    return 'unknown'


def layered_match(observed, candidates):
    observed = bag_identity(observed)
    wanted = parse_components(observed.get('ingredient'), observed.get('strength'))
    license_no = license_key(observed.get('license_number')) if present(observed.get('license_number')) else ''
    if license_no:
        # Layer 6 first: a printed license selects the product. The other layers
        # still run on it, so an OCR misread that contradicts the bag is refused.
        candidates = [c for c in candidates if license_key(c.get('license_number')) == license_no]
        if not candidates:
            return dict(status='not_found', outcome='refuse', candidate_ids=[], reason='license_not_found')
        if not wanted:
            ids = sorted({c['drug_id'] for c in candidates})
            if len(ids) > 1:
                choices = [dict(drug_id=c['drug_id'], name_zh=c.get('name_zh'), name_en=c.get('name_en'),
                                license_number=c.get('license_number'), score=0.0) for c in candidates]
                return dict(status='ambiguous', outcome='pick', candidate_ids=ids, candidates=choices[:MAX_CHOICES],
                            total_candidates=len(ids), reason='multiple_products')
            c = candidates[0]
            return dict(status='matched', outcome='auto', matched_fields=['license_number'], **{
                k: c.get(k) for k in ('drug_id', 'source_id', 'license_number', 'name_zh', 'name_en')})
    if not wanted:
        return dict(status='not_found', outcome='refuse', candidate_ids=[], reason='no_ingredient')
    if len({b for b, _, _ in wanted}) != len(wanted):
        return dict(status='not_found', outcome='refuse', candidate_ids=[], reason='duplicate_ingredient')
    names = ' '.join(str(observed.get(k) or '') for k in ('trade_name', 'name_zh'))
    form = forms_of(' '.join(filter(None, (observed.get('dosage_form'), names))))
    survivors = []
    dropped = {'ingredient': 0, 'strength': 0, 'dosage_form': 0}
    for candidate in candidates:
        # Layer 1: same set of active bases; a printed salt must not contradict.
        options = all_profiles(candidate.get('ingredient'))
        if present(candidate.get('strength')):
            options.append(parse_components(candidate['strength']))
        bases = {b for b, _, _ in wanted}
        salts = {b: s for b, s, _ in wanted}
        layer1 = False
        for profile in options:
            expected = {b: s for b, s, _ in profile}
            if set(expected) == bases and not any(
                    salts[b] and expected[b] and salts[b] != expected[b] for b in bases):
                layer1 = True
                break
        if not layer1:
            dropped['ingredient'] += 1
            continue
        # Layer 2: strength per component.
        strength = _strength_check(wanted, candidate)
        if strength == 'conflict':
            dropped['strength'] += 1
            continue
        # Layer 3: dosage form and release type.
        if _form_conflict(form, candidate):
            dropped['dosage_form'] += 1
            continue
        evidence = ['ingredient'] + (['strength'] if strength == 'verified' else [])
        if any(form) and any(forms_of(candidate.get('dosage_form') or ' '.join(
                str(candidate.get(k) or '') for k in ('name_en', 'name_zh')))):
            evidence.append('dosage_form')
        similarity = _similarity(observed, candidate)
        maker = _maker_hit(observed, candidate)
        if similarity >= 0.999:
            evidence.append('name')
        if maker:
            evidence.append('manufacturer')
        license_hit = bool(license_no) and license_no == license_key(candidate.get('license_number'))
        if license_hit:
            evidence.append('license_number')
        survivors.append(dict(candidate=candidate, evidence=evidence, strength=strength,
                              score=similarity + (0.2 if maker else 0.0), license_hit=license_hit,
                              product=similarity >= NAME_CONFIRM or maker))

    # Layer 6: a printed license number that is found decides directly.
    licensed = [s for s in survivors if s['license_hit']]
    if license_no and licensed:
        survivors = licensed
    elif license_no and survivors:
        # Printed but not in the database: the product is not here; do not substitute.
        return dict(status='not_found', outcome='refuse', candidate_ids=[], reason='license_not_found')
    # Layers 4-5 rank only; a single product id can appear in several rows.
    by_id = {}
    for item in sorted(survivors, key=lambda s: (-s['score'], s['candidate']['drug_id'])):
        by_id.setdefault(item['candidate']['drug_id'], item)
    ranked = list(by_id.values())
    if not ranked:
        reason = ('license_conflict' if license_no else
                  'contradiction' if dropped['strength'] or dropped['dosage_form'] else 'insufficient_evidence')
        return dict(status='not_found', outcome='refuse', candidate_ids=[], reason=reason, dropped=dropped)
    top = ranked[0]
    # Names never exclude, but a product named on the bag that only one survivor matches
    # decides between products of the same ingredient, strength and form.
    decisive = len(ranked) == 1 or not any(item['product'] for item in ranked[1:])
    if decisive and (top['license_hit'] or (top['strength'] == 'verified' and top['product'])):
        c = top['candidate']
        return dict(status='matched', outcome='auto', matched_fields=top['evidence'], **{
            k: c.get(k) for k in ('drug_id', 'source_id', 'license_number', 'name_zh', 'name_en')})
    choices = [dict(drug_id=s['candidate']['drug_id'], name_zh=s['candidate'].get('name_zh'),
                    name_en=s['candidate'].get('name_en'),
                    license_number=s['candidate'].get('license_number'),
                    score=round(s['score'], 3)) for s in ranked[:MAX_CHOICES]]
    return dict(status='ambiguous', outcome='pick', candidate_ids=sorted(by_id),
                candidates=choices, total_candidates=len(ranked),
                reason='multiple_products' if len(ranked) > 1 else (
                    'strength_unverified' if top['strength'] != 'verified' else 'product_unverified'))


def recall_pattern(observed):
    """One selective LIKE token for SQL recall: the longest non-salt word of an
    active ingredient, as written (so it still matches the raw leaflet text)."""
    if not parse_components(observed.get('ingredient')):
        return None
    text = STRENGTH_RE.sub(' ', clean(_active_text(observed.get('ingredient'))))
    words = [w for w in re.findall(r'[a-z][a-z0-9]{3,}|[\u3400-\u9fff]{2,}', text)
             if w not in SALT_WORDS and w not in ('each', 'tablet', 'tablets', 'capsule', 'capsules')]
    if not words:
        return None
    word = max(words, key=lambda w: (len(w), w))
    word = ALIASES.get(word, word)
    return '%' + word.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
