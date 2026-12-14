"""Схемы стран и показателей."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.schemas_profiles import Money


def _upper(v):
    return v.strip().upper() if isinstance(v, str) else v


CountryCode = Annotated[str, BeforeValidator(_upper), Field(pattern=r"^[A-Z]{2}$")]
Name100 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Region50 = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)]

EntryType = Literal["visa_free", "evisa", "visa_required"]


class CountryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: CountryCode
    name: Name100
    region: Region50 | None = None


class CountryOut(BaseModel):
    id: int
    code: str
    name: str
    region: str | None


class IndicatorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    collected_at: date
    cost_living_usd: Money
    rent_1br_usd: Money
    avg_net_salary_usd: Money
    tax_rate_pct: Decimal = Field(ge=0, le=60, max_digits=5, decimal_places=2)
    entry_type: EntryType
    visa_free_days: int | None = Field(default=None, gt=0, le=3650)
    min_savings_usd: Money | None = None
    min_income_usd: Money | None = None   # миграция 002: минимальный ожидаемый доход для визы
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    source_url: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500, pattern=r"^https?://\S+$")
    ]

    @field_validator("collected_at")
    @classmethod
    def not_in_future(cls, v: date) -> date:
        if v > date.today():
            raise ValueError("Дата снятия данных не может быть в будущем")
        return v

    @model_validator(mode="after")
    def visa_free_needs_days(self):
        if self.entry_type == "visa_free" and self.visa_free_days is None:
            raise ValueError("Для безвиза нужно указать срок visa_free_days")
        return self


class IndicatorOut(BaseModel):
    id: int
    country_id: int
    collected_at: date
    cost_living_usd: float
    rent_1br_usd: float
    avg_net_salary_usd: float
    tax_rate_pct: float
    entry_type: str
    visa_free_days: int | None
    min_savings_usd: float | None
    min_income_usd: float | None
    note: str | None
    source_url: str
