"""Схемы расчёта оценки."""
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.schemas_profiles import Money

BigId = Annotated[int, Field(ge=1, le=9223372036854775807)]


class AssessmentPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: BigId
    country_id: BigId
    expected_income_usd: Money  # валовый доход в месяц, который человек ожидает получать в стране


class ItemOut(BaseModel):
    kind: str
    status: str
    value: float | None
    threshold: float | None
    note: str


class AssessmentPreviewOut(BaseModel):
    verdict: str
    items: list[ItemOut]
    net_income_usd: float
    monthly_cost_usd: float
    free_money_usd: float
    runway_months: float | None
    shortfall_usd: float
    months_to_ready: int | None
    # откуда взяты показатели страны
    country_id: int
    indicator_id: int
    indicator_collected_at: date
    source_url: str
