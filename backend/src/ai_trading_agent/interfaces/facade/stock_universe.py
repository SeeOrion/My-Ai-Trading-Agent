"""Bind shared exchange snapshots to explicit account scopes without leaking holdings."""

import asyncio
import logging
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import FastAPI

from ai_trading_agent.application.dynamic_selection import DynamicSelection, PoolUnavailable
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.infrastructure.config.providers import (
    FutuSettings,
    HithinkFinanceSettings,
    MarketScanSettings,
    ProviderConfigurationError,
    TencentQuoteSettings,
    TushareSettings,
)
from ai_trading_agent.infrastructure.market_data.exchange_calendar import ExchangeTradingCalendar
from ai_trading_agent.infrastructure.repo.ai_simulation import SqlAlchemyAiSimulationRepository
from ai_trading_agent.infrastructure.repo.market_scans import SqlAlchemyMarketScanRepository
from ai_trading_agent.infrastructure.rpc.futu_scanner import FutuMarketScanner
from ai_trading_agent.infrastructure.rpc.hithink_market import HithinkFinanceMarketDataProvider
from ai_trading_agent.infrastructure.rpc.tencent_market import TencentQuoteMarketDataProvider
from ai_trading_agent.infrastructure.rpc.tushare_scanner import TushareMarketScanner
from ai_trading_agent.interfaces.facade.persistence import private_session_factory
from ai_trading_agent.interfaces.facade.portfolio import watchlist_repository

_logger = logging.getLogger(__name__)


def scanner(market: Market):
    if market is Market.A_SHARE:
        return TushareMarketScanner(TushareSettings.from_environment())
    return FutuMarketScanner(FutuSettings.from_environment(), MarketScanSettings.from_environment())


def quote_providers(market: Market):
    providers = []
    if market is Market.A_SHARE:
        providers.append(TencentQuoteMarketDataProvider(TencentQuoteSettings.from_environment()))
        try:
            providers.append(
                HithinkFinanceMarketDataProvider(HithinkFinanceSettings.from_environment())
            )
        except ProviderConfigurationError:
            pass
    try:
        providers.append(
            FutuMarketScanner(
                FutuSettings.from_environment(), MarketScanSettings.from_environment()
            )
        )
    except ProviderConfigurationError:
        pass
    return providers


def selection(app: FastAPI) -> DynamicSelection:
    if not hasattr(app.state, "dynamic_selection"):
        calendar = ExchangeTradingCalendar()
        app.state.dynamic_selection = DynamicSelection(
            SqlAlchemyMarketScanRepository(private_session_factory(app)),
            scanner,
            quote_providers,
            calendar.latest_completed_session,
            calendar.is_open,
        )
    return app.state.dynamic_selection


def stock_symbol(raw: str, market: Market) -> str:
    symbol = raw.strip().upper()
    if market is Market.HONG_KONG:
        digits = symbol.removesuffix(".HK")
        if re.fullmatch(r"[0-9]{1,5}", digits):
            return digits.zfill(5)
    elif market is Market.A_SHARE:
        canonical = Instrument(symbol, market).symbol
        if re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", canonical):
            return canonical
    elif market is Market.UNITED_STATES:
        if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
            return symbol
    raise ValueError(f"指定股票代码与账户市场不符：{symbol[:24]}")


async def allowed_symbols(app, market, config):
    if config is None or config.stock_scope == "market":
        return None
    if config.stock_scope == "custom":
        return {stock_symbol(symbol, market) for symbol in config.stock_symbols}
    items = await watchlist_repository(app).list()
    return {
        stock_symbol(item.instrument.symbol, market)
        for item in items
        if item.instrument.market is market
        and item.instrument.instrument_type is InstrumentType.EQUITY
    }


async def warm_stock_universes(app: FastAPI) -> None:
    """Warm active markets before open, after close, or on restart. No trading here."""
    repo = SqlAlchemyAiSimulationRepository(private_session_factory(app))
    markets = {Market(p.market) for p in await repo.list_active() if p.account_type == "equity"}
    now = datetime.now(UTC)
    calendar = ExchangeTradingCalendar()

    async def warm(market):
        try:
            if not calendar.is_trading_day(market, now):
                return
            zone = "America/New_York" if market is Market.UNITED_STATES else "Asia/Shanghai"
            local = now.astimezone(ZoneInfo(zone))
            if not 8 <= local.hour <= 21:
                return
            # Allow the provider to publish the A-share closing tables.
            if market is Market.A_SHARE and local.hour == 15:
                return
            await selection(app).universe(market)
        except PoolUnavailable as exc:
            _logger.warning("Stock universe %s: %s", market.value, exc)
        except Exception as exc:
            _logger.warning("Stock universe %s: %s", market.value, type(exc).__name__)

    await asyncio.gather(*(warm(m) for m in markets))
