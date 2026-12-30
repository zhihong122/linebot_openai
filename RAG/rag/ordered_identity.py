"""Verified identity matching shared by the medication-bag data paths."""
import re
from medications.medication_identity import bag_identity
from medications.layered_identity import layered_match, recall_pattern
from decimal import Decimal

from medications.medication_identity import _ingredient_tokens, clean, dosage_form, license_digits, license_key, name_pattern, present

PRIORITIES = ("trade_name", "name_zh", "strength", "manufacturer", "ingredient")
OPHTHALMIC_FORMS = {"眼用軟膏", "眼藥膏", "點眼膏劑", "eye ointment", "ophthalmic ointment"}


def identity_key(value):
    return "".join(clean(value).lower().split())


def _matches_name(observed, official, aliases):
    key = identity_key(observed)
    return bool(key) and key in {identity_key(official), *(identity_key(a) for a in aliases)}


def _strength(value):
    """Normalize one explicit strength without conflating mass and concentration."""
    units = {"mcg": ("mass", Decimal("0.001")), "ug": ("mass", Decimal("0.001")),
             "μg": ("mass", Decimal("0.001")), "微克": ("mass", Decimal("0.001")),
             "mg": ("mass", Decimal(1)), "毫克": ("mass", Decimal(1)),
             "g": ("mass", Decimal(1000)), "公克": ("mass", Decimal(1000)),
             "ml": ("volume", Decimal(1)), "毫升": ("volume", Decimal(1)),
             "l": ("volume", Decimal(1000)), "%": ("percent", Decimal(1))}
    match = re.fullmatch(
        r"(\d+(?:\.\d+)?)\s*(mcg|ug|μg|微克|mg|毫克|g|公克|%)"
        r"(?:\s*/\s*(\d+(?:\.\d+)?)?\s*(mg|毫克|g|公克|ml|毫升|l))?",
        clean(value),
    )
    if not match:
        return None
    amount, unit, denominator, denominator_unit = match.groups()
    dimension, scale = units[unit]
    quantity = Decimal(amount) * scale
    if not denominator_unit:
        return (dimension, quantity) if quantity > 0 else None
    divisor_dimension, divisor_scale = units[denominator_unit]
    divisor = Decimal(denominator or 1) * divisor_scale
    if dimension != "mass" or not divisor or not quantity:
        return None
    return (f"mass/{divisor_dimension}", quantity / divisor)


def _strength_profile(value):
    """Preserve the ingredient-to-strength mapping in semicolon-delimited combinations."""
    text = clean(value)
    single = _strength(text)
    if single is not None:
        return single
    components = [part.strip() for part in text.split(";")]
    if len(components) < 2:
        return None
    profile = {}
    for component in components:
        match = re.fullmatch(r"([^0-9]+?)\s+(\d.+)", component)
        if not match:
            return None
        name = identity_key(match[1])
        strength = _strength(match[2])
        if not name or not strength or name in profile:
            return None
        profile[name] = strength
    return "combination", tuple(sorted(profile.items()))


def _form(text):
    return ({"ophthalmic_ointment"}, set()) if clean(text) in OPHTHALMIC_FORMS else dosage_form(text)


def find_identity(cur, observed):
    """Retrieve product candidates linked to a verified leaflet version."""
    observed = bag_identity(observed)
    licensed = present(observed.get("license_number")) and license_key(observed.get("license_number"))
    if observed.get("conflicting_fields") and not licensed:
        return {"status": "not_found", "candidate_ids": []}
    pattern = recall_pattern(observed)
    patterns = tuple(name_pattern(identity_key(observed.get(key))) for key in ("trade_name", "name_zh"))
    cur.execute(
        """
        SELECT v.drug_id, v.source_id, v.license_no, m.name_zh, m.name_en,
               m.manufacturer, m.strength, m.dosage_form, m.package_size, d.ingredient,
               COALESCE((
                   SELECT jsonb_object_agg(a.alias_type, a.names)
                   FROM (
                       SELECT alias_type, array_agg(alias_raw) AS names
                       FROM rag_v2.drug_aliases
                       WHERE license_no = m.license_no AND verified
                       GROUP BY alias_type
                   ) a
               ), '{}'::jsonb)
        FROM rag_v2.drug_master m
        JOIN rag_v2.leaflet_links l USING (license_no)
        JOIN rag_v2.current_leaflet_versions v ON v.drug_id = l.drug_id
             AND v.leaflet_version = l.leaflet_version
        JOIN public.rag_drugs d ON d.id = v.drug_id
        WHERE l.verified
          AND (
              normalize(d.ingredient, NFKC) ILIKE %s ESCAPE '!'
              OR rag_v2.identity_key(m.license_no) LIKE %s
              OR rag_v2.identity_key(m.name_en) LIKE %s ESCAPE '!'
              OR rag_v2.identity_key(m.name_zh) LIKE %s ESCAPE '!'
              OR EXISTS (
                  SELECT 1 FROM rag_v2.drug_aliases a
                  WHERE a.license_no = m.license_no AND a.verified
                    AND ((a.alias_type = 'trade_name' AND a.alias_norm LIKE %s ESCAPE '!')
                      OR (a.alias_type = 'name_zh' AND a.alias_norm LIKE %s ESCAPE '!'))
              )
          )
        """,
        (pattern, license_digits(observed.get("license_number")) if licensed else "", *patterns, *patterns),
    )
    rows = cur.fetchall()
    if pattern or licensed:
        keys = ("drug_id", "source_id", "license_number", "name_zh", "name_en",
                "manufacturer", "strength", "dosage_form", "package_size", "ingredient", "aliases")
        return layered_match(observed, [dict(zip(keys, row)) for row in rows])
    return rank_candidates(observed, rows)


def rank_candidates(observed, rows):
    """Only a unique full match can supply a leaflet. Partial hits are diagnostic."""
    actual_strength = _strength_profile(observed.get("strength"))
    actual_form = _form(observed.get("dosage_form"))
    actual_package = clean(observed.get("package_size"))
    actual_license = license_key(observed.get("license_number"))
    full = []
    partial = []
    for drug_id, source_id, license_no, name_zh, name_en, manufacturer, strength, form, package, ingredient, aliases in rows:
        expected_strength = _strength_profile(strength)
        expected_form = _form(form)
        if actual_license and actual_license != license_key(license_no):
            continue
        if any(actual_form) and any(expected_form) and actual_form != expected_form:
            continue
        if present(actual_package) and present(package) and identity_key(actual_package) != identity_key(package):
            continue
        if actual_strength and expected_strength and actual_strength != expected_strength:
            continue
        exact_names = []
        partial_names = []
        incompatible_name = False
        for field, official in (("trade_name", name_en), ("name_zh", name_zh)):
            value = observed.get(field)
            if not present(value):
                continue
            verified_aliases = aliases.get(field, [])
            if _matches_name(value, official, verified_aliases):
                exact_names.append(field)
            else:
                key = identity_key(value)
                if len(key) >= 3 and any(key in identity_key(name) for name in (official, *verified_aliases)):
                    partial_names.append(field)
                else:
                    incompatible_name = True
        if incompatible_name:
            continue

        strength_match = bool(actual_strength and expected_strength)
        maker = observed.get("manufacturer")
        maker_match = _matches_name(maker, manufacturer, aliases.get("manufacturer", []))
        if present(maker) and present(manufacturer) and not maker_match:
            continue

        observed_ingredient = _ingredient_tokens(observed.get("ingredient"))
        expected_ingredient = _ingredient_tokens(ingredient)
        ingredient_match = bool(observed_ingredient and observed_ingredient == expected_ingredient)
        if present(observed.get("ingredient")) and not ingredient_match:
            continue

        checks = (
            "trade_name" in exact_names + partial_names,
            "name_zh" in exact_names + partial_names,
            strength_match,
            maker_match,
            ingredient_match,
        )
        evidence = [field for field, matched in zip(PRIORITIES, checks) if matched]
        form_match = any(actual_form) and actual_form == expected_form
        corroborated = strength_match and (maker_match or form_match or len(exact_names) == 2)
        partial_confirmed = partial_names and ingredient_match and (maker_match or form_match)
        if actual_license or (corroborated and (exact_names or partial_confirmed)):
            full.append(dict(status="matched", drug_id=drug_id, source_id=source_id,
                             license_number=license_no, name_zh=name_zh, name_en=name_en,
                             matched_fields=evidence))
        else:
            partial.append((len(evidence), drug_id))
    if len(full) == 1:
        return full[0]
    if full:
        return {"status": "ambiguous", "candidate_ids": sorted(row["drug_id"] for row in full)}
    partial.sort(key=lambda row: (-row[0], row[1]))
    return {"status": "not_found", "candidate_ids": [drug_id for _, drug_id in partial]}
