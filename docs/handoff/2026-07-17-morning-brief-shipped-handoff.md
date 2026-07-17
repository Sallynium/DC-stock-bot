# 開發交接：模組 I 晨間美股/夜盤簡報 已出貨 + 生產環境事故修復

日期：2026-07-17
用途：帶去其他裝置接續開發時，貼一句「讀 docs/ARCHITECTURE.md 和這份 handoff，接著做」即可上手。

## 一句話狀態

模組 I（晨間美股/夜盤簡報）**10 個 task 全部完成，已合併回 `main` 並
push 到遠端**。部署到 Zeabur 後跑出 2 個新的生產環境 bug（跟模組 I 的
功能邏輯無關，是套件版本/第三方 API 的環境差異問題），**已診斷並修復、
commit、push**。目前沒有已知未解問題；下一步是全新工作，不是接續。

## 這一輪做了什麼

1. 延續 [docs/handoff/2026-07-16-morning-brief-handoff.md](2026-07-16-morning-brief-handoff.md)
   停在 Task 3 的進度，一路做完 Task 4-10（完整清單見該份 handoff 或
   [docs/superpowers/plans/2026-07-16-morning-brief.md](../superpowers/plans/2026-07-16-morning-brief.md)），
   全套測試從 121 個增加到 **142 個**，merge 回 main、push。
2. 使用者實際把 bot 部署上 Zeabur 後，日誌跑出兩個新錯誤，當場診斷修復：
   - `Shioaji.login() got an unexpected keyword argument 'contracts_timeout'`
   - NewsCatcher `submit` 回 403 Forbidden
   兩者根因、修法都已經寫進
   [docs/ARCHITECTURE.md 第 11 節「生產環境踩過的坑」](../ARCHITECTURE.md)，
   這裡不重複，只列摘要：
   - **Shioaji**：`requirements.txt` 的 `shioaji>=1.2` 沒鎖版本，本機與
     Zeabur 解析到不同版本，改鎖死 `shioaji==1.5.6`。
   - **NewsCatcher**：`services/newscatcher.py` 的 User-Agent 用了
     codebase 慣用的誠實 bot UA，被 NewsCatcher 前面的 Cloudflare 擋
     403，改回本機測試時驗證過的瀏覽器樣式 UA。
3. 兩個修復都已用真實 API 重新驗證過（實際送出 Shioaji 登入、NewsCatcher
   任務都成功），全套測試綠燈，commit `0b8e9e4`，已 push 到 `main`。

## 工作目錄與分支

- 已回到 `main`，`feature/morning-brief` 分支已合併，可以刪除（未刪，
  沒有強制要求）。
- `git status` 乾淨，最新 commit：

```
0b8e9e4 fix: pin shioaji version and fix NewsCatcher Cloudflare 403 (User-Agent)  ← 最新
224a37e docs: architecture updates for module I (morning brief)
9eb1145 feat: register morning brief cog and 06:30 cron job
034d7b3 feat: morning brief cog with channel subscription and 06:30 job (module I)
（往前是模組 I 的 Task 1-7，詳見上一份 handoff）
```

## 待辦與提醒

- **Zeabur 環境變數**：`NEWSCATCHER_API_KEY` 需要手動加到 Zeabur 後台
  （不在 git 裡，`.env` 已排除）；`SHIOAJI_API_KEY`/`SHIOAJI_SECRET_KEY`
  應該已經加過（這輪的 Shioaji 登入錯誤是版本問題，不是金鑰問題）。
- 下次 Zeabur 重新部署後，建議實際跑一次 `/晨報` 和 `/quote`，確認
  Shioaji 真的能登入成功（日誌應該出現「Shioaji 登入成功」而非
  `TypeError`），NewsCatcher 任務也真的能送出（日誌不該再出現 403）。
- 新功能構想（美股/夜盤簡報之後）目前沒有更多待辦，需求都已滿足。

## 環境地雷（累積清單，完整版見 ARCHITECTURE.md 第 11 節）

- PowerShell 5.1 沒有 `&&`。
- 一律用 `.venv\Scripts\python.exe`。
- Windows 主控台 cp950：印中文腳本先 `$env:PYTHONIOENCODING='utf-8'`。
- Shioaji/numpy 等原生套件首次 import 偶爾被防毒軟體暫時擋，重跑一次
  通常就正常。
- **第三方套件版本一律鎖確切版本號，不要用 `>=`**（本輪 Shioaji 版本
  漂移事故的教訓）。
- **不同外部 API 對 User-Agent 的容忍度不一樣**，本機驗證過的請求設定
  要原封不動搬進正式程式碼（本輪 NewsCatcher Cloudflare 事故的教訓）。

## 給接手者的一句話起手式

「讀 [docs/ARCHITECTURE.md](../ARCHITECTURE.md)（尤其第 11 節生產環境
踩過的坑）和這份 handoff
（[docs/handoff/2026-07-17-morning-brief-shipped-handoff.md](2026-07-17-morning-brief-shipped-handoff.md)），
模組 I 已全部完成上線，目前沒有待續工作，等新需求。」
