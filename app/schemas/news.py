from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

NewsCategory = Literal["technology", "science", "space"]
NewsLimit = Annotated[int, Field(ge=1, le=50)]
NewsOffset = Annotated[int, Field(ge=0, le=1000)]
NewsArticleId = Annotated[int, Field(gt=0, le=2**63 - 1)]
SourceOutcome = Literal["ok", "empty", "unavailable", "not_checked"]


class NewsItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    source: str
    url: str
    published_at: datetime
    category: NewsCategory


class NewsPage(BaseModel):
    items: list[NewsItem]
    next_offset: int | None
    mode: Literal["fresh", "cached", "empty"]
    last_success_at: datetime | None
    sources: dict[str, SourceOutcome]


class RefreshResult(BaseModel):
    sources: dict[str, SourceOutcome]
    last_success_at: datetime | None


class RefreshInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
