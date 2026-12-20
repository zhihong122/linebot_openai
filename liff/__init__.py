"""LIFF 頁面：電子郵件使用同意與隱私權說明。

部署在同一個 Render 服務，由子網域 liff.iot-healthcare.com 指向。
LIFF Endpoint URL 設為 https://liff.iot-healthcare.com/liff/。

安全原則：頁面本身公開，不含任何資料；所有資料存取都必須帶 LIFF ID token，
由後端向 LINE 驗證後取得 userId（sub），絕不相信前端傳來的 userId。
"""
import html
import os
import re

import requests
from flask import jsonify, make_response, request, send_from_directory

LINE_VERIFY_URL = "https://api.line.me/oauth2/v2.1/verify"
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
LIFF_ID_RE = re.compile(r"\d{10}-[A-Za-z0-9]{8}")
EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}")

CSP = (
    "default-src 'self'; "
    "script-src 'self' https://static.line-scdn.net; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https://*.line-scdn.net; "
    "connect-src 'self' https://*.line.me https://*.line-scdn.net https://*.line-apps.com; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

TABLE_SQL = """
CREATE TABLE IF NOT EXISTS liff_email_consents (
    line_user_id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    consented_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


class TokenError(Exception):
    pass


def liff_settings():
    """LIFF_ID：LIFF App 的 ID；LIFF_CHANNEL_ID：LIFF 所屬的 LINE Login Channel ID。"""
    liff_id = os.getenv("LIFF_ID", "")
    channel_id = os.getenv("LIFF_CHANNEL_ID") or liff_id.split("-")[0]
    return liff_id, channel_id


def verify_id_token(id_token, channel_id, post=requests.post):
    """向 LINE 驗證 ID token，回傳 (user_id, email)。驗證包含簽章、aud 與到期時間。"""
    if not id_token or not isinstance(id_token, str) or len(id_token) > 4096:
        raise TokenError("missing token")
    if not channel_id:
        raise TokenError("LIFF channel not configured")
    try:
        response = post(LINE_VERIFY_URL, data={"id_token": id_token, "client_id": channel_id}, timeout=10)
    except requests.RequestException as error:
        raise TokenError("verify unavailable") from error
    if response.status_code != 200:
        raise TokenError("invalid token")
    payload = response.json()
    user_id = payload.get("sub")
    if not user_id or str(payload.get("aud")) != str(channel_id):
        raise TokenError("invalid token")
    email = payload.get("email")
    if email and not EMAIL_RE.fullmatch(email):
        email = None
    return user_id, email


def page(body, status=200):
    response = make_response(body, status)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Content-Security-Policy"] = CSP
    return response


def render_consent(liff_id):
    safe_id = html.escape(liff_id if LIFF_ID_RE.fullmatch(liff_id or "") else "", quote=True)
    with open(os.path.join(STATIC_DIR, "consent.html"), encoding="utf-8") as file:
        return file.read().replace("{{LIFF_ID}}", safe_id)


def register_liff(app, get_db_connection, verify=verify_id_token):
    def with_db(work):
        connection = get_db_connection()
        try:
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute(TABLE_SQL)
                    return work(cursor)
        finally:
            connection.close()

    @app.route("/liff/", methods=["GET"])
    @app.route("/liff/email-consent", methods=["GET"])
    def liff_email_consent():
        liff_id, _ = liff_settings()
        return page(render_consent(liff_id))

    @app.route("/liff/privacy", methods=["GET"])
    def liff_privacy():
        with open(os.path.join(STATIC_DIR, "privacy.html"), encoding="utf-8") as file:
            return page(file.read())

    @app.route("/liff/static/<path:name>", methods=["GET"])
    def liff_static(name):
        if name not in {"logo.png", "consent.js", "liff.css"}:
            return page("Not found", 404)
        response = send_from_directory(STATIC_DIR, name, max_age=3600)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/liff/api/email-consent", methods=["POST"])
    def liff_email_consent_api():
        data = request.get_json(silent=True) or {}
        action = data.get("action")
        if action not in {"status", "agree", "withdraw"}:
            return jsonify(error="invalid action"), 400
        _, channel_id = liff_settings()
        try:
            user_id, email = verify(data.get("idToken"), channel_id)
        except TokenError:
            return jsonify(error="unauthorized"), 401

        try:
            if action == "status":
                row = with_db(lambda c: (c.execute(
                    "SELECT 1 FROM liff_email_consents WHERE line_user_id = %s", (user_id,)), c.fetchone())[1])
                return jsonify(consented=bool(row))
            if action == "agree":
                if not email:
                    return jsonify(error="email not granted"), 409
                with_db(lambda c: c.execute(
                    """INSERT INTO liff_email_consents (line_user_id, email) VALUES (%s, %s)
                       ON CONFLICT (line_user_id) DO UPDATE
                       SET email = EXCLUDED.email, consented_at = now()""",
                    (user_id, email)))
                return jsonify(consented=True)
            with_db(lambda c: c.execute(
                "DELETE FROM liff_email_consents WHERE line_user_id = %s", (user_id,)))
            return jsonify(consented=False)
        except Exception:
            app.logger.error("LIFF email consent storage failed")
            return jsonify(error="storage failed"), 500


__all__ = ["register_liff", "verify_id_token", "TokenError"]
