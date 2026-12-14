"""Пул соединений PostgreSQL и зависимость FastAPI для получения соединения."""
from collections.abc import Iterator

import psycopg
from fastapi import Request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def make_pool(database_url: str) -> ConnectionPool:
    pool = ConnectionPool(
        database_url,
        min_size=1,
        max_size=10,
        kwargs={"row_factory": dict_row},
        open=False,
    )
    pool.open(wait=True, timeout=10)
    return pool


def get_conn(request: Request) -> Iterator[psycopg.Connection]:
    """Одно соединение на запрос.

    Выход без ошибки = COMMIT, любое исключение (в том числе HTTPException) = ROLLBACK.
    Выход происходит до отправки ответа (см. scope="function" в app/deps.py): клиент не получит
    успех, пока транзакция не зафиксирована, и получит ошибку, если фиксация не удалась.
    """
    with request.app.state.pool.connection() as conn:
        yield conn
