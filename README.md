# 長照用藥 LINE Bot

畢業論文專案。這個 LINE Bot 協助家屬、長者與看護管理長期用藥。系統用台灣政府公開的藥品仿單建一個封閉的 RAG：藥袋照片先對到單一藥品，之後只用那一款的仿單回答，避免網路來源互相矛盾，也避免模型自行補充。

- 使用者：家屬、長者、看護。長者、看護的 LIFF 頁面有中文、英文、印尼文、越南文；家屬介面用中文。
- 開發規則見 [`AGENTS.md`](AGENTS.md)，背景與歷史決策見 [`docs/PROJECT_CONTEXT.md`](docs/PROJECT_CONTEXT.md)。
- 本倉庫 fork 自 [maso0310/linebot_openai](https://github.com/maso0310/linebot_openai)。

## 功能

Rich Menu 只當固定入口，操作在 LIFF 頁面完成。問藥在頁面選藥後，回聊天室打字詢問。

| 角色 | 主要功能 | 狀態 |
|---|---|---|
| 長者 | 今日用藥、拍藥袋、我的藥物與問藥、不舒服回報、行事曆與看診資料、緊急求助 | LIFF（緊急求助用子選單） |
| 看護 | 今日用藥、藥物與問藥、拍藥袋、異常回報、行事曆、SOS、切換患者 | LIFF（SOS 用子選單） |
| 家屬 | 目前狀況、重要紀錄與全部紀錄、行事曆、復原已刪除的行程 | LIFF，從通知連結進入 |
| 家屬 | 管理長者與看護、藥物、報表、家庭群組 | 舊 Rich Menu 與聊天室操作 |

重要變更會記錄由哪個帳號操作，家屬看得到；長者有看護時，行事曆預設只能查看。

### 通知規則

| 情況 | 誰會收到 |
|---|---|
| 服藥時間到 | 有看護：看護。沒有看護：長者 |
| 滿 30 分鐘未登記 | 長者、看護、所有家屬各一次，之後不再推播 |
| 長者回報不舒服、看護異常回報、無法給藥、停用藥物 | 所有家屬 |
| SOS | 依選擇：指定聯絡人或全部家屬 |
| 補登、改為還沒服藥、行程變動 | 不推播，只留紀錄 |

訊息寫「尚未回報」，不寫「漏服」，避免重複給藥。LINE 推播依收件人數計入每月則數，剩餘則數不多時先停「服藥時間到」的提醒。細節見 [`docs/MEDICATION_REMINDERS.md`](docs/MEDICATION_REMINDERS.md) 和 [`docs/CAREGIVER_LIFF.md`](docs/CAREGIVER_LIFF.md)。

## 架構

| 部分 | 技術 |
|---|---|
| Webhook 與業務邏輯 | Flask + Gunicorn，部署在 Render，跟隨 GitHub `master` 自動部署 |
| 操作頁面 | LIFF（`/liff/*`），由同一個 Flask 服務提供；後端驗證 LINE ID token。三種角色共用一個 LIFF，Size 設 Tall |
| 業務資料（使用者、患者、藥袋紀錄、提醒） | PostgreSQL（`DATABASE_URL`） |
| 仿單知識庫 | 獨立 PostgreSQL，使用 pgvector、pg_trgm（`RAG_DATABASE_URL`） |
| 藥袋辨識 | OpenAI 視覺模型，輸出固定欄位與處方 JSON；QR Code 由後端 OpenCV／zxing-cpp 解碼 |
| 仿單問答與看護翻譯模型 | Mac mini 自架 gpt-oss-20b（OpenAI 相容端點，經 Cloudflare Tunnel 與 Access 連線） |
| 服藥提醒 | 獨立排程 `python -m medications.reminders`，每 5 分鐘執行，預設關閉 |

Mac mini 關機時，問藥無法正常回答，藥袋補充可能只有仿單節錄；服藥登記、通知、行事曆和 SOS 不受影響。

## 目錄

```
app.py                      LINE 與 Render 入口（webhook、選單、postback、藥袋流程）
liff/
  elder_api.py              長者頁面與 API
  care_api.py               看護、家屬頁面與 API
  auth.py / receipts.py     ID token 驗證、LIFF 送回聊天室的紀錄
  web/                      頁面、樣式與翻譯表
medications/
  medication_analyzer.py    藥袋影像辨識
  medication_identity.py    藥袋欄位解析、含量與劑型正規化（舊比對器也在這裡）
  layered_identity.py       藥品身分逐層比對（目前使用）
  medication_pick.py        多個候選時讓使用者在 LINE 點選
  medication_rag.py         依確認的藥品補充仿單欄位
  prescription_import.py    處方匯入
  reminders.py / .sql       服藥提醒與 30 分鐘未登記通知
  care_log.py               修改紀錄，以及哪些動作要私訊家屬
  care_ask.py               看護問藥（翻譯前後核對數字）
RAG/
  rag/service.py            仿單問答：整份仿單取用、超長時的相關段落挑選、生成、失敗時的原文節錄
  rag/memory.py             問答的短期選擇性記憶
  rag/ordered_identity.py   V2（預先審核摘要）路徑的藥品身分查詢
  rag/config.py             RAG 設定與環境變數
  data/                     仿單 CSV（1198 筆）
  sql/                      V2 與資料匯入的 SQL
  eval_identity_selfmatch.py 藥品比對自我評估
roles/                      角色與管理者切換
Richmenu/                   Rich Menu 建立與發布
Health_Adapter/             Google Health、Apple Health 介接、健康量測儲存與就診時間線
docs/                       各功能的規格、部署與回滾
tests/                      unittest，依功能分資料夾
```

## 主要流程

### 藥袋辨識與藥品身分

1. 視覺模型讀出藥袋欄位（商品名、中文名、學名、含量、劑型、廠牌、許可證字號等）。
2. `layered_identity.layered_match` 逐層縮小候選，每一層只會排除，不會增加：
   1. **學名（成分）**：正規化（全形轉半形、去標點與空白、鹽類與結晶水如 HCl、sulfate、monohydrate 拆出、去掉賦形劑）。複方藥每個成分都要對上，不能缺也不能多。藥袋印了鹽類、仿單也有寫時，兩者不能矛盾。
   2. **含量**：逐成分比對數字與單位（mg 與毫克相同，0.1 g 等於 100 mg）。
   3. **劑型**：錠、膜衣錠、膠囊、軟膏、凝膠、注射等；緩釋、腸溶等釋放型態必須一致。藥袋只寫「錠」時可對到膜衣錠，但不能對到其他劑型。
   4. **商品名、中文名**：只用來排序，不排除候選（醫院常簡寫或加引號）。雙方共有一個非學名的英文品牌字（不論是否在括號內）視為品名相符；比相似度前先去掉學名，避免「Aceclofenac」被當成品牌「Ascofen」的佐證。
   5. **廠牌**：只加分。
   6. **許可證字號**：最先檢查。有印就只留下許可證相符的那款，其他層仍會檢查，藥袋上的學名或含量與它矛盾時拒答（`license_conflict`）；藥袋只有許可證時直接定案；有印但資料庫沒有就拒答（`license_not_found`），不拿別款代替。
3. 判定結果：
   - `matched`（自動確定）：只剩一款，含量已核對，而且品名或廠牌也對得上；或許可證相符。
   - `ambiguous`（候選點選）：剩下多款，或只剩一款但品名、含量無法確認。LINE 會用 Quick Reply 列出候選（最多 12 款，加上「都不是」）。
   - `not_found`（拒答）：沒有候選，請使用者攜帶藥袋詢問藥師。
4. 「只剩一款」不直接當成確定，因為仿單資料庫只涵蓋部分市售藥品。
5. 同一套規則用在：藥袋補充（即時摘要與 V2 兩種模式，有學名或有許可證時）、長者選藥問答（`consultation_names.py`：處方藥名與仿單品名完全相同時直接採用，否則從藥名與括號內容找出學名再走逐層比對，只接受自動確定）。只有品名、沒有學名也沒有許可證的藥袋，仍用舊的品名比對（`resolve_medication`、`rank_candidates`）。
6. 點選規則（`medication_pick.py`）：只有上傳者能選，每張藥袋只能選一次，而且只能選系統存下來的候選。選定後，以原本的 OCR 文字重新補充那款藥的仿單資料。
7. 結果存在 `ai_medication_scans.parsed_result.rag.identity_match`，`outcome` 欄位記錄 `auto`、`pick`、`refuse`、`user_pick`、`refuse_by_user`，可用來統計三種結果的比例。
8. 安全相關判斷（過敏、劑量）保留規則保護，不完全交給模型。

### 仿單問答

- 入口與記憶規則見 [`docs/RAG_MEMORY.md`](docs/RAG_MEMORY.md)。每輪都重新讀取已確認藥品的仿單，前一輪的回答不當作證據。
- **先確認藥品，再交整份仿單給模型。** 不用關鍵字猜問題類型或挑章節。模型收到該藥所有章節（依「適應症、用法用量、禁忌、警語、交互作用、食物酒精、副作用、成分」排序）和對話前文，自己判斷本輪是新問題還是補充，例如只說「喝兩杯」「最近開刀」也能接上。
- 整份仿單超過證據上限時，用本輪與前兩輪問題的字詞重疊挑段落，權重是仿單內的逆文件頻率，並告訴模型拿到的只是部分段落。
- 拿到完整仿單時，仿單沒寫的內容回答「仿單未提及」；只拿到部分段落時，回答「提供的仿單段落未提及」。
- 系統提示刻意寫成幾條短規則（`SYSTEM_PROMPT`）：說明「藥物交互作用／禁忌／副作用」各章節的意思、問「哪些」時全部列出、藥一律沿用前文但新主題要回答新主題。2026-12-16 在 Mac mini 用 2121 仿單實測：舊的長段落提示把禁忌裡的疾病當成「不可併用的藥」且漏掉多數交互作用；新提示列出全部 8 項交互作用並附引用，「喝兩杯」接上飲酒題，「最近動了手術」回答 CABG 術後 14 天禁用。`reasoning_effort=medium` 在同一題超過 3 分鐘仍未完成，超出逾時，不採用。
- 唯一保留的確定性捷徑：本輪問題明寫「酒」、整份仿單（全部段落，不只放進證據的部分）都沒有「酒」字時，直接回「仿單未提及飲酒」，不呼叫模型。
- 證據上限取兩者較小值：`RAG_QA_EVIDENCE_CHARS`（預設 6000 字，可放下 source_id 2121 約 4300 字的整份仿單），以及模型 context（`RAG_CHAT_CONTEXT_TOKENS`，預設 16384）扣掉指示、對話記憶與兩倍答案額度後的空間。中文約一字一 token。
- 提示順序是「系統指示 → 仿單 → 對話與本輪問題」，同一款藥的追問可重用 Ollama 的前綴快取，不必重讀仿單。
- 每次回答後背景呼叫 Ollama 原生 `/api/generate` 設定 `keep_alive`（`RAG_CHAT_KEEP_ALIVE`，預設 24h），避免模型閒置 5 分鐘後被卸載、下一題多等約 30 秒；Cloudflare Tunnel 沒開放 `/api` 時這個請求無效，不影響回答。

#### 自架模型設定與實測（2026-12-16，Mac mini，Ollama 0.40.21，gpt-oss:20b MXFP4）

- `gpt-oss:20b` 的 `num_ctx` 已設為 16384（原為 Ollama 預設 4096）。還原：在 Mac mini 對 `/api/create` 送 `{"model":"gpt-oss:20b","from":"gpt-oss:20b","parameters":{"temperature":1}}`。16384 時記憶體約 11.2 GB，與 4096 相近。Ollama 的 OpenAI 相容端點（`/v1`）不接受每次請求的 context 設定，所以只能在模型或伺服器端設定。
- 冷啟動載入約 30 秒；讀入提示約每秒 210 tokens；生成約每秒 10–15 tokens。熱的狀態下，約 5000 tokens 提示、130 tokens 答案的一題實測約 13 秒（提示已在快取）；提示全新時依讀入速度推估約 35 秒。
- 只問一款藥能否和別的藥併用時，模型只說這款藥的仿單寫了什麼，不判定能否併用。要比對多款藥，用「完整品名 A＋完整品名 B：問題」，每款藥各自核對身分。
- **安全檢查（`safety_guard`）**：模型回答送出前逐句、逐子句檢查。仿單沒有寫的安全判斷（「可以喝／可以開車／可以一起吃／沒關係／若要飲酒…適量」）和停藥建議（「停止服藥／先停藥／自行停藥」）會被刪掉；命中的字詞若原本就在仿單原文中（例如「應立即停藥」）則保留，以問號結尾的重述問題不動。刪除後內容太少時改用最相關的仿單原句。回答會附上「是否適用於您，請向醫師或藥師確認」。只靠提示要求模型做不到這件事（評測中 B 版提示仍出現「可以開車」「請先停止服藥」），所以放在程式端。
- 模型逾時或沒有產生回答時，改為引用與問題最相關的仿單原句（至少兩個有意義的字對上），並註明是系統擷取；找不到相關句子就直接說無法回答，不宣稱「未提及」。
- 模型因 token 用盡而中斷時，以兩倍的 `RAG_CHAT_MAX_TOKENS`（預設 1024）重試一次。

## 環境變數

只列名稱。實際值在 Render 設定，不寫進倉庫。

- LINE：`CHANNEL_ACCESS_TOKEN`、`CHANNEL_SECRET`
- 資料庫：`DATABASE_URL`、`RAG_DATABASE_URL`
- OpenAI：`OPENAI_API_KEY`、`MEDICATION_VISION_MODEL`
- 問答模型：`RAG_CHAT_BASE_URL`、`RAG_CHAT_API_KEY`、`RAG_CHAT_MODEL`、`RAG_CHAT_TIMEOUT`、`RAG_CHAT_MAX_TOKENS`、`RAG_CHAT_CONTEXT_TOKENS`、`RAG_CHAT_KEEP_ALIVE`、`CF_ACCESS_CLIENT_ID`、`CF_ACCESS_CLIENT_SECRET`
- RAG 開關與參數：`RAG_ENABLED`、`RAG_MEDICATION_ENABLED`、`RAG_MEDICATION_PRECOMPUTED`、`RAG_QA_EVIDENCE_CHARS`、`RAG_TOP_K`、`RAG_MAX_EVIDENCE_CHARS`、`RAG_ENABLE_EMBEDDINGS`、`RAG_EMBEDDING_MODEL`、`RAG_EMBEDDING_DIM`、`RAG_SHOW_TIMING`、`RAG_PERFORMANCE_DB_ENABLED`
- LIFF：`LIFF_ID`、`LIFF_CHANNEL_ID`、`CARE_LANGS`
- 提醒：`MED_REMINDERS_ENABLED`、`LINE_QUOTA_RESERVE`（預設 40）。排程服務也要設 `DATABASE_URL`、`CHANNEL_ACCESS_TOKEN`、`LIFF_ID`
- 其他功能：`MASTER_ROLE_SWITCH_ENABLED`、`MASTER_LINE_USER_IDS`、`GOOGLE_HEALTH_*`、`PUBLIC_BASE_URL`

## 測試

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -t .
```

資料庫整合測試要設定以下變數，沒設定的會略過。請指向可清空的測試資料庫，裡面只能放合成資料：

- `MED_TEST_DSN`：業務資料表（提醒、藥袋點選、LIFF 頁面、LINE 訊息入口）
- `RAG_MEMORY_TEST_DSN`：問答記憶
- `RAG_TEST_DSN`：仿單檢索排序（需要 pgvector）
- `HEALTH_TEST_DSN`：健康量測、上傳金鑰、就診時間線

測試沒跑過之前，不能認定改動是正確的。

### 問答題組評估（正確率與延遲）

`RAG/eval/qa_set.json` 是固定題組：27 題，五份倉庫 CSV 內的仿單（Rosuvastatin、Nifedipine 緩釋錠、Vildagliptin/Metformin、Repaglinide、Pregabalin），涵蓋交互作用、飲酒與食物、手術與檢查、服藥時間、副作用、警語、仿單沒寫的事，以及沿用或換主題的追問。每題列出必須出現的事實（只取自仿單原文）和不可出現的說法（包含仿單沒寫的「可以…」安全判定與停藥建議）。延遲目標：一般 30 秒內、最長 60 秒。

```bash
# 能連到模型時直接跑（用 RAG_CHAT_* 設定）
python -m RAG.eval.qa_eval run --out RAG/eval/results/<name>.jsonl
# 或分開：這裡產生請求 → 在連得到模型的機器送出 → 回來計分
python -m RAG.eval.qa_eval export --out requests.json
python -m RAG.eval.qa_eval score --requests requests.json --replies replies.json --out RAG/eval/results/<name>.jsonl
python -m RAG.eval.qa_eval report RAG/eval/results/<name>.jsonl
```

請求由正式程式 `answer_drug_question` 產生，所以提示、證據挑選與記憶格式的修改都會照實反映。結果存在 `RAG/eval/results/`。自動評分只檢查關鍵字，仍要人工看過失敗與通過的回答。

結果（2026-12-16，Mac mini gpt-oss:20b，num_ctx 16384，reasoning_effort low，同一套評分 v3）：

| 版本 | 正確 | 延遲中位數 | p90 | 最長 | 30 秒內 | 超過 60 秒 |
|---|---|---|---|---|---|---|
| ef1c00b（基準） | 21/27（78%） | 28.2 秒 | 44.5 秒 | 57.1 秒 | 14/26 | 0 |
| B：不自行下「可以」結論、最多 5 點、成分去賦形劑 | 24/27（89%） | 25.3 秒 | 39.0 秒 | 70.9 秒 | 17/26 | 2 |

加上安全檢查（`safety_guard`）後，用同一批回答重算：基準 26/27、B 27/27（`*-guarded.jsonl`）。安全檢查前 B 仍錯的題：q01、q21 回答「可以…，但…」；q13 建議「請先停止服藥」。超過 60 秒的兩題：q22 列了 12 點（沒遵守最多 5 點）、q17 只有 114 個輸出 token 卻花 71 秒，推測與同時段的正式請求排隊有關。基準的錯誤集中在「可以喝酒／可以開車／可以同時服用」與一次停藥建議。評分 v1 → v3 的修正（否定詞、重述問題、全題禁用停藥建議）兩個版本都用同一套重算。

### 藥品比對評估

```bash
python -m RAG.eval_identity_selfmatch
```

這支腳本把每份仿單的有效成分與含量當成一張模擬藥袋，有一組帶自身品名、一組不帶，再拿去比對全部仿單，統計自動確定、候選點選、拒答的比例。「自動確定成別款」必須維持 0。模擬藥袋是乾淨的文字，不是照片的 OCR 結果；真實照片要另外測。

## 部署與驗證

1. 發布前確認 `master` 最新提交，以及 Render 服務連結的 repo 與分支，並保留別人的提交。
2. 推上 `master` 後 Render 自動部署。核對 Render 的 Live commit，以及正式 `GET /` 回應 200、`X-Deploy-Commit` 等於部署的提交、`X-RAG-Memory`。
3. 提醒排程是另一個 Render 服務，要確認它也更新到同一個提交。
4. 用合成帳號在 LINE 做冒煙測試：打「服藥時間」、上傳藥袋、選藥、問答、追問、長者回報不舒服。
5. 失敗時在 Render 的 Deploys 頁回滾到上一個成功部署。細節見 [`docs/RAG_MEMORY.md`](docs/RAG_MEMORY.md)。
6. 每次上線記錄實際提交、測試、部署狀態與待驗證事項。

## 隱私

藥袋照片含姓名與病歷號。不能放進公開倉庫、一般日誌或交接文件；需要當測試資料時要先遮蔽。測試一律使用合成資料。

## 待辦與未驗證事項

- 成分別名表目前只有少數內建項目（APAP、paracetamol → acetaminophen）。中文成分名還對不到英文成分欄；預計從政府資料的中英文品名與成分欄自動建表。
- 看護介面的候選點選提示目前只有中文。
- 長者選藥在有多個候選時不會列出讓長者點選，只會保持「未確認」；處方藥名只有學名時屬於這種情況。
- 線上仿單資料庫中，各藥品「食物／酒精注意」欄位的完整度尚未逐筆檢查；倉庫內 CSV 約 47% 是空的或佔位文字。
- 同成分、同含量、同劑型的多家廠商，是否改成選仿單最完整的一份當證據，尚未決定。
- `Health_Adapter/`：上傳金鑰已改存雜湊、Apple 端點已補輸入驗證與錯誤遮蔽；Google Health 心率與血氧的 API 呼叫尚未用真實帳號驗證，見 [`docs/HEALTH_TIMELINE.md`](docs/HEALTH_TIMELINE.md)。

## 其他文件

- [`docs/PROJECT_CONTEXT.md`](docs/PROJECT_CONTEXT.md)：角色、資料庫邊界、藥袋辨識與仿單查詢的既有規則
- [`docs/RAG_MEMORY.md`](docs/RAG_MEMORY.md)：問答記憶、測試、部署與回滾
- [`docs/LIFF.md`](docs/LIFF.md)：長者 LIFF 頁面、LINE Developers 設定與上線步驟
- [`docs/CAREGIVER_LIFF.md`](docs/CAREGIVER_LIFF.md)：看護、家屬 LIFF、群組選單、權限與修改紀錄
- [`docs/MEDICATION_REMINDERS.md`](docs/MEDICATION_REMINDERS.md)：服藥提醒與通知時間
- [`docs/MASTER_ROLE_SWITCH.md`](docs/MASTER_ROLE_SWITCH.md)：管理者身份切換
- [`docs/HEALTH_TIMELINE.md`](docs/HEALTH_TIMELINE.md)：穿戴資料、看診資料（就診時間線）與長者行事曆選單
- [`RAG/V2.md`](RAG/V2.md)：藥袋補充的預先審核摘要路徑
