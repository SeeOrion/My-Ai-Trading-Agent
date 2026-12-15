"""Read adjusted daily bars from CSV without loading app config, secrets or accounts."""

import argparse
import csv
import json
from datetime import date
from decimal import Decimal

from ai_trading_agent.application.selection_replay import replay_selection
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.domain.aggregate.technical import PriceBar
from ai_trading_agent.domain.enums.market import Market
from ai_trading_agent.domain.service.stock_selection import DEFAULT_FACTOR_WEIGHT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", help="symbol,date,open,high,low,close,volume")
    parser.add_argument(
        "--market", choices=[m.value for m in Market if m != Market.FUND], default="a_share"
    )
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--days", type=int, default=5)
    parser.add_argument("--weight", type=Decimal, default=DEFAULT_FACTOR_WEIGHT)
    args = parser.parse_args()
    with open(args.csv, encoding="utf-8-sig", newline="") as stream:
        bars = [
            PriceBar(
                Instrument(row["symbol"], Market(args.market)),
                date.fromisoformat(row["date"]),
                *(Decimal(row[k]) for k in ("open", "high", "low", "close", "volume")),
            )
            for row in csv.DictReader(stream)
        ]
    result = replay_selection(
        bars, start=args.start, end=args.end, days=args.days, weight=args.weight
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
