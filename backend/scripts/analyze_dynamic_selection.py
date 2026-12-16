"""Read local Tushare daily and daily_basic CSV files. Never connect to an account."""

import argparse
import csv
import gzip
import json
from collections import deque
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path

import exchange_calendars as xc

from ai_trading_agent.application.factor_replay import (
    HORIZON,
    Session,
    evaluate,
    prepare_signal,
    settle,
)


def _rows(path: Path, day: date, source: str, fields: tuple[str, ...]):
    stamp = day.strftime("%Y%m%d")
    with gzip.open(path / f"{stamp}-{source}.csv.gz", "rt", encoding="utf-8-sig") as stream:
        seen = set()
        for row in csv.DictReader(stream):
            symbol = row["ts_code"]
            if row["trade_date"] != stamp or symbol in seen:
                raise ValueError(f"unexpected date or duplicate symbol in {source} {stamp}")
            seen.add(symbol)
            values = tuple(Decimal(row[f]) if row[f] else None for f in fields)
            if any(x is not None and not x.is_finite() for x in values):
                raise ValueError(f"invalid {source} number on {stamp}")
            yield symbol, values


def _daily(path: Path, day: date):
    fields = ("open", "high", "low", "close", "pre_close", "vol", "amount")
    prices = {}
    for symbol, values in _rows(path, day, "daily", fields):
        if any(x is None or x <= 0 for x in values):
            continue
        opening, high, low, close, ref, volume, amount = values
        if low <= min(close, opening) <= max(close, opening) <= high:
            prices[symbol] = (opening, high, low, close, ref, volume, amount * 1000)
    if not 4000 <= len(prices) < 6000:
        raise ValueError(f"check snapshot coverage or truncation for {day}")
    return Session(day, datetime.combine(day, time(7), tzinfo=UTC), prices)


def replay(directory: Path, start: date, split: date, end: date, *, valuation_only=False):
    calendar = xc.get_calendar("XSHG")
    sessions = [t.date() for t in calendar.sessions_in_range(start, end)]
    if not sessions or not start < split < end:
        raise ValueError("expected start < split < end with trading sessions")
    warmup = calendar.sessions_window(str(sessions[0]), -61)
    past = deque((_daily(directory, t.date()) for t in warmup[:-1]), maxlen=60)
    if len(past) != 60:
        raise ValueError("incomplete warmup")
    pending, done = [], []
    for i, day in enumerate(sessions):
        today = _daily(directory, day)
        for signal, forward in pending:
            forward.append(today)
            if len(forward) == HORIZON + 1:
                done.append(settle(signal, forward))
        pending = [(s, f) for s, f in pending if len(f) <= HORIZON]
        if i % HORIZON == 0 and i + HORIZON + 1 < len(sessions):
            values = dict(_rows(directory, past[-1].day, "daily_basic", ("pe", "pb", "pe_ttm")))
            if not 4000 <= len(values) < 6000:
                raise ValueError(f"check valuation coverage for {past[-1].day}")
            signal = prepare_signal(list(past), today, values, valuation_only=valuation_only)
            pending.append((signal, []))
        past.append(today)
    return {"valuation_only": valuation_only, **evaluate(done, split)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--valuation-only",
        action="store_true",
        help="Simulate missing technical factors in both gates.",
    )
    for argument in ("start", "split", "end"):
        parser.add_argument("--" + argument, type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            replay(
                args.directory, args.start, args.split, args.end, valuation_only=args.valuation_only
            ),
            indent=2,
        )
    )
