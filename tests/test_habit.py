from collections.abc import AsyncIterator
from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app
from app.routers.habit import get_habit_service
from app.schemas.habit import HabitHistoryPage, HabitRead, HabitWrite
from app.services.habit import (
    HabitService,
    InvalidHabitDates,
    validate_completion_date,
    validate_history_range,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def habit_service() -> AsyncMock:
    return AsyncMock(spec=HabitService)


@pytest.fixture
async def habit_client(habit_service: AsyncMock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    app.dependency_overrides[get_habit_service] = lambda: habit_service
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


def test_habit_text_is_trimmed() -> None:
    habit = HabitWrite(name=" Reading ", description=" Read 10 pages ")
    assert (habit.name, habit.description) == ("Reading", "Read 10 pages")


@pytest.mark.parametrize(
    "data",
    [
        {"name": "  "},
        {"name": "a" * 121},
        {"name": 12},
        {"name": "a\x00b"},
        {"name": "\ud800"},
        {"name": "Reading", "description": "z" * 1001},
        {"name": "Reading", "description": "a\x00b"},
        {"name": "Reading", "completed": True},
    ],
)
def test_invalid_habit_body(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        HabitWrite.model_validate(data)


def test_history_range_boundaries() -> None:
    validate_history_range(date(2024, 1, 1), date(2024, 1, 1))
    validate_history_range(date(2024, 1, 1), date(2024, 12, 31))
    with pytest.raises(InvalidHabitDates):
        validate_history_range(date(2024, 1, 1), date(2025, 1, 1))
    with pytest.raises(InvalidHabitDates):
        validate_history_range(date(2024, 1, 2), date(2024, 1, 1))


def test_completion_date_boundary() -> None:
    today = date(2024, 3, 1)
    validate_completion_date(date(2024, 2, 29), today)
    validate_completion_date(today, today)
    with pytest.raises(InvalidHabitDates):
        validate_completion_date(date(2024, 3, 2), today)


@pytest.mark.anyio
async def test_history_route_is_distinct_from_detail(
    habit_client: httpx.AsyncClient, habit_service: AsyncMock
) -> None:
    day = date(2024, 2, 29)
    habit_service.history.return_value = HabitHistoryPage(
        start_date=day, end_date=day, items=[], next_after_id=None
    )
    habit_service.get.return_value = HabitRead(id=7, name="Reading", description=None)
    history = await habit_client.get("/habits/history?start_date=2024-02-29&end_date=2024-02-29")
    assert history.status_code == 200
    assert history.json()["items"] == []
    habit_service.history.assert_awaited_once_with(day, day, None, 25)
    habit_service.get.assert_not_awaited()
    missing_query = await habit_client.get("/habits/history")
    assert missing_query.status_code == 422
    detail = await habit_client.get("/habits/7")
    assert detail.status_code == 200
    habit_service.get.assert_awaited_once_with(7)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "path",
    [
        "/habits?date=2024-2-29",
        "/habits?date=2023-02-29",
        "/habits?date=2024-02-29&after_id=0",
        "/habits?date=2024-02-29&limit=51",
        "/habits?date=2024-02-29&limit=0",
        "/habits/9223372036854775808",
        "/habits/history?start_date=1700000000&end_date=2024-02-29",
    ],
)
async def test_invalid_query_returns_fixed_error(habit_client: httpx.AsyncClient, path: str) -> None:
    response = await habit_client.get(path)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid habit data"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_validation_omits_nested_request_values(
    habit_client: httpx.AsyncClient, habit_service: AsyncMock
) -> None:
    response = await habit_client.post(
        "/habits", json={"name": "private habit", "description": {"private key": "private value"}}
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid habit data"}
    habit_service.create.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("oversized", [False, True])
async def test_request_body_limit(
    habit_client: httpx.AsyncClient, habit_service: AsyncMock, streamed: bool, oversized: bool
) -> None:
    habit_service.create.return_value = HabitRead(id=7, name="Reading", description=None)
    body = b'{"name":"Reading"}'
    body = body.ljust(16 * 1024 + int(oversized))

    async def chunks() -> AsyncIterator[bytes]:
        yield body[:8192]
        yield body[8192:]

    request = habit_client.build_request(
        "POST", "/habits", headers={"Content-Type": "application/json"},
        content=chunks() if streamed else body,
    )
    assert ("content-length" in request.headers) is not streamed
    response = await habit_client.send(request)
    if oversized:
        assert response.status_code == 413
        if streamed:
            assert response.json() == {"detail": "Content Too Large"}
        else:
            assert response.text == "Content Too Large"
        habit_service.create.assert_not_awaited()
    else:
        assert response.status_code == 201
        habit_service.create.assert_awaited_once_with(HabitWrite(name="Reading"))


@pytest.mark.anyio
async def test_body_limit_on_mark_route_without_body_schema(
    habit_client: httpx.AsyncClient, habit_service: AsyncMock
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b" " * (16 * 1024)
        yield b" "

    response = await habit_client.put("/habits/7/completions/2024-02-29", content=chunks())
    assert response.status_code == 413
    habit_service.mark.assert_not_awaited()


@pytest.mark.anyio
async def test_habit_write_requires_json(
    habit_client: httpx.AsyncClient, habit_service: AsyncMock
) -> None:
    response = await habit_client.post(
        "/habits", content=b'{"name":"Reading"}', headers={"Content-Type": "text/plain"}
    )
    assert response.status_code == 415
    habit_service.create.assert_not_awaited()
