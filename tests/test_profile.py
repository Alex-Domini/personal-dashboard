from collections.abc import AsyncIterator
from datetime import date
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app
from app.routers.profile import get_profile_service
from app.schemas.profile import ProfileWrite
from app.services.profile import ProfileService, calculate_age, calculate_zodiac_sign


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def profile_service() -> AsyncMock:
    return AsyncMock(spec=ProfileService)


@pytest.fixture
async def profile_client(profile_service: AsyncMock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    app.dependency_overrides[get_profile_service] = lambda: profile_service
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


@pytest.mark.parametrize(
    ("birth_date", "today", "age"),
    [
        (date(2000, 7, 15), date(2025, 7, 14), 24),
        (date(2000, 7, 15), date(2025, 7, 15), 25),
        (date(2000, 2, 29), date(2024, 2, 29), 24),
        (date(2000, 2, 29), date(2025, 2, 28), 24),
        (date(2000, 2, 29), date(2025, 3, 1), 25),
        (date(2025, 1, 1), date(2025, 1, 1), 0),
    ],
)
def test_calculate_age(birth_date: date, today: date, age: int) -> None:
    assert calculate_age(birth_date, today) == age


@pytest.mark.parametrize(
    ("month", "day", "previous_sign", "sign"),
    [
        (1, 20, "capricorn", "aquarius"),
        (2, 19, "aquarius", "pisces"),
        (3, 21, "pisces", "aries"),
        (4, 20, "aries", "taurus"),
        (5, 21, "taurus", "gemini"),
        (6, 21, "gemini", "cancer"),
        (7, 23, "cancer", "leo"),
        (8, 23, "leo", "virgo"),
        (9, 23, "virgo", "libra"),
        (10, 23, "libra", "scorpio"),
        (11, 22, "scorpio", "sagittarius"),
        (12, 22, "sagittarius", "capricorn"),
    ],
)
def test_zodiac_boundaries(month: int, day: int, previous_sign: str, sign: str) -> None:
    assert calculate_zodiac_sign(date(2000, month, day - 1)) == previous_sign
    assert calculate_zodiac_sign(date(2000, month, day)) == sign


def test_profile_validates_and_trims_interests() -> None:
    payload = ProfileWrite.model_validate(
        {"birth_date": "2000-02-29", "interests": ["  Reading  ", "z" * 64]}
    )
    assert payload.birth_date == date(2000, 2, 29)
    assert payload.interests == ["Reading", "z" * 64]


@pytest.mark.parametrize(
    "overrides",
    [
        {"birth_date": 946684800},
        {"birth_date": "2000-02-30"},
        {"birth_date": "2000-2-09"},
        {"birth_date": "2000-02-09T00:00:00Z"},
        {"interests": ["  "]},
        {"interests": ["Lernen", " lernen "]},
        {"interests": ["z" * 65]},
        {"interests": [str(index) for index in range(21)]},
        {"interests": ["x\x00y"]},
        {"interests": ["\ud800"]},
        {"interests": [1]},
        {"age": 25},
    ],
)
def test_profile_rejects_invalid_data(overrides: dict[str, object]) -> None:
    payload = {"birth_date": "2000-02-29", "interests": []}
    with pytest.raises(ValidationError):
        ProfileWrite.model_validate(payload | overrides)


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["POST", "PUT"])
async def test_validation_response_omits_personal_data(
    profile_client: httpx.AsyncClient, profile_service: AsyncMock, method: str
) -> None:
    response = await profile_client.request(
        method,
        "/profile",
        json={
            "birth_date": "private-invalid-date",
            "interests": [
                "private-valid-interest",
                {"private-nested-key": ["private-nested-value"]},
            ],
            "private-extra-key": {"interest": "private-extra-value"},
        },
    )
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Invalid profile data"}
    profile_service.create.assert_not_awaited()
    profile_service.update.assert_not_awaited()


@pytest.mark.anyio
async def test_malformed_json_does_not_echo_body(profile_client: httpx.AsyncClient) -> None:
    response = await profile_client.post(
        "/profile",
        headers={"Content-Type": "application/json"},
        content=b'{"interests": ["private-incomplete-payload"',
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid profile data"}


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["POST", "PUT"])
async def test_profile_writes_require_json(
    profile_client: httpx.AsyncClient, profile_service: AsyncMock, method: str
) -> None:
    response = await profile_client.request(
        method,
        "/profile",
        headers={"Content-Type": "text/plain"},
        content=b'{"birth_date": "2000-01-01", "interests": []}',
    )
    assert response.status_code == 415
    assert response.headers["cache-control"] == "no-store"
    profile_service.create.assert_not_awaited()
    profile_service.update.assert_not_awaited()


def test_profile_openapi_describes_sanitized_validation_error() -> None:
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=True))
    responses = app.openapi()["paths"]["/profile"]["post"]["responses"]
    error_schema = responses["422"]["content"]["application/json"]["schema"]
    assert error_schema == {"$ref": "#/components/schemas/ProfileError"}
