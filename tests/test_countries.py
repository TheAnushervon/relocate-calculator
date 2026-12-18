"""Справочник стран и показателей: читают все вошедшие, меняет только admin."""
from datetime import date, timedelta

import pytest

from seed import COUNTRIES

from tests.conftest import admin_headers, user_headers

IND = {
    "collected_at": "2026-12-01",
    "cost_living_usd": 604.2,
    "rent_1br_usd": 396.3,
    "avg_net_salary_usd": 748,
    "tax_rate_pct": 10,
    "entry_type": "visa_free",
    "visa_free_days": 30,
    "min_savings_usd": None,
    "note": "Тестовые данные",
    "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Kazakhstan",
}


def country_id(client, headers, code="KZ"):
    for c in client.get("/countries", headers=headers).json():
        if c["code"] == code:
            return c["id"]
    raise AssertionError(f"нет страны {code}")


# ---------- доступ ----------

@pytest.mark.parametrize(
    "method,url",
    [
        ("GET", "/countries"),
        ("GET", "/countries/1"),
        ("POST", "/countries"),
        ("PUT", "/countries/1"),
        ("DELETE", "/countries/1"),
        ("GET", "/countries/1/indicators"),
        ("POST", "/countries/1/indicators"),
        ("PUT", "/countries/1/indicators/1"),
        ("DELETE", "/countries/1/indicators/1"),
    ],
)
def test_countries_require_login(client, method, url):
    assert client.request(method, url, json={}).status_code == 401


def test_user_can_read_but_not_change(client):
    h = user_headers(client)
    cid = country_id(client, h)
    body = {"code": "NZ", "name": "Новая Зеландия", "region": "Кавказ"}
    assert client.get("/countries", headers=h).status_code == 200
    assert client.get(f"/countries/{cid}", headers=h).status_code == 200
    assert client.get(f"/countries/{cid}/indicators", headers=h).status_code == 200
    assert client.post("/countries", json=body, headers=h).status_code == 403
    assert client.put(f"/countries/{cid}", json=body, headers=h).status_code == 403
    assert client.delete(f"/countries/{cid}", headers=h).status_code == 403
    assert client.post(f"/countries/{cid}/indicators", json=IND, headers=h).status_code == 403
    assert client.put(f"/countries/{cid}/indicators/1", json=IND, headers=h).status_code == 403
    assert client.delete(f"/countries/{cid}/indicators/1", headers=h).status_code == 403


# ---------- страны ----------

def test_seeded_countries_are_listed_sorted_by_name(client):
    h = user_headers(client)
    data = client.get("/countries", headers=h).json()
    assert {c["code"] for c in data} == {c[0] for c in COUNTRIES}
    names = [c["name"] for c in data]
    assert names == sorted(names)


def test_admin_country_crud_and_archive(client, db):
    adm = admin_headers(client, db)
    r = client.post("/countries", json={"code": " nz ", "name": "Новая Зеландия", "region": "Кавказ"}, headers=adm)
    assert r.status_code == 201 and r.json()["code"] == "NZ"  # код нормализуется
    cid = r.json()["id"]

    upd = client.put(f"/countries/{cid}", json={"code": "NZ", "name": "Республика Новая Зеландия", "region": "Кавказ"}, headers=adm)
    assert upd.status_code == 200 and upd.json()["name"] == "Республика Новая Зеландия"

    assert client.delete(f"/countries/{cid}", headers=adm).status_code == 204
    assert cid not in [c["id"] for c in client.get("/countries", headers=adm).json()]
    assert client.get(f"/countries/{cid}", headers=adm).status_code == 404
    assert db.execute("SELECT archived_at IS NOT NULL FROM countries WHERE id = %s", (cid,)).fetchone()[0] is True


def test_country_duplicates_and_bad_codes(client, db):
    adm = admin_headers(client, db)
    assert client.post("/countries", json={"code": "kz", "name": "Другой Казахстан"}, headers=adm).status_code == 409
    assert client.post("/countries", json={"code": "NZ", "name": "Казахстан"}, headers=adm).status_code == 409
    for bad in ({"code": "KAZ", "name": "x"}, {"code": "1A", "name": "x"}, {"code": "NZ", "name": ""}, {"code": "NZ"}):
        assert client.post("/countries", json=bad, headers=adm).status_code == 422
    assert client.post("/countries", json={"code": "NZ", "name": "x", "id": 77}, headers=adm).status_code == 422
    assert client.get("/countries/99999999999999999999", headers=adm).status_code == 422
    assert client.get("/countries/999999", headers=adm).status_code == 404


# ---------- показатели ----------

def test_indicator_crud(client, db):
    adm = admin_headers(client, db)
    cid = country_id(client, adm)
    r = client.post(f"/countries/{cid}/indicators", json=IND, headers=adm)
    assert r.status_code == 201
    ind = r.json()
    assert ind["country_id"] == cid and ind["tax_rate_pct"] == 10 and ind["visa_free_days"] == 30

    # новая версия на другую дату; список: новые сверху
    newer = IND | {"collected_at": "2026-12-10", "cost_living_usd": 610}
    assert client.post(f"/countries/{cid}/indicators", json=newer, headers=adm).status_code == 201
    dates = [i["collected_at"] for i in client.get(f"/countries/{cid}/indicators", headers=adm).json()]
    assert dates == ["2026-12-10", "2026-12-01"]

    # исправление
    upd = client.put(f"/countries/{cid}/indicators/{ind['id']}", json=IND | {"note": "Исправлено"}, headers=adm)
    assert upd.status_code == 200 and upd.json()["note"] == "Исправлено"

    # удаление
    assert client.delete(f"/countries/{cid}/indicators/{ind['id']}", headers=adm).status_code == 204
    assert client.delete(f"/countries/{cid}/indicators/{ind['id']}", headers=adm).status_code == 404
    assert db.execute("SELECT count(*) FROM country_indicators").fetchone()[0] == 1


def test_indicator_same_date_conflict(client, db):
    adm = admin_headers(client, db)
    cid = country_id(client, adm)
    assert client.post(f"/countries/{cid}/indicators", json=IND, headers=adm).status_code == 201
    assert client.post(f"/countries/{cid}/indicators", json=IND, headers=adm).status_code == 409


def test_indicator_of_other_country_is_not_reachable_via_wrong_country(client, db):
    adm = admin_headers(client, db)
    kz, ge = country_id(client, adm, "KZ"), country_id(client, adm, "GE")
    ind_id = client.post(f"/countries/{kz}/indicators", json=IND, headers=adm).json()["id"]
    assert client.put(f"/countries/{ge}/indicators/{ind_id}", json=IND, headers=adm).status_code == 404
    assert client.delete(f"/countries/{ge}/indicators/{ind_id}", headers=adm).status_code == 404


def test_indicator_for_unknown_or_archived_country_is_404(client, db):
    adm = admin_headers(client, db)
    assert client.post("/countries/999999/indicators", json=IND, headers=adm).status_code == 404
    cid = country_id(client, adm, "EC")
    client.delete(f"/countries/{cid}", headers=adm)
    assert client.post(f"/countries/{cid}/indicators", json=IND, headers=adm).status_code == 404
    assert client.get(f"/countries/{cid}/indicators", headers=adm).status_code == 404


@pytest.mark.parametrize(
    "overrides",
    [
        {"cost_living_usd": -1},
        {"rent_1br_usd": -1},
        {"avg_net_salary_usd": -1},
        {"tax_rate_pct": 61},
        {"tax_rate_pct": -1},
        {"tax_rate_pct": 10.123},
        {"entry_type": "unknown"},
        {"entry_type": "visa_free", "visa_free_days": None},   # безвиз без срока
        {"visa_free_days": 0},
        {"min_savings_usd": -5},
        {"source_url": ""},
        {"source_url": "numbeo.com"},                          # не URL
        {"source_url": "javascript:alert(1)"},
        {"collected_at": (date.today() + timedelta(days=1)).isoformat()},   # будущее
        {"collected_at": "вчера"},
        {"unknown_field": 1},
    ],
)
def test_indicator_validation(client, db, overrides):
    adm = admin_headers(client, db)
    cid = country_id(client, adm)
    assert client.post(f"/countries/{cid}/indicators", json=IND | overrides, headers=adm).status_code == 422
    assert db.execute("SELECT count(*) FROM country_indicators").fetchone()[0] == 0


def test_indicator_missing_source_is_rejected(client, db):
    adm = admin_headers(client, db)
    cid = country_id(client, adm)
    body = {k: v for k, v in IND.items() if k != "source_url"}
    assert client.post(f"/countries/{cid}/indicators", json=body, headers=adm).status_code == 422


def test_visa_required_without_days_is_ok(client, db):
    adm = admin_headers(client, db)
    cid = country_id(client, adm, "DE")
    body = IND | {"entry_type": "visa_required", "visa_free_days": None, "min_savings_usd": 11000}
    r = client.post(f"/countries/{cid}/indicators", json=body, headers=adm)
    assert r.status_code == 201 and r.json()["min_savings_usd"] == 11000


def test_cannot_delete_indicator_used_by_assessment(client, db):
    adm = admin_headers(client, db)
    cid = country_id(client, adm)
    ind_id = client.post(f"/countries/{cid}/indicators", json=IND, headers=adm).json()["id"]
    uid = db.execute("SELECT id FROM users WHERE email = 'admin@example.com'").fetchone()[0]
    db.execute(
        "INSERT INTO assessments (user_id, country_id, indicator_id, expected_income_usd, profile_snapshot, "
        "indicators_snapshot, verdict, shortfall_usd, idempotency_key) "
        "VALUES (%s, %s, %s, 1000, '{}', '{}', 'ready', 0, 'k1')",
        (uid, cid, ind_id),
    )
    assert client.delete(f"/countries/{cid}/indicators/{ind_id}", headers=adm).status_code == 409
    assert db.execute("SELECT count(*) FROM country_indicators").fetchone()[0] == 1
