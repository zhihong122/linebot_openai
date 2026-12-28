# 穿戴資料與就診時間線

## 目的

長者服藥後不舒服，常說不清楚是什麼時候、哪裡不對。系統把「服藥回報時間」「不舒服回報」「穿戴裝置的心率、血氧」排在同一條時間軸上。長者在行事曆頁按「看診資料」，或家屬在「看診摘要」頁取得連結或 PDF，看診時直接給醫師看。資料只作為看診參考，系統不做測量。

系統只呈現時間上的先後與統計，不判斷數值是否異常，也不推論藥物與症狀的因果。異常門檻屬於臨床判斷，仿單裡沒有，所以這些數值也不接進用藥問答，維持封閉式 RAG「答案只來自仿單」的原則。

## 資料來源與涵蓋範圍

Apple Health 與 Health Connect 的資料都存在手機本機，兩者都沒有可讓伺服器直接讀取的雲端 API。在「不另外開發 Android App」的前提下，涵蓋範圍是：

| 使用者 | 來源 | 方式 |
|---|---|---|
| iPhone＋Apple Watch | Apple Health | HealthWear App 或 iOS 內建「捷徑」POST 到 `/api/health/apple/batch` |
| Fitbit、Pixel Watch | Google Health API（雲端） | 長者本人在 LINE 輸入「連結 Google Health」，OAuth 授權 |
| 其他 Android 手錶（三星、Garmin、小米等） | 無 | 要涵蓋需要在手機上有程式讀 Health Connect |

Apple Watch 不會量血壓、血糖。若長者的藍牙血壓計或血糖機會同步到 iPhone「健康」App，HealthWear 上傳的血壓、血糖也會出現在時間線；沒有就空白。系統不提供手動輸入。

## 資料表（啟動時由 `health_store.migrate()` 冪等建立）

- `health_measurements`：所有來源的量測。`dedupe_key`（來源＋指標＋時間＋外部 ID 的雜湊）加唯一索引，同一筆重送會覆蓋不會重複。
- `patients.health_api_key_hash`：上傳金鑰只存 SHA-256。舊的明文 `health_api_key` 在 migration 時轉成雜湊並清空，舊金鑰仍可使用。
- `health_timeline_links`：時間線連結，只存 token 雜湊，24 小時到期。

統一指標：`heart_rate`、`resting_heart_rate`、`hrv_sdnn`、`hrv_rmssd`、`spo2`、`respiratory_rate`、`wrist_temperature`、`steps`、`bp_systolic`、`bp_diastolic`、`blood_glucose`。數值範圍檢查只擋明顯的格式或單位錯誤（例如血氧 0.97 會轉成 97%），不是臨床正常值。

## LINE 指令

- `健康上傳金鑰`（私人聊天室，家屬選長者或長者本人）：產生新金鑰，只顯示一次，舊金鑰立即失效。
- `連結 Google Health`／`同步健康資料`／`健康連結狀態`／`解除 Google Health`：只能由長者本人的 LINE 帳號操作，資料才會記到長者名下。解除時一併刪除從 Google 同步來的資料。之前只授權步數的帳號要解除後重新連結。
- 長者行事曆頁「看診資料」：產生自己的時間線連結。
- 家屬「匯出摘要」：時間線連結放在文字摘要前面。群組中都不給連結。

## 長者行事曆頁（rich menu）

| | 左 | 中 | 右 |
|---|---|---|---|
| 上 | 查看行事曆 | 新增行程 | 修改／刪除（quick reply 選擇） |
| 下 | 回診提醒 | 看診資料 | 返回 |

圖檔 `static/paitent/elder_calendar_menu.jpg`。只重新發布這一頁（會更新 `elder_calendar` alias，主選單不用動；舊選單的修改、刪除按鈕仍可用）：

```bash
python -c "from Richmenu.patient_richmenu import MENU_DEFINITIONS, find_patient_image_dir; from Richmenu.richmenu_common import create_rich_menu_set; print(create_rich_menu_set('elderly', find_patient_image_dir(), {'calendar': MENU_DEFINITIONS['calendar']}))"
```

## Apple Health 上傳格式

```
POST /api/health/apple/batch
X-Health-API-Key: hw_...
{"records": [
  {"metric": "heart_rate", "value": 72, "measured_at": "2026-12-16T08:30:00+08:00", "id": "<HealthKit UUID，可省略>"},
  {"metric": "oxygen_saturation", "value": 0.97, "measured_at": "2026-12-16T08:30:00+08:00"}
]}
```

`measured_at` 用 ISO 8601，沒有時區時視為台灣時間；`metric` 可用統一名稱或 HealthKit 識別碼。單次最多 500 筆、1 MB。回應列出每筆成功或失敗原因，不回傳內部錯誤細節。

iOS 捷徑做法：自動化設定每天固定時間執行 →「尋找健康樣本」（心率、血氧，最近 1 天）→「重複每個項目」組成上述 JSON →「取得 URL 內容」以 POST 送出並加上 header。

## 時間線內容

近 7 天（家屬可選 30 天，含今天）：目前用藥；心率折線圖（7 天每 5 分鐘平均，30 天每小時平均，未配戴處斷開），標出服藥登記、不舒服（▼）與無法給藥（■）；每天每個時段的服藥登記；不舒服、無法給藥分開列表並寫回報人；血壓、血糖；最近 20 次服藥前 1 小時與後 4 小時的心率、血氧最低值、期間不舒服回報、血壓與登記人。家屬產生的連結可下載 A4 PDF（`Health_Adapter/timeline_pdf.py`），長者產生的連結只有網頁。開啟頁面時會先嘗試向 Google Health 同步，失敗不影響顯示。

限制會寫在頁面上：服藥時間是回報時間不是實際吞服時間；穿戴裝置不是醫療器材。

## 設定

- `PUBLIC_BASE_URL`：服務的 HTTPS 根網址；未設定時依序使用 Render 自動提供的 `RENDER_EXTERNAL_URL`、`GOOGLE_HEALTH_PUBLIC_URL`。
- Google Health 原有的 `GOOGLE_HEALTH_*` 變數不變。Google Cloud 的 OAuth 同意畫面要加上 `googlehealth.health_metrics_and_measurements.readonly` 範圍。

## 測試

```bash
HEALTH_TEST_DSN=postgresql://... python -m unittest tests.health.test_health
```

沒有 `HEALTH_TEST_DSN` 時只跑離線測試。

## 尚未驗證

- Google Health API 的心率 `rollUp`（`range.startTime/endTime`、`windowSize: 300s`）與血氧 `reconcile` 的篩選語法依官方文件撰寫，尚未用真實帳號呼叫過；測試是模擬回應。
- HealthWear App 實際送出的欄位與時間格式未確認（原始碼不在 repo）。舊格式的 `metric`、`value`、`measured_at`／`timestamp`、`device` 仍相容。
- 正式資料庫原本就有 `health_measurements` 時，migration 只會補欄位與索引；若既有資料有欄位型別差異需另外確認。
