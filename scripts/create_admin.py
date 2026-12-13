"""Создаёт администратора. Через API admin создать нельзя, только этим скриптом.

Использование:
    python scripts/create_admin.py admin@example.com            # пароль спросит без показа
    ADMIN_PASSWORD=... python scripts/create_admin.py admin@example.com
Если пользователь уже есть, ему выдаётся роль admin (пароль не меняется).
"""
import getpass
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.security import hash_password  # noqa: E402


def main() -> int:
    load_dotenv(ROOT / ".env")
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    email = sys.argv[1].strip().lower()
    db = os.environ.get("DATABASE_URL")
    if not db:
        print("Нет DATABASE_URL", file=sys.stderr)
        return 2
    with psycopg.connect(db) as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = %s", (email,)).fetchone()
        if existing:
            conn.execute("UPDATE users SET role = 'admin' WHERE id = %s", (existing[0],))
            print(f"{email}: роль admin выдана существующему пользователю")
            return 0
        password = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Пароль (от 8 символов): ")
        if len(password) < 8:
            print("Пароль короче 8 символов", file=sys.stderr)
            return 2
        conn.execute(
            "INSERT INTO users (email, password_hash, role) VALUES (%s, %s, 'admin')",
            (email, hash_password(password)),
        )
        print(f"{email}: администратор создан")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
