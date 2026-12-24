from datetime import date
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

HabitId = Annotated[int, Field(gt=0, le=2**63 - 1)]
PageLimit = Annotated[int, Field(ge=1, le=50)]
HabitName = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=120)
]
HabitDescription = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, max_length=1000)
]


class HabitWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: HabitName
    description: HabitDescription | None = None

    @field_validator("name", "description")
    @classmethod
    def reject_null_characters(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Text cannot contain null characters")
        return value


class HabitRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None


class HabitStatus(HabitRead):
    completed: bool


class HabitHistoryItem(HabitRead):
    completed_dates: list[date]


class HabitDayPage(BaseModel):
    date: date
    items: list[HabitStatus]
    next_after_id: int | None


class HabitHistoryPage(BaseModel):
    start_date: date
    end_date: date
    items: list[HabitHistoryItem]
    next_after_id: int | None


class HabitError(BaseModel):
    detail: str
