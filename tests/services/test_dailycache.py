from datetime import datetime, time

import config
from services.dailycache import DailyCache


def _clock(times: list[datetime]):
    """依序回傳給定時刻的假時鐘 (最後一個時刻之後持續回傳它)。"""
    state = {"i": 0}

    def now() -> datetime:
        i = min(state["i"], len(times) - 1)
        state["i"] += 1
        return times[i]

    return now


def _t(hour: int, minute: int, day: int = 6) -> datetime:
    return datetime(2026, 7, day, hour, minute, tzinfo=config.TAIPEI_TZ)


def test_hit_within_same_morning():
    cache = DailyCache(now_fn=_clock([_t(9, 0), _t(10, 0)]))
    cache.set("k", "v")
    assert cache.get("k") == "v"


def test_pre_publication_entry_expires_after_1530():
    # 盤前 (09:00) 建立的快取是前一交易日數據，15:30 盤後發布線一過必須失效
    cache = DailyCache(now_fn=_clock([_t(9, 0), _t(15, 31)]))
    cache.set("k", "v")
    assert cache.get("k") is None


def test_post_publication_entry_survives_rest_of_day():
    # 15:30 後建立的快取已是當日定版數據，同日之後的查詢應命中
    cache = DailyCache(now_fn=_clock([_t(16, 0), _t(19, 0)]))
    cache.set("k", "v")
    assert cache.get("k") == "v"


def test_entry_expires_next_day():
    cache = DailyCache(now_fn=_clock([_t(16, 0, day=6), _t(9, 0, day=7)]))
    cache.set("k", "v")
    assert cache.get("k") is None


def test_missing_key_returns_none():
    cache = DailyCache(now_fn=_clock([_t(9, 0)]))
    assert cache.get("missing") is None


def test_custom_boundary_only_invalidates_across_midnight():
    # boundary=time(0,0) 時，time(0,0) 是全域最小值，
    # "created.time() < boundary" 恆為 False，等同只剩跨日檢查生效
    cache = DailyCache(now_fn=_clock([_t(6, 30), _t(23, 59)]), boundary=time(0, 0))
    cache.set("k", "v")
    assert cache.get("k") == "v"  # 同日內任何時間都不因跨越 15:30 而失效


def test_custom_boundary_still_expires_next_day():
    cache = DailyCache(
        now_fn=_clock([_t(23, 0, day=6), _t(0, 1, day=7)]), boundary=time(0, 0)
    )
    cache.set("k", "v")
    assert cache.get("k") is None
