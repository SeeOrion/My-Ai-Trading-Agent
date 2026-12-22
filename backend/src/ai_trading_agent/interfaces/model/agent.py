"""Account-scoped agent settings; defaults are experimental, not return probabilities."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ai_trading_agent.domain.service.agent_review import ResearchPolicy
from ai_trading_agent.domain.service.stock_selection import (
    DEFAULT_FACTOR_WEIGHT,
    DEFAULT_SIZE_PENALTY,
)


class AgentSettings(BaseModel):
    model_config = {"extra": "forbid"}
    use_llm: bool = True
    etf_scope: Literal["watchlist", "market"] = "watchlist"
    factor_policy: Literal["votes", "groups"] = "votes"
    position_enabled: bool = False
    stock_scope: Literal["market", "watchlist", "custom"] = "market"
    stock_symbols: tuple[str, ...] = Field(default=(), max_length=300)
    stock_factor_weight: Decimal = Field(default=DEFAULT_FACTOR_WEIGHT, ge=0, le=1)
    small_cap_penalty: Decimal = Field(default=DEFAULT_SIZE_PENALTY, ge=0, le=10)
    stock_research_limit: int = Field(default=3, ge=1, le=10)
    workflow_weight: Decimal = Field(default=Decimal("0.6"), ge=0, le=1)
    research_weight: Decimal = Field(default=Decimal("0.4"), ge=0, le=1)
    entry_threshold: Decimal = Field(default=Decimal("70"), ge=0, le=100)
    holding_days: int = Field(default=20, ge=1, le=3650)
    validity_seconds: int = Field(default=300, ge=30, le=1800)
    max_price_move: Decimal = Field(default=Decimal("0.02"), ge=0, le=Decimal("0.1"))
    rounds: int = Field(default=5, ge=2, le=10)
    tokens: int = Field(default=16000, ge=1000, le=20000)
    timeout_seconds: int = Field(default=45, ge=5, le=90)
    repeated_queries: int = Field(default=1, ge=1, le=2)

    @model_validator(mode="after")
    def weights(self):
        if not self.use_llm:
            self.position_enabled = False
        if self.stock_scope == "custom" and not self.stock_symbols:
            raise ValueError("指定股票池至少需要一只股票")
        if self.workflow_weight + self.research_weight != 1:
            raise ValueError("两项权重之和必须为 1")
        return self

    def policy(self) -> ResearchPolicy:
        return ResearchPolicy(
            self.workflow_weight,
            self.research_weight,
            self.entry_threshold,
            self.validity_seconds,
            self.max_price_move,
        )
