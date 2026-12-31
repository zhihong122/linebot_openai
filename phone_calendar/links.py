"""短效簽章連結。

外部瀏覽器沒有 LIFF 登入狀態，所以用簽章證明連結是後端發的。
連結可以重複開啟（瀏覽器可能會抓兩次），但過期就失效。內容不加密，不要放個資。
"""
import base64
import hashlib
import hmac
import json

VALID_SECONDS = 300


def _encode(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _signature(secret, body):
    if not secret:
        raise ValueError("缺少簽章金鑰")
    # 固定前綴讓這把金鑰的簽章不能拿去別的用途。
    return hmac.new(secret.encode(), b"phone-calendar:" + body.encode(), hashlib.sha256).digest()


def sign(secret, data, now):
    body = _encode(json.dumps({**data, "exp": int(now) + VALID_SECONDS}, separators=(",", ":")).encode())
    return f"{body}.{_encode(_signature(secret, body))}"


def verify(secret, token, now):
    """簽章正確且沒過期才回傳內容，否則 None。"""
    try:
        body, signature = token.split(".")
        if len(token) > 1024 or not hmac.compare_digest(_signature(secret, body), _decode(signature)):
            return None
        data = json.loads(_decode(body))
        return data if data["exp"] > now else None
    except (ValueError, KeyError, TypeError):
        return None
