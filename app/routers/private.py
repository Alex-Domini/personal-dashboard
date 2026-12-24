from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect


class PrivateRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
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
                    {"detail": "Invalid request data"}, status.HTTP_422_UNPROCESSABLE_CONTENT
                )
            except ClientDisconnect:
                response = JSONResponse(
                    {"detail": "Incomplete request body"}, status.HTTP_400_BAD_REQUEST
                )
            except HTTPException as error:
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response

        return handle
