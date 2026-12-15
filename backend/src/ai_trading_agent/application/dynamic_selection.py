"""One public universe per market. Account filters and decisions are never cached."""

import asyncio
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from ai_trading_agent.application.candidates import CandidateScreen, rank_observations
from ai_trading_agent.application.market_scans import (
    MarketScanProvider,
    MarketScanRepository,
    PurgeExpiredMarketDataHandler,
    RunMarketScanHandler,
)
from ai_trading_agent.domain.aggregate.candidate import CandidateObservation
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.market_scan import MarketScanRun, MarketSnapshot
from ai_trading_agent.domain.enums.candidates import CandidateRanking
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.domain.service.market_universe import (
    SCOPE_LABELS,
    SHORTLIST_LIMIT,
    StockUniverse,
    build_universe,
    valid_quote,
)


class BatchQuotes(Protocol):
    name: str

    async def candidate_quotes(
        self, instruments: list[Instrument]
    ) -> list[CandidateObservation]: ...


class PoolUnavailable(RuntimeError):
    """Safe message for account records and the read-only preview."""


class DynamicSelection:
    def __init__(
        self,
        repository: MarketScanRepository,
        scanner: Callable[[Market], MarketScanProvider],
        providers: Callable[[Market], Sequence[BatchQuotes]],
        latest_close: Callable[[Market, datetime], date],
        is_open: Callable[[Market, datetime], bool],
    ):
        self.repository = repository
        self.scanner = scanner
        self.providers = providers
        self.latest_close = latest_close
        self.is_open = is_open
        self._locks = {market: asyncio.Lock() for market in Market}
        self._pool: dict[Market, tuple[date, StockUniverse]] = {}
        self._retry_at: dict[Market, datetime] = {}
        self._quotes: dict[tuple, tuple[datetime, list[CandidateObservation]]] = {}
        self._quote_locks = {market: asyncio.Lock() for market in Market}

    async def _scan(self, market: Market) -> MarketScanRun:
        try:
            provider = self.scanner(market)
            run = await asyncio.wait_for(
                RunMarketScanHandler(provider, self.repository).handle(market), timeout=110
            )
            if run.status == "completed":
                self._pool.pop(market, None)
                self._retry_at.pop(market, None)
            await PurgeExpiredMarketDataHandler(self.repository).handle()
            return run
        except Exception as error:
            raise PoolUnavailable("全市场扫描未完成，请检查数据源连接与权限。") from error

    async def refresh(self, market: Market) -> MarketScanRun:
        if market is Market.FUND:
            raise ValueError("场外基金不参与股票池扫描。")
        async with self._locks[market]:
            return await self._scan(market)

    async def _read(self, run: MarketScanRun, cutoff: date, now: datetime) -> StockUniverse:
        rows = await self.repository.snapshots(run)
        return build_universe(run, rows, latest_close=cutoff, now=now)

    async def universe(self, market: Market) -> StockUniverse:
        if market is Market.FUND:
            raise ValueError("场外基金不参与股票池扫描。")
        async with self._locks[market]:
            now = datetime.now(UTC)
            cutoff = self.latest_close(market, now)
            cached = self._pool.get(market)
            since = now - timedelta(days=7)
            if cached and cached[0] == cutoff and cached[1].run.completed_at >= since:
                return cached[1]
            if self._retry_at.get(market, now) > now:
                raise PoolUnavailable("全市场数据尚未就绪，稍后自动补扫。")
            previous = await self.repository.latest_completed(market, since)
            if previous:
                try:
                    pool = await self._read(previous, cutoff, now)
                except ValueError:
                    pass
                else:
                    self._pool[market] = (cutoff, pool)
                    return pool
            # Retry on a later cycle instead of one scan per account during an outage.
            self._retry_at[market] = now + timedelta(minutes=5)
            run = await self._scan(market)
            if run.status != "completed":
                raise PoolUnavailable(run.error_message or "全市场数据暂不可用。")
            try:
                pool = await self._read(run, cutoff, datetime.now(UTC))
            except ValueError as error:
                self._retry_at[market] = datetime.now(UTC) + timedelta(minutes=5)
                raise PoolUnavailable(str(error)) from error
            self._pool[market] = (cutoff, pool)
            return pool

    async def _fetch(self, market: Market, rows: Sequence[MarketSnapshot]):
        instruments = [s.instrument for s in rows]
        names = {s.instrument: s.name for s in rows}
        gate = asyncio.Semaphore(2)

        async def batch(provider, items):
            async with gate:
                try:
                    return await asyncio.wait_for(provider.candidate_quotes(items), timeout=12)
                except Exception:
                    return []

        # Keep turnover units and time semantics homogeneous across the ranking.
        best = []
        for provider in self.providers(market):
            groups = await asyncio.gather(
                *(batch(provider, instruments[i : i + 50]) for i in range(0, len(instruments), 50))
            )
            now = datetime.now(UTC)
            found = {
                item.instrument: replace(item, name=names[item.instrument])
                for group in groups
                for item in group
                if item.instrument in names and valid_quote(item, now)
            }
            if len(found) > len(best):
                best = list(found.values())
            if len(best) >= 0.8 * len(rows):
                break
        return best

    async def _prices(self, pool, rows, refresh):
        market = pool.run.market
        async with self._quote_locks[market]:
            now = datetime.now(UTC)
            slot = int(now.timestamp()) // 600
            key = (slot, pool.run.run_id, tuple(s.instrument.symbol for s in rows))
            self._quotes = {k: v for k, v in self._quotes.items() if k[0] == slot}
            if not refresh and key in self._quotes:
                stamp, cached = self._quotes[key]
                if cached or now - stamp < timedelta(seconds=60):
                    return stamp, [q for q in cached if valid_quote(q, now)]
            try:
                quotes = await asyncio.wait_for(self._fetch(market, rows), timeout=70)
            except TimeoutError:
                quotes = []
            if len(self._quotes) >= 32:
                self._quotes.pop(next(iter(self._quotes)))
            self._quotes[key] = (datetime.now(UTC), quotes)
            return self._quotes[key]

    async def screen(
        self,
        market: Market,
        ranking: CandidateRanking,
        *,
        scope: str = "market",
        allowed: Collection[str] | None = None,
        excluded: Collection[str] = (),
        limit: int = 10,
        refresh: bool = False,
    ) -> tuple[CandidateScreen, datetime]:
        if scope not in SCOPE_LABELS or not 1 <= limit <= SHORTLIST_LIMIT:
            raise ValueError("股票范围或候选数量无效。")
        label = SCOPE_LABELS[scope]
        if scope != "market" and not allowed:
            return CandidateScreen((), 0, f"{label}为空，未扩大选股范围。"), datetime.now(UTC)
        pool = await self.universe(market)
        rows = pool.shortlist(allowed)
        run = pool.run
        info = (
            f"{label} · {pool.session} · {run.source} · 名单 {run.universe_size} 只，"
            f"有效快照 {pool.observed_count} 只，基础过滤后 {len(pool.eligible)} 只，"
            f"入池 {len(rows)} 只"
        )
        if not rows:
            return CandidateScreen(
                (), run.universe_size, info + "，范围内没有合格股票。"
            ), datetime.now(UTC)
        now = datetime.now(UTC)
        # A response timestamp on an overnight snapshot is not a new trade.
        if not self.is_open(market, now) and not self.is_open(market, now - timedelta(minutes=30)):
            return CandidateScreen(
                (), run.universe_size, info + "。当前休市且已超出报价时效，开市后再筛选。"
            ), now
        stamp, quotes = await self._prices(pool, rows, refresh)
        info += f"，有效报价 {len(quotes)} 只"
        if len(quotes) * 2 < len(rows):
            return CandidateScreen(
                (), run.universe_size, info + "。报价覆盖不足一半，暂缓新买入。"
            ), stamp
        valid = [q for q in quotes if q.instrument.symbol not in excluded]
        ranked = rank_observations(valid, ranking)[:SHORTLIST_LIMIT]
        info += f"（{quotes[0].source}），盘中入围 {len(ranked)} 只。"
        return CandidateScreen(tuple(ranked[:limit]), run.universe_size, info), stamp
