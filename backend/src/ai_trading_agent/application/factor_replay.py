"""A-share entry-screen experiment, kept outside the live workflow."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from random import Random
from statistics import mean
from uuid import UUID

from ai_trading_agent.application.candidates import rank_observations
from ai_trading_agent.application.selection_replay import _metrics, _net_return
from ai_trading_agent.domain.ability.factors import (
    FactorReturnPair,
    calculate_factor_diagnostics,
    percentile_scores,
)
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.market_scan import MarketScanRun, MarketSnapshot
from ai_trading_agent.domain.aggregate.technical import PriceBar
from ai_trading_agent.domain.enums.candidates import CandidateRanking
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.domain.service.factor_analysis import analyze_builtin_factors
from ai_trading_agent.domain.service.factor_experiments import HYPOTHESES, experimental_signals
from ai_trading_agent.domain.service.market_universe import build_universe, valid_quote
from ai_trading_agent.domain.service.stock_selection import LOWER_IS_BETTER, rank_stocks

HORIZON = 5
SLOTS = 3


@dataclass(frozen=True, slots=True)
class Session:
    day: date
    at: datetime
    # Raw open, high, low, close, ex-rights reference close, volume, turnover in CNY.
    prices: dict[str, tuple[Decimal, ...]]


@dataclass(frozen=True, slots=True)
class Signal:
    day: date
    universe_size: int
    scores: dict[str, dict[str, Decimal]]
    top: dict[str, tuple[str, ...]]
    admitted: tuple[str, ...]
    base_scores: dict[str, Decimal]


def _adjusted(instrument, sessions):
    """Chain adjustment only across the supplied window, without future prices."""
    history = []
    for session in sessions:
        row = session.prices.get(instrument.symbol)
        if not row:
            continue
        opening, high, low, close, reference, volume, _ = row
        factor = history[-1].close_price / reference if history else Decimal(1)
        history.append(
            PriceBar(
                instrument,
                session.day,
                opening * factor,
                high * factor,
                low * factor,
                close * factor,
                volume,
            )
        )
    return history


def prepare_signal(
    past: list[Session],
    today: Session,
    values: dict,
    *,
    valuation_only: bool = False,
) -> Signal:
    """Use T-1 snapshots for the daily pool and T close as a proxy for intraday quotes."""
    if (
        len(past) != 60
        or past[-1].day >= today.day
        or any(a.day >= b.day for a, b in zip(past[:-1], past[1:], strict=True))
    ):
        raise ValueError("expected 60 completed prior sessions")
    previous = past[-1]
    snapshots = []
    for symbol, (opening, high, low, close, ref, vol, amount) in previous.prices.items():
        pe, pb, _ = values.get(symbol, (None, None, None))
        snapshots.append(
            MarketSnapshot(
                Instrument(symbol, Market.A_SHARE),
                f"历史代码 {symbol}",
                previous.at,
                "daily",
                close,
                ref,
                opening,
                high,
                low,
                vol,
                amount,
                price_to_earnings=pe,
                price_to_book=pb,
            )
        )
    run = MarketScanRun(
        UUID(int=0),
        Market.A_SHARE,
        "daily",
        "completed",
        previous.at,
        previous.at,
        len(snapshots),
        len(snapshots),
    )
    pool = build_universe(run, snapshots, latest_close=previous.day, now=today.at)
    quotes, scores, votes, observed = [], {}, {}, {}
    for snapshot in pool.shortlist(None):
        instrument = snapshot.instrument
        symbol = instrument.symbol
        if symbol not in today.prices:
            continue
        _, high, low, close, ref, _, amount = today.prices[symbol]
        quote = CandidateObservation(
            instrument, symbol, close, (close / ref - 1) * 100, amount, high, low, today.at, "daily"
        )
        if not valid_quote(quote, today.at):
            continue
        quotes.append(quote)
        bars = [] if valuation_only else _adjusted(instrument, past)
        _, pb, pe_ttm = values.get(symbol, (None, None, None))
        analysis = analyze_builtin_factors(
            instrument,
            tuple(bars),
            technical_source="daily",
            pe_ttm=pe_ttm,
            pb_mrq=pb,
            financial_source="daily_basic",
            observed_at=previous.at,
        )
        scores[symbol] = {
            f.identifier: f.value for f in analysis.observations if f.value is not None
        }
        observed[symbol] = analysis.available_count
        scores[symbol].update(experimental_signals(bars))
        votes[symbol] = (analysis.supportive_count, analysis.adverse_count)
    if len(quotes) * 2 < len(pool.shortlist(None)) or len(quotes) < 10:
        raise ValueError(f"insufficient quotes on {today.day}")
    top = rank_observations(quotes, CandidateRanking.BALANCED_ENTRY)[:10]
    ranked = rank_stocks(top, scores)
    base_scores = {r.candidate.observation.instrument.symbol: r.score for r in ranked}
    # Replicate just the two factor-direction policies. No agent, capital or orders.
    admitted = tuple(k for k in base_scores if votes[k][1] == 0 or votes[k][0] > votes[k][1])
    legacy = tuple(k for k in admitted if votes[k][0] >= 2 or not observed[k])
    choices = {
        "quote_only": tuple(c.observation.instrument.symbol for c in top[:SLOTS]),
        "rerank_only": tuple(base_scores)[:SLOTS],
        "old_gate": legacy[:SLOTS],
        "current_gate": admitted[:SLOTS],
    }
    return Signal(today.day, len(snapshots), scores, choices, admitted, base_scores)


@dataclass(frozen=True)
class Trial:
    signal: Signal
    exit_date: date
    realized: dict[str, Decimal]
    unfilled: frozenset[str]
    marked: frozenset[str]


def settle(signal: Signal, future: list[Session]) -> Trial:
    if (
        len(future) != HORIZON + 1
        or not all(a.day < b.day for a, b in zip(future, future[1:], strict=False))
        or future[0].day <= signal.day
    ):
        raise ValueError("forward prices must be strictly after the signal")
    realized, unfilled, marked = {}, set(), set()
    for symbol in signal.scores:
        bars = _adjusted(Instrument(symbol, Market.A_SHARE), future)
        if (
            not bars
            or bars[0].session_date != future[0].day
            or bars[0].high_price == bars[0].low_price
        ):
            unfilled.add(symbol)
            continue
        exit_bar = bars[-1]
        if exit_bar.session_date != future[-1].day or exit_bar.high_price == exit_bar.low_price:
            # Price a locked position at its last observable close, never discard it.
            marked.add(symbol)
            exit_bar = replace(exit_bar, open_price=exit_bar.close_price)
        realized[symbol] = _net_return(bars[0], exit_bar)
    return Trial(signal, future[-1].day, realized, frozenset(unfilled), frozenset(marked))


def _interval(sequence: list[float]) -> list[float] | None:
    """Descriptive circular block bootstrap of mean IC; no multiple-test adjustment."""
    n = len(sequence)
    if n < 10:
        return None
    rng = Random(2701)
    values = []
    for _ in range(2000):
        sample = []
        while len(sample) < n:
            first = rng.randrange(n)
            sample.extend(sequence[(first + i) % n] for i in range(3))
        values.append(sum(sample[:n]) / n)
    values.sort()
    return [values[49], values[1949]]


def factor_table(trials: list[Trial]):
    pairs = defaultdict(list)
    for trial in trials:
        for symbol, realized in trial.realized.items():
            for key, value in trial.signal.scores[symbol].items():
                pairs[key].append(
                    FactorReturnPair(
                        Instrument(symbol, Market.A_SHARE),
                        trial.signal.day,
                        trial.exit_date,
                        -value if key in LOWER_IS_BETTER else value,
                        realized,
                    )
                )
    result = {}
    for key, data in pairs.items():
        diagnostics = calculate_factor_diagnostics(tuple(data))
        ic = [float(x) for _, x in diagnostics.daily_ic]
        if ic:
            result[key] = {
                "n": len(data),
                "periods": len(ic),
                "mean_rank_ic": mean(ic),
                "positive_share": sum(x > 0 for x in ic) / len(ic),
                "mean_ic_interval": _interval(ic),
            }
    return result


def _tilted(signal: Signal, winner: str):
    observed = {
        k: signal.scores[k][winner] for k in signal.base_scores if winner in signal.scores[k]
    }
    ranks = percentile_scores(list(observed.values()))

    def score(k):
        pct = ranks[observed[k]] if k in observed else signal.base_scores[k]
        return (9 * signal.base_scores[k] + pct) / 10

    return tuple(sorted(signal.admitted, key=score, reverse=True)[:SLOTS])


def _performance(trials, winner):
    returns, filled, marked, changes = defaultdict(list), defaultdict(int), defaultdict(int), 0
    for trial in trials:
        choices = dict(trial.signal.top)
        if winner:
            choices["experimental"] = _tilted(trial.signal, winner)
        changes += set(choices["old_gate"]) != set(choices["current_gate"])
        for key, symbols in choices.items():
            filled[key] += len(set(symbols) - trial.unfilled)
            marked[key] += len(set(symbols) & trial.marked)
            returns[key].append(float(sum(trial.realized.get(s, 0) for s in symbols) / SLOTS))
    return {
        "first_signal": str(trials[0].signal.day),
        "last_exit": str(trials[-1].exit_date),
        "periods": len(trials),
        "changed_gate_periods": changes,
        "min_universe": min(t.signal.universe_size for t in trials),
        "max_universe": max(t.signal.universe_size for t in trials),
        "eligible_symbols": len({s for t in trials for s in t.signal.scores}),
        "scheduled_exits": [str(t.exit_date) for t in trials],
        "period_returns": dict(returns),
        "strategies": {
            k: {**_metrics(v, HORIZON), "filled": filled[k], "marked": marked[k]}
            for k, v in returns.items()
        },
    }


def evaluate(trials: list[Trial], split: date):
    if any(t.exit_date <= t.signal.day for t in trials) or any(
        a.signal.day >= b.signal.day or a.exit_date >= b.exit_date
        for a, b in zip(trials, trials[1:], strict=False)
    ):
        raise ValueError("expected chronological trials")
    train = [t for t in trials if t.exit_date < split]
    validation = [t for t in trials if t.signal.day >= split]
    if not train or not validation:
        raise ValueError("need both discovery and validation periods")
    research = factor_table(train)
    # Freeze one signal from the discovery period only. Do not refit on validation.
    eligible = [
        key
        for key in HYPOTHESES
        if key in research and research[key]["periods"] >= 15 and research[key]["mean_rank_ic"] > 0
    ]
    winner = max(eligible, key=lambda k: research[k]["mean_rank_ic"], default=None)
    return {
        "hypothesis": winner,
        "split": str(split),
        "purged_periods": len(trials) - len(train) - len(validation),
        "discovery": {**_performance(train, winner), "factors": research},
        "validation": {**_performance(validation, winner), "factors": factor_table(validation)},
    }
