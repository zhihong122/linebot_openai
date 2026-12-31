# 手機行事曆

把提醒匯出成 `.ics`，由使用者自己加入手機行事曆。網頁不能設定手機鬧鐘，這只是行事曆通知，只當 LINE 提醒的備援。

| 檔案 | 用途 |
|---|---|
| `ics.py` | 產生行事曆檔，純函式 |
| `links.py` | 5 分鐘有效的簽章連結 |
| `routes.py` | 頁面、API、聊天室指令 |
| `web/` | LIFF 頁面 |

`app.py` 只呼叫 `register_phone_calendar(...)` 和 `handle_text(...)`。測試在 `tests/phone_calendar/`。

## 目前狀態：真機測試

- 只有 `MASTER_LINE_USER_IDS` 允許的帳號可以用，且 `MASTER_ROLE_SWITCH_ENABLED=true`。
- 在 Bot 私人聊天室輸入「測試行事曆」取得連結。
- 不讀寫資料庫，也不使用任何長者或藥品資料。

## 已知限制

- 加入後和系統脫鉤：已服藥、停藥、改時間都不會更新手機上的提醒，所以通知文字不能寫「該吃藥了」，也不寫藥名和姓名。
- Android 的行事曆 App 可能忽略提醒設定，要真機確認。
