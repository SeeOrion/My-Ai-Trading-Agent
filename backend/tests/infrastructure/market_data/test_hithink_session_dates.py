import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.infrastructure.config.providers import HithinkFinanceSettings
from ai_trading_agent.infrastructure.rpc.historical_bars import HithinkAshareHistoricalBarsProvider
from ai_trading_agent.infrastructure.rpc.hithink_client import (
    date_from_milliseconds,
    datetime_from_milliseconds,
)
from ai_trading_agent.interfaces.facade import research_workspace as workspace


def test_hithink_calendar_dates_use_local_midnight_but_quote_instants_remain_utc():
    instant = datetime(2025, 12, 30, 16, tzinfo=UTC)
    ms = int(instant.timestamp() * 1000)
    assert date_from_milliseconds(ms, "period_end_ms") == date(2025, 12, 31)
    assert datetime_from_milliseconds(ms, "timestamp") == instant


@pytest.mark.asyncio
async def test_latest_closed_local_session_keeps_price_factors_if_report_times_out(monkeypatch):
    instrument = Instrument("002475.SZ", Market.A_SHARE)
    last = datetime(2026, 12, 14, 16, tzinfo=UTC)
    bars = [
        {
            "date_ms": int((last - timedelta(days=i)).timestamp() * 1000),
            "open_price": 10,
            "high_price": 11,
            "low_price": 9,
            "close_price": 10,
            "volume": 100,
        }
        for i in range(90)
        if (last + timedelta(days=1 - i)).weekday() < 5
    ]
    settings = HithinkFinanceSettings("fixture")
    provider = HithinkAshareHistoricalBarsProvider(
        settings,
        response_fetcher=lambda *_: json.dumps({"code": 0, "data": {"item": bars}}).encode(),
    )
    monkeypatch.setattr(workspace, "historical_bars_provider", lambda _: provider)
    monkeypatch.setattr(HithinkFinanceSettings, "from_environment", lambda: settings)
    monkeypatch.setattr(
        workspace.HithinkAshareValuationProvider,
        "get_valuation_snapshot",
        AsyncMock(side_effect=TimeoutError),
    )
    monkeypatch.setattr(workspace, "_disclosed_snapshot", AsyncMock(side_effect=TimeoutError))
    result = await workspace.builtin_factor_analysis(
        instrument,
        bars_through=date(2026, 12, 15),
        include_quality=True,
        financial_snapshot=None,
        news_sentiment=None,
    )
    assert result["available_count"] == 6
    assert any("年报" in message for message in result["notices"])
