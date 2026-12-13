"""Заполняет справочник стран (идемпотентно: повторный запуск ничего не дублирует).

Показатели стран (country_indicators) здесь НЕ создаются: их вносят вручную со страниц
Numbeo с указанием source_url и даты (парсинг запрещён условиями Numbeo).

Использование: python scripts/seed.py [--db URL]
"""
import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

COUNTRIES = [
    ("KZ", "Казахстан", "СНГ"),
    ("GE", "Грузия", "Кавказ"),
    ("DE", "Германия", "Европа"),
    ("MY", "Малайзия", "Азия"),
    ("EC", "Эквадор", "Южная Америка"),
    ("CH", "Швейцария", "Европа"),
]


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=os.environ.get("DATABASE_URL"))
    args = parser.parse_args()
    if not args.db:
        print("Нет DATABASE_URL (см. .env.example)", file=sys.stderr)
        return 2
    with psycopg.connect(args.db) as conn:
        with conn.transaction():
            for code, name, region in COUNTRIES:
                conn.execute(
                    "INSERT INTO countries (code, name, region) VALUES (%s, %s, %s) "
                    "ON CONFLICT (code) DO NOTHING",
                    (code, name, region),
                )
        total = conn.execute("SELECT count(*) FROM countries").fetchone()[0]
    print(f"Страны в справочнике: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
