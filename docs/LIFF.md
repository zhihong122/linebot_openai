# 長者端 LIFF

長者主選單只當固定入口，按下去開 LIFF 頁面。查看和編輯都在頁面裡完成，聊天室只留下操作紀錄、藥物問答和拍藥袋。緊急求助也開頁面，頁面上的 119 不等名單載入就能按。

| 主選單按鈕 | LIFF 路徑 | 頁面內容 |
|---|---|---|
| 今日用藥 | `/today` | 一張大卡片只放「現在要吃的藥」和大按鈕「我吃了」（6 秒內可改回）；其他時段縮成下面幾行狀態，點了才展開 |
| 拍藥袋 | `/capture` | 選「打開相機」或「從相簿選」→ 預覽 → 送出。照片在頁面縮成長邊 2000px 的 JPEG 上傳（最大 10 MB，只收 JPG／PNG），存在暫存資料夾；頁面送出「我拍好藥袋了」回條，webhook 收到後建立辨識紀錄並走原本的藥袋辨識流程，結果送到聊天室 |
| 我的藥物 | `/mine`（舊的 `/ask` 同頁） | 我的藥・問藥：藥卡（怎麼吃、還剩多少、快吃完提示、問這顆藥）；用藥管理：服藥時間、本人提醒開關、會收到未回報通知的人（唯讀）、停用藥物（平常收起來） |
| 不舒服回報 | `/sick` | 插圖格子可複選，其他問題直接寫 |
| 行事曆 | `/calendar` | 我的行程（新增、修改、刪除）、回診提醒、看診資料 |
| 緊急求助 | `/care/sos` | 和看護、家屬共用的 SOS 頁，見 [看護、家屬 LIFF](CAREGIVER_LIFF.md) |

每頁最下面固定「回到主選單」。

## 程式位置

- `liff/elder_api.py`：頁面路由 `/liff/<page>`，以及 API `/liff/api/elder/*`。商業邏輯沿用 `app.py` 的既有函式，透過 `LIFF_SERVICES` 注入。
- `liff/auth.py`：驗證 ID token。後端只認 LINE 驗證過的 `sub`，不接受前端傳來的 userId 或 patient_id。
- `liff/receipts.py`：聊天室回條。API 完成操作時存一張回條，頁面用 `liff.sendMessages` 以使用者身分送出觸發文字，webhook 用 reply 回傳和原本格式相同的紀錄。用 reply 不計入推播額度。回條只能用一次，10 分鐘後失效，也只在私人聊天室處理。
- `liff/web/`：前端（`index.html`、`app.js`、`app.css`），不需要建置。
- `Richmenu/publish_elder_liff.py`：只重新發佈長者主選單。

## 語言

長者頁面固定中文，不提供語言切換，避免長者誤觸後切不回來。外籍看護使用看護頁面，語言設定見[看護、家屬 LIFF 與群組選單](CAREGIVER_LIFF.md)。

## 上線步驟

1. **LINE Developers → LINE Login channel → LIFF**（長照用藥Bot_LIFF）
   - Endpoint URL：`https://<LIFF 子網域>/liff`
   - Size：Tall（第二檔，不用 Full。長者、看護、家屬共用這個 LIFF，設一次全部生效）
   - Scopes：`openid`、`chat_message.write`。`chat_message.write` 給 `liff.sendMessages` 用；沒開的話操作照樣會存，只是聊天室不會出現紀錄。
   - 記下 LIFF ID，以及這個 LINE Login channel 的 Channel ID。
2. **Cloudflare DNS**：子網域用 CNAME 指到 Render 服務。先在 Render 的 Settings → Custom Domains 加上這個子網域，Render 會顯示要填的目標。如果 Cloudflare 開了 proxy（橘色雲），SSL/TLS 模式要設成 Full (strict)。
3. **Render Environment**
   - `LIFF_ID`：LIFF ID，例如 `1234567890-AbCdEfGh`
   - `LIFF_CHANNEL_ID`：LINE Login channel 的 Channel ID，用來驗證 ID token 的 audience
4. 部署後，用手機的 LINE 打開 `https://liff.line.me/<LIFF_ID>/today`，確認頁面會出現。
5. **重新發佈長者主選單**（在設定好環境變數的地方執行）：
   ```bash
   python -m Richmenu.publish_elder_liff          # 只顯示計畫
   python -m Richmenu.publish_elder_liff --apply  # 真的發佈
   ```
   這個指令會建立新主選單（圖片不變），把 alias `elder_main` 指過去，把 `rich_menus` 首頁紀錄改成新 ID，並把現有長者重新綁定到新主選單。舊選單不會刪除。
   **回滾**：把 alias `elder_main` 和 `rich_menus` 改回指令印出的舊 ID，再重新綁定使用者。

沒有設定 `LIFF_ID` 時，主選單的定義維持原本的子選單，聊天室的 postback 流程也都還在。

## 測試

```bash
python -m pytest tests/liff
MED_TEST_DSN="dbname=<可丟棄的測試庫>" python -m pytest tests/liff/test_liff_db.py
```

`test_liff_db.py` 每次都會建立新的 schema，結束後刪除。不要指向正式資料庫。

## 上線紀錄

- 2026-12-21：PR #23 合併到 `master`（merge commit `7c2d80a`）。測試：`pytest` 193 passed、12 skipped，含本機可丟棄 PostgreSQL 的 SQL 測試；也用真的 `app.py` 對空白測試庫做過冒煙測試。只用合成資料。
  - Render 部署狀態：從 GitHub 看不到，請在 Render 核對 Live commit 是否為 `7c2d80a` 或之後的提交，並確認 `GET /` 的 `X-Deploy-Commit`。
  - 在設定 `LIFF_ID` 並執行 `publish_elder_liff --apply` 之前，長者看到的主選單不變。這次部署只新增 `/liff` 路由與 `liff_chat_receipts` 資料表。
  - 待驗證：LINE Developers 的 LIFF 設定與 scope、Render 環境變數、子網域 DNS 與 SSL；用手機的 LINE 實際操作四個頁面；確認聊天室回條會出現；重新發佈主選單後確認長者的選單已更新。
- 2026-12-23：PR #24 合併到 `master`（merge commit `c857fff`）。內容：今日用藥改成只顯示現在要吃的藥，用一張大卡片；問藥併入我的藥物；新增拍藥袋頁 `/capture`，在頁面選相機或相簿後上傳；問藥・拍藥袋、不舒服回報、行事曆改用 B 原型版面；每頁最下面有「回到主選單」；未回報通知一律送給家屬與看護，長者只能關本人提醒，排程每輪自動替所有長者建立設定。測試：`pytest` 197 passed、12 skipped，只用合成資料。
  - Render 部署狀態：從 GitHub 看不到，請在 Render 核對 Live commit。
  - 若服藥提醒排程（`MED_REMINDERS_ENABLED=true`）已在執行，這次部署後所有有效長者都會被納入，家屬與看護開始收到未回報通知，LINE 推播用量會增加。
  - 待辦：2500x1686 的 `static/paitent/elder_main_menu_b.jpg`（右上改成「拍藥袋」）；LIFF 設定與環境變數；真機測試相機／相簿上傳；綁定時的同意文字與流程。
