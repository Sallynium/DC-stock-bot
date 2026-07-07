# Shioaji 行情整合 — 執行白皮書（交接文件）

> 給接手的 Claude（任何等級模型皆可）：這份文件 + 兩份規格/計畫文件 = 你需要的全部脈絡。
> **不要重新設計、不要重新討論架構** — 設計已定案並經使用者核准，你的工作是照計畫執行。

## 0. 一句話任務

照 [`docs/superpowers/plans/2026-07-07-shioaji-quotes-integration.md`](../superpowers/plans/2026-07-07-shioaji-quotes-integration.md)
的 6 個 Task **逐字執行**（每個 Task 內含完整程式碼與測試碼，直接抄），完成後合併回 main 並 push。

## 1. 現況（2026-07-07 交接時點）

| 項目 | 狀態 |
|---|---|
| 設計 spec | ✅ 已核准並 commit（`ca51101`）`docs/superpowers/specs/2026-07-07-shioaji-quotes-integration-design.md` |
| 實作計畫 | ✅ 已 commit（`ee11683`）`docs/superpowers/plans/2026-07-07-shioaji-quotes-integration.md` |
| 程式碼實作 | ❌ **完全還沒開始**（0/6 Task） |
| 分支 | main（乾淨），worktree 尚未建立 |
| 測試基線 | 34 個 pytest 全過（開工前先跑一次確認） |
| Shioaji 認證 | ✅ 已通過（模擬登入+下單，`scripts/shioaji_cert_test.py`） |
| `.env` | 已有 `SHIOAJI_API_KEY` / `SHIOAJI_SECRET_KEY`（**這組金鑰有真實交易權限**） |
| shioaji 套件 | 已裝在 `.venv`（1.5.5），但尚未寫進 requirements.txt（Task 1 會加） |

## 2. 鐵則（違反任何一條就停下來）

1. **零下單路徑**：整個 codebase 不得出現 `place_order` / `StockOrder`（唯一例外：`scripts/shioaji_cert_test.py`）。
   金鑰有交易權限，`simulation=True` 是預設安全帶，不准改成 False。
2. **只能用 `.venv\Scripts\python.exe`**：PATH 上裸的 `python`（D:\Python36，實為 3.13.2）沒裝依賴。
3. 每個 Task 照 TDD 順序：先寫測試 → 確認 fail → 實作 → 確認 pass → commit。計畫裡每步都有現成指令。
4. 既有 34 個測試不得退步；每個 Task 的 commit 訊息計畫裡已寫好。
5. 卡住兩次以上就停，把卡點寫清楚回報使用者，不要瞎猜硬改。

## 3. 執行步驟（低階模型照這個順序）

```powershell
# (1) 開工前基線
git status                                  # 應為乾淨
.venv\Scripts\python.exe -m pytest -q       # 應 34 passed

# (2) 開分支（直接在主 checkout 開即可，.venv 就在這裡，比 worktree 省事）
git checkout -b feature/shioaji-quotes

# (3) 打開計畫檔，從 Task 1 做到 Task 6，每步照抄
#     docs/superpowers/plans/2026-07-07-shioaji-quotes-integration.md

# (4) 全部完成後的驗收
.venv\Scripts\python.exe -m pytest -q       # 全綠
.venv\Scripts\python.exe -c "import bot; import cogs.quote; from services import market, shioaji_client; print('imports ok')"
Select-String -Path services\*.py,cogs\*.py,bot.py -Pattern "place_order|StockOrder"   # 應無輸出

# (5) 合併 + push（使用者已同意完成即 push）
git checkout main
git merge feature/shioaji-quotes
.venv\Scripts\python.exe -m pytest -q       # 合併後再跑一次
git push origin main
git branch -d feature/shioaji-quotes
```

## 4. 環境地雷（前人踩過的坑，全部真實發生過）

- **PowerShell 5.1**：沒有 `&&`，要用 `;` 或分開執行。
- **cp950 編碼**：跑會印中文的 Python 腳本前先 `$env:PYTHONIOENCODING='utf-8'`，否則 UnicodeEncodeError。
- **TWSE SSL**：Python 3.13 連證交所要清 `VERIFY_X509_STRICT` 旗標，`services/twse.py` 已處理，不要動它。
- **FinMind 免費版**：全市場快照（不帶 data_id）會回 400，是 Sponsor 專屬；本次任務用不到，別誤用。
- **Shioaji 冒煙測試時間窗**：平日 08:00–20:00 才有回應（18:00–20:00 限台灣 IP）。
  計畫 Task 6 Step 4 是「條件性」步驟，窗口外跑到空結果 `{}` 是正常的，不算失敗。
- **Shioaji session 上限**：跑 bot 或冒煙測試時，不要同時跑 `scripts/shioaji_cert_test.py`。

## 5. 設計要點速記（詳見 spec，這裡只列會影響實作判斷的）

- `services/shioaji_client.py`：模組級單例 `_api` + `asyncio.Lock`，shioaji 是同步庫全部 `asyncio.to_thread` 包裝；
  未設金鑰回空值（不 log error）；呼叫失敗 `_reset()` 下次自動重登。lazy import shioaji（在 `_login()` 內）。
- `services/market.py`：對外函式簽名不變（`fetch_latest_price` / `fetch_intraday_5m` / `fetch_daily_history`），
  新增批量 `fetch_latest_prices()`。Shioaji 優先 → yfinance 備援。`fetch_daily_history` 維持純 yfinance。
- `cogs/alerts.py`：`run_market_scan` 一輪只打一次批量 snapshot；`_scan_ticker` 簽名加 `snapshot_price` 參數；
  `_evaluate` 的 BREAK_DOWN_MA / KD 分支加空表守衛。
- `cogs/quote.py`：`/quote` 指令。**台股慣例紅漲綠跌**（測試有驗證這個）。
- kbars 重採樣：shioaji 1 分 K 的 ts 是 bar「收盤」時間 → resample 用 `label="right", closed="right")`。
- Snapshot 的 ts 是 **奈秒** epoch。

## 6. 這個任務之後的待辦（不要現在做，只是別忘了）

1. **自然語言選股功能**（已排程，使用者核准）：`/推薦 條件:"..." 檔數:5`，
   三段式：Gemini 白名單因子翻譯 → Python 執行篩選 → Gemini 決選。
   詳見長期記憶 `nl-screening-feature-queued.md`。做之前要先走 brainstorming → spec → plan 流程。
2. 低優先技債（前次健檢擱置）：FinMind 共用 aiohttp ClientSession；
   momentum 均線判斷與 `services/indicators.py` 的 `ma_alignment_label` 重工整合。

## 7. 使用者偏好

- 繁體中文、說話直接、不要冗長解釋、給可照做的步驟。
- 完成的定義：測試全綠 + 驗收指令跑過 + push。宣稱完成前先跑驗證，不要用「應該可以」。
- 刪檔/覆寫非自己建立的內容/對外發布前要先問。
