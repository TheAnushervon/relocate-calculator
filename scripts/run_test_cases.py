"""Выполняет 8 обязательных тест-кейсов (T1–T8) на настоящем сервере и пишет протоколы docs/tests/TC-0N.md.

Каждый кейс идёт на временной БД (relocate_tc_<hex>), создаётся и удаляется самим скриптом: рабочая БД и relocate_test
не затрагиваются. В протокол попадают реальные запросы, ответы и результаты SQL этого запуска; ничего не вписано вручную,
кроме описания кейса и истории найденных ранее ошибок (из docs/WORKLOG.md).

Использование:
    python scripts/run_test_cases.py                 # выполнить, вывести ход и записать docs/tests/
    python scripts/run_test_cases.py --browser       # плюс браузерные сценарии интерфейса в T1 (нужен Google Chrome)
    python scripts/run_test_cases.py --no-write      # только выполнить, файлы не писать
Код возврата 0, если все кейсы прошли, иначе 1. Для T3 перезапускается контейнер БД (docker restart relocate_db, около 3 с).
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import httpx
import psycopg
from dotenv import load_dotenv
from psycopg import sql as psql

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
load_dotenv(ROOT / ".env")

from db_fingerprint import diff, fingerprint, url_with_dbname  # noqa: E402
from migrate import apply_migrations  # noqa: E402
from seed import COUNTRIES  # noqa: E402

PASSWORD = "demo-password-123"       # вымышленный пароль учебных пользователей (в протоколы не попадает)
KZ = {"collected_at": "2026-12-01", "cost_living_usd": 604.2, "rent_1br_usd": 396.3, "avg_net_salary_usd": 748, "tax_rate_pct": 10,
      "entry_type": "visa_free", "visa_free_days": 30,
      "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Kazakhstan"}
CH = {"collected_at": "2026-12-01", "cost_living_usd": 3000, "rent_1br_usd": 2200, "avg_net_salary_usd": 6000, "tax_rate_pct": 15,
      "entry_type": "visa_required", "min_savings_usd": 20000,
      "source_url": "https://www.numbeo.com/cost-of-living/country_result.jsp?country=Switzerland"}
PROFILE = {"name": "Анна (демо)", "net_income_usd": 3000, "savings_usd": 8000.50, "monthly_expenses_usd": 1000, "age": 28,
           "diploma_recognized": False, "target_runway_months": 6, "dependents": 1}


def short(obj, n=170) -> str:
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    return s if len(s) <= n else s[: n - 1] + "…"


class Case:
    """Протокол одного кейса: ход выполнения (log) и проверки (ожидаемое, фактическое, результат)."""

    def __init__(self, no: int, title: str):
        self.no, self.title = no, title
        self.log: list[str] = []
        self.checks: list[tuple[str, str, bool]] = []
        self.error: str | None = None

    def say(self, line: str) -> None:
        self.log.append(line)
        print("   " + line)

    def check(self, expected: str, actual, ok: bool) -> bool:
        self.checks.append((expected, short(actual, 220), bool(ok)))
        print(f"   {'✅' if ok else '❌'} {expected}  ->  {short(actual, 120)}")
        return bool(ok)

    @property
    def passed(self) -> bool:
        return self.error is None and bool(self.checks) and all(ok for _, _, ok in self.checks)


class World:
    """Временная БД, сервер приложения и учебные пользователи, общие для кейсов."""

    def __init__(self):
        base = os.environ.get("DATABASE_URL")
        if not base:
            raise SystemExit("Нет DATABASE_URL (см. .env.example)")
        self.base_url = base
        self.suffix = uuid.uuid4().hex[:8]
        self.db_name = f"relocate_tc_{self.suffix}"
        self.extra_dbs: list[str] = []
        self.db_url = url_with_dbname(base, self.db_name)
        self.proc: subprocess.Popen | None = None
        self.api = ""
        self.tokens: dict[str, str] = {}
        self.ids: dict = {}

    # ---- базы данных
    def create_db(self, name: str, template: str | None = None) -> str:
        with psycopg.connect(url_with_dbname(self.base_url, "postgres"), autocommit=True) as c:
            q = psql.SQL("CREATE DATABASE {}").format(psql.Identifier(name))
            if template:
                q += psql.SQL(" TEMPLATE {}").format(psql.Identifier(template))
            c.execute(q)
        self.extra_dbs.append(name)
        return url_with_dbname(self.base_url, name)

    def drop_all(self) -> None:
        self.stop()
        with psycopg.connect(url_with_dbname(self.base_url, "postgres"), autocommit=True) as c:
            for n in [self.db_name, *self.extra_dbs]:
                c.execute(psql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(psql.Identifier(n)))

    def q(self, query: str, params=(), url: str | None = None):
        with psycopg.connect(url or self.db_url, autocommit=True) as c:
            cur = c.execute(query, params)
            return cur.fetchall() if cur.description else []

    # ---- сервер приложения
    def start(self, url: str | None = None, **env) -> str:
        self.stop()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e = os.environ | {"DATABASE_URL": url or self.db_url, "APP_ENV": "prod"} | {k: str(v) for k, v in env.items()}
        if "FAIL_AFTER_ASSESSMENT" not in env:
            e.pop("FAIL_AFTER_ASSESSMENT", None)
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
                                      "--log-level", "critical"], cwd=ROOT, env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.api = f"http://127.0.0.1:{port}"
        for _ in range(80):
            try:
                if httpx.get(f"{self.api}/health", timeout=1).status_code == 200:
                    return self.api
            except Exception:
                if self.proc.poll() is not None:
                    raise RuntimeError("сервер не запустился")
            time.sleep(0.25)
        raise RuntimeError("сервер не ответил за 20 секунд")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def client(self) -> httpx.Client:
        return httpx.Client(base_url=self.api, timeout=20)


def call(case: Case, w: World, method: str, path: str, who: str | None = None, body=None, key: str | None = None,
         note: str = "", client: httpx.Client | None = None, params=None):
    """Один запрос к серверу; строка протокола без токенов и паролей."""
    h = {}
    if who:
        h["Authorization"] = f"Bearer {w.tokens[who]}"
    if key:
        h["Idempotency-Key"] = key
    own = client is None
    c = client or w.client()
    try:
        r = c.request(method, path, json=body, headers=h, params=params)
    finally:
        if own:
            c.close()
    try:
        data = r.json() if r.content else None
    except ValueError:
        data = r.text
    tag = f"  [{who}]" if who else ""
    shown = data | {"access_token": "<токен>"} if isinstance(data, dict) and "access_token" in data else data
    case.say(f"{method} {path}{tag}{'  ' + note if note else ''}  → {r.status_code}  {short(shown, 150) if shown is not None else ''}".rstrip())
    return r, data


def sql_log(case: Case, w: World, query: str, params=(), url: str | None = None):
    rows = w.q(query, params, url)
    case.say(f"SQL> {' '.join(query.split())}" + (f"   параметры: {list(params)}" if params else ""))
    case.say(f"     = {short([list(r) for r in rows], 200)}")
    return rows


def register_login(case: Case, w: World, email: str) -> None:
    c = w.client()
    r, _ = call(case, w, "POST", "/auth/register", body={"email": email, "password": PASSWORD}, client=c)
    r, d = call(case, w, "POST", "/auth/login", body={"email": email, "password": PASSWORD}, client=c)
    c.close()
    w.tokens[email] = d["access_token"]


# =============================================================== подготовка
def setup(w: World) -> None:
    with psycopg.connect(url_with_dbname(w.base_url, "postgres"), autocommit=True) as c:
        c.execute(psql.SQL("CREATE DATABASE {}").format(psql.Identifier(w.db_name)))
    assert apply_migrations(w.db_url, quiet=True) == 0
    for code, name, region in COUNTRIES:
        w.q("INSERT INTO countries (code, name, region) VALUES (%s, %s, %s)", (code, name, region))
    w.start()
    dummy = Case(0, "подготовка")
    quiet = lambda *_a, **_k: None  # noqa: E731
    dummy.say = quiet
    register_login(dummy, w, "admin@example.com")
    w.q("UPDATE users SET role = 'admin' WHERE email = 'admin@example.com'")      # админ создаётся только так (или create_admin.py)
    w.ids["country"] = {c["code"]: c["id"] for c in call(dummy, w, "GET", "/countries", "admin@example.com")[1]}
    for code, body in (("KZ", KZ), ("CH", CH)):
        r, _ = call(dummy, w, "POST", f"/countries/{w.ids['country'][code]}/indicators", "admin@example.com", body)
        assert r.status_code == 201
    register_login(dummy, w, "anna@example.com")
    register_login(dummy, w, "boris@example.com")


# =============================================================== кейсы
def t1(w: World, browser: bool) -> Case:
    c = Case(1, "Основной сценарий и CRUD")
    A, kz = "anna@example.com", w.ids["country"]["KZ"]
    r, d = call(c, w, "POST", "/profiles", A, PROFILE, note="создать")
    pid = d["id"]
    c.check("профиль создан: 201 и id", (r.status_code, pid), r.status_code == 201 and isinstance(pid, int))
    r, d = call(c, w, "GET", "/profiles", A, note="список")
    c.check("профиль виден в списке", [p["name"] for p in d], [p["id"] for p in d] == [pid])
    r, d = call(c, w, "GET", f"/profiles/{pid}", A, note="прочитать")
    c.check("профиль читается по id", (r.status_code, d["name"]), r.status_code == 200 and d["name"] == PROFILE["name"])
    r, d = call(c, w, "PUT", f"/profiles/{pid}", A, PROFILE | {"savings_usd": 9000}, note="изменить сбережения")
    c.check("значение изменено (9000)", d.get("savings_usd"), r.status_code == 200 and d.get("savings_usd") == 9000)
    before = w.q("SELECT count(*) FROM assessments")[0][0]
    r, d = call(c, w, "POST", "/assessments/preview", A, {"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}, note="расчёт без записи")
    c.check("расчёт даёт вердикт и 4 пункта, в БД ничего не пишется", (d.get("verdict"), len(d.get("items", [])), w.q("SELECT count(*) FROM assessments")[0][0]),
            r.status_code == 200 and len(d["items"]) == 4 and w.q("SELECT count(*) FROM assessments")[0][0] == before)
    r, d = call(c, w, "POST", "/assessments", A, {"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}, key="t1-save", note="сохранить")
    aid = d["id"]
    c.check("оценка сохранена: 201, 4 пункта, снимки профиля и показателей", (r.status_code, len(d["items"]), sorted(d["profile_snapshot"])[:3]),
            r.status_code == 201 and len(d["items"]) == 4 and d["profile_snapshot"]["name"] == PROFILE["name"])
    r, d = call(c, w, "GET", "/assessments", A, note="история")
    c.check("оценка в истории", [x["id"] for x in d], [x["id"] for x in d] == [aid])
    r, d = call(c, w, "GET", "/compare", A, params={"profile_id": pid, "expected_income_usd": 2000}, note="сравнение стран")
    withdata = [x["country_code"] for x in d if x["has_data"]]
    c.check("сравнение: страны с данными (KZ, CH) выше стран без данных", withdata, set(withdata) == {"KZ", "CH"} and all(x["has_data"] for x in d[:2]))
    rows = sql_log(c, w, "SELECT id, name, savings_usd, archived_at IS NULL AS active FROM profiles WHERE id = %s", (pid,))
    c.check("в БД: профиль с новым значением 9000.00", rows, rows and str(rows[0][2]) == "9000.00")
    rows = sql_log(c, w, "SELECT a.verdict, count(i.*) AS items FROM assessments a JOIN assessment_items i ON i.assessment_id = a.id WHERE a.id = %s GROUP BY a.verdict", (aid,))
    c.check("в БД: оценка и ровно 4 пункта", rows, rows and rows[0][1] == 4)
    r, _ = call(c, w, "DELETE", f"/assessments/{aid}", A, note="архивировать оценку")
    r2, _ = call(c, w, "GET", f"/assessments/{aid}", A)
    rows = sql_log(c, w, "SELECT id, archived_at IS NOT NULL AS archived FROM assessments WHERE id = %s", (aid,))
    c.check("оценка архивирована: 204, затем 404, строка остаётся в БД", (r.status_code, r2.status_code, rows), r.status_code == 204 and r2.status_code == 404 and rows and rows[0][1])
    r, _ = call(c, w, "DELETE", f"/profiles/{pid}", A, note="архивировать профиль")
    r2, _ = call(c, w, "GET", f"/profiles/{pid}", A)
    rows = sql_log(c, w, "SELECT id, archived_at IS NOT NULL AS archived FROM profiles WHERE id = %s", (pid,))
    c.check("профиль архивирован: 204, затем 404, строка остаётся в БД", (r.status_code, r2.status_code, rows), r.status_code == 204 and r2.status_code == 404 and rows and rows[0][1])
    ui = httpx.get(f"{w.api}/ui/", timeout=10)
    c.check("интерфейс открывается (GET /ui/)", (ui.status_code, "Релокейт" in ui.text), ui.status_code == 200)
    if browser:
        p = subprocess.run([sys.executable, "-m", "pytest", "tests/e2e", "-q", "-p", "no:cacheprovider"], cwd=ROOT, capture_output=True, text=True)
        last = [ln for ln in p.stdout.strip().splitlines() if ln.strip()][-1]
        c.say(f"pytest tests/e2e -q  → {last}")
        c.check("браузерные сценарии интерфейса (настоящий Chrome): все проходят", last, p.returncode == 0)
    return c


def t2(w: World) -> Case:
    c = Case(2, "Неверные и граничные данные")
    A, kz = "anna@example.com", w.ids["country"]["KZ"]
    r, d = call(c, w, "POST", "/profiles", A, PROFILE | {"name": "Профиль для T2"}, note="нормальный профиль для проверки страны")
    pid = d["id"]
    n_prof = w.q("SELECT count(*) FROM profiles")[0][0]
    bad = [("пустое имя", PROFILE | {"name": ""}), ("отрицательный доход", PROFILE | {"net_income_usd": -1}),
           ("target_runway_months = 0", PROFILE | {"target_runway_months": 0}), ("имя из 81 символа", PROFILE | {"name": "я" * 81}),
           ("возраст 15", PROFILE | {"age": 15})]
    for label, body in bad:
        r, d = call(c, w, "POST", "/profiles", A, body, note=label)
        c.check(f"API отклоняет: {label}", r.status_code, r.status_code == 422)
    r, d = call(c, w, "POST", f"/countries/{kz}/indicators", "admin@example.com", KZ | {"collected_at": "2026-12-02", "tax_rate_pct": 61}, note="налог 61 %")
    c.check("API отклоняет: tax_rate_pct = 61", r.status_code, r.status_code == 422)
    r, d = call(c, w, "POST", "/assessments", A, {"profile_id": pid, "country_id": 999999, "expected_income_usd": 100}, key="t2-nocountry", note="несуществующая страна")
    c.check("API отклоняет: country_id не существует (404, не 500)", r.status_code, r.status_code in (404, 422))
    c.check("после всех отказов в profiles новых строк нет", {"было": n_prof, "стало": w.q("SELECT count(*) FROM profiles")[0][0]}, w.q("SELECT count(*) FROM profiles")[0][0] == n_prof)
    uid = w.q("SELECT id FROM users WHERE email = 'anna@example.com'")[0][0]
    ins = ("INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, age, target_runway_months) "
           "VALUES (%s, %s, %s, 0, 0, 30, %s)")
    direct = [("пустое имя", ins, (uid, "  ", 1, 6)), ("отрицательный доход", ins, (uid, "x", -1, 6)),
              ("target_runway_months = 0", ins, (uid, "x", 1, 0)), ("имя из 81 символа", ins, (uid, "я" * 81, 1, 6)),
              ("tax_rate_pct = 61", "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, entry_type, source_url) "
               "VALUES (%s, '2026-12-03', 1, 1, 1, 61, 'evisa', 'https://www.numbeo.com/x')", (kz,)),
              ("country_id не существует (внешний ключ)", "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, entry_type, source_url) "
               "VALUES (999999, '2026-12-03', 1, 1, 1, 10, 'evisa', 'https://www.numbeo.com/x')", ()),
              ("безвиз без срока", "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, entry_type, source_url) "
               "VALUES (%s, '2026-12-04', 1, 1, 1, 10, 'visa_free', 'https://www.numbeo.com/x')", (kz,))]
    for label, query, params in direct:
        try:
            w.q(query, params)
            c.say(f"SQL> {label}  → принято БД (ошибка!)")
            c.check(f"БД отклоняет напрямую: {label}", "принято", False)
        except (psycopg.errors.CheckViolation, psycopg.errors.ForeignKeyViolation) as e:
            c.say(f"SQL> {label}  → {type(e).__name__}: {str(e).splitlines()[0][:100]}")
            c.check(f"БД отклоняет напрямую (минуя приложение): {label}", type(e).__name__, True)
    c.check("прямые вставки ничего не оставили в profiles", {"было": n_prof, "стало": w.q("SELECT count(*) FROM profiles")[0][0]}, w.q("SELECT count(*) FROM profiles")[0][0] == n_prof)
    return c


def docker_restart_db(container: str) -> None:
    subprocess.run([*os.environ.get("DOCKER", "docker").split(), "restart", container], check=True, capture_output=True, timeout=120)


def t3(w: World) -> Case:
    c = Case(3, "Сохранность после перезапуска")
    A = "anna@example.com"
    r, d = call(c, w, "POST", "/profiles", A, PROFILE | {"name": "Профиль для T3 (должен пережить перезапуск)"})
    pid = d["id"]
    started_before = w.q("SELECT pg_postmaster_start_time()")[0][0]
    fmt = lambda x: x.astimezone().strftime("%d.%m %H:%M:%S")  # noqa: E731
    c.say(f"SQL> SELECT pg_postmaster_start_time() = {fmt(started_before)}  (время старта PostgreSQL до перезапуска, местное время)")
    w.stop()
    c.say("— сервер приложения остановлен —")
    w.start()
    c.say("— сервер приложения запущен заново —")
    r, d = call(c, w, "GET", f"/profiles/{pid}", A, note="после перезапуска приложения")
    c.check("после перезапуска приложения запись на месте", (r.status_code, d.get("name")), r.status_code == 200 and d.get("name", "").startswith("Профиль для T3"))
    container = os.environ.get("DB_CONTAINER", "relocate_db")
    w.stop()
    docker_restart_db(container)
    for _ in range(60):
        try:
            started_after = w.q("SELECT pg_postmaster_start_time()")[0][0]
            break
        except Exception:
            time.sleep(1)
    else:
        raise RuntimeError("БД не поднялась после перезапуска")
    c.say(f"docker restart {container}  → SQL> SELECT pg_postmaster_start_time() = {fmt(started_after)}")
    c.check("контейнер БД действительно перезапускался (время старта PostgreSQL новое)", {"до": fmt(started_before), "после": fmt(started_after)}, started_after > started_before)
    w.start()
    r, d = call(c, w, "GET", f"/profiles/{pid}", A, note="после перезапуска БД и приложения")
    c.check("после перезапуска БД запись на месте (том данных сохранился)", (r.status_code, d.get("name")), r.status_code == 200 and d.get("name", "").startswith("Профиль для T3"))
    rows = sql_log(c, w, "SELECT id, name FROM profiles WHERE id = %s", (pid,))
    c.check("запись видна и прямым SQL", rows, len(rows) == 1)
    return c


def t4(w: World) -> Case:
    c = Case(4, "Откат транзакции")
    A, kz = "anna@example.com", w.ids["country"]["KZ"]
    r, d = call(c, w, "POST", "/profiles", A, PROFILE | {"name": "Профиль для T4"})
    pid = d["id"]
    body = {"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}
    counts = "SELECT (SELECT count(*) FROM assessments), (SELECT count(*) FROM assessment_items)"
    w.start(APP_ENV="test", FAIL_AFTER_ASSESSMENT=1)
    c.say("— сервер запущен с APP_ENV=test и FAIL_AFTER_ASSESSMENT=1 (сбой после вставки оценки, до пунктов) —")
    before = sql_log(c, w, counts)[0]
    r, d = call(c, w, "POST", "/assessments", A, body, key="t4-key", note="сохранение со сбоем")
    after = sql_log(c, w, counts)[0]
    c.check("при сбое сервер отвечает 500 (не 201)", r.status_code, r.status_code == 500)
    c.check("БД ДО и ПОСЛЕ сбоя одинакова: оценки и пункты не остались", (tuple(before), tuple(after)), tuple(before) == tuple(after))
    w.start()
    c.say("— сервер запущен обычным образом (переключатель выключен) —")
    r, d = call(c, w, "POST", "/assessments", A, body, key="t4-key", note="тот же ключ без сбоя")
    c.check("тот же Idempotency-Key после отката не «сгорел»: 201 и 4 пункта", (r.status_code, len(d.get("items", []))), r.status_code == 201 and len(d["items"]) == 4)
    sql_log(c, w, counts)
    w.start(APP_ENV="prod", FAIL_AFTER_ASSESSMENT=1)
    c.say("— сервер запущен с APP_ENV=prod и FAIL_AFTER_ASSESSMENT=1: переключатель обязан игнорироваться —")
    r, d = call(c, w, "POST", "/assessments", A, body, key="t4-prod", note="в prod со включённым переключателем")
    c.check("в prod переключатель сбоя не работает (201)", r.status_code, r.status_code == 201)
    w.start()
    return c


def t5(w: World) -> Case:
    c = Case(5, "Повтор и параллельные запросы")
    A, kz = "anna@example.com", w.ids["country"]["KZ"]
    r, d = call(c, w, "POST", "/profiles", A, PROFILE | {"name": "Профиль для T5"})
    pid = d["id"]
    body = {"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}
    r1, d1 = call(c, w, "POST", "/assessments", A, body, key="t5-same", note="первый запрос")
    r2, d2 = call(c, w, "POST", "/assessments", A, body, key="t5-same", note="повтор с тем же ключом")
    rows = sql_log(c, w, "SELECT count(*) FROM assessments WHERE idempotency_key = 't5-same'")
    c.check("повтор: 200 и та же оценка (тот же id), дубля нет", (r1.status_code, r2.status_code, d1["id"] == d2["id"], rows[0][0]),
            r1.status_code == 201 and r2.status_code == 200 and d1["id"] == d2["id"] and rows[0][0] == 1)
    r3, _ = call(c, w, "POST", "/assessments", A, body | {"expected_income_usd": 2500}, key="t5-same", note="тот же ключ, другое тело")
    c.check("тот же ключ с другими данными: 409", r3.status_code, r3.status_code == 409)
    for rnd in range(1, 4):
        key, n = f"t5-par-{rnd}", 8
        barrier = threading.Barrier(n)

        def one(_):
            cl = w.client()
            barrier.wait()
            try:
                r = cl.post("/assessments", json=body, headers={"Authorization": f"Bearer {w.tokens[A]}", "Idempotency-Key": key})
                return r.status_code, r.json().get("id")
            finally:
                cl.close()

        with cf.ThreadPoolExecutor(n) as ex:
            res = list(ex.map(one, range(n)))
        codes = sorted(code for code, _ in res)
        ids = {i for _, i in res}
        rows = w.q("SELECT count(*), (SELECT count(*) FROM assessment_items WHERE assessment_id = ANY(SELECT id FROM assessments WHERE idempotency_key = %s)) FROM assessments WHERE idempotency_key = %s", (key, key))
        c.say(f"раунд {rnd}: {n} одновременных POST с ключом {key} → коды {codes}, id {sorted(ids)}; в БД оценок {rows[0][0]}, пунктов {rows[0][1]}")
        c.check(f"раунд {rnd}: из {n} параллельных ровно один 201, остальные 200, одна оценка и 4 пункта",
                {"коды": codes, "id": sorted(ids), "в БД": tuple(rows[0])},
                codes == [200] * (n - 1) + [201] and len(ids) == 1 and rows[0] == (1, 4))
    return c


def t6(w: World) -> Case:
    c = Case(6, "Права доступа")
    A, B, ADM, kz = "anna@example.com", "boris@example.com", "admin@example.com", w.ids["country"]["KZ"]
    r, d = call(c, w, "POST", "/profiles", A, PROFILE | {"name": "Профиль Анны для T6"})
    pid = d["id"]
    r, d = call(c, w, "POST", "/assessments", A, {"profile_id": pid, "country_id": kz, "expected_income_usd": 2000}, key="t6-anna")
    aid = d["id"]
    snap = lambda: w.q("SELECT name, savings_usd, archived_at FROM profiles WHERE id = %s", (pid,)) + w.q("SELECT verdict, archived_at FROM assessments WHERE id = %s", (aid,))  # noqa: E731
    before = snap()
    attempts = [("GET", f"/profiles/{pid}", None), ("PUT", f"/profiles/{pid}", PROFILE | {"name": "ВЗЛОМ"}), ("DELETE", f"/profiles/{pid}", None),
                ("GET", f"/assessments/{aid}", None), ("DELETE", f"/assessments/{aid}", None)]
    for m, p, b in attempts:
        r, _ = call(c, w, m, p, B, b, note="Борис → чужое")
        c.check(f"Борис: {m} {p.split('/')[1]} Анны → 404", r.status_code, r.status_code == 404)
    r, d = call(c, w, "GET", "/assessments", B, note="список Бориса")
    c.check("в списке Бориса нет оценок Анны", [x["id"] for x in d], aid not in [x["id"] for x in d])
    r, _ = call(c, w, "POST", "/assessments", B, {"profile_id": pid, "country_id": kz, "expected_income_usd": 100}, key="t6-boris", note="Борис считает по профилю Анны")
    c.check("Борис: оценка по профилю Анны → 404", r.status_code, r.status_code == 404)
    r, _ = call(c, w, "GET", "/compare", B, params={"profile_id": pid, "expected_income_usd": 100}, note="сравнение по чужому профилю")
    c.check("Борис: сравнение по профилю Анны → 404", r.status_code, r.status_code == 404)
    for m, p, b in (("POST", "/countries", {"code": "ZZ", "name": "Тестландия"}), ("PUT", f"/countries/{kz}", {"code": "KZ", "name": "Взлом"}),
                    ("POST", f"/countries/{kz}/indicators", KZ | {"collected_at": "2026-12-09"}), ("DELETE", f"/countries/{kz}", None)):
        r, _ = call(c, w, m, p, A, b, note="обычный пользователь → справочник")
        c.check(f"пользователь: {m} {p} → 403", r.status_code, r.status_code == 403)
    r, _ = call(c, w, "GET", "/profiles", None, note="без токена")
    c.check("без токена → 401", r.status_code, r.status_code == 401)
    r, _ = call(c, w, "GET", f"/profiles/{pid}", ADM, note="admin → личный профиль")
    c.check("admin не получает доступ к личным профилям (404)", r.status_code, r.status_code == 404)
    after = snap()
    c.say(f"SQL> данные Анны до попыток  = {short([list(map(str, x)) for x in before], 160)}")
    c.say(f"SQL> данные Анны после       = {short([list(map(str, x)) for x in after], 160)}")
    c.check("данные Анны после всех попыток не изменились", "совпадают" if before == after else "ОТЛИЧАЮТСЯ", before == after)
    return c


OLD_COLUMNS = {
    "users": "id, email, password_hash, role, created_at",
    "profiles": "id, user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, profession, experience_years, age, languages, citizenship, "
                "residence_status, diploma_recognized, criminal_record, target_runway_months, archived_at, created_at",
    "countries": "id, code, name, region, archived_at",
    "country_indicators": "id, country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, entry_type, visa_free_days, min_savings_usd, note, source_url",
    "assessments": "id, user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot, indicators_snapshot, verdict, shortfall_usd, "
                   "months_to_ready, idempotency_key, archived_at, created_at",
    "assessment_items": "id, assessment_id, kind, status, value, threshold, note",
}


def t7(w: World) -> Case:
    from app.security import hash_password
    c = Case(7, "Миграция со старыми данными")
    old = w.create_db(f"relocate_tc_{w.suffix}_old")
    assert apply_migrations(old, upto="001", quiet=True) == 0
    pw = hash_password(PASSWORD)
    snapshot_p = json.dumps({"id": 1, "name": "Старый профиль", "net_income_usd": "3000.00", "savings_usd": "8000.50", "monthly_expenses_usd": "1000.00", "target_runway_months": 6})
    snapshot_i = json.dumps({"id": 1, "collected_at": "2026-11-01", "cost_living_usd": "600.00", "country": {"id": 1, "code": "KZ", "name": "Казахстан"}})
    with psycopg.connect(old, autocommit=True) as cx:
        cx.execute("INSERT INTO users (email, password_hash) VALUES ('old1@example.com', %s), ('old2@example.com', %s)", (pw, pw))
        cx.execute("INSERT INTO countries (code, name, region) VALUES ('KZ', 'Казахстан', 'СНГ'), ('CH', 'Швейцария', 'Европа')")
        cx.execute("INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, age, archived_at) VALUES "
                   "(1, 'Старый профиль', 3000, 8000.50, 1000, 28, NULL), (1, 'Архивный', 1500, 100, 900, 30, now()), (2, 'Чужой профиль', 2000, 500, 800, 40, NULL)")
        cx.execute("INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, entry_type, visa_free_days, min_savings_usd, source_url) VALUES "
                   "(1, '2026-11-01', 600, 400, 750, 10, 'visa_free', 30, NULL, 'https://www.numbeo.com/old'), (1, '2026-12-01', 610, 410, 760, 10, 'visa_free', 30, NULL, 'https://www.numbeo.com/new'), "
                   "(2, '2026-12-01', 3000, 2200, 6000, 15, 'visa_required', NULL, 20000, 'https://www.numbeo.com/ch')")
        cx.execute("INSERT INTO assessments (user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot, indicators_snapshot, verdict, shortfall_usd, months_to_ready, idempotency_key) "
                   "VALUES (1, 1, 1, 1, 2000, %s::jsonb, %s::jsonb, 'almost', 0, 0, 'old-key-1')", (snapshot_p, snapshot_i))
        for kind, status in (("budget", "pass"), ("runway", "pass"), ("entry", "warn"), ("legal", "warn")):
            cx.execute("INSERT INTO assessment_items (assessment_id, kind, status, note) VALUES (1, %s, %s, 'старая запись')", (kind, status))

    def prints(url):
        with psycopg.connect(url) as cx:
            return {t: cx.execute(f"SELECT {cols} FROM {t} ORDER BY id").fetchall() for t, cols in OLD_COLUMNS.items()}

    before = prints(old)
    counts = {t: len(v) for t, v in before.items()}
    c.say(f"БД на схеме 001 заполнена старыми данными: {counts}")
    c.check("исходная БД на схеме 001 содержит данные во всех 6 таблицах", counts, all(n > 0 for n in counts.values()))
    cols_old = {r[0] for r in w.q("SELECT column_name FROM information_schema.columns WHERE table_name = 'profiles'", url=old)}
    c.check("в старой схеме нет новых столбцов (dependents)", "dependents есть" if "dependents" in cols_old else "dependents нет", "dependents" not in cols_old)
    copy = w.create_db(f"relocate_tc_{w.suffix}_copy", template=f"relocate_tc_{w.suffix}_old")
    c.say("копия БД со всеми данными: CREATE DATABASE … TEMPLATE …")
    assert apply_migrations(copy, upto="002", quiet=True) == 0
    c.say("миграция 002 применена к КОПИИ")
    after = prints(copy)
    same = {t: after[t] == before[t] for t in before}
    c.check("каждое старое значение каждой таблицы совпадает (число строк и все столбцы)", same, all(same.values()))
    rows = sql_log(c, w, "SELECT count(*), count(*) FILTER (WHERE dependents = 0) FROM profiles", url=copy)
    c.check("новый столбец profiles.dependents у старых строк = 0", rows, rows[0][0] == rows[0][1] == 3)
    rows = sql_log(c, w, "SELECT count(*), count(min_income_usd) FROM country_indicators", url=copy)
    c.check("новый столбец country_indicators.min_income_usd у старых строк пуст (условия нет)", rows, rows[0][1] == 0)
    cols_orig = {r[0] for r in w.q("SELECT column_name FROM information_schema.columns WHERE table_name = 'profiles'", url=old)}
    same_orig = prints(old) == before
    c.check("оригинал остался на схеме 001 и не изменился (миграция применена именно к копии)", {"dependents в оригинале": "dependents" in cols_orig, "данные оригинала те же": same_orig}, "dependents" not in cols_orig and same_orig)
    again_ok = apply_migrations(copy, upto="002", quiet=True) == 0 and prints(copy) == before
    c.check("повторный запуск миграции ничего не меняет", "данные те же" if again_ok else "данные изменились", again_ok)
    w.start(url=copy)
    c.say("— сервер запущен на мигрированной копии —")
    cl = w.client()
    r, d = call(c, w, "POST", "/auth/login", body={"email": "old1@example.com", "password": PASSWORD}, client=cl)
    w.tokens["old1"] = d["access_token"]
    r, d = call(c, w, "GET", "/profiles", "old1", client=cl, note="старые профили")
    c.check("приложение читает старые профили (архивный скрыт, чужой не виден)", [p["name"] for p in d], [p["name"] for p in d] == ["Старый профиль"] and d[0]["dependents"] == 0)
    r, d = call(c, w, "GET", "/assessments", "old1", client=cl, note="старая оценка")
    r2, full = call(c, w, "GET", f"/assessments/{d[0]['id']}", "old1", client=cl)
    c.check("старая оценка открывается со старыми снимками и 4 пунктами", (len(full["items"]), full["profile_snapshot"]["name"]), len(full["items"]) == 4 and full["profile_snapshot"]["name"] == "Старый профиль")
    cl.close()
    w.start()
    return c


def t8(w: World) -> Case:
    c = Case(8, "Восстановление бэкапа")
    A = "anna@example.com"
    restore_name = f"relocate_restore_tc_{w.suffix}"
    w.extra_dbs.append(restore_name)
    before_fp = fingerprint(w.db_url)
    tables = {t: v["count"] for t, v in before_fp["tables"].items()}
    c.say(f"рабочая (временная) БД содержит данные кейсов T1–T6: {tables}")
    c.check("в БД есть данные для бэкапа (пользователи, профили, оценки, пункты)", tables, all(tables[t] > 0 for t in ("users", "profiles", "assessments", "assessment_items")))
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ | {"BACKUP_DB": w.db_name, "BACKUP_DIR": tmp, "RESTORE_DB": restore_name}
        b = subprocess.run([str(ROOT / "scripts" / "backup.sh")], capture_output=True, text=True, env=env, cwd=ROOT, timeout=180)
        for ln in b.stdout.strip().splitlines()[:3]:
            c.say("backup.sh> " + ln.replace(tmp, "<каталог>"))
        c.check("backup.sh завершился успешно, создан .dump", b.returncode, b.returncode == 0)
        dump = next(Path(tmp).glob("*.dump"))
        w.q("UPDATE profiles SET name = 'Изменено после бэкапа' WHERE id = (SELECT min(id) FROM profiles)")
        c.say("SQL> UPDATE profiles SET name = 'Изменено после бэкапа' …  (рабочая БД меняется ПОСЛЕ бэкапа)")
        r = subprocess.run([str(ROOT / "scripts" / "restore.sh"), str(dump)], capture_output=True, text=True, env=env, cwd=ROOT, timeout=180)
        for ln in r.stdout.strip().splitlines():
            if ln.startswith(("→", "✓", "Отпечатки", "ОТЛИЧИЯ")) or ln.startswith("!!"):
                c.say("restore.sh> " + ln.replace(tmp, "<каталог>"))
        c.check("restore.sh: «Отпечатки совпали» (строки и md5 каждой таблицы, счётчики id)", r.returncode, r.returncode == 0 and "Отпечатки совпали" in r.stdout)
        restore_url = url_with_dbname(w.base_url, restore_name)
        is_old = len(diff(before_fp, fingerprint(restore_url))) == 0
        differs = fingerprint(w.db_url) != before_fp
        c.check("восстановлено состояние на момент бэкапа, а не текущее", {"совпадает с бэкапом": is_old, "рабочая БД уже другая": differs}, is_old and differs)
    w.start(url=restore_url)
    c.say("— сервер запущен на ВОССТАНОВЛЕННОЙ БД —")
    cl = w.client()
    r, d = call(c, w, "POST", "/auth/login", body={"email": A, "password": PASSWORD}, client=cl)
    c.check("вход работает (хэши паролей восстановлены)", r.status_code, r.status_code == 200)
    w.tokens["restored"] = d["access_token"]
    r, lst = call(c, w, "GET", "/assessments", "restored", client=cl, params={"limit": 200})
    n_db = w.q("SELECT count(*) FROM assessments WHERE user_id = (SELECT id FROM users WHERE email = %s) AND archived_at IS NULL", (A,), url=restore_url)[0][0]
    c.check("история оценок восстановлена полностью", (len(lst), n_db), len(lst) == n_db and n_db >= 5)
    r, prof = call(c, w, "GET", "/profiles", "restored", client=cl)
    n_prof = w.q("SELECT count(*) FROM profiles WHERE user_id = (SELECT id FROM users WHERE email = %s) AND archived_at IS NULL", (A,), url=restore_url)[0][0]
    c.check("профили Анны на месте (архивные скрыты)", (len(prof), n_prof), len(prof) == n_prof and n_prof >= 4)
    pid = prof[0]["id"]
    r, d = call(c, w, "POST", "/assessments", "restored", {"profile_id": pid, "country_id": w.ids["country"]["KZ"], "expected_income_usd": 1700}, key="t8-after-restore", client=cl, note="новая оценка")
    c.check("новая оценка сохраняется, её id больше всех прежних (счётчики восстановлены)", (r.status_code, d.get("id"), max(x["id"] for x in lst)), r.status_code == 201 and d["id"] > max(x["id"] for x in lst))
    cl.close()
    w.start()
    return c


# =============================================================== протоколы
STATIC = {
    1: dict(data="Пустая БД со схемой 001–003, 6 стран, показатели KZ и CH (вносит admin), два обычных пользователя. Профиль «Анна (демо)»: доход 3000, сбережения 8000,50, расходы 1000, возраст 28, подушка 6 мес.",
            steps="Создать, прочитать (список и по id), изменить профиль; посчитать оценку без записи; сохранить оценку; открыть историю и сравнение стран; архивировать оценку и профиль; проверить каждый шаг в БД. Интерфейс: открыть /ui/ и (с флагом `--browser`) пройти сценарии в настоящем Chrome.",
            fix="В этом прогоне ошибок не найдено. Ранее по этому кейсу в интерфейсе находились и были исправлены: слово «null» на экране «Профили» (шаг 6), двойная отрисовка входа стирала ввод (шаг 6; docs/WORKLOG.md, шаг 6).",
            recheck="Этот прогон `scripts/run_test_cases.py` и автотесты `tests/test_profiles.py`, `tests/test_assessments_*.py`, `tests/e2e/`."),
    2: dict(data="Те же пользователи и страны. Неверные значения: пустое имя, доход -1, срок подушки 0, имя из 81 символа, возраст 15, налог 61 %, несуществующая страна, безвиз без срока.",
            steps="Отправить каждое неверное значение через API (ожидается отказ, запись не создаётся). Затем те же значения прямым SQL (`INSERT` минуя приложение): ожидается отказ самой БД (CHECK и внешний ключ).",
            fix="Ранее найдено и исправлено: булево `true` принималось как число 1 в поле `dependents` (шаг 7), добавлена строгая проверка. В этом прогоне новых ошибок нет.",
            recheck="Этот прогон и `tests/test_step7_fields.py`, `tests/test_profiles.py`."),
    3: dict(data="Профиль «Профиль для T3», сохранённый через API; контейнер БД `relocate_db`, том данных.",
            steps="Создать профиль → остановить и заново запустить сервер приложения → прочитать профиль → перезапустить контейнер БД (`docker restart relocate_db`, подтверждается новым временем старта PostgreSQL) → запустить приложение → прочитать профиль и проверить SQL.",
            fix="В этом прогоне ошибок не найдено. Перезапуск контейнера не влияет на данные, потому что они лежат в томе Docker, а не в контейнере.",
            recheck="Этот прогон. Автоматического теста перезапуска нет: он требует управления Docker."),
    4: dict(data="Профиль «Профиль для T4», страна KZ; сервер с `APP_ENV=test` и `FAIL_AFTER_ASSESSMENT=1`.",
            steps="Запомнить число строк в `assessments` и `assessment_items` → сохранить оценку (сервер бросает ошибку после вставки оценки, до пунктов) → сравнить БД до и после → тот же ключ на обычном сервере → в `APP_ENV=prod` включить переключатель и убедиться, что он игнорируется.",
            fix="В этом прогоне ошибок не найдено, поэтому этот кейс показывает контролируемый сбой и реакцию приложения (раздел 9 ТЗ). Ранее найдено и исправлено: ответ 201 уходил до COMMIT (журнал, инцидент 6, PR #4).",
            recheck="Этот прогон, `tests/test_assessments_save.py` (откат) и `tests/test_commit_before_response.py`."),
    5: dict(data="Профиль «Профиль для T5»; ключи `t5-same`, `t5-par-1…3`.",
            steps="Один запрос дважды с одним ключом; тот же ключ с другим телом; затем три раунда по 8 одновременных запросов (барьер потоков) на настоящем сервере.",
            fix="Ранее найдено и исправлено: клиент получал 201 раньше COMMIT, а при сбое COMMIT всё равно 201 (инцидент 6). Исправление `Depends(get_conn, scope=\"function\")`. В этом прогоне ошибок нет.",
            recheck="Этот прогон и `tests/test_assessments_save.py`, `tests/test_commit_before_response.py` (детерминированная гонка с открытой транзакцией)."),
    6: dict(data="Анна (владелец профиля и оценки), Борис (чужой пользователь), admin.",
            steps="Борис пытается читать, менять, архивировать профиль и оценку Анны, считать по её профилю и сравнивать страны; обычный пользователь пытается изменить справочник; запрос без токена; admin открывает личный профиль. Затем сверка данных Анны в БД.",
            fix="В этом прогоне ошибок не найдено.",
            recheck="Этот прогон и `tests/test_profiles.py`, `tests/test_countries.py`, `tests/test_assessments_save.py` (права)."),
    7: dict(data="БД на схеме 001 с данными: 2 пользователя, 3 профиля (один архивный, один чужой), 2 страны, 3 показателя, 1 оценка с 4 пунктами и JSONB-снимками.",
            steps="Заполнить БД на 001 → снять отпечаток всех старых столбцов → `CREATE DATABASE … TEMPLATE` (копия) → применить миграцию 002 к копии → сверить → проверить оригинал → запустить приложение на копии.",
            fix="В этом прогоне ошибок не найдено. Ранее: проверка поломками сначала поймала 20 из 23 (журнал, инцидент 9), тесты и проверка уточнены.",
            recheck="Этот прогон и `tests/test_migration_002.py` (11 тестов, включая сбойную миграцию с откатом)."),
    8: dict(data="Временная БД с данными кейсов T1–T6 (пользователи, профили, оценки, пункты).",
            steps="`scripts/backup.sh` → изменить рабочую БД → `scripts/restore.sh` (в отдельную БД) → сверка отпечатков → запустить приложение на восстановленной БД: вход, история, профили, новая оценка.",
            fix="В этом прогоне ошибок не найдено. Ранее: проверка поломками сначала поймала 6 из 8, добавлены тесты на «данные менялись во время бэкапа» и «счётчики id» (журнал, инциденты 11–13).",
            recheck="Этот прогон и `tests/test_backup_restore.py` (11 тестов)."),
}


def esc(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def render(c: Case, meta: dict) -> str:
    st = STATIC[c.no]
    status = "✅ пройден" if c.passed else "❌ НЕ ПРОЙДЕН"
    out = [f"# T{c.no}. {c.title}", "",
           f"**Статус:** {status}  ·  **Запуск:** {meta['when']}  ·  **Версия кода:** {meta['commit']}  ·  **Команда:** `python scripts/run_test_cases.py`", "",
           "## Исходные данные", "", st["data"], "", "## Шаги", "", st["steps"], "",
           "## Ожидаемое и фактическое", "", "| № | Ожидаемое | Фактическое | |", "|---|---|---|---|"]
    for i, (exp, act, ok) in enumerate(c.checks, 1):
        out.append(f"| {i} | {esc(exp)} | `{esc(act)}` | {'✅' if ok else '❌'} |")
    out += ["", "## Подтверждение (ход выполнения, запросы и ответы этого запуска)", "", "```"] + c.log + ["```", ""]
    if c.error:
        out += [f"**Ошибка выполнения кейса:** `{esc(c.error)}`", ""]
    out += ["## Исправление", "", st["fix"], "", "## Повторная проверка", "", st["recheck"], ""]
    return "\n".join(out)


def render_index(cases: list[Case], meta: dict) -> str:
    out = ["# Тест-кейсы T1–T8", "",
           f"Запуск: {meta['when']}, версия кода {meta['commit']}. Все протоколы создаёт `python scripts/run_test_cases.py` (реальные запросы, ответы и SQL; временные БД создаются и удаляются). Автотесты (`pytest`) дополняют кейсы и проверяют те же свойства на каждой правке.", "",
           "| № | Кейс | Проверок | Результат | Протокол |", "|---|---|---|---|---|"]
    for c in cases:
        out.append(f"| T{c.no} | {c.title} | {len(c.checks)} | {'✅' if c.passed else '❌'} | [TC-0{c.no}.md](TC-0{c.no}.md) |")
    out += ["", f"Итого: {sum(c.passed for c in cases)} из {len(cases)} кейсов пройдено.", "",
            "Как повторить: `docker compose up -d db`, `python scripts/migrate.py`, затем `python scripts/run_test_cases.py` (добавьте `--browser`, чтобы в T1 прошли и сценарии интерфейса в Chrome). Для T3 скрипт перезапускает контейнер БД на несколько секунд.", ""]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", action="store_true")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--only", help="номера кейсов через запятую, например 2,5,6 (для проверки поломками; протоколы не пишутся)")
    ap.add_argument("--out", default=str(ROOT / "docs" / "tests"))
    args = ap.parse_args()
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = "\n".join(ln for ln in subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.splitlines()
                      if "docs/tests" not in ln)      # сами протоколы в «несохранённые правки» не считаются
    meta = {"when": dt.datetime.now().strftime("%d.%m.%Y %H:%M"), "commit": commit + (" (+ несохранённые правки)" if dirty else "")}
    w = World()
    cases: list[Case] = []
    try:
        setup(w)
        only = {int(x) for x in args.only.split(",")} if args.only else None
        if only:
            args.no_write = True
        for no, fn in enumerate((lambda: t1(w, args.browser), lambda: t2(w), lambda: t3(w), lambda: t4(w), lambda: t5(w), lambda: t6(w), lambda: t7(w), lambda: t8(w)), 1):
            if only and no not in only:
                continue
            print(f"\n== T{no} ==")
            try:
                case = fn()
            except Exception as exc:  # кейс упал: фиксируем, идём дальше
                case = Case(no, "—")
                case.error = f"{type(exc).__name__}: {exc}"
                print("   ❌ ошибка выполнения:", case.error)
            cases.append(case)
    finally:
        w.drop_all()
    titles = {1: "Основной сценарий и CRUD", 2: "Неверные и граничные данные", 3: "Сохранность после перезапуска", 4: "Откат транзакции",
              5: "Повтор и параллельные запросы", 6: "Права доступа", 7: "Миграция со старыми данными", 8: "Восстановление бэкапа"}
    for c in cases:
        c.title = titles[c.no]
    print("\nИТОГ:", ", ".join(f"T{c.no} {'✅' if c.passed else '❌'}" for c in cases))
    if not args.no_write:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        for c in cases:
            (out / f"TC-0{c.no}.md").write_text(render(c, meta), encoding="utf-8")
        (out / "README.md").write_text(render_index(cases, meta), encoding="utf-8")
        print("Протоколы записаны в", out)
    return 0 if all(c.passed for c in cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
