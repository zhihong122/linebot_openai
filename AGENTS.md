# LINE Bot 專案開發記憶

- 專案寫入範圍為 `zhihong122/linebot_openai`。發佈前查驗 `master` 最新提交與 Render 服務所連結的 repo、分支。保留別人的提交。
- [專案背景與歷史決策](docs/PROJECT_CONTEXT.md) 包含角色、資料庫邊界、藥袋辨識與仿單查詢的既有規則。
- [RAG 選擇性記憶與部署](docs/RAG_MEMORY.md) 包含產品規格、資料保留、測試、部署與回滾。
- [長者端 LIFF](docs/LIFF.md) 包含主選單改接 LIFF、ID token 驗證、聊天室回條與上線步驟。
- [看護、家屬 LIFF 與群組選單](docs/CAREGIVER_LIFF.md) 包含權限、修改紀錄、SOS 規則與看護選單發佈步驟。
- 變更用藥問答時，沿用程式驗證的患者與藥品身分，且每輪重新檢索仿單。使用合成資料驗證，公開 Git、一般日誌及交接文件不得寫入敏感資料或憑證。
- 每次上線記錄實際提交、測試、Render 部署狀態與待驗證事項。歷史效能數字和實驗候選參數須附上下文。
- `app.py` 是 LINE 與 Render 入口。角色管理放在 `roles/`，LIFF 頁面與 API 放在 `liff/`，手機行事曆匯出放在 `phone_calendar/`，藥袋與處方放在 `medications/`，仿單與問答記憶放在 `RAG/`，測試按功能放在 `tests/`。
