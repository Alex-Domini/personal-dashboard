from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import pytest

from app.models.news import NewsArticle
from app.models.profile import Profile
from app.repositories.adaptation import AdaptationRepository
from app.repositories.profile import ProfileRepository
from app.services.adaptation import AdaptationService, matching_categories


def test_interest_aliases_use_whole_words() -> None:
    assert matching_categories(["  КОСМОС ", "Applied PHYSICS", "ＩＴ"]) == {
        "technology", "space", "science"
    }
    assert matching_categories(["literature", "spacecraft"]) == set()


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.parametrize("profile_exists", [False, True])
async def test_recommendations_combine_profile_and_saved_weights(
    anyio_backend: str, profile_exists: bool
) -> None:
    profiles = AsyncMock(spec=ProfileRepository)
    profiles.get.return_value = (
        Profile(id=1, birth_date=date(2000, 1, 1), interests=["Физика"])
        if profile_exists else None
    )
    repository = AsyncMock(spec=AdaptationRepository)
    repository.weights.return_value = {"science": -2}
    repository.rank.return_value = [
        NewsArticle(id=1, title="Synthetic headline", source="CERN", category="science",
                    url="https://home.cern/news/example", canonical_url="https://home.cern/news/example",
                    published_at=datetime.now(UTC))
    ]
    result = await AdaptationService(repository, profiles, AsyncMock()).recommendations(0, 5)
    base_weight = 5 if profile_exists else 0
    score = base_weight - 2
    repository.rank.assert_awaited_once_with({"technology": 0, "science": score, "space": 0}, 0, 5)
    assert result.profile_exists is profile_exists
    assert result.items[0].score == score
    assert result.items[0].reason.model_dump() == {
        "matches_interest": profile_exists, "base_weight": base_weight, "adaptation_weight": -2
    }
