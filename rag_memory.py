"""Short-lived, patient-scoped memory for leaflet consultation."""
import json
import re
import time
import unicodedata
from contextlib import closing, contextmanager

HISTORY_BUDGET = 8192
MAX_RECENT_MESSAGES = 10
TOPICS = {"interaction", "side_effect", "open", "other"}
KINDS = TOPICS | {"discard", "none", "correction", "allergy", "dose"}
GREETING = re.compile(r"^(你好|您好|嗨|早安|午安|晚安|謝謝|感謝|好的|hi|hello|thanks|thank you)[\s!！。,.，~～]*$", re.I)
PROTECTED = {
    "allergy": re.compile(r"過敏|allerg", re.I),
    "dose": re.compile(r"劑量|服用量|[0-9０-９一二三四五六七八九十半兩]+\s*(?:mg|ml|mcg|毫克|毫升|顆|錠|粒|包|匙|片|次)", re.I),
    "correction": re.compile(r"更正|說錯|改成|應該是|不是.{1,40}是|correction|actually", re.I),
}
INTERACTION = re.compile(r"交互|相互作用|併用|同時吃|一起[吃用服]|搭配|interaction", re.I)
SIDE_EFFECT = re.compile(r"副作用|不良反應|頭暈|side[ -]effect", re.I)


def migrate(cursor):
    cursor.execute("SELECT pg_advisory_xact_lock(873149126)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rag_memory_sessions (
            scope TEXT PRIMARY KEY,
            drug_ids BIGINT[] NOT NULL,
            entries JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            last_activity_at TIMESTAMPTZ NOT NULL,
            expires_at TIMESTAMPTZ NOT NULL
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS rag_memory_expiry_idx
        ON rag_memory_sessions (expires_at)
    """)


def purge(connection_factory):
    with closing(connection_factory()) as connection, connection, connection.cursor() as cursor:
        cursor.execute("DELETE FROM rag_memory_sessions WHERE expires_at <= clock_timestamp()")


@contextmanager
def session(connection_factory, scope):
    """Serialize a consultation across workers with a session-level advisory lock."""
    with closing(connection_factory()) as connection:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (scope,))
            yield MemorySession(cursor, scope) if cursor.fetchone()[0] else None


class MemorySession:
    def __init__(self, cursor, scope):
        self.cursor = cursor
        self.scope = scope

    def load(self):
        self.cursor.execute("""
            SELECT drug_ids, entries FROM rag_memory_sessions
            WHERE scope = %s AND expires_at > clock_timestamp()
        """, (self.scope,))
        return self.cursor.fetchone() or ([], [])

    def clear(self):
        self.cursor.execute("DELETE FROM rag_memory_sessions WHERE scope = %s", (self.scope,))

    def save(self, drug_ids, entries):
        self.cursor.execute("""
            INSERT INTO rag_memory_sessions (scope, drug_ids, entries, last_activity_at, expires_at)
            VALUES (%s, %s, %s::jsonb, clock_timestamp(), clock_timestamp() + interval '30 minutes')
            ON CONFLICT (scope) DO UPDATE SET
                drug_ids = EXCLUDED.drug_ids, entries = EXCLUDED.entries,
                created_at = CASE WHEN rag_memory_sessions.expires_at <= clock_timestamp()
                                  THEN EXCLUDED.created_at ELSE rag_memory_sessions.created_at END,
                last_activity_at = EXCLUDED.last_activity_at, expires_at = EXCLUDED.expires_at
        """, (self.scope, list(drug_ids), json.dumps(entries, ensure_ascii=False)))


def question_key(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"\s+", " ", text).strip().rstrip("?!。！？. ")


def topic(text):
    if INTERACTION.search(text):
        return "interaction"
    if SIDE_EFFECT.search(text):
        return "side_effect"
    return "other"


def ignore_question(question):
    return bool(GREETING.fullmatch(question.strip()))


def remember(entries, question, result):
    if ignore_question(question):
        return entries
    metadata = result.get("memory") or {}
    kind = metadata.get("kind", "none")
    tags = [key for key, pattern in PROTECTED.items() if pattern.search(question)]
    if kind in PROTECTED and kind not in tags:
        tags.append(kind)
    if kind == "discard" and not tags:
        return entries
    if not result.get("sources") and not tags and not result.get("unresolved"):
        return entries
    category = kind if kind in TOPICS else topic(question)
    if not result.get("sources") or result.get("unresolved"):
        category = "open"
    new_entry = {
        "question": question,
        "tags": tags,
        "topic": category,
        "summary": metadata.get("summary", "") if category != "open" else "",
        "at": int(time.time()),
    }
    key = question_key(question)
    merged = [entry for entry in entries if question_key(entry["question"]) != key]
    merged.append(new_entry)
    pinned = [entry for entry in merged if entry["tags"]]
    optional = [entry for entry in merged if not entry["tags"]]
    optional.sort(key=lambda entry: entry["topic"] == "open")
    keep = {id(entry) for entry in pinned + optional[-MAX_RECENT_MESSAGES:]}
    return [entry for entry in merged if id(entry) in keep]


def select(entries, question, budget=HISTORY_BUDGET):
    """Use UTF-8 bytes as a conservative bound for the byte-based model tokenizer."""
    current_topic = topic(question)
    pinned = [i for i, entry in enumerate(entries) if entry["tags"]]
    optional = [i for i, entry in enumerate(entries) if not entry["tags"]]
    optional.sort(key=lambda i: (entries[i]["topic"] == "open",
                                 current_topic != "other" and entries[i]["topic"] == current_topic,
                                 i), reverse=True)
    selected = {}
    remaining = budget - len("歷史脈絡（非證據）：\n".encode("utf-8"))
    for index in pinned + optional:
        entry = entries[index]
        user_statement = json.dumps(entry["question"], ensure_ascii=False)
        if entry["tags"]:
            item = "使用者原話（未驗證，依時間順序）： " + user_statement
        else:
            item = "前次問題：" + " ".join(entry["question"].splitlines())
        cost = len((item + "\n").encode("utf-8"))
        if cost > remaining:
            if entry["tags"]:
                return None, 0, 0
            continue
        remaining -= cost
        selected[index] = item
    for index in pinned + optional:
        if index not in selected:
            continue
        summary = entries[index]["summary"]
        if summary:
            note = "\n前次回答摘要（非證據）：" + " ".join(summary.splitlines())
            cost = len(note.encode("utf-8"))
            if cost <= remaining:
                selected[index] += note
                remaining -= cost
    return "\n".join(selected[i] for i in sorted(selected)), len(selected), budget - remaining
