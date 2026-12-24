from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.schemas.news import NewsCategory, NewsItem

FeedbackChoice = Literal["interesting", "not_interesting"]


class FeedbackWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    feedback: FeedbackChoice


class FeedbackResult(BaseModel):
    category: NewsCategory
    feedback: FeedbackChoice
    adaptation_weight: int
    applied: bool


class RecommendationReason(BaseModel):
    matches_interest: bool
    base_weight: int
    adaptation_weight: int


class Recommendation(NewsItem):
    score: int
    reason: RecommendationReason


class RecommendationPage(BaseModel):
    items: list[Recommendation]
    next_offset: int | None
    profile_exists: bool
