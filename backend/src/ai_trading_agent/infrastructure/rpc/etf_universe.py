"""Read only dedicated exchange ETF lists, never stock or OTC tables."""

import asyncio
import re
from decimal import Decimal, InvalidOperation

from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.enums.market import InstrumentType, Market


def liquid_etfs(rows):
    """Normalize provider symbols and sort by reported turnover, not price change."""
    volumes = {}
    for row in rows:
        match = re.fullmatch(
            r"(SH|SZ)?(\d{6})(?:\.(SH|SZ))?", str(row.get("代码", "")).strip().upper()
        )
        name = str(row.get("名称", "")).upper()
        if not match or "ETF" not in name or "联接" in name or "LOF" in name:
            continue
        prefix, code, suffix = match.groups()
        exchange = "SH" if code.startswith("5") else "SZ" if code.startswith("15") else None
        if not exchange or any(t and t != exchange for t in (prefix, suffix)):
            continue
        try:
            turnover = Decimal(str(row.get("成交额")))
        except InvalidOperation:
            continue
        if turnover.is_finite() and turnover > 0:
            volumes[f"{code}.{exchange}"] = turnover
    return [
        Instrument(symbol, Market.A_SHARE, InstrumentType.ETF)
        for symbol in sorted(volumes, key=lambda s: (-volumes[s], s))
    ]


def _download(source):
    import akshare as ak

    data = (
        ak.fund_etf_category_sina(symbol="ETF基金") if source == "新浪" else ak.fund_etf_spot_em()
    )
    return liquid_etfs(data.to_dict("records"))


async def etf_universe():
    for source in ("新浪", "东方财富"):
        try:
            rows = await asyncio.wait_for(asyncio.to_thread(_download, source), 25)
            if len(rows) >= 100:
                return source, rows
        except Exception:
            continue
    raise LookupError("公开 ETF 名单不足 100 只或接口不可用，已暂停本轮选基。")
