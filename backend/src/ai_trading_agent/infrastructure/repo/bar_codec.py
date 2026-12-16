"""Lossless JSON representation shared by the two separate daily bar stores."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.technical import PriceBar


def encode_bars(bars: Iterable[PriceBar]) -> list[dict[str, str]]:
    return [
        dict(
            date=b.session_date.isoformat(),
            open=str(b.open_price),
            high=str(b.high_price),
            low=str(b.low_price),
            close=str(b.close_price),
            volume=str(b.volume),
        )
        for b in bars
    ]


def decode_bars(instrument: Instrument, rows: list[dict[str, str]]) -> tuple[PriceBar, ...]:
    return tuple(
        PriceBar(
            instrument,
            date.fromisoformat(row["date"]),
            *(Decimal(row[key]) for key in ("open", "high", "low", "close", "volume")),
        )
        for row in rows
    )
