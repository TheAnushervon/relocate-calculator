"""Загружает показатели стран из data/country_indicators.csv в таблицу country_indicators.

Файл составлен по страницам Wise «Cost of Living» (данные Numbeo), сверено 18.12.2026; у каждой строки есть source_url и note
с пояснениями (в том числе какие значения являются допущениями). Парсинг Numbeo не используется: значения взяты вручную.

Использование:
    python scripts/load_indicators.py                 # добавить недостающие строки, существующие НЕ трогать
    python scripts/load_indicators.py --update        # перезаписать строки с теми же (страна, дата)
    python scripts/load_indicators.py --file my.csv --db URL

Повторный запуск ничего не дублирует (ключ: страна + дата). Вся загрузка идёт в одной транзакции: при ошибке в любой строке
не загружается ничего. Страны должны уже быть в справочнике (python scripts/seed.py).
"""
import argparse
import csv
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "data" / "country_indicators.csv"
REQUIRED = ["code", "collected_at", "cost_living_usd", "rent_1br_usd", "avg_net_salary_usd", "tax_rate_pct", "entry_type", "source_url"]
OPTIONAL = ["visa_free_days", "min_savings_usd", "min_income_usd", "note"]


class DataError(Exception):
    """Ошибка в файле данных; в сообщении номер строки."""


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise DataError(f"в файле нет столбцов: {', '.join(missing)}")
        rows = []
        for n, raw in enumerate(reader, start=2):
            row = {k: (v.strip() if v is not None else "") for k, v in raw.items()}
            for col in REQUIRED:
                if row.get(col, "") == "":
                    raise DataError(f"строка {n}: пустое обязательное поле «{col}»")
            for col in ("cost_living_usd", "rent_1br_usd", "avg_net_salary_usd", "tax_rate_pct", "min_savings_usd", "min_income_usd"):
                if row.get(col):
                    try:
                        Decimal(row[col])
                    except InvalidOperation:
                        raise DataError(f"строка {n}: «{col}» не число: {row[col]!r}") from None
            rows.append(row | {"_line": n})
        return rows


def load(conn: psycopg.Connection, rows: list[dict], update: bool = False) -> dict:
    """Загружает строки в одной транзакции. Возвращает {'inserted': N, 'updated': N, 'skipped': N}."""
    stats = {"inserted": 0, "updated": 0, "skipped": 0}
    with conn.transaction():
        for row in rows:
            c = conn.execute("SELECT id FROM countries WHERE code = %s", (row["code"],)).fetchone()
            if c is None:
                raise DataError(f"строка {row['_line']}: страны {row['code']!r} нет в справочнике (сначала python scripts/seed.py)")
            params = {
                "country_id": c[0], "collected_at": row["collected_at"], "cost": row["cost_living_usd"], "rent": row["rent_1br_usd"],
                "salary": row["avg_net_salary_usd"], "tax": row["tax_rate_pct"], "entry": row["entry_type"],
                "days": row.get("visa_free_days") or None, "min_savings": row.get("min_savings_usd") or None,
                "min_income": row.get("min_income_usd") or None, "note": row.get("note") or None, "src": row["source_url"],
            }
            insert = (
                "INSERT INTO country_indicators (country_id, collected_at, cost_living_usd, rent_1br_usd, avg_net_salary_usd, tax_rate_pct, "
                "entry_type, visa_free_days, min_savings_usd, min_income_usd, note, source_url) "
                "VALUES (%(country_id)s, %(collected_at)s, %(cost)s, %(rent)s, %(salary)s, %(tax)s, %(entry)s, %(days)s, %(min_savings)s, "
                "%(min_income)s, %(note)s, %(src)s) "
            )
            if update:
                insert += (
                    "ON CONFLICT (country_id, collected_at) DO UPDATE SET cost_living_usd = EXCLUDED.cost_living_usd, "
                    "rent_1br_usd = EXCLUDED.rent_1br_usd, avg_net_salary_usd = EXCLUDED.avg_net_salary_usd, tax_rate_pct = EXCLUDED.tax_rate_pct, "
                    "entry_type = EXCLUDED.entry_type, visa_free_days = EXCLUDED.visa_free_days, min_savings_usd = EXCLUDED.min_savings_usd, "
                    "min_income_usd = EXCLUDED.min_income_usd, note = EXCLUDED.note, source_url = EXCLUDED.source_url "
                    "RETURNING (xmax = 0) AS inserted"
                )
            else:
                insert += "ON CONFLICT (country_id, collected_at) DO NOTHING RETURNING true"
            try:
                got = conn.execute(insert, params).fetchone()
            except psycopg.errors.CheckViolation as exc:
                raise DataError(f"строка {row['_line']} ({row['code']}): база отклонила значения: {str(exc).splitlines()[0]}") from None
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
    ap.add_argument("--update", action="store_true", help="перезаписать строки с теми же (страна, дата)")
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
    print(f"Показатели стран: добавлено {stats['inserted']}, обновлено {stats['updated']}, пропущено (уже есть) {stats['skipped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
