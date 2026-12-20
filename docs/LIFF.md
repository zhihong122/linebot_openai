# LIFF 頁面

程式在 `liff/`，由 `app.py` 的 `register_liff(app, get_db_connection)` 掛上路由，與 LINE Bot 同一個 Render 服務。

## 路由

| 路徑 | 說明 |
| --- | --- |
| `GET /liff/`、`GET /liff/email-consent` | 電子郵件使用同意頁 |
| `GET /liff/privacy` | 隱私權政策 |
| `GET /liff/static/<logo.png|consent.js|liff.css>` | 白名單靜態檔 |
| `POST /liff/api/email-consent` | `{"action": "status"|"agree"|"withdraw", "idToken": "..."}` |

## 安全

- 頁面公開，不含資料。API 一律以 LIFF ID token 呼叫 `https://api.line.me/oauth2/v2.1/verify`（驗證簽章、`aud`、到期），userId 只取自驗證結果的 `sub`，忽略前端傳入的任何 userId。
- Email 只在 `agree` 時寫入 `liff_email_consents`；`withdraw` 刪除整列。日誌不記錄 email 或 token。
- 頁面帶 CSP、`nosniff`、`no-store`、`noindex`；LIFF ID 先以格式驗證再寫入 HTML。

## 設定

Render 環境變數：

- `LIFF_ID`：LIFF App ID（例如 `2013290716-xxxxxxxx`）
- `LIFF_CHANNEL_ID`：LIFF 所屬 LINE Login Channel ID；未設定時取 `LIFF_ID` 的 `-` 前段

LINE Developers：LIFF Endpoint URL 設為 `https://liff.iot-healthcare.com/liff/`，Scope 勾選 `openid`、`email`（email 需先通過 Email address permission 申請）。

## 測試

`python -m unittest tests.liff.test_liff`（不需資料庫與網路，使用合成資料）。
