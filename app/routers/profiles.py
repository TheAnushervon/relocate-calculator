"""Профили пользователя. Каждая операция проверяет владельца прямо в SQL (user_id = текущий).

Чужой, несуществующий и архивный профиль неотличимы: везде один и тот же 404,
чтобы нельзя было перебором узнать, какие id существуют.
"""
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Response

from app.deps import Conn, CurrentUser
from app.schemas_profiles import ProfileIn, ProfileOut

router = APIRouter(prefix="/profiles", tags=["profiles"])

# bigint в БД: больший id вызвал бы ошибку БД (500) вместо понятного 422
ProfileId = Annotated[int, Path(ge=1, le=9223372036854775807)]

COLS = (
    "id, name, net_income_usd, savings_usd, monthly_expenses_usd, profession, experience_years, "
    "age, languages, citizenship, residence_status, diploma_recognized, criminal_record, "
    "target_runway_months, dependents, created_at"
)

NOT_FOUND = HTTPException(status_code=404, detail="Профиль не найден")


@router.get("", response_model=list[ProfileOut])
def list_profiles(user: CurrentUser, conn: Conn):
    return conn.execute(
        f"SELECT {COLS} FROM profiles WHERE user_id = %s AND archived_at IS NULL "
        "ORDER BY created_at DESC, id DESC",
        (user["id"],),
    ).fetchall()


@router.post("", response_model=ProfileOut, status_code=201)
def create_profile(data: ProfileIn, user: CurrentUser, conn: Conn):
    params = data.model_dump() | {"user_id": user["id"]}  # владелец всегда из токена, не из тела запроса
    return conn.execute(
        "INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, profession, "
        "experience_years, age, languages, citizenship, residence_status, diploma_recognized, "
        "criminal_record, target_runway_months, dependents) "
        "VALUES (%(user_id)s, %(name)s, %(net_income_usd)s, %(savings_usd)s, %(monthly_expenses_usd)s, "
        "%(profession)s, %(experience_years)s, %(age)s, %(languages)s, %(citizenship)s, "
        "%(residence_status)s, %(diploma_recognized)s, %(criminal_record)s, %(target_runway_months)s, %(dependents)s) "
        f"RETURNING {COLS}",
        params,
    ).fetchone()


@router.get("/{profile_id}", response_model=ProfileOut)
def get_profile(profile_id: ProfileId, user: CurrentUser, conn: Conn):
    row = conn.execute(
        f"SELECT {COLS} FROM profiles WHERE id = %s AND user_id = %s AND archived_at IS NULL",
        (profile_id, user["id"]),
    ).fetchone()
    if row is None:
        raise NOT_FOUND
    return row


@router.put("/{profile_id}", response_model=ProfileOut)
def update_profile(profile_id: ProfileId, data: ProfileIn, user: CurrentUser, conn: Conn):
    params = data.model_dump() | {"id": profile_id, "user_id": user["id"]}
    row = conn.execute(
        "UPDATE profiles SET name = %(name)s, net_income_usd = %(net_income_usd)s, "
        "savings_usd = %(savings_usd)s, monthly_expenses_usd = %(monthly_expenses_usd)s, "
        "profession = %(profession)s, experience_years = %(experience_years)s, age = %(age)s, "
        "languages = %(languages)s, citizenship = %(citizenship)s, residence_status = %(residence_status)s, "
        "diploma_recognized = %(diploma_recognized)s, criminal_record = %(criminal_record)s, "
        "target_runway_months = %(target_runway_months)s, dependents = %(dependents)s "
        f"WHERE id = %(id)s AND user_id = %(user_id)s AND archived_at IS NULL RETURNING {COLS}",
        params,
    ).fetchone()
    if row is None:
        raise NOT_FOUND
    return row


@router.delete("/{profile_id}", status_code=204)
def archive_profile(profile_id: ProfileId, user: CurrentUser, conn: Conn):
    """Архивирование: строка остаётся в БД (на неё могут ссылаться оценки), но скрыта из списка."""
    row = conn.execute(
        "UPDATE profiles SET archived_at = now() "
        "WHERE id = %s AND user_id = %s AND archived_at IS NULL RETURNING id",
        (profile_id, user["id"]),
    ).fetchone()
    if row is None:
        raise NOT_FOUND
    return Response(status_code=204)
