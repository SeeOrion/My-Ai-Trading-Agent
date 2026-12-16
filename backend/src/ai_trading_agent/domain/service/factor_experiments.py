"""Exploratory signals for historical research only. No registry or trading effects."""

from collections.abc import Sequence
from decimal import Decimal

from ai_trading_agent.domain.aggregate.technical import PriceBar

HYPOTHESES = {
    "skip_week_momentum": "跳过最近五日的动量",
    "downside_stability": "低下行波动",
    "volume_pressure": "成交量加权收盘位置",
    "trend_efficiency": "有向趋势效率",
}


def experimental_signals(bars: Sequence[PriceBar]) -> dict[str, Decimal]:
    """Predeclared directions. A higher value always denotes the hypothesized better rank."""
    if len(bars) < 21:
        return {}
    sample = bars[-21:]
    if any(b.close_price <= 0 for b in sample):
        return {}
    closes = [b.close_price for b in sample]
    moves = [b - a for a, b in zip(closes, closes[1:], strict=False)]
    downside = sum(
        (
            min(Decimal(0), step / price) ** 2
            for step, price in zip(moves, closes[:-1], strict=True)
        ),
        Decimal(0),
    )
    result = {
        "skip_week_momentum": closes[-6] / closes[0] - 1,
        "downside_stability": -(downside / 20).sqrt(),
    }
    distance = sum(map(abs, moves))
    if distance:
        result["trend_efficiency"] = (closes[-1] - closes[0]) / distance
    tradable = [b for b in sample[1:] if b.high_price > b.low_price and b.volume > 0]
    if tradable:
        result["volume_pressure"] = sum(
            b.volume
            * (2 * b.close_price - b.high_price - b.low_price)
            / (b.high_price - b.low_price)
            for b in tradable
        ) / sum(b.volume for b in tradable)
    return result
