"""Pydantic request schemas with input validation."""

from __future__ import annotations

import math
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .csv_import import normalize_timestamp, validate_round_id
from .simulator import StrategyConfig

MAX_MULTIPLIER = 1_000_000.0


def _check_multiplier(v: float) -> float:
    if not math.isfinite(v):
        raise ValueError("multiplier must be a finite number")
    if v < 1.0:
        raise ValueError(f"multiplier {v} is below 1.00x")
    if v > MAX_MULTIPLIER:
        raise ValueError(f"multiplier {v} exceeds {MAX_MULTIPLIER:g}")
    return round(float(v), 4)


class RoundsIn(BaseModel):
    multipliers: list[float] = Field(..., min_length=1, max_length=100_000)
    source: Literal["manual", "csv"] = "manual"

    @field_validator("multipliers")
    @classmethod
    def _validate(cls, vs: list[float]) -> list[float]:
        return [_check_multiplier(v) for v in vs]


class CsvImportIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=5_000_000)


class SyntheticIn(BaseModel):
    count: int = Field(1000, ge=1, le=100_000)
    house_edge: float = Field(0.03, ge=0.0, lt=0.5)
    seed: Optional[int] = None


class StrategyIn(BaseModel):
    """User configuration for a virtual strategy."""
    starting_balance: float = Field(1000.0, gt=0, le=1e9)
    stake_mode: Literal["percent", "fixed"] = "percent"
    stake_percent: float = Field(2.0, ge=1, le=50)
    stake_amount: float = Field(10.0, ge=0.01, le=1e9)
    target_multiplier: float = Field(2.0, ge=1.01, le=1000)
    max_loss: Optional[float] = Field(None, gt=0)
    max_profit: Optional[float] = Field(None, gt=0)
    rounds: int = Field(500, ge=1, le=100_000)
    label: str = Field("", max_length=80)

    @field_validator("max_loss", "max_profit", mode="before")
    @classmethod
    def _empty_to_none(cls, v):
        if v in ("", 0, 0.0):
            return None
        return v

    @model_validator(mode="after")
    def _cross(self):
        if self.stake_mode == "fixed" and self.stake_amount > self.starting_balance:
            raise ValueError("stake_amount cannot exceed starting_balance")
        if self.max_loss is not None and self.max_loss > self.starting_balance:
            raise ValueError("max_loss cannot exceed starting_balance")
        return self

    def to_config(self) -> StrategyConfig:
        return StrategyConfig(**self.model_dump())


class SettingsIn(StrategyIn):
    simulations: int = Field(500, ge=1, le=5000)
    source: Literal["bootstrap", "model"] = "model"
    house_edge: float = Field(0.03, ge=0.0, lt=0.5)


class BacktestIn(BaseModel):
    strategy: StrategyIn
    save: bool = False


class MonteCarloIn(BaseModel):
    strategy: StrategyIn
    simulations: int = Field(500, ge=1, le=5000)
    source: Literal["bootstrap", "model"] = "model"
    house_edge: float = Field(0.03, ge=0.0, lt=0.5)
    seed: Optional[int] = Field(None, ge=0, le=2**31 - 1)
    save: bool = False


class CompareIn(BaseModel):
    strategies: list[StrategyIn] = Field(..., min_length=2, max_length=6)
    simulations: int = Field(300, ge=1, le=5000)
    source: Literal["bootstrap", "model"] = "model"
    house_edge: float = Field(0.03, ge=0.0, lt=0.5)
    seed: Optional[int] = Field(None, ge=0, le=2**31 - 1)
    save: bool = False


class LiveRoundIn(BaseModel):
    """A completed round entered by the user (or an authorised integration) as it finishes."""
    multiplier: float
    round_id: Optional[str] = Field(None, max_length=64)
    played_at: Optional[str] = Field(None, max_length=40)

    @field_validator("multiplier")
    @classmethod
    def _mult(cls, v: float) -> float:
        return _check_multiplier(v)

    @field_validator("round_id", mode="before")
    @classmethod
    def _rid(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return validate_round_id(str(v))

    @field_validator("played_at", mode="before")
    @classmethod
    def _ts(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return normalize_timestamp(str(v))


class EngineConfigIn(BaseModel):
    house_edge: float = Field(0.03, ge=0.0, lt=0.5)
    recent_window: int = Field(100, ge=10, le=10_000)
    streak_threshold: float = Field(2.0, ge=1.01, le=1000)
    max_eval_steps: int = Field(2000, ge=100, le=20_000)
    min_train: int = Field(50, ge=10, le=10_000)
    include_synthetic: bool = True
