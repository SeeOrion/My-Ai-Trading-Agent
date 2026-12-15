"""Private-key REST adapter for verified Hithink Finance A-share snapshots."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from ai_trading_agent.domain.aggregate.market import Instrument, Quote
from ai_trading_agent.domain.enums.market import InstrumentType, Market
from ai_trading_agent.infrastructure.config.providers import HithinkFinanceSettings
from ai_trading_agent.infrastructure.rpc.hithink_client import (
    HithinkFinanceRestClient,
    HithinkFinanceServiceError,
    ResponseFetcher,
    datetime_from_milliseconds,
    decimal_or_none,
    non_negative_decimal,
    response_items,
)


class HithinkFinanceProviderError(HithinkFinanceServiceError):
    pass


class HithinkFinanceMarketDataProvider:
    """A-share equity snapshots; key stays in the request header only."""

    name = "hithink_finance"

    def __init__(
        self, settings: HithinkFinanceSettings, *, response_fetcher: ResponseFetcher | None = None
    ) -> None:
        self._client = HithinkFinanceRestClient(settings, response_fetcher=response_fetcher)

    def supports(self, market: Market) -> bool:
        return market is Market.A_SHARE

    async def get_latest_quotes(self, instruments: Iterable[Instrument]) -> list[Quote]:
        requested = list(instruments)
        if any(
            item.market is not Market.A_SHARE or item.instrument_type is not InstrumentType.EQUITY
            for item in requested
        ):
            raise HithinkFinanceProviderError(
                "Hithink snapshot adapter currently supports A-share equities"
            )
        if not requested:
            return []
        try:
            data = await self._client.get(
                "/api/a-share/prices/snapshot",
                {"thscodes": ",".join(item.symbol for item in requested)},
            )
        except HithinkFinanceServiceError as error:
            raise HithinkFinanceProviderError(str(error)) from error
        rows = {str(row.get("thscode")): row for row in response_items(data)}
        timestamp = datetime_from_milliseconds(data.get("timestamp"), "timestamp")
        return [_quote(item, rows.get(item.symbol), timestamp) for item in requested]

    async def candidate_quotes(self, instruments: list[Instrument]):
        from dataclasses import replace

        from ai_trading_agent.application.candidates import observation_from_quote

        data = await self._client.get(
            "/api/a-share/prices/snapshot",
            {"thscodes": ",".join(item.symbol for item in instruments)},
        )
        timestamp = datetime_from_milliseconds(data.get("timestamp"), "timestamp")
        if timestamp is None:
            raise HithinkFinanceProviderError("missing upstream snapshot time")
        requested = {item.symbol: item for item in instruments}
        result = []
        for row in response_items(data):
            instrument = requested.get(str(row.get("thscode")))
            if instrument is None:
                continue
            try:
                quote = _quote(instrument, row, timestamp)
                if quote.volume and quote.volume > 0:
                    result.append(
                        replace(
                            observation_from_quote(quote),
                            turnover=non_negative_decimal(row.get("turnover"), "turnover"),
                        )
                    )
            except (ValueError, HithinkFinanceServiceError):
                continue
        return result


def _quote(instrument: Instrument, row: object, timestamp: datetime | None = None) -> Quote:
    if not isinstance(row, dict):
        raise HithinkFinanceProviderError(f"snapshot response omitted: {instrument.symbol}")
    return Quote(
        instrument=instrument,
        last_price=non_negative_decimal(row.get("last_price"), "last_price"),
        observed_at=timestamp or datetime.now(UTC),
        source="hithink_finance",
        open_price=decimal_or_none(row.get("open_price"), "open_price"),
        high_price=decimal_or_none(row.get("high_price"), "high_price"),
        low_price=decimal_or_none(row.get("low_price"), "low_price"),
        previous_close=decimal_or_none(row.get("prev_price"), "prev_price"),
        volume=decimal_or_none(row.get("volume"), "volume"),
    )
