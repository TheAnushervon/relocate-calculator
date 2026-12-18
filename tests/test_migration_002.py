"""T7: миграция 002 со старыми данными.

Сценарий (как просит чек-лист): БД на схеме 001 заполнена данными -> делаем копию -> применяем миграцию к копии ->
все старые значения на месте, новые столбцы получили безопасные значения, приложение работает на старых записях.
Оригинал при этом остаётся нетронутым (доказательство, что миграция применена именно к копии).

Для теста создаются временные базы на том же сервере PostgreSQL; имена начинаются с relocate_mig_ и удаляются.
"""
import json
import shutil
from pathlib import Path

import psycopg
import pytest

import migrate
from app.main import create_app
from app.security import hash_password
from tests.conftest import PASSWORD, url_for

ROOT = Path(__file__).resolve().parent.parent


OLD_SNAPSHOT_PROFILE = {"id": 1, "name": "Старый профиль", "net_income_usd": "3000.00", "savings_usd": "8000.50",
                        "monthly_expenses_usd": "1000.00", "target_runway_months": 6}
OLD_SNAPSHOT_IND = {"id": 1, "collected_at": "2026-11-01", "cost_living_usd": "600.00", "rent_1br_usd": "400.00",
                    "tax_rate_pct": "10.00", "entry_type": "visa_free", "visa_free_days": 30, "min_savings_usd": None,
                    "source_url": "https://www.numbeo.com/old", "country": {"id": 1, "code": "KZ", "name": "Казахстан"}}


def fill_old_database(url: str) -> None:
    """Данные, как их создавало бы приложение до миграции 002 (столбцов dependents и min_income_usd ещё нет)."""
    pw = hash_password(PASSWORD)
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("INSERT INTO users (email, password_hash) VALUES ('old1@example.com', %s), ('old2@example.com', %s)", (pw, pw))
        c.execute("INSERT INTO countries (code, name, region) VALUES ('KZ', 'Казахстан', 'СНГ'), ('CH', 'Швейцария', 'Европа')")
        c.execute(
            "INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, age, archived_at) VALUES "
            "(1, 'Старый профиль', 3000, 8000.50, 1000, 28, NULL), (1, 'Архивный', 1500, 100, 900, 30, now()), "
            "(2, 'Чужой профиль', 2000, 500, 800, 40, NULL)")
        c.execute(
            "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, "
            "entry_type, visa_free_days, min_savings_usd, source_url) VALUES "
            "(1, '2026-11-01', 600, 400, 750, 10, 'visa_free', 30, NULL, 'https://www.numbeo.com/old'), "
            "(1, '2026-12-01', 610, 410, 760, 10, 'visa_free', 30, NULL, 'https://www.numbeo.com/new'), "
            "(2, '2026-12-01', 3000, 2200, 6000, 15, 'visa_required', NULL, 20000, 'https://www.numbeo.com/ch')")
        c.execute(
            "INSERT INTO assessments (user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot, "
            "indicators_snapshot, verdict, shortfall_usd, months_to_ready, idempotency_key) "
            "VALUES (1, 1, 1, 1, 2000, %s::jsonb, %s::jsonb, 'almost', 0, 0, 'old-key-1')",
            (json.dumps(OLD_SNAPSHOT_PROFILE), json.dumps(OLD_SNAPSHOT_IND)))
        for kind, status in (("budget", "pass"), ("runway", "pass"), ("entry", "warn"), ("legal", "warn")):
            c.execute("INSERT INTO assessment_items (assessment_id, kind, status, note) VALUES (1, %s, %s, 'старая запись')", (kind, status))


OLD_COLUMNS = {
    "users": "id, email, password_hash, role, created_at",
    "profiles": "id, user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, profession, experience_years, age, "
                "languages, citizenship, residence_status, diploma_recognized, criminal_record, target_runway_months, "
                "archived_at, created_at",
    "countries": "id, code, name, region, archived_at",
    "country_indicators": "id, country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, "
                          "entry_type, visa_free_days, min_savings_usd, note, source_url",
    "assessments": "id, user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot, indicators_snapshot, "
                   "verdict, shortfall_usd, months_to_ready, idempotency_key, archived_at, created_at",
    "assessment_items": "id, assessment_id, kind, status, value, threshold, note",
}


def fingerprint(url: str) -> dict:
    """Все старые столбцы всех таблиц: если после миграции хоть одно значение изменилось, это будет видно."""
    with psycopg.connect(url) as c:
        return {t: c.execute(f"SELECT {cols} FROM {t} ORDER BY id").fetchall() for t, cols in OLD_COLUMNS.items()}


def columns(url: str, table: str) -> set[str]:
    with psycopg.connect(url) as c:
        return {r[0] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,))}


@pytest.fixture
def old_and_migrated(make_db):
    """(url оригинала на схеме 001, url копии после миграции 002, отпечаток оригинала до миграции)."""
    old = make_db()
    old_url = url_for(old)
    assert migrate.apply_migrations(old_url, upto="001", quiet=True) == 0
    fill_old_database(old_url)
    before = fingerprint(old_url)
    copy = make_db(template=old)                                   # копия БД со всеми данными
    copy_url = url_for(copy)
    assert migrate.apply_migrations(copy_url, upto="002", quiet=True) == 0
    return old_url, copy_url, before


# ---------------------------------------------------------------- что происходит с данными

def test_old_database_really_has_data_and_no_new_columns(old_and_migrated):
    old_url, _, before = old_and_migrated
    assert [len(before[t]) for t in ("users", "profiles", "countries", "country_indicators", "assessments", "assessment_items")] \
        == [2, 3, 2, 3, 1, 4]
    assert "dependents" not in columns(old_url, "profiles") and "min_income_usd" not in columns(old_url, "country_indicators")


def test_migration_is_applied_to_copy_and_original_is_untouched(old_and_migrated):
    old_url, copy_url, before = old_and_migrated
    assert {"dependents"} <= columns(copy_url, "profiles") and {"min_income_usd"} <= columns(copy_url, "country_indicators")
    assert "dependents" not in columns(old_url, "profiles")         # оригинал остался на схеме 001
    assert fingerprint(old_url) == before


def test_every_old_value_survives_migration(old_and_migrated):
    _, copy_url, before = old_and_migrated
    after = fingerprint(copy_url)
    for table in before:
        assert len(after[table]) == len(before[table]), f"{table}: число строк изменилось"
        assert after[table] == before[table], f"{table}: старые значения изменились"


def test_new_columns_get_safe_values_for_old_rows(old_and_migrated):
    _, copy_url, _ = old_and_migrated
    with psycopg.connect(copy_url) as c:
        assert c.execute("SELECT count(*), count(*) FILTER (WHERE dependents = 0) FROM profiles").fetchone() == (3, 3)
        assert c.execute("SELECT count(*), count(min_income_usd) FROM country_indicators").fetchone() == (3, 0)   # NULL = «условия нет»
        assert [r[0] for r in c.execute("SELECT version FROM schema_migrations ORDER BY version")] == ["001", "002"]


def test_new_constraints_work_on_migrated_database(old_and_migrated):
    _, copy_url, _ = old_and_migrated
    with psycopg.connect(copy_url, autocommit=True) as c:
        for stmt in ("UPDATE profiles SET dependents = -1", "UPDATE profiles SET dependents = 21",
                     "UPDATE country_indicators SET min_income_usd = -5"):
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute(stmt)
        with pytest.raises(psycopg.errors.NotNullViolation):
            c.execute("UPDATE profiles SET dependents = NULL")


def test_migration_is_idempotent(old_and_migrated):
    _, copy_url, before = old_and_migrated
    assert migrate.apply_migrations(copy_url, upto="002", quiet=True) == 0       # повторный запуск ничего не меняет
    assert fingerprint(copy_url) == before
    with psycopg.connect(copy_url) as c:
        assert c.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 2


# ---------------------------------------------------------------- приложение работает на старых записях

@pytest.fixture
def old_app(old_and_migrated, monkeypatch):
    from fastapi.testclient import TestClient
    _, copy_url, _ = old_and_migrated
    # приложение запускают после полного scripts/migrate.py: догоняем более поздние миграции (003 индекс, 004 правила въезда)
    assert migrate.apply_migrations(copy_url, quiet=True) == 0
    monkeypatch.setenv("DATABASE_URL", copy_url)
    with TestClient(create_app()) as client:
        tok = client.post("/auth/login", json={"email": "old1@example.com", "password": PASSWORD}).json()["access_token"]
        yield client, {"Authorization": f"Bearer {tok}"}, copy_url


def test_app_lists_old_profiles_with_default_dependents(old_app):
    client, h, _ = old_app
    profiles = client.get("/profiles", headers=h).json()
    assert [p["name"] for p in profiles] == ["Старый профиль"]                   # архивный по-прежнему скрыт, чужой не виден
    assert profiles[0]["dependents"] == 0 and profiles[0]["savings_usd"] == 8000.5


def test_app_reads_old_assessment_with_old_snapshots(old_app):
    client, h, _ = old_app
    listing = client.get("/assessments", headers=h).json()
    assert len(listing) == 1 and listing[0]["verdict"] == "almost"
    a = client.get(f"/assessments/{listing[0]['id']}", headers=h).json()
    assert len(a["items"]) == 4
    assert a["profile_snapshot"] == OLD_SNAPSHOT_PROFILE and a["indicators_snapshot"] == OLD_SNAPSHOT_IND   # снимки не тронуты


def test_app_calculates_on_old_profile_and_old_indicators(old_app):
    client, h, _ = old_app
    pid = client.get("/profiles", headers=h).json()[0]["id"]
    kz = next(c["id"] for c in client.get("/countries", headers=h).json() if c["code"] == "KZ")
    r = client.post("/assessments/preview", headers=h, json={"profile_id": pid, "country_id": kz, "expected_income_usd": 2000})
    assert r.status_code == 200 and r.json()["indicator_collected_at"] == "2026-12-01"      # берётся последняя версия показателей


def test_app_can_save_new_data_with_new_fields_on_migrated_database(old_app):
    client, h, url = old_app
    pid = client.get("/profiles", headers=h).json()[0]["id"]
    body = {"name": "Старый профиль", "net_income_usd": 3000, "savings_usd": 8000.5, "monthly_expenses_usd": 1000, "age": 28, "dependents": 2}
    assert client.put(f"/profiles/{pid}", headers=h, json=body).json()["dependents"] == 2
    kz = next(c["id"] for c in client.get("/countries", headers=h).json() if c["code"] == "KZ")
    r = client.post("/assessments", headers=h | {"Idempotency-Key": "after-migration"},
                    json={"profile_id": pid, "country_id": kz, "expected_income_usd": 2000})
    assert r.status_code == 201
    assert r.json()["profile_snapshot"]["dependents"] == 2                                  # новая оценка запоминает новое поле
    with psycopg.connect(url) as c:
        assert c.execute("SELECT count(*) FROM assessments").fetchone()[0] == 2


# ---------------------------------------------------------------- сбой миграции

def test_failed_migration_rolls_back_completely(make_db, tmp_path, monkeypatch):
    """Вторая половина 002 с ошибкой: первая половина (ALTER profiles) тоже не должна остаться."""
    fake = tmp_path / "migrations"
    fake.mkdir()
    shutil.copy(ROOT / "migrations" / "001_init.sql", fake / "001_init.sql")
    (fake / "002_broken.sql").write_text(
        "ALTER TABLE profiles ADD COLUMN dependents INT NOT NULL DEFAULT 0;\n"
        "ALTER TABLE no_such_table ADD COLUMN x INT;\n", encoding="utf-8")
    monkeypatch.setattr(migrate, "MIGRATIONS", fake)
    url = url_for(make_db())
    fill = migrate.apply_migrations(url, upto="001", quiet=True)
    assert fill == 0
    fill_old_database(url)
    before = fingerprint(url)
    assert migrate.apply_migrations(url, quiet=True) == 1                                    # ошибка миграции
    assert "dependents" not in columns(url, "profiles")                                      # половина не применилась
    assert fingerprint(url) == before                                                        # данные целы
    with psycopg.connect(url) as c:
        assert [r[0] for r in c.execute("SELECT version FROM schema_migrations")] == ["001"]
