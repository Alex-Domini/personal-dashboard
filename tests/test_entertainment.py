from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.config import Settings
from app.main import create_app
from app.repositories.entertainment import TarotRepository
from app.repositories.profile import ProfileRepository
from app.routers.entertainment import get_entertainment_service
from app.services import entertainment


def test_daily_text_uses_date_and_zodiac() -> None:
    day = date(2026, 10, 5)
    next_day = date(2026, 10, 6)
    birth = date(2000, 3, 21)
    assert entertainment.affirmation(day) == entertainment.affirmation(day)
    assert entertainment.affirmation(day).text != entertainment.affirmation(next_day).text
    result = entertainment.horoscope(day, birth)
    assert result == entertainment.horoscope(day, birth)
    assert result.sign == "aries" and result.entertainment
    assert result.text != entertainment.horoscope(next_day, birth).text
    assert result.text != entertainment.horoscope(day, date(2000, 3, 20)).text


@pytest.mark.parametrize("random_value", [0, 5])
def test_dice_bounds(monkeypatch: pytest.MonkeyPatch, random_value: int) -> None:
    def random_number(size: int) -> int:
        assert size == 6
        return random_value

    monkeypatch.setattr(entertainment, "randbelow", random_number)
    assert entertainment.roll_dice().value == random_value + 1


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_missing_profile_and_card_return_clear_errors(anyio_backend: str) -> None:
    profiles = AsyncMock(spec=ProfileRepository)
    profiles.get.return_value = None
    tarot = AsyncMock(spec=TarotRepository)
    tarot.get.return_value = None
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    app.dependency_overrides[get_entertainment_service] = lambda: entertainment.EntertainmentService(
        tarot, profiles, AsyncMock()
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        horoscope = await client.get("/entertainment/horoscope")
        assert horoscope.status_code == 404
        assert horoscope.json() == {"detail": "Create a profile to receive a zodiac horoscope"}
        missing = await client.get("/entertainment/tarot/2026-10-05")
        assert missing.status_code == 404
        tarot.draw.assert_not_awaited()
        invalid = await client.put("/entertainment/tarot/2026-02-29")
        assert invalid.status_code == 422
        assert (await client.get("/entertainment/affirmation")).status_code == 200


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_refresh_rejects_simple_cross_origin_media_type(anyio_backend: str) -> None:
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        response = await client.post(
            "/news/refresh", content=b"{}", headers={"Content-Type": "text/plain"}
        )
    assert response.status_code == 415


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.parametrize("days_ago, creates", [(-1, False), (0, True), (89, True), (90, False)])
async def test_tarot_creation_window(
    anyio_backend: str, days_ago: int, creates: bool
) -> None:
    today = date(2026, 12, 24)
    day = today - timedelta(days=days_ago)
    tarot = AsyncMock(spec=TarotRepository)
    tarot.get.return_value = None
    tarot.draw.return_value = 1
    service = entertainment.EntertainmentService(
        tarot, AsyncMock(spec=ProfileRepository), SimpleNamespace(begin=nullcontext)
    )
    if creates:
        assert (await service.draw(day, today)).date == day
        tarot.draw.assert_awaited_once()
    else:
        with pytest.raises(entertainment.TarotDateOutsideWindow):
            await service.draw(day, today)
        tarot.draw.assert_not_awaited()
        tarot.get.return_value = 2
        assert (await service.draw(day, today)) == await service.get_draw(day)
