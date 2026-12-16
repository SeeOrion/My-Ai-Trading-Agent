from datetime import date
from decimal import Decimal as D

import pytest

from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.infrastructure.config.providers import TushareSettings
from ai_trading_agent.infrastructure.rpc.historical_bars import (
    HistoricalBarsProviderError,
    TushareHistoricalBarsProvider,
)

STOCK = Instrument("002475.SZ", Market.A_SHARE)
CLOSE = date(2026, 12, 15)


def provider(monkeypatch, *, raw=False, issue=None):
    adapter = TushareHistoricalBarsProvider(
        TushareSettings("fixture"), through=CLOSE, unadjusted=raw
    )
    requests = []

    def fetch(api, params, fields):
        requests.append((api, params))
        days = ["20261215", "20261214"]
        rows = [dict(ts_code=STOCK.symbol, trade_date=d) for d in days]
        if api == "daily":
            for row in rows:
                row.update(open=10, high=12, low=9, close=11, vol="100.35")
            if issue == "stale":
                rows.pop(0)
            if issue == "ticker":
                rows[0]["ts_code"] = "600519.SH"
            return rows
        rows[0]["adj_factor"] = 2
        rows[1]["adj_factor"] = 0 if issue == "zero" else 1
        if issue == "missing":
            rows.pop()
        if issue == "duplicate":
            rows.append(rows[0])
        if issue == "future":
            rows[0]["trade_date"] = "20261216"
        return list(reversed(rows))

    monkeypatch.setattr(adapter, "_query", fetch)
    return adapter, requests


@pytest.mark.asyncio
async def test_front_adjusts_every_price_by_date_and_keeps_volume_in_shares(monkeypatch):
    adapter, requests = provider(monkeypatch)
    first, last = await adapter.get_daily_bars(STOCK, 2)
    assert first.session_date < last.session_date == CLOSE
    assert (first.open_price, first.high_price, first.low_price, first.close_price) == (
        5,
        6,
        D("4.5"),
        D("5.5"),
    )
    assert last.close_price == 11
    assert first.volume == last.volume == 10035
    assert {api for api, _ in requests} == {"daily", "adj_factor"}
    assert all(params["end_date"] == "20261215" for _, params in requests)


@pytest.mark.asyncio
async def test_unadjusted_valuation_does_not_request_adjustment_factors(monkeypatch):
    adapter, requests = provider(monkeypatch, raw=True)
    first, _ = await adapter.get_daily_bars(STOCK, 2)
    assert first.close_price == 11
    assert [api for api, _ in requests] == ["daily"]


@pytest.mark.asyncio
@pytest.mark.parametrize("issue", ["stale", "ticker", "missing", "duplicate", "zero", "future"])
async def test_bad_input_cannot_silently_become_raw_prices(monkeypatch, issue):
    adapter, _ = provider(monkeypatch, issue=issue)
    with pytest.raises(HistoricalBarsProviderError):
        await adapter.get_daily_bars(STOCK, 2)
