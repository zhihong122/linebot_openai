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
    return resolved
