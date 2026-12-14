"""Схемы профилей. Ограничения повторяют ограничения БД, чтобы пользователь получал понятную ошибку 422."""
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# NUMERIC(12,2): до 10 цифр до запятой и 2 после. Неотрицательные суммы.
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
OptText100 = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
OptText200 = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]

ResidenceStatus = Literal["none", "student", "work_permit", "residence_permit"]


class ProfileIn(BaseModel):
    # extra=forbid: поля вроде user_id или id из запроса не принимаются (защита от подмены владельца)
    model_config = ConfigDict(extra="forbid")

    name: ShortText
    net_income_usd: Money
    savings_usd: Money
    monthly_expenses_usd: Money
    profession: OptText100 | None = None
    experience_years: int = Field(default=0, ge=0, le=60)
    age: int = Field(ge=16, le=100)
    languages: OptText200 | None = None
    citizenship: str = Field(default="TJ", pattern=r"^[A-Z]{2}$")
    residence_status: ResidenceStatus = "none"
    diploma_recognized: bool = False
    criminal_record: bool = False
    target_runway_months: int = Field(default=6, ge=1, le=36)
    dependents: int = Field(default=0, ge=0, le=20, strict=True)   # миграция 002; strict: true не считается числом 1; в формулу пока не входит


class ProfileOut(BaseModel):
    id: int
    name: str
    net_income_usd: float
    savings_usd: float
    monthly_expenses_usd: float
    profession: str | None
    experience_years: int
    age: int
    languages: str | None
    citizenship: str
    residence_status: str
    diploma_recognized: bool
    criminal_record: bool
    target_runway_months: int
    dependents: int
    created_at: datetime
