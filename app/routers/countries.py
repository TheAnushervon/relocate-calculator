"""Справочник стран и показателей: читают все вошедшие, меняет только admin."""
from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException, Path, Response

from app.deps import AdminUser, Conn, CurrentUser
from app.schemas_countries import CountryIn, CountryOut, IndicatorIn, IndicatorOut

router = APIRouter(prefix="/countries", tags=["countries"])

BigId = Annotated[int, Path(ge=1, le=9223372036854775807)]

COUNTRY_COLS = "id, code, name, region"
IND_COLS = (
    "id, country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, "
    "entry_type, visa_free_days, min_savings_usd, min_income_usd, note, source_url"
)


def _country_or_404(conn, country_id: int) -> dict:
    row = conn.execute(
        f"SELECT {COUNTRY_COLS} FROM countries WHERE id = %s AND archived_at IS NULL", (country_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Страна не найдена")
    return row


# ---------- страны ----------

@router.get("", response_model=list[CountryOut])
def list_countries(user: CurrentUser, conn: Conn):
    return conn.execute(
        f"SELECT {COUNTRY_COLS} FROM countries WHERE archived_at IS NULL ORDER BY name"
    ).fetchall()


@router.post("", response_model=CountryOut, status_code=201)
def create_country(data: CountryIn, admin: AdminUser, conn: Conn):
    try:
        return conn.execute(
            f"INSERT INTO countries (code, name, region) VALUES (%(code)s, %(name)s, %(region)s) "
            f"RETURNING {COUNTRY_COLS}",
            data.model_dump(),
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="Страна с таким кодом или названием уже есть")


@router.get("/{country_id}", response_model=CountryOut)
def get_country(country_id: BigId, user: CurrentUser, conn: Conn):
    return _country_or_404(conn, country_id)


@router.put("/{country_id}", response_model=CountryOut)
def update_country(country_id: BigId, data: CountryIn, admin: AdminUser, conn: Conn):
    _country_or_404(conn, country_id)
    try:
        return conn.execute(
            f"UPDATE countries SET code = %(code)s, name = %(name)s, region = %(region)s "
            f"WHERE id = %(id)s RETURNING {COUNTRY_COLS}",
            data.model_dump() | {"id": country_id},
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="Страна с таким кодом или названием уже есть")


@router.delete("/{country_id}", status_code=204)
def archive_country(country_id: BigId, admin: AdminUser, conn: Conn):
    """Архивирование: на страну могут ссылаться показатели и оценки."""
    _country_or_404(conn, country_id)
    conn.execute("UPDATE countries SET archived_at = now() WHERE id = %s", (country_id,))
    return Response(status_code=204)


# ---------- показатели страны (версии по дате) ----------

@router.get("/{country_id}/indicators", response_model=list[IndicatorOut])
def list_indicators(country_id: BigId, user: CurrentUser, conn: Conn):
    _country_or_404(conn, country_id)
    return conn.execute(
        f"SELECT {IND_COLS} FROM country_indicators WHERE country_id = %s ORDER BY collected_at DESC, id DESC",
        (country_id,),
    ).fetchall()


_IND_PARAMS = (
    "%(country_id)s, %(collected_at)s, %(cost_living_usd)s, %(rent_1br_usd)s, %(avg_net_salary_usd)s, "
    "%(tax_rate_pct)s, %(entry_type)s, %(visa_free_days)s, %(min_savings_usd)s, %(min_income_usd)s, %(note)s, %(source_url)s"
)


@router.post("/{country_id}/indicators", response_model=IndicatorOut, status_code=201)
def create_indicator(country_id: BigId, data: IndicatorIn, admin: AdminUser, conn: Conn):
    _country_or_404(conn, country_id)
    try:
        return conn.execute(
            "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, "
            "avg_net_salary_usd, tax_rate_pct, entry_type, visa_free_days, min_savings_usd, min_income_usd, note, source_url) "
            f"VALUES ({_IND_PARAMS}) RETURNING {IND_COLS}",
            data.model_dump() | {"country_id": country_id},
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="На эту дату показатели страны уже есть")


@router.put("/{country_id}/indicators/{indicator_id}", response_model=IndicatorOut)
def update_indicator(country_id: BigId, indicator_id: BigId, data: IndicatorIn, admin: AdminUser, conn: Conn):
    _country_or_404(conn, country_id)
    try:
        row = conn.execute(
            "UPDATE country_indicators SET collected_at = %(collected_at)s, cost_living_usd = %(cost_living_usd)s, "
            "rent_1br_usd = %(rent_1br_usd)s, avg_net_salary_usd = %(avg_net_salary_usd)s, "
            "tax_rate_pct = %(tax_rate_pct)s, entry_type = %(entry_type)s, visa_free_days = %(visa_free_days)s, "
            "min_savings_usd = %(min_savings_usd)s, min_income_usd = %(min_income_usd)s, note = %(note)s, source_url = %(source_url)s "
            f"WHERE id = %(id)s AND country_id = %(country_id)s RETURNING {IND_COLS}",
            data.model_dump() | {"id": indicator_id, "country_id": country_id},
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="На эту дату показатели страны уже есть")
    if row is None:
        raise HTTPException(status_code=404, detail="Показатель не найден")
    return row


@router.delete("/{country_id}/indicators/{indicator_id}", status_code=204)
def delete_indicator(country_id: BigId, indicator_id: BigId, admin: AdminUser, conn: Conn):
    _country_or_404(conn, country_id)
    try:
        row = conn.execute(
            "DELETE FROM country_indicators WHERE id = %s AND country_id = %s RETURNING id",
            (indicator_id, country_id),
        ).fetchone()
    except psycopg.errors.ForeignKeyViolation:
        raise HTTPException(status_code=409, detail="Показатель используется в сохранённых оценках")
    if row is None:
        raise HTTPException(status_code=404, detail="Показатель не найден")
    return Response(status_code=204)
