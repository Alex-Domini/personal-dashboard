#!/bin/sh
set -eu  # Останавливаем выполнение при ошибках

read_secret() {
    if ! LC_ALL=C awk '
        NR != 1 || length($0) != 64 || /[^0-9a-f]/ { invalid = 1; exit }
        { secret = $0 }
        END {
            if (invalid || NR != 1) exit 1
            printf "%s", secret
        }
    ' "$1"; then
        printf 'Cannot read secret or invalid format: %s\n' "$1" >&2
        return 1
    fi
}

admin_password="$(read_secret /run/secrets/db_admin_password)"  # Читаем пароль администратора
migrator_password="$(read_secret /run/secrets/db_migrator_password)"  # Читаем пароль мигратора
app_password="$(read_secret /run/secrets/db_app_password)"  # Читаем пароль приложения

if [ "${1:-}" = "--validate-only" ]; then
    printf '%s\n' 'Secret file formats validated.'
    exit 0
fi

# Передаём пароли через стандартный поток ввода
printf '%s\n' "$migrator_password" "$migrator_password" "$app_password" "$app_password" |
    PGPASSWORD="$admin_password" psql --host=db --username=dashboard_admin --dbname=dashboard --no-psqlrc --no-password --set=ON_ERROR_STOP=1 --file=/scripts/setup_roles.sql

unset admin_password migrator_password app_password  # Удаляем переменные с секретами
