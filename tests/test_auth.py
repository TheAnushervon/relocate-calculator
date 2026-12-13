"""Аутентификация и права доступа (фундамент для теста T6)."""
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.config import get_settings
from app.deps import AdminUser
from app.main import lifespan
from tests.conftest import PASSWORD, auth, login_token, make_token, register


# ---------- регистрация ----------

def test_register_creates_user_with_hashed_password(client, db):
    r = register(client)
    assert r.status_code == 201
    body = r.json()
    assert body["email"] == "user@example.com" and body["role"] == "user"
    assert "password" not in body and "password_hash" not in body
    stored = db.execute("SELECT password_hash FROM users WHERE id = %s", (body["id"],)).fetchone()[0]
    assert stored.startswith("$argon2") and PASSWORD not in stored


def test_register_duplicate_email_is_rejected_case_insensitive(client, db):
    assert register(client, "Mixed@Example.com").status_code == 201
    r = register(client, "mixed@example.COM")
    assert r.status_code == 409
    assert db.execute("SELECT count(*) FROM users").fetchone()[0] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "a@example.com", "password": "short"},          # короче 8
        {"email": "a@example.com", "password": "x" * 129},         # длиннее 128
        {"email": "a@example.com"},                                # нет пароля
        {"password": PASSWORD},                                    # нет email
    ],
)
def test_register_validation(client, payload):
    assert client.post("/auth/register", json=payload).status_code == 422


def test_register_cannot_choose_role(client, db):
    r = client.post(
        "/auth/register",
        json={"email": "evil@example.com", "password": PASSWORD, "role": "admin"},
    )
    assert r.status_code == 201
    assert r.json()["role"] == "user"
    assert db.execute("SELECT role FROM users WHERE email = 'evil@example.com'").fetchone()[0] == "user"


# ---------- вход ----------

def test_login_returns_token_and_me_works(client):
    register(client)
    token = login_token(client)
    r = client.get("/me", headers=auth(token))
    assert r.status_code == 200
    assert r.json()["email"] == "user@example.com"


def test_login_wrong_password_and_unknown_user_give_same_answer(client):
    register(client)
    wrong = client.post("/auth/login", json={"email": "user@example.com", "password": "wrong-password"})
    unknown = client.post("/auth/login", json={"email": "nobody@example.com", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_login_sql_injection_in_password_does_not_work(client):
    register(client)
    r = client.post("/auth/login", json={"email": "user@example.com", "password": "' OR '1'='1"})
    assert r.status_code == 401


def test_login_email_is_case_insensitive(client):
    register(client, "User@Example.com")
    r = client.post("/auth/login", json={"email": "USER@example.com", "password": PASSWORD})
    assert r.status_code == 200


# ---------- токены ----------

def test_me_requires_token(client):
    r = client.get("/me")
    assert r.status_code == 401
    assert r.headers.get("www-authenticate") == "Bearer"


@pytest.mark.parametrize("bad", ["garbage", "a.b.c", ""])
def test_me_rejects_garbage_token(client, bad):
    assert client.get("/me", headers=auth(bad)).status_code == 401


def test_me_rejects_expired_token(client):
    uid = register(client).json()["id"]
    expired = make_token(uid, get_settings().secret_key, minutes=-1)
    assert client.get("/me", headers=auth(expired)).status_code == 401


def test_me_rejects_token_signed_with_other_key(client):
    uid = register(client).json()["id"]
    forged = make_token(uid, "another-secret-key-that-is-long-enough-0123456789")
    assert client.get("/me", headers=auth(forged)).status_code == 401


def test_token_of_deleted_user_stops_working(client, db):
    register(client)
    token = login_token(client)
    db.execute("DELETE FROM users WHERE email = 'user@example.com'")
    assert client.get("/me", headers=auth(token)).status_code == 401


# ---------- роли ----------

@pytest.fixture
def admin_app():
    """Маленькое приложение с маршрутом только для admin: проверяем зависимость require_admin."""
    from app.routers import auth as auth_router

    app = FastAPI(lifespan=lifespan)
    app.include_router(auth_router.router)

    @app.get("/admin-only")
    def admin_only(user: AdminUser):
        return {"ok": True, "email": user["email"]}

    with TestClient(app) as c:
        yield c


def test_admin_route_forbidden_for_user_and_open_for_admin(admin_app, db):
    register(admin_app)
    token = login_token(admin_app)
    assert admin_app.get("/admin-only", headers=auth(token)).status_code == 403
    assert admin_app.get("/admin-only").status_code == 401

    # роль меняется в БД, токен тот же: доступ открывается без повторного входа
    db.execute("UPDATE users SET role = 'admin' WHERE email = 'user@example.com'")
    r = admin_app.get("/admin-only", headers=auth(token))
    assert r.status_code == 200 and r.json()["ok"] is True

    # и закрывается обратно
    db.execute("UPDATE users SET role = 'user' WHERE email = 'user@example.com'")
    assert admin_app.get("/admin-only", headers=auth(token)).status_code == 403


def test_health_is_public(client):
    assert client.get("/health").json() == {"status": "ok"}
