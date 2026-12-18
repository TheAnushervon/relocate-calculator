"""Настройки приложения из переменных окружения (.env подхватывается автоматически)."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    database_url: str
    secret_key: str
    app_env: str
    token_ttl_minutes: int
    # Контролируемый сбой для теста отката (T4): работает ТОЛЬКО при APP_ENV=test
    fail_after_assessment: bool = False


def get_settings() -> Settings:
    """Читает окружение при каждом вызове, чтобы тесты могли подменять значения."""
    database_url = os.environ.get("DATABASE_URL")
    secret_key = os.environ.get("SECRET_KEY", "")
    if not database_url:
        raise RuntimeError("Не задан DATABASE_URL (см. .env.example)")
    if len(secret_key) < 32 or secret_key == "change_me_to_a_long_random_string":
        raise RuntimeError("SECRET_KEY должен быть случайной строкой от 32 символов (см. .env.example)")
    app_env = os.environ.get("APP_ENV", "prod")
    return Settings(
        database_url=database_url,
        secret_key=secret_key,
        app_env=app_env,
        token_ttl_minutes=int(os.environ.get("TOKEN_TTL_MINUTES", "60")),
        fail_after_assessment=app_env == "test" and os.environ.get("FAIL_AFTER_ASSESSMENT") == "1",
    )
