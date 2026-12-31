"""產生行事曆檔（RFC 5545）。只處理文字與時間，不碰網路、資料庫和 LINE。"""
from datetime import timedelta, timezone


def _escape(value):
    return (str(value).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", ""))


def _fold(line):
    """每行最多 75 bytes，續行以空白開頭；不能從中文字中間切斷。"""
    parts, current, size = [], "", 0
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > 75:
            parts.append(current)
            current, size = " ", 1
        current += char
        size += width
    return "\r\n".join([*parts, current])


def _utc(value):
    if value.tzinfo is None:
        raise ValueError("時間必須有時區")
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def daily_event(uid, title, starts_at, days, created_at, note="", minutes=5):
    """每天同一時間的提醒，共 days 天，時間到就通知。"""
    if days < 1:
        raise ValueError("天數至少 1 天")
    return [
        "BEGIN:VEVENT",
        f"UID:{_escape(uid)}",
        f"DTSTAMP:{_utc(created_at)}",
        f"DTSTART:{_utc(starts_at)}",
        f"DTEND:{_utc(starts_at + timedelta(minutes=minutes))}",
        f"RRULE:FREQ=DAILY;COUNT={int(days)}",
        f"SUMMARY:{_escape(title)}",
        *([f"DESCRIPTION:{_escape(note)}"] if note else []),
        "TRANSP:TRANSPARENT",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        f"DESCRIPTION:{_escape(title)}",
        "TRIGGER:PT0M",
        "END:VALARM",
        "END:VEVENT",
    ]


def calendar(*events):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//iot-healthcare//phone-calendar//ZH",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for event in events:
        lines += event
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
