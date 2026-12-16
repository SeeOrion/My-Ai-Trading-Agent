import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from ai_trading_agent.application.ashare_history import AshareDailyHistory, DailyWindow
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.technical import PriceBar
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.infrastructure.market_data.exchange_calendar import ExchangeTradingCalendar
from ai_trading_agent.infrastructure.repo.adjusted_history import SQLiteAdjustedHistoryCache
from ai_trading_agent.interfaces.facade import research_workspace as workspace

STOCK = Instrument("002475.SZ", Market.A_SHARE)
TODAY = date(2026, 12, 16)
SESSIONS = ExchangeTradingCalendar.sessions_through(Market.A_SHARE, date(2026, 12, 15))[-120:]


def bars(days=SESSIONS[-90:], price=10):
    return tuple(
        PriceBar(STOCK, day, D(price), D(price + 2), D(price - 1), D(price + 1), D(1000))
        for day in days
    )


def feed(name, rows=(), *, error=None):
    return SimpleNamespace(
        name=name, get_daily_bars=AsyncMock(return_value=rows, side_effect=error)
    )


def history(primary, backup, cache=None, *, chart=False):
    return AshareDailyHistory(
        lambda: primary,
        lambda: backup,
        sessions=SESSIONS,
        provisional=TODAY,
        cache=cache,
        timeout=0.1,
        live_chart=chart,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "issue", ["timeout", "stale", "short", "duplicate", "gap", "zero", "empty"]
)
async def test_bad_primary_switches_the_entire_factor_window(issue, monkeypatch, tmp_path):
    async def hang(*args):
        await asyncio.sleep(5)

    original = bars()
    cases = {
        "stale": original[:-1],
        "short": original[-8:],
        "empty": (),
        "duplicate": (*original, original[-1]),
        "gap": (*original[:-2], original[-1]),
        "zero": (*original[:-1], replace(original[-1], volume=D(0))),
    }
    source = feed("hithink_finance", cases.get(issue), error=hang if issue == "timeout" else None)
    alternate = feed("tushare", bars(price=15))
    cache = SQLiteAdjustedHistoryCache(tmp_path)
    provider = history(source, alternate, cache)
    monkeypatch.setattr(workspace, "historical_bars_provider", lambda _: provider)
    monkeypatch.setattr(
        workspace.HithinkFinanceSettings, "from_environment", Mock(side_effect=ValueError)
    )
    result = await workspace.builtin_factor_analysis(
        STOCK,
        financial_snapshot=None,
        news_sentiment=None,
        bars_through=SESSIONS[-1],
    )
    assert result["available_count"] == 6
    assert result["daily_history"] == {"source": "tushare", "count": 90, "through": "2026-12-15"}
    assert {row["source"] for row in result["observations"][:6]} == {"tushare"}
    assert (await cache.get(STOCK)).bars == bars(price=15)
    alternate.get_daily_bars.assert_awaited_once()


@pytest.mark.asyncio
async def test_chart_keeps_provisional_candle_but_never_caches_it(tmp_path):
    current = bars((TODAY,), price=50)
    source = feed("hithink_finance", bars() + current)
    alternate = feed("tushare")
    chart = history(source, alternate, SQLiteAdjustedHistoryCache(tmp_path), chart=True)
    assert (await chart.get_daily_bars(STOCK, 90))[-1] == current[-1]
    fresh_instance = history(source, alternate, SQLiteAdjustedHistoryCache(tmp_path))
    assert await fresh_instance.get_daily_bars(STOCK, 60) == bars()[-60:]
    assert fresh_instance.name == "hithink_finance:cached"
    assert source.get_daily_bars.await_count == 1
    alternate.get_daily_bars.assert_not_called()


@pytest.mark.asyncio
async def test_shared_cache_coalesces_concurrent_accounts_and_retains_longer_window(tmp_path):
    source = feed("hithink_finance", bars(SESSIONS))
    cache = SQLiteAdjustedHistoryCache(tmp_path)
    providers = [history(source, feed("tushare"), cache) for _ in range(4)]
    results = await asyncio.gather(*(p.get_daily_bars(STOCK, 120) for p in providers))
    assert all(result == bars(SESSIONS) for result in results)
    assert source.get_daily_bars.await_count == 1
    await cache.save(STOCK, DailyWindow("tushare", datetime.now(UTC), bars()))
    assert len((await cache.get(STOCK)).bars) == 120


@pytest.mark.asyncio
@pytest.mark.parametrize("expired", [True, False])
async def test_ineligible_cache_never_rescues_failed_live_requests(tmp_path, expired):
    cache = SQLiteAdjustedHistoryCache(tmp_path)
    stamp = datetime.now(UTC) - timedelta(days=8 if expired else 0)
    data = bars() if expired else bars(SESSIONS[-91:-1])
    await cache.save(STOCK, DailyWindow("tushare", stamp, data))
    provider = history(feed("primary", error=TimeoutError()), feed("backup"), cache)
    with pytest.raises(RuntimeError, match="最新已收盘"):
        await provider.get_daily_bars(STOCK, 90)


@pytest.mark.asyncio
async def test_short_fresh_cache_is_only_used_if_longer_refresh_fails(tmp_path):
    cache = SQLiteAdjustedHistoryCache(tmp_path)
    await cache.save(STOCK, DailyWindow("tushare", datetime.now(UTC), bars()))
    source, backup = feed("primary"), feed("backup")
    provider = history(source, backup, cache)
    assert await provider.get_daily_bars(STOCK, 120) == bars()
    assert provider.name == "tushare:cached"
    source.get_daily_bars.assert_awaited_once()
    backup.get_daily_bars.assert_awaited_once()


@pytest.mark.asyncio
async def test_do_not_bridge_an_unconfirmed_gap_when_backup_fails():
    data = bars()
    provider = history(feed("primary", data[:29] + data[30:]), feed("backup"))
    assert await provider.get_daily_bars(STOCK, 90) == data[30:]


@pytest.mark.asyncio
async def test_cache_io_failure_does_not_mask_valid_primary():
    cache = SimpleNamespace(
        get=AsyncMock(side_effect=OSError()), save=AsyncMock(side_effect=OSError())
    )
    alternate = feed("tushare")
    provider = history(feed("hithink_finance", bars()), alternate, cache)
    assert await provider.get_daily_bars(STOCK, 90) == bars()
    alternate.get_daily_bars.assert_not_called()


@pytest.mark.asyncio
async def test_partial_listing_has_no_fabricated_bars_and_no_full_cache(tmp_path):
    cache = SQLiteAdjustedHistoryCache(tmp_path)
    partial = bars()[-14:]
    provider = history(feed("primary", partial), feed("backup", partial), cache)
    assert await provider.get_daily_bars(STOCK, 90) == partial
    assert await cache.get(STOCK) is None


def test_etf_and_foreign_equities_stay_on_their_existing_routes(monkeypatch):
    monkeypatch.setattr(workspace, "load_runtime_environment", lambda: None)
    monkeypatch.setattr(workspace.HithinkFinanceSettings, "from_environment", lambda: None)
    monkeypatch.setattr(workspace.FutuSettings, "from_environment", lambda: None)
    etf = Instrument("510300.SH", Market.A_SHARE, InstrumentType.ETF)
    assert isinstance(
        workspace.historical_bars_provider(etf), workspace.HithinkFundHistoricalBarsProvider
    )
    for instrument in (
        Instrument("00700", Market.HONG_KONG),
        Instrument("AAPL", Market.UNITED_STATES),
    ):
        assert isinstance(
            workspace.historical_bars_provider(instrument), workspace.FutuHistoricalBarsProvider
        )
