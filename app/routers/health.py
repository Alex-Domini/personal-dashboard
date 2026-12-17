from typing import Literal

from fastapi import APIRouter, Response

router = APIRouter()


@router.get("/health")
async def health(response: Response) -> dict[str, Literal["ok"]]:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok"}
