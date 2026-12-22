"""Per-service circuit for simulation research. No prompts or error bodies retained."""

import asyncio
import time
from datetime import UTC, datetime, timedelta

import httpx

from ai_trading_agent.infrastructure.config.news import (
    NewsConfigurationError,
    OpenAICompatibleLLMSettings,
)
from ai_trading_agent.infrastructure.rpc.research_agent import CompatibleResearchModel


def failure_code(error: Exception) -> str:
    if isinstance(error, NewsConfigurationError):
        return "configuration"
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return {
            401: "authentication",
            403: "permission",
            402: "billing",
            404: "endpoint",
            429: "rate_limit",
            400: "request",
        }.get(status, "service")
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(error, httpx.TransportError):
        return "network"
    if isinstance(error, (ValueError, KeyError, IndexError, TypeError)):
        return "format"
    return "service"


class ModelCircuit:
    """One event loop. Only the next real request probes after cooldown."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.failures = 0
        self.reason = None
        self.checked_at = None
        self.retry_at = 0.0
        self.probing = False
        self.epoch = 0

    def acquire(self):
        if self.probing or self.clock() < self.retry_at:
            return None
        if self.retry_at:
            self.probing = True
        return self.epoch

    def finish(self, epoch, reason=None, *, ignored=False):
        if epoch != self.epoch:
            return
        self.probing = False
        if ignored:
            return
        self.checked_at = datetime.now(UTC)
        self.reason = reason
        if not reason:
            self.failures = 0
            self.retry_at = 0.0
            return
        self.failures += 1
        if (
            self.retry_at
            or self.failures >= 3
            or reason in {"configuration", "billing", "authentication", "permission", "endpoint"}
        ):
            self.retry_at = self.clock() + 600
            self.epoch += 1  # Ignore stale successes from calls admitted before the outage.

    def snapshot(self):
        delay = max(0, self.retry_at - self.clock())
        state = "unknown" if self.checked_at is None else "healthy"
        if self.reason:
            state = "paused" if delay else "recovering" if self.retry_at else "degraded"
        return {
            "state": state,
            "reason": self.reason,
            "consecutive_failures": self.failures,
            "checked_at": self.checked_at.isoformat() if self.checked_at else None,
            "retry_at": (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
            if delay
            else None,
        }


class TradingModel:
    """Wrap only the simulation research transport; never treat missing data as an outage."""

    def __init__(self, circuit, factory=None):
        self.circuit = circuit
        self.factory = factory or self._configured
        self.failure = None

    @staticmethod
    def _configured():
        return CompatibleResearchModel(OpenAICompatibleLLMSettings.from_environment())

    async def step(self, context, history, *, token_budget):
        epoch = self.circuit.acquire()
        if epoch is None:
            self.failure = "paused"
            raise RuntimeError("research circuit open")
        try:
            result = await self.factory().step(context, history, token_budget=token_budget)
        except asyncio.CancelledError:
            self.circuit.finish(epoch, ignored=True)
            raise
        except Exception as exc:
            self.failure = failure_code(exc)
            self.circuit.finish(epoch, self.failure)
            raise
        self.circuit.finish(epoch, ignored=result.get("action") == "limit")
        return result
