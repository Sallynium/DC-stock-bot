"""永豐金 Shioaji 行情客戶端 (只作行情/查詢，絕不下單)。

設計約束 (spec 明定)：
  - 本模組與整個 codebase 嚴禁出現 place_order 或任何下單 API 路徑。
  - simulation=True 預設 (env SHIOAJI_SIMULATION 可覆蓋)；
    模擬模式行情為真實數據，此設定純為金鑰具交易權限的安全帶。
  - shioaji 為同步阻塞庫：所有 API 呼叫以 asyncio.to_thread 包裝。
  - 未設金鑰時所有函式回傳空值，本地開發不需金鑰 (market.py 會走 yfinance)。
  - 呼叫失敗 → 重置單例，下次呼叫自動重新登入；本輪交給呼叫端 fallback。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd

import config

logger = logging.getLogger(__name__)

# 模組級單例：Shioaji 同帳號併發 session 有上限，全 bot 共用一條連線
_api = None
_lock = asyncio.Lock()


@dataclass(frozen=True)
class Snapshot:
    """即時報價快照 (欄位語義對齊 shioaji StockSnapshot)。"""

    ticker: str
    close: float          # 最新成交價
    change_pct: float     # 漲跌幅 (%)
    volume: int           # 當日累計成交量 (張)
    high: float
    low: float
    buy_price: float | None   # 買一價
    sell_price: float | None  # 賣一價
    ts: datetime          # 交易所時間戳 (Asia/Taipei aware)


def _normalize(ticker: str) -> str:
    """去除 yahoo 風格後綴 (.TW/.TWO)，Shioaji 用純代號查 contract。"""
    return ticker.upper().removesuffix(".TWO").removesuffix(".TW")


def _snapshot_from(raw, ticker: str) -> Snapshot:
    """shioaji snapshot 原始物件 → Snapshot (ts 為 ns epoch)。

    實測 (2026-07-16)：Shioaji 回傳的 ts 奈秒數，數字本身就是台灣當地時間的
    年月日時分秒，不是真正的 UTC epoch——若用 `fromtimestamp(..., tz=Taipei)`
    會被當成 UTC 再轉一次時區，多加 8 小時 (Discord 上顯示「今天 晚上」
    而非實際的上午時段)。正確做法：先以 UTC 解出原始數字組成，
    再直接標記時區為 Asia/Taipei，不做二次位移。
    """
    ts_ns = int(getattr(raw, "ts", 0) or 0)
    ts_naive_components = datetime.fromtimestamp(ts_ns / 1_000_000_000, tz=timezone.utc)
    return Snapshot(
        ticker=ticker,
        close=float(getattr(raw, "close", 0.0) or 0.0),
        change_pct=float(getattr(raw, "change_rate", 0.0) or 0.0),
        volume=int(getattr(raw, "total_volume", 0) or 0),
        high=float(getattr(raw, "high", 0.0) or 0.0),
        low=float(getattr(raw, "low", 0.0) or 0.0),
        buy_price=float(raw.buy_price) if getattr(raw, "buy_price", None) else None,
        sell_price=float(raw.sell_price) if getattr(raw, "sell_price", None) else None,
        ts=ts_naive_components.replace(tzinfo=config.TAIPEI_TZ),
    )


def _resample_5m(kb: pd.DataFrame) -> pd.DataFrame:
    """1 分 K (ts ns / Open / High / Low / Close / Volume) → 5 分 K。

    輸出欄位小寫 (open/high/low/close/volume)，與 yfinance 格式對齊，
    讓 cogs/alerts.py 的指標計算無感切換數據源。
    時間標籤取區間右端 (bar 收完的時間)。
    """
    if kb.empty:
        return pd.DataFrame()
    out = kb.copy()
    out["ts"] = pd.to_datetime(out["ts"], unit="ns")
    out = out.set_index("ts").sort_index()
    agg = (
        out.resample("5min", label="right", closed="right")
        .agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
        .dropna(subset=["Close"])
    )
    agg.columns = [str(c).lower() for c in agg.columns]
    return agg


def _login():
    """同步登入 (在 to_thread 中執行)。lazy import：未裝 shioaji 不影響其他模組。"""
    import shioaji as sj

    api = sj.Shioaji(simulation=config.SHIOAJI_SIMULATION)
    api.login(
        api_key=config.SHIOAJI_API_KEY,
        secret_key=config.SHIOAJI_SECRET_KEY,
        contracts_timeout=10_000,  # 等商品檔載入完成，避免查 contract 撲空
    )
    return api


async def _get_api():
    """回傳已登入的 API 單例；未設金鑰或登入失敗回 None。"""
    global _api
    if not config.SHIOAJI_API_KEY or not config.SHIOAJI_SECRET_KEY:
        return None
    if _api is not None:
        return _api
    async with _lock:
        if _api is not None:  # 等鎖期間可能已被其他協程登入
            return _api
        try:
            _api = await asyncio.to_thread(_login)
            mode = "模擬" if config.SHIOAJI_SIMULATION else "正式"
            logger.info("Shioaji 登入成功 (%s模式)", mode)
        except Exception:
            logger.exception("Shioaji 登入失敗，本輪走備援數據源")
            return None
    return _api


def _reset() -> None:
    """呼叫失敗時標記單例失效，下次 _get_api 會重新登入。"""
    global _api
    _api = None


async def snapshots(tickers: list[str]) -> dict[str, Snapshot]:
    """批量即時報價 (一次 API 呼叫)。查無 contract 的代號不在回傳 dict 中。"""
    api = await _get_api()
    if api is None or not tickers:
        return {}

    def _fetch() -> dict[str, Snapshot]:
        norm_to_orig: dict[str, str] = {}
        contracts = []
        for t in tickers:
            norm = _normalize(t)
            contract = api.Contracts.Stocks[norm]
            if contract is None:
                logger.warning("Shioaji 查無 contract: %s", t)
                continue
            norm_to_orig[norm] = t
            contracts.append(contract)
        if not contracts:
            return {}
        result: dict[str, Snapshot] = {}
        for raw in api.snapshots(contracts):
            orig = norm_to_orig.get(str(raw.code))
            if orig:
                result[orig] = _snapshot_from(raw, orig)
        return result

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("Shioaji snapshots 失敗，重置連線")
        _reset()
        return {}


async def fetch_futures_snapshot(code: str = "TXFR1") -> Snapshot | None:
    """期貨即時報價 (預設台指期近月連續合約 TXFR1，模組 I 晨間簡報用)。

    僅供讀取報價，不需要期貨交易帳戶 (futopt_account)；
    實測 (2026-07-16) 純查報價在沒有期貨戶的帳號上依然可用。

    失敗後立即重置並重試一次 (2026-08-06 生產環境事故：晨報 06:30 排程
    是當日第一次呼叫 Shioaji，距離上次登入太久，快取的 session token
    在伺服器端過期 401；`/quote`、盤中掃描等高頻呼叫端失敗了很快會自然
    重試，但晨報一天只跑一次，失敗要等到隔天才會自動復原，故在這裡加一次
    即時重試，其餘呼叫端維持原本「失敗留給下次呼叫重試」的設計)。
    """
    for attempt in range(2):
        api = await _get_api()
        if api is None:
            return None

        def _fetch() -> Snapshot | None:
            contract = api.Contracts.Futures.TXF[code]
            if contract is None:
                logger.warning("Shioaji 查無期貨 contract: %s", code)
                return None
            raws = api.snapshots([contract])
            if not raws:
                return None
            return _snapshot_from(raws[0], code)

        try:
            return await asyncio.to_thread(_fetch)
        except Exception:
            logger.exception("Shioaji 期貨 snapshot 失敗 (%s)，重置連線", code)
            _reset()
            if attempt == 0:
                continue
            return None
    return None


async def kbars_5m(ticker: str) -> pd.DataFrame:
    """當日 1 分 K → 5 分 K (欄位 open/high/low/close/volume)。失敗回空表。"""
    api = await _get_api()
    if api is None:
        return pd.DataFrame()

    def _fetch() -> pd.DataFrame:
        contract = api.Contracts.Stocks[_normalize(ticker)]
        if contract is None:
            return pd.DataFrame()
        today = datetime.now(config.TAIPEI_TZ).date().isoformat()
        kb = api.kbars(contract, start=today, end=today)
        return _resample_5m(pd.DataFrame({**kb}))

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("Shioaji kbars 失敗 (%s)，重置連線", ticker)
        _reset()
        return pd.DataFrame()
