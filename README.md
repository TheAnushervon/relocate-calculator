# Релокейт-калькулятор

Учебный проект (курс «Вайбкодинг»): оценивает, готов ли человек финансово и по условиям въезда переехать в выбранную страну, и чего ему не хватает. Не юридическая консультация: показатели ориентировочные, у каждого есть источник и дата.

Полное ТЗ: [`docs/tz.md`](docs/tz.md). Журнал работ и воспроизведение шаг за шагом: [`docs/WORKLOG.md`](docs/WORKLOG.md). Статус: **готовы БД, вход в систему, профили, справочник стран, расчёт и сохранение оценки с защитой от повторов (API)**; интерфейс, миграция 002, бэкап в разработке.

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
python scripts/create_admin.py you@example.com   # администратор (спросит пароль); через API admin не создаётся
uvicorn app.main:app --reload   # API на http://127.0.0.1:8000, документация: /docs
```

Проверка БД: `psql "$DATABASE_URL" -c '\dt'`. Тесты (используют только `relocate_test`): `python -m pytest -q`.

Первый вход: `POST /auth/register` → `POST /auth/login` → заголовок `Authorization: Bearer <токен>` → `GET /me`.

## Структура

| Путь | Назначение |
|---|---|
| `docker-compose.yml`, `docker/initdb/` | PostgreSQL 16, вспомогательные БД |
| `migrations/` | SQL-миграции (001 — схема) |
| `scripts/migrate.py` | применение миграций (`--upto 001` — только до версии) |
| `scripts/seed.py` | справочник стран |

## Данные

Стоимость жизни, аренда, зарплата и налоги вносятся вручную по страницам Numbeo (ссылка и дата в `source_url` и `collected_at`). Парсинг Numbeo запрещён условиями сайта, API платный. Профиль в демо вымышленный.

## Ветки и ревью

| Ветка | Роль |
|---|---|
| `main` | «прод»: проверенный код, меняется только через PR из `dev` |
| `dev` | интеграция: сюда сливаются завершённые шаги после ревью |
| `feature/step-N-...` | работа над одним шагом, PR в `dev` |

Подробности и диаграмма: [`docs/WORKLOG.md`](docs/WORKLOG.md), раздел «Рабочий процесс Git».

## Если порт 5440 занят

Ошибка `Ports are not available ... 5440`: порт занимает другой процесс или контейнер (например, такой же проект в другом Docker-демоне: проверьте `docker context ls`). Освободите порт или смените `DB_PORT` в `.env` и порт в `DATABASE_URL` / `TEST_DATABASE_URL`.

## Остановка

```bash
docker compose down        # данные остаются в томе
docker compose down -v     # удалить и данные
```
