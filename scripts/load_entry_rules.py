"""Загружает условия въезда по гражданствам из data/entry_rules.csv в таблицу entry_rules (миграция 004).

Файл: 10 гражданств СНГ x 6 стран = 60 строк; значения взяты со страниц Wikipedia «Visa requirements for ... citizens»
(они ссылаются на Timatic), проверено 18.12.2026; у каждой строки source_url и note. Это правила въезда для туристов,
а не право жить и работать. Суммы для виз (min_savings_usd, min_income_usd) не внесены.

Использование:
    python scripts/load_entry_rules.py                 # добавить недостающие строки, существующие НЕ трогать
    python scripts/load_entry_rules.py --update        # перезаписать строки с теми же (страна, гражданство, дата)
    python scripts/load_entry_rules.py --file my.csv --db URL

Вся загрузка идёт в одной транзакции: при ошибке в любой строке не загружается ничего. Страны должны быть в справочнике.
"""
import argparse
import csv
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from load_indicators import DataError

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "data" / "entry_rules.csv"
REQUIRED = ["citizenship", "country_code", "collected_at", "entry_type", "source_url"]
ENTRY_TYPES = {"visa_free", "evisa", "visa_required", "citizen"}


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise DataError(f"в файле нет столбцов: {', '.join(missing)}")
        rows, seen = [], set()
        for n, raw in enumerate(reader, start=2):
            row = {k: (v.strip() if v is not None else "") for k, v in raw.items()}
            for col in REQUIRED:
                if row.get(col, "") == "":
                    raise DataError(f"строка {n}: пустое обязательное поле «{col}»")
            if row["entry_type"] not in ENTRY_TYPES:
                raise DataError(f"строка {n}: entry_type {row['entry_type']!r} не из {sorted(ENTRY_TYPES)}")
            if row["entry_type"] == "visa_free" and not row.get("visa_free_days"):
                raise DataError(f"строка {n}: для visa_free нужен срок visa_free_days")
            for col in ("visa_free_days", "min_savings_usd", "min_income_usd"):
                if row.get(col):
                    try:
                        Decimal(row[col])
                    except InvalidOperation:
                        raise DataError(f"строка {n}: «{col}» не число: {row[col]!r}") from None
            key = (row["citizenship"], row["country_code"], row["collected_at"])
            if key in seen:
                raise DataError(f"строка {n}: повтор пары {key}")
            seen.add(key)
            rows.append(row | {"_line": n})
        return rows


def load(conn: psycopg.Connection, rows: list[dict], update: bool = False) -> dict:
    """Загружает строки в одной транзакции. Возвращает {'inserted': N, 'updated': N, 'skipped': N}."""
    stats = {"inserted": 0, "updated": 0, "skipped": 0}
    with conn.transaction():
        for row in rows:
            c = conn.execute("SELECT id FROM countries WHERE code = %s", (row["country_code"],)).fetchone()
            if c is None:
                raise DataError(f"строка {row['_line']}: страны {row['country_code']!r} нет в справочнике (сначала python scripts/seed.py)")
            params = {
                "country_id": c[0], "cit": row["citizenship"], "collected_at": row["collected_at"], "entry": row["entry_type"],
                "days": row.get("visa_free_days") or None, "min_savings": row.get("min_savings_usd") or None,
                "min_income": row.get("min_income_usd") or None, "note": row.get("note") or None, "src": row["source_url"],
            }
            insert = (
                "INSERT INTO entry_rules (country_id, citizenship, collected_at, entry_type, visa_free_days, min_savings_usd, "
                "min_income_usd, note, source_url) VALUES (%(country_id)s, %(cit)s, %(collected_at)s, %(entry)s, %(days)s, "
                "%(min_savings)s, %(min_income)s, %(note)s, %(src)s) "
            )
            if update:
                insert += (
                    "ON CONFLICT (country_id, citizenship, collected_at) DO UPDATE SET entry_type = EXCLUDED.entry_type, "
                    "visa_free_days = EXCLUDED.visa_free_days, min_savings_usd = EXCLUDED.min_savings_usd, "
                    "min_income_usd = EXCLUDED.min_income_usd, note = EXCLUDED.note, source_url = EXCLUDED.source_url "
                    "RETURNING (xmax = 0) AS inserted"
                )
            else:
                insert += "ON CONFLICT (country_id, citizenship, collected_at) DO NOTHING RETURNING true"
            try:
                got = conn.execute(insert, params).fetchone()
            except psycopg.errors.CheckViolation as exc:
                raise DataError(
                    f"строка {row['_line']} ({row['citizenship']} -> {row['country_code']}): база отклонила значения: {str(exc).splitlines()[0]}"
                ) from None
            if got is None:
                stats["skipped"] += 1
            elif update and not got[0]:
                stats["updated"] += 1
            else:
                stats["inserted"] += 1
    return stats


def main() -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("DATABASE_URL"))
    ap.add_argument("--file", default=str(DEFAULT_FILE))
    ap.add_argument("--update", action="store_true", help="перезаписать строки с теми же (страна, гражданство, дата)")
    args = ap.parse_args()
    if not args.db:
        print("Нет DATABASE_URL (см. .env.example)", file=sys.stderr)
        return 2
    try:
        rows = read_rows(Path(args.file))
        with psycopg.connect(args.db) as conn:
            stats = load(conn, rows, update=args.update)
    except DataError as exc:
        print(f"ОШИБКА: {exc}. Ничего не загружено.", file=sys.stderr)
        return 1
    print(f"Условия въезда: добавлено {stats['inserted']}, обновлено {stats['updated']}, пропущено (уже есть) {stats['skipped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
