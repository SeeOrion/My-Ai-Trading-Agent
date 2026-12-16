"""Integrity rules for a single series of completed trading sessions."""

from datetime import date

from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.technical import PriceBar


def completed_bars(
    bars: tuple[PriceBar, ...],
    instrument: Instrument,
    sessions: tuple[date, ...],
    limit: int,
    *,
    provisional: date | None = None,
) -> tuple[PriceBar, ...]:
    """Never fill a suspended day, patch individual prices or accept a stale close."""
    valid_days = set(sessions)
    previous = date.min
    closed = []
    for bar in bars:
        day = bar.session_date
        if bar.instrument != instrument or day <= previous:
            raise ValueError("wrong instrument or unordered dates")
        previous = day
        if day == provisional:
            continue
        if day not in valid_days:
            raise ValueError("unexpected trading date")
        numbers = (bar.open_price, bar.high_price, bar.low_price, bar.close_price, bar.volume)
        if not all(value.is_finite() and value > 0 for value in numbers):
            raise ValueError("invalid daily OHLCV")
        closed.append(bar)
    if not closed or closed[-1].session_date != sessions[-1]:
        raise ValueError("missing latest completed trading session")
    return tuple(closed[-limit:])
