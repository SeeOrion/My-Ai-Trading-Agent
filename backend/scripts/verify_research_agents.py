"""Integration checks restricted to a disposable named PostgreSQL database.

Run seed after migrating to 20261029_01; run check after upgrading to head.
No external data/model calls and no access to production accounts.
"""

import asyncio
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from unittest.mock import AsyncMock, patch
from uuid import UUID

import httpx
from sqlalchemy import select, func
from sqlalchemy.engine import make_url
from ai_trading_agent.infrastructure.repo.database import (
    create_database_engine,
    create_session_factory,
)
from ai_trading_agent.infrastructure.repo.ai_simulation import SqlAlchemyAiSimulationRepository
from ai_trading_agent.infrastructure.repo.agent import AgentRepository
from ai_trading_agent.infrastructure.repo.models import AiSimulationTradeRecord
from ai_trading_agent.domain.aggregate.ai_simulation import AiSimulationPortfolio
from ai_trading_agent.domain.aggregate.market import Instrument, Quote
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation, RankedCandidate
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.domain.service.ai_simulation import AiSimulationCandidate
from ai_trading_agent.interfaces.api.app import create_app
from ai_trading_agent.interfaces.model.agent import AgentSettings
from ai_trading_agent.interfaces.facade import research_agents as agents


async def main():
    url = os.environ["DATABASE_URL"]
    if make_url(url).database != "trading_agent_research_test_20261110":
        raise RuntimeError("verification is restricted to the dedicated test database")
    engine = create_database_engine(url)
    sessions = create_session_factory(engine)
    repo, audits = SqlAlchemyAiSimulationRepository(sessions), AgentRepository(sessions)
    a, b = UUID(int=1001), UUID(int=1002)
    try:
        if sys.argv[-1] == "seed":
            for identifier in (a, b):
                await repo.save_portfolio(
                    AiSimulationPortfolio(identifier, "a_share", "CNY", D(100000), D(100000), 3)
                )
            print("legacy accounts seeded")
            return
        assert (await audits.config(a)) == (1, {})
        app = create_app()
        app.state.private_sessions = sessions
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            route = f"/api/v1/ai-simulation/accounts/{a}/agent-settings"
            response = await client.get(route)
            assert (
                response.status_code == 200 and not response.json()["settings"]["position_enabled"]
            )
            config = AgentSettings(position_enabled=True)
            response = await client.put(route, json=config.model_dump(mode="json"))
            assert response.status_code == 200 and response.json()["generation"] == 2
            bad = {**config.model_dump(mode="json"), "research_weight": "0.8"}
            assert (await client.put(route, json=bad)).status_code == 422
            assert not AgentSettings.model_validate((await audits.config(b))[1]).position_enabled
        now = datetime.now(UTC)
        instrument = Instrument("600737.SH", Market.A_SHARE)
        candidate = RankedCandidate(
            CandidateObservation(
                instrument, "测试", D(10), D(1), D(10000), D(11), D(9), now, "fixture"
            ),
            D(80),
            ("基础分",),
        )
        report = {
            "score": "90",
            "recommendation": "buy",
            "price_min": "9",
            "price_max": "11",
            "thesis": {"text": "测试买入假设", "evidence_ids": ["0"]},
        }
        payload = {
            "generation": 2,
            "status": "completed",
            "started_at": now.isoformat(),
            "report": report,
            "rule_review": {"combined_score": "84", "action": "approved"},
            "trace": [],
        }
        identifier = await audits.audit(a, instrument.symbol, "buy", payload)
        simulated = AiSimulationCandidate(
            instrument.symbol,
            "测试",
            D(84),
            D(10),
            2,
            0,
            ("a", "b"),
            (),
            (f"研究审计：{identifier}",),
        )
        quote = Quote(instrument, D(10), now, "fixture")
        with (
            patch(
                "ai_trading_agent.interfaces.facade.research_workspace.latest_quote",
                AsyncMock(return_value=quote),
            ),
            patch(
                "ai_trading_agent.interfaces.facade.ai_simulation._discipline_entry_blockers",
                AsyncMock(return_value=()),
            ),
        ):
            portfolio, position, blockers = await agents.execute_buy(
                app, candidate, await repo.get(a), (), simulated
            )
            assert position and not blockers and portfolio.cash_balance < 100000
            assert (await audits.history(a, position.position_id))[0]["report"]["thesis"][
                "text"
            ] == "测试买入假设"
            await repo.save_position(replace(position, status="closed"))
            before = (await repo.get(a)).cash_balance
            new_id = await audits.audit(a, instrument.symbol, "buy", payload)
            with patch.object(
                SqlAlchemyAiSimulationRepository,
                "save_trade",
                AsyncMock(side_effect=RuntimeError("injected failure")),
            ):
                try:
                    await agents.execute_buy(
                        app,
                        candidate,
                        await repo.get(a),
                        (),
                        replace(simulated, rationale=(f"研究审计：{new_id}",)),
                    )
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("expected injected failure")
            assert (
                await repo.get(a)
            ).cash_balance == before and not await repo.list_open_positions(a)
            await audits.save_config(a, AgentSettings().model_dump(mode="json"))
            _, new_position, blockers = await agents.execute_buy(
                app,
                candidate,
                await repo.get(a),
                (),
                replace(simulated, rationale=(f"研究审计：{new_id}",)),
            )
            assert new_position is None and blockers
        position = await repo.save_position(
            replace(position, status="open", opened_at=now - timedelta(days=2))
        )
        mock_research = AsyncMock()
        with patch.object(agents, "run_research", mock_research):
            result = await agents.review_positions(app, repo, await repo.get(a), [position], ())
            assert result[1] == [position]
            mock_research.assert_not_called()
        # Disable after research completed but before the final transactional gate.
        generation = await audits.save_config(
            a, AgentSettings(position_enabled=True).model_dump(mode="json")
        )
        holding_report = {
            "recommendation": "exit",
            "thesis_state": "invalidated",
            "thesis": {"text": "测试假设失效"},
            "risks": [{"severity": "major", "text": "测试证据"}],
        }
        holding_payload = {**payload, "generation": generation, "report": holding_report}
        holding_id = await audits.audit(
            a, instrument.symbol, "position", holding_payload, position.position_id
        )

        async def disable_on_quote(*args):
            await audits.save_config(a, AgentSettings().model_dump(mode="json"))
            return quote

        with (
            patch.object(
                agents,
                "run_research",
                AsyncMock(
                    return_value=(holding_id, holding_payload, AgentSettings(position_enabled=True))
                ),
            ),
            patch(
                "ai_trading_agent.interfaces.facade.research_workspace.latest_quote",
                disable_on_quote,
            ),
            patch(
                "ai_trading_agent.interfaces.facade.disciplines.evaluate_active_disciplines",
                AsyncMock(return_value=[]),
            ),
        ):
            result = await agents.review_positions(app, repo, await repo.get(a), [position], ())
            assert result[1] == [position]
            assert (await audits.history(a))[0]["rule_review"]["action"] == "hold"
        # The same validated advice may sell only with the current enabled generation.
        generation = await audits.save_config(
            a, AgentSettings(position_enabled=True).model_dump(mode="json")
        )
        holding_payload = {**holding_payload, "generation": generation}
        holding_id = await audits.audit(
            a, instrument.symbol, "position", holding_payload, position.position_id
        )
        with (
            patch.object(
                agents,
                "run_research",
                AsyncMock(
                    return_value=(holding_id, holding_payload, AgentSettings(position_enabled=True))
                ),
            ),
            patch(
                "ai_trading_agent.interfaces.facade.research_workspace.latest_quote",
                AsyncMock(return_value=quote),
            ),
            patch(
                "ai_trading_agent.interfaces.facade.disciplines.evaluate_active_disciplines",
                AsyncMock(return_value=[]),
            ),
        ):
            result = await agents.review_positions(app, repo, await repo.get(a), [position], ())
            assert result[1] == []
        async with sessions() as session:
            assert (
                await session.scalar(select(func.count()).select_from(AiSimulationTradeRecord)) == 2
            )
        # A new deterministic account must be visible with its policy from the first read.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            route = "/api/v1/ai-simulation/accounts"
            response = await client.post(route, json={
                "market": "a_share", "initial_capital": "100000", "use_llm": False,
            })
            assert response.status_code == 201
            c = UUID(response.json()["portfolio_id"])
            url = f"{route}/{c}/agent-settings"
            current = (await client.get(url)).json()
            assert current["model_health"] is None
            config = AgentSettings.model_validate(current["settings"])
            assert not config.use_llm
            stale = await client.put(url + "?expected_generation=0", json={"use_llm": True})
            assert stale.status_code == 409 and (await client.get(url)).json() == current

        from ai_trading_agent.domain.service.ai_simulation import evaluate_simulated_entry

        quant = replace(simulated, score=candidate.score, rationale=())
        decision = evaluate_simulated_entry(
            quant, available_cash=D(100000), initial_capital=D(100000),
            open_position_count=0, max_positions=3, max_position_percent=D(25),
            lot_size=100, minimum_score=config.entry_threshold,
        )
        account = await repo.get(c)
        reviewed = await agents.quant_review(
            app, account, quant, decision, config, current["generation"], now
        )
        with (
            patch("ai_trading_agent.interfaces.facade.research_workspace.latest_quote",
                  AsyncMock(return_value=quote)),
            patch("ai_trading_agent.interfaces.facade.ai_simulation._discipline_entry_blockers",
                  AsyncMock(return_value=())),
        ):
            live, opened, blockers = await agents.execute_buy(app, candidate, account, (), reviewed)
        assert opened and not blockers and live.cash_balance < account.cash_balance
        audit = (await audits.history(c))[0]
        assert audit["kind"] == "quant" and audit["report"] is None and audit["tokens"] == 0
        assert audit["rule_review"]["action"] == "buy"
        assert not await audits.history(c, opened.position_id)
        assert (await repo.get(b)).cash_balance == D(100000)
        await check_comparison(app, repo, audits, a)
        print(
            "PASS: legacy migration, isolated settings/API, weighted buy audit/thesis, atomic rollback, stale generation rejection, disabled no calls, disable-before-apply, enabled exit, isolated ledgers, pure quant creation and execution"
        )
    finally:
        await engine.dispose()


async def check_comparison(app, repo, audits, source):
    from uuid import uuid4
    from ai_trading_agent.domain.aggregate.ai_simulation import AiSimulationRun, AiSimulationDecisionReport

    root = "/api/v1/ai-simulation/accounts"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        original = await repo.get(source)
        before = (await audits.config(source))
        response = await client.post(f"{root}/{source}/copy", json={
            "account_name": "  量化对照  ", "use_llm": False,
        })
        assert response.status_code == 201 and response.json()["account_name"] == "量化对照"
        key = UUID(response.json()["portfolio_id"])
        clone = await repo.get(key)
        assert clone.cash_balance == original.initial_capital == clone.initial_capital
        assert clone.strategy_ids == original.strategy_ids and clone.discipline_ids == original.discipline_ids
        assert not await repo.list_open_positions(key)
        generation, cfg = await audits.config(key)
        assert not cfg["use_llm"] and not cfg["position_enabled"]
        assert not cfg.get("_portfolio")
        rename = f"{root}/{key}/name"
        assert (await client.patch(rename, json={"account_name": "x" * 33})).status_code == 422
        assert (await client.patch(rename, json={"account_name": "对照二"})).status_code == 200
        assert await audits.save_config(key, cfg, expected_generation=generation) == generation + 1
        assert await audits.config(source) == before
        listed = (await client.get(root)).json()
        assert any(x["account_name"] == "对照二" and not x["use_llm"] for x in listed)

        url = f"/api/v1/ai-simulation/comparison?first={source}&second={key}"
        async def compare():
            result = await client.get(url)
            assert result.status_code == 200
            return result.json()["lifetime"][1]

        assert (await compare())["entry_percent"] is None
        for index, (status, equity, action) in enumerate([
            ("completed", 110000, "buy"), ("completed", 20000, None),
            ("failed", None, None), ("completed", 99000, "skip"),
        ]):
            point = datetime.now(UTC) + timedelta(seconds=index)
            decisions = () if not action else (AiSimulationDecisionReport(
                "600737.SH", None, D(80), action, 1, 0, (), (), ("测试",),
            ),)
            await repo.save_run(AiSimulationRun(
                uuid4(), key, Market.A_SHARE, "scheduled", status, point, point,
                1, D(equity) if equity else None, decision_reports=decisions,
                notices=("部分持仓行情不可用，组合总计仅覆盖已成功估值的持仓。",) if index == 1 else (),
                error_message="fixture" if status == "failed" else None,
            ))
        result = await compare()
        assert D(str(result["return_percent"])) == -1
        assert D(str(result["max_drawdown_percent"])) == 10
        assert D(str(result["entry_percent"])) == 50
        assert result["valuations"] == 2 and result["missing_valuations"] == 1
        await repo.save_portfolio(replace(clone, status="archived"))
        assert (await client.get(url)).status_code == 404
        print("PASS: clone, name, mode, paired performance, missing marks, archived account")


asyncio.run(main())
