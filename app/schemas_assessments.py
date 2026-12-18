"""Схемы оценок: расчёт (preview), сохранение, история."""
from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas_profiles import Money

BigId = Annotated[int, Field(ge=1, le=9223372036854775807)]


class AssessmentPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_id: BigId
    country_id: BigId
    expected_income_usd: Money  # валовый доход в месяц, который человек ожидает получать в стране


# Сохранение принимает то же тело; ключ идемпотентности передаётся заголовком Idempotency-Key
AssessmentIn = AssessmentPreviewIn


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
    # по какому гражданству и откуда взяты условия въезда (None: общее правило страны)
    entry_citizenship: str | None = None
    entry_type: str | None = None
    entry_source_url: str | None = None
    entry_collected_at: date | None = None


class AssessmentOut(BaseModel):
    """Сохранённая оценка: итог, четыре пункта и снимки данных на момент расчёта."""

    id: int
    profile_id: int | None
    country_id: int
    indicator_id: int
    expected_income_usd: float
    verdict: str
    shortfall_usd: float
    months_to_ready: int | None
    created_at: datetime
    items: list[ItemOut]
    profile_snapshot: dict[str, Any]
    indicators_snapshot: dict[str, Any]


class AssessmentSummary(BaseModel):
    """Строка истории оценок."""

    id: int
    country_id: int
    country_code: str
    verdict: str
    expected_income_usd: float
    shortfall_usd: float
    months_to_ready: int | None
    created_at: datetime
