"""Resolve a selected medication to one source record for leaflet consultation."""
import re
import unicodedata

from .db import connection
from .service import drug_name_hints


def _normalized(value):
    return unicodedata.normalize('NFKC', value or '').strip().casefold()


def resolve_medication_names(medications):
    if not medications:
        return {}
    resolved = {}
    with connection() as conn:
        has_catalog = conn.execute(
            "SELECT to_regclass('rag_v2.official_drug_names') IS NOT NULL"
        ).fetchone()[0]
        official_zh = 'COALESCE(n.name_zh, d.name_zh)' if has_catalog else 'd.name_zh'
        official_en = 'COALESCE(n.name_en, d.name_en)' if has_catalog else 'd.name_en'
        join = ("LEFT JOIN rag_v2.official_drug_names n ON n.license_key = "
                "regexp_replace(normalize(d.license_number,NFKC),'[[:space:]]','','g')" if has_catalog else '')
        requests = {}
        for medication in medications:
            label = _normalized(medication['medication_name'])
            dose = _normalized(medication.get('dosage'))
            if not label:
                continue
            label = re.sub(r'^限\s*(?=[a-z])', '', label)
            display = ' '.join(label.split())
            requests.setdefault((display, dose), []).append(str(medication['id']))

        for (label, dose), medication_ids in requests.items():
            token = re.match(r'[a-z][a-z0-9-]{2,}\b', label)
            _, strength = drug_name_hints(f'{label} {dose}')
            if strength:
                strength = strength.replace(r'(?:\.0+)?', r'(?:\.0+)?[[:space:]]*')
            brand = r'\m' + re.escape(token[0]) + r'\M' if token and strength else 'a^'
            rows = conn.execute(f"""
                WITH candidates AS (
                    SELECT d.id, {official_zh} AS name_zh, d.license_number, d.ingredient,
                           lower(normalize(d.name_zh,NFKC)) AS source_zh,
                           lower(normalize(d.name_en,NFKC)) AS source_en,
                           lower(normalize({official_zh},NFKC)) AS official_zh,
                           lower(normalize({official_en},NFKC)) AS official_en
                    FROM public.rag_drugs d {join}
                    WHERE d.is_active AND btrim(d.license_number) <> ''
                      AND EXISTS (SELECT 1 FROM public.rag_chunks c WHERE c.drug_id=d.id)
                )
                SELECT id, name_zh, ingredient FROM candidates
                WHERE (source_zh = %s OR source_en = %s OR official_zh = %s OR official_en = %s
                       OR source_en ~ %s OR official_en ~ %s)
                  AND (%s::text IS NULL OR concat_ws(' ',source_zh,source_en,official_zh,official_en) ~ %s)
                LIMIT 2
            """, (label, label, label, label, brand, brand, strength, strength)).fetchall()
            if len(rows) == 1 and rows[0][1]:
                for medication_id in medication_ids:
                    resolved[medication_id] = {
                        'drug_id': rows[0][0], 'name_zh': rows[0][1], 'ingredient': rows[0][2],
                    }
        # Names that are not an exact product name go through the same layered
        # identity rules as a medication bag; only an automatic match is accepted.
        by_id = {str(m['id']): m for m in medications}
        for medication_id, medication in by_id.items():
            if medication_id in resolved:
                continue
            identity = _layered_identity(conn, medication)
            if identity:
                resolved[medication_id] = identity
    return resolved


def ingredient_guesses(medication):
    """Ingredient text to try, from the record or the printed name, most explicit first.

    Hospitals print either 「Brand 100mg (Generic)」 or 「Generic 100mg (Brand)」, so
    both the parenthesised part and the rest are tried. layered_match decides; a guess
    that is not an ingredient simply matches nothing.
    """
    guesses = []
    generic = medication.get('generic_name')
    if generic and generic.strip() not in ('', '未標示', '未提供', '無法確認'):
        guesses.append(generic)
    name = unicodedata.normalize('NFKC', medication.get('medication_name') or '')
    inside = re.findall(r'[(（]([^()（）]*[A-Za-z][^()（）]*)[)）]', name)
    outside = re.sub(r'[(（][^()（）]*[)）]', ' ', name)
    for text in (*inside, outside):
        text = ' '.join(text.split())
        if re.search(r'[A-Za-z]{4,}', text) and text not in guesses:
            guesses.append(text)
    return guesses


def _layered_identity(conn, medication):
    from medications.layered_identity import layered_match, recall_pattern
    name = medication.get('medication_name') or ''
    for guess in ingredient_guesses(medication):
        observed = {'raw_name': name, 'ingredient': guess, 'strength': medication.get('dosage') or ''}
        observed['name_zh' if re.search(r'[\u3400-\u9fff]', name) else 'trade_name'] = name
        pattern = recall_pattern(observed)
        if not pattern:
            continue
        rows = conn.execute('''
            SELECT d.id, d.source_id, d.license_number, d.name_zh, d.name_en, d.ingredient
            FROM public.rag_drugs d
            WHERE d.is_active AND btrim(d.license_number) <> ''
              AND normalize(d.ingredient, NFKC) ILIKE %s ESCAPE '!'
              AND EXISTS (SELECT 1 FROM public.rag_chunks c WHERE c.drug_id = d.id)
        ''', (pattern,)).fetchall()
        keys = ('drug_id', 'source_id', 'license_number', 'name_zh', 'name_en', 'ingredient')
        result = layered_match(observed, [dict(zip(keys, row)) for row in rows])
        if result['status'] == 'matched':
            row = next(r for r in rows if r[0] == result['drug_id'])
            return {'drug_id': row[0], 'name_zh': row[3], 'ingredient': row[5]}
    return None
