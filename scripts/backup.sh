#!/usr/bin/env bash
# Бэкап БД: pg_dump внутри контейнера БД (версия клиента всегда равна версии сервера) + отпечаток данных.
#
# Использование:  scripts/backup.sh            -> backups/relocate-ГГГГММДД-ЧЧММСС.dump (+ .fingerprint.json рядом)
# Настройки (необязательно, переменные окружения):
#   BACKUP_DB     какую БД копировать            (по умолчанию POSTGRES_DB из .env, обычно relocate)
#   BACKUP_DIR    куда класть файлы               (по умолчанию backups/)
#   DB_CONTAINER  имя контейнера PostgreSQL       (по умолчанию relocate_db)
#   DOCKER        команда docker                  (по умолчанию docker; для другого демона: "docker --context default")
#
# Файл .dump содержит хэши паролей и личные данные: он в .gitignore, не отправляйте его в репозиторий.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
envval() {  # значение из окружения или из .env (файл не исполняется, читается одна строка)
  local name="$1" def="${2:-}"
  if [ -n "${!name:-}" ]; then printf '%s' "${!name}"; return; fi
  local line=""
  [ -f "$ROOT/.env" ] && line="$(grep -E "^${name}=" "$ROOT/.env" | head -1 || true)"
  if [ -n "$line" ]; then printf '%s' "${line#*=}"; else printf '%s' "$def"; fi
}

DOCKER="${DOCKER:-docker}"
CONTAINER="${DB_CONTAINER:-relocate_db}"
PGUSER_="$(envval POSTGRES_USER relocate)"
DB="${BACKUP_DB:-$(envval POSTGRES_DB relocate)}"
DIR="${BACKUP_DIR:-$ROOT/backups}"
PY="$ROOT/.venv/bin/python"; [ -x "$PY" ] || PY="python3"

mkdir -p "$DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$DIR/${DB}-${STAMP}.dump"
TMP="$OUT.part"
trap 'rm -f "$TMP" "$TMP.fp"' EXIT

echo "→ Бэкап БД «$DB» из контейнера «$CONTAINER»"
# 1. отпечаток до копирования; 2. дамп (custom-формат, сжат); 3. отпечаток после
"$PY" "$ROOT/scripts/db_fingerprint.py" --dbname "$DB" --out "$TMP.fp"
$DOCKER exec "$CONTAINER" pg_dump -U "$PGUSER_" -d "$DB" --format=custom --no-owner --no-privileges > "$TMP"
[ -s "$TMP" ] || { echo "ОШИБКА: дамп пустой" >&2; exit 1; }
"$PY" "$ROOT/scripts/db_fingerprint.py" --dbname "$DB" --expect "$TMP.fp" > /dev/null \
  || { echo "ОШИБКА: данные менялись во время бэкапа, повторите" >&2; exit 1; }

# 4. файл читается pg_restore (оглавление не пустое) — значит, это настоящий дамп, а не обрезанный файл
$DOCKER exec -i "$CONTAINER" pg_restore --list < "$TMP" | grep -q "TABLE DATA" \
  || { echo "ОШИБКА: в дампе нет данных таблиц" >&2; exit 1; }

mv "$TMP" "$OUT"; mv "$TMP.fp" "$OUT.fingerprint.json"
echo "✓ Готово: $OUT ($(du -h "$OUT" | cut -f1), sha256 $(sha256sum "$OUT" | cut -c1-16)…)"
echo "  Отпечаток данных: $OUT.fingerprint.json"
"$PY" - "$OUT.fingerprint.json" <<'PYEOF'
import json, sys
fp = json.load(open(sys.argv[1], encoding="utf-8"))
for t, v in fp["tables"].items():
    print(f"  {t:<20} строк: {v['count']}")
PYEOF
