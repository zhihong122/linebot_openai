"""仿單問答的記憶：依使用者與患者分開，沒有時間限制。

保存兩種內容：所有藥品合計的最近 10 則問答，以及使用者說過的重要資訊
（過敏、劑量、更正），後者不受 10 則限制，保留原話並附模型的短摘要。
記憶只用來理解問題，用藥事實每次都重新查仿單。
"""
import json
import re
import time
import unicodedata
from contextlib import closing, contextmanager

HISTORY_BUDGET = 8192
MAX_RECENT_MESSAGES = 10
MAX_QUESTION = 1000
TOPICS = {"interaction", "side_effect", "open", "other"}
KINDS = TOPICS | {"discard", "none", "correction", "allergy", "dose"}
GREETING = re.compile(r"^(你好|您好|嗨|早安|午安|晚安|謝謝|感謝|好的|hi|hello|thanks|thank you|halo|terima kasih|xin chào|cảm ơn|สวัสดี|ขอบคุณ|salamat)[\s!！。,.，~～]*$", re.I)
PROTECTED = {
    "allergy": re.compile(r"過敏|allerg|alergi|dị ứng|แพ้|alerhiya", re.I),
    "dose": re.compile(r"劑量|服用量|[0-9０-９一二三四五六七八九十半兩]+\s*(?:mg|ml|mcg|毫克|毫升|顆|錠|粒|包|匙|片|次|tablets?\b|pills?\b|butir|kali\b|viên|lần|เม็ด|tableta)", re.I),
    "correction": re.compile(r"更正|說錯|改成|應該是|不是.{1,40}是|correction|actually|sebenarnya|maksud saya|thật ra|ý tôi là", re.I),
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
    # 舊版的記憶 30 分鐘到期，而且依藥品分開，新版不會再讀取，過期的在這裡清掉。
    cursor.execute("DELETE FROM rag_memory_sessions WHERE expires_at <= clock_timestamp()")


def scope_key(user_id, patient_id):
    """同一位使用者、同一位患者共用一份記憶；換藥、重新選藥都不清空。"""
    return ("qa", str(user_id), str(patient_id))


def forget(cursor, *, user=None, patient=None, keep_user=None):
    """刪除某位使用者的記憶，或某位患者在其他人那裡的記憶（解除看護、移出家庭時）。"""
    cursor.execute("""
        DELETE FROM rag_memory_sessions
        WHERE scope LIKE '["qa",%%'
          AND (%s::text IS NULL OR scope::jsonb ->> 1 = %s)
          AND (%s::text IS NULL OR scope::jsonb ->> 2 = %s)
          AND (%s::text IS NULL OR scope::jsonb ->> 1 <> %s)
    """, (user, user, patient, patient, keep_user, keep_user))
    return cursor.rowcount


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
            WHERE scope = %s
        """, (self.scope,))
        return self.cursor.fetchone() or ([], [])

    def clear(self):
        self.cursor.execute("DELETE FROM rag_memory_sessions WHERE scope = %s", (self.scope,))

    def save(self, drug_ids, entries):
        self.cursor.execute("""
            INSERT INTO rag_memory_sessions (scope, drug_ids, entries, last_activity_at, expires_at)
            VALUES (%s, %s, %s::jsonb, clock_timestamp(), 'infinity')
            ON CONFLICT (scope) DO UPDATE SET
                drug_ids = EXCLUDED.drug_ids, entries = EXCLUDED.entries,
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


def remember(entries, question, result, *, drug_ids=(), drug=""):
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
        "question": question if len(question) <= MAX_QUESTION else question[:MAX_QUESTION] + "…（原話過長，後面省略）",
        "tags": tags,
        "topic": category,
        "summary": metadata.get("summary", "") if category != "open" else "",
        "drug_ids": sorted(drug_ids),
        "drug": drug,
        "at": int(time.time()),
    }
    # 不同藥品的同一句問題（例如「副作用？」）是兩則。
    key = (question_key(new_entry["question"]), new_entry["drug_ids"])
    merged = [entry for entry in entries
              if (question_key(entry["question"]), entry.get("drug_ids", [])) != key]
    merged.append(new_entry)
    recent = {id(entry) for entry in merged[-MAX_RECENT_MESSAGES:]}
    return [entry for entry in merged if id(entry) in recent or entry["tags"]]


def _line(entry, same_drug):
    """一則紀錄的文字。其他藥品的紀錄用不同開頭，檢索仿單時不會被當成這款藥的前文。"""
    statement = json.dumps(entry["question"], ensure_ascii=False)
    if same_drug:
        return ("使用者原話（未驗證，依時間順序）： " + statement if entry["tags"]
                else "前次問題：" + " ".join(entry["question"].splitlines()))
    label = f"「{entry['drug']}」" if entry.get("drug") else "其他藥品"
    return (f"詢問{label}時的使用者原話（未驗證，依時間順序）： {statement}" if entry["tags"]
            else f"詢問{label}時的問題：" + " ".join(entry["question"].splitlines()))


def select(entries, question, budget=HISTORY_BUDGET, *, drug_ids=()):
    """挑出這一輪要給模型的記憶。

    順序：全部過敏、這款藥的劑量與更正、最近 10 則（新的優先）。放不下時省略較舊的
    一般問答；過敏一定保留。以 UTF-8 bytes 作為 token 數的保守上限。
    """
    wanted = set(drug_ids)

    def same(entry):
        ids = set(entry.get("drug_ids") or ())
        return not ids or bool(ids & wanted)

    newest = range(len(entries) - 1, -1, -1)
    allergies = [i for i in newest if "allergy" in entries[i]["tags"]]
    notes = [i for i in newest if entries[i]["tags"] and i not in allergies and same(entries[i])]
    recent = [i for i in list(newest)[:MAX_RECENT_MESSAGES] if i not in allergies and i not in notes]
    selected = {}
    remaining = budget - len("歷史脈絡（非證據）：\n".encode("utf-8"))
    for index in allergies + notes + recent:
        item = _line(entries[index], same(entries[index]))
        cost = len((item + "\n").encode("utf-8"))
        if cost > remaining and index not in allergies:
            continue
        remaining -= cost
        selected[index] = item
    for index in allergies + notes + recent:
        summary = entries[index]["summary"]
        if index not in selected or not summary:
            continue
        note = "\n前次回答摘要（非證據）：" + " ".join(summary.splitlines())
        cost = len(note.encode("utf-8"))
        if cost <= remaining:
            selected[index] += note
            remaining -= cost
    return "\n".join(selected[i] for i in sorted(selected)), len(selected), budget - remaining
