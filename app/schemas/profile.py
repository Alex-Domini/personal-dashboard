import re
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Interest = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=64)
]


class ProfileWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    birth_date: date
    interests: Annotated[list[Interest], Field(strict=True, max_length=20)]

    @field_validator("birth_date", mode="before")
    @classmethod
    def require_date_string(cls, value: object) -> object:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Expected a date in YYYY-MM-DD format")
        return value

    @field_validator("interests")
    @classmethod
    def validate_interests(cls, interests: list[str]) -> list[str]:
        if any("\x00" in interest for interest in interests):
            raise ValueError("Interests cannot contain null characters")
        if len({interest.casefold() for interest in interests}) != len(interests):
            raise ValueError("Interests must be unique")
        return interests


class ProfileRead(BaseModel):
    birth_date: date
    interests: list[str]
    age: int
    zodiac_sign: str


class ProfileError(BaseModel):
    detail: str
