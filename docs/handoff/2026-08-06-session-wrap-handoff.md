# 開發交接：模組 I 收尾 + 一連串生產環境事故排查

日期：2026-08-06
用途：帶去其他裝置接續開發時，貼一句「讀 docs/ARCHITECTURE.md 和這份 handoff，接著做」即可上手。

## 一句話狀態

模組 I（晨間美股/夜盤簡報）**已完整出貨並在 Zeabur 正式運行**，這個 session
處理的是後續一連串真實部署後才暴露出來的生產環境 bug（環境差異、外部服務
限制、Discord API 限制），**全部已修復、驗證、commit、push**，目前
`main` 分支跟遠端同步，沒有已知未解問題。下一步是全新工作，不是接續。

## 工作目錄與分支

- 已在 `main`，`git status` 乾淨。
- 最新 commit：

```
b91cf1e fix: retry Shioaji futures snapshot once after token expiry  ← 最新
48f8f64 Merge remote-tracking branch 'origin/main'（跟另一個 session 的效能優化分支合併）
91d91e1 fix: add exponential-backoff retry for transient Gemini API errors
d1da2f2 fix: use embed description instead of fields for morning brief
383ea5c fix: clamp morning brief embed fields to Discord's 1024-char limit
```

（再往前是模組 I 的 Task 1-10、NewsCatcher→Marketaux 換源，詳見
[2026-07-17-morning-brief-shipped-handoff.md](2026-07-17-morning-brief-shipped-handoff.md)）

## 這一輪做了什麼：一連串生產環境事故的排查與修復

模組 I 上線後，使用者陸續把 Zeabur 的真實日誌貼過來，每一個都是實際
發生的 bug，不是猜測。依時間序（完整技術細節都已寫進
**docs/ARCHITECTURE.md 第 11 節「生產環境踩過的坑」**，這裡只列摘要）：

| 日期 | 問題 | 根因 | 修法 |
|---|---|---|---|
| 07-16 | Gemini 404「不再提供」 | `gemini-2.5-flash` 對新金鑰下架 | 改用滾動別名 `gemini-flash-latest` |
| 07-16 | Shioaji 時間顯示多 8 小時 | `ts` 奈秒數已是台灣時間，又被當 UTC 轉一次 | `_snapshot_from` 不做二次轉換 |
| 07-17 | Shioaji `TypeError: contracts_timeout` | `requirements.txt` 沒鎖版本，Zeabur 裝到舊版 | 鎖死 `shioaji==1.5.6` |
| 07-17 | NewsCatcher 403 | Cloudflare 擋 Zeabur 的雲端主機 IP（跟 UA 內容無關，換 UA 也沒用） | **整個換源**：改用 Marketaux（同步 REST，無 Cloudflare） |
| 07-21 | 晨報整則推播失敗 | 5 則新聞疊起來超過 Discord 單一 field 1024 字元上限 | 先加 `_clamp()`，後改用 `embed.description`（4096 上限）＋ Markdown 段落 |
| 08-04 | Gemini 503 UNAVAILABLE | Gemini 暫時性流量尖峰，原本單試一次就放棄 | `_generate()`/`translate_screen_query()` 加指數退避重試 |
| 08-06 | Shioaji 期貨區塊降級 | Session token 過期（bot 閒置太久沒呼叫 Shioaji），晨報一天一次、失敗要等隔天 | `fetch_futures_snapshot` 失敗立即重置重試一次 |

**中間還處理了一次分支合併**：使用者另一台裝置/另一個 session 同時在做
全專案效能優化（併發抓取、共用 HTTP session、修一個 `DATABASE_URL` 沒接
Postgres 導致資料庫每次重啟就歸零的資料持久化事故），push 時兩邊分支
分岔，`git merge origin/main` 只在 `docs/ARCHITECTURE.md` 撞了一個小衝突
（測試數字那行），已用合併後跑出來的真實數字解決；`services/gemini_ai.py`
雖然兩邊都大改，但改的是檔案裡不同區域，自動合併成功。

## 這輪的方法論教訓（也寫進 ARCHITECTURE.md 第 11 節，但值得在這裡強調）

1. **「執行成功」的排程 log 不代表使用者真的收到東西**——例外被
   try/except 接住只是不會讓程式崩潰，不代表對外有效果。
2. **本機測試通過≠生產環境會通過**——NewsCatcher 那次是最好的例子，同一支
   程式碼、同一組 header，本機正常、Zeabur 一直 403，根因是 IP 信譽而非
   程式碼問題。卡在這種自己無法控制的第三方資安機制時，優先考慮換一個
   架構更簡單的服務，而不是死磕繞過。
3. **對日誌訊息的猜測要用真實 traceback 驗證**——這次 Shioaji 事故一開始
   猜是夜盤空窗期，猜錯了；拿到 traceback 才確認是 token 過期。
4. **要不要加重試，取決於這個呼叫端多快會有下一次自然重試機會**——一天
   一次的排程 vs 每 5 分鐘一次的排程，同一種失敗的實際代價差很多，不是
   每個外部服務呼叫都要無腦加重試。

## 環境地雷（累積清單，完整版見 ARCHITECTURE.md 第 10-11 節）

- PowerShell 5.1 沒有 `&&`；一律用 `.venv\Scripts\python.exe`。
- Windows 主控台 cp950：印中文腳本先 `$env:PYTHONIOENCODING='utf-8'`。
- Shioaji/numpy 等原生套件首次 import 偶爾被防毒軟體暫時擋，重跑一次通常就正常。
- 第三方套件版本一律鎖確切版本號，不要用 `>=`。
- 不同外部 API 對 User-Agent／IP 來源的容忍度不一樣，本機驗證過的設定不保證生產環境也過得去，要實際部署驗證。
- `.env` 裡已有 `SHIOAJI_API_KEY`/`SHIOAJI_SECRET_KEY`/`GEMINI_API_KEY`/
  `MARKETAUX_API_KEY`（`NEWSCATCHER_API_KEY` 已棄用移除）；`.gitignore` 已排除。
- Zeabur `DATABASE_URL` 務必確認真的指向 Postgres（驗證方式：啟動 log
  「資料庫初始化完成 (...)」括號內容應為 `host:port/database` 格式，不是
  `sqlite+aiosqlite:///stockbot.db`）——這台已於 2026-08-04 確認正確接對。

## 給接手者的一句話起手式

「讀 [docs/ARCHITECTURE.md](../ARCHITECTURE.md)（尤其第 11 節生產環境
踩過的坑）和這份 handoff
（[docs/handoff/2026-08-06-session-wrap-handoff.md](2026-08-06-session-wrap-handoff.md)），
模組 I 已全部完成上線且穩定運行，目前沒有待續工作，等新需求。」
