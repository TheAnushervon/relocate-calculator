"""GET /compare: таблица стран для одного профиля."""
import pytest

from seed import COUNTRIES
from tests.conftest import admin_headers, user_headers

PROFILE = {
    "name": "Для сравнения", "net_income_usd": 3000, "savings_usd": 8000.50, "monthly_expenses_usd": 1000,
    "age": 28, "diploma_recognized": False, "target_runway_months": 6,
}
KZ = {
    "collected_at": "2026-12-01", "cost_living_usd": 604.2, "rent_1br_usd": 396.3, "avg_net_salary_usd": 748,
    "tax_rate_pct": 10, "entry_type": "visa_free", "visa_free_days": 30,
    "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Kazakhstan",
}
CH = KZ | {"cost_living_usd": 3000, "rent_1br_usd": 2200, "tax_rate_pct": 15, "entry_type": "visa_required",
           "visa_free_days": None, "min_savings_usd": 20000,
           "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Switzerland"}
GE = KZ | {"entry_type": "visa_free", "visa_free_days": 365, "cost_living_usd": 500, "rent_1br_usd": 300,
           "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Georgia"}


def cid(client, h, code):
    return next(c["id"] for c in client.get("/countries", headers=h).json() if c["code"] == code)


def setup(client, db):
    adm = admin_headers(client, db)
    for code, ind in (("KZ", KZ), ("CH", CH), ("GE", GE)):
        assert client.post(f"/countries/{cid(client, adm, code)}/indicators", json=ind, headers=adm).status_code == 201
    usr = user_headers(client)
    pid = client.post("/profiles", json=PROFILE, headers=usr).json()["id"]
    return adm, usr, pid


def compare(client, h, pid, income=2000):
    return client.get(f"/compare?profile_id={pid}&expected_income_usd={income}", headers=h)


def test_compare_requires_login(client):
    assert client.get("/compare?profile_id=1&expected_income_usd=1").status_code == 401


def test_compare_lists_all_countries_with_data_first(client, db):
    _, usr, pid = setup(client, db)
    rows = compare(client, usr, pid).json()
    assert len(rows) == len(COUNTRIES)
    with_data = [r for r in rows if r["has_data"]]
    without = [r for r in rows if not r["has_data"]]
    assert {r["country_code"] for r in with_data} == {"KZ", "CH", "GE"}
    assert {r["country_code"] for r in without} == {c[0] for c in COUNTRIES} - {"KZ", "CH", "GE"}
    assert rows[:3] == with_data and rows[3:] == without          # страны без данных в конце
    assert all(r["verdict"] is None and r["shortfall_usd"] is None for r in without)


def test_compare_order_best_verdict_first(client, db):
    _, usr, pid = setup(client, db)
    rows = [r for r in compare(client, usr, pid).json() if r["has_data"]]
    order = {"ready": 0, "almost": 1, "not_ready": 2}
    assert [order[r["verdict"]] for r in rows] == sorted(order[r["verdict"]] for r in rows)
    assert rows[-1]["country_code"] == "CH" and rows[-1]["verdict"] == "not_ready"


def test_compare_matches_preview_for_each_country(client, db):
    _, usr, pid = setup(client, db)
    for row in [r for r in compare(client, usr, pid).json() if r["has_data"]]:
        p = client.post("/assessments/preview", headers=usr,
                        json={"profile_id": pid, "country_id": row["country_id"], "expected_income_usd": 2000}).json()
        assert row["verdict"] == p["verdict"]
        assert row["shortfall_usd"] == p["shortfall_usd"] and row["months_to_ready"] == p["months_to_ready"]
        assert row["free_money_usd"] == p["free_money_usd"] and row["runway_months"] == p["runway_months"]
        assert row["statuses"] == {i["kind"]: i["status"] for i in p["items"]}


def test_compare_uses_latest_indicator(client, db):
    adm, usr, pid = setup(client, db)
    kz = cid(client, adm, "KZ")
    client.post(f"/countries/{kz}/indicators", json=KZ | {"collected_at": "2026-12-10", "cost_living_usd": 9000}, headers=adm)
    row = next(r for r in compare(client, usr, pid).json() if r["country_code"] == "KZ")
    assert row["indicator_collected_at"] == "2026-12-10" and row["verdict"] == "not_ready"


def test_compare_skips_archived_countries(client, db):
    adm, usr, pid = setup(client, db)
    client.delete(f"/countries/{cid(client, adm, 'EC')}", headers=adm)
    assert "EC" not in {r["country_code"] for r in compare(client, usr, pid).json()}


def test_compare_other_users_profile_is_404(client, db):
    adm, usr, pid = setup(client, db)
    other = user_headers(client, "other@example.com")
    assert compare(client, other, pid).status_code == 404
    assert compare(client, adm, pid).status_code == 404
    assert compare(client, other, 999999).json() == compare(client, other, pid).json()


def test_compare_writes_nothing(client, db):
    _, usr, pid = setup(client, db)
    before = [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("assessments", "assessment_items", "profiles", "country_indicators")]
    compare(client, usr, pid)
    after = [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("assessments", "assessment_items", "profiles", "country_indicators")]
    assert before == after


@pytest.mark.parametrize("query", [
    "profile_id=1", "expected_income_usd=1", "profile_id=0&expected_income_usd=1",
    "profile_id=abc&expected_income_usd=1", "profile_id=99999999999999999999&expected_income_usd=1",
    "profile_id=1&expected_income_usd=-1", "profile_id=1&expected_income_usd=1.234", "profile_id=1&expected_income_usd=много",
    "profile_id=1&expected_income_usd=10000000000000",
])
def test_compare_validation(client, query):
    h = user_headers(client)
    assert client.get(f"/compare?{query}", headers=h).status_code == 422
