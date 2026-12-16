"""Daily OHLCV adapters for charting, factor research and paper valuations."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from http.client import HTTPSConnection

from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.technical import PriceBar
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.infrastructure.config.providers import (
    FutuSettings,
    HithinkFinanceSettings,
    TushareSettings,
)
from ai_trading_agent.infrastructure.rpc.futu_market import (
    FutuProviderError,
    FutuSymbolMapper,
    ensure_futu_gateway_is_reachable,
)
from ai_trading_agent.infrastructure.rpc.hithink_client import (
    HithinkFinanceRestClient,
    HithinkFinanceServiceError,
    ResponseFetcher,
    date_from_milliseconds,
    non_negative_decimal,
    response_items,
)


class HistoricalBarsProviderError(RuntimeError):
    pass


class TushareHistoricalBarsProvider:
    """Use one complete Tushare series and a fixed, already closed adjustment anchor."""

    name = "tushare"

    def __init__(
        self,
        settings: TushareSettings,
        *,
        through: date,
        unadjusted: bool = False,
    ) -> None:
        self._settings = settings
        self._through = through
        self._unadjusted = unadjusted

    async def get_daily_bars(self, instrument: Instrument, limit: int) -> tuple[PriceBar, ...]:
        if (
            instrument.market is not Market.A_SHARE
            or instrument.instrument_type is not InstrumentType.EQUITY
        ):
            raise HistoricalBarsProviderError("Tushare daily requires a mainland equity")
        params = {
            "ts_code": instrument.symbol,
            "start_date": (self._through - timedelta(days=max(30, limit * 3))).strftime("%Y%m%d"),
            "end_date": self._through.strftime("%Y%m%d"),
        }
        requests = [
            asyncio.to_thread(
                self._query, "daily", params, "ts_code,trade_date,open,high,low,close,vol"
            )
        ]
        if not self._unadjusted:
            requests.append(
                asyncio.to_thread(
                    self._query, "adj_factor", params, "ts_code,trade_date,adj_factor"
                )
            )
        try:
            frames = await asyncio.gather(*requests)
            prices = self._index(frames[0], instrument)
            factors = self._index(frames[1], instrument) if not self._unadjusted else None
            if self._through not in prices:
                raise HistoricalBarsProviderError("Tushare daily has no latest close")

            def factor(day: date) -> Decimal:
                if factors is None:
                    return Decimal(1)
                value = _decimal(factors[day]["adj_factor"])
                if not value:
                    raise HistoricalBarsProviderError("invalid adjustment factor")
                return value

            anchor = factor(self._through)
            result = []
            for day in sorted(prices)[-limit:]:
                row = prices[day]
                scale = factor(day) / anchor
                result.append(
                    PriceBar(
                        instrument,
                        day,
                        *(_decimal(row[key]) * scale for key in ("open", "high", "low", "close")),
                        volume=_decimal(row["vol"]) * 100,  # Tushare reports lots, Hithink shares.
                    )
                )
            return tuple(result)
        except HistoricalBarsProviderError:
            raise
        except Exception:
            raise HistoricalBarsProviderError("Tushare daily history incomplete") from None

    def _index(self, rows, instrument: Instrument) -> dict[date, dict]:
        indexed = {}
        for row in rows:
            day = datetime.strptime(row["trade_date"], "%Y%m%d").date()
            if row["ts_code"] != instrument.symbol or day > self._through or day in indexed:
                raise HistoricalBarsProviderError("invalid symbol or date in Tushare history")
            indexed[day] = row
        return indexed

    def _query(self, api: str, params: dict[str, str], fields: str) -> list[dict]:
        # The installed SDK defaults to HTTP. Keep credentials in the POST body
        # on the official TLS endpoint, with no redirects or raw error logging.
        connection = HTTPSConnection("api.tushare.pro", timeout=5)
        try:
            body = json.dumps(
                {
                    "api_name": api,
                    "params": params,
                    "fields": fields,
                    "token": self._settings.token,
                }
            )
            connection.request("POST", "/", body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise HistoricalBarsProviderError("Tushare daily request failed")
            payload = json.load(response)
        finally:
            connection.close()
        if payload["code"] != 0:
            raise HistoricalBarsProviderError("Tushare daily request rejected")
        data = payload["data"]
        return [dict(zip(data["fields"], row, strict=True)) for row in data["items"]]


class HithinkAshareHistoricalBarsProvider:
    """A-share daily K lines with the documented default forward adjustment."""

    name = "hithink_finance"

    def __init__(
        self,
        settings: HithinkFinanceSettings,
        *,
        response_fetcher: ResponseFetcher | None = None,
        adjust: str = "forward",
    ) -> None:
        if adjust not in {"none", "forward", "backward"}:
            raise ValueError("invalid adjustment")
        self._adjust = adjust
        self._client = HithinkFinanceRestClient(settings, response_fetcher=response_fetcher)

    async def get_daily_bars(self, instrument: Instrument, limit: int) -> tuple[PriceBar, ...]:
        if instrument.market is not Market.A_SHARE:
            raise HistoricalBarsProviderError("Hithink historical bars only support A-share")
        end = datetime.now(UTC)
        # The upstream API accepts at most ten calendar years.  The cap leaves enough
        # daily bars for a 60-period monthly moving average without oversized requests.
        start = end - timedelta(days=min(limit * 3, 3_650))
        try:
            data = await self._client.get(
                "/api/a-share/prices/historical",
                {
                    "thscode": instrument.symbol,
                    "interval": "1d",
                    "start": int(start.timestamp() * 1000),
                    "end": int(end.timestamp() * 1000),
                    "adjust": self._adjust,
                },
            )
        except HithinkFinanceServiceError as error:
            raise HistoricalBarsProviderError(str(error)) from error
        bars = tuple(_hithink_bar(instrument, row) for row in response_items(data))
        if not bars:
            raise HistoricalBarsProviderError(f"no daily bars for {instrument.symbol}")
        return tuple(sorted(bars, key=lambda bar: bar.session_date)[-limit:])


class FutuHistoricalBarsProvider:
    name = "futu"

    def __init__(self, settings: FutuSettings, *, unadjusted: bool = False) -> None:
        self._settings = settings
        self._unadjusted = unadjusted

    async def get_daily_bars(self, instrument: Instrument, limit: int) -> tuple[PriceBar, ...]:
        if instrument.market not in {Market.HONG_KONG, Market.UNITED_STATES}:
            raise HistoricalBarsProviderError("Futu technical bars require Hong Kong or US market")
        return await asyncio.to_thread(self._get_daily_bars_sync, instrument, limit)

    def _get_daily_bars_sync(self, instrument: Instrument, limit: int) -> tuple[PriceBar, ...]:
        try:
            ensure_futu_gateway_is_reachable(self._settings)
        except FutuProviderError as error:
            raise HistoricalBarsProviderError(str(error)) from error
        try:
            from futu import RET_OK, AuType, KLType, OpenQuoteContext
        except ImportError as error:  # pragma: no cover
            raise HistoricalBarsProviderError("Futu SDK is not installed") from error
        context = OpenQuoteContext(host=self._settings.host, port=self._settings.port)
        try:
            result, frame, _ = context.request_history_kline(
                FutuSymbolMapper.to_provider_code(instrument),
                ktype=KLType.K_DAY,
                max_count=limit,
                autype=AuType.NONE if self._unadjusted else AuType.QFQ,
            )
            if result != RET_OK:
                raise HistoricalBarsProviderError(f"Futu historical kline request failed: {frame}")
            return _frame_to_bars(frame, instrument, limit, date_column="time_key")
        finally:
            context.close()


def _frame_to_bars(
    frame: object, instrument: Instrument, limit: int, *, date_column: str = "trade_date"
) -> tuple[PriceBar, ...]:
    if frame is None or frame.empty:
        raise HistoricalBarsProviderError(f"no daily bars for {instrument.symbol}")
    rows: list[PriceBar] = []
    for _, row in frame.iterrows():
        raw_date = str(row[date_column])[:10].replace("-", "")
        try:
            session_date = datetime.strptime(raw_date, "%Y%m%d").date()
            rows.append(
                PriceBar(
                    instrument=instrument,
                    session_date=session_date,
                    open_price=_decimal(row["open"]),
                    high_price=_decimal(row["high"]),
                    low_price=_decimal(row["low"]),
                    close_price=_decimal(row["close"]),
                    volume=_decimal(row["volume"] if "volume" in row else row["vol"]),
                )
            )
        except (KeyError, ValueError) as error:
            raise HistoricalBarsProviderError(f"invalid historical bar: {error}") from error
    return tuple(sorted(rows, key=lambda bar: bar.session_date)[-limit:])


def _decimal(value: object) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as error:
        raise HistoricalBarsProviderError(f"invalid numeric bar value: {value!r}") from error
    if not result.is_finite() or result < 0:
        raise HistoricalBarsProviderError(f"invalid numeric bar value: {value!r}")
    return result


def _hithink_bar(instrument: Instrument, row: dict[str, object]) -> PriceBar:
    session_date = date_from_milliseconds(row.get("date_ms"), "date_ms")
    if session_date is None:
        raise HistoricalBarsProviderError("historical bar omitted date_ms")
    return PriceBar(
        instrument=instrument,
        session_date=session_date,
        open_price=non_negative_decimal(row.get("open_price"), "open_price"),
        high_price=non_negative_decimal(row.get("high_price"), "high_price"),
        low_price=non_negative_decimal(row.get("low_price"), "low_price"),
        close_price=non_negative_decimal(row.get("close_price"), "close_price"),
        volume=non_negative_decimal(row.get("volume"), "volume"),
    )
