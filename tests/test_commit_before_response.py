"""Ответ клиенту уходит только после COMMIT (регрессия: раньше COMMIT шёл после ответа).

Тесты работают с настоящим сервером (uvicorn в отдельном процессе), потому что TestClient дожидается
завершения всего приложения вместе с кодом после yield и этот дефект скрывает.
Для управления моментом COMMIT на тестовой БД создаётся отложенный (DEFERRABLE INITIALLY DEFERRED) триггер:
он срабатывает именно в момент COMMIT.
"""
import time

import httpx
import pytest

from tests.conftest import PASSWORD

SLOW = "PERFORM pg_sleep(1.5);"
FAIL = "RAISE EXCEPTION 'сбой на COMMIT';"


@pytest.fixture
def commit_trigger(db):
    def install(table, body_sql):
        db.execute(f"CREATE OR REPLACE FUNCTION probe_fn() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN {body_sql} RETURN NULL; END $$")
        db.execute(f"CREATE CONSTRAINT TRIGGER probe AFTER INSERT ON {table} DEFERRABLE INITIALLY DEFERRED "
                   "FOR EACH ROW EXECUTE FUNCTION probe_fn()")
        return table
    yield install
    for table in ("users", "assessments"):
        db.execute(f"DROP TRIGGER IF EXISTS probe ON {table}")
    db.execute("DROP FUNCTION IF EXISTS probe_fn()")


@pytest.fixture
def api(live_server):
    with httpx.Client(base_url=live_server, timeout=30) as c:
        yield c


def count(db, table):
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def register(api, email="u@example.com"):
    return api.post("/auth/register", json={"email": email, "password": PASSWORD})


def test_response_comes_after_commit_not_before(api, db, commit_trigger):
    commit_trigger("users", SLOW)                       # COMMIT регистрации занимает 1,5 с
    t0 = time.monotonic()
    r = register(api)
    elapsed = time.monotonic() - t0
    assert r.status_code == 201
    assert count(db, "users") == 1, "ответ получен, а запись ещё не зафиксирована"
    assert elapsed >= 1.4, f"ответ пришёл за {elapsed:.2f} с: раньше, чем завершился COMMIT"


def test_failed_commit_is_reported_as_error_not_success(api, db, commit_trigger):
    commit_trigger("users", FAIL)                       # COMMIT всегда завершается ошибкой
    r = register(api)
    assert r.status_code == 500, f"клиент получил {r.status_code}, хотя запись не сохранена"
    assert count(db, "users") == 0


def test_saved_assessment_is_visible_immediately_after_201(api, db, commit_trigger):
    # подготовка без замедления
    assert register(api).status_code == 201
    db.execute("UPDATE users SET role='admin'")
    h = {"Authorization": "Bearer " + api.post("/auth/login", json={"email": "u@example.com", "password": PASSWORD}).json()["access_token"]}
    kz = next(c["id"] for c in api.get("/countries", headers=h).json() if c["code"] == "KZ")
    assert api.post(f"/countries/{kz}/indicators", headers=h, json={
        "collected_at": "2026-12-01", "cost_living_usd": 600, "rent_1br_usd": 400, "avg_net_salary_usd": 750,
        "tax_rate_pct": 10, "entry_type": "visa_free", "visa_free_days": 30, "source_url": "https://www.numbeo.com/x"}).status_code == 201
    pid = api.post("/profiles", headers=h, json={"name": "p", "net_income_usd": 3000, "savings_usd": 8000,
                                                  "monthly_expenses_usd": 1000, "age": 28, "target_runway_months": 6}).json()["id"]
    body = {"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}

    commit_trigger("assessments", SLOW)
    r = api.post("/assessments", headers=h | {"Idempotency-Key": "k-1"}, json=body)
    assert r.status_code == 201
    assert count(db, "assessments") == 1                # сразу после 201 запись уже в БД
    assert len(api.get("/assessments", headers=h).json()) == 1


def test_failed_commit_of_assessment_is_not_201_and_retry_is_safe(api, db, commit_trigger):
    assert register(api).status_code == 201
    db.execute("UPDATE users SET role='admin'")
    h = {"Authorization": "Bearer " + api.post("/auth/login", json={"email": "u@example.com", "password": PASSWORD}).json()["access_token"]}
    kz = next(c["id"] for c in api.get("/countries", headers=h).json() if c["code"] == "KZ")
    api.post(f"/countries/{kz}/indicators", headers=h, json={
        "collected_at": "2026-12-01", "cost_living_usd": 600, "rent_1br_usd": 400, "avg_net_salary_usd": 750,
        "tax_rate_pct": 10, "entry_type": "visa_free", "visa_free_days": 30, "source_url": "https://www.numbeo.com/x"})
    pid = api.post("/profiles", headers=h, json={"name": "p", "net_income_usd": 3000, "savings_usd": 8000,
                                                  "monthly_expenses_usd": 1000, "age": 28, "target_runway_months": 6}).json()["id"]
    body = {"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}
    key = {"Authorization": h["Authorization"], "Idempotency-Key": "k-retry"}

    commit_trigger("assessments", FAIL)
    assert api.post("/assessments", headers=key, json=body).status_code == 500
    assert count(db, "assessments") == 0 and count(db, "assessment_items") == 0

    db.execute("DROP TRIGGER probe ON assessments")     # «неполадка устранена»: повтор с тем же ключом
    r = api.post("/assessments", headers=key, json=body)
    assert r.status_code == 201 and count(db, "assessments") == 1
