"""Загрузка показателей стран из data/country_indicators.csv: данные попадают в БД, не дублируются, не затирают ручные правки,
ошибка в файле не оставляет половину данных, а приложение сразу показывает оценки по всем шести странам.

Временные БД relocate_mig_<hex> создаются и удаляются фикстурой make_db.
"""
import csv
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

import migrate
from app.main import create_app
from load_indicators import DEFAULT_FILE, DataError, load, read_rows
from seed import COUNTRIES
from tests.conftest import auth, login_token, register, url_for

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def seeded(make_db):
    """БД со схемой, шестью странами и ещё без показателей."""
    url = url_for(make_db())
    assert migrate.apply_migrations(url, quiet=True) == 0
    with psycopg.connect(url, autocommit=True) as c:
        for code, name, region in COUNTRIES:
            c.execute("INSERT INTO countries (code, name, region) VALUES (%s, %s, %s)", (code, name, region))
    return url


def run_load(url, rows, **kw):
    with psycopg.connect(url) as conn:
        return load(conn, rows, **kw)


def table(url):
    with psycopg.connect(url) as c:
        return {r[0]: r[1:] for r in c.execute(
            "SELECT co.code, i.collected_at, i.cost_living_usd, i.rent_1br_usd, i.avg_net_salary_usd, i.tax_rate_pct, i.entry_type, "
            "i.visa_free_days, i.source_url, i.note FROM country_indicators i JOIN countries co ON co.id = i.country_id ORDER BY co.code")}


# ---------------------------------------------------------------- файл данных

def test_data_file_has_all_six_countries_with_source_and_date():
    rows = read_rows(DEFAULT_FILE)
    assert sorted(r["code"] for r in rows) == sorted(c[0] for c in COUNTRIES)
    for r in rows:
        assert r["source_url"].startswith("https://") and r["collected_at"] == "2026-12-18"
        assert "Numbeo" in r["note"] and "сверено" in r["note"]


def test_file_values_match_what_the_author_gave():
    """Значения, которые автор прислал (и которые сверены со страницами Wise на 18.12.2026), без допущений по налогам."""
    expected = {"KZ": (578, "332.90", "697.38"), "GE": (535, "363.86", "582.44"), "DE": (1150, "702.37", "3293"),
                "MY": (588, "272.22", "906.32"), "EC": (517, "274.47", "537.20"), "CH": (1823, "1605.16", "7053.98")}
    got = {r["code"]: (Decimal(r["cost_living_usd"]), Decimal(r["rent_1br_usd"]), Decimal(r["avg_net_salary_usd"])) for r in read_rows(DEFAULT_FILE)}
    for code, (cost, rent, salary) in expected.items():
        assert got[code] == (Decimal(cost), Decimal(rent), Decimal(salary)), code


def test_tax_rates_are_marked_as_assumptions():
    for r in read_rows(DEFAULT_FILE):
        if r["code"] != "GE":                 # в Грузии плоская ставка из источника, остальные - середина диапазона
            assert "допущение" in r["note"], r["code"]


def test_entry_rules_in_file():
    by = {r["code"]: r for r in read_rows(DEFAULT_FILE)}
    assert [(c, by[c]["entry_type"], by[c]["visa_free_days"]) for c in ("KZ", "GE", "MY", "EC")] == \
        [("KZ", "visa_free", "30"), ("GE", "visa_free", "365"), ("MY", "visa_free", "30"), ("EC", "visa_free", "90")]
    assert by["DE"]["entry_type"] == by["CH"]["entry_type"] == "visa_required"


# ---------------------------------------------------------------- загрузка

def test_load_puts_six_rows_into_database(seeded):
    stats = run_load(seeded, read_rows(DEFAULT_FILE))
    assert stats == {"inserted": len(COUNTRIES), "updated": 0, "skipped": 0}
    t = table(seeded)
    assert sorted(t) == sorted(c[0] for c in COUNTRIES)
    assert t["KZ"][1:4] == (Decimal("578.00"), Decimal("332.90"), Decimal("697.38"))
    assert t["CH"][5] == "visa_required" and t["GE"][6] == 365


def test_repeat_load_does_not_duplicate(seeded):
    run_load(seeded, read_rows(DEFAULT_FILE))
    before = table(seeded)
    assert run_load(seeded, read_rows(DEFAULT_FILE)) == {"inserted": 0, "updated": 0, "skipped": len(COUNTRIES)}
    assert table(seeded) == before


def test_manual_edit_is_not_overwritten_unless_update_requested(seeded):
    run_load(seeded, read_rows(DEFAULT_FILE))
    with psycopg.connect(seeded, autocommit=True) as c:
        c.execute("UPDATE country_indicators SET cost_living_usd = 999 WHERE country_id = (SELECT id FROM countries WHERE code = 'KZ')")
    run_load(seeded, read_rows(DEFAULT_FILE))
    assert table(seeded)["KZ"][1] == Decimal("999.00")                      # ручная правка осталась
    assert run_load(seeded, read_rows(DEFAULT_FILE), update=True) == {"inserted": 0, "updated": len(COUNTRIES), "skipped": 0}
    assert table(seeded)["KZ"][1] == Decimal("578.00")                      # --update вернул данные файла


def test_other_dates_are_kept_as_history(seeded):
    run_load(seeded, read_rows(DEFAULT_FILE))
    older = [r | {"collected_at": "2026-11-01"} for r in read_rows(DEFAULT_FILE) if r["code"] == "KZ"]
    assert run_load(seeded, older)["inserted"] == 1
    with psycopg.connect(seeded) as c:
        assert c.execute("SELECT count(*) FROM country_indicators").fetchone()[0] == len(COUNTRIES) + 1


def test_unknown_country_aborts_everything(seeded):
    rows = read_rows(DEFAULT_FILE)
    rows.append(rows[0] | {"code": "ZZ", "_line": 99})
    with pytest.raises(DataError, match="ZZ"):
        run_load(seeded, rows)
    assert table(seeded) == {}                                               # ни одной строки (одна транзакция)


def test_database_rejects_bad_row_and_nothing_is_loaded(seeded):
    rows = read_rows(DEFAULT_FILE)
    rows[3] = rows[3] | {"tax_rate_pct": "61"}
    with pytest.raises(DataError, match="база отклонила"):
        run_load(seeded, rows)
    assert table(seeded) == {}


def test_file_errors_are_reported_with_line_numbers(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("code,collected_at,cost_living_usd,rent_1br_usd,avg_net_salary_usd,tax_rate_pct,entry_type,source_url\n"
                   "KZ,2026-12-18,abc,1,1,10,visa_free,https://x\n", encoding="utf-8")
    with pytest.raises(DataError, match="строка 2.*cost_living_usd"):
        read_rows(bad)
    bad.write_text("code,collected_at\nKZ,2026-12-18\n", encoding="utf-8")
    with pytest.raises(DataError, match="нет столбцов"):
        read_rows(bad)


# ---------------------------------------------------------------- команды и приложение

def run_script(script, url, *args):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / script), "--db", url, *args], capture_output=True, text=True, cwd=ROOT)


def test_seed_command_loads_countries_and_indicators_in_one_go(make_db):
    url = url_for(make_db())
    assert migrate.apply_migrations(url, quiet=True) == 0
    r = run_script("seed.py", url)
    assert r.returncode == 0 and f"добавлено {len(COUNTRIES)}" in r.stdout, r.stdout + r.stderr
    assert len(table(url)) == len(COUNTRIES)
    again = run_script("seed.py", url)
    assert f"добавлено 0, пропущено (уже есть) {len(COUNTRIES)}" in again.stdout
    only = run_script("seed.py", url, "--no-indicators")
    assert only.returncode == 0 and "Показатели" not in only.stdout


def test_load_command_reports_error_and_loads_nothing(make_db):
    url = url_for(make_db())
    assert migrate.apply_migrations(url, quiet=True) == 0                    # стран в справочнике нет
    r = run_script("load_indicators.py", url)
    assert r.returncode == 1 and "Ничего не загружено" in r.stderr and "seed.py" in r.stderr
    assert table(url) == {}


def test_app_shows_assessments_for_all_six_countries_right_after_seed(make_db, monkeypatch):
    url = url_for(make_db())
    assert migrate.apply_migrations(url, quiet=True) == 0
    assert run_script("seed.py", url).returncode == 0
    monkeypatch.setenv("DATABASE_URL", url)
    with TestClient(create_app()) as client:
        assert register(client, "user@example.com").status_code == 201
        h = auth(login_token(client, "user@example.com"))
        pid = client.post("/profiles", headers=h, json={"name": "Демо", "net_income_usd": 3000, "savings_usd": 8000, "monthly_expenses_usd": 1000,
                                                         "age": 28, "target_runway_months": 6}).json()["id"]
        rows = client.get("/compare", headers=h, params={"profile_id": pid, "expected_income_usd": 3000}).json()
        assert len(rows) == len(COUNTRIES) and all(r["has_data"] for r in rows)
        assert {r["country_code"] for r in rows} == {c[0] for c in COUNTRIES}
        assert all(r["verdict"] in ("ready", "almost", "not_ready") for r in rows)
        kz = next(c["id"] for c in client.get("/countries", headers=h).json() if c["code"] == "KZ")
        ind = client.get(f"/countries/{kz}/indicators", headers=h).json()
        assert len(ind) == 1 and ind[0]["source_url"] == "https://wise.com/us/cost-of-living/kazakhstan" and ind[0]["cost_living_usd"] == 578


def test_ten_more_countries_match_wise_pages():
    """Значения новых стран сверены с живыми страницами Wise 18.12.2026 (расходы без аренды, аренда вне центра, чистая зарплата)."""
    expected = {"TR": (596, "436.06", "1077.73"), "AE": (1008, "1101.35", "2849.21"), "TH": (630, "293.53", "562.93"),
                "RS": (712, "354.72", "945.99"), "AM": (749, "549.16", "744.90"), "PT": (786, "808.00", "1308.18"),
                "ES": (863, "792.74", "1961.77"), "PL": (793, "569.18", "1603.35"), "VN": (394, "271.90", "413.74"),
                "MX": (704, "462.76", "773.90")}
    got = {r["code"]: (Decimal(r["cost_living_usd"]), Decimal(r["rent_1br_usd"]), Decimal(r["avg_net_salary_usd"])) for r in read_rows(DEFAULT_FILE)}
    for code, (cost, rent, salary) in expected.items():
        assert got[code] == (Decimal(cost), Decimal(rent), Decimal(salary)), code
    taxes = {r["code"]: Decimal(r["tax_rate_pct"]) for r in read_rows(DEFAULT_FILE)}
    assert (taxes["AE"], taxes["RS"], taxes["AM"]) == (0, 10, 20)             # без налога, плоские ставки
    assert all("wise.com/us/cost-of-living/" in r["source_url"] for r in read_rows(DEFAULT_FILE))
