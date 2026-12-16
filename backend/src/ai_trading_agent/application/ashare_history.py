"""Shared completed A-share history for research, paper trades and charts."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from weakref import WeakValueDictionary

from ai_trading_agent.application.technical import HistoricalBarsProvider
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.technical import PriceBar
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.domain.service.daily_history import completed_bars


@dataclass(frozen=True, slots=True)
class DailyWindow:
    source: str
    fetched_at: datetime
    bars: tuple[PriceBar, ...]


class AdjustedHistoryCache(Protocol):
    """Only front-adjusted completed bars. Raw closes use the valuation repository."""

    async def get(self, instrument: Instrument) -> DailyWindow | None: ...
    async def save(self, instrument: Instrument, window: DailyWindow) -> None: ...


_locks: WeakValueDictionary = WeakValueDictionary()
CACHE_RETENTION = timedelta(days=7)


class AshareDailyHistory:
    """One request-scoped provider. Separate instances share a local cache and lock."""

    def __init__(
        self,
        primary: Callable[[], HistoricalBarsProvider],
        backup: Callable[[], HistoricalBarsProvider],
        *,
        sessions: tuple[date, ...],
        provisional: date | None,
        cache: AdjustedHistoryCache | None,
        live_chart: bool = False,
        timeout: float = 7.0,
    ) -> None:
        self._primary = primary
        self._backup = backup
        self._sessions = sessions
        self._provisional = provisional
        self._cache = cache
        self._live_chart = live_chart and provisional is not None
        self._timeout = timeout
        self.name = "ashare_daily"

    async def get_daily_bars(self, instrument: Instrument, limit: int) -> tuple[PriceBar, ...]:
        if (
            instrument.market is not Market.A_SHARE
            or instrument.instrument_type is not InstrumentType.EQUITY
        ):
            raise ValueError("A-share daily history requires a mainland equity")
        if not 1 <= limit <= 1200:
            raise ValueError("invalid daily window size")
        # Recheck the cache after another account completes the same request.
        key = (asyncio.get_running_loop(), instrument, self._cache is not None)
        lock = _locks.setdefault(key, asyncio.Lock())
        async with lock:
            return await self._load(instrument, limit)

    async def _read_cache(self, instrument: Instrument, limit: int) -> DailyWindow | None:
        if self._cache is None:
            return None
        try:
            entry = await self._cache.get(instrument)
            if entry is None:
                return None
            if not timedelta(0) <= datetime.now(UTC) - entry.fetched_at < CACHE_RETENTION:
                return None
            bars = completed_bars(entry.bars, instrument, self._sessions, limit)
            return DailyWindow(entry.source + ":cached", entry.fetched_at, bars)
        except Exception:
            # An unreadable local cache should not disable either upstream.
            return None

    async def _load(self, instrument: Instrument, limit: int) -> tuple[PriceBar, ...]:
        cached = await self._read_cache(instrument, limit)
        if cached and len(cached.bars) == limit and not self._live_chart:
            self.name = cached.source
            return cached.bars

        best = cached
        live = None
        for is_primary, factory in ((True, self._primary), (False, self._backup)):
            if not is_primary and cached and len(cached.bars) == limit:
                break
            try:
                provider = factory()
                # Allow room for today's provisional candle on the primary feed.
                extra = int(is_primary and self._provisional is not None)
                rows = await asyncio.wait_for(
                    provider.get_daily_bars(instrument, limit + extra), self._timeout
                )
                bars = completed_bars(
                    rows, instrument, self._sessions, limit, provisional=self._provisional
                )
                if is_primary:
                    # A gap may be a suspension. Ask Tushare before trusting a
                    # discontinuous primary window, never synthesize missing closes.
                    # Keep only the contiguous suffix if the backup is offline.
                    for offset, bar in enumerate(reversed(bars), 1):
                        if bar.session_date != self._sessions[-offset]:
                            bars = bars[1 - offset :]
                            break
                if best is None or len(bars) >= len(best.bars):
                    best = DailyWindow(provider.name, datetime.now(UTC), bars)
                    live = rows[-1] if rows[-1].session_date == self._provisional else None
                if len(bars) == limit:
                    break
            except Exception:
                continue
        if best is None:
            raise RuntimeError("同花顺和 Tushare 均未提供通过校验的最新已收盘日线。")
        self.name = best.source
        if self._cache and best is not cached and len(best.bars) == limit:
            try:
                await self._cache.save(instrument, best)
            except Exception:
                pass  # A read-only filesystem must not turn valid data into a gap.
        if self._live_chart and live and live.low_price > 0 and live.volume > 0:
            return (*best.bars, live)[-limit:]
        return best.bars
