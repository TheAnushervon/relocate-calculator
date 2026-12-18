#!/usr/bin/env bash
# Восстановление бэкапа в ОТДЕЛЬНУЮ БД и проверка, что данные те же.
#
# Использование:  scripts/restore.sh backups/relocate-ГГГГММДД-ЧЧММСС.dump
# Настройки (переменные окружения):
#   RESTORE_DB    куда восстанавливать (по умолчанию relocate_restore; имя ОБЯЗАТЕЛЬНО содержит «restore»)
#   DB_CONTAINER, DOCKER — как в backup.sh
#
# Рабочая БД не затрагивается: скрипт отказывается работать с базой, в имени которой нет «restore»,
# и с базой, из которой делался бэкап. Целевая БД пересоздаётся с нуля (старое содержимое удаляется).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
envval() {
  local name="$1" def="${2:-}"
  if [ -n "${!name:-}" ]; then printf '%s' "${!name}"; return; fi
  local line=""
  [ -f "$ROOT/.env" ] && line="$(grep -E "^${name}=" "$ROOT/.env" | head -1 || true)"
  if [ -n "$line" ]; then printf '%s' "${line#*=}"; else printf '%s' "$def"; fi
}

DUMP="${1:-}"
[ -n "$DUMP" ] && [ -f "$DUMP" ] || { echo "Использование: scripts/restore.sh путь/к/файлу.dump" >&2; exit 2; }
DOCKER="${DOCKER:-docker}"
CONTAINER="${DB_CONTAINER:-relocate_db}"
PGUSER_="$(envval POSTGRES_USER relocate)"
TARGET="${RESTORE_DB:-relocate_restore}"
WORKING_DB="$(envval POSTGRES_DB relocate)"
PY="$ROOT/.venv/bin/python"; [ -x "$PY" ] || PY="python3"

case "$TARGET" in
  *restore*) ;;
  *) echo "ОТКАЗ: имя целевой БД «$TARGET» не содержит «restore» (защита рабочей БД)" >&2; exit 2 ;;
esac
[ "$TARGET" != "$WORKING_DB" ] || { echo "ОТКАЗ: нельзя восстанавливать поверх рабочей БД" >&2; exit 2; }
[[ "$TARGET" =~ ^[A-Za-z0-9_]+$ ]] || { echo "ОТКАЗ: имя БД только из букв, цифр и _" >&2; exit 2; }

echo "→ Восстановление $DUMP в БД «$TARGET»"
$DOCKER exec "$CONTAINER" psql -U "$PGUSER_" -d postgres -v ON_ERROR_STOP=1 -q \
  -c "DROP DATABASE IF EXISTS $TARGET WITH (FORCE)" -c "CREATE DATABASE $TARGET OWNER $PGUSER_"
$DOCKER exec -i "$CONTAINER" pg_restore -U "$PGUSER_" -d "$TARGET" --no-owner --no-privileges --exit-on-error < "$DUMP"
echo "✓ Данные загружены"

FP="$DUMP.fingerprint.json"
if [ -f "$FP" ]; then
  echo "→ Сверка с отпечатком, снятым при бэкапе ($FP)"
  "$PY" "$ROOT/scripts/db_fingerprint.py" --dbname "$TARGET" --expect "$FP"
else
  echo "! Файла отпечатка нет: сверка не выполнена" >&2
  exit 1
fi
