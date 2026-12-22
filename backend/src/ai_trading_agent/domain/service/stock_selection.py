"""Deterministic cross-sectional research. Inputs contain no future returns or orders."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from statistics import mean

from ai_trading_agent.domain.ability.factors import percentile_scores
from ai_trading_agent.domain.aggregate.candidate import RankedCandidate
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import InstrumentType, Market

# A second valuation metric must not double the weight of valuation. Reversal is
# already signed by factor_analysis. News belongs to the research agent.
PRICE_FAMILIES = {
    "趋势": ("momentum_20d", "moving_average_trend"),
    "反转": ("short_reversal_5d", "rsi_14"),
    "低波动": ("volatility_20d",),
    "量能": ("relative_volume_20d",),
}
FAMILIES = {
    **PRICE_FAMILIES,
    "估值": ("earnings_yield", "book_to_price"),
    "质量": ("return_on_equity",),
}
LOWER_IS_BETTER = {"volatility_20d", "rsi_14"}
MIN_PEERS = 5
ZERO = Decimal(0)
HUNDRED = Decimal(100)
DEFAULT_FACTOR_WEIGHT = Decimal("0.10")
DEFAULT_SIZE_PENALTY = ZERO


def family_votes(directions: Mapping[str, str]) -> tuple[int, int]:
    """Equal family votes. Opposing signals in a family cancel, missing values abstain."""
    votes = [
        sum({"supportive": 1, "adverse": -1}.get(directions.get(key, ""), 0) for key in keys)
        for keys in FAMILIES.values()
    ]
    return sum(v > 0 for v in votes), sum(v < 0 for v in votes)


def entry_factor_ids(instrument: Instrument, requested: set[str] | None) -> tuple[str, ...]:
    """Fix the denominator before looking at which data sources responded."""
    # The current entry workflow collects company valuation and disclosed ROE
    # only for mainland equities. News is examined separately by the agent.
    mainland_stock = (
        instrument.market is Market.A_SHARE and instrument.instrument_type is InstrumentType.EQUITY
    )
    families = FAMILIES if mainland_stock else PRICE_FAMILIES
    return tuple(
        key for keys in families.values() for key in keys
        if requested is None or key in requested
    )


@dataclass(frozen=True, slots=True)
class SelectionScore:
    candidate: RankedCandidate
    original_rank: int
    score: Decimal
    groups: dict[str, Decimal]
    percentiles: dict[str, Decimal]
    weight: Decimal
    size_percentile: Decimal | None
    size_penalty: Decimal

    def explanation(self, rank: int) -> tuple[str, ...]:
        base = self.candidate.score
        parts = "、".join(f"{name} {value:.1f}" for name, value in self.groups.items())
        factors = (
            f"等权因子组（有效权重 {self.weight:.1%}） · {parts}"
            if parts
            else f"可比因子不足。每项至少需要 {MIN_PEERS} 只有效样本且数值有差异。"
        )
        size = (
            f"样本内总市值第 {self.size_percentile:.1f} 百分位，扣 {self.size_penalty:.2f} 分。"
            if self.size_percentile is not None
            else "可比总市值不足，跳过规模调整。"
        )
        return (
            f"行情第 {self.original_rank} 名（{base:.1f} 分）"
            f" → 复排第 {rank} 名（{self.score:.2f} 分）。",
            factors,
            size,
        )

    def audit(self, rank: int) -> dict[str, object]:
        obs = self.candidate.observation
        return {
            "version": "family_midrank_v1",
            "source": obs.source,
            "observed_at": obs.observed_at.isoformat(),
            "initial_rank": self.original_rank,
            "rank": rank,
            "initial_score": str(self.candidate.score),
            "factor_weight": str(self.weight),
            "groups": {k: str(v) for k, v in self.groups.items()},
            "percentiles": {k: str(v) for k, v in self.percentiles.items()},
            "size_percentile": None if self.size_percentile is None else str(self.size_percentile),
            "size_penalty": str(self.size_penalty),
        }


def _column(values: dict[str, Decimal], *, reverse: bool = False) -> dict[str, Decimal]:
    valid = {key: value for key, value in values.items() if value.is_finite()}
    if len(valid) < MIN_PEERS or len(set(valid.values())) < 2:
        return {}
    scores = percentile_scores(list(valid.values()))
    return {
        key: HUNDRED - scores[value] if reverse else scores[value] for key, value in valid.items()
    }


def comparable_screen(candidates: Sequence[RankedCandidate]) -> bool:
    keys = {
        (o.instrument.market, o.instrument.currency, o.source, o.observed_at.date())
        for o in (c.observation for c in candidates)
    }
    return len(keys) <= 1


def rank_stocks(
    candidates: Sequence[RankedCandidate],
    factors: Mapping[str, Mapping[str, Decimal]],
    *,
    factor_weight: Decimal = DEFAULT_FACTOR_WEIGHT,
    size_penalty: Decimal = DEFAULT_SIZE_PENALTY,
) -> list[SelectionScore]:
    """Rerank one comparable screen. Missing values never become zeros or votes."""
    if not ZERO <= factor_weight <= 1 or not ZERO <= size_penalty <= 10:
        raise ValueError("invalid stock selection parameters")
    observations = [item.observation for item in candidates]
    symbols = [item.instrument.symbol for item in observations]
    if len(set(symbols)) != len(symbols) or any(
        item.instrument.instrument_type is not InstrumentType.EQUITY for item in observations
    ):
        raise ValueError("stock screen requires unique equities")
    if not comparable_screen(candidates):
        raise ValueError("cannot mix market, currency, source or quote day")

    ranks: dict[str, dict[str, Decimal]] = defaultdict(dict)
    for keys in FAMILIES.values():
        for key in keys:
            column = {
                symbol: factors[symbol][key] for symbol in symbols if key in factors.get(symbol, {})
            }
            for symbol, value in _column(column, reverse=key in LOWER_IS_BETTER).items():
                ranks[symbol][key] = value
    sizes = _column(
        {
            o.instrument.symbol: cap
            for o in observations
            if (cap := o.total_market_cap) is not None and cap.is_finite() and cap > 0
        }
    )

    results = []
    for index, candidate in enumerate(candidates, start=1):
        symbol = candidate.observation.instrument.symbol
        raw = ranks[symbol]
        groups = {
            name: mean(raw[key] for key in keys if key in raw)
            for name, keys in FAMILIES.items()
            if any(key in raw for key in keys)
        }
        # Shrink sparse signals toward the market screen, never toward zero.
        weight = factor_weight * min(len(groups), 3) / 3
        score = candidate.score
        if groups:
            score += weight * (mean(groups.values()) - score)
        size = sizes.get(symbol)
        penalty = ZERO if size is None else size_penalty * max(ZERO, 1 - size / 20)
        score = max(ZERO, score - penalty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        results.append(SelectionScore(candidate, index, score, groups, raw, weight, size, penalty))
    return sorted(results, key=lambda item: (-item.score, item.original_rank))
