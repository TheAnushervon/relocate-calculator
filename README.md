# Релокейт-калькулятор

Учебный проект (курс «Вайбкодинг»): оценивает, готов ли человек с таджикским паспортом финансово и по условиям въезда переехать в страну X, и чего не хватает. Не юридическая консультация: показатели ориентировочные, у каждого есть источник и дата.

Полное ТЗ: [`docs/tz.md`](docs/tz.md). Статус: **каркас** (БД и миграция 001), приложение в разработке.

## Требования

- Docker с Compose v2
- Python 3.11+ и `venv`
- `psql` и `pg_dump` (для бэкапа и проверок)

## Запуск (с нуля)

```bash
cp .env.example .env            # задайте свой POSTGRES_PASSWORD и тот же пароль в DATABASE_URL / TEST_DATABASE_URL
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

docker compose up -d db         # БД на 127.0.0.1:5440, заодно создаёт relocate_test и relocate_restore
python scripts/migrate.py       # применяет migrations/*.sql
python scripts/seed.py          # 6 стран
```

Проверка: `psql "$DATABASE_URL" -c '\dt'`.

## Структура

| Путь | Назначение |
|---|---|
| `docker-compose.yml`, `docker/initdb/` | PostgreSQL 16, вспомогательные БД |
| `migrations/` | SQL-миграции (001 — схема) |
| `scripts/migrate.py` | применение миграций (`--upto 001` — только до версии) |
| `scripts/seed.py` | справочник стран |

## Данные

Стоимость жизни, аренда, зарплата и налоги вносятся вручную по страницам Numbeo (ссылка и дата в `source_url` и `collected_at`). Парсинг Numbeo запрещён условиями сайта, API платный. Профиль в демо вымышленный.

## Остановка

```bash
docker compose down        # данные остаются в томе
docker compose down -v     # удалить и данные
```
