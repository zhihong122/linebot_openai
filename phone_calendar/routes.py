"""手機行事曆的頁面、API 與聊天室指令。目前只有「5 分鐘後提醒」的真機測試。"""
import html
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from flask import jsonify, make_response, request, send_from_directory

from liff.auth import LiffAuthError, verify_id_token
from liff.elder_api import liff_channel_id, liff_id

from . import ics, links

WEB_DIR = Path(__file__).resolve().parent / "web"
COMMAND = "測試行事曆"
TEST_MINUTES = 5
TEST_DAYS = 2  # 第二天再響一次，用來確認「每天重複」和「到期會停」
TITLE = "請打開安心藥管家，確認用藥（測試）"
NOTE = "這是測試提醒，可以刪除。"


class PhoneCalendar:
    def __init__(self, *, secret, now, allowed):
        self.secret, self.now, self.allowed = secret, now, allowed

    def handle_text(self, event, line_user_id, reply_text):
        """私人聊天室輸入「測試行事曆」時回覆測試頁連結；其他人和其他文字不處理。"""
        if (event.message.text or "").strip() != COMMAND:
            return False
        if getattr(event.source, "type", None) != "user" or not self.allowed(line_user_id):
            return False
        reply_text(event.reply_token, f"手機行事曆測試：\nhttps://liff.line.me/{liff_id()}/phone-calendar"
                   if liff_id() else "尚未設定 LIFF_ID，無法開啟測試頁。")
        return True


def register_phone_calendar(app, *, secret, now, allowed):
    """now()：台灣現在時間（有時區）。allowed(line_user_id)：可以使用測試的人。"""
    module = PhoneCalendar(secret=secret, now=now, allowed=allowed)

    def reply(data, status=200):
        response = jsonify(data)
        response.status_code = status
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/liff/phone-calendar", methods=["GET"])
    def phone_calendar_page():
        page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        response = make_response(page.replace("__LIFF_ID__", html.escape(liff_id(), quote=True)))
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.route("/liff/phone-calendar/page.js", methods=["GET"])
    def phone_calendar_script():
        response = send_from_directory(WEB_DIR, "page.js", max_age=0)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/liff/api/phone-calendar/test", methods=["POST"])
    def phone_calendar_test():
        header = request.headers.get("Authorization", "")
        try:
            line_user_id = verify_id_token(header[7:].strip() if header.startswith("Bearer ") else "",
                                           liff_channel_id())
        except LiffAuthError as error:
            return reply({"error": str(error)}, 401)
        if not module.allowed(line_user_id):
            return reply({"error": "這是內部測試，您的帳號沒有開放。"}, 403)
        current = module.now()
        starts_at = (current + timedelta(minutes=TEST_MINUTES, seconds=59)).replace(second=0, microsecond=0)
        token = links.sign(module.secret, {"at": int(starts_at.timestamp()), "id": uuid.uuid4().hex},
                           current.timestamp())
        return reply({"path": f"/liff/phone-calendar/{token}/reminder.ics", "at": starts_at.strftime("%H:%M")})

    @app.route("/liff/phone-calendar/<token>/reminder.ics", methods=["GET"])
    def phone_calendar_file(token):
        current = module.now()
        data = links.verify(module.secret, token, current.timestamp())
        if not data:
            response = make_response("連結已過期，請回到 LINE 重新按一次按鈕。", 410)
            response.headers["Content-Type"] = "text/plain; charset=utf-8"
            response.headers["Cache-Control"] = "no-store"
            return response
        starts_at = datetime.fromtimestamp(data["at"], current.tzinfo)
        response = make_response(ics.calendar(ics.daily_event(
            f"{data['id']}@iot-healthcare.com", TITLE, starts_at, TEST_DAYS, current, NOTE)))
        response.headers["Content-Type"] = "text/calendar; charset=utf-8"
        response.headers["Content-Disposition"] = 'inline; filename="reminder.ics"'
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    return module
