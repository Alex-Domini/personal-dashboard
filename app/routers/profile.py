from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException

from app.core.database import get_db_session
from app.repositories.profile import ProfileRepository
from app.schemas.profile import ProfileError, ProfileRead, ProfileWrite
from app.services.profile import (
    FutureBirthDate,
    ProfileAlreadyExists,
    ProfileNotFound,
    ProfileService,
)


class ProfileRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                if request.method in {"POST", "PUT"}:
                    media_type = request.headers.get("content-type", "").split(";", 1)[0]
                    if media_type.strip().lower() != "application/json":
                        raise HTTPException(
                            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Expected application/json"
                        )
                response = await handler(request)
            except RequestValidationError:
                # Validation errors may contain raw values and user-supplied keys.
                response = JSONResponse(
                    {"detail": "Invalid profile data"}, status.HTTP_422_UNPROCESSABLE_CONTENT
                )
            except FutureBirthDate:
                response = JSONResponse(
                    {"detail": "Birth date cannot be in the future"},
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            except ProfileNotFound:
                response = JSONResponse(
                    {"detail": "Profile not found"}, status.HTTP_404_NOT_FOUND
                )
            except ProfileAlreadyExists:
                response = JSONResponse(
                    {"detail": "Profile already exists"}, status.HTTP_409_CONFLICT
                )
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(
    prefix="/profile",
    route_class=ProfileRoute,
    responses={503: {"model": ProfileError}},
)
WRITE_ERRORS = {415: {"model": ProfileError}, 422: {"model": ProfileError}}


def get_profile_service(session: Annotated[AsyncSession, Depends(get_db_session)]) -> ProfileService:
    return ProfileService(ProfileRepository(session), session)


ProfileDependency = Annotated[ProfileService, Depends(get_profile_service)]


@router.get("", responses={404: {"model": ProfileError}})
async def get_profile(service: ProfileDependency) -> ProfileRead:
    return await service.get()


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses={**WRITE_ERRORS, 409: {"model": ProfileError}},
)
async def create_profile(data: ProfileWrite, service: ProfileDependency) -> ProfileRead:
    return await service.create(data)


@router.put("", responses={**WRITE_ERRORS, 404: {"model": ProfileError}})
async def update_profile(data: ProfileWrite, service: ProfileDependency) -> ProfileRead:
    return await service.update(data)
