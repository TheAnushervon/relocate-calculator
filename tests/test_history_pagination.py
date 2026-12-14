"""GET /assessments: постраничная выдача (limit, offset), порядок, фильтр по стране, права."""
import pytest

from tests.conftest import admin_headers, user_headers

PROFILE = {"name": "П", "net_income_usd": 3000, "savings_usd": 30000, "monthly_expenses_usd": 1000, "age": 28}
IND = {"collected_at": "2026-12-01", "cost_living_usd": 500, "rent_1br_usd": 500, "avg_net_salary_usd": 900, "tax_rate_pct": 0,
       "entry_type": "visa_free", "visa_free_days": 365, "source_url": "https://www.numbeo.com/x"}


@pytest.fixture
def history(client, db):
    """Пользователь с 120 оценками: 60 по Казахстану и 60 по Грузии, порядок по времени известен.
    Одна оценка создаётся через API (настоящая), остальные копируются SQL-ом с другими ключами и временем."""
    adm = admin_headers(client, db)
    ids = {c["code"]: c["id"] for c in client.get("/countries", headers=adm).json()}
    for code in ("KZ", "GE"):
        assert client.post(f"/countries/{ids[code]}/indicators", json=IND, headers=adm).status_code == 201
    pid = client.post("/profiles", json=PROFILE, headers=adm).json()["id"]
    seed = client.post("/assessments", headers=adm | {"Idempotency-Key": "seed"},
                       json={"profile_id": pid, "country_id": ids["KZ"], "expected_income_usd": 2000}).json()
    db.execute(
        "INSERT INTO assessments (user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot, "
        "indicators_snapshot, verdict, shortfall_usd, months_to_ready, idempotency_key, created_at) "
        "SELECT user_id, profile_id, CASE WHEN g %% 2 = 0 THEN country_id ELSE (SELECT id FROM countries WHERE code = 'GE') END, "
        "indicator_id, 1000 + g, profile_snapshot, indicators_snapshot, verdict, shortfall_usd, months_to_ready, 'bulk-' || g, "
        "now() - (g || ' minutes')::interval FROM assessments, generate_series(1, 119) g WHERE id = %s", (seed["id"],))
    return client, adm, ids


def ids_of(resp):
    return [a["id"] for a in resp.json()]


def test_default_page_is_50_newest_first(history):
    client, h, _ = history
    r = client.get("/assessments", headers=h)
    assert r.status_code == 200 and len(r.json()) == 50
    times = [a["created_at"] for a in r.json()]
    assert times == sorted(times, reverse=True)


def test_pages_do_not_overlap_and_cover_everything(history):
    client, h, _ = history
    pages = [ids_of(client.get(f"/assessments?limit=50&offset={o}", headers=h)) for o in (0, 50, 100)]
    assert [len(p) for p in pages] == [50, 50, 20]                                            # всего 120
    flat = [i for p in pages for i in p]
    assert len(flat) == 120 and len(set(flat)) == 120                                         # ничего не потеряно и не дублируется
    assert ids_of(client.get("/assessments?limit=200", headers=h)) == flat                    # те же строки в том же порядке


def test_offset_beyond_end_returns_empty_list(history):
    client, h, _ = history
    r = client.get("/assessments?offset=500", headers=h)
    assert r.status_code == 200 and r.json() == []


def test_country_filter_is_paginated_too(history):
    client, h, ids = history
    kz = ids["KZ"]
    first = client.get(f"/assessments?country_id={kz}&limit=30", headers=h).json()
    second = client.get(f"/assessments?country_id={kz}&limit=30&offset=30", headers=h).json()
    assert len(first) == 30 and len(second) == 30
    assert {a["country_code"] for a in first + second} == {"KZ"}
    assert not {a["id"] for a in first} & {a["id"] for a in second}
    assert len(client.get(f"/assessments?country_id={kz}&limit=200", headers=h).json()) == 60


def test_order_is_stable_for_equal_timestamps(client, db):
    """Две оценки с одинаковым временем: порядок определён по id, страницы не «прыгают»."""
    adm = admin_headers(client, db)
    kz = next(c["id"] for c in client.get("/countries", headers=adm).json() if c["code"] == "KZ")
    client.post(f"/countries/{kz}/indicators", json=IND, headers=adm)
    pid = client.post("/profiles", json=PROFILE, headers=adm).json()["id"]
    for k in ("a", "b", "c"):
        client.post("/assessments", headers=adm | {"Idempotency-Key": k}, json={"profile_id": pid, "country_id": kz, "expected_income_usd": 2000})
    db.execute("UPDATE assessments SET created_at = '2026-12-01 10:00:00+00'")
    ids = ids_of(client.get("/assessments", headers=adm))
    assert ids == sorted(ids, reverse=True)
    assert ids_of(client.get("/assessments?limit=1&offset=1", headers=adm)) == [ids[1]]


def test_archived_are_not_counted_in_pages(history):
    client, h, _ = history
    first = ids_of(client.get("/assessments?limit=3", headers=h))
    assert client.delete(f"/assessments/{first[0]}", headers=h).status_code == 204
    after = ids_of(client.get("/assessments?limit=200", headers=h))
    assert len(after) == 119 and first[0] not in after


def test_pages_show_only_own_assessments(history):
    client, _, _ = history
    other = user_headers(client, "other@example.com")
    assert client.get("/assessments?limit=200", headers=other).json() == []


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "limit=-1", "limit=abc", "limit=1.5", "offset=-1", "offset=abc", "offset=1000001"])
def test_bad_paging_parameters_are_422(client, query):
    h = user_headers(client)
    assert client.get(f"/assessments?{query}", headers=h).status_code == 422


def test_history_sql_has_a_unique_tiebreak_in_order():
    """Одинаковое время у нескольких оценок: без id в сортировке страницы могли бы повторять или терять строки.
    Порядок среди равных значений SQL не гарантирует, поэтому гарантия записана в самом запросе."""
    from app.routers.assessments import history_sql
    for with_country in (False, True):
        sql = " ".join(history_sql(with_country).split())
        assert "ORDER BY a.created_at DESC, a.id DESC LIMIT" in sql
