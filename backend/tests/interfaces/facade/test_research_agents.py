from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from ai_trading_agent.domain.aggregate.ai_simulation import AiSimulationPortfolio
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation, RankedCandidate
from ai_trading_agent.domain.aggregate.market import Instrument, Quote
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.domain.service.ai_simulation import AiSimulationCandidate
from ai_trading_agent.interfaces.model.agent import AgentSettings
from ai_trading_agent.interfaces.facade import (
    research_agents as agents,
    ai_simulation as simulation,
    research_workspace,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,price,discipline",
    [
        ("timeout", "10", ()),
        ("insufficient_evidence", "10", ()),
        ("completed", "11", ()),
        ("completed", "10", ("纪律禁止",)),
        ("completed", "10", ()),
    ],
)
async def test_buy_gate_status_price_and_hard_constraints(monkeypatch, status, price, discipline):
    instrument = Instrument("600737.SH", Market.A_SHARE)
    candidate = RankedCandidate(
        CandidateObservation(
            instrument, "测试", D(10), D(1), D(10000), D(11), D(9), datetime.now(UTC), "test"
        ),
        D(80),
        ("基础评分",),
    )
    portfolio = AiSimulationPortfolio(uuid4(), "a_share", "CNY", D(100000), D(100000), 3)
    simulated = AiSimulationCandidate(
        instrument.symbol, "测试", D(80), D(10), 2, 0, ("a", "b"), ("c", "d"), ()
    )
    payload = {
        "generation": 1,
        "status": status,
        "started_at": datetime.now(UTC).isoformat(),
        "report": {
            "score": "90",
            "recommendation": "buy",
            "risks": [],
            "price_min": "9",
            "price_max": "10.5",
        }
        if status == "completed"
        else None,
    }
    repo = SimpleNamespace(finish=AsyncMock())
    monkeypatch.setattr(agents, "repository", lambda app: repo)
    monkeypatch.setattr(
        agents, "run_research", AsyncMock(return_value=("audit", payload, AgentSettings()))
    )
    monkeypatch.setattr(agents, "settings", AsyncMock(return_value=(1, AgentSettings())))
    monkeypatch.setattr(
        simulation, "_discipline_entry_blockers", AsyncMock(return_value=discipline)
    )
    monkeypatch.setattr(
        research_workspace,
        "latest_quote",
        AsyncMock(return_value=Quote(instrument, D(price), datetime.now(UTC), "test")),
    )
    result, decision = await agents.buy_review(
        object(), candidate, portfolio, (), 0, simulated, SimpleNamespace(blockers=())
    )
    assert (decision.allocation is not None) == (
        status == "completed" and price == "10" and not discipline
    )
    if status == "completed":
        assert result.score == 84
    else:
        assert repo.finish.call_args.args[1]["combined_score"] is None
    if decision.allocation:
        budget = repo.finish.call_args.args[1]["entry_budget"]
        assert D(budget["base"]) == D(17250)
        assert D(budget["target"]) == D(17250) * D("0.625")
        assert decision.allocation.quantity == D(1000)


@pytest.mark.asyncio
@pytest.mark.parametrize("cash,quantity", [(30000, 300), (6000, 0)])
async def test_execution_uses_locked_cash_and_applies_coverage_once(monkeypatch, cash, quantity):
    instrument = Instrument("002475.SZ", Market.A_SHARE)
    now = datetime.now(UTC)
    candidate = RankedCandidate(
        CandidateObservation(
            instrument, "测试", D(10), D(1), D(10000), D(11), D(9), now, "test"
        ),
        D(80), ("基础评分",),
    )
    portfolio = AiSimulationPortfolio(uuid4(), "a_share", "CNY", D(100000), D(100000), 3)
    simulated = AiSimulationCandidate(
        instrument.symbol, "测试", D(84), D(10), 1, 0, ("a",), ("b",), ("研究审计：test",)
    )
    record = SimpleNamespace(payload={
        "generation": 1, "started_at": now.isoformat(), "status": "completed",
        "report": {"recommendation": "buy", "price_min": "9", "price_max": "11"},
        "rule_review": {"action": "approved", "entry_budget": {"base": "16000"}},
    })
    session = SimpleNamespace(get=AsyncMock(return_value=record), scalar=AsyncMock())

    @asynccontextmanager
    async def guard(_):
        yield session, SimpleNamespace(generation=1, settings={})

    repo = SimpleNamespace(
        get=AsyncMock(return_value=replace(portfolio, cash_balance=D(cash))),
        list_open_positions=AsyncMock(return_value=[]),
        save_position=AsyncMock(), save_trade=AsyncMock(), save_portfolio=AsyncMock(side_effect=lambda p: p),
    )
    monkeypatch.setattr(agents, "repository", lambda app: SimpleNamespace(guard=guard))
    monkeypatch.setattr(simulation.SqlAlchemyAiSimulationRepository, "within_transaction", lambda _: repo)
    monkeypatch.setattr(simulation, "_discipline_entry_blockers", AsyncMock(return_value=()))
    monkeypatch.setattr(research_workspace, "latest_quote", AsyncMock(
        return_value=Quote(instrument, D(10), now, "test"),
    ))
    live, position, blockers = await agents.execute_buy(object(), candidate, portfolio, (), simulated)
    review = record.payload["rule_review"]
    # With one supportive and one missing, keep 62.5% of (cash / 3 * 64%).
    assert D(review["entry_budget"]["target"]) == D(cash) / 3 * D("0.40")
    if quantity:
        assert not blockers and review["action"] == "buy"
        assert position.quantity == quantity
        assert live.cash_balance == cash - position.quantity * position.average_cost
        assert any("62.50%" in reason for reason in position.rationale)
        repo.save_trade.assert_awaited_once()
    else:
        assert position is None and review["action"] == "skip"
        assert "预算缺口" in blockers[0]
        repo.save_trade.assert_not_awaited()
        repo.save_position.assert_not_awaited()


@pytest.mark.asyncio
async def test_position_disabled_preserves_baseline_objects_and_no_research(monkeypatch):
    portfolio = SimpleNamespace(portfolio_id=uuid4())
    positions = [object(), object()]
    run = AsyncMock()
    monkeypatch.setattr(agents, "settings", AsyncMock(return_value=(1, AgentSettings())))
    monkeypatch.setattr(agents, "run_research", run)
    result = await agents.review_positions(object(), object(), portfolio, positions, ())
    assert result[0] is portfolio and result[1] is positions and result[2] == ()
    run.assert_not_called()
