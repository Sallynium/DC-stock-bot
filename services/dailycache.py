"""盤後資料的當日快取。

TWSE 盤後數據 (收盤行情/三大法人/外資持股) 約於每個交易日 15:30 全面發布，
因此以 15:30 (Asia/Taipei) 作為隱形換版線：

  - 15:30 前建立的快取項目，一跨過 15:30 立即失效 —— 盤前查詢拿到的其實是
    前一交易日的快照，不能讓它佔住整天，否則收盤後新數據永遠進不來。
  - 15:30 後建立的項目，當日數據已定版，可安心沿用到當日結束。
  - 跨日一律失效。

供 services/rank、services/screener 與 cogs/screener 共用，取代原本四散的
`{key: (date, value)}` 手刻快取。
"""
from __future__ import annotations

from datetime import datetime, time
from typing import Callable, Generic, TypeVar

import config

T = TypeVar("T")

# 證交所盤後數據發布完成的換版線
PUBLICATION_TIME = time(15, 30)


class DailyCache(Generic[T]):
    def __init__(
        self,
        now_fn: Callable[[], datetime] | None = None,
        boundary: time = PUBLICATION_TIME,
    ) -> None:
        # now_fn 供測試注入假時鐘；正式路徑固定用台北時間
        # boundary 預設沿用證交所 15:30 發布線；傳入 time(0,0) 等同
        # 「只在跨日時失效」(適合非盤後發布類的一次性每日產出，如晨間簡報)
        self._store: dict[str, tuple[datetime, T]] = {}
        self._now = now_fn or (lambda: datetime.now(config.TAIPEI_TZ))
        self._boundary = boundary

    def get(self, key: str) -> T | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        created, value = entry
        now = self._now()
        if created.date() != now.date():
            return None
        if created.time() < self._boundary <= now.time():
            # 跨越發布線：盤前建立的快取已是舊交易日數據，強制重抓
            return None
        return value

    def set(self, key: str, value: T) -> None:
        self._store[key] = (self._now(), value)
