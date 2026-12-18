"""Заполняет справочник стран и показатели стран (идемпотентно: повторный запуск ничего не дублирует).

Показатели берутся из data/country_indicators.csv (источник и дата в каждой строке; парсинг Numbeo не используется,
значения внесены вручную и сверены, см. примечания в файле). Условия въезда по гражданствам: data/entry_rules.csv (scripts/load_entry_rules.py). Только страны: --no-indicators.

Использование: python scripts/seed.py [--db URL] [--no-indicators]
"""
import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from load_entry_rules import DEFAULT_FILE as ENTRY_FILE, load as load_entry, read_rows as read_entry
from load_indicators import DEFAULT_FILE, load, read_rows

ROOT = Path(__file__).resolve().parent.parent

COUNTRIES = [
    ("KZ", "Казахстан", "СНГ"),
    ("GE", "Грузия", "Кавказ"),
    ("DE", "Германия", "Европа"),
    ("MY", "Малайзия", "Азия"),
    ("EC", "Эквадор", "Южная Америка"),
    ("CH", "Швейцария", "Европа"),
    # шаг 13: ещё 10 стран для сравнения
    ("TR", "Турция", "Ближний Восток"),
    ("AE", "ОАЭ", "Ближний Восток"),
    ("TH", "Таиланд", "Азия"),
    ("RS", "Сербия", "Европа"),
    ("AM", "Армения", "Кавказ"),
    ("PT", "Португалия", "Европа"),
    ("ES", "Испания", "Европа"),
    ("PL", "Польша", "Европа"),
    ("VN", "Вьетнам", "Азия"),
    ("MX", "Мексика", "Северная Америка"),
]


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--no-indicators", action="store_true", help="не загружать показатели стран из data/country_indicators.csv")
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
    if not args.no_indicators and DEFAULT_FILE.exists():
        with psycopg.connect(args.db) as conn:
            stats = load(conn, read_rows(DEFAULT_FILE))
        print(f"Показатели стран из data/country_indicators.csv: добавлено {stats['inserted']}, пропущено (уже есть) {stats['skipped']}")
    if not args.no_indicators and ENTRY_FILE.exists():
        with psycopg.connect(args.db) as conn:
            stats = load_entry(conn, read_entry(ENTRY_FILE))
        print(f"Условия въезда из data/entry_rules.csv: добавлено {stats['inserted']}, пропущено (уже есть) {stats['skipped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
