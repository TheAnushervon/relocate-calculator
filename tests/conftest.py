"""Общие фикстуры. Тесты работают ТОЛЬКО с отдельной БД relocate_test."""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import psycopg
import pytest
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

load_dotenv(ROOT / ".env")

TEST_URL = os.environ.get("TEST_DATABASE_URL", "")
_dbname = TEST_URL.split("?")[0].rsplit("/", 1)[-1]
if not _dbname.endswith("_test"):
    raise RuntimeError("TEST_DATABASE_URL должен указывать на БД с именем *_test: тесты очищают данные")

# приложение должно увидеть тестовую БД до импорта app
os.environ["DATABASE_URL"] = TEST_URL
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402
from migrate import apply_migrations  # noqa: E402
from seed import COUNTRIES  # noqa: E402

SEED_CODES = [c[0] for c in COUNTRIES]


@pytest.fixture(scope="session", autouse=True)
def _migrated_db():
    assert apply_migrations(TEST_URL, quiet=True) == 0
    with psycopg.connect(TEST_URL) as conn:
        for code, name, region in COUNTRIES:
            conn.execute(
                "INSERT INTO countries (code, name, region) VALUES (%s, %s, %s) ON CONFLICT (code) DO NOTHING",
                (code, name, region),
            )


@pytest.fixture(autouse=True)
def _clean_db(_migrated_db):
    """Перед каждым тестом: пустые users (и всё, что от них зависит), пустые показатели стран,
    в справочнике только 6 стартовых стран, все не в архиве."""
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE users RESTART IDENTITY CASCADE")
        conn.execute("DELETE FROM country_indicators")
        conn.execute("DELETE FROM entry_rules")
        conn.execute("DELETE FROM countries WHERE code <> ALL(%s)", (SEED_CODES,))
        conn.execute("UPDATE countries SET archived_at = NULL")
    yield


@pytest.fixture
def client():
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def client_no_raise():
    """Клиент, который возвращает 500 вместо того, чтобы пробросить исключение сервера в тест."""
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def db():
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        yield conn


# ---- помощники ----
PASSWORD = "correct-horse-battery"


def register(client, email="user@example.com", password=PASSWORD):
    return client.post("/auth/register", json={"email": email, "password": password})


def login_token(client, email="user@example.com", password=PASSWORD) -> str:
    r = client.post("/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def user_headers(client, email="user@example.com") -> dict:
    """Регистрирует обычного пользователя и возвращает заголовок с его токеном."""
    assert register(client, email).status_code == 201
    return auth(login_token(client, email))


def admin_headers(client, db, email="admin@example.com") -> dict:
    """Регистрирует пользователя, выдаёт ему роль admin в БД и возвращает заголовок с токеном."""
    assert register(client, email).status_code == 201
    db.execute("UPDATE users SET role = 'admin' WHERE email = %s", (email,))
    return auth(login_token(client, email))


def make_token(user_id: int, key: str, *, minutes: int = 60) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=minutes)}
    return jwt.encode(payload, key, algorithm="HS256")


@pytest.fixture(scope="session")
def live_server():
    """Настоящий сервер (uvicorn в отдельном процессе) на тестовой БД.

    Нужен там, где важен момент отправки ответа: TestClient дожидается завершения всего приложения
    и скрывает ошибки порядка «ответ раньше COMMIT»."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "critical"],
        cwd=ROOT, env=os.environ | {"APP_ENV": "test"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"{url}/health", timeout=1)
                break
            except Exception:
                if proc.poll() is not None:
                    raise RuntimeError("сервер для тестов не запустился")
                time.sleep(0.3)
        else:
            raise RuntimeError("сервер для тестов не ответил за 18 секунд")
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def url_for(dbname: str) -> str:
    """Адрес другой базы на том же сервере PostgreSQL, что и тестовая."""
    head, _, _ = TEST_URL.rpartition("/")
    return f"{head}/{dbname}"


@pytest.fixture
def make_db():
    """Создаёт временные базы relocate_mig_<случайно> (по желанию из шаблона) и удаляет их после теста."""
    import uuid

    from psycopg import sql
    created = []

    def create(template: str | None = None) -> str:
        name = f"relocate_mig_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(url_for("postgres"), autocommit=True) as c:
            q = sql.SQL("CREATE DATABASE {} ").format(sql.Identifier(name))
            if template:
                q += sql.SQL("TEMPLATE {}").format(sql.Identifier(template))
            c.execute(q)
        created.append(name)
        return name

    yield create
    with psycopg.connect(url_for("postgres"), autocommit=True) as c:
        for name in created:
            c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
