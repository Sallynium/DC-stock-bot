# 開發交接（2026-07-10）

> 取代 `2026-07-07-shioaji-execution-whitepaper.md`（該計畫已全數執行完畢）。
> 新 session 起手式：讀 `docs/ARCHITECTURE.md`（全局地圖）→ 讀本檔（現在該幹嘛）。

## 現況

- main = origin/main，**80 個 pytest 全過**，工作樹乾淨。
- 已上線功能：模組 A–G 全部完成（監控/日報/AI 股評/互動 UI//filter/
  /rank_*//quote//推薦），詳見 ARCHITECTURE.md 第 2 節。
- 今日（2026-07-10）出貨：
  - `/推薦` 自然語言選股（模組 G）：Gemini structured output 翻譯 →
    白名單因子 DSL → 全市場篩選 → 決選 N 檔（spec:
    `docs/superpowers/specs/2026-07-10-nl-screening-design.md`）
  - 翻譯層 few-shot 範例 ×5 + 翻譯 log（`原文 → DSL`，INFO 級）
  - 決選 context 固定附法人/估值基本盤（enrichment 軟失敗）

## 下一步（優先序已與使用者對齊）

1. **`/推薦` 翻譯品質迭代**（持續性小工）：讓男友實際用一週，從 log 撈
   「翻歪的句子」加進 `gemini_ai._translation_system_prompt()` 的 few-shot。
   有測試防因子名漂移（`test_translation_prompt_examples_use_valid_factors`）。
2. **策略存檔 + 定時推播**（約半天，下一個大項）：
   `/推薦存檔 名稱:<x>` 把 DSL 存 DB（新表，參考 alert_rules 模式）→
   `/推薦跑 <名稱>` 重跑 → APScheduler 15:40 自動跑已存策略推播到頻道。
   做之前照慣例走 brainstorming → spec → plan。
3. **上櫃（TPEx）覆蓋**（約一天）：櫃買中心有自己的 OpenAPI，需要一套
   對應 twse.py 的快照客戶端。**先確認使用者真的常撞到上櫃缺口再做。**
4. 技術債（低優先，健檢時擱置）：
   - FinMind/TWSE 共用 aiohttp ClientSession（省 TLS 握手）
   - momentum 均線判斷與 `indicators.ma_alignment_label` 重工整合

明確不做：下單功能（含模擬）、OR 條件邏輯、回測。

## 鐵則（違反就停）

1. 零下單路徑；Shioaji `simulation=True` 不准改（金鑰有真實交易權限）。
2. 只用 `.venv\Scripts\python.exe`；宣稱完成前先跑 `-m pytest -q` 全綠。
3. 大功能先 brainstorming/spec/plan，feature branch 開發，完成 merge + push。
4. 數據源故障與「0 檔通過」必須區分呈現（見 ARCHITECTURE.md 第 7 節）。
5. 秘密只放 `.env`；刪檔/覆寫非自己建立的內容/對外發布先問使用者。

## 環境地雷（全部真實踩過）

- PowerShell 5.1 沒有 `&&`；cp950 要 `$env:PYTHONIOENCODING='utf-8'`。
- TWSE SSL：Python 3.13 需清 `VERIFY_X509_STRICT`（twse.py 已處理勿動）。
- FinMind 免費版：全市場快照回 400（Sponsor 專屬），TaiwanStockInfo 例外。
- Shioaji：平日 08:00–20:00 才有行情回應；session 有上限，bot 與
  `scripts/shioaji_cert_test.py` 不要同時跑。
- 長期記憶（`~/.claude/projects/.../memory/`）也記了這些，跨 session 會自動載入。

## 使用者偏好

- 繁體中文、直接、不囉嗦、給可照做的步驟。
- 完成的定義：測試全綠 + 驗證跑過 + push，不要說「應該可以」。
- 大型多步驟任務偏好 subagent-driven-development；token 吃緊時會要求
  寫詳細 plan/handoff 讓低階模型接手（plan 要寫到可逐字照抄的等級）。
