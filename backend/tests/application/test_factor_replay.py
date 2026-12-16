from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest

from ai_trading_agent.application.factor_replay import (
    Session,
    Signal,
    Trial,
    evaluate,
    prepare_signal,
    settle,
)
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.technical import PriceBar
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.domain.service.factor_experiments import experimental_signals

ORIGIN = date(2025, 1, 1)
SYMBOLS = [f"6000{i:02}.SH" for i in range(12)]


def session(i, *, price=10, reference=10, locked=False):
    day = ORIGIN + timedelta(days=i)
    offset = 0 if locked else 1
    row = tuple(map(D, (price, price + offset, price - offset, price, reference, 1000, 50_000_000)))
    time = datetime(day.year, day.month, day.day, 7, tzinfo=UTC)
    return Session(day, time, dict.fromkeys(SYMBOLS, row))


def test_discovery_signals_have_explicit_directions_and_warmup():
    bars = [
        PriceBar(
            Instrument(SYMBOLS[0], Market.A_SHARE),
            ORIGIN + timedelta(days=i),
            D(i + 1),
            D(i + 2),
            D(i + 1),
            D(i + 2),
            D(100),
        )
        for i in range(21)
    ]
    assert not experimental_signals(bars[:-1])
    factors = experimental_signals(bars)
    assert factors["trend_efficiency"] == factors["volume_pressure"] == D(1)
    assert factors["downside_stability"] == 0
    assert factors["skip_week_momentum"] == D("7.5")


def test_gate_only_changes_eligibility_not_prices_or_signal_date():
    # A small alternating move keeps RSI and both moving averages neutral.
    history = [session(i, price=100 + i % 2, reference=100 + (i + 1) % 2) for i in range(60)]
    signal = prepare_signal(history, session(60), {})
    # Low volatility is the sole directional vote.
    assert not signal.top["old_gate"]
    assert len(signal.top["current_gate"]) == 3
    assert signal.top["quote_only"] == signal.top["rerank_only"]
    with pytest.raises(ValueError):
        prepare_signal(history, session(59), {})
    with pytest.raises(ValueError):
        settle(signal, [session(i) for i in range(60, 66)])
    regular = settle(signal, [session(i) for i in range(61, 67)])
    split = settle(
        signal, [session(61), *[session(i, price=5, reference=5) for i in range(62, 67)]]
    )
    assert regular.realized == split.realized
    assert D("-0.0021") < regular.realized[SYMBOLS[0]] < D("-0.0019")
    blocked = settle(signal, [session(i, locked=i == 61) for i in range(61, 67)])
    assert not blocked.realized and blocked.unfilled == set(SYMBOLS)
    marked = settle(signal, [session(i, locked=i == 66) for i in range(61, 67)])
    assert marked.marked == set(SYMBOLS)


def test_validation_returns_cannot_choose_the_mined_signal():
    trials = []
    for i in range(20):
        day = ORIGIN + timedelta(days=7 * i)
        scores = {
            s: {"volume_pressure": D(j), "trend_efficiency": -D(j)} for j, s in enumerate(SYMBOLS)
        }
        picks = tuple(SYMBOLS[:3])
        signal = Signal(
            day,
            12,
            scores,
            {"old_gate": picks, "current_gate": picks},
            tuple(SYMBOLS),
            dict.fromkeys(SYMBOLS, D(70)),
        )
        realized = {s: D(j) * (1 if i < 16 else -1) / 1000 for j, s in enumerate(SYMBOLS)}
        trials.append(Trial(signal, day + timedelta(days=6), realized, frozenset(), frozenset()))
    report = evaluate(trials, ORIGIN + timedelta(days=7 * 15 + 3))
    assert report["purged_periods"] == 1
    assert report["hypothesis"] == "volume_pressure"
    assert report["validation"]["factors"]["volume_pressure"]["mean_rank_ic"] == -1
    assert report["validation"]["periods"] == 4


def test_valuation_only_scenario_admits_a_single_support_but_not_a_tie():
    history = [session(i) for i in range(60)]
    # PE 10 is supportive. A PB of 2 is neutral, a PB of 6 is adverse.
    values = {symbol: (D(10), D(2), D(10)) for symbol in SYMBOLS}
    values[SYMBOLS[0]] = (D(10), D(6), D(10))
    signal = prepare_signal(history, session(60), values, valuation_only=True)
    assert signal.top["old_gate"] == ()
    assert len(signal.top["current_gate"]) == 3
    assert SYMBOLS[0] not in signal.admitted
    assert all(set(row) == {"book_to_price", "earnings_yield"} for row in signal.scores.values())
