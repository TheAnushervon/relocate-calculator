"""Отпечаток данных БД: число строк и контрольная сумма по каждой таблице + значения счётчиков (sequence).

Зачем: после восстановления из бэкапа нужно ДОКАЗАТЬ, что данные те же, а не «выглядит похоже».
Контрольная сумма (md5) считается по текстовому виду всех строк таблицы в отсортированном порядке,
поэтому меняется при изменении любого значения в любой строке. Счётчики id входят в отпечаток:
иначе после восстановления новая запись могла бы получить уже занятый id.

Использование:
    python scripts/db_fingerprint.py --dbname relocate                       # напечатать отпечаток
    python scripts/db_fingerprint.py --dbname relocate --out fp.json         # сохранить в файл
    python scripts/db_fingerprint.py --dbname relocate_restore --expect fp.json   # сравнить с файлом (код 1 при отличиях)

Хост и пароль берутся из DATABASE_URL (.env), имя БД подменяется на --dbname (или передайте --db URL целиком).
"""
import argparse
import json
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import sql

ROOT = Path(__file__).resolve().parent.parent


def url_with_dbname(url: str, dbname: str) -> str:
    base, _, tail = url.rpartition("/")
    query = "?" + tail.split("?", 1)[1] if "?" in tail else ""
    return f"{base}/{dbname}{query}"


def fingerprint(url: str) -> dict:
    """{'tables': {имя: {'count': N, 'md5': '...'}}, 'sequences': {имя: last_value}}."""
    with psycopg.connect(url) as conn:
        conn.read_only = True
        tables = [r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name")]
        out = {"tables": {}, "sequences": {}}
        for t in tables:
            q = sql.SQL(
                "SELECT count(*), md5(coalesce(string_agg(x::text, E'\\n' ORDER BY x::text), '')) FROM {} AS x"
            ).format(sql.Identifier(t))
            n, digest = conn.execute(q).fetchone()
            out["tables"][t] = {"count": n, "md5": digest}
        for name, last in conn.execute(
                "SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public' ORDER BY sequencename"):
            out["sequences"][name] = last
    return out


def diff(expected: dict, actual: dict) -> list[str]:
    """Список понятных различий; пустой список = отпечатки совпали."""
    problems = []
    for part in ("tables", "sequences"):
        for name in sorted(set(expected[part]) | set(actual[part])):
            if name not in actual[part]:
                problems.append(f"{part}: {name} нет после восстановления")
            elif name not in expected[part]:
                problems.append(f"{part}: {name} появилась, в бэкапе её не было")
            elif expected[part][name] != actual[part][name]:
                problems.append(f"{part}: {name}: было {expected[part][name]}, стало {actual[part][name]}")
    return problems


def main() -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", help="полный адрес БД (по умолчанию DATABASE_URL)")
    ap.add_argument("--dbname", help="имя БД на том же сервере, что в DATABASE_URL")
    ap.add_argument("--out", help="сохранить отпечаток в файл")
    ap.add_argument("--expect", help="сравнить с сохранённым отпечатком")
    args = ap.parse_args()
    url = args.db or os.environ.get("DATABASE_URL")
    if not url:
        print("Нет DATABASE_URL (см. .env.example)", file=sys.stderr)
        return 2
    if args.dbname:
        url = url_with_dbname(url, args.dbname)
    fp = fingerprint(url)
    if args.out:
        Path(args.out).write_text(json.dumps(fp, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.expect:
        expected = json.loads(Path(args.expect).read_text(encoding="utf-8"))
        problems = diff(expected, fp)
        for t, v in fp["tables"].items():
            mark = "ok " if expected["tables"].get(t) == v else "!! "
            print(f"{mark}{t:<20} строк: {v['count']:<5} md5: {v['md5']}")
        for s, v in fp["sequences"].items():
            mark = "ok " if expected["sequences"].get(s) == v else "!! "
            print(f"{mark}{s:<32} last_value: {v}")
        if problems:
            print("ОТЛИЧИЯ:", *problems, sep="\n  ")
            return 1
        print("Отпечатки совпали: данные после восстановления те же.")
        return 0
    if not args.out:
        print(json.dumps(fp, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
