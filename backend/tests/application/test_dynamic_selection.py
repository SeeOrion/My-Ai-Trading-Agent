from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ai_trading_agent.application.dynamic_selection import DynamicSelection
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.market_scan import MarketScanRun, MarketSnapshot
from ai_trading_agent.domain.enums.candidates import CandidateRanking
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.domain.service.market_universe import build_universe, market_date

MARKET = Market.A_SHARE
RANK = CandidateRanking.BALANCED_ENTRY


def sample(size):
    now = datetime.now(UTC)
    run = MarketScanRun(uuid4(), MARKET, "scan", "completed", now, now, size, size)
    rows = tuple(
        MarketSnapshot(
            Instrument(f"{600000 + i}.SH", MARKET),
            "样本",
            now,
            "scan",
            D(10),
            previous_close=D(9),
            high_price=D(11),
            low_price=D(9),
            volume=D(1000),
            turnover=D(21000000 + i),
        )
        for i in range(size)
    )
    return run, rows, now


def test_full_market_rank_excludes_bad_data_and_scopes_before_clipping():
    run, rows, now = sample(5500)
    rows = (
        *rows[:-5],
        replace(rows[-5], name="*ST测试"),
        replace(rows[-4], volume=D(0)),
        replace(rows[-3], turnover=D(100)),
        replace(rows[-2], low_price=D(11)),
        replace(rows[-1], observed_at=now - timedelta(days=1)),
        rows[0],
    )
    pool = build_universe(run, rows, latest_close=market_date(MARKET, now), now=now)
    assert len(pool.eligible) == 5495
    assert len(pool.shortlist(None)) == 300
    assert pool.shortlist(None)[0].instrument.symbol == "605494.SH"
    assert pool.shortlist({"600000.SH"}) == (rows[0],)
    assert not pool.shortlist(set())
    with pytest.raises(ValueError, match="覆盖"):
        build_universe(run, rows[:24], latest_close=market_date(MARKET, now), now=now)


def service(size, *, live=True, available=True):
    run, rows, now = sample(size)
    repo = SimpleNamespace(
        latest_completed=AsyncMock(return_value=run),
        snapshots=AsyncMock(return_value=rows),
    )

    async def prices(items):
        return [
            CandidateObservation(
                i,
                i.symbol,
                D(10),
                D(1),
                D(9000),
                D(11),
                D(9),
                now if available else now - timedelta(hours=2),
                "feed",
            )
            for i in items
        ]

    provider = SimpleNamespace(candidate_quotes=AsyncMock(side_effect=prices))
    selector = DynamicSelection(
        repo,
        lambda m: pytest.fail("must reuse snapshots"),
        lambda m: [provider],
        lambda m, t: market_date(m, now),
        lambda m, t: live,
    )
    return selector, repo, provider


@pytest.mark.asyncio
async def test_shared_market_does_not_leak_account_filters():
    selector, repo, provider = service(400)
    one, _ = await selector.screen(MARKET, RANK, limit=30)
    assert len(one.candidates) == 30
    held = one.candidates[0].observation.instrument.symbol
    two, _ = await selector.screen(MARKET, RANK, excluded={held}, limit=30)
    assert len(two.candidates) == 30
    assert held not in [i.observation.instrument.symbol for i in two.candidates]
    assert provider.candidate_quotes.await_count == 6
    assert repo.snapshots.await_count == 1
    scoped, _ = await selector.screen(MARKET, RANK, scope="custom", allowed={"600000.SH"})
    assert [i.observation.instrument.symbol for i in scoped.candidates] == ["600000.SH"]


@pytest.mark.asyncio
async def test_empty_watchlist_closed_market_and_stale_feeds_cannot_expand_to_fixed_pool():
    selector, repo, provider = service(30, live=False)
    empty, _ = await selector.screen(MARKET, RANK, scope="watchlist", allowed=set())
    assert not empty.candidates
    repo.snapshots.assert_not_awaited()
    closed, _ = await selector.screen(MARKET, RANK)
    assert not closed.candidates and "休市" in closed.coverage
    provider.candidate_quotes.assert_not_awaited()
    selector, _, _ = service(30, available=False)
    stale, _ = await selector.screen(MARKET, RANK)
    assert not stale.candidates and "报价覆盖不足" in stale.coverage
