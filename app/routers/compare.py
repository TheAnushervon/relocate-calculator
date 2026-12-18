"""Сравнение стран для одного профиля: таблица «страна, вердикт, нехватка, срок до готовности»."""
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.deps import Conn, CurrentUser
from app.routers.assessments import BIGINT_MAX, IND_COLS, PROFILE_COLS, apply_entry_rules, compute_result

router = APIRouter(tags=["compare"])

VERDICT_RANK = {"ready": 0, "almost": 1, "not_ready": 2}


class CompareRow(BaseModel):
    country_id: int
    country_code: str
    country_name: str
    has_data: bool
    verdict: str | None = None
    shortfall_usd: float | None = None
    months_to_ready: int | None = None
    free_money_usd: float | None = None
    runway_months: float | None = None
    indicator_collected_at: str | None = None
    statuses: dict[str, str] = {}


@router.get("/compare", response_model=list[CompareRow])
def compare(
    user: CurrentUser,
    conn: Conn,
    profile_id: Annotated[int, Query(ge=1, le=BIGINT_MAX)],
    expected_income_usd: Annotated[Decimal, Query(ge=0, max_digits=12, decimal_places=2)],
):
    """Считает оценку профиля по каждой стране (по последним показателям). Ничего не записывает.

    Сначала идут страны с данными: лучший вердикт, меньше нехватка; в конце страны без показателей."""
    profile = conn.execute(
        f"SELECT {PROFILE_COLS} FROM profiles WHERE id = %s AND user_id = %s AND archived_at IS NULL",
        (profile_id, user["id"]),
    ).fetchone()
    if profile is None:
        raise HTTPException(status_code=404, detail="Профиль не найден")

    countries = conn.execute(
        "SELECT id, code, name FROM countries WHERE archived_at IS NULL ORDER BY name"
    ).fetchall()
    latest = {
        r["country_id"]: r
        for r in conn.execute(
            f"SELECT DISTINCT ON (country_id) {IND_COLS} FROM country_indicators "
            "WHERE country_id = ANY(%s) ORDER BY country_id, collected_at DESC, id DESC",
            ([c["id"] for c in countries],),
        ).fetchall()
    }
    latest = apply_entry_rules(conn, profile["citizenship"], latest)

    rows = []
    for c in countries:
        ind = latest.get(c["id"])
        if ind is None:
            rows.append(CompareRow(country_id=c["id"], country_code=c["code"], country_name=c["name"], has_data=False))
            continue
        r = compute_result(profile, ind, expected_income_usd)
        rows.append(
            CompareRow(
                country_id=c["id"], country_code=c["code"], country_name=c["name"], has_data=True,
                verdict=r.verdict, shortfall_usd=r.shortfall_usd, months_to_ready=r.months_to_ready,
                free_money_usd=r.free_money_usd, runway_months=r.runway_months,
                indicator_collected_at=ind["collected_at"].isoformat(),
                statuses={i.kind: i.status for i in r.items},
            )
        )
    rows.sort(key=lambda x: (not x.has_data, VERDICT_RANK.get(x.verdict or "", 9), x.shortfall_usd or 0, x.country_name))
    return rows
