"""Новые поля после миграции 002 через API: profiles.dependents и country_indicators.min_income_usd."""
import pytest

from tests.conftest import admin_headers, user_headers

PROFILE = {"name": "П", "net_income_usd": 3000, "savings_usd": 30000, "monthly_expenses_usd": 1000, "age": 28}
CH = {
    "collected_at": "2026-12-01", "cost_living_usd": 500, "rent_1br_usd": 500, "avg_net_salary_usd": 6000, "tax_rate_pct": 0,
    "entry_type": "visa_required", "min_savings_usd": 20000, "min_income_usd": 4000,
    "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Switzerland",
}


def country_id(client, h, code="CH"):
    return next(c["id"] for c in client.get("/countries", headers=h).json() if c["code"] == code)


# ---------------------------------------------------------------- dependents

def test_dependents_default_is_zero(client):
    h = user_headers(client)
    p = client.post("/profiles", json=PROFILE, headers=h).json()
    assert p["dependents"] == 0
    assert client.get(f"/profiles/{p['id']}", headers=h).json()["dependents"] == 0
    assert client.get("/profiles", headers=h).json()[0]["dependents"] == 0


def test_dependents_saved_and_updated(client):
    h = user_headers(client)
    p = client.post("/profiles", json=PROFILE | {"dependents": 3}, headers=h).json()
    assert p["dependents"] == 3
    upd = client.put(f"/profiles/{p['id']}", json=PROFILE | {"dependents": 0}, headers=h).json()
    assert upd["dependents"] == 0
    assert client.put(f"/profiles/{p['id']}", json=PROFILE | {"dependents": 20}, headers=h).json()["dependents"] == 20


@pytest.mark.parametrize("bad", [-1, 21, 1.5, "много", None, True])
def test_dependents_validation(client, bad):
    h = user_headers(client)
    assert client.post("/profiles", json=PROFILE | {"dependents": bad}, headers=h).status_code == 422


def test_put_without_dependents_resets_to_default_like_other_optional_fields(client):
    """PUT заменяет профиль целиком (как для остальных необязательных полей): не переданное = значение по умолчанию."""
    h = user_headers(client)
    p = client.post("/profiles", json=PROFILE | {"dependents": 2}, headers=h).json()
    assert client.put(f"/profiles/{p['id']}", json=PROFILE, headers=h).json()["dependents"] == 0


def test_dependents_is_in_assessment_snapshot(client, db):
    adm = admin_headers(client, db)
    kz = country_id(client, adm, "KZ")
    client.post(f"/countries/{kz}/indicators", json=CH | {"entry_type": "visa_free", "visa_free_days": 30, "min_income_usd": None}, headers=adm)
    p = client.post("/profiles", json=PROFILE | {"dependents": 4}, headers=adm).json()
    a = client.post("/assessments", headers=adm | {"Idempotency-Key": "d1"},
                    json={"profile_id": p["id"], "country_id": kz, "expected_income_usd": 3000})
    assert a.status_code == 201 and a.json()["profile_snapshot"]["dependents"] == 4


# ---------------------------------------------------------------- min_income_usd

def test_min_income_saved_and_returned(client, db):
    adm = admin_headers(client, db)
    ch = country_id(client, adm)
    r = client.post(f"/countries/{ch}/indicators", json=CH, headers=adm)
    assert r.status_code == 201 and r.json()["min_income_usd"] == 4000
    assert client.get(f"/countries/{ch}/indicators", headers=adm).json()[0]["min_income_usd"] == 4000


def test_min_income_is_optional_and_null_by_default(client, db):
    adm = admin_headers(client, db)
    ch = country_id(client, adm)
    body = {k: v for k, v in CH.items() if k != "min_income_usd"}
    assert client.post(f"/countries/{ch}/indicators", json=body, headers=adm).json()["min_income_usd"] is None


@pytest.mark.parametrize("bad", [-1, "много", 1.234, 10**13])
def test_min_income_validation(client, db, bad):
    adm = admin_headers(client, db)
    assert client.post(f"/countries/{country_id(client, adm)}/indicators", json=CH | {"min_income_usd": bad}, headers=adm).status_code == 422


def test_min_income_can_be_updated(client, db):
    adm = admin_headers(client, db)
    ch = country_id(client, adm)
    ind = client.post(f"/countries/{ch}/indicators", json=CH, headers=adm).json()
    r = client.put(f"/countries/{ch}/indicators/{ind['id']}", json=CH | {"min_income_usd": 5500.5}, headers=adm)
    assert r.json()["min_income_usd"] == 5500.5


def test_min_income_only_admin_can_set(client):
    h = user_headers(client)
    assert client.post("/countries/1/indicators", json=CH, headers=h).status_code == 403


# ---------------------------------------------------------------- правило использует min_income в расчёте

def entry_status(client, h, pid, ch, income):
    r = client.post("/assessments/preview", headers=h, json={"profile_id": pid, "country_id": ch, "expected_income_usd": income})
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["items"] if i["kind"] == "entry")


def test_preview_fails_entry_when_income_below_visa_minimum(client, db):
    adm = admin_headers(client, db)
    ch = country_id(client, adm)
    client.post(f"/countries/{ch}/indicators", json=CH, headers=adm)
    pid = client.post("/profiles", json=PROFILE, headers=adm).json()["id"]          # сбережений хватает (30 000 >= 20 000)
    low = entry_status(client, adm, pid, ch, 3999.99)
    assert low["status"] == "fail" and "доход" in low["note"]
    assert entry_status(client, adm, pid, ch, 4000)["status"] == "warn"            # граница включается в лучший статус
    assert entry_status(client, adm, pid, ch, 9000)["status"] == "warn"


def test_without_min_income_old_behaviour_is_kept(client, db):
    adm = admin_headers(client, db)
    ch = country_id(client, adm)
    client.post(f"/countries/{ch}/indicators", json=CH | {"min_income_usd": None}, headers=adm)
    pid = client.post("/profiles", json=PROFILE, headers=adm).json()["id"]
    assert entry_status(client, adm, pid, ch, 100)["status"] == "warn"             # условия по доходу нет


def test_compare_also_uses_min_income(client, db):
    adm = admin_headers(client, db)
    ch = country_id(client, adm)
    client.post(f"/countries/{ch}/indicators", json=CH, headers=adm)
    pid = client.post("/profiles", json=PROFILE, headers=adm).json()["id"]
    row = next(r for r in client.get(f"/compare?profile_id={pid}&expected_income_usd=1000", headers=adm).json() if r["country_code"] == "CH")
    assert row["statuses"]["entry"] == "fail" and row["verdict"] == "not_ready"


def test_saved_assessment_snapshot_keeps_min_income(client, db):
    adm = admin_headers(client, db)
    ch = country_id(client, adm)
    client.post(f"/countries/{ch}/indicators", json=CH, headers=adm)
    pid = client.post("/profiles", json=PROFILE, headers=adm).json()["id"]
    a = client.post("/assessments", headers=adm | {"Idempotency-Key": "m1"},
                    json={"profile_id": pid, "country_id": ch, "expected_income_usd": 1000}).json()
    assert float(a["indicators_snapshot"]["min_income_usd"]) == 4000
    assert next(i for i in a["items"] if i["kind"] == "entry")["status"] == "fail"
