CREATE TABLE IF NOT EXISTS rag_v2.official_drug_names (
    license_key text PRIMARY KEY,
    name_zh text NOT NULL CHECK (btrim(name_zh) <> ''),
    name_en text NOT NULL CHECK (btrim(name_en) <> ''),
    updated_at timestamptz NOT NULL DEFAULT now()
);
