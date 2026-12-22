"""Screen exchange ETFs from an explicit watchlist or a bounded live universe."""

import asyncio
from datetime import UTC, datetime
from time import monotonic

from ai_trading_agent.application.candidates import CandidateScreen, rank_observations, rank_quotes
from ai_trading_agent.domain.enums.candidates import CandidateRanking
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.domain.service.market_universe import POOL_LIMIT, valid_quote
from ai_trading_agent.infrastructure.config.providers import TencentQuoteSettings
from ai_trading_agent.infrastructure.rpc.etf_universe import etf_universe
from ai_trading_agent.infrastructure.rpc.tencent_market import TencentQuoteMarketDataProvider
from ai_trading_agent.interfaces.facade.portfolio import watchlist_repository
from ai_trading_agent.interfaces.facade.research_workspace import latest_quote


async def _liquid_pool(app):
    # Only symbols are shared. Every round requires new dated prices.
    if not hasattr(app.state, "etf_pool_lock"):
        app.state.etf_pool_lock = asyncio.Lock()
    async with app.state.etf_pool_lock:
        cached = getattr(app.state, "etf_pool", None)
        if cached and monotonic() - cached[0] < 600:
            return cached[1]
        result = await etf_universe()
        app.state.etf_pool = (monotonic(), result)
        return result


async def _market_screen(app):
    try:
        source, instruments = await _liquid_pool(app)
    except LookupError as error:
        return CandidateScreen((), 0), [str(error)]
    pool = instruments[:POOL_LIMIT]
    provider = TencentQuoteMarketDataProvider(TencentQuoteSettings.from_environment())
    semaphore = asyncio.Semaphore(3)

    async def batch(items):
        async with semaphore:
            try:
                return await asyncio.wait_for(provider.candidate_quotes(items), timeout=18)
            except Exception:
                return []

    batches = await asyncio.gather(*(batch(pool[i : i + 60]) for i in range(0, len(pool), 60)))
    now = datetime.now(UTC)
    accepted = {
        row.instrument.symbol: row
        for group in batches
        for row in group
        if row.instrument in pool
        and row.instrument.instrument_type is InstrumentType.ETF
        and valid_quote(row, now)
    }
    coverage = (
        f"选基范围 · 动态全市场 · {source}可用 ETF {len(instruments)} 只，"
        f"成交额入围 {len(pool)} 只，腾讯有效报价 {len(accepted)} 只。"
    )
    if not accepted or len(accepted) * 2 < len(pool):
        return CandidateScreen((), len(instruments)), [
            coverage,
            "有效报价覆盖不足一半，暂停本轮选基。",
        ]
    ranked = rank_observations(list(accepted.values()), CandidateRanking.BALANCED_ENTRY)
    return CandidateScreen(tuple(ranked[:10]), len(instruments), coverage), [coverage]


async def etf_candidates(app, *, scope="watchlist"):
    if scope == "market":
        return await _market_screen(app)
    if scope != "watchlist":
        raise ValueError("不支持的 ETF 选基范围")
    items = await watchlist_repository(app).list()
    instruments = {
        item.instrument.symbol: item.instrument
        for item in items
        if item.instrument.market is Market.A_SHARE
        and item.instrument.instrument_type is InstrumentType.ETF
    }
    quotes, notices = [], []
    if not instruments:
        notices.append(
            "没有自选场内 ETF：可在账户设置选择动态全市场，或在自选跟踪添加 A 股市场的场内 ETF。"
        )
    for instrument in list(instruments.values())[:50]:
        try:
            quote = await asyncio.wait_for(latest_quote(instrument), timeout=15)
            if quote.instrument != instrument or quote.last_price <= 0:
                raise ValueError("ETF 行情标的或价格不匹配")
            quotes.append(quote)
        except Exception:
            notices.append(f"{instrument.symbol} ETF 行情暂不可用，本轮跳过，不使用股票替代。")
    if len(instruments) > 50:
        notices.append("本轮最多读取最近添加或更新的 50 只自选 ETF。")
    return rank_quotes(quotes, CandidateRanking.BALANCED_ENTRY), notices
