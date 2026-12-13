"""Регистрация, вход и текущий пользователь."""
import psycopg
from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.deps import Conn, CurrentUser
from app.schemas import LoginIn, RegisterIn, TokenOut, UserOut
from app.security import DUMMY_HASH, create_access_token, hash_password, verify_password

router = APIRouter()


@router.post("/auth/register", response_model=UserOut, status_code=201)
def register(data: RegisterIn, conn: Conn):
    email = data.email.strip().lower()
    try:
        # Роль не принимается из запроса: через API создаются только обычные пользователи.
        user = conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id, email, role",
            (email, hash_password(data.password)),
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="Этот email уже зарегистрирован")
    return user


@router.post("/auth/login", response_model=TokenOut)
def login(data: LoginIn, conn: Conn):
    email = data.email.strip().lower()
    user = conn.execute(
        "SELECT id, password_hash FROM users WHERE email = %s", (email,)
    ).fetchone()
    # Проверяем пароль всегда, даже если пользователя нет (одинаковое время и один и тот же ответ).
    valid = verify_password(data.password, user["password_hash"] if user else DUMMY_HASH)
    if user is None or not valid:
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    settings = get_settings()
    token = create_access_token(user["id"], settings.secret_key, settings.token_ttl_minutes)
    return TokenOut(access_token=token)


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser):
    return user
