"""Durable agent evidence and independently versioned account settings."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ai_trading_agent.infrastructure.repo.models import AgentAccountRecord, AgentAuditRecord

# Private account metadata shares the versioned settings document, but never enters
# a model context, a settings PUT, or an agent audit. Writes use the same row lock.
PROFILE = "_portfolio"


def decision_settings(raw):
    return {key: value for key, value in raw.items() if key != PROFILE}


class AgentRepository:
    def __init__(self, sessions):
        self.sessions = sessions

    @staticmethod
    async def _insert_default(session, account):
        await session.execute(
            insert(AgentAccountRecord)
            .values(portfolio_id=str(account), generation=0, settings={})
            .on_conflict_do_nothing()
        )

    async def ensure(self, account):
        async with self.sessions() as session, session.begin():
            await self._insert_default(session, account)

    async def config(self, account):
        async with self.sessions() as session:
            row = await session.get(AgentAccountRecord, str(account))
            return (row.generation, decision_settings(row.settings)) if row else (0, {})

    async def save_config(self, account, settings, *, expected_generation=None):
        async with self.sessions() as session, session.begin():
            # Missing rows have generation zero in config(). Check and write under one lock.
            await self._insert_default(session, account)
            row = await self._locked(session, account)
            if expected_generation is not None and row.generation != expected_generation:
                return None
            row.settings = {**settings, PROFILE: row.settings.get(PROFILE, {})}
            row.generation += 1
            return row.generation

    async def profiles(self, accounts):
        if not accounts:
            return {}
        async with self.sessions() as session:
            query = select(AgentAccountRecord).where(
                AgentAccountRecord.portfolio_id.in_([str(a.portfolio_id) for a in accounts])
            )
            return {row.portfolio_id: row.settings for row in await session.scalars(query)}

    async def rename(self, account, name):
        async with self.sessions() as session, session.begin():
            await self._insert_default(session, account)
            row = await self._locked(session, account)
            profile = {**row.settings.get(PROFILE, {}), "name": name}
            row.settings = {**row.settings, PROFILE: profile}
            return row.settings

    @classmethod
    async def record_capital_change(cls, session, account, delta):
        await cls._insert_default(session, account)
        row = await cls._locked(session, account)
        profile = dict(row.settings.get(PROFILE, {}))
        profile["flows"] = [
            *profile.get("flows", []), [datetime.now(UTC).isoformat(), str(delta)]
        ]
        row.settings = {**row.settings, PROFILE: profile}

    @asynccontextmanager
    async def guard(self, account):
        # Held through application of a result. Disabling waits for an already
        # committing action; after disable returns, an old generation cannot act.
        async with self.sessions() as session:
            async with session.begin():
                yield session, await self._locked(session, account)

    @staticmethod
    async def _locked(session, account):
        return await session.scalar(
            select(AgentAccountRecord)
            .where(AgentAccountRecord.portfolio_id == str(account))
            .with_for_update()
        )

    async def audit(self, account, symbol, kind, payload, position_id=None):
        identifier = str(uuid4())
        async with self.sessions() as session:
            session.add(
                AgentAuditRecord(
                    audit_id=identifier,
                    portfolio_id=str(account),
                    position_id=str(position_id) if position_id else None,
                    symbol=symbol,
                    kind=kind,
                    created_at=datetime.now(UTC),
                    payload=payload,
                )
            )
            await session.commit()
        return identifier

    async def finish(self, identifier, outcome, position_id=None):
        async with self.sessions() as session:
            row = await session.get(AgentAuditRecord, identifier)
            row.payload = {
                **row.payload,
                "rule_review": {**row.payload.get("rule_review", {}), **outcome},
            }
            if position_id:
                row.position_id = str(position_id)
            await session.commit()

    async def save_result(self, identifier, payload):
        async with self.sessions() as session:
            row = await session.get(AgentAuditRecord, identifier)
            row.payload = payload
            await session.commit()

    async def history(self, account, position_id=None, limit=50):
        async with self.sessions() as session:
            query = select(AgentAuditRecord).where(AgentAuditRecord.portfolio_id == str(account))
            if position_id:
                query = query.where(
                    AgentAuditRecord.position_id == str(position_id), AgentAuditRecord.kind == "buy"
                )
            rows = (
                await session.scalars(
                    query.order_by(AgentAuditRecord.created_at.desc()).limit(limit)
                )
            ).all()
            return [
                {
                    "audit_id": r.audit_id,
                    "symbol": r.symbol,
                    "kind": r.kind,
                    "position_id": r.position_id,
                    "created_at": r.created_at.isoformat(),
                    **r.payload,
                }
                for r in rows
            ]
