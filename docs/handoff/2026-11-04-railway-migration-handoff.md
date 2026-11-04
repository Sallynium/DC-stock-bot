# 開發交接：Zeabur 倒站 → 搬遷至 Railway

日期：2026-11-04
用途：帶去其他裝置接續開發時，貼一句「讀 docs/ARCHITECTURE.md 和這份 handoff，接著做」即可上手。

## 一句話狀態

Zeabur 服務終止（使用者原話：「Zeabur倒了」），原本在 Zeabur 正式運行的
StockMaster Bot（模組 I 已出貨穩定運行，見
[2026-08-06-session-wrap-handoff.md](2026-08-06-session-wrap-handoff.md)）
需要搬到 Railway。這個 session 做的是**程式碼側的遷移準備**：已 commit
並 push 到 `main`（`1e1fbdf`），**但 Railway 帳號/專案/環境變數的實際設定
使用者還沒做**，不是這個 session 能代勞的部分。下一步是使用者在 Railway
dashboard 完成部署，若遇到問題回來接續。

## 工作目錄與分支

- 已在 `main`，跟遠端同步，`git status` 乾淨。
- 最新 commit：
  ```
  1e1fbdf feat: prepare Railway deployment (Zeabur shut down)  ← 最新
  08d7ecd fix: bound Gemini calls with a timeout to stop unresponsive-model hangs
  ```

## 這一輪做了什麼：Railway 遷移的程式碼準備

### 1. 修掉遷移唯一的程式碼地雷：`DATABASE_URL` scheme 不相容

`config.py` 用 SQLAlchemy 的 asyncpg driver，連線字串必須是
`postgresql+asyncpg://` scheme。但 Railway 的 Postgres 附加元件給的
`DATABASE_URL` 是標準 libpq scheme（`postgres://` 或 `postgresql://`），
直接貼上去會在 `create_async_engine()` 炸掉（找不到對應 dialect）。

已在 `config.py` 載入 `DATABASE_URL` 時自動正規化：

```python
if _raw_database_url.startswith("postgres://"):
    _raw_database_url = "postgresql+asyncpg://" + _raw_database_url[len("postgres://"):]
elif _raw_database_url.startswith("postgresql://"):
    _raw_database_url = "postgresql+asyncpg://" + _raw_database_url[len("postgresql://"):]
```

所以使用者可以把 Railway 給的原始字串**直接貼**到環境變數，不用手動改
scheme。已用 `tests/test_config.py`（原有測試全過）＋手動跑
`DATABASE_URL="postgres://u:p@h:5432/railway" python -c "import config; print(config.DATABASE_URL)"`
驗證輸出為 `postgresql+asyncpg://u:p@h:5432/railway`。

### 2. 新增 `railway.json`

明確指定 builder 為 Dockerfile（避免 Railway 誤判成 Nixpacks）＋
`restartPolicyType: ALWAYS`（這是純背景 worker，Discord Gateway 斷線/
意外退出都該無條件重啟，沒有限制重試次數的理由）。

### 3. 文件/註解更新（不影響行為）

`Dockerfile` 開頭註解、`.env.example` 的 `DATABASE_URL` 說明、
`docs/ARCHITECTURE.md` 第 10 節部署那行，都把 Zeabur 改成 Railway。
**`docs/ARCHITECTURE.md` 第 11 節列的歷史生產事故教訓刻意保留原樣**
（大多是在 Zeabur 上發生的真實事故），只在最上面加一句提醒：搬平台不代表
這些坑消失（尤其 `DATABASE_URL` 沒接對會資料庫歸零那個，換了平台一樣
會重演，只是連線字串格式換了）。

## 使用者接下來要做的事（Railway dashboard，這個 session 做不到）

依序列給使用者的清單（已在對話中完整交代過一次）：

1. **Railway 建新專案 → Deploy from GitHub repo**，選 `DC-stock-bot`。
   有 `Dockerfile` + `railway.json`，Railway 會自動用 Docker builder。
2. **加 PostgreSQL 服務**（"+ New" → Database → PostgreSQL）。
   ⚠️ 這是最容易出事的一步——沒接到真 Postgres 就會悄悄 fallback SQLite，
   容器一重啟資料就歸零（同 2026-07-23 Zeabur 事故的翻版）。
3. **填環境變數**（對照 `.env.example`）：`DISCORD_TOKEN`、
   `FINMIND_API_KEY`、`GEMINI_API_KEY` 必填；`FUGLE_API_KEY`、
   `MARKETAUX_API_KEY`、`SHIOAJI_API_KEY`/`SHIOAJI_SECRET_KEY` 選填；
   `SHIOAJI_SIMULATION=true`；`DATABASE_URL` 直接貼 Railway Postgres
   給的原始字串（或用 Reference Variable `${{Postgres.DATABASE_URL}}`）；
   `TZ=Asia/Taipei`。
4. **開機後檢查 log**：「資料庫初始化完成 (...)」括號內容必須是
   `host:port/database` 格式，不能是 `sqlite+aiosqlite:///stockbot.db`。
5. **舊 Zeabur 服務**：若還留著且連著同一組 `DISCORD_TOKEN`，要先關掉，
   避免兩邊搶 Gateway 連線。既然 Zeabur 已經倒站，這點應該不用擔心。

**Discord Developer Portal 不需要改任何東西**（已跟使用者確認原因）：
bot 只用 `discord.Intents.default()`（`bot.py:34`），沒有任何
Privileged Gateway Intents；用 Gateway WebSocket 不是 HTTP Interactions
Endpoint，Portal 的 Interactions Endpoint URL 欄位保持空白；Token 不需要
重新產生；Slash commands 會在 `setup_hook` 的 `self.tree.sync()` 自動
重新註冊。

## 給接手者的一句話起手式

「讀 [docs/ARCHITECTURE.md](../ARCHITECTURE.md)（尤其第 10-11 節）和這份
handoff（[docs/handoff/2026-11-04-railway-migration-handoff.md](2026-11-04-railway-migration-handoff.md)），
程式碼側的 Railway 遷移準備已完成並 push，等使用者回報 Railway dashboard
那邊的部署結果（成功、或遇到什麼錯誤 log）再接續。」
