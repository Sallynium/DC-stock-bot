# StockMaster Bot 📈

Discord 智能股市分析與精準觸價通知機器人 — 專為台股投資人打造。

> 開發者請先讀 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)（架構說明書）
> 與 [docs/handoff/](docs/handoff/) 最新一份交接文件。

四維一體核心功能：

| 模組 | 功能 | 觸發方式 |
|------|------|----------|
| A | 盤中即時觸價與技術面監控 (MA 跌破 / KD 黃金交叉 / 目標價) | 交易日 09:00–13:30 每 5 分鐘自動掃描 |
| B | 盤後高密度法人籌碼日報 (Embed 卡片) | 交易日 15:30 自動推送 |
| C | Gemini AI 股評大師 (漲跌因果 / 營收健檢 / 市場情緒) | 日報按鈕或 Slash Commands |
| D | 互動式 UI (Discord Buttons，重啟後仍可響應) | 附掛於日報訊息下方 |

## Slash Commands

| 指令 | 說明 |
|------|------|
| `/alert_price <代號> <漲破/跌破> <目標價>` | 建立觸價監控 |
| `/alert_indicator <代號> <KD交叉/跌破均線> [參數]` | 建立技術指標監控 (跌破均線需指定 MA 長度，如 20) |
| `/alert_list` / `/alert_remove <id>` | 查看 / 刪除監控規則 |
| `/track_add <代號>` | 將個股加入本頻道盤後日報清單 |
| `/track_remove <代號>` / `/track_list` | 管理追蹤清單 |
| `/report_now <代號>` | 立即手動產生日報 (測試用) |
| `/why <代號>` | AI 分析今日漲跌因果 |
| `/revenue <代號>` | AI 診斷月營收動能 |
| `/sentiment <代號>` | AI 量化市場多空情緒 |
| `/filter <策略>` | AI 智能選股三強：量化多因子全市場初篩 + Gemini 決選 3 檔 |
| `/quote <代號>` | 即時報價：成交價/漲跌/量/買賣一檔 (Shioaji 即時行情) |
| `/推薦 <條件> [檔數]` | AI 自然語言選股：白話描述條件，AI 翻譯成量化因子後全市場篩選並決選 1-10 檔 |
| `/夜掃訂閱` / `/夜掃退訂` | 本頻道訂閱 / 取消夜間策略掃描推播（開盤日 21:00 自動推播） |
| `/夜掃` | 立即執行夜間策略掃描：法人鎖碼·窒息量築底（上市＋上櫃） |
| `/晨報訂閱` / `/晨報退訂` | 本頻道訂閱 / 取消晨間簡報推播（開盤日 06:30 自動推播） |
| `/晨報` | 立即產生晨間簡報：美股收盤＋台指期夜盤＋台積電ADR＋財經新聞＋AI開盤展望 |
| `/help` | 機器人全功能總覽 |

### `/推薦` 自然語言選股 (模組 G)

用白話自訂條件，例：`/推薦 條件:外資買超跟投信差距最懸殊的 檔數:5`。
Gemini structured output 把語句翻成「白名單因子 DSL」(因子 enum 鎖死，
無法引用不存在的數據；如「投顧買賣超」會誠實回報無此公開數據)，
Python 對全市場向量化篩選後交給 Gemini 決選。可用因子：法人買賣超
(可回溯 1-5 日/差距/連買天數)、外資持股比例與日增、收盤/漲跌/量/市值、
PER/PBR/殖利率、產業別；深度因子 (均線多頭排列/量比/營收 YoY/近四季 EPS)
僅驗證初篩前 30 檔。Embed 會印出 AI 的條件解讀供驗證。範圍：上市普通股。

### `/filter` 選股策略 (模組 E)

| 策略 | 量化硬指標 |
|------|-----------|
| 價值投資 | 本益比 < 15 + 推算 ROE > 15% (PBR/PER) + 近四季 EPS 連續為正 |
| 籌碼動能 | 外資 + 投信連 5 日同步買超 + 站上均線且 MA5 > MA20 > MA60 |
| 高殖利率存股 | 現金殖利率 > 5% + 連續 5 年配發現金股利 + 最新營收 YoY 為正 |

初篩用 FinMind「全市場單日快照」一次掃 1800 檔 (免費額度友善)，
只對前 25 檔倖存者做個股級驗證，最終前 15 檔交給 Gemini
(`GEMINI_FILTER_MODEL`，預設 `gemini-2.5-pro`) 精選 3 檔，
輸出推薦指數、核心理由與風控防守價。初篩與 AI 結果皆有當日快取。

## 技術棧

- Python 3.10+ / 全異步架構 (asyncio)
- discord.py v2 (Application Commands + Component Views + DynamicItem 持久按鈕)
- PostgreSQL + SQLAlchemy async (本地開發自動 fallback SQLite)
- FinMind API (籌碼/營收/新聞) + yfinance (盤中 5 分 K)
- 永豐金 Shioaji API (即時報價/盤中 K 線；只作行情查詢，yfinance 備援)
- Google GenAI SDK (`google-genai`, gemini-2.5-flash/pro)
- APScheduler (Asia/Taipei Cron)

## 本地開發

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -r requirements.txt
copy .env.example .env         # 填入 DISCORD_TOKEN / FINMIND_API_KEY / GEMINI_API_KEY
python bot.py
```

未設定 `DATABASE_URL` 時自動使用本地 SQLite (`stockbot.db`)，方便開發測試。

## Zeabur 部署

1. 將本 repo 推上 GitHub，於 Zeabur 建立服務 (自動偵測 Dockerfile)。
2. 加入 PostgreSQL 服務，取得連接字串。
3. 在控制台配置環境變數 (見 `.env.example`)：
   - `DISCORD_TOKEN`、`FINMIND_API_KEY`、`GEMINI_API_KEY`
   - `DATABASE_URL=postgresql+asyncpg://user:password@host:port/database` (注意 `+asyncpg` 前綴)
   - `TZ=Asia/Taipei` (極其重要)
   - `SHIOAJI_API_KEY`、`SHIOAJI_SECRET_KEY` (選填) — 未設定時即時行情自動 fallback yfinance
4. 部署後 Bot 24 小時常駐，排程任務自動生效。

## Discord Bot 建立要點

1. 前往 [Discord Developer Portal](https://discord.com/developers/applications) 建立 Application → Bot，複製 Token。
2. OAuth2 → URL Generator：勾選 `bot` + `applications.commands`，權限至少需要
   `Send Messages`、`Embed Links`、`Mention Everyone`(用於強制標記)。
3. 用產生的 URL 邀請 Bot 進伺服器。

## 穩健性設計 (PRD 第 6 節)

- **429 速率限制**：FinMind 請求內建指數型退避重試 (2s → 4s → 8s...)，絕不對證交所 Raw Scraping。
- **斷線自動重連**：`bot.run(reconnect=True)` + `on_ready` 排程器自我修復檢查。
- **Gemini 空值安全閥**：無新聞時自動注入「純量價籌碼數理解析」指令，防止幻覺。

## 專案結構

```
bot.py                  # 入口：Bot + APScheduler 排程註冊
config.py               # 環境變數統一讀取 (含 fallback)
db/
  models.py             # users_config / tracked_tickers / alert_rules
  session.py            # SQLAlchemy 異步引擎
services/
  indicators.py         # MA / KD 純數值計算 (與資料取得完全分離)
  finmind.py            # FinMind 異步客戶端 (指數退避 + 全市場快照)
  market.py             # 雙源行情 facade (Shioaji 優先 → yfinance 備援)
  shioaji_client.py     # Shioaji 行情客戶端 (登入單例/snapshot/kbars，不下單)
  twse.py               # 證交所全市場快照 (OpenAPI + T86/QFIIS 日報)
  dailycache.py         # 共用當日快取 (15:30 盤後發布線)
  gemini_ai.py          # Gemini 角色 Prompt 引擎 + DSL 翻譯 (structured output)
  context_builder.py    # 模組 C Context Vector 構建
  screener.py           # 模組 E：量化多因子選股初篩引擎
  rank.py               # 模組 F：籌碼排行引擎
  nl_screener.py        # 模組 G：白名單因子 DSL 執行引擎
cogs/
  alerts.py             # 模組 A：觸價/指標監控
  daily_report.py       # 模組 B：盤後日報
  ai_analysis.py        # 模組 C：AI 分析 + 持久化按鈕
  screener.py           # 模組 E：/filter AI 智能選股三強
  rank.py               # 模組 F：/rank_* 籌碼排行
  quote.py              # 模組 F：/quote 即時報價
  recommend.py          # 模組 G：/推薦 自然語言選股
```
