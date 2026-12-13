"""Применяет SQL-миграции из migrations/ по порядку.

Использование:
    python scripts/migrate.py                 # все миграции
    python scripts/migrate.py --upto 001      # только до 001 включительно (для теста миграции)
    python scripts/migrate.py --db URL        # другая БД вместо DATABASE_URL

Применённые версии хранятся в таблице schema_migrations. Каждая миграция идёт
в своей транзакции: при ошибке она откатывается целиком.
"""
import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "migrations"


def apply_migrations(db_url: str, upto: str | None = None, quiet: bool = False) -> int:
    """Применяет неприменённые миграции. Возвращает 0 при успехе, 1 при ошибке миграции."""

    def say(msg: str) -> None:
        if not quiet:
            print(msg)

    files = sorted(MIGRATIONS.glob("*.sql"))
    with psycopg.connect(db_url) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        conn.commit()
        done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        applied = 0
        for f in files:
            version = f.name.split("_", 1)[0]
            if upto and version > upto:
                break
            if version in done:
                say(f"= {f.name} уже применена")
                continue
            try:
                with conn.transaction():
                    conn.execute(f.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
            except Exception as exc:
                print(f"! {f.name}: ошибка, миграция откатана: {exc}", file=sys.stderr)
                return 1
            say(f"+ {f.name} применена")
            applied += 1
        say(f"Готово. Применено новых: {applied}")
    return 0


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--upto", help="последняя версия для применения, например 001")
    args = parser.parse_args()
    if not args.db:
        print("Нет DATABASE_URL (см. .env.example)", file=sys.stderr)
        return 2
    return apply_migrations(args.db, args.upto)


if __name__ == "__main__":
    raise SystemExit(main())
