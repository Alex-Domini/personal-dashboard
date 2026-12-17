# Personal Dashboard

Персональный веб-кабинет с календарём, отслеживанием привычек, развлекательными сервисами и адаптивной подборкой новостей.

## Функциональность

- Персональный профиль
- Календарь
- Отслеживание привычек
- Гороскоп и установка дня
- Карты Таро
- Виртуальный кубик
- Персонализированная подборка новостей
- Адаптивная система рекомендаций

## Технологический стек

| Компонент | Технологии |
|---|---|
| Backend | Python 3.13, FastAPI, Pydantic |
| Database | PostgreSQL, SQLAlchemy 2.0 Async, Alembic |
| Frontend | Jinja2, HTMX, JavaScript, Tailwind CSS |
| HTTP Client | HTTPX |
| Testing | Pytest |
| Infrastructure | Docker Compose |
| CI/CD | GitHub Actions |

## Архитектура и безопасность

Проект разрабатывается на основе многослойной архитектуры с применением принципов Secure by Design, Defense in Depth и Least Privilege.

## Локальный запуск

Требования: Python 3.13.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip==26.3.1
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-server-header
```

Проверка доступности приложения:

```powershell
curl.exe -i http://127.0.0.1:8000/health
```

## Конфигурация

Пример конфигурации находится в `.env.example`.

Swagger UI, ReDoc и OpenAPI по умолчанию отключены. Для локальной разработки документацию API можно включить через `DASHBOARD_DOCS_ENABLED=true`.

До реализации аутентификации приложение предназначено исключительно для локального использования.

## Тестирование

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -W error
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pip_audit
```

## Документация

- [Архитектура](docs/architecture.md)
- [Модель угроз](docs/threat-model.md)
- [Политика безопасности](SECURITY.md)
- [Инструкции AI-агента](AGENTS.md)

## Статус проекта

В разработке. Технологический стек включает запланированные компоненты.