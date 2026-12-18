"""Условия въезда по гражданствам (миграция 004, data/entry_rules.csv): файл, загрузка, расчёт и сравнение.

Временные БД создаёт фикстура make_db и удаляет после теста.
"""
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

import migrate
from app.main import create_app
from app.scoring import IndicatorInput, ProfileInput, assess
from load_entry_rules import DEFAULT_FILE, DataError, load, read_rows
from load_indicators import read_rows as read_indicators
from seed import COUNTRIES
from tests.conftest import auth, login_token, register, url_for

ROOT = Path(__file__).resolve().parent.parent
CIS = ["AM", "AZ", "BY", "KG", "KZ", "MD", "RU", "TJ", "TM", "UZ"]
ALL_CODES = [c[0] for c in COUNTRIES]
N_RULES = len(CIS) * len(ALL_CODES)          # правило на каждое гражданство СНГ и каждую страну


@pytest.fixture
def seeded(make_db):
    """БД со схемой и шестью странами (без правил въезда)."""
    url = url_for(make_db())
    assert migrate.apply_migrations(url, quiet=True) == 0
    with psycopg.connect(url, autocommit=True) as c:
        for code, name, region in COUNTRIES:
            c.execute("INSERT INTO countries (code, name, region) VALUES (%s, %s, %s)", (code, name, region))
    return url


def run_load(url, rows, **kw):
    with psycopg.connect(url) as conn:
        return load(conn, rows, **kw)


def by_pair():
    return {(r["citizenship"], r["country_code"]): r for r in read_rows(DEFAULT_FILE)}


# ---------------------------------------------------------------- файл данных

def test_file_has_every_cis_citizenship_for_every_country():
    pairs = by_pair()
    assert len(pairs) == N_RULES and set(pairs) == {(c, k) for c in CIS for k in ALL_CODES}


def test_every_row_has_source_date_and_note():
    for r in read_rows(DEFAULT_FILE):
        assert r["source_url"].startswith("https://en.wikipedia.org/wiki/Visa_requirements_for_") and r["collected_at"] == "2026-12-18"
        assert r["note"], r


def test_known_cases_from_wikipedia():
    p = by_pair()
    seen = {k: (p[k]["entry_type"], p[k].get("visa_free_days") or "") for k in [
        ("TJ", "KZ"), ("TJ", "GE"), ("TJ", "DE"), ("MD", "DE"), ("MD", "CH"), ("UZ", "EC"), ("KG", "EC"), ("TM", "KZ"), ("RU", "MY"), ("KZ", "KZ"), ("KG", "MY")]}
    assert seen == {
        ("TJ", "KZ"): ("visa_free", "30"), ("TJ", "GE"): ("visa_free", "365"), ("TJ", "DE"): ("visa_required", ""),
        ("MD", "DE"): ("visa_free", "90"), ("MD", "CH"): ("visa_free", "90"), ("UZ", "EC"): ("evisa", ""),
        ("KG", "EC"): ("visa_required", ""), ("TM", "KZ"): ("evisa", ""), ("RU", "MY"): ("visa_free", "30"),
        ("KZ", "KZ"): ("citizen", ""), ("KG", "MY"): ("visa_free", "90")}
    assert "биометрическ" in p[("MD", "DE")]["note"]


def test_known_cases_for_the_ten_more_countries():
    p = by_pair()
    seen = {k: (p[k]["entry_type"], p[k].get("visa_free_days") or "") for k in [
        ("TJ", "TR"), ("TJ", "TH"), ("TJ", "AM"), ("RU", "TR"), ("RU", "PL"), ("RU", "MX"), ("MD", "PT"), ("AM", "AM"), ("AZ", "AM"), ("KG", "MX"), ("UZ", "RS")]}
    assert seen == {
        ("TJ", "TR"): ("visa_required", ""), ("TJ", "TH"): ("evisa", ""), ("TJ", "AM"): ("visa_free", "180"),
        ("RU", "TR"): ("visa_free", "60"), ("RU", "PL"): ("visa_required", ""), ("RU", "MX"): ("evisa", ""),
        ("MD", "PT"): ("visa_free", "90"), ("AM", "AM"): ("citizen", ""), ("AZ", "AM"): ("visa_required", ""),
        ("KG", "MX"): ("visa_required", ""), ("UZ", "RS"): seen[("UZ", "RS")]}
    assert "запрещён" in p[("RU", "PL")]["note"] and "биометрическ" in p[("MD", "PT")]["note"]


def test_tajik_rows_match_the_earlier_country_level_data():
    """Прежние данные страны были составлены для таджикского паспорта: строки TJ должны с ними совпадать."""
    old = {r["code"]: (r["entry_type"], r.get("visa_free_days") or "") for r in read_indicators(ROOT / "data" / "country_indicators.csv")}
    new = {k: (v["entry_type"], v.get("visa_free_days") or "") for (c, k), v in by_pair().items() if c == "TJ"}
    assert new == old                                              # для всех 16 стран: общее правило страны = правило для TJ


def test_germany_and_switzerland_need_visa_except_moldova():
    p = by_pair()
    for cit in CIS:
        for dest in ("DE", "CH"):
            expected = "visa_free" if cit == "MD" else "visa_required"
            assert p[(cit, dest)]["entry_type"] == expected, (cit, dest)


# ---------------------------------------------------------------- загрузка

def test_load_puts_sixty_rows_and_repeat_adds_nothing(seeded):
    assert run_load(seeded, read_rows(DEFAULT_FILE)) == {"inserted": N_RULES, "updated": 0, "skipped": 0}
    assert run_load(seeded, read_rows(DEFAULT_FILE)) == {"inserted": 0, "updated": 0, "skipped": N_RULES}
    with psycopg.connect(seeded) as c:
        assert c.execute("SELECT count(*) FROM entry_rules").fetchone()[0] == N_RULES


def test_manual_edit_survives_reload_unless_update(seeded):
    run_load(seeded, read_rows(DEFAULT_FILE))
    with psycopg.connect(seeded, autocommit=True) as c:
        c.execute("UPDATE entry_rules SET visa_free_days = 7 WHERE citizenship = 'TJ' AND country_id = (SELECT id FROM countries WHERE code = 'KZ')")
    run_load(seeded, read_rows(DEFAULT_FILE))
    q = "SELECT visa_free_days FROM entry_rules WHERE citizenship = 'TJ' AND country_id = (SELECT id FROM countries WHERE code = 'KZ')"
    with psycopg.connect(seeded) as c:
        assert c.execute(q).fetchone()[0] == 7
    assert run_load(seeded, read_rows(DEFAULT_FILE), update=True)["updated"] == N_RULES
    with psycopg.connect(seeded) as c:
        assert c.execute(q).fetchone()[0] == 30


def test_unknown_country_and_bad_row_load_nothing(seeded):
    rows = read_rows(DEFAULT_FILE)
    with pytest.raises(DataError, match="ZZ"):
        run_load(seeded, rows + [rows[0] | {"country_code": "ZZ", "citizenship": "AM", "_line": 99}])
    bad = [r | {"visa_free_days": "0"} if i == 5 else r for i, r in enumerate(rows)]
    with pytest.raises(DataError, match="база отклонила"):
        run_load(seeded, bad)
    with psycopg.connect(seeded) as c:
        assert c.execute("SELECT count(*) FROM entry_rules").fetchone()[0] == 0


def test_file_errors_have_line_numbers(tmp_path):
    f = tmp_path / "r.csv"
    head = "citizenship,country_code,collected_at,entry_type,visa_free_days,source_url\n"
    f.write_text(head + "TJ,KZ,2026-12-18,visa_free,,https://x\n", encoding="utf-8")
    with pytest.raises(DataError, match="строка 2.*visa_free_days"):
        read_rows(f)
    f.write_text(head + "TJ,KZ,2026-12-18,teleport,,https://x\n", encoding="utf-8")
    with pytest.raises(DataError, match="строка 2.*entry_type"):
        read_rows(f)
    f.write_text(head + "TJ,KZ,2026-12-18,visa_free,30,https://x\nTJ,KZ,2026-12-18,visa_free,30,https://x\n", encoding="utf-8")
    with pytest.raises(DataError, match="строка 3.*повтор"):
        read_rows(f)


def test_seed_command_loads_entry_rules(make_db):
    url = url_for(make_db())
    assert migrate.apply_migrations(url, quiet=True) == 0
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "seed.py"), "--db", url], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0 and f"Условия въезда из data/entry_rules.csv: добавлено {N_RULES}" in r.stdout, r.stdout + r.stderr
    again = subprocess.run([sys.executable, str(ROOT / "scripts" / "seed.py"), "--db", url], capture_output=True, text=True, cwd=ROOT)
    assert f"Условия въезда из data/entry_rules.csv: добавлено 0, пропущено (уже есть) {N_RULES}" in again.stdout


# ---------------------------------------------------------------- формула

PROFILE = ProfileInput(Decimal(2000), Decimal(50000), Decimal(500), True, False, 3)


def _ind(entry_type, days=None):
    return IndicatorInput(Decimal(500), Decimal(300), Decimal(10), entry_type, days)


def test_citizen_is_pass_and_unknown_is_warn_never_green():
    c = assess(PROFILE, _ind("citizen"), Decimal(5000))
    u = assess(PROFILE, _ind("unknown"), Decimal(5000))
    ent = lambda r: next(i for i in r.items if i.kind == "entry")
    assert ent(c).status == "pass" and c.verdict == "ready"
    assert ent(u).status == "warn" and "Нет данных" in ent(u).note and u.verdict == "almost"


# ---------------------------------------------------------------- приложение

@pytest.fixture
def app_client(make_db, monkeypatch):
    url = url_for(make_db())
    assert migrate.apply_migrations(url, quiet=True) == 0
    assert subprocess.run([sys.executable, str(ROOT / "scripts" / "seed.py"), "--db", url], capture_output=True, cwd=ROOT).returncode == 0
    monkeypatch.setenv("DATABASE_URL", url)
    with TestClient(create_app()) as client:
        assert register(client, "user@example.com").status_code == 201
        client.headers.update(auth(login_token(client, "user@example.com")))
        yield client, url


def make_profile(client, citizenship, name="P"):
    r = client.post("/profiles", json={"name": name, "net_income_usd": 3000, "savings_usd": 50000, "monthly_expenses_usd": 1000,
                                       "age": 28, "target_runway_months": 3, "citizenship": citizenship})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def country_id(client, code):
    return next(c["id"] for c in client.get("/countries").json() if c["code"] == code)


def entry_item(client, pid, code, income=6000):
    r = client.post("/assessments/preview", json={"profile_id": pid, "country_id": country_id(client, code), "expected_income_usd": income})
    assert r.status_code == 200, r.text
    body = r.json()
    return next(i for i in body["items"] if i["kind"] == "entry"), body


def test_entry_depends_on_citizenship(app_client):
    client, _ = app_client
    tj, kg, md = make_profile(client, "TJ", "tj"), make_profile(client, "KG", "kg"), make_profile(client, "MD", "md")
    a, _ = entry_item(client, tj, "EC"); b, _ = entry_item(client, kg, "EC")
    assert a["value"] == 90 and a["status"] == "warn"                                  # TJ: безвиз 90 дней
    assert b["status"] == "warn" and "Нужна виза" in b["note"]                         # KG: нужна виза
    d, body = entry_item(client, md, "DE")
    assert d["value"] == 90 and body["entry_citizenship"] == "MD"                      # MD в Германию без визы (90 дней)
    t, _ = entry_item(client, tj, "DE")
    assert "Нужна виза" in t["note"]                                                    # TJ в Германию нужна виза


def test_georgia_is_pass_for_all_and_home_country_is_pass(app_client):
    client, _ = app_client
    for cit in CIS:
        item, body = entry_item(client, make_profile(client, cit, f"p{cit}"), "GE")
        assert item["status"] == "pass", cit
        assert body["entry_source_url"].startswith("https://en.wikipedia.org/wiki/Visa_requirements_for_")
    kz_home, _ = entry_item(client, make_profile(client, "KZ", "home"), "KZ")
    assert kz_home["status"] == "pass" and "гражданин" in kz_home["note"]


def test_citizenship_without_data_gets_warning_not_green(app_client):
    client, _ = app_client
    item, body = entry_item(client, make_profile(client, "US", "us"), "GE")
    assert item["status"] == "warn" and "Нет данных о въезде" in item["note"] and body["entry_type"] == "unknown"


def test_saved_assessment_keeps_entry_rule_snapshot_with_source(app_client):
    client, _ = app_client
    pid = make_profile(client, "UZ")
    r = client.post("/assessments", headers={"Idempotency-Key": "k-entry-1"},
                    json={"profile_id": pid, "country_id": country_id(client, "EC"), "expected_income_usd": 4000})
    assert r.status_code == 201, r.text
    snap = r.json()["indicators_snapshot"]["entry_rule"]
    assert snap["citizenship"] == "UZ" and snap["entry_type"] == "evisa" and snap["source_url"].endswith("Uzbekistan_citizens")


def test_compare_uses_profile_citizenship(app_client):
    client, _ = app_client
    def statuses(cit):
        pid = make_profile(client, cit, f"c{cit}")
        rows = client.get("/compare", params={"profile_id": pid, "expected_income_usd": 6000}).json()
        return {r["country_code"]: r["statuses"]["entry"] for r in rows}
    ru, kz = statuses("RU"), statuses("KZ")
    assert ru["GE"] == "pass" and ru["KZ"] == "warn"            # россиянину в Казахстан 90 дней: короче года
    assert kz["KZ"] == "pass" and kz["GE"] == "pass"            # казахстанцу в Казахстан виза не нужна


def test_country_without_rules_keeps_general_rule(app_client):
    """Страна, которой нет в entry_rules, считается по прежнему общему правилу (страница страны)."""
    client, url = app_client
    with psycopg.connect(url, autocommit=True) as c:
        cid = c.execute("INSERT INTO countries (code, name) VALUES ('NZ', 'Новая Зеландия') RETURNING id").fetchone()[0]
        c.execute("INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, "
                  "entry_type, visa_free_days, source_url) VALUES (%s, '2026-12-18', 900, 600, 1500, 20, 'visa_free', 90, 'https://example.com')", (cid,))
    r = client.post("/assessments/preview", json={"profile_id": make_profile(client, "UZ"), "country_id": cid, "expected_income_usd": 3000})
    assert r.status_code == 200
    item = next(i for i in r.json()["items"] if i["kind"] == "entry")
    assert item["value"] == 90 and r.json()["entry_source_url"] is None


def test_entry_rules_endpoint_per_citizenship(app_client):
    client, url = app_client
    ids = {c["code"]: c["id"] for c in client.get("/countries").json()}
    def modes(cit):
        r = client.get("/countries/entry-rules", params={"citizenship": cit})
        assert r.status_code == 200, r.text
        return {row["country_id"]: row for row in r.json()}
    md = modes("MD")
    assert md[ids["DE"]]["mode"] == "rule" and md[ids["DE"]]["entry_type"] == "visa_free" and md[ids["DE"]]["visa_free_days"] == 90
    assert md[ids["DE"]]["source_url"].endswith("Moldovan_citizens")
    assert modes("TJ")[ids["DE"]]["entry_type"] == "visa_required"
    assert modes("KZ")[ids["KZ"]]["entry_type"] == "citizen"
    assert all(row["mode"] == "unknown" for row in modes("US").values())            # у всех стран правила есть, для US нет
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("INSERT INTO countries (code, name) VALUES ('NZ', 'Новая Зеландия')")
    nz = next(c["id"] for c in client.get("/countries").json() if c["code"] == "NZ")
    assert modes("TJ")[nz]["mode"] == "general"                                     # у новой страны правил по гражданствам нет
    assert client.get("/countries/entry-rules", params={"citizenship": "tj"}).status_code == 422
    assert client.get("/countries/entry-rules").status_code == 422
