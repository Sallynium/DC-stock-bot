"""永豐金 Shioaji API 認證測試腳本（模擬模式登入 + 證券下單）。

用途：完成永豐金 API 開通所需的「測試報告」— 模擬環境登入一次 + 下單一次，
     跑完後至永豐金 API 測試報告頁面確認狀態通過。

前置：
  1. pip install "shioaji>=1.2"   （非 bot runtime 依賴，勿加入 requirements.txt）
  2. 在專案根目錄 .env 加入：
       SHIOAJI_API_KEY=你的api_key
       SHIOAJI_SECRET_KEY=你的secret_key
  3. 時間限制：僅週一~週五 08:00-20:00 可測；18:00-20:00 僅限台灣 IP。

執行：python scripts/shioaji_cert_test.py
"""
from __future__ import annotations

import os
import sys
import time

from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("SHIOAJI_API_KEY", "")
SECRET_KEY = os.getenv("SHIOAJI_SECRET_KEY", "")


def main() -> None:
    if not API_KEY or not SECRET_KEY:
        raise SystemExit("❌ 請先在 .env 設定 SHIOAJI_API_KEY 與 SHIOAJI_SECRET_KEY")

    try:
        import shioaji as sj
    except ImportError:
        raise SystemExit('❌ 尚未安裝 shioaji，請先執行：pip install "shioaji>=1.2"')

    print(f"shioaji 版本：{sj.__version__}")

    # ── 步驟一：模擬模式登入 ──────────────────────────────────
    api = sj.Shioaji(simulation=True)  # 認證測試必須用模擬模式
    accounts = api.login(api_key=API_KEY, secret_key=SECRET_KEY)
    print("✅ 登入成功，帳號列表：")
    for acc in accounts:
        print(f"   {acc}")

    if api.stock_account is None:
        raise SystemExit("❌ 沒有可用的證券帳號 (stock_account)，無法進行下單測試")

    # 商品檔載入需要一點時間，稍等避免 contract 尚未就緒
    time.sleep(2)

    # ── 步驟二：證券模擬下單（2890 永豐金，限價低掛避免成交疑慮）──
    contract = api.Contracts.Stocks.TSE.TSE2890
    order = sj.order.StockOrder(
        action=sj.constant.Action.Buy,
        price=28,
        quantity=1,
        price_type=sj.constant.StockPriceType.LMT,
        order_type=sj.constant.OrderType.ROD,
        order_lot=sj.constant.StockOrderLot.Common,
        order_cond=sj.constant.StockOrderCond.Cash,
        account=api.stock_account,
    )
    trade = api.place_order(contract, order)
    print("✅ 模擬下單完成：")
    print(f"   {trade}")

    # 若日後有期貨戶，需另用 api.Contracts.Futures + FutureOrder 再測一次，
    # 且兩次下單測試間隔 > 1 秒（time.sleep(1)）。目前僅測證券戶。

    api.logout()
    print("\n🎉 認證測試流程執行完畢 — 請至永豐金 API 測試報告頁面確認狀態是否通過。")


if __name__ == "__main__":
    main()
