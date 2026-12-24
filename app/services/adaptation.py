import re
import unicodedata

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.rss import CATEGORIES
from app.repositories.adaptation import AdaptationRepository
from app.repositories.profile import ProfileRepository
from app.schemas.adaptation import (
    FeedbackChoice,
    FeedbackResult,
    Recommendation,
    RecommendationPage,
    RecommendationReason,
)
from app.schemas.news import NewsItem

CATEGORY_TERMS = {
    "technology": {"technology", "tech", "it", "programming", "технологии", "ит", "программирование"},
    "science": {"science", "physics", "research", "наука", "физика", "исследования"},
    "space": {"space", "astronomy", "космос", "астрономия", "космонавтика"},
}
MAX_FEEDBACK = 10_000


class ArticleNotFound(Exception):
    pass


class FeedbackConflict(Exception):
    pass


class FeedbackLimitReached(Exception):
    pass


def matching_categories(interests: list[str]) -> set[str]:
    normalized = " ".join(unicodedata.normalize("NFKC", value).casefold() for value in interests)
    words = set(re.findall(r"[\w]+", normalized))
    return {category for category, terms in CATEGORY_TERMS.items() if terms & words}


class AdaptationService:
    def __init__(
        self, repository: AdaptationRepository, profiles: ProfileRepository, session: AsyncSession
    ) -> None:
        self.repository = repository
        self.profiles = profiles
        self.session = session

    async def article_votes(self, article_ids: list[int]) -> dict[int, int]:
        return await self.repository.article_votes(article_ids) if article_ids else {}

    async def recommendations(self, offset: int, limit: int) -> RecommendationPage:
        profile = await self.profiles.get()
        matching = matching_categories(profile.interests) if profile is not None else set()
        weights = await self.repository.weights()
        scores = {
            category: (5 if category in matching else 0) + weights.get(category, 0)
            for category in CATEGORIES
        }
        rows = await self.repository.rank(scores, offset, limit)
        return RecommendationPage(
            items=[
                Recommendation(
                    **NewsItem.model_validate(row).model_dump(),
                    score=scores[row.category],
                    reason=RecommendationReason(
                        matches_interest=row.category in matching,
                        base_weight=5 if row.category in matching else 0,
                        adaptation_weight=weights.get(row.category, 0),
                    ),
                )
                for row in rows[:limit]
            ],
            next_offset=offset + limit if len(rows) > limit else None,
            profile_exists=profile is not None,
        )

    async def vote(self, article_id: int, feedback: FeedbackChoice) -> FeedbackResult:
        direction = 1 if feedback == "interesting" else -1
        async with self.session.begin():
            await self.repository.lock()
            article = await self.repository.article_for_vote(article_id)
            if article is None:
                raise ArticleNotFound
            vote = await self.repository.get_vote(article.canonical_url)
            if vote is not None:
                if vote.direction != direction:
                    raise FeedbackConflict
                return FeedbackResult(
                    category=vote.category, feedback=feedback,
                    adaptation_weight=await self.repository.weight(vote.category), applied=False,
                )
            if await self.repository.vote_count() >= MAX_FEEDBACK:
                raise FeedbackLimitReached
            return FeedbackResult(
                category=article.category, feedback=feedback,
                adaptation_weight=await self.repository.record_vote(article, direction),
                applied=True,
            )

    async def reset(self) -> None:
        async with self.session.begin():
            await self.repository.lock()
            await self.repository.reset()
