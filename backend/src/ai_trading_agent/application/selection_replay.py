"""Offline, paired evaluation of stock ranking only. No account, model or provider I/O."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from math import sqrt
from statistics import mean, stdev

from ai_trading_agent.application.candidates import rank_quotes
from ai_trading_agent.domain.ability.factors import FactorReturnPair, calculate_factor_diagnostics
from ai_trading_agent.domain.aggregate.market import Quote
from ai_trading_agent.domain.aggregate.technical import PriceBar
from ai_trading_agent.domain.enums.candidates import CandidateRanking
from ai_trading_agent.domain.service.factor_analysis import analyze_builtin_factors
from ai_trading_agent.domain.service.simulated_execution import estimate_simulated_execution
from ai_trading_agent.domain.service.stock_selection import DEFAULT_FACTOR_WEIGHT, rank_stocks


def _screen(histories: dict[str, Sequence[PriceBar]], weight: Decimal):
    """Receives only data observable by the signal close."""
    quotes = []
    for bars in histories.values():
        bar = bars[-1]
        quotes.append(
            Quote(
                bar.instrument,
                bar.close_price,
                datetime.combine(bar.session_date, time(16), tzinfo=UTC),
                "daily_replay",
                high_price=bar.high_price,
                low_price=bar.low_price,
                previous_close=bars[-2].close_price,
                volume=bar.volume,
            )
        )
    top = rank_quotes(quotes, CandidateRanking.BALANCED_ENTRY).candidates
    factors = {}
    for candidate in top:
        item = candidate.observation
        analysis = analyze_builtin_factors(
            item.instrument,
            tuple(histories[item.instrument.symbol]),
            technical_source=item.source,
            observed_at=item.observed_at,
        )
        factors[item.instrument.symbol] = {
            f.identifier: f.value for f in analysis.observations if f.value is not None
        }
    return rank_stocks(top, factors, factor_weight=weight)


def _net_return(entry: PriceBar, exit_bar: PriceBar) -> Decimal:
    buy = estimate_simulated_execution(
        side="buy", reference_price=entry.open_price, quantity=Decimal(1)
    )
    sell = estimate_simulated_execution(
        side="sell", reference_price=exit_bar.open_price, quantity=Decimal(1)
    )
    return sell.cash_proceeds / buy.cash_required - 1


def _metrics(returns: list[float], days: int) -> dict[str, float | None]:
    peak = equity = 1.0
    drawdown = 0.0
    for value in returns:
        equity *= 1 + value
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
    scale = sqrt(252 / days)
    std = stdev(returns) if len(returns) > 1 else None
    return {
        "net_return": equity - 1,
        "annualized_volatility": None if std is None else std * scale,
        "sharpe_rf_zero": mean(returns) / std * scale if std else None,
        "period_end_drawdown": drawdown,
    }


def replay_selection(
    bars: Sequence[PriceBar],
    *,
    start: date,
    end: date,
    days: int = 5,
    weight: Decimal = DEFAULT_FACTOR_WEIGHT,
) -> dict[str, object]:
    """Top three equal notional sleeves, next-open entry, non-overlapping holding periods."""
    histories: dict[str, list[PriceBar]] = defaultdict(list)
    if days < 1 or start > end:
        raise ValueError("invalid horizon or date range")
    for bar in sorted(bars, key=lambda b: b.session_date):
        if bar.session_date > end:
            continue
        if min(bar.open_price, bar.close_price, bar.volume) <= 0:
            raise ValueError("non-tradable input, check suspensions and price quality")
        histories[bar.instrument.symbol].append(bar)
    if len(histories) < 5:
        raise ValueError("at least five stocks are required")
    dates = [bar.session_date for bar in next(iter(histories.values()))]
    if len(set(dates)) != len(dates) or any(
        [bar.session_date for bar in series] != dates
        or any(b.instrument != series[0].instrument for b in series)
        for series in histories.values()
    ):
        raise ValueError("provide aligned, unique trading dates and stable identifiers")
    first = next((i for i, day in enumerate(dates) if day >= start and i >= 59), len(dates))
    baseline, enhanced = [], []
    changed = 0
    pairs: dict[str, list[FactorReturnPair]] = defaultdict(list)
    for i in range(first, len(dates) - days - 1, days):
        ranked = _screen({k: v[i - 59 : i + 1] for k, v in histories.items()}, weight)
        realized = {}
        for row in ranked:
            instrument = row.candidate.observation.instrument
            symbol = instrument.symbol
            series = histories[symbol]
            realized[symbol] = _net_return(series[i + 1], series[i + 1 + days])
            signals = {"baseline": row.candidate.score, "enhanced": row.score, **row.percentiles}
            for name, value in signals.items():
                pairs[name].append(
                    FactorReturnPair(
                        instrument, dates[i], dates[i + days + 1], value, realized[symbol]
                    )
                )
        old = [r.candidate.observation.instrument.symbol for r in ranked if r.original_rank <= 3]
        new = [r.candidate.observation.instrument.symbol for r in ranked[:3]]
        changed += set(old) != set(new)
        baseline.append(float(mean(realized[s] for s in old)))
        enhanced.append(float(mean(realized[s] for s in new)))
    if not baseline:
        raise ValueError("need 60 warmup sessions and one complete holding period")
    diagnostics = {}
    for key, values in pairs.items():
        result = calculate_factor_diagnostics(tuple(values))
        ic = result.information_coefficient
        diagnostics[key] = {
            "periods": len(result.daily_ic),
            "mean_rank_ic": float(ic) if ic is not None else None,
        }
    return {
        "stocks": len(histories),
        "first_signal": str(dates[first]),
        "last_exit": str(dates[first + len(baseline) * days + 1]),
        "periods": len(baseline),
        "changed_top3": changed,
        "holding_sessions": days,
        "factor_weight": str(weight),
        "baseline": _metrics(baseline, days),
        "enhanced": _metrics(enhanced, days),
        "oriented_ic": diagnostics,
    }
