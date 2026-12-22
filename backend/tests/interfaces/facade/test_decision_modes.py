"""Account-specific trading paths with no network, scheduler or real orders."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from ai_trading_agent.application.candidates import CandidateScreen
from ai_trading_agent.domain.aggregate.ai_simulation import (
    AiSimulationOverview,
    AiSimulationPortfolio,
)
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation, RankedCandidate
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.domain.service.ai_simulation import AiSimulationCandidate
from ai_trading_agent.domain.service.stock_selection import family_votes
from ai_trading_agent.infrastructure.rpc.etf_universe import liquid_etfs
from ai_trading_agent.infrastructure.rpc.trading_model import ModelCircuit, TradingModel
from ai_trading_agent.interfaces.facade import ai_simulation as sim
from ai_trading_agent.interfaces.facade import etf_simulation as etfs
from ai_trading_agent.interfaces.facade import research_agents as agents
from ai_trading_agent.interfaces.facade.news_research import skip_news_model
from ai_trading_agent.interfaces.model.agent import AgentSettings


def observation(instrument):
    return CandidateObservation(
        instrument, "示例", D(10), D(1), D(10000), D(11), D(9), datetime.now(UTC), "test"
    )


def test_legacy_defaults_and_conflicting_position_switch():
    legacy = AgentSettings.model_validate({"position_enabled": True})
    assert legacy.use_llm and legacy.position_enabled
    assert legacy.etf_scope == "watchlist" and legacy.factor_policy == "votes"
    assert not AgentSettings(use_llm=False, position_enabled=True).position_enabled
    assert family_votes(
        {
            "momentum_20d": "supportive",
            "moving_average_trend": "supportive",
            "rsi_14": "supportive",
            "short_reversal_5d": "adverse",
            "book_to_price": "adverse",
        }
    ) == (1, 1)
    assert family_votes({}) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["manual", "scheduled"])
@pytest.mark.parametrize("etf", [True, False])
async def test_two_concurrent_accounts_never_share_mode_or_research(monkeypatch, trigger, etf):
    app = FastAPI()
    cash = D(100000)
    kind = "etf" if etf else "equity"
    accounts = [
        AiSimulationPortfolio(uuid4(), "a_share", "CNY", cash, cash, 3, account_type=kind)
        for _ in range(2)
    ]
    quant, assisted = (a.portfolio_id for a in accounts)
    registry = {a.portfolio_id: a for a in accounts}
    policy = {
        quant: AgentSettings(use_llm=False, entry_threshold=80, etf_scope="market"),
        assisted: AgentSettings(use_llm=True),
    }
    repo = SimpleNamespace(
        get=AsyncMock(side_effect=registry.get),
        list_open_positions=AsyncMock(side_effect=list_empty),
        save_run=AsyncMock(),
    )
    evidence = SimpleNamespace(
        ensure=AsyncMock(),
        audit=AsyncMock(return_value="audit"),
        finish=AsyncMock(),
        config=AsyncMock(side_effect=lambda key: (1, policy[key].model_dump(mode="json"))),
    )
    monkeypatch.setattr(agents, "repository", lambda _: evidence)
    monkeypatch.setattr(sim, "ai_simulation_repository", lambda _: repo)
    monkeypatch.setattr(sim, "_select_strategies", AsyncMock(return_value=()))
    monkeypatch.setattr(sim, "_discipline_entry_blockers", AsyncMock(return_value=()))
    monkeypatch.setattr(agents, "review_positions", AsyncMock())
    instrument = (
        Instrument("510300.SH", Market.A_SHARE, InstrumentType.ETF)
        if etf
        else Instrument("600737.SH", Market.A_SHARE)
    )
    row = RankedCandidate(observation(instrument), D(80), ("基础",))
    screen = CandidateScreen((row,), 1, "测试")
    prepared = AiSimulationCandidate(
        instrument.symbol, "样本", D(80), D(10), 1, 0, ("momentum_20d",), (), ()
    )
    monkeypatch.setattr(sim, "_entry_inputs", AsyncMock(return_value=prepared))
    monkeypatch.setattr(sim, "_screen_for_account", AsyncMock(return_value=(screen, None)))
    monkeypatch.setattr(sim, "etf_candidates", AsyncMock(return_value=(screen, ())))
    baseline = {}

    async def exits(app, repo, portfolio, positions, strategies):
        await asyncio.sleep(0)
        baseline[portfolio.portfolio_id] = skip_news_model.get()
        return portfolio, positions, ()

    async def snapshot(app, market, *, portfolio_id):
        return AiSimulationOverview(
            registry[portfolio_id], datetime.now(UTC), (), D(0), D(0), cash, D(0), None, None
        )

    monkeypatch.setattr(sim, "_apply_position_exits", exits)
    monkeypatch.setattr(sim, "ai_simulation_overview", snapshot)
    monkeypatch.setattr(
        agents,
        "run_research",
        AsyncMock(
            return_value=(
                "model-audit",
                {"status": "failed", "model_error": "billing", "generation": 1},
                policy[assisted],
            )
        ),
    )
    execution = AsyncMock(
        return_value=(
            registry[quant],
            SimpleNamespace(instrument=instrument, rationale=("成交",)),
            (),
        )
    )
    monkeypatch.setattr(agents, "execute_buy", execution)
    results = await asyncio.gather(
        *(
            sim.run_ai_simulation(
                app,
                sim.AiSimulationRunRequest(
                    Market.A_SHARE, cash, trigger=trigger, portfolio_id=key, account_type=kind
                ),
            )
            for key in registry
        )
    )
    assert baseline == {quant: True, assisted: False}
    assert not skip_news_model.get()
    agents.review_positions.assert_not_called()
    assert all(not call.kwargs["include_news"] for call in sim._entry_inputs.await_args_list)
    if etf:
        assert {c.kwargs["scope"] for c in sim.etf_candidates.await_args_list} == {
            "market",
            "watchlist",
        }
    agents.run_research.assert_awaited_once()
    assert agents.run_research.await_args.args[1].portfolio_id == assisted
    execution.assert_awaited_once()
    assert execution.await_args.args[2].portfolio_id == quant
    evidence.audit.assert_awaited_once()
    owner, _, audit_kind, payload = evidence.audit.await_args.args
    assert (owner, audit_kind, payload["tokens"], payload["report"]) == (quant, "quant", 0, None)
    assert payload["rule_review"]["research_score"] is None
    assert D(payload["rule_review"]["combined_score"]) == 80
    first, second = [result.decision_reports[0] for result in results]
    assert (first.decision, first.stage, first.mode) == ("buy", "buy", "quant")
    assert (second.decision, second.stage, second.mode) == ("skip", "research", "llm")
    assert "402" in second.blockers[0] and "未建议买入" not in str(second.blockers)
    assert repo.save_run.await_count == 2
    _, rejected = await sim._assess_entry_rules(
        app,
        row,
        registry[quant],
        (),
        0,
        prepared=prepared,
        agent_entry=True,
        config=AgentSettings(use_llm=False, entry_threshold=81),
    )
    assert not rejected.allocation and "81" in rejected.blockers[0]


async def list_empty(_):
    return []


@pytest.mark.asyncio
async def test_transport_pauses_and_probes_only_on_demand():
    now = [1]
    breaker = ModelCircuit(lambda: now[0])
    request = httpx.Request("POST", "https://example.invalid")
    failed = httpx.HTTPStatusError("sensitive", request=request, response=httpx.Response(402))
    client = SimpleNamespace(step=AsyncMock(side_effect=[failed, {"action": "finish"}]))
    transport = TradingModel(breaker, lambda: client)
    with pytest.raises(httpx.HTTPStatusError):
        await transport.step({}, [], token_budget=1000)
    assert breaker.snapshot()["state"] == "paused" and breaker.snapshot()["reason"] == "billing"
    assert "sensitive" not in str(breaker.snapshot())
    with pytest.raises(RuntimeError):
        await transport.step({}, [], token_budget=1000)
    client.step.assert_awaited_once()
    now[0] += 600
    assert breaker.snapshot()["state"] == "recovering"
    await transport.step({}, [], token_budget=1000)
    assert breaker.snapshot()["state"] == "healthy"
    assert client.step.await_count == 2


def test_transient_errors_do_not_pause_on_first_failure_and_allow_one_probe():
    now = [1]
    breaker = ModelCircuit(lambda: now[0])
    first = breaker.acquire()
    for state in ("degraded", "degraded", "paused"):
        breaker.finish(breaker.acquire(), "rate_limit")
        assert breaker.snapshot()["state"] == state
    breaker.finish(first)
    assert breaker.acquire() is None
    now[0] += 601
    probe = breaker.acquire()
    assert probe is not None and breaker.acquire() is None
    breaker.finish(probe)
    assert breaker.snapshot()["state"] == "healthy"


@pytest.mark.asyncio
async def test_etf_scope_normalizes_and_rejects_stale_quotes(monkeypatch):
    rows = [
        {"名称": name, "代码": symbol, "成交额": amount}
        for name, symbol, amount in [
            ("测试ETF", "sh510300", 90),
            ("示例ETF", "159995.SZ", 110),
            ("测试ETF", "510300", 90),
            ("无成交ETF", "sh510050", 0),
            ("股票", "sh600519", 120),
            ("示例ETF联接", "sh510100", 150),
            ("错误ETF", "sz510301", 150),
            ("异常ETF", "sh510200", "NaN"),
        ]
    ]
    items = liquid_etfs(rows)
    assert [x.symbol for x in items] == ["159995.SZ", "510300.SH"]
    assert all(x.instrument_type is InstrumentType.ETF for x in items)
    monkeypatch.setattr(etfs, "etf_universe", AsyncMock(return_value=("测试", items)))
    quotes = [observation(x) for x in items]
    old = [replace(q, observed_at=q.observed_at - timedelta(days=1)) for q in quotes]
    provider = SimpleNamespace(candidate_quotes=AsyncMock(side_effect=[old, quotes]))
    monkeypatch.setattr(etfs, "TencentQuoteMarketDataProvider", Mock(return_value=provider))
    app = FastAPI()
    screen, notices = await etfs.etf_candidates(app, scope="market")
    assert not screen.candidates and "覆盖不足" in str(notices)
    screen, _ = await etfs.etf_candidates(app, scope="market")
    assert len(screen.candidates) == 2
    etfs.etf_universe.assert_awaited_once()
    assert provider.candidate_quotes.await_count == 2


def test_http_create_save_and_refresh_are_account_scoped(monkeypatch):
    from importlib import import_module

    from fastapi.testclient import TestClient

    api = import_module("ai_trading_agent.interfaces.api.app")
    accounts, settings = {}, {}

    async def save_portfolio(portfolio, *, initial_settings):
        accounts[portfolio.portfolio_id] = portfolio
        settings[portfolio.portfolio_id] = (1, initial_settings)
        return portfolio

    async def save_config(key, fields, *, expected_generation):
        version, _ = settings[key]
        if version != expected_generation:
            return None
        settings[key] = version + 1, fields
        return version + 1

    repo = SimpleNamespace(
        get=AsyncMock(side_effect=accounts.get),
        save_portfolio=save_portfolio,
        save_config=save_config,
        config=AsyncMock(side_effect=settings.get),
    )
    monkeypatch.setattr(api, "ai_simulation_repository", lambda _: repo)
    monkeypatch.setattr(sim, "ai_simulation_repository", lambda _: repo)
    monkeypatch.setattr(agents, "repository", lambda _: repo)
    client = TestClient(api.create_app())
    root = "/api/v1/ai-simulation/accounts"
    basic = dict(market="a_share", initial_capital="10000")

    def create(**options):
        response = client.post(root, json={**basic, **options})
        assert response.status_code == 201
        return f"{root}/{response.json()['portfolio_id']}/agent-settings"

    fund = create(use_llm=False, account_type="etf", etf_scope="market")
    other = create()
    state = client.get(fund).json()
    assert not state["settings"]["use_llm"] and state["model_health"] is None
    assert state["settings"]["etf_scope"] == "market"
    assert client.get(other).json()["model_health"]["state"] == "unknown"
    saved = client.put(
        other + "?expected_generation=1",
        json={
            "use_llm": False,
            "position_enabled": True,
            "factor_policy": "groups",
        },
    ).json()
    assert not saved["settings"]["position_enabled"]
    assert saved["generation"] == 2
    assert client.put(other + "?expected_generation=1", json={"use_llm": True}).status_code == 409
    legacy = client.put(other, json={"position_enabled": True}).json()["settings"]
    assert not legacy["use_llm"] and not legacy["position_enabled"]
    assert legacy["factor_policy"] == "groups"
    assert client.get(fund).json() == state
    assert client.post(root, json={**basic, "etf_scope": "wrong"}).status_code == 422
    assert client.put(other, json={"factor_policy": "wrong"}).status_code == 422
