"""POST /assessments/preview: расчёт через API, права и отсутствие записи в БД."""
import pytest

from tests.conftest import admin_headers, user_headers

PROFILE = {
    "name": "Для расчёта",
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


def cid(client, h, code="KZ"):
    return next(c["id"] for c in client.get("/countries", headers=h).json() if c["code"] == code)


def setup(client, db):
    """Админ с показателями Казахстана и обычный пользователь с профилем."""
    adm = admin_headers(client, db)
    kz = cid(client, adm)
    assert client.post(f"/countries/{kz}/indicators", json=KZ, headers=adm).status_code == 201
    usr = user_headers(client)
    pid = client.post("/profiles", json=PROFILE, headers=usr).json()["id"]
    return adm, usr, kz, pid


def preview(client, h, pid, kz, income=2000):
    return client.post(
        "/assessments/preview", json={"profile_id": pid, "country_id": kz, "expected_income_usd": income}, headers=h
    )


def test_preview_requires_login(client):
    r = client.post("/assessments/preview", json={"profile_id": 1, "country_id": 1, "expected_income_usd": 1})
    assert r.status_code == 401


def test_preview_matches_hand_calculation(client, db):
    _, usr, kz, pid = setup(client, db)
    r = preview(client, usr, pid, kz)
    assert r.status_code == 200
    body = r.json()
    assert body["verdict"] == "almost"
    assert [i["kind"] for i in body["items"]] == ["budget", "runway", "entry", "legal"]
    assert [i["status"] for i in body["items"]] == ["pass", "pass", "warn", "warn"]
    assert body["net_income_usd"] == 1800.0
    assert body["monthly_cost_usd"] == 1000.5
    assert body["free_money_usd"] == 799.5
    assert body["runway_months"] == 8.0
    assert body["shortfall_usd"] == 0 and body["months_to_ready"] == 0
    assert body["indicator_collected_at"] == "2026-12-01" and body["source_url"] == KZ["source_url"]


def test_preview_uses_the_latest_indicator(client, db):
    adm, usr, kz, pid = setup(client, db)
    newer = KZ | {"collected_at": "2026-12-10", "cost_living_usd": 1604.2}   # дороже на 1000
    client.post(f"/countries/{kz}/indicators", json=newer, headers=adm)
    older = KZ | {"collected_at": "2026-11-01", "cost_living_usd": 1}
    client.post(f"/countries/{kz}/indicators", json=older, headers=adm)
    body = preview(client, usr, pid, kz).json()
    assert body["indicator_collected_at"] == "2026-12-10"
    assert body["monthly_cost_usd"] == 2000.5


def test_preview_reflects_profile_changes(client, db):
    _, usr, kz, pid = setup(client, db)
    assert preview(client, usr, pid, kz).json()["items"][1]["status"] == "pass"
    poor = PROFILE | {"savings_usd": 100}
    assert client.put(f"/profiles/{pid}", json=poor, headers=usr).status_code == 200
    body = preview(client, usr, pid, kz).json()
    assert body["items"][1]["status"] == "fail" and body["verdict"] == "not_ready"
    assert body["shortfall_usd"] == 5903.0           # 6 * 1000.5 - 100


def test_preview_writes_nothing(client, db):
    _, usr, kz, pid = setup(client, db)
    before = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("users", "profiles", "countries", "country_indicators", "assessments", "assessment_items")}
    for _ in range(3):
        assert preview(client, usr, pid, kz).status_code == 200
    after = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in before}
    assert before == after and after["assessments"] == 0


# ---------- права: чужой профиль ----------

def test_foreign_missing_and_archived_profile_are_the_same_404(client, db):
    adm, usr, kz, pid = setup(client, db)
    other = user_headers(client, "other@example.com")
    foreign = preview(client, other, pid, kz)
    missing = preview(client, other, 999999, kz)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    assert preview(client, adm, pid, kz).status_code == 404          # admin тоже не видит чужой профиль
    client.delete(f"/profiles/{pid}", headers=usr)
    assert preview(client, usr, pid, kz).status_code == 404          # архивный


# ---------- страна ----------

def test_unknown_archived_and_empty_country(client, db):
    adm, usr, kz, pid = setup(client, db)
    assert preview(client, usr, pid, 999999).status_code == 404
    ge = cid(client, adm, "GE")                                       # показателей нет
    r = preview(client, usr, pid, ge)
    assert r.status_code == 422 and "нет показателей" in r.json()["detail"]
    client.delete(f"/countries/{kz}", headers=adm)
    assert preview(client, usr, pid, kz).status_code == 404


# ---------- валидация ----------

@pytest.mark.parametrize(
    "body",
    [
        {"profile_id": 1, "country_id": 1, "expected_income_usd": -1},
        {"profile_id": 1, "country_id": 1, "expected_income_usd": 10.123},
        {"profile_id": 1, "country_id": 1, "expected_income_usd": "много"},
        {"profile_id": 1, "country_id": 1},
        {"profile_id": 1, "expected_income_usd": 1},
        {"profile_id": 0, "country_id": 1, "expected_income_usd": 1},
        {"profile_id": 99999999999999999999, "country_id": 1, "expected_income_usd": 1},
        {"profile_id": 1, "country_id": 1, "expected_income_usd": 1, "user_id": 5},
    ],
)
def test_preview_validation(client, body):
    h = user_headers(client)
    assert client.post("/assessments/preview", json=body, headers=h).status_code == 422
