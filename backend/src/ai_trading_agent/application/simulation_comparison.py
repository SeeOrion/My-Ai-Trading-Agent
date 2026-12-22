"""Pair two compatible accounts without loading prices, research text or audit payloads."""

from typing import Protocol
from uuid import UUID

from ai_trading_agent.domain.service.simulation_performance import AccountHistory, performance


class HistoryReader(Protocol):
    async def comparison_histories(self, ids: tuple[UUID, UUID]) -> tuple[AccountHistory, ...]: ...


async def compare_accounts(reader: HistoryReader, first: UUID, second: UUID):
    if first == second:
        raise ValueError("请选择两个不同的模拟账户")
    histories = await reader.comparison_histories((first, second))
    if len(histories) != 2:
        raise LookupError("对比账户不存在或已归档")
    common_start = max(h.created_at for h in histories)
    return {
        "lifetime": [performance(h) for h in histories],
        "common": [performance(h, since=common_start) for h in histories],
    }
