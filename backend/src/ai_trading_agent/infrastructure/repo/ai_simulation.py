"""Private PostgreSQL repository for auditable AI paper-trading state."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Text, cast, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_trading_agent.domain.aggregate.ai_simulation import (
    AiSimulationPortfolio,
    AiSimulationPosition,
    AiSimulationRun,
    AiSimulationTrade,
)
from ai_trading_agent.domain.aggregate.exit_plan import PositionExitPlan
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.domain.service.simulation_performance import AccountHistory, ReviewPoint
from ai_trading_agent.infrastructure.repo.agent import PROFILE, AgentRepository
from ai_trading_agent.infrastructure.repo.models import (
    AgentAccountRecord,
    AiSimulationPortfolioRecord,
    AiSimulationPositionRecord,
    AiSimulationRunRecord,
    AiSimulationTradeRecord,
)


class SqlAlchemyAiSimulationRepository:
    async def buy_prices(self, portfolio_id):
        """Quantity-weighted executed buy prices, excluding separately booked fees."""
        from sqlalchemy import func
        async with self._sessions() as session:
            rows = await session.execute(select(
                AiSimulationTradeRecord.position_id,
                func.sum(AiSimulationTradeRecord.price * AiSimulationTradeRecord.quantity)
                / func.sum(AiSimulationTradeRecord.quantity),
            ).where(AiSimulationTradeRecord.portfolio_id == str(portfolio_id),
                    AiSimulationTradeRecord.side == "buy")
             .group_by(AiSimulationTradeRecord.position_id))
            return {UUID(identifier): price for identifier, price in rows if identifier}

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def within_transaction(cls, session):
        class BoundSession:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def commit(self):
                await session.flush()
            def __getattr__(self, name):
                return getattr(session, name)
        return cls(lambda: BoundSession())

    async def get(self, portfolio_id: UUID) -> AiSimulationPortfolio | None:
        async with self._sessions() as session:
            record = await session.get(AiSimulationPortfolioRecord, str(portfolio_id))
            return None if record is None else _portfolio(record)

    async def get_active(self, market: Market) -> AiSimulationPortfolio | None:
        async with self._sessions() as session:
            record = await session.scalar(
                select(AiSimulationPortfolioRecord)
                .where(
                    AiSimulationPortfolioRecord.market == market.value,
                    AiSimulationPortfolioRecord.status == "active",
                )
                .order_by(AiSimulationPortfolioRecord.updated_at.desc())
                .limit(1)
            )
            return None if record is None else _portfolio(record)

    async def list_active(self) -> list[AiSimulationPortfolio]:
        async with self._sessions() as session:
            records = (
                await session.scalars(
                    select(AiSimulationPortfolioRecord)
                    .where(AiSimulationPortfolioRecord.status == "active")
                    .order_by(AiSimulationPortfolioRecord.updated_at.desc())
                )
            ).all()
            return [_portfolio(record) for record in records]

    async def save_portfolio(
        self, portfolio: AiSimulationPortfolio, *, initial_settings: dict | None = None
    ) -> AiSimulationPortfolio:
        async with self._sessions() as session:
            record = await session.get(AiSimulationPortfolioRecord, str(portfolio.portfolio_id))
            if record is None:
                record = AiSimulationPortfolioRecord(portfolio_id=str(portfolio.portfolio_id))
                session.add(record)
            elif portfolio.initial_capital != record.initial_capital:
                await AgentRepository.record_capital_change(
                    session, portfolio.portfolio_id, portfolio.initial_capital - record.initial_capital
                )
            record.market = portfolio.market
            record.currency = portfolio.currency
            record.initial_capital = portfolio.initial_capital
            record.cash_balance = portfolio.cash_balance
            record.max_positions = portfolio.max_positions
            record.strategy_ids = [str(strategy_id) for strategy_id in portfolio.strategy_ids]
            record.discipline_ids = [str(item) for item in portfolio.discipline_ids]
            record.account_type = portfolio.account_type
            # Retain the former nullable foreign key as a migration bridge for
            # existing private databases; the ordered JSON list is authoritative.
            record.strategy_id = (
                None if not portfolio.strategy_ids else str(portfolio.strategy_ids[0])
            )
            record.status = portfolio.status
            if initial_settings is not None:
                # An active account must never be visible before its decision mode is stored.
                await session.flush()
                session.add(AgentAccountRecord(
                    portfolio_id=str(portfolio.portfolio_id), generation=1, settings=initial_settings
                ))
            await session.commit()
            await session.refresh(record)
            return _portfolio(record)

    async def comparison_histories(self, ids: tuple[UUID, UUID]) -> tuple[AccountHistory, ...]:
        # Select flags, not the full decision narratives. Convert JSON to jsonb first
        # so older Unicode-escaped notices are decoded before matching the markers.
        portfolio = AiSimulationPortfolioRecord
        run = AiSimulationRunRecord
        agent = AgentAccountRecord
        keys = [str(key) for key in ids]
        reports = cast(run.decision_reports, JSONB)
        notices = cast(cast(run.notices, JSONB), Text)
        incomplete = notices.contains("未纳入组合估值") | notices.contains("组合总计仅覆盖")
        async with self._sessions() as session:
            accounts = (await session.execute(
                select(portfolio, agent.settings)
                .outerjoin(agent, agent.portfolio_id == portfolio.portfolio_id)
                .where(portfolio.status == "active", portfolio.portfolio_id.in_(keys))
            )).all()
            if len(accounts) != 2:
                return ()
            if len({(p.market, p.currency, p.account_type) for p, _ in accounts}) != 1:
                raise ValueError("请对比同市场、同币种和同类型的模拟账户")
            rows = await session.execute(
                select(
                    run.portfolio_id, run.started_at, run.completed_at, run.total_equity,
                    incomplete, reports.contains([{"decision": "skip"}]),
                    reports.contains([{"decision": "buy"}]),
                )
                .where(run.portfolio_id.in_(keys), run.status == "completed")
                .order_by(run.completed_at, run.run_id)
            )
            points = {key: [] for key in keys}
            for key, start, end, equity, missing, skipped, bought in rows:
                points[key].append(ReviewPoint(
                    start, end, None if missing else equity, skipped or bought, bought
                ))
            history = {}
            for p, settings in accounts:
                meta = (settings or {}).get(PROFILE, {})
                history[p.portfolio_id] = AccountHistory(
                    UUID(p.portfolio_id), p.created_at, p.initial_capital,
                    tuple(points[p.portfolio_id]),
                    tuple((datetime.fromisoformat(t), Decimal(delta))
                          for t, delta in meta.get("flows", [])),
                    opening_known=meta.get("opening_known", False),
                )
            return tuple(history[key] for key in keys)

    async def list_open_positions(self, portfolio_id: UUID) -> list[AiSimulationPosition]:
        async with self._sessions() as session:
            records = (
                await session.scalars(
                    select(AiSimulationPositionRecord)
                    .where(
                        AiSimulationPositionRecord.portfolio_id == str(portfolio_id),
                        AiSimulationPositionRecord.status == "open",
                    )
                    .order_by(AiSimulationPositionRecord.opened_at.desc())
                )
            ).all()
            return [_position(record) for record in records]

    async def save_position(self, position: AiSimulationPosition) -> AiSimulationPosition:
        async with self._sessions() as session:
            record = await session.get(AiSimulationPositionRecord, str(position.position_id))
            if record is None:
                record = AiSimulationPositionRecord(position_id=str(position.position_id))
                session.add(record)
            record.portfolio_id = str(position.portfolio_id)
            record.symbol = position.instrument.symbol
            record.market = position.instrument.market.value
            record.instrument_type = position.instrument.instrument_type.value
            record.quantity = position.quantity
            record.average_cost = position.average_cost
            record.opened_at = position.opened_at
            record.candidate_score = position.candidate_score
            record.factor_context = list(position.factor_context)
            record.rationale = list(position.rationale)
            record.highest_price = position.highest_price
            record.profit_take_stage = position.profit_take_stage
            record.trailing_stop_price = position.trailing_stop_price
            plan = position.exit_plan
            record.exit_plan = (
                None
                if plan is None
                else {
                    "stop_price": str(plan.stop_price),
                    "target_price": str(plan.target_price),
                    "reviewed_at": plan.reviewed_at.isoformat(),
                    "action": plan.action,
                    "basis": list(plan.basis),
                    "data_notes": list(plan.data_notes),
                    "version": plan.version,
                }
            )
            record.status = position.status
            await session.commit()
            await session.refresh(record)
            return _position(record)

    async def save_trade(self, trade: AiSimulationTrade) -> AiSimulationTrade:
        async with self._sessions() as session:
            record = AiSimulationTradeRecord(
                trade_id=str(trade.trade_id),
                portfolio_id=str(trade.portfolio_id),
                position_id=None if trade.position_id is None else str(trade.position_id),
                side=trade.side,
                quantity=trade.quantity,
                price=trade.price,
                executed_at=trade.executed_at,
                rationale=list(trade.rationale),
            )
            session.add(record)
            await session.commit()
            await session.refresh(record)
            return _trade(record)

    async def save_run(self, run: AiSimulationRun) -> AiSimulationRun:
        async with self._sessions() as session:
            record = AiSimulationRunRecord(
                run_id=str(run.run_id),
                portfolio_id=str(run.portfolio_id),
                market=run.market.value,
                trigger=run.trigger,
                status=run.status,
                started_at=run.started_at,
                completed_at=run.completed_at,
                position_count=run.position_count,
                total_equity=run.total_equity,
                decision_reports=[
                    {
                        "symbol": item.symbol,
                        "display_name": item.display_name,
                        "score": str(item.score),
                        "decision": item.decision,
                        "stage": item.stage, "mode": item.mode,
                        "supportive_factor_count": item.supportive_factor_count,
                        "adverse_factor_count": item.adverse_factor_count,
                        "available_factor_ids": list(item.available_factor_ids),
                        "unavailable_factor_ids": list(item.unavailable_factor_ids),
                        "research_notes": list(item.research_notes),
                        "blockers": list(item.blockers),
                    }
                    for item in run.decision_reports
                ],
                notices=list(run.notices),
                error_message=run.error_message,
            )
            session.add(record)
            await session.commit()
            await session.refresh(record)
            return _run(record)

    async def list_runs(self, market: Market, limit: int, portfolio_id: UUID | None = None) -> list[AiSimulationRun]:
        async with self._sessions() as session:
            records = (
                await session.scalars(
                    select(AiSimulationRunRecord)
                    .where(AiSimulationRunRecord.market == market.value)
                    .where(AiSimulationRunRecord.portfolio_id == str(portfolio_id) if portfolio_id else True)
                    .order_by(AiSimulationRunRecord.completed_at.desc())
                    .limit(limit)
                )
            ).all()
            return [_run(record) for record in records]


def _portfolio(record: AiSimulationPortfolioRecord) -> AiSimulationPortfolio:
    stored_strategy_ids = record.strategy_ids or (
        [] if record.strategy_id is None else [record.strategy_id]
    )
    return AiSimulationPortfolio(
        portfolio_id=UUID(record.portfolio_id),
        market=record.market,
        currency=record.currency,
        initial_capital=Decimal(str(record.initial_capital)),
        cash_balance=Decimal(str(record.cash_balance)),
        max_positions=record.max_positions,
        strategy_ids=tuple(UUID(strategy_id) for strategy_id in stored_strategy_ids),
        discipline_ids=tuple(UUID(item) for item in record.discipline_ids),
        account_type=record.account_type,
        status=record.status,
    )


def _position(record: AiSimulationPositionRecord) -> AiSimulationPosition:
    return AiSimulationPosition(
        position_id=UUID(record.position_id),
        portfolio_id=UUID(record.portfolio_id),
        instrument=Instrument(
            record.symbol,
            Market(record.market),
            InstrumentType(record.instrument_type),
        ),
        quantity=Decimal(str(record.quantity)),
        average_cost=Decimal(str(record.average_cost)),
        opened_at=record.opened_at,
        candidate_score=Decimal(str(record.candidate_score)),
        factor_context=tuple(str(item) for item in record.factor_context),
        rationale=tuple(str(item) for item in record.rationale),
        highest_price=Decimal(str(record.highest_price)),
        profit_take_stage=record.profit_take_stage,
        trailing_stop_price=(
            None if record.trailing_stop_price is None else Decimal(str(record.trailing_stop_price))
        ),
        status=record.status,
        exit_plan=_exit_plan(record.exit_plan),
    )


def _trade(record: AiSimulationTradeRecord) -> AiSimulationTrade:
    return AiSimulationTrade(
        trade_id=UUID(record.trade_id),
        portfolio_id=UUID(record.portfolio_id),
        position_id=None if record.position_id is None else UUID(record.position_id),
        side=record.side,
        quantity=Decimal(str(record.quantity)),
        price=Decimal(str(record.price)),
        executed_at=record.executed_at,
        rationale=tuple(str(item) for item in record.rationale),
    )


def _exit_plan(payload: dict[str, object] | None) -> PositionExitPlan | None:
    if not payload:
        return None
    return PositionExitPlan(
        stop_price=Decimal(str(payload["stop_price"])),
        target_price=Decimal(str(payload["target_price"])),
        reviewed_at=datetime.fromisoformat(str(payload["reviewed_at"])),
        action=str(payload["action"]),
        basis=tuple(payload["basis"]),
        data_notes=tuple(payload["data_notes"]),
        version=str(payload["version"]),
    )


def _run(record: AiSimulationRunRecord) -> AiSimulationRun:
    from ai_trading_agent.domain.aggregate.ai_simulation import AiSimulationDecisionReport

    return AiSimulationRun(
        run_id=UUID(record.run_id),
        portfolio_id=UUID(record.portfolio_id),
        market=Market(record.market),
        trigger=record.trigger,
        status=record.status,
        started_at=record.started_at,
        completed_at=record.completed_at,
        position_count=record.position_count,
        total_equity=None if record.total_equity is None else Decimal(str(record.total_equity)),
        decision_reports=tuple(
            AiSimulationDecisionReport(
                research_notes=tuple(str(value) for value in item.get("research_notes", [])),
                symbol=str(item["symbol"]),
                display_name=None
                if item.get("display_name") is None
                else str(item["display_name"]),
                score=Decimal(str(item["score"])),
                decision=str(item["decision"]),
                stage=item.get("stage"), mode=item.get("mode"),
                supportive_factor_count=int(item["supportive_factor_count"]),
                adverse_factor_count=int(item["adverse_factor_count"]),
                available_factor_ids=tuple(str(value) for value in item["available_factor_ids"]),
                unavailable_factor_ids=tuple(
                    str(value) for value in item["unavailable_factor_ids"]
                ),
                blockers=tuple(str(value) for value in item["blockers"]),
            )
            for item in record.decision_reports
        ),
        notices=tuple(str(item) for item in record.notices),
        error_message=record.error_message,
    )
