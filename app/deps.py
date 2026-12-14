"""Зависимости FastAPI: текущий пользователь и проверка роли.

Пользователь и его роль читаются из БД при каждом запросе, а не берутся из токена.
Поэтому удалённый пользователь теряет доступ сразу, а смена роли действует без повторного входа.
"""
from typing import Annotated

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings
from app.db import get_conn
from app.security import decode_access_token

_bearer = HTTPBearer(auto_error=False)

# scope="function": код после yield (COMMIT или ROLLBACK) выполняется ДО отправки ответа клиенту.
# При значении по умолчанию ("request") COMMIT шёл после ответа: клиент получал 201 раньше фиксации
# и даже если COMMIT падал. Подробности и доказательство: tests/test_commit_before_response.py.
Conn = Annotated[psycopg.Connection, Depends(get_conn, scope="function")]


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Требуется вход",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    request: Request,
    conn: Conn,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> dict:
    if creds is None:
        raise _unauthorized()
    user_id = decode_access_token(creds.credentials, get_settings().secret_key)
    if user_id is None:
        raise _unauthorized()
    user = conn.execute(
        "SELECT id, email, role FROM users WHERE id = %s", (user_id,)
    ).fetchone()
    if user is None:
        raise _unauthorized()
    return user


CurrentUser = Annotated[dict, Depends(get_current_user)]


def require_admin(user: CurrentUser) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    return user


AdminUser = Annotated[dict, Depends(require_admin)]
