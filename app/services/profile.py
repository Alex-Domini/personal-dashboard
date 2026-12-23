from datetime import UTC, date, datetime
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile import Profile
from app.repositories.profile import ProfileRepository
from app.schemas.profile import ProfileRead, ProfileWrite

# The new sign starts on the specified day of each month.
ZODIAC_BOUNDARIES: Final = (
    (20, "aquarius"),
    (19, "pisces"),
    (21, "aries"),
    (20, "taurus"),
    (21, "gemini"),
    (21, "cancer"),
    (23, "leo"),
    (23, "virgo"),
    (23, "libra"),
    (23, "scorpio"),
    (22, "sagittarius"),
    (22, "capricorn"),
)


class ProfileNotFound(Exception):
    pass


class ProfileAlreadyExists(Exception):
    pass


class FutureBirthDate(Exception):
    pass


def calculate_age(birth_date: date, today: date) -> int:
    birthday_pending = (today.month, today.day) < (birth_date.month, birth_date.day)
    return today.year - birth_date.year - int(birthday_pending)


def calculate_zodiac_sign(birth_date: date) -> str:
    month_index = birth_date.month - 1
    first_day, sign = ZODIAC_BOUNDARIES[month_index]
    if birth_date.day < first_day:
        return ZODIAC_BOUNDARIES[month_index - 1][1]
    return sign


def profile_response(profile: Profile, today: date) -> ProfileRead:
    return ProfileRead(
        birth_date=profile.birth_date,
        interests=profile.interests,
        age=calculate_age(profile.birth_date, today),
        zodiac_sign=calculate_zodiac_sign(profile.birth_date),
    )


def validate_birth_date(birth_date: date, today: date) -> None:
    if birth_date > today:
        raise FutureBirthDate


class ProfileService:
    def __init__(self, repository: ProfileRepository, session: AsyncSession) -> None:
        self.repository = repository
        self.session = session

    async def get(self) -> ProfileRead:
        profile = await self.repository.get()
        if profile is None:
            raise ProfileNotFound
        return profile_response(profile, datetime.now(UTC).date())

    async def create(self, data: ProfileWrite) -> ProfileRead:
        today = datetime.now(UTC).date()
        validate_birth_date(data.birth_date, today)
        async with self.session.begin():
            profile = await self.repository.create(data.birth_date, data.interests)
            if profile is None:
                raise ProfileAlreadyExists
            result = profile_response(profile, today)
        return result

    async def update(self, data: ProfileWrite) -> ProfileRead:
        today = datetime.now(UTC).date()
        validate_birth_date(data.birth_date, today)
        async with self.session.begin():
            profile = await self.repository.update(data.birth_date, data.interests)
            if profile is None:
                raise ProfileNotFound
            result = profile_response(profile, today)
        return result
