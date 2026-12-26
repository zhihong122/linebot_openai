# 看護、家屬 LIFF 與群組選單

| 路徑 | 誰用 | 內容 |
|---|---|---|
| `/liff/care/today` | 看護 | 現在要給的藥、已給藥、無法給藥、補登、其實還沒吃 |
| `/liff/care/history` | 看護 | 最近 7 天，沒有紀錄不等於漏服 |
| `/liff/care/medicines` | 看護 | 使用中的藥、剩餘天數 |
| `/liff/care/photo` | 看護 | 拍藥袋。只能從私人聊天室開，結果送到聊天室 |
| `/liff/care/report` | 看護 | 異常回報，可複選 |
| `/liff/care/calendar` | 看護、家屬 | 新增、修改、刪除行程 |
| `/liff/care/patients` | 看護 | 換患者。選好的患者也用在主選單的 SOS |
| `/liff/care/family` | 家屬 | 今天服藥、通知、全部紀錄、復原行程、長者行事曆權限 |

網址可帶 `?p=<patient_id>`。後端每次都檢查：看護要有有效指派，家屬要在同一個家庭。長者從群組卡片點進來會轉到原本的長者頁面。

## 規則

- **服藥共用一筆紀錄**：長者或看護任一方登記，另一方就看到已服藥，後續提醒停止。先登記的帳號和時間不會被後按的人蓋掉。
- **現在給藥**只在預定時間前 60 分鐘到後 120 分鐘內出現。更晚登記算補登，會通知家屬。
- **修改紀錄** `care_change_log` 只能新增，資料庫 trigger 擋下 UPDATE 和 DELETE。紀錄認的是 LINE 帳號，不能證明是誰拿著手機，所以畫面寫「某某的帳號」。
- **立即私訊家屬**：補登、改為還沒服藥、無法給藥、改行程時間、刪除行程、停用藥物、異常回報、SOS。其他只留紀錄。長者按「我吃了」後馬上按錯改回，只留紀錄、不推播。
- **長者行事曆**：有指派看護時預設只能看，家屬在 `/family` 頁面打開才能改。沒有看護的長者不受影響。
- **群組**只貼異常狀況、時間和回報人，不貼藥名和補充說明。
- **SOS 沒有 119、110 這類短號**。撥號按鈕只給家屬設定、8 碼以上的聯絡人電話（`dialable_phone`）。

## 群組選單

在已綁定家庭的群組輸入「選單」，Bot 貼出卡片，按鈕開 LIFF。只有同家庭或被指派的人會拿到卡片。沒綁定的群組沿用舊的按鈕選單。

## 上線

環境變數：沿用 `LIFF_ID`、`LIFF_CHANNEL_ID`。`CARE_LANGS` 預設 `en,zh`；印尼文 `id`、越南文 `vi` 是機器翻譯初稿，母語者校對後再加進去。

看護主選單要另外發佈：

```bash
python -m Richmenu.publish_caregiver_liff             # 只顯示計畫
python -m Richmenu.publish_caregiver_liff --apply     # 發佈並重新綁定現有看護
python -m Richmenu.publish_caregiver_liff --rollback  # 改回舊選單
```

發佈前，看護會繼續看到舊選單，**舊 SOS 選單的點擊區偏移也還在**。

## 測試

```bash
MED_TEST_DSN="dbname=<可丟棄的測試庫>" python -m pytest
```

`tests/liff/test_care_db.py` 會建立新的測試資料庫並載入真的 `app.py`，結束後刪除。只用合成資料，不連 LINE。
