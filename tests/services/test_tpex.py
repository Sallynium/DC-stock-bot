from datetime import date

from services import tpex

_FIELDS = (
    ["代號", "名稱"]
    + ["買進股數", "賣出股數", "買賣超股數"] * 7
    + ["三大法人買賣超股數合計"]
)


def _payload(rows):
    return {
        "stat": "ok",
        "date": "1150709",
        "tables": [{"title": "三大法人買賣明細資訊", "fields": _FIELDS, "data": rows}],
    }


def _row_3081():
    # row[8..10]=外資及陸資合計、row[11..13]=投信 (單位: 股)
    return [
        "3081", "聯亞",
        "0", "0", "0",              # 外資及陸資(不含外資自營商)
        "0", "0", "0",              # 外資自營商
        "2,000", "1,000", "1,000",  # 外資及陸資合計 → foreign_net
        "500", "100", "400",        # 投信 → trust_net
        "0", "0", "0",              # 自營商(自行買賣)
        "0", "0", "0",              # 自營商(避險)
        "0", "0", "0",              # 自營商合計
        "1,400",
    ]


async def test_fetch_inst_parses_foreign_and_trust_net(monkeypatch):
    async def fake_get_json(url, params=None):
        assert params["date"] == "2026/07/09"  # 西元格式，實測 2026-07-12 確認
        assert params["sect"] == "EW"
        return _payload([_row_3081()])

    monkeypatch.setattr(tpex, "_get_json", fake_get_json)

    df = await tpex.fetch_inst(date(2026, 7, 9))

    assert len(df) == 1
    row = df.iloc[0]
    assert row["stock_id"] == "3081"
    assert row["foreign_net"] == 1000.0
    assert row["trust_net"] == 400.0


async def test_fetch_inst_empty_on_non_trading_day(monkeypatch):
    async def fake_get_json(url, params=None):
        return _payload([])  # 非交易日: stat ok 但 data 空 (實測行為)

    monkeypatch.setattr(tpex, "_get_json", fake_get_json)
    df = await tpex.fetch_inst(date(2026, 7, 10))
    assert df.empty


async def test_fetch_inst_empty_when_fields_change(monkeypatch):
    async def fake_get_json(url, params=None):
        payload = _payload([_row_3081()])
        payload["tables"][0]["fields"] = ["代號", "名稱", "怪欄位"]
        return payload

    monkeypatch.setattr(tpex, "_get_json", fake_get_json)
    df = await tpex.fetch_inst(date(2026, 7, 9))
    assert df.empty  # 欄位結構變更寧可空表，也不要用錯位索引產生錯數據
