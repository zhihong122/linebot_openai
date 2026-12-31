"""手機行事曆：把提醒匯出成 .ics，由使用者自己加入手機行事曆。說明見 README.md。"""
from .routes import register_phone_calendar

__all__ = ["register_phone_calendar"]
