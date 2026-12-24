from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from app.core.database import get_db_session
from app.repositories.habit import HabitRepository
from app.schemas.calendar import CalendarDate
from app.schemas.habit import (
    HabitDayPage,
    HabitError,
    HabitHistoryPage,
    HabitId,
    HabitRead,
    HabitWrite,
    PageLimit,
)
from app.services.habit import HabitNotFound, HabitService, InvalidHabitDates

MAX_BODY_BYTES = 16 * 1024


class HabitRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                # Exercise the router's stream limit even for routes without a body field.
                await request.body()
                if self.body_field is not None:
                    media_type = request.headers.get("content-type", "").split(";", 1)[0]
                    if media_type.strip().lower() != "application/json":
                        raise HTTPException(
                            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Expected application/json"
                        )
                response = await handler(request)
            except RequestValidationError:
                response = JSONResponse(
                    {"detail": "Invalid habit data"}, status.HTTP_422_UNPROCESSABLE_CONTENT
                )
            except InvalidHabitDates as error:
                response = JSONResponse(
                    {"detail": str(error)}, status.HTTP_422_UNPROCESSABLE_CONTENT
                )
            except HabitNotFound:
                response = JSONResponse(
                    {"detail": "Habit not found"}, status.HTTP_404_NOT_FOUND
                )
            except ClientDisconnect:
                response = JSONResponse(
                    {"detail": "Incomplete request body"}, status.HTTP_400_BAD_REQUEST
                )
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(
    prefix="/habits",
    route_class=HabitRoute,
    max_body_size=MAX_BODY_BYTES,
    responses={
        413: {
            "description": "Content Too Large",
            "model": HabitError,
            "content": {"text/plain": {"schema": {"type": "string"}}},
        },
        422: {"model": HabitError},
        503: {"model": HabitError},
    },
)
NOT_FOUND = {404: {"model": HabitError}}
UNSUPPORTED_MEDIA = {415: {"model": HabitError}}


def get_habit_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> HabitService:
    return HabitService(HabitRepository(session), session)


HabitDependency = Annotated[HabitService, Depends(get_habit_service)]


@router.get("")
async def list_habits(
    day: Annotated[CalendarDate, Query(alias="date")],
    service: HabitDependency,
    after_id: HabitId | None = None,
    limit: PageLimit = 25,
) -> HabitDayPage:
    return await service.list_for_day(day, after_id, limit)


@router.get("/history")
async def habit_history(
    start_date: CalendarDate,
    end_date: CalendarDate,
    service: HabitDependency,
    after_id: HabitId | None = None,
    limit: PageLimit = 25,
) -> HabitHistoryPage:
    return await service.history(start_date, end_date, after_id, limit)


@router.get("/{habit_id}", responses=NOT_FOUND)
async def get_habit(habit_id: HabitId, service: HabitDependency) -> HabitRead:
    return await service.get(habit_id)


@router.post("", status_code=status.HTTP_201_CREATED, responses=UNSUPPORTED_MEDIA)
async def create_habit(data: HabitWrite, service: HabitDependency) -> HabitRead:
    return await service.create(data)


@router.put("/{habit_id}", responses={**NOT_FOUND, **UNSUPPORTED_MEDIA})
async def update_habit(
    habit_id: HabitId, data: HabitWrite, service: HabitDependency
) -> HabitRead:
    return await service.update(habit_id, data)


@router.delete("/{habit_id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
async def delete_habit(habit_id: HabitId, service: HabitDependency) -> None:
    await service.delete(habit_id)


@router.put(
    "/{habit_id}/completions/{completed_on}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
)
async def mark_habit(
    habit_id: HabitId, completed_on: CalendarDate, service: HabitDependency
) -> None:
    await service.mark(habit_id, completed_on)


@router.delete(
    "/{habit_id}/completions/{completed_on}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
)
async def unmark_habit(
    habit_id: HabitId, completed_on: CalendarDate, service: HabitDependency
) -> None:
    await service.unmark(habit_id, completed_on)
