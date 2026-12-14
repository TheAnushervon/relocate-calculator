"""Профили: CRUD, владелец, валидация (основа тестов T1, T2, T6)."""
import pytest

from tests.conftest import admin_headers, user_headers

VALID = {
    "name": "Базовый",
    "net_income_usd": 2500,
    "savings_usd": 8000.50,
    "monthly_expenses_usd": 900,
    "profession": "QA engineer",
    "experience_years": 4,
    "age": 28,
    "languages": "ru, en",
    "residence_status": "none",
    "diploma_recognized": False,
    "criminal_record": False,
    "target_runway_months": 6,
}


def create(client, headers, **overrides):
    return client.post("/profiles", json=VALID | overrides, headers=headers)


# ---------- доступ только после входа ----------

@pytest.mark.parametrize(
    "method,url",
    [("GET", "/profiles"), ("POST", "/profiles"), ("GET", "/profiles/1"), ("PUT", "/profiles/1"), ("DELETE", "/profiles/1")],
)
def test_profiles_require_login(client, method, url):
    assert client.request(method, url, json=VALID if method in ("POST", "PUT") else None).status_code == 401


# ---------- T1: CRUD ----------

def test_create_read_update_archive_cycle(client, db):
    h = user_headers(client)
    r = create(client, h)
    assert r.status_code == 201
    p = r.json()
    assert p["name"] == "Базовый" and p["savings_usd"] == 8000.5 and p["citizenship"] == "TJ"
    assert "user_id" not in p and "archived_at" not in p

    # просмотр: список и один профиль
    assert [x["id"] for x in client.get("/profiles", headers=h).json()] == [p["id"]]
    assert client.get(f"/profiles/{p['id']}", headers=h).json()["name"] == "Базовый"

    # изменение
    upd = client.put(f"/profiles/{p['id']}", json=VALID | {"name": "Новый", "savings_usd": 12000}, headers=h)
    assert upd.status_code == 200 and upd.json()["name"] == "Новый" and upd.json()["savings_usd"] == 12000
    row = db.execute("SELECT name, savings_usd FROM profiles WHERE id = %s", (p["id"],)).fetchone()
    assert row[0] == "Новый" and float(row[1]) == 12000

    # архивирование: из списка исчез, по id недоступен, строка в БД осталась
    assert client.delete(f"/profiles/{p['id']}", headers=h).status_code == 204
    assert client.get("/profiles", headers=h).json() == []
    assert client.get(f"/profiles/{p['id']}", headers=h).status_code == 404
    assert client.put(f"/profiles/{p['id']}", json=VALID, headers=h).status_code == 404
    assert client.delete(f"/profiles/{p['id']}", headers=h).status_code == 404
    archived = db.execute("SELECT archived_at IS NOT NULL FROM profiles WHERE id = %s", (p["id"],)).fetchone()
    assert archived[0] is True


def test_profile_belongs_to_creator_in_db(client, db):
    h = user_headers(client)
    pid = create(client, h).json()["id"]
    owner = db.execute("SELECT u.email FROM profiles p JOIN users u ON u.id = p.user_id WHERE p.id = %s", (pid,)).fetchone()
    assert owner[0] == "user@example.com"


# ---------- T6: чужие данные недоступны ----------

def test_user_cannot_see_or_change_foreign_profile(client, db):
    a = user_headers(client, "a@example.com")
    b = user_headers(client, "b@example.com")
    pid = create(client, a, name="Профиль A").json()["id"]

    # список B пуст
    assert client.get("/profiles", headers=b).json() == []

    # чтение, изменение, архивирование чужого: 404 (не 403)
    assert client.get(f"/profiles/{pid}", headers=b).status_code == 404
    assert client.put(f"/profiles/{pid}", json=VALID | {"name": "Взлом"}, headers=b).status_code == 404
    assert client.delete(f"/profiles/{pid}", headers=b).status_code == 404

    # данные A не изменились и не архивированы
    row = db.execute("SELECT name, archived_at FROM profiles WHERE id = %s", (pid,)).fetchone()
    assert row[0] == "Профиль A" and row[1] is None
    assert client.get(f"/profiles/{pid}", headers=a).status_code == 200


def test_foreign_and_missing_profile_look_identical(client):
    a = user_headers(client, "a@example.com")
    b = user_headers(client, "b@example.com")
    pid = create(client, a).json()["id"]
    foreign = client.get(f"/profiles/{pid}", headers=b)
    missing = client.get("/profiles/999999", headers=b)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_admin_has_no_special_access_to_foreign_profiles(client, db):
    a = user_headers(client, "a@example.com")
    adm = admin_headers(client, db)
    pid = create(client, a).json()["id"]
    assert client.get(f"/profiles/{pid}", headers=adm).status_code == 404
    assert client.get("/profiles", headers=adm).json() == []


def test_owner_cannot_be_set_from_request_body(client, db):
    a = user_headers(client, "a@example.com")
    user_headers(client, "b@example.com")
    b_id = db.execute("SELECT id FROM users WHERE email = 'b@example.com'").fetchone()[0]
    assert create(client, a, user_id=b_id).status_code == 422
    assert db.execute("SELECT count(*) FROM profiles").fetchone()[0] == 0


# ---------- T2: неверные и граничные данные ----------

@pytest.mark.parametrize(
    "overrides",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "я" * 81},
        {"net_income_usd": -1},
        {"savings_usd": -0.01},
        {"monthly_expenses_usd": -5},
        {"savings_usd": 10.123},            # три знака после запятой
        {"savings_usd": 10**12},            # не помещается в NUMERIC(12,2)
        {"savings_usd": "много"},
        {"age": 15},
        {"age": 101},
        {"experience_years": -1},
        {"experience_years": 61},
        {"target_runway_months": 0},
        {"target_runway_months": 37},
        {"residence_status": "citizen"},
        {"citizenship": "tj"},
        {"citizenship": "TJK"},
        {"profession": "x" * 101},
        {"id": 5},
        {"archived_at": "2020-01-01T00:00:00Z"},
    ],
)
def test_profile_validation_rejects_bad_data(client, db, overrides):
    h = user_headers(client)
    assert create(client, h, **overrides).status_code == 422
    assert db.execute("SELECT count(*) FROM profiles").fetchone()[0] == 0


@pytest.mark.parametrize("missing", ["name", "net_income_usd", "savings_usd", "monthly_expenses_usd", "age"])
def test_profile_required_fields(client, missing):
    h = user_headers(client)
    body = {k: v for k, v in VALID.items() if k != missing}
    assert client.post("/profiles", json=body, headers=h).status_code == 422


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "я" * 80},
        {"net_income_usd": 0},
        {"savings_usd": 9999999999.99},
        {"age": 16},
        {"age": 100},
        {"experience_years": 0},
        {"experience_years": 60},
        {"target_runway_months": 1},
        {"target_runway_months": 36},
    ],
)
def test_profile_boundaries_are_accepted(client, overrides):
    h = user_headers(client)
    assert create(client, h, **overrides).status_code == 201


def test_name_is_trimmed_and_sql_text_is_stored_literally(client, db):
    h = user_headers(client)
    evil = "x'); DROP TABLE users;--"
    r = create(client, h, name="  Пробелы  ", profession=evil)
    assert r.status_code == 201 and r.json()["name"] == "Пробелы" and r.json()["profession"] == evil
    assert db.execute("SELECT count(*) FROM users").fetchone()[0] == 1  # таблица на месте


@pytest.mark.parametrize("bad_id", ["abc", "0", "-1", "99999999999999999999999"])
def test_profile_id_in_path_is_validated(client, bad_id):
    h = user_headers(client)
    assert client.get(f"/profiles/{bad_id}", headers=h).status_code == 422


def test_profile_db_constraints_hold_without_api(db):
    """Прямой SQL, мимо приложения: БД всё равно отклоняет профиль без владельца и с плохой суммой."""
    import psycopg

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute(
            "INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, age) "
            "VALUES (999999, 'x', 1, 1, 1, 30)"
        )
    db.execute("INSERT INTO users (email, password_hash) VALUES ('d@example.com', 'h')")
    uid = db.execute("SELECT id FROM users WHERE email = 'd@example.com'").fetchone()[0]
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, age) "
            "VALUES (%s, 'x', -1, 1, 1, 30)",
            (uid,),
        )
