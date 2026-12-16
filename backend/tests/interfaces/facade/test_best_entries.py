from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ai_trading_agent.domain.aggregate.ai_simulation import AiSimulationPortfolio
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation, RankedCandidate
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.interfaces.facade import ai_simulation as facade
from ai_trading_agent.interfaces.facade import news_research


@pytest.fixture(autouse=True)
def mock_news(monkeypatch):
    monkeypatch.setattr(news_research, "instrument_news_research", AsyncMock(return_value={
        "scope": "instrument", "factor_eligible": False, "score": None,
        "summary": "个股相关新闻不足，情绪因子暂缺。",
    }))


def candidate(symbol="600737.SH", *, observed_at=None):
    return RankedCandidate(
        CandidateObservation(
            Instrument(symbol, Market.A_SHARE),
            "测试股票",
            D("10"),
            D("1"),
            D("10000"),
            D("11"),
            D("9"),
            observed_at or datetime.now(UTC),
            "test",
        ),
        D("80"),
        ("样本综合排名靠前",),
    )


def analysis(direction="supportive"):
    return {
        "observations": [
            {"identifier": name, "direction": direction, "interpretation": "测试因子"}
            for name in ("momentum_20d", "relative_volume_20d")
        ]
    }


@pytest.mark.asyncio
async def test_preview_reuses_entry_checks_caps_three_and_never_writes(monkeypatch):
    repo = SimpleNamespace(list_active=AsyncMock(return_value=[]))  # No write methods!
    monkeypatch.setattr(facade, "ai_simulation_repository", lambda app: repo)
    monkeypatch.setattr(facade, "builtin_factor_analysis", AsyncMock(return_value=analysis()))
    monkeypatch.setattr(facade, "_discipline_entry_blockers", AsyncMock(return_value=()))
    monkeypatch.setattr(
        facade,
        "today_candidates",
        AsyncMock(
            return_value=(
                SimpleNamespace(
                    candidates=[candidate(f"60000{i}.SH") for i in range(5)], universe_size=5
                ),
                datetime.now(UTC),
            )
        ),
    )
    result = await facade.best_entry_candidates(object(), Market.A_SHARE)
    assert len(result["candidates"]) == 3
    assert result["candidates"][0]["symbol"] == "600000.SH"
    assert "2/9" in result["candidates"][0]["reasons"][0]
    assert "41.67%" in result["candidates"][0]["reasons"][0]
    assert not result["excluded"]
    assert "未指定单一模拟账户" in result["account_basis"]


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", ["stale", "discipline", "budget", "adverse"])
async def test_shared_gate_reports_actual_rejection(monkeypatch, blocker):
    portfolio = AiSimulationPortfolio(
        uuid4(), "a_share", "CNY", D("100000"), D("0") if blocker == "budget" else D("100000"), 3
    )
    monkeypatch.setattr(
        facade,
        "builtin_factor_analysis",
        AsyncMock(return_value=analysis("adverse" if blocker == "adverse" else "supportive")),
    )
    monkeypatch.setattr(
        facade,
        "_discipline_entry_blockers",
        AsyncMock(return_value=("个人纪律价格未满足",) if blocker == "discipline" else ()),
    )
    item = (
        candidate(observed_at=datetime.now(UTC) - timedelta(hours=2))
        if blocker == "stale"
        else candidate()
    )
    _, decision = await facade._assess_entry_rules(object(), item, portfolio, (), 0)
    assert decision.allocation is None
    assert decision.blockers


@pytest.mark.asyncio
async def test_missing_factors_are_not_automatically_a_rejection(monkeypatch):
    portfolio = AiSimulationPortfolio(uuid4(), "a_share", "CNY", D("100000"), D("100000"), 3)
    monkeypatch.setattr(
        facade, "builtin_factor_analysis", AsyncMock(return_value=analysis("unavailable"))
    )
    monkeypatch.setattr(facade, "_discipline_entry_blockers", AsyncMock(return_value=()))
    simulated, decision = await facade._assess_entry_rules(
        object(), candidate(), portfolio, (), 0
    )
    assert decision.allocation is not None
    # Missing rows count as gaps just like explicit unavailable observations.
    assert len(simulated.unavailable_factor_ids) == 9
    assert decision.budget.multiplier == D("0.25")


def test_strategy_union_is_counted_once_and_news_is_reserved_for_research():
    data = analysis("neutral")
    data["observations"].append({
        "identifier": "news_sentiment", "direction": "adverse", "interpretation": "新闻",
    })
    strategies = (
        SimpleNamespace(name="甲", factor_ids=("momentum_20d", "return_on_equity")),
        SimpleNamespace(name="乙", factor_ids=("momentum_20d", "news_sentiment")),
    )
    result = facade._candidate_from_analysis(candidate(), data, strategies)
    assert result.available_factor_ids == ("momentum_20d",)
    assert result.unavailable_factor_ids == ("return_on_equity",)
    assert result.supportive_factor_count == result.adverse_factor_count == 0


@pytest.mark.parametrize("instrument", [
    Instrument("510300.SH", Market.A_SHARE, InstrumentType.ETF),
    Instrument("00700", Market.HONG_KONG),
    Instrument("AAPL", Market.UNITED_STATES),
])
def test_unsupported_financial_inputs_do_not_lower_coverage(instrument):
    item = candidate()
    item = replace(item, observation=replace(item.observation, instrument=instrument))
    result = facade._candidate_from_analysis(item, analysis(), ())
    assert len(result.available_factor_ids) == 2
    assert len(result.unavailable_factor_ids) == 4
    assert "return_on_equity" not in result.unavailable_factor_ids
