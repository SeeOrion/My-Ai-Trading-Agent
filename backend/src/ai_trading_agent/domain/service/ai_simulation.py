"""Pure allocation policy for the transparent AI paper-trading simulator."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from ai_trading_agent.domain.aggregate.ai_simulation import AiSimulationPortfolio
from ai_trading_agent.domain.service.simulated_execution import (
    estimate_simulated_execution,
    quantity_for_cash_budget,
)

# Uncalibrated exposure floor, relative to the existing risk budget, not equity.
MIN_BUDGET_FRACTION = Decimal("0.25")


@dataclass(frozen=True, slots=True)
class AiSimulationCandidate:
    symbol: str
    display_name: str
    score: Decimal
    last_price: Decimal
    supportive_factor_count: int
    adverse_factor_count: int
    available_factor_ids: tuple[str, ...]
    unavailable_factor_ids: tuple[str, ...]
    rationale: tuple[str, ...]
    factor_values: tuple[tuple[str, Decimal], ...] = ()
    selection: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class AiSimulationAllocation:
    symbol: str
    quantity: Decimal
    amount: Decimal
    allocation_percent: Decimal
    rationale: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EntryBudget:
    """Apply the coverage adjustment once, before rounding down to lots."""

    base: Decimal
    observed: int
    expected: int

    @property
    def multiplier(self) -> Decimal:
        if not self.expected:
            return MIN_BUDGET_FRACTION
        return MIN_BUDGET_FRACTION + (1 - MIN_BUDGET_FRACTION) * self.observed / self.expected

    @property
    def target(self) -> Decimal:
        return self.base * self.multiplier

    @property
    def explanation(self) -> str:
        coverage = (
            f"适用因子可用 {self.observed}/{self.expected} 项"
            if self.expected else "所选策略没有适用的仓位因子"
        )
        return (
            f"{coverage}，保留原预算的 {self.multiplier:.2%}，"
            f"建仓预算 {self.base:.2f} → {self.target:.2f}。"
        )

    def audit(self) -> dict[str, int | str]:
        return {
            "observed": self.observed,
            "expected": self.expected,
            "base": str(self.base),
            "multiplier": str(self.multiplier),
            "target": str(self.target),
        }


@dataclass(frozen=True, slots=True)
class AiSimulationEntryDecision:
    allocation: AiSimulationAllocation | None
    blockers: tuple[str, ...]
    budget: EntryBudget | None = None


def reconfigure_simulation_portfolio(
    portfolio: AiSimulationPortfolio,
    *,
    initial_capital: Decimal,
    max_positions: int,
    strategy_ids: tuple[UUID, ...],
    open_position_count: int,
) -> AiSimulationPortfolio:
    """Update account settings without discarding audited paper-trading state.

    Changing the starting capital is treated as a deposit or withdrawal.  The
    cash delta is applied while existing positions and their trade history stay
    intact, so historical simulated results remain explainable.
    """
    if open_position_count < 0:
        raise ValueError("open_position_count must not be negative")
    if max_positions < open_position_count:
        raise ValueError(
            f"当前已有 {open_position_count} 个 AI 模拟持仓，最多持仓不能低于该数量。"
        )

    updated_cash = portfolio.cash_balance + (initial_capital - portfolio.initial_capital)
    if updated_cash < 0:
        minimum_capital = portfolio.initial_capital - portfolio.cash_balance
        raise ValueError(
            "为保留已有模拟持仓与交易记录，初始本金不能低于 "
            f"{minimum_capital:.2f}。"
        )
    return AiSimulationPortfolio(
        portfolio_id=portfolio.portfolio_id,
        market=portfolio.market,
        currency=portfolio.currency,
        initial_capital=initial_capital,
        cash_balance=updated_cash,
        max_positions=max_positions,
        strategy_ids=strategy_ids,
        status=portfolio.status,
        discipline_ids=portfolio.discipline_ids,
        account_type=portfolio.account_type,
    )


def choose_simulated_entry(
    candidate: AiSimulationCandidate,
    *,
    available_cash: Decimal,
    initial_capital: Decimal,
    open_position_count: int,
    max_positions: int,
    max_position_percent: Decimal,
    lot_size: Decimal,
) -> AiSimulationAllocation | None:
    """Apply a conservative trend/quality/risk-budget policy without execution.

    Missing or neutral factors cannot veto an entry. Observed headwinds must
    be outweighed. Cash is split across remaining slots and capped by the
    active strategy's position limit.  It is deliberately deterministic and
    auditable instead of presenting a black-box recommendation as a trade.
    """
    return evaluate_simulated_entry(
        candidate,
        available_cash=available_cash,
        initial_capital=initial_capital,
        open_position_count=open_position_count,
        max_positions=max_positions,
        max_position_percent=max_position_percent,
        lot_size=lot_size,
    ).allocation


def evaluate_simulated_entry(
    candidate: AiSimulationCandidate,
    *,
    available_cash: Decimal,
    initial_capital: Decimal,
    open_position_count: int,
    max_positions: int,
    max_position_percent: Decimal,
    lot_size: Decimal,
    minimum_score: Decimal = Decimal("65"),
) -> AiSimulationEntryDecision:
    """Return an allocation or explicit, user-facing reasons for keeping cash."""
    blockers: list[str] = []
    if available_cash <= 0:
        blockers.append("可用现金为零，风险预算无法创建新的模拟仓位。")
    if initial_capital <= 0:
        blockers.append("初始本金无效，无法计算风险预算。")
    if open_position_count >= max_positions:
        blockers.append(f"持仓数已达到上限 {max_positions}，为保持分散化不再建仓。")
    if candidate.last_price <= 0:
        blockers.append("最新行情价格无效，无法计算模拟买入数量。")
    if candidate.score < minimum_score:
        blockers.append(f"候选评分 {candidate.score}/100，低于建仓阈值 {minimum_score}。")
    # Only directional evidence can veto an entry. Missing and neutral
    # observations are not negative votes, and there is no minimum vote count.
    if (
        candidate.available_factor_ids
        and candidate.adverse_factor_count > 0
        and candidate.adverse_factor_count >= candidate.supportive_factor_count
    ):
        blockers.append(
            "存在逆风因子且支持项未超过逆风项，暂缓建仓。"
            f"支持 {candidate.supportive_factor_count} 项，"
            f"逆风 {candidate.adverse_factor_count} 项。"
        )
    if lot_size <= 0 or not Decimal("0") < max_position_percent <= Decimal("100"):
        raise ValueError("invalid allocation constraints")
    if blockers:
        return AiSimulationEntryDecision(None, tuple(blockers))

    remaining_slots = Decimal(max_positions - open_position_count)
    diversified_budget = available_cash / remaining_slots
    strategy_budget = initial_capital * max_position_percent / Decimal("100")
    amount_cap = min(diversified_budget, strategy_budget, available_cash)
    # Scale exposure by the strength of observed evidence.  This deliberately
    # keeps a cash buffer: a barely-qualified score receives a smaller starter
    # position, while a strong but imperfect signal cannot consume the full cap.
    score_component = max(Decimal(0), min(Decimal("0.20"), (candidate.score - minimum_score) / Decimal("100")))
    factor_component = min(
        Decimal("0.20"),
        Decimal(candidate.supportive_factor_count - candidate.adverse_factor_count)
        / Decimal("20"),
    )
    confidence = min(Decimal("0.85"), Decimal("0.45") + score_component + factor_component)
    available = set(candidate.available_factor_ids)
    missing = set(candidate.unavailable_factor_ids)
    budget = EntryBudget(
        base=amount_cap * confidence,
        observed=len(available - missing),
        expected=len(available | missing),
    )
    quantity = quantity_for_cash_budget(
        cash_budget=budget.target,
        reference_price=candidate.last_price,
        lot_size=lot_size,
    )
    if quantity <= 0:
        minimum = estimate_simulated_execution(
            side="buy", reference_price=candidate.last_price, quantity=lot_size
        ).cash_required
        return AiSimulationEntryDecision(
            None,
            (
                "风险预算不足以覆盖最小交易单位。"
                f"当前价格 {candidate.last_price}，最小单位 {lot_size}，"
                f"计入滑点和费用约需 {minimum:.2f}，预算缺口约 {minimum - budget.target:.2f}。"
                f"{budget.explanation}",
            ),
            budget,
        )
    amount = quantity * candidate.last_price
    return AiSimulationEntryDecision(
        AiSimulationAllocation(
            symbol=candidate.symbol,
            quantity=quantity,
            amount=amount,
            allocation_percent=amount / initial_capital * Decimal("100"),
            rationale=(
                f"候选综合评分 {candidate.score}/100，达到模拟建仓阈值 {minimum_score}。",
                (
                    f"已观测因子中支持 {candidate.supportive_factor_count} 项、"
                    f"逆风 {candidate.adverse_factor_count} 项。"
                ),
                budget.explanation,
                (
                    "按剩余槽位、单标的上限、证据强度及完整度分配 "
                    f"{amount / initial_capital * Decimal('100'):.2f}% 本金。"
                ),
                *candidate.rationale,
            ),
        ),
        (),
        budget,
    )
