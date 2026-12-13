#!/bin/bash
# Создаёт вспомогательные БД: тестовую и для проверки восстановления бэкапа.
set -e
for db in relocate_test relocate_restore; do
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -c "CREATE DATABASE $db OWNER $POSTGRES_USER;"
done
