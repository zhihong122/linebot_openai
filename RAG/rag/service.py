"""Drug RAG: exact drug identification + PostgreSQL text/vector retrieval + grounded response."""
import logging
import os
import re
import time
from .db import connection
from . import config

SECTION_KEYWORDS = {
 '藥物交互作用':['一起吃','一起用','併用','交互','衝突','相互作用','搭配'],
 '禁忌':['禁忌','不能吃','不可以吃','不適合','過敏','禁用'],
 '副作用':['副作用','不良反應','不舒服','頭暈'],
 '用法用量':['用法','用量','一天幾次','怎麼吃','怎麼用','劑量'],
 '食物／酒精注意':['酒精','喝酒','食物','飯前','飯後','葡萄柚'],
 '適應症':['治療','功效','用途','什麼病','適應症'],
 '成分':['成分','學名','含有'],
 '警語／注意事項':['注意','孕婦','哺乳','小孩','腎臟','肝臟']
}

def openai_client():
    """Optional separate OpenAI embedding client (gpt-oss itself does not embed)."""
    if not os.getenv('OPENAI_API_KEY'):
        return None
    from openai import OpenAI
    return OpenAI(api_key=os.environ['OPENAI_API_KEY'], timeout=35)


def chat_client():
    """OpenAI-compatible gpt-oss-20b server (Ollama/local/cloud)."""
    from openai import OpenAI
    headers = {}
    if bool(config.CF_ACCESS_CLIENT_ID) != bool(config.CF_ACCESS_CLIENT_SECRET):
        raise ValueError('CF_ACCESS_CLIENT_ID 和 CF_ACCESS_CLIENT_SECRET 必須同時設定')
    if config.CF_ACCESS_CLIENT_ID:
        if not config.CHAT_BASE_URL.startswith('https://'):
            raise ValueError('Cloudflare Access 連線必須使用 HTTPS URL')
        headers = {
            'CF-Access-Client-Id': config.CF_ACCESS_CLIENT_ID,
            'CF-Access-Client-Secret': config.CF_ACCESS_CLIENT_SECRET,
        }
    return OpenAI(
        default_headers=headers,
        base_url=config.CHAT_BASE_URL,
        api_key=config.CHAT_API_KEY,
        timeout=config.CHAT_TIMEOUT,
        max_retries=1,
    )

FOOD_SECTION = '食物／酒精注意'
FOOD_QUESTION = re.compile(r'食物|飲食|飲品|飲料|酒精|喝酒|酒類|葡萄柚|飯前|飯後|不能吃什[麼麽]|不可以吃什[麼麽]|忌口')


def wanted_sections(question):
    current = question.split('使用者本次問題：', 1)[-1].split('\n前次問題：', 1)[0]
    if FOOD_QUESTION.search(current):
        return [FOOD_SECTION]
    matched=[sec for sec,words in SECTION_KEYWORDS.items() if any(w in current for w in words)]
    return matched or []

def _public_row(r):
    return {'drug_id':r[0],'source_id':r[1],'license_number':r[2], 'name_zh':r[3],
            'name_en':r[4], 'section':r[5], 'content':r[6], 'source':r[7],
            'score':round(float(r[8]),4)}

def drug_name_hints(question):
    """Recognize a complete English brand token and an explicitly stated strength."""
    ignored = {"what", "which", "does", "have", "with", "side", "effect", "effects",
               "drug", "medicine", "capsule", "capsules", "tablet", "tablets",
               "hard", "soft", "standard", "the", "and", "for", "how", "can",
               "take", "use", "are", "this", "that", "about", "mg", "mcg"}
    words = [w.lower() for w in re.findall(r"\b[A-Za-z][A-Za-z0-9-]{2,}\b", question)
             if w.lower() not in ignored]
    brand = r"\m(?:" + "|".join(re.escape(w) for w in words) + r")\M" if words else r"a^"
    match = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(mcg|mg|ug|g|微克|毫克|公克)(?![A-Za-z])", question, re.I)
    strength = None
    if match:
        number = format(float(match.group(1)), ".15g")
        unit = match.group(2).lower()
        aliases = {"mg": "mg|毫克", "毫克": "mg|毫克", "g": "g|公克", "公克": "g|公克",
                   "mcg": "mcg|ug|微克", "ug": "mcg|ug|微克", "微克": "mcg|ug|微克"}[unit]
        strength = r"(^|[^0-9.])" + re.escape(number) + r"(?:\.0+)?(?:" + aliases + r")([^a-z]|$)"
    return brand, strength


def search_drugs(question, top_k=None, use_vectors=True, *, drug_id=None):
    """Full-text + trigram drug matching, optional pgvector. Never requires API key."""
    question=(question or '').strip()
    if not question: return []
    top_k=top_k or config.TOP_K
    sections=wanted_sections(question)
    brand, strength = drug_name_hints(question)
    client=openai_client() if use_vectors and config.USE_EMBEDDINGS else None
    vector=None
    if client:
        try:
            emb=client.embeddings.create(model=config.EMBEDDING_MODEL,input=question,dimensions=config.EMBEDDING_DIM)
            vector=emb.data[0].embedding
        except Exception:
            vector=None
    with connection() as conn, conn.cursor() as cur:
        if drug_id is not None:
            ids = [drug_id]
        else:
            # Candidate drugs by name/license/ingredient; conservatively use char bigrams for Chinese.
            cur.execute('''
                SELECT d.id FROM rag_drugs d WHERE d.is_active AND (
                  position(lower(coalesce(d.name_zh,'')) in lower(%s))>0 AND length(coalesce(d.name_zh,''))>=2
                  OR position(lower(coalesce(d.name_en,'')) in lower(%s))>0 AND length(coalesce(d.name_en,''))>=3
                  OR position(lower(coalesce(d.license_number,'')) in lower(%s))>0 AND length(coalesce(d.license_number,''))>=5
                  OR similarity(coalesce(d.name_zh,''),%s)>0.48
                  OR similarity(coalesce(d.name_en,''),%s)>0.55
                  OR lower(coalesce(d.name_en,'')) ~ %s
                ) AND (%s::text IS NULL OR lower(regexp_replace(
                  coalesce(d.name_en,'') || ' ' || coalesce(d.name_zh,''),
                  '[[:space:]]', '', 'g')) ~ %s)
                LIMIT 24''',(question,question,question,question,question,brand,strength,strength))
            ids=[r[0] for r in cur.fetchall()]
        if ids:
            # Once a drug is identified, restrict to it rather than leaking evidence from other drugs.
            cur.execute('''
              SELECT d.id,d.source_id,d.license_number,d.name_zh,d.name_en,c.section,c.content,d.source,
                (CASE WHEN c.section=ANY(%s) THEN 30 ELSE 0 END
                 + CASE WHEN position(lower(coalesce(d.name_zh,'')) in lower(%s))>0 THEN 20 ELSE 0 END
                 + ts_rank(to_tsvector('simple',c.content),plainto_tsquery('simple',%s))*5
                 + CASE WHEN %s::vector IS NOT NULL AND c.embedding IS NOT NULL THEN 1-(c.embedding <=> %s::vector) ELSE 0 END) AS score
              FROM rag_chunks c JOIN rag_drugs d ON d.id=c.drug_id
              WHERE d.id=ANY(%s) AND d.is_active
              ORDER BY (c.section=ANY(%s)) DESC,score DESC,c.chunk_order ASC LIMIT %s
            ''',(sections,question,question,vector,vector,ids,sections,top_k))
        else:
            # Do not answer from another drug when the requested drug is unidentified.
            return []
        return [_public_row(row) for row in cur.fetchall()]


def search_medication_sources(observed, top_k=15, *, metrics=None, precomputed=False):
    """Resolve a photo against existing metadata BEFORE limiting evidence chunks.

    Read-only: no new columns, aliases, migrations, or embeddings are required.
    Inspect all active product identities so a chunk limit cannot conceal ambiguity.
    """
    from medication_identity import resolve_medication
    top_k = max(1, min(int(top_k), 30))
    with connection() as conn, conn.cursor() as cur:
        if precomputed:
            from .ordered_identity import find_identity
            identity = find_identity(cur, observed)
        else:
            cur.execute("""
                SELECT id, source_id, license_number, name_zh, name_en, ingredient
                FROM rag_drugs WHERE is_active ORDER BY id
            """)
            keys = ('drug_id', 'source_id', 'license_number', 'name_zh', 'name_en', 'ingredient')
            candidates = [dict(zip(keys, row)) for row in cur.fetchall()]
            identity = resolve_medication(observed, candidates)
        if metrics is not None:
            metrics.end("matching")
        if identity["status"] != "matched":
            return {"sources": [], "identity_match": identity}
        if metrics is not None:
            metrics.start("completion")
        if precomputed:
            from .precomputed import lookup
            summary = lookup(cur, identity) if identity.get("license_number") else None
            return {"sources": [], "identity_match": identity, "summary": summary}
        cur.execute("""
            SELECT d.id,d.source_id,d.license_number,d.name_zh,d.name_en,
                   c.section,c.content,d.source,0 AS score
            FROM rag_chunks c JOIN rag_drugs d ON d.id=c.drug_id
            WHERE d.id=%s AND d.is_active
            ORDER BY CASE WHEN c.section IN ('適應症','副作用','警語／注意事項','禁忌')
                          THEN 0 ELSE 1 END, c.chunk_order, c.id
            LIMIT %s
        """, (identity["drug_id"], top_k))
        return {"sources": [_public_row(row) for row in cur.fetchall()],
                "identity_match": identity}


def _timed_answer(answer, sources, started):
    elapsed = time.perf_counter() - started
    if os.getenv('RAG_SHOW_TIMING', 'true').strip().lower() in ('1', 'true', 'yes', 'on'):
        answer = f"{answer.rstrip()}\n\nRAG 處理耗時：{elapsed:.2f} 秒"
    return {'answer': answer, 'sources': sources, 'elapsed_seconds': elapsed}


def answer_drug_question(question, top_k=None, *, drug_id=None):
    started = time.perf_counter()
    results=search_drugs(question, top_k=top_k, drug_id=drug_id)
    if not results:
        return _timed_answer('目前知識庫沒有找到足夠的藥品資料，請提供藥品完整名稱或許可證字號。', [], started)
    evidence='\n\n'.join(f"[{i}] {r['name_zh'] or r['name_en']}｜{r['section']}｜許可證：{r['license_number'] or '未提供'}｜資料來源：{r['source'] or '未提供'}\n{r['content']}" for i,r in enumerate(results,1))
    evidence=evidence[:config.MAX_EVIDENCE_CHARS]
    client=chat_client()
    system='''你是藥品仿單查詢輔助系統。只能用提供的仿單段落作答，不可補造劑量、禁忌、交互作用或來源。每一個醫藥事實請標註引用編號如 [1]。不要把「-」或無記載解釋成「安全、沒有交互作用」。如果問題涉及兩藥併用，而證據不足以確認兩者交互作用，請直接說明無法確認，建議藥師或醫師核對完整處方。遇到疑似嚴重不良反應提醒立即就醫。回答使用繁體中文，以不超過200中文字的短段落或條列作答，不使用表格。使用者未明確詢問用法用量時，不主動提供任何劑量數字、每日上限或停藥步驟。若同一藥品因不同適應症有不同用量，不得將其中一項上限說成全體通用上限。不給個人化處方或停藥指示。'''
    try:
        response = client.with_options(timeout=min(config.CHAT_TIMEOUT, 30), max_retries=0).chat.completions.create(
            model=config.CHAT_MODEL,
            messages=[{'role':'system','content':system},
                      {'role':'user','content':f'問題：{question}\n\n證據：\n{evidence}'}],
            temperature=0.2,
            reasoning_effort="low",
            max_tokens=2048,
        )
        answer = (response.choices[0].message.content or '').strip() if response.choices else ''
    except Exception:
        logging.getLogger(__name__).warning('Drug RAG answer generation failed', exc_info=True)
        answer = ''
    if answer:
        return _timed_answer(answer, results, started)

    if wanted_sections(question) == [FOOD_SECTION]:
        for row in results:
            if row['section'] != FOOD_SECTION:
                continue
            content = row['content'].strip()
            content = re.sub(r'^藥品：[^\n]*\n章節：[^\n]*\n', '', content).strip()
            if content.rstrip('。.!！ ') not in {
                '', '-', '—', '來源文件未顯示', '未標示', '無資料', '未提供',
                '看不清楚', '目前尚無資訊', '無相關資料', '不詳', '不適用',
            }:
                return _timed_answer(f'仿單「食物／酒精注意」原文 [1]：\n{content}', [row], started)
        return _timed_answer(
            '已找到這款藥的仿單，但這次無法從資料確認有哪些食物需要避免。請先向藥師核對。',
            [], started,
        )

    return _timed_answer('已找到這款藥的仿單，但這次未能產生回答，請稍後再試。', [], started)

