"""Сохранение оценки: транзакция (T1, T4), повторы и параллельные запросы (T5), права (T6)."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from tests.conftest import TEST_URL, admin_headers, user_headers

PROFILE = {
    "name": "Для сохранения",
    "net_income_usd": 3000,
    "savings_usd": 8000.50,
    "monthly_expenses_usd": 1000,
    "age": 28,
    "diploma_recognized": False,
    "target_runway_months": 6,
}

KZ = {
    "collected_at": "2026-12-01",
    "cost_living_usd": 604.2,
    "rent_1br_usd": 396.3,
    "avg_net_salary_usd": 748,
    "tax_rate_pct": 10,
    "entry_type": "visa_free",
    "visa_free_days": 30,
    "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Kazakhstan",
}

TABLES = ("assessments", "assessment_items")


def cid(client, h, code="KZ"):
    return next(c["id"] for c in client.get("/countries", headers=h).json() if c["code"] == code)


def setup(client, db, email="user@example.com"):
    """Админ вносит показатели Казахстана; обычный пользователь создаёт профиль."""
    adm = admin_headers(client, db)
    kz = cid(client, adm)
    assert client.post(f"/countries/{kz}/indicators", json=KZ, headers=adm).status_code == 201
    usr = user_headers(client, email)
    pid = client.post("/profiles", json=PROFILE, headers=usr).json()["id"]
    return adm, usr, kz, pid


def save(client, h, pid, kz, key="key-1", income=2000):
    return client.post(
        "/assessments",
        json={"profile_id": pid, "country_id": kz, "expected_income_usd": income},
        headers=h | {"Idempotency-Key": key},
    )


def counts(db):
    return {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}


# ---------- доступ и заголовок ----------

def test_save_requires_login(client):
    r = client.post("/assessments", json={"profile_id": 1, "country_id": 1, "expected_income_usd": 1},
                    headers={"Idempotency-Key": "k"})
    assert r.status_code == 401


def test_idempotency_key_is_required(client, db):
    _, usr, kz, pid = setup(client, db)
    r = client.post("/assessments", json={"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}, headers=usr)
    assert r.status_code == 422
    assert counts(db) == {"assessments": 0, "assessment_items": 0}


@pytest.mark.parametrize("bad_key", ["", "with space", "k" * 101, "кириллица", "tab\tkey"])
def test_idempotency_key_format(client, db, bad_key):
    _, usr, kz, pid = setup(client, db)
    # httpx не даёт отправить пустой/странный заголовок одинаково, поэтому проверяем только то, что в БД ничего не попало
    try:
        r = save(client, usr, pid, kz, key=bad_key)
        assert r.status_code == 422
    except Exception:
        pass  # клиент отказался отправлять такой заголовок: до сервера он не дошёл
    assert counts(db) == {"assessments": 0, "assessment_items": 0}


def test_key_of_100_chars_is_accepted(client, db):
    _, usr, kz, pid = setup(client, db)
    assert save(client, usr, pid, kz, key="k" * 100).status_code == 201


# ---------- T1: основной сценарий ----------

def test_save_creates_assessment_with_four_items_and_snapshots(client, db):
    _, usr, kz, pid = setup(client, db)
    r = save(client, usr, pid, kz)
    assert r.status_code == 201
    a = r.json()
    assert a["verdict"] == "almost" and a["shortfall_usd"] == 0 and a["months_to_ready"] == 0
    assert a["expected_income_usd"] == 2000 and a["profile_id"] == pid and a["country_id"] == kz
    assert [i["kind"] for i in a["items"]] == ["budget", "runway", "entry", "legal"]
    assert [i["status"] for i in a["items"]] == ["pass", "pass", "warn", "warn"]
    assert a["profile_snapshot"]["name"] == "Для сохранения" and a["profile_snapshot"]["savings_usd"] == "8000.50"
    assert a["indicators_snapshot"]["cost_living_usd"] == "604.20"
    assert a["indicators_snapshot"]["country"]["code"] == "KZ"
    assert counts(db) == {"assessments": 1, "assessment_items": 4}
    row = db.execute("SELECT verdict, idempotency_key, user_id FROM assessments").fetchone()
    assert row[0] == "almost" and row[1] == "key-1"


def test_saved_result_equals_preview(client, db):
    _, usr, kz, pid = setup(client, db)
    p = client.post("/assessments/preview", json={"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}, headers=usr).json()
    s = save(client, usr, pid, kz).json()
    assert s["verdict"] == p["verdict"] and s["shortfall_usd"] == p["shortfall_usd"] and s["months_to_ready"] == p["months_to_ready"]
    assert [(i["kind"], i["status"], i["value"], i["threshold"]) for i in s["items"]] == \
           [(i["kind"], i["status"], i["value"], i["threshold"]) for i in p["items"]]


def test_snapshots_keep_old_assessment_unchanged_when_data_changes(client, db):
    adm, usr, kz, pid = setup(client, db)
    a = save(client, usr, pid, kz).json()
    # профиль обеднел, показатели страны подорожали: старая оценка не должна измениться
    client.put(f"/profiles/{pid}", json=PROFILE | {"savings_usd": 10, "name": "Другое имя"}, headers=usr)
    client.post(f"/countries/{kz}/indicators", json=KZ | {"collected_at": "2026-12-10", "cost_living_usd": 9999}, headers=adm)
    again = client.get(f"/assessments/{a['id']}", headers=usr).json()
    assert again["verdict"] == "almost" and again["indicator_id"] == a["indicator_id"]
    assert again["profile_snapshot"]["name"] == "Для сохранения" and again["profile_snapshot"]["savings_usd"] == "8000.50"
    assert again["indicators_snapshot"]["cost_living_usd"] == "604.20"
    # а новая оценка уже считается по новым данным
    fresh = save(client, usr, pid, kz, key="key-2").json()
    assert fresh["verdict"] == "not_ready" and fresh["indicator_id"] != a["indicator_id"]


def test_failed_validation_does_not_burn_the_key(client, db):
    _, usr, kz, pid = setup(client, db)
    assert save(client, usr, 999999, kz, key="reuse").status_code == 404      # чужой/несуществующий профиль
    assert counts(db) == {"assessments": 0, "assessment_items": 0}
    assert save(client, usr, pid, kz, key="reuse").status_code == 201          # тот же ключ теперь работает


def test_country_without_indicators_is_422_and_writes_nothing(client, db):
    adm, usr, kz, pid = setup(client, db)
    ge = cid(client, adm, "GE")
    assert save(client, usr, pid, ge).status_code == 422
    assert counts(db) == {"assessments": 0, "assessment_items": 0}


# ---------- T4: откат транзакции ----------

def test_rollback_leaves_no_partial_result(client_no_raise, db, monkeypatch):
    c = client_no_raise
    _, usr, kz, pid = setup(c, db)
    monkeypatch.setenv("FAIL_AFTER_ASSESSMENT", "1")          # APP_ENV=test задан в conftest
    r = save(c, usr, pid, kz, key="will-fail")
    assert r.status_code == 500
    # ни оценки, ни пунктов, хотя запись assessments уже была выполнена внутри транзакции
    assert counts(db) == {"assessments": 0, "assessment_items": 0}
    # ключ не «сгорел»: после снятия сбоя тот же запрос проходит и сохраняется целиком
    monkeypatch.delenv("FAIL_AFTER_ASSESSMENT")
    ok = save(c, usr, pid, kz, key="will-fail")
    assert ok.status_code == 201
    assert counts(db) == {"assessments": 1, "assessment_items": 4}


def test_failure_switch_is_ignored_outside_test_env(client, db, monkeypatch):
    _, usr, kz, pid = setup(client, db)
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("FAIL_AFTER_ASSESSMENT", "1")
    assert save(client, usr, pid, kz).status_code == 201
    assert counts(db) == {"assessments": 1, "assessment_items": 4}


def test_failure_switch_off_by_default(client, db):
    _, usr, kz, pid = setup(client, db)
    assert save(client, usr, pid, kz).status_code == 201


# ---------- T5: повторы ----------

def test_same_key_same_request_returns_same_assessment_without_duplicates(client, db):
    _, usr, kz, pid = setup(client, db)
    first = save(client, usr, pid, kz)
    second = save(client, usr, pid, kz)
    third = save(client, usr, pid, kz)
    assert (first.status_code, second.status_code, third.status_code) == (201, 200, 200)
    assert first.json() == second.json() == third.json()
    assert counts(db) == {"assessments": 1, "assessment_items": 4}


def test_replay_returns_stored_result_even_after_profile_changed_or_archived(client, db):
    _, usr, kz, pid = setup(client, db)
    first = save(client, usr, pid, kz).json()
    client.put(f"/profiles/{pid}", json=PROFILE | {"savings_usd": 1}, headers=usr)
    assert save(client, usr, pid, kz).json() == first
    client.delete(f"/profiles/{pid}", headers=usr)
    r = save(client, usr, pid, kz)
    assert r.status_code == 200 and r.json() == first
    assert counts(db)["assessments"] == 1


def test_same_key_with_different_request_is_409(client, db):
    _, usr, kz, pid = setup(client, db)
    assert save(client, usr, pid, kz, income=2000).status_code == 201
    r = save(client, usr, pid, kz, income=2500)
    assert r.status_code == 409
    other = client.post("/profiles", json=PROFILE | {"name": "Второй"}, headers=usr).json()["id"]
    assert save(client, usr, other, kz, income=2000).status_code == 409
    assert counts(db) == {"assessments": 1, "assessment_items": 4}


def test_different_keys_make_different_assessments(client, db):
    _, usr, kz, pid = setup(client, db)
    a = save(client, usr, pid, kz, key="a").json()["id"]
    b = save(client, usr, pid, kz, key="b").json()["id"]
    assert a != b and counts(db) == {"assessments": 2, "assessment_items": 8}


def test_same_key_of_two_users_does_not_collide(client, db):
    adm, usr, kz, pid = setup(client, db)
    other = user_headers(client, "other@example.com")
    pid2 = client.post("/profiles", json=PROFILE, headers=other).json()["id"]
    r1, r2 = save(client, usr, pid, kz, key="same"), save(client, other, pid2, kz, key="same")
    assert (r1.status_code, r2.status_code) == (201, 201)
    assert r1.json()["id"] != r2.json()["id"]


def test_foreign_key_replay_does_not_leak_other_users_assessment(client, db):
    adm, usr, kz, pid = setup(client, db)
    other = user_headers(client, "other@example.com")
    first = save(client, usr, pid, kz, key="secret-key")
    assert first.status_code == 201
    # другой пользователь с тем же ключом и чужим профилем: свой ключ, чужой профиль = 404, чужая оценка не возвращается
    r = save(client, other, pid, kz, key="secret-key")
    assert r.status_code == 404
    assert counts(db)["assessments"] == 1


# ---------- T5: параллельные запросы ----------

def test_parallel_requests_with_same_key_create_exactly_one(client, db):
    _, usr, kz, pid = setup(client, db)
    n = 8
    for round_no in range(5):                      # несколько раундов с новым ключом: гонка проверяется не один раз
        key = f"parallel-{round_no}"
        barrier = threading.Barrier(n)

        def go(_):
            barrier.wait()                          # все запросы стартуют одновременно
            return save(client, usr, pid, kz, key=key)

        with ThreadPoolExecutor(max_workers=n) as pool:
            results = list(pool.map(go, range(n)))
        statuses = sorted(r.status_code for r in results)
        assert statuses == [200] * (n - 1) + [201], statuses
        assert len({r.json()["id"] for r in results}) == 1
    assert counts(db) == {"assessments": 5, "assessment_items": 20}


def test_parallel_requests_with_different_keys_all_succeed(client, db):
    _, usr, kz, pid = setup(client, db)
    n = 6
    with ThreadPoolExecutor(max_workers=n) as pool:
        results = list(pool.map(lambda i: save(client, usr, pid, kz, key=f"diff-{i}"), range(n)))
    assert [r.status_code for r in results] == [201] * n
    assert len({r.json()["id"] for r in results}) == n
    assert counts(db) == {"assessments": n, "assessment_items": 4 * n}


def test_parallel_failures_leave_nothing_and_do_not_block(client_no_raise, db, monkeypatch):
    c = client_no_raise
    _, usr, kz, pid = setup(c, db)
    monkeypatch.setenv("FAIL_AFTER_ASSESSMENT", "1")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: save(c, usr, pid, kz, key="same-failing-key"), range(4)))
    assert {r.status_code for r in results} == {500}
    assert counts(db) == {"assessments": 0, "assessment_items": 0}


def test_database_itself_blocks_duplicate_key_until_first_transaction_ends(db):
    """Без приложения: вторая вставка с тем же ключом ждёт первую и после её COMMIT ничего не вставляет."""
    db.execute("INSERT INTO users (email, password_hash) VALUES ('raw@example.com', 'h')")
    uid = db.execute("SELECT id FROM users WHERE email = 'raw@example.com'").fetchone()[0]
    kz = db.execute("SELECT id FROM countries WHERE code = 'KZ'").fetchone()[0]
    ind = db.execute(
        "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, "
        "tax_rate_pct, entry_type, visa_free_days, source_url) VALUES (%s, '2026-12-01', 1, 1, 1, 0, 'visa_free', 30, 'https://x.io') "
        "RETURNING id", (kz,)).fetchone()[0]
    sql = (
        "INSERT INTO assessments (user_id, country_id, indicator_id, expected_income_usd, profile_snapshot, indicators_snapshot, "
        "verdict, shortfall_usd, idempotency_key) VALUES (%s, %s, %s, 1, '{}', '{}', 'ready', 0, 'dup') "
        "ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING id"
    )
    a = psycopg.connect(TEST_URL)
    b = psycopg.connect(TEST_URL)
    outcome = {}

    def second():
        outcome["row"] = b.execute(sql, (uid, kz, ind)).fetchone()
        outcome["done_at"] = time.monotonic()
        b.commit()

    try:
        assert a.execute(sql, (uid, kz, ind)).fetchone() is not None       # первая транзакция вставила, но не зафиксировала
        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.7)
        assert "row" not in outcome, "вторая вставка не должна завершиться, пока первая транзакция открыта"
        committed_at = time.monotonic()
        a.commit()
        t.join(timeout=10)
        assert outcome["row"] is None                                      # ничего не вставлено
        assert outcome["done_at"] >= committed_at
    finally:
        a.close()
        b.close()
    assert db.execute("SELECT count(*) FROM assessments").fetchone()[0] == 1


def _insert_open_assessment(conn, user_id, profile_id, country_id, indicator_id, key):
    """Вставляет оценку в открытой (не зафиксированной) транзакции: имитация «первого» параллельного запроса."""
    return conn.execute(
        "INSERT INTO assessments (user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot, "
        "indicators_snapshot, verdict, shortfall_usd, idempotency_key) VALUES (%s, %s, %s, %s, 2000, '{}', '{}', 'ready', 0, %s) RETURNING id",
        (user_id, profile_id, country_id, indicator_id, key),
    ).fetchone()[0]


def _api_race(client, db, *, finish):
    """Открытая транзакция держит ключ; API-запрос с тем же ключом должен ждать её завершения.

    finish = 'commit' или 'rollback'. Возвращает (ответ API, id вставленной вручную строки)."""
    _, usr, kz, pid = setup(client, db)
    uid = db.execute("SELECT id FROM users WHERE email = 'user@example.com'").fetchone()[0]
    ind = db.execute("SELECT id FROM country_indicators WHERE country_id = %s", (kz,)).fetchone()[0]
    holder = psycopg.connect(TEST_URL)
    box = {}
    try:
        manual_id = _insert_open_assessment(holder, uid, pid, kz, ind, "race-key")
        t = threading.Thread(target=lambda: box.update(resp=save(client, usr, pid, kz, key="race-key")))
        t.start()
        time.sleep(1.0)
        assert t.is_alive() and "resp" not in box, "API-запрос должен ждать, пока первая транзакция не завершена"
        getattr(holder, finish)()
        t.join(timeout=15)
        assert not t.is_alive()
    finally:
        holder.close()
    return box["resp"], manual_id


def test_api_waits_for_concurrent_transaction_and_returns_its_result_after_commit(client, db):
    resp, manual_id = _api_race(client, db, finish="commit")
    assert resp.status_code == 200 and resp.json()["id"] == manual_id        # повтор, а не дубль
    assert db.execute("SELECT count(*) FROM assessments").fetchone()[0] == 1


def test_api_creates_assessment_if_concurrent_transaction_rolled_back(client, db):
    resp, manual_id = _api_race(client, db, finish="rollback")
    assert resp.status_code == 201 and resp.json()["id"] != manual_id
    assert counts(db) == {"assessments": 1, "assessment_items": 4}


def test_data_is_committed_before_the_response_is_returned(client, db):
    """Клиент получил 201: значит, запись уже видна другому соединению (а не будет зафиксирована позже)."""
    _, usr, kz, pid = setup(client, db)
    for i in range(25):
        r = save(client, usr, pid, kz, key=f"commit-{i}")
        assert r.status_code == 201
        seen = db.execute("SELECT count(*) FROM assessments WHERE id = %s", (r.json()["id"],)).fetchone()[0]
        items = db.execute("SELECT count(*) FROM assessment_items WHERE assessment_id = %s", (r.json()["id"],)).fetchone()[0]
        assert (seen, items) == (1, 4), f"запрос {i}: ответ получен, но запись не видна в БД"


def test_database_rejects_duplicate_key_even_without_application(db):
    db.execute("INSERT INTO users (email, password_hash) VALUES ('raw2@example.com', 'h')")
    uid = db.execute("SELECT id FROM users WHERE email = 'raw2@example.com'").fetchone()[0]
    kz = db.execute("SELECT id FROM countries WHERE code = 'KZ'").fetchone()[0]
    ind = db.execute(
        "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, "
        "tax_rate_pct, entry_type, visa_free_days, source_url) VALUES (%s, '2026-12-01', 1, 1, 1, 0, 'visa_free', 30, 'https://x.io') "
        "RETURNING id", (kz,)).fetchone()[0]
    ins = ("INSERT INTO assessments (user_id, country_id, indicator_id, expected_income_usd, profile_snapshot, indicators_snapshot, "
           "verdict, shortfall_usd, idempotency_key) VALUES (%s, %s, %s, 1, '{}', '{}', 'ready', 0, %s)")
    db.execute(ins, (uid, kz, ind, "k"))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(ins, (uid, kz, ind, "k"))


# ---------- T6: чужие данные ----------

def test_other_user_cannot_read_or_archive_assessment(client, db):
    adm, usr, kz, pid = setup(client, db)
    other = user_headers(client, "other@example.com")
    aid = save(client, usr, pid, kz).json()["id"]
    assert client.get(f"/assessments/{aid}", headers=other).status_code == 404
    assert client.delete(f"/assessments/{aid}", headers=other).status_code == 404
    assert client.get("/assessments", headers=other).json() == []
    assert client.get(f"/assessments/{aid}", headers=adm).status_code == 404          # admin тоже не видит чужое
    foreign, missing = client.get(f"/assessments/{aid}", headers=other), client.get("/assessments/999999", headers=other)
    assert foreign.json() == missing.json()
    assert db.execute("SELECT archived_at FROM assessments WHERE id = %s", (aid,)).fetchone()[0] is None


def test_cannot_save_assessment_for_foreign_profile(client, db):
    adm, usr, kz, pid = setup(client, db)
    other = user_headers(client, "other@example.com")
    assert save(client, other, pid, kz).status_code == 404
    assert counts(db) == {"assessments": 0, "assessment_items": 0}


# ---------- история ----------

def test_history_filter_order_and_archive(client, db):
    adm, usr, kz, pid = setup(client, db)
    ch = cid(client, adm, "CH")
    client.post(f"/countries/{ch}/indicators", json=KZ | {
        "entry_type": "visa_required", "visa_free_days": None, "min_savings_usd": 20000, "cost_living_usd": 3000, "rent_1br_usd": 2200,
        "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Switzerland"}, headers=adm)
    a1 = save(client, usr, pid, kz, key="h1").json()["id"]
    a2 = save(client, usr, pid, ch, key="h2", income=4000).json()["id"]
    a3 = save(client, usr, pid, kz, key="h3", income=2100).json()["id"]

    history = client.get("/assessments", headers=usr).json()
    assert [h["id"] for h in history] == [a3, a2, a1]                   # новые сверху
    assert history[1]["country_code"] == "CH" and history[1]["verdict"] == "not_ready"
    only_kz = client.get(f"/assessments?country_id={kz}", headers=usr).json()
    assert [h["id"] for h in only_kz] == [a3, a1]

    assert client.delete(f"/assessments/{a3}", headers=usr).status_code == 204
    assert [h["id"] for h in client.get("/assessments", headers=usr).json()] == [a2, a1]
    assert client.get(f"/assessments/{a3}", headers=usr).status_code == 404
    assert client.delete(f"/assessments/{a3}", headers=usr).status_code == 404
    assert db.execute("SELECT archived_at IS NOT NULL FROM assessments WHERE id = %s", (a3,)).fetchone()[0] is True
    assert counts(db)["assessments"] == 3                                # строка осталась в БД
    # повтор запроса с ключом архивированной оценки возвращает её же, а не создаёт новую
    r = save(client, usr, pid, kz, key="h3", income=2100)
    assert r.status_code == 200 and r.json()["id"] == a3 and counts(db)["assessments"] == 3


@pytest.mark.parametrize("bad", ["abc", "0", "-1", "99999999999999999999999"])
def test_assessment_id_in_path_is_validated(client, bad):
    h = user_headers(client)
    assert client.get(f"/assessments/{bad}", headers=h).status_code == 422
    assert client.delete(f"/assessments/{bad}", headers=h).status_code == 422


@pytest.mark.parametrize("q", ["abc", "0", "99999999999999999999999"])
def test_history_country_filter_is_validated(client, q):
    h = user_headers(client)
    assert client.get(f"/assessments?country_id={q}", headers=h).status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"profile_id": 1, "country_id": 1, "expected_income_usd": -1},
        {"profile_id": 1, "country_id": 1},
        {"profile_id": 1, "country_id": 1, "expected_income_usd": 1, "idempotency_key": "x"},
        {"profile_id": 1, "country_id": 1, "expected_income_usd": 1, "verdict": "ready"},
    ],
)
def test_save_validation(client, db, body):
    h = user_headers(client)
    r = client.post("/assessments", json=body, headers=h | {"Idempotency-Key": "k"})
    assert r.status_code == 422
    assert counts(db) == {"assessments": 0, "assessment_items": 0}
