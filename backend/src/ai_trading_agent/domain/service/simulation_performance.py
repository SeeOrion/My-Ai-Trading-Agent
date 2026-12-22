"""Performance derived from recorded paper reviews, independent of market and model calls."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ReviewPoint:
    started_at: datetime
    completed_at: datetime
    equity: Decimal | None
    evaluated: bool
    bought: bool


@dataclass(frozen=True, slots=True)
class AccountHistory:
    portfolio_id: UUID
    created_at: datetime
    capital: Decimal
    points: tuple[ReviewPoint, ...]
    cash_flows: tuple[tuple[datetime, Decimal], ...] = ()
    # Older accounts have no reliable principal history before their first snapshot.
    opening_known: bool = True


@dataclass(frozen=True, slots=True)
class Performance:
    portfolio_id: UUID
    start: datetime
    last_review: datetime | None
    last_valuation: datetime | None
    return_percent: Decimal | None
    entry_percent: Decimal | None
    max_drawdown_percent: Decimal | None
    evaluated: int
    entries: int
    valuations: int
    missing_valuations: int


def performance(history: AccountHistory, *, since: datetime | None = None) -> Performance:
    """Use completed reviews only. Chain returns across deposits/withdrawals for drawdown."""
    start = since or history.created_at
    opening = history.capital - sum(amount for at, amount in history.cash_flows if at >= start)
    prior = [p for p in history.points if p.completed_at < start and p.equity is not None]
    anchor = opening
    if prior:
        last = prior[-1]
        anchor = last.equity + sum(
            amount for at, amount in history.cash_flows if last.completed_at < at < start
        )
    points = [p for p in history.points if p.started_at >= start]
    eligible = sum(p.evaluated or p.bought for p in points)
    entries = sum(p.bought for p in points)
    valued = [p for p in points if p.equity is not None]
    # Before this feature an account could change its principal without a timestamp.
    # Do not manufacture an opening drawdown from today's principal on those accounts.
    known = history.opening_known or bool(prior)
    previous = anchor if known else None
    wealth = peak = Decimal(1)
    drawdown = Decimal(0)
    flows = iter(sorted((t, v) for t, v in history.cash_flows if t >= start))
    flow = next(flows, None)
    last_equity = anchor
    for point in valued:
        while flow and flow[0] <= point.completed_at:
            if previous is not None:
                previous += flow[1]
            flow = next(flows, None)
        last_equity = point.equity
        if previous is not None and previous > 0:
            wealth *= last_equity / previous
            peak = max(peak, wealth)
            drawdown = max(drawdown, (peak - wealth) / peak)
        previous = last_equity

    result = None
    if since is None:
        # Match the account's cumulative P&L / initial capital, including later cash edits.
        if valued or (history.opening_known and not points):
            equity = last_equity + sum(amount for _, amount in flows)
            if flow:
                equity += flow[1]
            result = (equity - history.capital) / history.capital * 100
    elif valued and known and anchor > 0:
        result = (wealth - 1) * 100
    return Performance(
        portfolio_id=history.portfolio_id,
        start=start,
        last_review=points[-1].completed_at if points else None,
        last_valuation=valued[-1].completed_at if valued else None,
        return_percent=round(result, 6) if result is not None else None,
        entry_percent=round(Decimal(entries) * 100 / eligible, 6) if eligible else None,
        max_drawdown_percent=round(drawdown * 100, 6)
        if valued and (known or len(valued) > 1)
        else None,
        evaluated=eligible,
        entries=entries,
        valuations=len(valued),
        missing_valuations=len(points) - len(valued),
    )
