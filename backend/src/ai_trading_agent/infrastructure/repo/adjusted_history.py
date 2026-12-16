"""Small local cache for public, completed A-share equity series only."""

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from ai_trading_agent.application.ashare_history import CACHE_RETENTION, DailyWindow
from ai_trading_agent.domain.aggregate.market import Instrument
from ai_trading_agent.infrastructure.repo.bar_codec import decode_bars, encode_bars


class SQLiteAdjustedHistoryCache:
    def __init__(self, directory: Path):
        self.path = directory / "a_share_qfq.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=0.4)
        db.execute("""
            CREATE TABLE IF NOT EXISTS equity_qfq (
                symbol TEXT, currency TEXT, session_date TEXT, fetched_at REAL,
                source TEXT, n INTEGER, bars TEXT, PRIMARY KEY (symbol, currency)
            )
        """)
        return db

    async def get(self, instrument: Instrument) -> DailyWindow | None:
        return await asyncio.to_thread(self._get, instrument)

    def _get(self, instrument: Instrument) -> DailyWindow | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT source, fetched_at, bars FROM equity_qfq WHERE symbol=? AND currency=?",
                (instrument.symbol, instrument.currency),
            ).fetchone()
        if not row:
            return None
        return DailyWindow(
            row[0], datetime.fromtimestamp(row[1], UTC), decode_bars(instrument, json.loads(row[2]))
        )

    async def save(self, instrument: Instrument, window: DailyWindow) -> None:
        await asyncio.to_thread(self._save, instrument, window)

    def _save(self, instrument: Instrument, window: DailyWindow) -> None:
        rows = json.dumps(encode_bars(window.bars), separators=(",", ":"))
        with closing(self._connect()) as db, db:
            db.execute(
                "DELETE FROM equity_qfq WHERE fetched_at < ?",
                ((window.fetched_at - CACHE_RETENTION).timestamp(),),
            )
            # Keep the longer chart window when a shorter factor request finishes later.
            db.execute(
                """
                INSERT INTO equity_qfq (symbol, currency, session_date, fetched_at, source, n, bars)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, currency) DO UPDATE SET
                    session_date=excluded.session_date, fetched_at=excluded.fetched_at,
                    source=excluded.source, n=excluded.n, bars=excluded.bars
                WHERE excluded.session_date > equity_qfq.session_date
                   OR (excluded.session_date = equity_qfq.session_date
                       AND excluded.n >= equity_qfq.n
                       AND excluded.fetched_at >= equity_qfq.fetched_at)
            """,
                (
                    instrument.symbol,
                    instrument.currency,
                    window.bars[-1].session_date.isoformat(),
                    window.fetched_at.timestamp(),
                    window.source,
                    len(window.bars),
                    rows,
                ),
            )
