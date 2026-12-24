from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.repositories.entertainment import TarotRepository
from app.repositories.profile import ProfileRepository
from app.routers.private import PrivateRoute
from app.schemas.calendar import CalendarDate
from app.schemas.entertainment import Affirmation, DiceRoll, Horoscope, TarotReading
from app.services.entertainment import (
    EntertainmentService,
    HoroscopeProfileMissing,
    TarotDateOutsideWindow,
    TarotNotDrawn,
    affirmation,
    roll_dice,
    today_utc,
)

router = APIRouter(prefix="/entertainment", route_class=PrivateRoute, max_body_size=16 * 1024)


def get_entertainment_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> EntertainmentService:
    return EntertainmentService(TarotRepository(session), ProfileRepository(session), session)


EntertainmentDependency = Annotated[EntertainmentService, Depends(get_entertainment_service)]


@router.get("/affirmation")
async def daily_affirmation() -> Affirmation:
    return affirmation(today_utc())


@router.get("/horoscope")
async def daily_horoscope(service: EntertainmentDependency) -> Horoscope:
    try:
        return await service.horoscope(today_utc())
    except HoroscopeProfileMissing:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Create a profile to receive a zodiac horoscope"
        ) from None


@router.get("/tarot/{day}")
async def get_tarot(day: CalendarDate, service: EntertainmentDependency) -> TarotReading:
    try:
        return await service.get_draw(day)
    except TarotNotDrawn:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No card drawn for this date") from None


@router.put("/tarot/{day}")
async def draw_tarot(day: CalendarDate, service: EntertainmentDependency) -> TarotReading:
    try:
        return await service.draw(day, today_utc())
    except TarotDateOutsideWindow:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "New cards can be drawn for today and the previous 89 days (UTC)",
        ) from None


@router.post("/dice")
async def dice() -> DiceRoll:
    return roll_dice()
