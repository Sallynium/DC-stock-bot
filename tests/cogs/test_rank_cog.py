from cogs.rank import _build_embed
from services.rank import RankResult


def test_empty_embed_distinguishes_source_failure_from_no_match():
    # data_date 為空 = 數據源故障，不能被包裝成「今天沒有標的通過」
    failed = _build_embed("join", RankResult("join", "", []))
    assert "數據源暫時無法取得" in failed.description
    assert "沒有任何標的通過" not in failed.description


def test_empty_embed_shows_genuine_no_match_with_data_date():
    no_match = _build_embed("join", RankResult("join", "2026-07-06", []))
    assert "沒有任何標的通過" in no_match.description
    assert "2026-07-06" in no_match.description
    assert "數據源暫時無法取得" not in no_match.description
