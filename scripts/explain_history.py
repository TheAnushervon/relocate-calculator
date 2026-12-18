"""Воспроизводимое сравнение планов «до и после индекса» для истории оценок.

    python scripts/explain_history.py                 # 150 000 оценок, печатает отчёт
    python scripts/explain_history.py --rows 30000    # меньше данных
    python scripts/explain_history.py --write docs/EXPLAIN.md

Что делает: создаёт временную базу relocate_perf_<pid>, применяет миграции ДО 002 (состояние «до»), заполняет её
вымышленными оценками, замеряет планы запросов истории (SQL берётся из приложения: app.routers.assessments.history_sql),
применяет настоящую миграцию 003 и замеряет снова. Временную базу удаляет. Рабочая и тестовая БД не затрагиваются.
Нужен PostgreSQL с правом CREATE DATABASE (в docker-compose у роли оно есть).
"""
import argparse
import os
import platform
import re
import statistics
import sys
import time
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import migrate  # noqa: E402
from app.routers.assessments import HISTORY_PAGE_SIZE, history_sql  # noqa: E402

COUNTRY_ID = 3          # «Германия» в тестовых данных: одна из шести стран, у каждой около 1/6 оценок
USERS = 300
HEAVY_ROWS = 20_000     # у пользователя 1 (тяжёлый случай); у остальных поровну оставшегося


def fill(conn, total: int) -> None:
    conn.execute("INSERT INTO countries (code, name) VALUES ('KZ','Казахстан'),('GE','Грузия'),('DE','Германия'),"
                 "('MY','Малайзия'),('EC','Эквадор'),('CH','Швейцария')")
    conn.execute("INSERT INTO users (email, password_hash) SELECT 'u'||g||'@example.com', 'x' FROM generate_series(1, %s) g", (USERS,))
    conn.execute("INSERT INTO profiles (user_id, name, net_income_usd, savings_usd, monthly_expenses_usd, age) "
                 "SELECT g, 'p', 3000, 8000, 1000, 28 FROM generate_series(1, %s) g", (USERS,))
    conn.execute("INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, "
                 "tax_rate_pct, entry_type, visa_free_days, source_url) "
                 "SELECT id, '2026-12-01', 600, 400, 750, 10, 'visa_free', 30, 'https://www.numbeo.com/x' FROM countries")
    heavy = min(HEAVY_ROWS, total // 3)
    rest = total - heavy
    # даты за два года, около 3% оценок в архиве; снимки по ~700 байт, как у настоящих оценок
    conn.execute("""
        INSERT INTO assessments (user_id, profile_id, country_id, indicator_id, expected_income_usd, profile_snapshot,
                                 indicators_snapshot, verdict, shortfall_usd, months_to_ready, idempotency_key, archived_at, created_at)
        SELECT u, u, 1 + (g %% 6), 1 + (g %% 6), 1000 + (g %% 50) * 100,
               jsonb_build_object('name', 'p', 'savings', 8000, 'pad', repeat('x', 300)),
               jsonb_build_object('cost', 600, 'rent', 400, 'pad', repeat('y', 300)),
               (ARRAY['ready', 'almost', 'not_ready'])[1 + (g %% 3)], (g %% 7) * 100, g %% 12, 'k' || u || '-' || g,
               CASE WHEN g %% 33 = 0 THEN now() END, now() - (random() * interval '730 days')
        FROM (SELECT 1 AS u, g FROM generate_series(1, %s) g
              UNION ALL SELECT 2 + (g %% (%s - 1)) AS u, g FROM generate_series(1, %s) g) s""", (heavy, USERS, rest))
    conn.execute("ANALYZE")


def explain(conn, sql: str, params: dict, runs: int = 7):
    """Лучшее и медианное время из нескольких прогонов и текст плана лучшего прогона."""
    results = []
    for _ in range(runs):
        lines = [r[0] for r in conn.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)]
        ms = float(re.search(r"Execution Time: ([\d.]+) ms", lines[-1]).group(1))
        results.append((ms, lines))
    best = min(results, key=lambda r: r[0])
    return best[0], statistics.median(r[0] for r in results), best[1]


def uses_index(lines: list[str], name: str) -> bool:
    return any(name in ln for ln in lines)


def has_sort(lines: list[str]) -> bool:
    return any(re.search(r"^\s*(->\s+)?(Incremental )?Sort\b", ln) for ln in lines)


CASES = [
    ("A. вся история, обычный пользователь (около 450 оценок)", False, 5),
    ("B. вся история, активный пользователь (20 000 оценок)", False, 1),
    ("C. история по стране, обычный пользователь", True, 5),
    ("D. история по стране, активный пользователь", True, 1),
]


def measure(url: str) -> list[dict]:
    out = []
    with psycopg.connect(url, autocommit=True) as conn:
        for title, with_country, user_id in CASES:
            params = {"user_id": user_id, "country_id": COUNTRY_ID if with_country else None,
                      "limit": HISTORY_PAGE_SIZE, "offset": 0}
            best, median, lines = explain(conn, history_sql(with_country), params)
            out.append({"title": title, "best": best, "median": median, "lines": lines,
                        "index": uses_index(lines, "assessments_history_idx"), "sort": has_sort(lines)})
    return out


CANDIDATES = [
    ("без индекса (только ключ идемпотентности)", None),
    ("1. из ТЗ: (user_id, country_id, created_at DESC)", "CREATE INDEX cand_idx ON assessments (user_id, country_id, created_at DESC)"),
    ("2. (user_id, country_id, created_at DESC, id DESC), частичный", "CREATE INDEX cand_idx ON assessments (user_id, country_id, created_at DESC, id DESC) WHERE archived_at IS NULL"),
    ("3. выбранный: (user_id, created_at DESC, id DESC), частичный", "CREATE INDEX cand_idx ON assessments (user_id, created_at DESC, id DESC) WHERE archived_at IS NULL"),
]


def compare_candidates(url: str) -> list[tuple[str, list[float]]]:
    """Лучшее время каждого случая A-D для каждого варианта индекса (до применения миграции 003)."""
    rows = []
    for label, ddl in CANDIDATES:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("DROP INDEX IF EXISTS cand_idx")
            if ddl:
                conn.execute(ddl)
            conn.execute("ANALYZE assessments")
        rows.append((label, [m["best"] for m in measure(url)]))
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP INDEX IF EXISTS cand_idx")
        conn.execute("ANALYZE assessments")
    return rows


def render(total: int, before: list[dict], after: list[dict], size_before: str, size_after: str, index_size: str, build_s: float,
           candidates: list[tuple[str, list[float]]]) -> str:
    md = []
    md.append("# EXPLAIN ANALYZE: история оценок до и после индекса\n")
    md.append("Файл создан скриптом `scripts/explain_history.py` (воспроизводится одной командой). Данные вымышленные.\n")
    def n(x: int) -> str:
        return f"{x:,}".replace(",", " ")
    md.append(f"- Оценок в таблице: **{n(total)}** ({USERS} пользователей: у одного {n(min(HEAVY_ROWS, total // 3))}, у остальных поровну), около 3% в архиве.")
    md.append(f"- Размер таблицы `assessments` вместе с индексами: {size_before} до, {size_after} после. Индекс: **{index_size}**, построен за {build_s:.1f} с.")
    md.append(f"- Среда: PostgreSQL 16 в Docker, {platform.system()}; время замера: лучшее из 7 прогонов (в скобках медиана), в миллисекундах.")
    md.append(f"- Запрос берётся из приложения (`history_sql`): `WHERE user_id = ? [AND country_id = ?] AND archived_at IS NULL ORDER BY created_at DESC, id DESC LIMIT {HISTORY_PAGE_SIZE}`.\n")
    md.append("## Итог\n")
    md.append("| Случай | До индекса | После индекса | Сортировка после |")
    md.append("|---|---|---|---|")
    for b, a in zip(before, after):
        md.append(f"| {b['title']} | {b['best']:.2f} мс ({b['median']:.2f}) | **{a['best']:.2f} мс** ({a['median']:.2f}) | {'нет' if not a['sort'] else 'есть'} |")
    md.append("")
    md.append("## Какие индексы пробовали (лучшее время, мс; тот же запрос с LIMIT)\n")
    md.append("| Вариант индекса | A: вся история, обычный | B: вся история, активный | C: страна, обычный | D: страна, активный |")
    md.append("|---|---|---|---|---|")
    for label, times in candidates:
        md.append(f"| {label} | " + " | ".join(f"{x:.2f}" for x in times) + " |")
    md.append("")
    md.append("Вывод: индекс из ТЗ ускоряет только запросы по стране, а основной вид «вся история» не ускоряет (сортировка остаётся). "
              "Выбранный индекс без страны покрывает оба вида: страна фильтрует строки, уже прочитанные по индексу. "
              "Варианты 1 и 2 чуть быстрее на запросах по стране (разница доли миллисекунды), вариант 3 выбран потому, что он единственный ускоряет основной вид. "
              "Индекс нужен только вместе с `LIMIT`: при предварительном замере без `LIMIT` (приложение читало и сортировало всю историю, 20 000 строк) "
              "индекс почти не помогал (около 172 против 143 мс), этот замер в скрипт не входит. Поэтому история стала постраничной.\n")
    md.append("## Планы (лучший прогон)\n")
    for b, a in zip(before, after):
        md.append(f"### {b['title']}\n")
        md.append("До:\n```text\n" + "\n".join(b["lines"]) + "\n```\n")
        md.append("После (`assessments_history_idx`):\n```text\n" + "\n".join(a["lines"]) + "\n```\n")
    return "\n".join(md)


def main() -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=150_000, help="сколько оценок создать (не меньше 10 000)")
    ap.add_argument("--write", help="записать отчёт в файл (например, docs/EXPLAIN.md)")
    args = ap.parse_args()
    if args.rows < 10_000:
        print("Нужно не меньше 10 000 строк: на малых данных PostgreSQL справедливо выбирает полный перебор.", file=sys.stderr)
        return 2
    base = os.environ["TEST_DATABASE_URL"].rpartition("/")[0]
    name = f"relocate_perf_{os.getpid()}"
    with psycopg.connect(base + "/postgres", autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    url = f"{base}/{name}"
    try:
        assert migrate.apply_migrations(url, upto="002", quiet=True) == 0          # состояние «до»: индекса ещё нет
        with psycopg.connect(url, autocommit=True) as conn:
            t0 = time.time()
            fill(conn, args.rows)
            print(f"данные: {args.rows} оценок за {time.time() - t0:.1f} с", file=sys.stderr)
            size_before = conn.execute("SELECT pg_size_pretty(pg_total_relation_size('assessments'))").fetchone()[0]
        before = measure(url)
        candidates = compare_candidates(url)
        t0 = time.time()
        assert migrate.apply_migrations(url, upto="003", quiet=True) == 0          # настоящая миграция 003
        build_s = time.time() - t0
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("ANALYZE assessments")
            size_after = conn.execute("SELECT pg_size_pretty(pg_total_relation_size('assessments'))").fetchone()[0]
            index_size = conn.execute("SELECT pg_size_pretty(pg_relation_size('assessments_history_idx'))").fetchone()[0]
        after = measure(url)
    finally:
        with psycopg.connect(base + "/postgres", autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    report = render(args.rows, before, after, size_before, size_after, index_size, build_s, candidates)
    if args.write:
        Path(args.write).write_text(report + "\n", encoding="utf-8")
        print(f"отчёт записан: {args.write}", file=sys.stderr)
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
