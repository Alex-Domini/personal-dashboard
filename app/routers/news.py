from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.rss import RSSClient
from app.core.database import get_db_session
from app.repositories.adaptation import AdaptationRepository
from app.repositories.news import NewsRepository
from app.repositories.profile import ProfileRepository
from app.routers.private import PrivateRoute
from app.schemas.adaptation import FeedbackResult, FeedbackWrite, RecommendationPage
from app.schemas.news import (
    NewsArticleId,
    NewsLimit,
    NewsOffset,
    NewsPage,
    RefreshInput,
    RefreshResult,
)
from app.services.adaptation import (
    AdaptationService,
    ArticleNotFound,
    FeedbackConflict,
    FeedbackLimitReached,
)
from app.services.news import NewsService, RefreshUnavailable

router = APIRouter(prefix="/news", route_class=PrivateRoute, max_body_size=16 * 1024)


def get_rss_client(request: Request) -> RSSClient:
    client: RSSClient | None = getattr(request.app.state, "rss_client", None)
    if client is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "RSS client unavailable")
    return client


def get_news_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    client: Annotated[RSSClient, Depends(get_rss_client)],
) -> NewsService:
    return NewsService(NewsRepository(session), session, client)


NewsDependency = Annotated[NewsService, Depends(get_news_service)]


def get_adaptation_service(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> AdaptationService:
    return AdaptationService(AdaptationRepository(session), ProfileRepository(session), session)


AdaptationDependency = Annotated[AdaptationService, Depends(get_adaptation_service)]


@router.get("")
async def list_news(service: NewsDependency, limit: NewsLimit = 25, offset: NewsOffset = 0) -> NewsPage:
    return await service.list(offset, limit)


@router.post("/refresh")
async def refresh_news(service: NewsDependency, data: RefreshInput | None = None) -> RefreshResult:
    try:
        return await service.refresh()
    except RefreshUnavailable:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Refresh already requested within the last five minutes"
        ) from None


@router.get("/recommendations")
async def recommendations(
    service: AdaptationDependency, limit: NewsLimit = 25, offset: NewsOffset = 0
) -> RecommendationPage:
    return await service.recommendations(offset, limit)


@router.put("/{article_id}/feedback")
async def vote(
    article_id: NewsArticleId, data: FeedbackWrite, service: AdaptationDependency
) -> FeedbackResult:
    try:
        return await service.vote(article_id, data.feedback)
    except ArticleNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Article not found") from None
    except FeedbackConflict:
        raise HTTPException(status.HTTP_409_CONFLICT, "Article already has a different vote") from None
    except FeedbackLimitReached:
        raise HTTPException(status.HTTP_409_CONFLICT, "Feedback limit reached until reset") from None


@router.delete("/adaptation", status_code=status.HTTP_204_NO_CONTENT)
async def reset_adaptation(service: AdaptationDependency) -> None:
    await service.reset()
