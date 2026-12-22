"""Composition layer for the auditable AI paper-trading simulator."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import FastAPI

from ai_trading_agent.application.candidates import CandidateScreen
from ai_trading_agent.application.strategies import ListStrategiesHandler
from ai_trading_agent.domain.ability.trading_calendar import TradingCalendarPort
from ai_trading_agent.domain.aggregate.ai_simulation import (
    AiSimulationDecisionReport,
    AiSimulationOverview,
    AiSimulationPortfolio,
    AiSimulationPosition,
    AiSimulationPositionValuation,
    AiSimulationRun,
    AiSimulationTrade,
)
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation, RankedCandidate
from ai_trading_agent.domain.aggregate.market import Quote
from ai_trading_agent.domain.aggregate.strategy import StrategyProfile
from ai_trading_agent.domain.aggregate.technical import calculate_indicators
from ai_trading_agent.domain.aggregate.watchlist import PaperPosition
from ai_trading_agent.domain.enums.candidates import CandidateRanking
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.domain.enums.research import DisciplineDecisionStatus
from ai_trading_agent.domain.service.ai_simulation import (
    AiSimulationCandidate,
    AiSimulationEntryDecision,
    evaluate_simulated_entry,
    reconfigure_simulation_portfolio,
)
from ai_trading_agent.domain.service.discipline_entry import disciplined_entry_blockers
from ai_trading_agent.domain.service.factor_analysis import analyze_builtin_factors
from ai_trading_agent.domain.service.market_universe import SHORTLIST_LIMIT
from ai_trading_agent.domain.service.simulated_execution import (
    estimate_simulated_execution,
    minimum_trade_unit,
)
from ai_trading_agent.domain.service.simulation_exit import (
    EXIT_POLICY_VERSION,
    SimulationExitDecision,
    SimulationExitEvidence,
    evaluate_simulation_exit,
    review_exit_plan,
)
from ai_trading_agent.domain.service.simulation_failure import simulation_failure_message
from ai_trading_agent.domain.service.stock_selection import (
    comparable_screen,
    entry_factor_ids,
    family_votes,
    rank_stocks,
)
from ai_trading_agent.infrastructure.market_data.exchange_calendar import ExchangeTradingCalendar
from ai_trading_agent.infrastructure.repo.agent import PROFILE
from ai_trading_agent.infrastructure.repo.ai_simulation import SqlAlchemyAiSimulationRepository
from ai_trading_agent.interfaces.facade.disciplines import (
    evaluate_active_disciplines,
    get_discipline,
)
from ai_trading_agent.interfaces.facade.etf_simulation import etf_candidates
from ai_trading_agent.interfaces.facade.instruments import resolve_instrument_identity
from ai_trading_agent.interfaces.facade.persistence import private_session_factory
from ai_trading_agent.interfaces.facade.portfolio import (
    closing_price_repository,
    paper_portfolio_overview,
)
from ai_trading_agent.interfaces.facade.research_workspace import (
    builtin_factor_analysis,
    historical_bars_provider,
    latest_quote,
    research,
    strategy_repository,
    today_candidates,
)
from ai_trading_agent.interfaces.model.agent import AgentSettings
from ai_trading_agent.interfaces.model.http import ResearchRequest


@dataclass(frozen=True, slots=True)
class AiSimulationRunRequest:
    market: Market
    initial_capital: Decimal
    max_positions: int = 3
    strategy_ids: tuple[UUID, ...] = ()
    trigger: str = "manual"
    portfolio_id: UUID | None = None
    discipline_ids: tuple[UUID, ...] | None = None
    account_type: str = "equity"


def ai_simulation_repository(app: FastAPI) -> SqlAlchemyAiSimulationRepository:
    return SqlAlchemyAiSimulationRepository(private_session_factory(app))


async def resolve_simulation_account(repository, market, portfolio_id=None):
    if portfolio_id is not None:
        account = await repository.get(portfolio_id)
        if account is None or account.status != "active" or account.market != market.value:
            raise ValueError("模拟账户不存在、未启用或市场不匹配")
        return account
    accounts = [a for a in await repository.list_active() if a.market == market.value]
    if len(accounts) > 1:
        raise ValueError("该市场存在多个模拟账户，请先选择账户")
    return accounts[0] if accounts else None


def account_summary(
    account: AiSimulationPortfolio, settings: dict, name: str | None = None
) -> dict:
    return {
        "portfolio_id": str(account.portfolio_id), "market": account.market,
        "account_type": account.account_type, "initial_capital": str(account.initial_capital),
        "currency": account.currency, "use_llm": settings.get("use_llm", True),
        "account_name": name if name is not None else settings.get(PROFILE, {}).get("name", ""),
    }


async def copy_simulation_account(app: FastAPI, source_id: UUID, name: str, use_llm: bool):
    """Copy configuration only. The new ledger starts in cash with a fresh ID."""
    from ai_trading_agent.interfaces.facade.research_agents import settings

    lock = _account_lock(app, source_id)
    if lock.locked():
        raise ValueError("源账户正在复核或更新，请稍后复制")
    async with lock:
        source = await ai_simulation_repository(app).get(source_id)
        if source is None or source.status != "active":
            raise LookupError("源账户不存在或已归档")
        _, policy = await settings(app, source_id)
        initial = AgentSettings.model_validate({
            **policy.model_dump(), "use_llm": use_llm, "position_enabled": False,
        })
        account = await create_simulation_account(
            app,
            AiSimulationRunRequest(
                market=Market(source.market), initial_capital=source.initial_capital,
                account_type=source.account_type, max_positions=source.max_positions,
                strategy_ids=source.strategy_ids, discipline_ids=source.discipline_ids,
            ),
            initial_settings=initial, account_name=name,
        )
        return account_summary(account, {"use_llm": use_llm}, name)


async def create_simulation_account(
    app: FastAPI, request: AiSimulationRunRequest, *,
    initial_settings: AgentSettings | None = None, account_name: str = "",
):
    await _validate_account_disciplines(app, request.market, request.discipline_ids or ())
    strategies = await _select_strategies(app, request.market, request.strategy_ids)
    _ensure_requested_strategies(request.strategy_ids, strategies)
    if request.market is Market.FUND:
        raise ValueError("AI 模拟账户仅支持股票市场")
    account = AiSimulationPortfolio(uuid4(), request.market.value,
        _currency_for_market(request.market), request.initial_capital, request.initial_capital,
        request.max_positions, request.strategy_ids, discipline_ids=request.discipline_ids or (), account_type=request.account_type)
    if initial_settings is None:
        return await ai_simulation_repository(app).save_portfolio(account)
    return await ai_simulation_repository(app).save_portfolio(
        account, initial_settings={**initial_settings.model_dump(mode="json"),
                                   PROFILE: {"name": account_name, "opening_known": True}}
    )


async def run_ai_simulation(app: FastAPI, request: AiSimulationRunRequest) -> AiSimulationOverview:
    from ai_trading_agent.infrastructure.repo.llm_usage import SqlAlchemyLLMUsageRepository
    from ai_trading_agent.infrastructure.rpc.llm_usage import usage_sink

    async def persist_usage(event):
        await SqlAlchemyLLMUsageRepository(private_session_factory(app)).record(event)

    token = usage_sink.set(persist_usage)
    try:
        return await _with_account_lock(app, request, _run_ai_simulation)
    finally:
        usage_sink.reset(token)


def _account_lock(app, key):
    locks = getattr(app.state, "simulation_account_locks", None)
    if locks is None:
        locks = app.state.simulation_account_locks = {}
    return locks.setdefault(str(key), asyncio.Lock())


async def delete_simulation_account(app: FastAPI, portfolio_id: UUID):
    """Archive only this account; retain its ledger and stop future reviews."""
    lock = _account_lock(app, portfolio_id)
    if lock.locked():
        raise ValueError("该账户正在复核或更新，请等待完成后再删除")
    async with lock:
        repository = ai_simulation_repository(app)
        account = await repository.get(portfolio_id)
        if account is None:
            raise LookupError("模拟账户不存在")
        if account.status != "active":
            return
        await repository.save_portfolio(replace(account, status="archived"))


async def _with_account_lock(app, request, operation):
    account = await resolve_simulation_account(ai_simulation_repository(app), request.market,
                                                request.portfolio_id)
    if account is not None:
        request = replace(request, portfolio_id=account.portfolio_id)
    selected = request.discipline_ids
    if selected is None:
        selected = account.discipline_ids if account is not None else ()
    await _validate_account_disciplines(app, request.market, selected)
    request = replace(request, discipline_ids=selected)
    lock = _account_lock(app, request.portfolio_id or request.market)
    if lock.locked():
        raise ValueError("该账户正在复核或更新，请等待完成后再操作")
    async with lock:
        if request.portfolio_id is not None:
            await resolve_simulation_account(
                ai_simulation_repository(app), request.market, request.portfolio_id
            )
        return await operation(app, request)


async def _validate_account_disciplines(app, market, discipline_ids):
    if len(set(discipline_ids)) != len(discipline_ids):
        raise ValueError("不能重复选择纪律")
    for identifier in discipline_ids:
        rule = await get_discipline(app, identifier)
        if rule is None or rule.status.value != "active" or rule.instrument.market != market:
            raise ValueError("所选纪律不存在、未启用或不属于账户市场，请在账户设置中重新选择")


async def _run_ai_simulation(app: FastAPI, request: AiSimulationRunRequest) -> AiSimulationOverview:
    """Run one bounded, deterministic AI paper-trading review for one market."""
    started_at = datetime.now(UTC)
    repository = ai_simulation_repository(app)
    strategies = await _select_strategies(app, request.market, request.strategy_ids)
    _ensure_requested_strategies(request.strategy_ids, strategies)
    portfolio = await resolve_simulation_account(repository, request.market, request.portfolio_id)
    if portfolio is None:
        portfolio = AiSimulationPortfolio(
            portfolio_id=uuid4(),
            market=request.market.value,
            currency=_currency_for_market(request.market),
            initial_capital=request.initial_capital,
            cash_balance=request.initial_capital,
            max_positions=request.max_positions,
            strategy_ids=tuple(item.strategy_id for item in strategies),
            discipline_ids=request.discipline_ids or (),
            account_type=request.account_type,
        )
        portfolio = await repository.save_portfolio(portfolio)
        positions: list[AiSimulationPosition] = []
    else:
        positions = await repository.list_open_positions(portfolio.portfolio_id)
        portfolio = await _save_reconfigured_portfolio(
            repository, portfolio, positions, request, strategies
        )
    from ai_trading_agent.interfaces.facade import research_agents
    from ai_trading_agent.interfaces.facade.news_research import skip_news_model

    account_id = portfolio.portfolio_id
    try:
        await research_agents.repository(app).ensure(account_id)
        generation, config = await research_agents.settings(app, account_id)
    except Exception:
        generation, config = None, AgentSettings(use_llm=False)
    held_at_start = {item.instrument.symbol for item in positions}
    # Base protections run even if account policy cannot be loaded.
    token = skip_news_model.set(not config.use_llm or
                                research_agents.circuit(app).snapshot()["state"] == "paused")
    try:
        portfolio, positions, discipline_notices = await _apply_position_exits(
            app, repository, portfolio, positions, strategies
        )
    finally:
        skip_news_model.reset(token)
    if config.use_llm and config.position_enabled:
        portfolio, positions, agent_notices = await research_agents.review_positions(
            app, repository, portfolio, positions, strategies
        )
        discipline_notices = (*discipline_notices, *agent_notices)
    existing_symbols = held_at_start | {item.instrument.symbol for item in positions}
    notices: list[str] = [
        "模拟账户只记录模拟成交，不会发送真实订单。",
        (
            "模拟成交按最新参考价叠加 5bp 不利滑点和 5bp 成本估算记账；"
            "实际市场成交、税费与券商规则可能不同。"
        ),
        *discipline_notices,
    ]
    if not strategies:
        notices.append("未选择匹配的启用策略：使用内置因子与 25% 单标的风险预算。")
    else:
        notices.append(
            "本轮联合采用策略「"
            f"{'」、「'.join(item.name for item in strategies)}」，"
            "仅参考所选策略的因子，并按其中最严格的仓位上限分配。"
        )
    notices.append(
        "个人纪律为可选硬性约束：未配置适用纪律时按因子、策略和风险预算判断；"
        "配置并启用后，必须满足纪律买入条件才允许模拟建仓。"
    )

    decision_reports: list[AiSimulationDecisionReport] = []

    rows = []
    if generation is not None:
        notices.append("决策模式 · " + ("LLM 辅助" if config.use_llm else "纯量化")
                       + (" · 分组表决" if config.factor_policy == "groups" else " · 逐项表决"))
    if generation is None:
        notices.append("账户决策配置读取失败，仅执行基础卖出保护，本轮禁止新建仓。")
    elif len(positions) >= portfolio.max_positions:
        notices.append(f"持仓数已达到上限 {portfolio.max_positions}，本轮仅复核持仓。")
    elif portfolio.cash_balance <= 0:
        notices.append("可用现金不足，本轮仅复核持仓。")
    elif portfolio.account_type == "etf":
        screen, etf_notices = await etf_candidates(app, scope=config.etf_scope)
        notices.extend(etf_notices)
        rows = [_EntryRow(c) for c in screen.candidates
                if c.observation.instrument.instrument_type is InstrumentType.ETF]
    else:
        screen, _ = await _screen_for_account(
            app, portfolio, config, strategies, existing_symbols, len(positions),
            refresh=request.trigger == "manual",
        )
        notices.append(screen.coverage)
        rows = await _stock_pool(screen, portfolio, strategies, existing_symbols, config)

    researched = 0
    mode = "llm" if config.use_llm else "quant"
    for row in rows:
        candidate = row.candidate
        symbol = candidate.observation.instrument.symbol
        if row.blocked or symbol in existing_symbols:
            decision_reports.append(AiSimulationDecisionReport(
                symbol=symbol, display_name=candidate.observation.name, score=candidate.score,
                decision="already_held" if symbol in existing_symbols else "skip",
                supportive_factor_count=0, adverse_factor_count=0,
                available_factor_ids=(), unavailable_factor_ids=(),
                stage="excluded", mode=mode,
                blockers=(row.blocked or "该标的已持有或本轮刚卖出，不重复建仓。",),
            ))
            continue
        try:
            simulated_candidate, decision = await _assess_entry_rules(
                app, candidate, portfolio, strategies, len(positions),
                agent_entry=True, prepared=row.simulated, config=config,
            )
        except Exception:
            decision_reports.append(AiSimulationDecisionReport(
                symbol=symbol, display_name=candidate.observation.name, score=candidate.score,
                decision="skip", supportive_factor_count=0, adverse_factor_count=0,
                available_factor_ids=(), unavailable_factor_ids=(), stage="excluded", mode=mode,
                blockers=("因子或纪律检查不可用，暂缓建仓。",),
            ))
            continue
        stage = "rules"
        if decision.allocation is not None:
            try:
                current_generation, _ = await research_agents.settings(app, account_id)
            except Exception:
                current_generation = None
            if current_generation is None:
                decision = AiSimulationEntryDecision(None, ("无法核实账户决策设置，暂停建仓。",))
            elif current_generation != generation:
                decision = AiSimulationEntryDecision(None, ("账户配置已变更，等待下一轮。",))
            elif not config.use_llm:
                stage = "quant"
                try:
                    simulated_candidate = await research_agents.quant_review(
                        app, portfolio, simulated_candidate, decision, config, generation,
                        candidate.observation.observed_at,
                    )
                except Exception:
                    decision = AiSimulationEntryDecision(None, ("纯量化审核记录不可用，暂缓建仓。",))
            elif config.policy().combined_score(candidate.score, Decimal(100)) < config.entry_threshold:
                decision = AiSimulationEntryDecision(None, ("即使研究满分也无法达到综合门槛。",))
            elif researched >= config.stock_research_limit:
                stage = "limit"
                decision = AiSimulationEntryDecision(None, (
                    f"已用完本轮 {config.stock_research_limit} 只标的的研究额度，留待下轮。",
                ))
            else:
                stage = "research"
                researched += 1
                try:
                    simulated_candidate, decision = await research_agents.buy_review(
                        app, candidate, portfolio, strategies, len(positions), simulated_candidate,
                        decision, expected_generation=generation,
                    )
                except Exception:
                    decision = AiSimulationEntryDecision(None, ("买入研究或审计不可用，暂缓新建仓。",))
        decision_reports.append(replace(
            _decision_report(simulated_candidate, decision), stage=stage, mode=mode
        ))
        if decision.allocation is None:
            continue
        portfolio, position, final_blockers = await research_agents.execute_buy(
            app, candidate, portfolio, strategies, simulated_candidate
        )
        if position is None:
            decision_reports[-1] = replace(
                _decision_report(simulated_candidate, AiSimulationEntryDecision(None, final_blockers)),
                stage="execution", mode=mode,
            )
            continue
        # Only the locked execution knows the final available cash and lot count.
        decision_reports[-1] = replace(decision_reports[-1], stage="buy", research_notes=position.rationale)
        positions.append(position)
        existing_symbols.add(position.instrument.symbol)
        if len(positions) >= portfolio.max_positions:
            break

    if config.use_llm:
        notices.append(
            f"本轮使用买入研究额度 {researched}/{config.stock_research_limit} 只。"
        )

    unavailable_factor_ids = tuple(
        dict.fromkeys(
            factor_id for report in decision_reports for factor_id in report.unavailable_factor_ids
        )
    )
    if unavailable_factor_ids:
        notices.append(
            "本轮存在数据缺口："
            f"{'、'.join(unavailable_factor_ids)}。缺失项不算逆风，按各标的因子完整度降低建仓预算。"
        )

    overview = await ai_simulation_overview(app, request.market, portfolio_id=portfolio.portfolio_id)
    result = AiSimulationOverview(
        portfolio=overview.portfolio,
        observed_at=overview.observed_at,
        positions=overview.positions,
        invested_cost=overview.invested_cost,
        market_value=overview.market_value,
        total_equity=overview.total_equity,
        cumulative_pnl=overview.cumulative_pnl,
        daily_pnl=overview.daily_pnl,
        month_to_date_pnl=overview.month_to_date_pnl,
        notices=tuple(dict.fromkeys((*overview.notices, *notices))),
        decision_reports=tuple(decision_reports),
    )
    await repository.save_run(
        AiSimulationRun(
            run_id=uuid4(),
            portfolio_id=result.portfolio.portfolio_id,
            market=request.market,
            trigger=request.trigger,
            status="completed",
            started_at=started_at,
            completed_at=datetime.now(UTC),
            position_count=len(result.positions),
            total_equity=result.total_equity,
            decision_reports=result.decision_reports,
            notices=result.notices,
        )
    )
    return result


async def update_ai_simulation_settings(
    app: FastAPI, request: AiSimulationRunRequest
) -> AiSimulationOverview:
    return await _with_account_lock(app, request, _update_ai_simulation_settings)


async def _update_ai_simulation_settings(
    app: FastAPI, request: AiSimulationRunRequest
) -> AiSimulationOverview:
    """Persist account settings without running a candidate screen or trade cycle."""
    repository = ai_simulation_repository(app)
    portfolio = await resolve_simulation_account(repository, request.market, request.portfolio_id)
    if portfolio is None:
        raise LookupError("尚未创建该市场的 AI 模拟组合")
    strategies = await _select_strategies(app, request.market, request.strategy_ids)
    _ensure_requested_strategies(request.strategy_ids, strategies)
    positions = await repository.list_open_positions(portfolio.portfolio_id)
    await _save_reconfigured_portfolio(repository, portfolio, positions, request, strategies)
    overview = await ai_simulation_overview(app, request.market, portfolio_id=portfolio.portfolio_id)
    return AiSimulationOverview(
        portfolio=overview.portfolio,
        observed_at=overview.observed_at,
        positions=overview.positions,
        invested_cost=overview.invested_cost,
        market_value=overview.market_value,
        total_equity=overview.total_equity,
        cumulative_pnl=overview.cumulative_pnl,
        daily_pnl=overview.daily_pnl,
        month_to_date_pnl=overview.month_to_date_pnl,
        notices=tuple(
            dict.fromkeys((*overview.notices, "AI 模拟账户设置已同步；既有持仓和交易记录已保留。"))
        ),
        decision_reports=overview.decision_reports,
    )


async def ai_simulation_runs(
    app: FastAPI, market: Market, limit: int = 14, portfolio_id: UUID | None = None
) -> list[AiSimulationRun]:
    repository = ai_simulation_repository(app)
    account = await resolve_simulation_account(repository, market, portfolio_id)
    return [] if account is None else await repository.list_runs(market, limit, account.portfolio_id)


async def run_scheduled_ai_simulations(
    app: FastAPI,
    *,
    trading_days_only: bool = True,
    market_hours_only: bool = True,
    run_timeout_seconds: int = 480,
    observed_at: datetime | None = None,
    trading_calendar: TradingCalendarPort | None = None,
) -> None:
    """Run existing accounts only in each exchange's published trading sessions."""
    run_at = observed_at or datetime.now(UTC)
    if run_timeout_seconds <= 0:
        raise ValueError("run_timeout_seconds must be positive")
    calendar = trading_calendar or ExchangeTradingCalendar()
    repository = ai_simulation_repository(app)
    for portfolio in await repository.list_active():
        market = Market(portfolio.market)
        if trading_days_only and not calendar.is_trading_day(market, run_at):
            continue
        if market_hours_only and not calendar.is_open(market, run_at):
            continue
        started_at = datetime.now(UTC)
        try:
            await asyncio.wait_for(
                run_ai_simulation(
                    app,
                    AiSimulationRunRequest(
                        market=market,
                        initial_capital=portfolio.initial_capital,
                        max_positions=portfolio.max_positions,
                        strategy_ids=portfolio.strategy_ids,
                        discipline_ids=portfolio.discipline_ids,
                        trigger="scheduled",
                        portfolio_id=portfolio.portfolio_id,
                    ),
                ),
                timeout=run_timeout_seconds,
            )
        except TimeoutError:
            await _save_failed_scheduled_run(
                repository,
                portfolio,
                market,
                started_at,
                f"模拟任务在 {run_timeout_seconds} 秒内未完成，已停止本轮并等待下一次定时任务。",
            )
        except Exception as error:
            scheduler = getattr(getattr(app, "state", None), "ai_simulation_scheduler", None)
            message, notes = simulation_failure_message(
                str(error)[:1_000], market,
                resume_delay=getattr(scheduler, "resume_delay_seconds", 0),
            )
            await _save_failed_scheduled_run(
                repository, portfolio, market, started_at, message, notices=notes,
            )


async def _save_failed_scheduled_run(
    repository: SqlAlchemyAiSimulationRepository,
    portfolio: AiSimulationPortfolio,
    market: Market,
    started_at: datetime,
    error_message: str,
    *, notices: tuple[str, ...] = (),
) -> None:
    """Persist an auditable failure without blocking the next account's schedule."""
    try:
        position_count = len(await repository.list_open_positions(portfolio.portfolio_id))
        await repository.save_run(
            AiSimulationRun(
                run_id=uuid4(),
                portfolio_id=portfolio.portfolio_id,
                market=market,
                trigger="scheduled",
                status="failed",
                started_at=started_at,
                completed_at=datetime.now(UTC),
                position_count=position_count,
                total_equity=None,
                error_message=error_message,
                notices=notices,
            )
        )
    except Exception:
        # A database outage must not prevent the next account or next day from running.
        return


async def ai_simulation_overview(app: FastAPI, market: Market, *, close_only: bool = False, portfolio_id: UUID | None = None) -> AiSimulationOverview:
    repository = ai_simulation_repository(app)
    portfolio = await resolve_simulation_account(repository, market, portfolio_id)
    if portfolio is None:
        raise LookupError("尚未创建该市场的 AI 模拟组合")
    positions = await repository.list_open_positions(portfolio.portfolio_id)
    paper_positions = [
        PaperPosition(
            position_id=item.position_id,
            instrument=item.instrument,
            quantity=item.quantity,
            average_cost=item.average_cost,
            notes="AI 模拟交易持仓",
            opened_at=item.opened_at,
        )
        for item in positions
    ]
    paper_overview = await paper_portfolio_overview(paper_positions, close_only=close_only,
                                                   cache=closing_price_repository(app) if close_only else None)
    if close_only and len(paper_overview.valuations) < len(positions):
        raise ValueError("部分持仓收盘价尚不可用；已保留之前显示的估值，请稍后重试。")
    by_id = {item.position.position_id: item for item in paper_overview.valuations}
    display_names = await _display_names(positions)
    buy_prices = await repository.buy_prices(portfolio.portfolio_id) if positions else {}
    valued_positions = tuple(
        replace(_position_valuation(
            position,
            by_id.get(position.position_id),
            display_names.get(position.position_id),
        ), buy_price=buy_prices.get(position.position_id))
        for position in positions
    )
    summary = next(
        (item for item in paper_overview.summary.currencies if item.currency == portfolio.currency),
        None,
    )
    invested_cost = sum((item.cost_amount for item in positions), Decimal("0"))
    market_value = Decimal("0") if summary is None else summary.total_market_value
    total_equity = portfolio.cash_balance + market_value
    # Valuation refreshes must not erase the last persisted simulation decision.
    # An empty/failed newer run intentionally replaces older entry blockers.
    latest_runs = await repository.list_runs(market, 1, portfolio.portfolio_id)
    return AiSimulationOverview(
        portfolio=portfolio,
        observed_at=paper_overview.summary.observed_at,
        positions=valued_positions,
        invested_cost=invested_cost,
        market_value=market_value,
        total_equity=total_equity,
        cumulative_pnl=total_equity - portfolio.initial_capital,
        daily_pnl=None if summary is None else summary.daily_pnl,
        month_to_date_pnl=None if summary is None else summary.month_to_date_pnl,
        notices=paper_overview.notices,
        decision_reports=latest_runs[0].decision_reports if latest_runs else (),
    )


async def _select_strategies(
    app: FastAPI, market: Market, strategy_ids: tuple[UUID, ...]
) -> tuple[StrategyProfile, ...]:
    if not strategy_ids:
        return ()
    available = await ListStrategiesHandler(strategy_repository(app)).handle()
    matching = {
        item.strategy_id: item
        for item in available
        if item.status == "active" and market in item.markets
    }
    return tuple(matching[strategy_id] for strategy_id in strategy_ids if strategy_id in matching)


def _ensure_requested_strategies(
    strategy_ids: tuple[UUID, ...], strategies: tuple[StrategyProfile, ...]
) -> None:
    if len(set(strategy_ids)) != len(strategy_ids):
        raise ValueError("所选策略不能重复。")
    if len(strategy_ids) != len(strategies):
        raise ValueError("所选策略不存在、未启用，或不适用于当前市场。")


def _max_position_percent(strategies: tuple[StrategyProfile, ...]) -> Decimal:
    return min((item.max_position_pct for item in strategies), default=Decimal("25"))


async def _save_reconfigured_portfolio(
    repository: SqlAlchemyAiSimulationRepository,
    portfolio: AiSimulationPortfolio,
    positions: list[AiSimulationPosition],
    request: AiSimulationRunRequest,
    strategies: tuple[StrategyProfile, ...],
) -> AiSimulationPortfolio:
    updated = reconfigure_simulation_portfolio(
        portfolio,
        initial_capital=request.initial_capital,
        max_positions=request.max_positions,
        strategy_ids=tuple(item.strategy_id for item in strategies),
        open_position_count=len(positions),
    )
    updated = replace(updated, discipline_ids=(portfolio.discipline_ids
        if request.discipline_ids is None else request.discipline_ids))
    return portfolio if updated == portfolio else await repository.save_portfolio(updated)


def _candidate_from_analysis(
    candidate, analysis: dict[str, object], strategies: tuple[StrategyProfile, ...], *, grouped=False
) -> AiSimulationCandidate:  # type: ignore[no-untyped-def]
    requested = set().union(*(item.factor_ids for item in strategies)) if strategies else None
    expected = entry_factor_ids(candidate.observation.instrument, requested)
    observed = {str(item["identifier"]): item for item in analysis["observations"]}
    available = tuple(
        key for key in expected
        if key in observed and observed[key]["direction"] in {"neutral", "supportive", "adverse"}
    )
    unavailable = tuple(key for key in expected if key not in available)
    relevant = tuple(observed[key] for key in available)
    supportive = sum(item["direction"] == "supportive" for item in relevant)
    adverse = sum(item["direction"] == "adverse" for item in relevant)
    rationale = tuple(
        str(item["interpretation"]) for item in relevant if item["direction"] == "supportive"
    ) or tuple(candidate.reasons)
    strategy_context = tuple(
        _strategy_factor_context(strategy, relevant) for strategy in strategies
    )
    votes = family_votes({k: observed[k]["direction"] for k in available}) if grouped else None
    if votes:
        rationale = (f"同类因子合并，支持 {votes[0]} 组，逆风 {votes[1]} 组。", *rationale)
    return AiSimulationCandidate(
        grouped_votes=votes,
        symbol=candidate.observation.instrument.symbol,
        display_name=candidate.observation.name,
        score=candidate.score,
        last_price=candidate.observation.last_price,
        supportive_factor_count=supportive,
        adverse_factor_count=adverse,
        available_factor_ids=available,
        unavailable_factor_ids=unavailable,
        rationale=tuple(dict.fromkeys((*strategy_context, *rationale))),
        factor_values=tuple(
            (str(item["identifier"]), Decimal(str(item["value"])))
            for item in relevant if item.get("value") is not None
        ),
    )


def _strategy_factor_context(strategy: StrategyProfile, observations: tuple[object, ...]) -> str:
    relevant = [
        item
        for item in observations
        if item["identifier"] in strategy.factor_ids  # type: ignore[index]
    ]
    supportive = sum(item["direction"] == "supportive" for item in relevant)  # type: ignore[index]
    adverse = sum(item["direction"] == "adverse" for item in relevant)  # type: ignore[index]
    return f"策略「{strategy.name}」：支持 {supportive} 项，逆风 {adverse} 项。"


async def _discipline_entry_blockers(app: FastAPI, candidate, discipline_ids=()) -> tuple[str, ...]:  # type: ignore[no-untyped-def]
    observation = candidate.observation
    quote = Quote(
        instrument=observation.instrument,
        last_price=observation.last_price,
        observed_at=observation.observed_at,
        source=observation.source,
    )
    decisions = await evaluate_active_disciplines(app, observation.instrument, quote, discipline_ids)
    return disciplined_entry_blockers(decisions)


def _quote_is_current(quote: Quote | CandidateObservation, *, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    age = (now - quote.observed_at).total_seconds()
    return 0 <= age <= 1800


@dataclass(frozen=True, slots=True)
class _EntryRow:
    candidate: RankedCandidate
    simulated: AiSimulationCandidate | None = None
    blocked: str | None = None


async def _screen_for_account(
    app, portfolio, config, strategies, held, count, *, refresh=False,
):
    """Apply personal affordability only after the shared market ranking."""
    screen, stamp = await today_candidates(
        Market(portfolio.market), CandidateRanking.BALANCED_ENTRY, app=app,
        config=config, excluded=held, refresh=refresh, limit=SHORTLIST_LIMIT,
    )
    budget = min(
        portfolio.cash_balance / max(1, portfolio.max_positions - count),
        portfolio.initial_capital * _max_position_percent(strategies) / 100,
    )
    affordable = []
    for item in screen.candidates:
        obs = item.observation
        minimum = estimate_simulated_execution(
            side="buy", reference_price=obs.last_price,
            quantity=minimum_trade_unit(obs.instrument),
        )
        if minimum.cash_required <= budget:
            affordable.append(item)
    coverage = getattr(screen, "coverage", "")
    if screen.candidates:
        coverage += (
            f" 超出单仓预算 {len(screen.candidates) - len(affordable)} 只，"
            f"进入因子复排 {min(10, len(affordable))} 只。"
        )
    return CandidateScreen(
        tuple(affordable[:10]), screen.universe_size, "选股范围 · " + coverage,
    ), stamp


async def _stock_pool(screen, portfolio, strategies, held, config, *, preview=False):
    """Prepare one bounded cross-section. Never call a model or write an order here."""
    from ai_trading_agent.interfaces.facade.news_research import skip_news_model

    semaphore = asyncio.Semaphore(3)
    now = datetime.now(UTC)
    market = Market(portfolio.market)
    calendar = ExchangeTradingCalendar()
    try:
        cutoff = calendar.latest_completed_session(market, now)
    except (ValueError, IndexError):
        # Refuse incomplete daily bars if the exchange calendar is out of bounds.
        cutoff = date.min

    async def prepare(candidate):
        observation = candidate.observation
        symbol = observation.instrument.symbol
        if symbol in held:
            return _EntryRow(candidate, blocked="该标的已持有或本轮刚卖出，不重复建仓。")
        if not _quote_is_current(observation, now=now) or observation.last_price <= 0:
            return _EntryRow(candidate, blocked="报价无效、超过 30 分钟或时间异常，等待更新。")
        async with semaphore:
            token = skip_news_model.set(True)
            try:
                simulated = await asyncio.wait_for(
                    _entry_inputs(candidate, strategies, include_news=preview, bars_through=cutoff, grouped=config.factor_policy == "groups"),
                    timeout=45,
                )
                return _EntryRow(candidate, simulated)
            except Exception:
                return _EntryRow(candidate, blocked="本轮因子采集未完成，暂缓研究该标的。")
            finally:
                skip_news_model.reset(token)

    unique = {}
    for candidate in screen.candidates:
        instrument = candidate.observation.instrument
        if instrument.market == market and instrument.instrument_type is InstrumentType.EQUITY:
            unique.setdefault(instrument.symbol, candidate)
    rows = await asyncio.gather(*(prepare(item) for item in unique.values()))
    ready = {r.simulated.symbol: r.simulated for r in rows if r.simulated is not None}
    active = [r.candidate for r in rows if r.simulated is not None]
    # Never compare market caps or factor ranks across feeds or quote dates.
    if not comparable_screen(active):
        return [
            replace(r, simulated=replace(r.simulated, rationale=(
                "行情来源、币种或日期不一致，沿用行情排序。", *r.simulated.rationale,
            ))) if r.simulated else r for r in rows
        ]
    ranked = rank_stocks(
        active, {symbol: dict(item.factor_values) for symbol, item in ready.items()},
        factor_weight=config.stock_factor_weight, size_penalty=config.small_cap_penalty,
    )
    result = []
    for rank, row in enumerate(ranked, start=1):
        candidate = replace(row.candidate, score=row.score)
        simulated = ready[candidate.observation.instrument.symbol]
        audit = {
            **row.audit(rank),
            "sample_size": len(active),
            "coverage": screen.coverage,
            "bars_through": cutoff.isoformat() if cutoff != date.min else None,
            "inputs": {k: str(v) for k, v in simulated.factor_values if k in row.percentiles},
        }
        simulated = replace(
            simulated, score=row.score, selection=audit,
            rationale=(*row.explanation(rank), *simulated.rationale),
        )
        result.append(_EntryRow(candidate, simulated))
    return [*result, *(r for r in rows if r.blocked)]


async def _entry_inputs(candidate, strategies, *, include_news, bars_through=None, grouped=False):
    from ai_trading_agent.interfaces.facade.news_research import instrument_news_research

    instrument = candidate.observation.instrument
    news, note = None, None
    if include_news:
        try:
            sources = ResearchRequest(
                symbol=instrument.symbol, market=instrument.market,
                instrument_type=instrument.instrument_type,
            ).news_sources
            news = await asyncio.wait_for(instrument_news_research(instrument, sources), timeout=25)
            note = str(news["summary"])
        except Exception:
            note = "相关新闻暂不可用，新闻因子记为缺失。"
    analysis = await builtin_factor_analysis(
        instrument, financial_snapshot=None, news_sentiment=news, bars_through=bars_through,
        include_quality=not strategies or any("return_on_equity" in s.factor_ids for s in strategies),
    )
    simulated = _candidate_from_analysis(candidate, analysis, strategies, grouped=grouped)
    history = analysis.get("daily_history")
    if history and instrument.market is Market.A_SHARE and instrument.instrument_type is InstrumentType.EQUITY:
        source, _, cached = history["source"].partition(":")
        label = {"hithink_finance": "同花顺", "tushare": "Tushare"}.get(source, source)
        source_note = (
            f"量价因子使用{label}{'本地缓存' if cached else ''}的前复权日线，"
            f"截至 {history['through']}，共 {history['count']} 条。"
        )
        simulated = replace(simulated, rationale=(*simulated.rationale, source_note))
    return replace(simulated, rationale=(*simulated.rationale, note)) if note else simulated


async def _assess_entry_rules(
    app, candidate, portfolio, strategies, count, *, agent_entry=False, prepared=None, config=None,
):
    """One read-only gate shared by overview recommendations and simulated buys."""
    observation = candidate.observation
    simulated = prepared
    if simulated is None:
        simulated = await _entry_inputs(
            candidate, strategies, include_news=not agent_entry,
            grouped=config is not None and config.factor_policy == "groups",
        )
    decision = evaluate_simulated_entry(
        simulated,
        available_cash=portfolio.cash_balance,
        initial_capital=portfolio.initial_capital,
        open_position_count=count,
        max_positions=portfolio.max_positions,
        max_position_percent=_max_position_percent(strategies),
        lot_size=minimum_trade_unit(observation.instrument),
        minimum_score=(config.entry_threshold if config and not config.use_llm
                       else Decimal("0") if agent_entry else Decimal("65")),
    )
    blockers = await _discipline_entry_blockers(app, candidate, portfolio.discipline_ids)
    if not _quote_is_current(observation):
        blockers += ("行情超过 30 分钟或时间异常，等待最新可验证价格。",)
    if blockers:
        decision = replace(
            decision, allocation=None, blockers=tuple(dict.fromkeys((*blockers, *decision.blockers)))
        )
    return simulated, decision


async def best_entry_candidates(app: FastAPI, market: Market, *, refresh: bool = False) -> dict[str, object]:
    """Preview the account's entry gate without creating an account or trade."""
    if market is Market.FUND:
        raise ValueError("今日股票候选仅支持 A 股、港股与美股。")
    repository = ai_simulation_repository(app)
    accounts = [item for item in await repository.list_active() if item.market == market.value and item.account_type == "equity"]
    portfolio = accounts[0] if len(accounts) == 1 else None
    account_exists = portfolio is not None
    if portfolio is None:
        portfolio = AiSimulationPortfolio(
            uuid4(),
            market.value,
            _currency_for_market(market),
            Decimal("100000"),
            Decimal("100000"),
            3,
        )
    positions = (
        await repository.list_open_positions(portfolio.portfolio_id) if account_exists else []
    )
    held = {item.instrument.symbol for item in positions}
    strategies = await _select_strategies(app, market, portfolio.strategy_ids)
    _ensure_requested_strategies(portfolio.strategy_ids, strategies)
    from ai_trading_agent.interfaces.facade.research_agents import settings
    config = (await settings(app, portfolio.portfolio_id))[1] if account_exists else AgentSettings()
    screen, refreshed_at = await _screen_for_account(
        app, portfolio, config, strategies, held, len(positions), refresh=refresh,
    )
    rows = await _stock_pool(screen, portfolio, strategies, held, config, preview=True)
    semaphore = asyncio.Semaphore(2)

    async def assess(row):
        async with semaphore:
            candidate = row.candidate
            symbol = candidate.observation.instrument.symbol
            if row.blocked:
                return None, {"symbol": symbol, "reasons": [row.blocked]}
            try:
                simulated, decision = await _assess_entry_rules(
                    app, candidate, portfolio, strategies, len(positions), prepared=row.simulated, config=config
                )
            except Exception:
                return None, {"symbol": symbol, "reasons": ["本次数据复核未完成，请稍后刷新。"]}
            if decision.allocation is None:
                return None, {"symbol": symbol, "reasons": list(decision.blockers)}
            return {
                "symbol": symbol,
                "name": simulated.display_name,
                "price": str(simulated.last_price),
                "score": str(simulated.score),
                "observed_at": candidate.observation.observed_at.isoformat(),
                "source": candidate.observation.source,
                "reasons": [decision.budget.explanation, *simulated.rationale]
                if decision.budget else list(simulated.rationale),
                "missing_factors": list(simulated.unavailable_factor_ids),
                "supportive": simulated.supportive_factor_count,
                "adverse": simulated.adverse_factor_count,
            }, None

    results = await asyncio.gather(*(assess(row) for row in rows))
    return {
        "market": market.value,
        "refreshed_at": refreshed_at.isoformat(),
        "candidates": [item for item, _ in results if item is not None][:3],
        "excluded": [item for _, item in results if item is not None],
        "universe_size": screen.universe_size,
        "coverage": screen.coverage + (
            f" 预览基础分门槛 {config.entry_threshold if not config.use_llm else 65}，"
            "不调用买入研究模型。"
        ),
        "account_basis": (
            "使用该市场模拟账户的现金、持仓上限、所选策略及个人纪律；各候选独立评估。"
            if account_exists
            else "未指定单一模拟账户：按 10 万本金、最多三只和内置风险预算预览，仍遵守已启用纪律。"
        ),
    }


async def _apply_position_exits(
    app: FastAPI,
    repository: SqlAlchemyAiSimulationRepository,
    portfolio: AiSimulationPortfolio,
    positions: list[AiSimulationPosition],
    strategies: tuple[StrategyProfile, ...],
) -> tuple[AiSimulationPortfolio, list[AiSimulationPosition], tuple[str, ...]]:
    """Apply strict personal discipline or the default evidence-based exit policy."""
    active_positions: list[AiSimulationPosition] = []
    notices: list[str] = []
    current_portfolio = portfolio
    for position in positions:
        try:
            quote = await latest_quote(position.instrument)
        except Exception:
            active_positions.append(position)
            notices.append(
                f"{position.instrument.symbol} 未取得可验证行情，"
                "未执行任何模拟卖出；请在数据源恢复后再次复核。"
            )
            continue
        if not _quote_is_current(quote):
            active_positions.append(position)
            notices.append(f"{position.instrument.symbol} 行情时间已过期，本轮保留原退出计划。")
            continue
        evidence, evidence_notice = await _automatic_exit_evidence(position, quote, strategies)
        plan = review_exit_plan(
            evidence,
            position.exit_plan,
            datetime.now(UTC),
            fresh_flow_out=evidence.fresh_flow_out,
            data_notes=(() if evidence_notice is None else (evidence_notice,)),
        )
        position = replace(position, exit_plan=plan)
        if evidence_notice:
            notices.append(evidence_notice)
        # ETF settlement defaults conservatively to T+1 until product-specific T+0 is verified.
        if (
            position.instrument.market is Market.A_SHARE
            and position.instrument.instrument_type.value in {"equity", "etf"}
            and position.opened_at.astimezone(ZoneInfo("Asia/Shanghai")).date()
            >= quote.observed_at.astimezone(ZoneInfo("Asia/Shanghai")).date()
        ):
            position = replace(
                position,
                exit_plan=replace(
                    plan,
                    action="settlement_hold",
                    basis=(*plan.basis, "模拟 T+1 保护：当日买入仅更新计划；ETF 暂不启用 T+0。"),
                ),
            )
            active_positions.append(await repository.save_position(position))
            continue
        decisions = await evaluate_active_disciplines(app, position.instrument, quote, portfolio.discipline_ids)
        exit_decision = next(
            (item for item in decisions if item.status is DisciplineDecisionStatus.EXIT),
            None,
        )
        profit_decision = next(
            (item for item in decisions if item.status is DisciplineDecisionStatus.TAKE_PROFIT),
            None,
        )
        triggering_decision = exit_decision or profit_decision
        if triggering_decision is not None:
            state_label = (
                "清仓条件"
                if triggering_decision.status is DisciplineDecisionStatus.EXIT
                else "止盈条件"
            )
            decision = SimulationExitDecision(
                action="full_exit",
                quantity=position.quantity,
                reason_code="personal_discipline",
                rationale=(
                    f"个人纪律「{triggering_decision.discipline.name}」触发{state_label}，"
                    f"参考阈值 {triggering_decision.matched_level}，本轮模拟全量平仓。",
                ),
                highest_price=max(position.highest_price, quote.last_price),
                profit_take_stage=position.profit_take_stage,
                trailing_stop_price=position.trailing_stop_price,
            )
            position = replace(
                position,
                exit_plan=replace(
                    plan,
                    action=decision.action,
                    basis=decision.rationale,
                ),
            )
            current_portfolio, updated_position, notice = await _execute_position_sale(
                repository, current_portfolio, position, quote, decision
            )
            notices.append(notice)
            if updated_position is not None:
                active_positions.append(updated_position)
            continue

        if decisions:
            position = replace(
                position,
                exit_plan=replace(
                    plan,
                    action="discipline_hold",
                    basis=(
                        "已启用个人纪律；以下自动保护价格仅供复核，实际卖出以纪律条件为准。",
                        *(
                            f"纪律「{item.discipline.name}」：本轮未触发止盈或清仓"
                            for item in decisions
                        ),
                    ),
                ),
            )
            updated_position = _position_with_exit_state(
                position,
                highest_price=max(position.highest_price, quote.last_price),
                profit_take_stage=position.profit_take_stage,
                trailing_stop_price=position.trailing_stop_price,
            )
            updated_position = await repository.save_position(updated_position)
            if any(item.status is DisciplineDecisionStatus.ADD_CONDITION_MET for item in decisions):
                notices.append(
                    f"{position.instrument.symbol} 已满足个人纪律的加仓价；"
                    "当前版本将其保留为复核提示，不会在没有已版本化加仓计划时重复模拟买入。"
                )
            notices.append(
                f"{position.instrument.symbol} 已启用个人纪律且本轮未触发止盈/清仓；"
                "个人纪律优先，未使用默认自动卖出规则。"
            )
            active_positions.append(updated_position)
            continue

        evidence = replace(evidence, stop_price=plan.stop_price, target_price=plan.target_price)
        decision = evaluate_simulation_exit(evidence)
        plan = replace(plan, action=decision.action, basis=(*plan.basis, *decision.rationale))
        position = replace(position, exit_plan=plan)
        notices.append(
            f"{position.instrument.symbol} 逐仓复核：止损 {plan.stop_price:.4f}，"
            f"止盈 {plan.target_price:.4f}；{decision.rationale[0]}"
        )
        if decision.action == "hold":
            updated_position = _position_with_exit_state(
                position,
                highest_price=decision.highest_price,
                profit_take_stage=decision.profit_take_stage,
                trailing_stop_price=decision.trailing_stop_price,
            )
            updated_position = await repository.save_position(updated_position)
            active_positions.append(updated_position)
            continue

        current_portfolio, updated_position, notice = await _execute_position_sale(
            repository, current_portfolio, position, quote, decision
        )
        notices.append(notice)
        if updated_position is not None:
            active_positions.append(updated_position)
    return current_portfolio, active_positions, tuple(notices)


async def _automatic_exit_evidence(
    position: AiSimulationPosition,
    quote: Quote,
    strategies: tuple[StrategyProfile, ...],
) -> tuple[SimulationExitEvidence, str | None]:
    atr_14 = None
    sma_20 = None
    factor_directions: tuple[tuple[str, str], ...] = ()
    notice = None
    fresh_flow_out = False
    try:
        provider = historical_bars_provider(position.instrument)
        bars = await asyncio.wait_for(
            provider.get_daily_bars(position.instrument, limit=90),
            timeout=20,
        )
        indicators = calculate_indicators(bars)
        analysis = analyze_builtin_factors(
            position.instrument,
            bars,
            technical_source=provider.name,
        )
        requested_factor_ids = (
            set().union(*(strategy.factor_ids for strategy in strategies))
            if strategies
            else {
                "momentum_20d",
                "volatility_20d",
                "short_reversal_5d",
                "moving_average_trend",
                "relative_volume_20d",
                "news_sentiment",
            }
        )
        factor_directions = tuple(
            (item.identifier, item.direction)
            for item in analysis.observations
            if item.identifier in requested_factor_ids and item.direction != "unavailable"
        )
        atr_14 = indicators.atr_14
        sma_20 = indicators.sma_20
    except Exception as error:
        notice = (
            f"{position.instrument.symbol} 日线/因子退出证据暂不可用：{error}；"
            "本轮仍检查硬止损、固定盈利目标和已启用的移动保护。"
        )
    try:
        report = await asyncio.wait_for(
            research(
                ResearchRequest(
                    symbol=position.instrument.symbol,
                    market=position.instrument.market,
                    instrument_type=position.instrument.instrument_type,
                )
            ),
            timeout=45,
        )
        requested = set().union(*(s.factor_ids for s in strategies)) if strategies else None
        if report.factor_analysis:
            observations = report.factor_analysis.get("observations", [])
            factor_directions = tuple(
                (item["identifier"], item["direction"])
                for item in observations
                if item["direction"] != "unavailable"
                and (requested is None or item["identifier"] in requested)
            )
        flow = report.capital_flow or {}
        quote_date = quote.observed_at.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        fresh_flow_out = (
            flow.get("trade_date") == quote_date
            and flow.get("direction") == "outflow"
            and flow.get("institutional_direction") == "outflow"
        )
        details = list(report.notices)
        if flow.get("trade_date"):
            details.append(
                f"资金流日期 {flow['trade_date']}，来源 {flow.get('source')}；"
                f"净流向 {flow.get('direction')}，机构 {flow.get('institutional_direction')}。"
            )
        if report.fundamentals:
            details.append(
                f"基本面来源 {report.fundamentals.get('source')}，"
                f"披露日期 {report.fundamentals.get('announced_on', '未提供')}。"
            )
        if report.news_sentiment:
            details.append(str(report.news_sentiment.get("summary", "资讯未完成个股归因，不作为卖出因子。")))
            if not report.news_sentiment.get("factor_eligible"):
                factor_directions = tuple(
                    item for item in factor_directions if item[0] != "news_sentiment"
                )
        notice = "；".join(filter(None, (notice, *details))) or None
    except Exception:
        notice = "；".join(
            filter(None, (notice, "基本面/资金流/资讯复核超时或不可用，保留价格保护。"))
        )
    return (
        SimulationExitEvidence(
            current_price=quote.last_price,
            average_cost=position.average_cost,
            quantity=position.quantity,
            highest_price=position.highest_price,
            profit_take_stage=position.profit_take_stage,
            lot_size=minimum_trade_unit(position.instrument),
            atr_14=atr_14,
            sma_20=sma_20,
            factor_directions=factor_directions,
            previous_trailing_stop=position.trailing_stop_price,
            stop_price=position.exit_plan.stop_price if position.exit_plan else None,
            target_price=position.exit_plan.target_price if position.exit_plan else None,
            fresh_flow_out=fresh_flow_out,
        ),
        notice,
    )


async def _execute_position_sale(
    repository: SqlAlchemyAiSimulationRepository,
    portfolio: AiSimulationPortfolio,
    position: AiSimulationPosition,
    quote: Quote,
    decision: SimulationExitDecision,
) -> tuple[AiSimulationPortfolio, AiSimulationPosition | None, str]:
    execution = estimate_simulated_execution(
        side="sell", reference_price=quote.last_price, quantity=decision.quantity
    )
    rationale = (
        *decision.rationale,
        *(
            ()
            if decision.reason_code == "personal_discipline"
            else (f"自动退出规则版本：{EXIT_POLICY_VERSION}。",)
        ),
        f"行情来源：{quote.source}，观测时间：{quote.observed_at.isoformat()}。",
        *execution.rationale,
    )
    remaining_quantity = position.quantity - decision.quantity
    is_closed = decision.action == "full_exit" or remaining_quantity <= 0
    updated_position = AiSimulationPosition(
        position_id=position.position_id,
        portfolio_id=position.portfolio_id,
        instrument=position.instrument,
        quantity=position.quantity if is_closed else remaining_quantity,
        average_cost=position.average_cost,
        opened_at=position.opened_at,
        candidate_score=position.candidate_score,
        factor_context=position.factor_context,
        rationale=tuple((*position.rationale, *rationale)),
        highest_price=decision.highest_price,
        profit_take_stage=decision.profit_take_stage,
        trailing_stop_price=decision.trailing_stop_price,
        status="closed" if is_closed else "open",
        exit_plan=position.exit_plan,
    )
    updated_position = await repository.save_position(updated_position)
    await repository.save_trade(
        AiSimulationTrade(
            trade_id=uuid4(),
            portfolio_id=portfolio.portfolio_id,
            position_id=position.position_id,
            side="sell",
            quantity=decision.quantity,
            price=execution.fill_price,
            executed_at=datetime.now(UTC),
            rationale=rationale,
        )
    )
    updated_portfolio = AiSimulationPortfolio(
        portfolio_id=portfolio.portfolio_id,
        market=portfolio.market,
        currency=portfolio.currency,
        initial_capital=portfolio.initial_capital,
        cash_balance=portfolio.cash_balance + execution.cash_proceeds,
        max_positions=portfolio.max_positions,
        strategy_ids=portfolio.strategy_ids,
        discipline_ids=portfolio.discipline_ids,
        account_type=portfolio.account_type,
        status=portfolio.status,
    )
    updated_portfolio = await repository.save_portfolio(updated_portfolio)
    action_label = "全量平仓" if is_closed else f"分批卖出 {decision.quantity}"
    notice = (
        f"{position.instrument.symbol} 已因「{_exit_reason_label(decision.reason_code)}」"
        f"完成{action_label}；仅更新模拟账户，不会提交真实订单。"
    )
    return updated_portfolio, None if is_closed else updated_position, notice


def _position_with_exit_state(
    position: AiSimulationPosition,
    *,
    highest_price: Decimal,
    profit_take_stage: int,
    trailing_stop_price: Decimal | None,
) -> AiSimulationPosition:
    return AiSimulationPosition(
        position_id=position.position_id,
        portfolio_id=position.portfolio_id,
        instrument=position.instrument,
        quantity=position.quantity,
        average_cost=position.average_cost,
        opened_at=position.opened_at,
        candidate_score=position.candidate_score,
        factor_context=position.factor_context,
        rationale=position.rationale,
        highest_price=highest_price,
        profit_take_stage=profit_take_stage,
        trailing_stop_price=trailing_stop_price,
        status=position.status,
        exit_plan=position.exit_plan,
    )


def _exit_reason_label(reason_code: str) -> str:
    return {
        "personal_discipline": "个人纪律",
        "agent_thesis_review": "持仓假设研究与规则审核",
        "hard_stop_loss": "退出计划风险保护",
        "first_profit_target": "退出计划首次盈利目标",
        "trailing_profit_stop": "ATR 移动盈利保护",
        "confirmed_trend_breakdown": "均线与多因子趋势转弱",
    }.get(reason_code, reason_code)


def _currency_for_market(market: Market) -> str:
    return {Market.A_SHARE: "CNY", Market.HONG_KONG: "HKD", Market.UNITED_STATES: "USD"}[market]


def _decision_report(
    candidate: AiSimulationCandidate,
    decision: AiSimulationEntryDecision,
) -> AiSimulationDecisionReport:
    return AiSimulationDecisionReport(
        symbol=candidate.symbol,
        display_name=candidate.display_name,
        score=candidate.score,
        decision="buy" if decision.allocation is not None else "skip",
        supportive_factor_count=candidate.supportive_factor_count,
        adverse_factor_count=candidate.adverse_factor_count,
        available_factor_ids=candidate.available_factor_ids,
        unavailable_factor_ids=candidate.unavailable_factor_ids,
        blockers=decision.blockers,
        research_notes=candidate.rationale,
    )


def _position_valuation(
    position: AiSimulationPosition, valuation, display_name: str | None
) -> AiSimulationPositionValuation:  # type: ignore[no-untyped-def]
    if valuation is None:
        return AiSimulationPositionValuation(
            position=position,
            display_name=display_name,
            last_price=None,
            market_value=None,
            unrealized_pnl=None,
            unrealized_pnl_percent=None,
            daily_pnl=None,
            month_to_date_pnl=None,
            source=None,
        )
    return AiSimulationPositionValuation(
        position=position,
        display_name=display_name,
        last_price=valuation.quote.last_price,
        market_value=valuation.market_value,
        unrealized_pnl=valuation.unrealized_pnl,
        unrealized_pnl_percent=valuation.unrealized_pnl_percent,
        daily_pnl=valuation.daily_pnl,
        month_to_date_pnl=valuation.month_to_date_pnl,
        source=valuation.quote.source,
    )


async def _display_names(
    positions: list[AiSimulationPosition],
) -> dict[UUID, str | None]:
    async def resolve(position: AiSimulationPosition) -> tuple[UUID, str | None]:
        try:
            identity = await resolve_instrument_identity(position.instrument)
            return position.position_id, None if identity is None else identity.display_name
        except Exception:
            return position.position_id, None

    resolved = await asyncio.gather(*(resolve(position) for position in positions))
    return dict(resolved)
