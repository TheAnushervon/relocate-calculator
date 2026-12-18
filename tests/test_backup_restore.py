"""T8: бэкап и восстановление.

Сценарий (как просит чек-лист): БД с учебными данными -> backup.sh (pg_dump) -> данные в рабочей БД меняются ->
restore.sh в ОТДЕЛЬНУЮ БД -> отпечаток (число строк и md5 всех значений) совпадает с моментом бэкапа ->
приложение запускается на восстановленной БД и показывает те же данные, права на месте, новая запись получает свободный id.

Тест запускает настоящие скрипты scripts/backup.sh и scripts/restore.sh (pg_dump и pg_restore работают в контейнере БД).
Если контейнера relocate_db нет, тесты пропускаются. Временные БД: relocate_mig_<hex> (источник) и relocate_restore_<hex>.
"""
import json
import os
import subprocess
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

import migrate
from app.main import create_app
from db_fingerprint import diff, fingerprint
from seed import COUNTRIES
from tests.conftest import TEST_URL, auth, login_token, register, url_for

ROOT = Path(__file__).resolve().parent.parent
BACKUP = ROOT / "scripts" / "backup.sh"
RESTORE = ROOT / "scripts" / "restore.sh"

try:
    _docker_ok = subprocess.run(["docker", "exec", "relocate_db", "true"], capture_output=True, timeout=20).returncode == 0
except Exception:  # docker не установлен или не отвечает
    _docker_ok = False
pytestmark = pytest.mark.skipif(not _docker_ok, reason="контейнер relocate_db недоступен: бэкап через docker exec")

PROFILE_A = {"name": "Анна (демо)", "net_income_usd": 3000, "savings_usd": 8000.50, "monthly_expenses_usd": 1000, "age": 28,
             "diploma_recognized": False, "target_runway_months": 6, "dependents": 1}
PROFILE_A2 = PROFILE_A | {"name": "Архивный профиль Ё"}
PROFILE_B = PROFILE_A | {"name": "Борис (демо)", "savings_usd": 500}
KZ = {"collected_at": "2026-12-01", "cost_living_usd": 604.2, "rent_1br_usd": 396.3, "avg_net_salary_usd": 748, "tax_rate_pct": 10,
      "entry_type": "visa_free", "visa_free_days": 30, "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Kazakhstan"}
CH = {"collected_at": "2026-12-01", "cost_living_usd": 3000, "rent_1br_usd": 2200, "avg_net_salary_usd": 6000, "tax_rate_pct": 15,
      "entry_type": "visa_required", "min_savings_usd": 20000, "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Switzerland"}


def run(script: Path, *args: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run([str(script), *args], capture_output=True, text=True, timeout=180,
                          env=os.environ | {k: str(v) for k, v in env.items()}, cwd=ROOT)


@pytest.fixture
def restore_name():
    """Имя БД для восстановления; после теста база удаляется."""
    name = f"relocate_restore_{uuid.uuid4().hex[:8]}"
    yield name
    with psycopg.connect(url_for("postgres"), autocommit=True) as c:
        c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def source(make_db, monkeypatch):
    """БД с учебными данными, созданными через приложение: 3 пользователя, 3 профиля (один в архиве), 3 оценки (одна в архиве)."""
    name = make_db()
    url = url_for(name)
    assert migrate.apply_migrations(url, quiet=True) == 0
    with psycopg.connect(url, autocommit=True) as c:
        for code, cname, region in COUNTRIES:
            c.execute("INSERT INTO countries (code, name, region) VALUES (%s, %s, %s)", (code, cname, region))
    monkeypatch.setenv("DATABASE_URL", url)
    state = {}
    with TestClient(create_app()) as client:
        register(client, "admin@example.com")
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("UPDATE users SET role = 'admin' WHERE email = 'admin@example.com'")
        adm = auth(login_token(client, "admin@example.com"))
        ids = {c["code"]: c["id"] for c in client.get("/countries", headers=adm).json()}
        for code, body in (("KZ", KZ), ("CH", CH)):
            assert client.post(f"/countries/{ids[code]}/indicators", json=body, headers=adm).status_code == 201
        register(client, "anna@example.com")
        register(client, "boris@example.com")
        a = auth(login_token(client, "anna@example.com"))
        b = auth(login_token(client, "boris@example.com"))
        pa = client.post("/profiles", json=PROFILE_A, headers=a).json()["id"]
        pa2 = client.post("/profiles", json=PROFILE_A2, headers=a).json()["id"]
        pb = client.post("/profiles", json=PROFILE_B, headers=b).json()["id"]
        assert client.delete(f"/profiles/{pa2}", headers=a).status_code == 204
        saved = {}
        for key, pid, country, income, h in (("a-kz", pa, "KZ", 2000, a), ("a-ch", pa, "CH", 2500, a), ("b-kz", pb, "KZ", 900, b)):
            r = client.post("/assessments", headers=h | {"Idempotency-Key": key},
                            json={"profile_id": pid, "country_id": ids[country], "expected_income_usd": income})
            assert r.status_code == 201, r.text
            saved[key] = r.json()["id"]
        assert client.delete(f"/assessments/{saved['a-ch']}", headers=a).status_code == 204
        state = {"url": url, "name": name, "ids": ids, "profile_a": pa, "assessment_a": saved["a-kz"], "assessment_b": saved["b-kz"],
                 "profiles_a": client.get("/profiles", headers=a).json(),
                 "assessments_a": client.get("/assessments", headers=a).json(),
                 "assessment_a_full": client.get(f"/assessments/{saved['a-kz']}", headers=a).json()}
    return state


def do_backup(src: dict, tmp_path: Path) -> Path:
    r = run(BACKUP, BACKUP_DB=src["name"], BACKUP_DIR=tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    dumps = list(tmp_path.glob("*.dump"))
    assert len(dumps) == 1
    return dumps[0]


def test_source_database_really_has_demo_data(source):
    fp = fingerprint(source["url"])
    counts = {t: v["count"] for t, v in fp["tables"].items()}
    assert counts["users"] == 3 and counts["profiles"] == 3 and counts["assessments"] == 3 and counts["assessment_items"] == 12
    assert counts["country_indicators"] == 2 and counts["countries"] == len(COUNTRIES)


def test_backup_creates_dump_and_fingerprint_equal_to_database(source, tmp_path):
    dump = do_backup(source, tmp_path)
    assert dump.stat().st_size > 5000
    saved = json.loads(Path(f"{dump}.fingerprint.json").read_text(encoding="utf-8"))
    assert saved == fingerprint(source["url"])
    # дамп читается pg_restore: в оглавлении есть данные всех шести таблиц
    toc = subprocess.run(["docker", "exec", "-i", "relocate_db", "pg_restore", "--list"], stdin=dump.open("rb"),
                         capture_output=True, text=True).stdout
    for table in ("users", "profiles", "countries", "country_indicators", "assessments", "assessment_items"):
        assert f"TABLE DATA public {table} " in toc


def test_restore_gives_same_data_as_at_backup_time(source, tmp_path, restore_name):
    dump = do_backup(source, tmp_path)
    saved = json.loads(Path(f"{dump}.fingerprint.json").read_text(encoding="utf-8"))
    with psycopg.connect(source["url"], autocommit=True) as c:          # после бэкапа рабочая БД меняется
        c.execute("UPDATE profiles SET name = 'Изменено после бэкапа' WHERE id = %s", (source["profile_a"],))
        c.execute("DELETE FROM assessment_items WHERE assessment_id = %s", (source["assessment_b"],))
    assert diff(saved, fingerprint(source["url"]))                       # рабочая БД теперь отличается от бэкапа

    r = run(RESTORE, str(dump), RESTORE_DB=restore_name)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Отпечатки совпали" in r.stdout
    restored = fingerprint(url_for(restore_name))
    assert diff(saved, restored) == []                                    # восстановлено состояние момента бэкапа, а не текущее
    assert restored != fingerprint(source["url"])
    with psycopg.connect(url_for(restore_name)) as c:
        assert c.execute("SELECT name FROM profiles WHERE id = %s", (source["profile_a"],)).fetchone()[0] == "Анна (демо)"


def test_app_works_on_restored_database(source, tmp_path, restore_name, monkeypatch):
    dump = do_backup(source, tmp_path)
    assert run(RESTORE, str(dump), RESTORE_DB=restore_name).returncode == 0
    monkeypatch.setenv("DATABASE_URL", url_for(restore_name))
    with TestClient(create_app()) as client:
        a = auth(login_token(client, "anna@example.com"))               # пароли (хэши) восстановились: вход работает
        b = auth(login_token(client, "boris@example.com"))
        assert client.get("/profiles", headers=a).json() == source["profiles_a"]            # архивный по-прежнему скрыт
        assert client.get("/assessments", headers=a).json() == source["assessments_a"]
        full = client.get(f"/assessments/{source['assessment_a']}", headers=a).json()
        assert full == source["assessment_a_full"]                                          # снимки JSONB и пункты те же
        assert client.get(f"/assessments/{source['assessment_b']}", headers=a).status_code == 404   # права не потеряны
        assert client.get(f"/assessments/{source['assessment_a']}", headers=b).status_code == 404
        # новая запись получает свободный id (счётчики восстановлены), повтор ключа работает как раньше
        r = client.post("/assessments", headers=a | {"Idempotency-Key": "after-restore"},
                        json={"profile_id": source["profile_a"], "country_id": source["ids"]["KZ"], "expected_income_usd": 1800})
        assert r.status_code == 201 and r.json()["id"] > source["assessment_b"]
        again = client.post("/assessments", headers=a | {"Idempotency-Key": "a-kz"},
                            json={"profile_id": source["profile_a"], "country_id": source["ids"]["KZ"], "expected_income_usd": 2000})
        assert again.status_code == 200 and again.json()["id"] == source["assessment_a"]


# ---------------------------------------------------------------- проверка не пустая: ошибки ловятся

def test_fingerprint_notices_one_changed_value(source, tmp_path, restore_name):
    dump = do_backup(source, tmp_path)
    assert run(RESTORE, str(dump), RESTORE_DB=restore_name).returncode == 0
    with psycopg.connect(url_for(restore_name), autocommit=True) as c:
        c.execute("UPDATE country_indicators SET cost_living_usd = cost_living_usd + 0.01 WHERE id = 1")
    saved = json.loads(Path(f"{dump}.fingerprint.json").read_text(encoding="utf-8"))
    problems = diff(saved, fingerprint(url_for(restore_name)))
    assert len(problems) == 1 and "country_indicators" in problems[0]


def test_restore_reports_failure_when_fingerprint_does_not_match(source, tmp_path, restore_name):
    dump = do_backup(source, tmp_path)
    fp_file = Path(f"{dump}.fingerprint.json")
    fp = json.loads(fp_file.read_text(encoding="utf-8"))
    fp["tables"]["users"]["count"] += 1                                  # «ожидали» на одного пользователя больше
    fp_file.write_text(json.dumps(fp), encoding="utf-8")
    r = run(RESTORE, str(dump), RESTORE_DB=restore_name)
    assert r.returncode == 1 and "ОТЛИЧИЯ" in r.stdout and "users" in r.stdout


def test_restore_overwrites_existing_target(source, tmp_path, restore_name):
    """Повторное восстановление в ту же БД (так будет на защите): лишние данные в ней не остаются."""
    dump = do_backup(source, tmp_path)
    assert run(RESTORE, str(dump), RESTORE_DB=restore_name).returncode == 0
    with psycopg.connect(url_for(restore_name), autocommit=True) as c:
        c.execute("INSERT INTO users (email, password_hash) VALUES ('lishniy@example.com', 'x')")
    saved = json.loads(Path(f"{dump}.fingerprint.json").read_text(encoding="utf-8"))
    assert diff(saved, fingerprint(url_for(restore_name)))
    r = run(RESTORE, str(dump), RESTORE_DB=restore_name)
    assert r.returncode == 0, r.stdout + r.stderr
    assert diff(saved, fingerprint(url_for(restore_name))) == []


def test_fingerprint_notices_changed_id_counter(source, tmp_path, restore_name):
    """Строки те же, а счётчик id другой (так бывает после откатов): отпечаток это замечает."""
    dump = do_backup(source, tmp_path)
    assert run(RESTORE, str(dump), RESTORE_DB=restore_name).returncode == 0
    with psycopg.connect(url_for(restore_name), autocommit=True) as c:
        c.execute("SELECT setval('users_id_seq', 1000)")
    saved = json.loads(Path(f"{dump}.fingerprint.json").read_text(encoding="utf-8"))
    problems = diff(saved, fingerprint(url_for(restore_name)))
    assert len(problems) == 1 and "users_id_seq" in problems[0]


def test_backup_fails_if_data_changes_during_copy(source, tmp_path):
    """Бэкап с «движущимися» данными нельзя сверить с отпечатком: скрипт должен отказаться, а не выдать файл."""
    wrapper = tmp_path / "docker-with-write.sh"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$*" == *pg_dump* ]]; then\n'
        f"  docker exec relocate_db psql -U \"$(grep -E '^POSTGRES_USER=' {ROOT}/.env | cut -d= -f2-)\" -d {source['name']} -q "
        "-c \"INSERT INTO users (email, password_hash) VALUES ('vo-vremya-bekapa@example.com', 'x')\"\n"
        "fi\n"
        'exec docker "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    out = tmp_path / "out"
    r = run(BACKUP, BACKUP_DB=source["name"], BACKUP_DIR=out, DOCKER=wrapper)
    assert r.returncode == 1 and "менялись во время бэкапа" in r.stderr
    assert not list(out.glob("*.dump")) and not list(out.glob("*.part*"))     # ни дампа, ни хвостов


def test_restore_refuses_working_and_test_databases(source, tmp_path):
    dump = do_backup(source, tmp_path)
    before = fingerprint(TEST_URL)
    for target in ("relocate", "relocate_test", source["name"]):
        r = run(RESTORE, str(dump), RESTORE_DB=target)
        assert r.returncode == 2 and "ОТКАЗ" in r.stderr, target
    assert fingerprint(TEST_URL) == before                                # тестовая БД не тронута


def test_backup_fails_on_missing_database(tmp_path):
    r = run(BACKUP, BACKUP_DB="relocate_no_such_db", BACKUP_DIR=tmp_path)
    assert r.returncode != 0 and not list(tmp_path.glob("*.dump"))       # недописанных файлов не остаётся
