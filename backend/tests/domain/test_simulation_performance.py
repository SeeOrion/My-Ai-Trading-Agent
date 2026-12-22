"""Return, entry frequency, and drawdown must share the correct window and account."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest

from ai_trading_agent.domain.service.simulation_performance import (
    AccountHistory,
    ReviewPoint,
    performance,
)

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def at(index):
    return BASE + timedelta(hours=index)


def review(index, equity, eligible=True, bought=False):
    return ReviewPoint(
        at(index), at(index), D(equity) if equity is not None else None, eligible, bought
    )


def history(*points, capital=100, flows=(), known=True):
    return AccountHistory(uuid4(), BASE, D(capital), points, flows, known)


def test_peak_to_trough_and_buy_rounds_are_not_win_rate():
    summary = performance(
        history(
            review(1, 125, bought=True),
            review(2, None, eligible=False),
            review(3, 100),
            review(4, 110, eligible=False),
        )
    )
    assert summary.return_percent == 10
    assert summary.max_drawdown_percent == 20
    assert (summary.entries, summary.evaluated, summary.entry_percent) == (1, 2, 50)
    assert summary.missing_valuations == 1 and summary.valuations == 3


def test_shared_window_uses_last_valid_equity_before_second_account_started():
    data = history(review(1, 200, bought=True), review(2, None), review(4, 180), review(5, 220))
    view = performance(data, since=at(3))
    assert view.return_percent == 10 and view.max_drawdown_percent == 10
    assert view.evaluated == 2 and view.entries == 0 and view.entry_percent == 0
    assert performance(data).return_percent == 120
    assert performance(data, since=at(6)).return_percent is None


def test_empty_account_and_legacy_first_snapshot_do_not_fabricate_drawdown():
    empty = performance(history())
    assert empty.return_percent == 0 and empty.entry_percent is None
    assert empty.max_drawdown_percent is None
    assert performance(history(review(2, 80))).max_drawdown_percent == 20
    older = history(review(1, 49), review(2, 100), review(3, 93), known=False)
    assert performance(older).max_drawdown_percent == 7
    assert performance(history(review(1, None))).return_percent is None


def test_cash_edits_never_become_drawdown_or_trading_gain():
    data = history(
        review(1, 110),
        review(3, 60),
        review(5, 54),
        capital=80,
        flows=((at(2), D(-50)), (at(6), D(30))),
    )
    full = performance(data)
    assert full.return_percent == 5
    assert full.max_drawdown_percent == 10
    assert performance(data, since=at(2)).return_percent == -10


@pytest.mark.asyncio
async def test_pair_order_and_validation():
    from unittest.mock import AsyncMock

    from ai_trading_agent.application.simulation_comparison import compare_accounts

    original = history(review(1, 120), review(4, 132))
    new = AccountHistory(uuid4(), at(2), D(100), (review(3, 101),))
    reader = AsyncMock()
    reader.comparison_histories.return_value = [new, original]
    pair = await compare_accounts(reader, new.portfolio_id, original.portfolio_id)
    assert [row.return_percent for row in pair["common"]] == [1, 10]
    assert [row.return_percent for row in pair["lifetime"]] == [1, 32]
    with pytest.raises(ValueError):
        await compare_accounts(reader, new.portfolio_id, new.portfolio_id)
    reader.comparison_histories.return_value = ()
    with pytest.raises(LookupError):
        await compare_accounts(reader, new.portfolio_id, original.portfolio_id)
