"""驗證 LIFF 送來的 ID token，取得可信的 LINE user ID（sub）。

前端傳來的 userId 不可信，後端只認 LINE 驗證過的 ID token。
驗證結果短暫快取，避免同一頁面每次 API 都再打一次 LINE。
"""
import hashlib
import threading
import time

import requests

VERIFY_URL = "https://api.line.me/oauth2/v2.1/verify"
ISSUER = "https://access.line.me"
CACHE_SECONDS = 600
MAX_TOKEN_LENGTH = 4096

_cache = {}
_lock = threading.Lock()


class LiffAuthError(Exception):
    """ID token 缺少、無效、過期或 LIFF 尚未設定。"""


def verify_id_token(id_token, channel_id, *, post=requests.post, clock=time.time):
    if not channel_id:
        raise LiffAuthError("LIFF 尚未設定")
    if not id_token or len(id_token) > MAX_TOKEN_LENGTH:
        raise LiffAuthError("缺少登入資訊")
    key = hashlib.sha256(id_token.encode()).hexdigest()
    now = clock()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[1] > now:
            return hit[0]
    try:
        response = post(
            VERIFY_URL,
            data={"id_token": id_token, "client_id": str(channel_id)},
            timeout=10,
        )
    except requests.RequestException as error:
        raise LiffAuthError("暫時無法驗證登入") from error
    if response.status_code != 200:
        raise LiffAuthError("登入已失效")
    data = response.json()
    sub = data.get("sub")
    exp = data.get("exp")
    if (
        not isinstance(sub, str) or not sub
        or data.get("iss") != ISSUER
        or str(data.get("aud")) != str(channel_id)
        or not isinstance(exp, (int, float)) or exp <= now
    ):
        raise LiffAuthError("登入已失效")
    with _lock:
        if len(_cache) > 2048:
            for stale in [k for k, (_, until) in _cache.items() if until <= now]:
                del _cache[stale]
            if len(_cache) > 2048:
                _cache.clear()
        _cache[key] = (sub, min(exp, now + CACHE_SECONDS))
    return sub
