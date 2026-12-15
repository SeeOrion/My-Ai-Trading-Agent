"""Stock universe rules. A scan selects symbols, never the price for a trade."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from ai_trading_agent.domain.ability.factors import percentile_scores
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation
from ai_trading_agent.domain.aggregate.market_scan import MarketScanRun, MarketSnapshot
from ai_trading_agent.domain.enums.market import InstrumentType, Market

POOL_LIMIT = 300
SHORTLIST_LIMIT = 30
MIN_TURNOVER = {
    Market.A_SHARE: 20_000_000,
    Market.HONG_KONG: 5_000_000,
    Market.UNITED_STATES: 5_000_000,
}
SCOPE_LABELS = {"market": "动态全市场", "watchlist": "自选股", "custom": "指定股票池"}


def market_date(market: Market, moment: datetime) -> date:
    zone = "America/New_York" if market is Market.UNITED_STATES else "Asia/Shanghai"
    return moment.astimezone(ZoneInfo(zone)).date()


def risk_name(market: Market, name: str) -> bool:
    if market is not Market.A_SHARE:
        return False
    compact = "".join(name.upper().split()).replace("＊", "*")
    return compact.startswith(("ST", "*ST", "SST", "S*ST", "退市")) or compact.endswith("退")


def valid_quote(row: CandidateObservation, now: datetime) -> bool:
    return (
        timedelta(0) <= now - row.observed_at <= timedelta(minutes=30)
        and row.last_price > 0
        and row.turnover is not None
        and row.turnover > 0
        and row.change_percent is not None
        and row.low_price is not None
        and row.high_price is not None
        and 0 < row.low_price <= row.last_price <= row.high_price
        and row.high_price > row.low_price
        and not risk_name(row.instrument.market, row.name)
    )


@dataclass(frozen=True, slots=True)
class StockUniverse:
    run: MarketScanRun
    session: date
    eligible: tuple[MarketSnapshot, ...]
    observed_count: int

    def shortlist(self, allowed: Collection[str] | None) -> tuple[MarketSnapshot, ...]:
        if allowed is None:
            return self.eligible[:POOL_LIMIT]
        return tuple(s for s in self.eligible if s.instrument.symbol in allowed)[:POOL_LIMIT]


def build_universe(
    run: MarketScanRun,
    snapshots: Sequence[MarketSnapshot],
    *,
    latest_close: date,
    now: datetime,
) -> StockUniverse:
    """Rank cross-sectionally with neutral missing valuations and stable ties."""
    market = run.market
    latest_date = latest_close if market is Market.A_SHARE else market_date(market, now)
    unique = {}
    for row in snapshots:
        inst = row.instrument
        if (
            inst.market != market
            or inst.instrument_type is not InstrumentType.EQUITY
            or row.observed_at > now
            or not latest_close <= market_date(market, row.observed_at) <= latest_date
        ):
            continue
        previous = unique.get(inst.symbol)
        if previous is None or row.observed_at > previous.observed_at:
            unique[inst.symbol] = row
    # Reject a stale or truncated feed instead of treating a handful of names as a market.
    if not unique or len(unique) * 2 < run.universe_size:
        raise ValueError("市场快照过期或覆盖不到一半，等待全市场数据更新。")
    rows = [
        s
        for s in unique.values()
        if s.last_price > 0
        and s.previous_close
        and s.previous_close > 0
        and s.volume
        and s.volume > 0
        and s.turnover
        and s.turnover >= MIN_TURNOVER[market]
        and s.low_price
        and s.high_price
        and s.low_price <= s.last_price <= s.high_price
        and s.low_price < s.high_price
        and not risk_name(market, s.name)
        and s.name.lower() not in {"nan", "none", s.instrument.symbol.lower()}
    ]
    activity = percentile_scores([s.turnover for s in rows])
    pe = percentile_scores(
        [s.price_to_earnings for s in rows if s.price_to_earnings and s.price_to_earnings > 0]
    )
    pb = percentile_scores(
        [s.price_to_book for s in rows if s.price_to_book and s.price_to_book > 0]
    )

    def score(s: MarketSnapshot) -> Decimal:
        location = (s.last_price - s.low_price) / (s.high_price - s.low_price)
        balance = max(Decimal(0), 100 - 200 * abs(location - Decimal("0.65")))
        value = 100 - (pe.get(s.price_to_earnings, 50) + pb.get(s.price_to_book, 50)) / Decimal(2)
        return (55 * activity[s.turnover] + 25 * balance + 20 * value) / 100

    rows.sort(key=lambda item: (-score(item), item.instrument.symbol))
    session = max(market_date(market, s.observed_at) for s in unique.values())
    return StockUniverse(run, session, tuple(rows), len(unique))
