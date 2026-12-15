"""Tushare end-of-day full A-share scanner using daily and daily_basic."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.market_scan import MarketScanBatch, MarketSnapshot
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.infrastructure.config.providers import TushareSettings
from ai_trading_agent.infrastructure.market_data.exchange_calendar import ExchangeTradingCalendar
from ai_trading_agent.infrastructure.rpc.tushare_market import TushareProviderError, _market_close


class TushareMarketScanner:
    """Read one completed A-share trading day and its daily valuation fields."""

    name = "tushare_daily_basic"

    def __init__(self, settings: TushareSettings) -> None:
        self._settings = settings

    async def scan_market(self, market: Market) -> MarketScanBatch:
        if market is not Market.A_SHARE:
            raise TushareProviderError("Tushare full-market scanner only supports A shares")
        return await asyncio.to_thread(self._scan_market_sync)

    def _scan_market_sync(self) -> MarketScanBatch:
        try:
            import tushare as ts
        except ImportError as error:  # pragma: no cover - deployment guard
            raise TushareProviderError("Tushare SDK is not installed") from error
        client = ts.pro_api(self._settings.token, timeout=10)
        try:
            basics = _pages(
                client.stock_basic,
                exchange="",
                list_status="L",
                fields="ts_code,name",
            )
        except Exception as error:
            raise TushareProviderError("stock universe query failed") from error
        if not basics:
            raise TushareProviderError("no listed A-share securities returned")
        daily, valuations, trade_date = self._latest_completed_day(client)
        names = {str(row["ts_code"]): str(row["name"]) for row in basics}
        valuation_rows = {
            str(row["ts_code"]): row for row in valuations if str(row["trade_date"]) == trade_date
        }
        snapshots: list[MarketSnapshot] = []
        for row in daily:
            try:
                code = str(row["ts_code"])
                if code not in names or str(row["trade_date"]) != trade_date:
                    continue
                last_price = _decimal(row["close"], "close")
                previous_close = _decimal(row["pre_close"], "pre_close")
                valuation = valuation_rows.get(code)
                snapshots.append(
                    MarketSnapshot(
                        instrument=Instrument(code, Market.A_SHARE),
                        name=names[code],
                        observed_at=_market_close(trade_date),
                        source=self.name if valuation is not None else "tushare_daily",
                        last_price=last_price,
                        previous_close=previous_close,
                        open_price=_decimal(row["open"], "open"),
                        high_price=_decimal(row["high"], "high"),
                        low_price=_decimal(row["low"], "low"),
                        volume=_decimal(row["vol"], "vol"),
                        turnover=_decimal(row["amount"], "amount") * Decimal("1000"),
                        change_percent=_optional_decimal(row.get("pct_chg"), "pct_chg"),
                        price_to_earnings=_optional_decimal(
                            None if valuation is None else valuation.get("pe"), "pe"
                        ),
                        price_to_book=_optional_decimal(
                            None if valuation is None else valuation.get("pb"), "pb"
                        ),
                    )
                )
            except (ValueError, TushareProviderError):
                continue
        return MarketScanBatch(
            market=Market.A_SHARE,
            source=self.name if valuations else "tushare_daily",
            universe_size=len(names),
            snapshots=tuple(snapshots),
        )

    @staticmethod
    def _latest_completed_day(client):
        # Waiting for today's close must not append another copy of yesterday's
        # entire market on every retry. Holidays use the exchange calendar.
        session = ExchangeTradingCalendar().latest_completed_session(
            Market.A_SHARE, datetime.now(UTC)
        )
        trade_date = session.strftime("%Y%m%d")
        daily = _pages(
            client.daily,
            trade_date=trade_date,
            fields="ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount",
        )
        if not daily:
            raise TushareProviderError("latest completed session not published")
        try:
            valuations = _pages(
                client.daily_basic,
                trade_date=trade_date,
                fields="ts_code,trade_date,pe,pb",
            )
        except Exception:
            # Valuation permission must not make the price universe disappear.
            valuations = []
        return daily, valuations, trade_date


def _pages(fetch, **query) -> list[dict]:
    """Do not silently truncate a growing exchange universe at the API row limit."""
    rows = {}
    offset = 0
    for _ in range(12):
        frame = fetch(**query, limit=4000, offset=offset)
        if frame is None or frame.empty:
            break
        page = frame.to_dict(orient="records")
        before = len(rows)
        rows.update((str(row["ts_code"]), row) for row in page)
        if len(rows) == before:
            raise TushareProviderError("pagination did not advance")
        offset += len(page)
        if len(page) < 4000:
            break
    else:
        raise TushareProviderError("stock universe exceeded pagination budget")
    return list(rows.values())


def _decimal(value: object, field: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except Exception as error:
        raise TushareProviderError(f"invalid {field}: {value!r}") from error
    if not parsed.is_finite() or parsed < 0:
        raise TushareProviderError(f"invalid {field}: {value!r}")
    return parsed


def _optional_decimal(value: object, field: str) -> Decimal | None:
    if value is None or str(value).lower() in {"", "nan", "none"}:
        return None
    try:
        parsed = Decimal(str(value))
    except Exception as error:
        raise TushareProviderError(f"invalid {field}: {value!r}") from error
    if not parsed.is_finite():
        raise TushareProviderError(f"invalid {field}: {value!r}")
    return parsed
