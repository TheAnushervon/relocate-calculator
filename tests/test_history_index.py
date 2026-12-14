"""Индекс истории оценок: план запроса до и после миграции 003 на данных, где индекс имеет смысл.

На маленькой таблице PostgreSQL справедливо выбирает полный перебор, поэтому тест создаёт временную БД с 30 000 оценок
(у одного пользователя 10 000). Проверяется план ТОГО ЖЕ SQL, который выполняет приложение (history_sql).
Полный замер времени с цифрами: scripts/explain_history.py -> docs/EXPLAIN.md.
"""
import psycopg
import pytest

import migrate
from app.routers.assessments import history_sql
from tests.conftest import url_for

HEAVY = 1
REGULAR = 5


def fill(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("INSERT INTO countries (code, name) VALUES ('KZ','Казахстан'),('GE','Грузия'),('DE','Германия'),"
                  "('MY','Малайзия'),('EC','Эквадор'),('CH','Швейцария')")
        c.execute("INSERT INTO users (email, password_hash) SELECT 'u' || g || '@example.com', 'x' FROM generate_series(1, 100) g")
        c.execute("INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, age) "
                  "SELECT g, 'p', 3000, 8000, 1000, 28 FROM generate_series(1, 100) g")
        c.execute("INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, "
                  "entry_type, visa_free_days, source_url) SELECT id, '2026-12-01', 600, 400, 750, 10, 'visa_free', 30, 'https://x.example/' FROM countries")
        c.execute("""
            INSERT INTO assessments (user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot, indicators_snapshot,
                                     verdict, shortfall_usd, months_to_ready, idempotency_key, archived_at, created_at)
            SELECT u, u, 1 + (g % 6), 1 + (g % 6), 1000, '{"pad": "%s"}'::jsonb, '{"pad": "%s"}'::jsonb, 'almost', 0, 0, 'k' || u || '-' || g,
                   CASE WHEN g % 33 = 0 THEN now() END, now() - (random() * interval '730 days')
            FROM (SELECT 1 AS u, g FROM generate_series(1, 10000) g UNION ALL SELECT 2 + (g % 99) AS u, g FROM generate_series(1, 20000) g) s
        """.replace("%s", "x" * 200))
        c.execute("ANALYZE")


def plan(url: str, with_country: bool, user_id: int) -> str:
    params = {"user_id": user_id, "country_id": 3 if with_country else None, "limit": 50, "offset": 0}
    with psycopg.connect(url, autocommit=True) as c:
        return "\n".join(r[0] for r in c.execute("EXPLAIN " + history_sql(with_country), params))


def rows(url: str, with_country: bool, user_id: int, limit=50, offset=0):
    params = {"user_id": user_id, "country_id": 3 if with_country else None, "limit": limit, "offset": offset}
    with psycopg.connect(url) as c:
        return c.execute(history_sql(with_country), params).fetchall()


@pytest.fixture
def perf_db(make_db):
    url = url_for(make_db())
    assert migrate.apply_migrations(url, upto="002", quiet=True) == 0         # состояние «до» индекса
    fill(url)
    return url


CASES = [(False, HEAVY), (False, REGULAR), (True, HEAVY), (True, REGULAR)]


def test_before_index_query_needs_a_sort_and_does_not_use_it(perf_db):
    for with_country, user in CASES:
        p = plan(perf_db, with_country, user)
        assert "assessments_history_idx" not in p
        assert "Sort" in p, f"до индекса ожидалась сортировка:\n{p}"


def test_after_index_query_walks_the_index_without_sorting(perf_db):
    before = {(w, u): rows(perf_db, w, u) for w, u in CASES}
    assert migrate.apply_migrations(perf_db, upto="003", quiet=True) == 0
    with psycopg.connect(perf_db, autocommit=True) as c:
        c.execute("ANALYZE assessments")
    for with_country, user in CASES:
        p = plan(perf_db, with_country, user)
        assert "Index Scan using assessments_history_idx" in p, f"индекс не используется:\n{p}"
        assert "Sort" not in p, f"после индекса сортировка не нужна:\n{p}"
        # индекс только ускоряет: результат тот же, строка в строку
        assert rows(perf_db, with_country, user) == before[(with_country, user)]


def test_index_serves_deep_pages_with_same_results(perf_db):
    expected = rows(perf_db, False, HEAVY, limit=200, offset=0)
    assert migrate.apply_migrations(perf_db, upto="003", quiet=True) == 0
    pages = []
    for offset in range(0, 200, 50):
        pages += rows(perf_db, False, HEAVY, limit=50, offset=offset)
    assert pages == expected


def test_index_is_partial_and_ordered_like_the_query(perf_db):
    assert migrate.apply_migrations(perf_db, upto="003", quiet=True) == 0
    with psycopg.connect(perf_db) as c:
        ddl = c.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'assessments_history_idx'").fetchone()[0]
    assert "(user_id, created_at DESC, id DESC)" in ddl and "WHERE (archived_at IS NULL)" in ddl


def test_index_migration_does_not_change_data(perf_db):
    with psycopg.connect(perf_db) as c:
        before = c.execute("SELECT count(*), sum(id), max(created_at) FROM assessments").fetchone()
    assert migrate.apply_migrations(perf_db, upto="003", quiet=True) == 0
    with psycopg.connect(perf_db) as c:
        assert c.execute("SELECT count(*), sum(id), max(created_at) FROM assessments").fetchone() == before
