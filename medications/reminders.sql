BEGIN;
-- IDs are opaque to this extension. Join only to active patients and users.
CREATE TABLE IF NOT EXISTS med_reminder_settings (
    patient text PRIMARY KEY,
    owner_id text NOT NULL,
    enabled_at timestamptz NOT NULL,
    contacts text[] NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS med_reminder_slots (
    token uuid PRIMARY KEY,
    patient text NOT NULL,
    due timestamptz NOT NULL,
    snoozed_until timestamptz,
    UNIQUE(patient,due)
);
CREATE TABLE IF NOT EXISTS med_reminder_delivery (
    slot uuid REFERENCES med_reminder_slots ON DELETE CASCADE,
    stage text NOT NULL,
    recipient text NOT NULL,
    retry_key uuid NOT NULL UNIQUE,
    accepted_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    PRIMARY KEY(slot,stage,recipient)
);
CREATE INDEX IF NOT EXISTS med_reminder_due ON med_reminder_slots(due);
CREATE INDEX IF NOT EXISTS med_reminder_logs_by_slot ON medication_logs
    (patient_id,schedule_id,scheduled_local_date);
CREATE TABLE IF NOT EXISTS med_reminder_worker (
    singleton boolean PRIMARY KEY CHECK (singleton),
    checked_at timestamptz NOT NULL,
    failures integer NOT NULL
);
COMMIT;
