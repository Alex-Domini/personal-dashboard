from datetime import date

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile import Profile

PROFILE_ID = 1


class ProfileRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self) -> Profile | None:
        return await self.session.get(Profile, PROFILE_ID)

    async def create(self, birth_date: date, interests: list[str]) -> Profile | None:
        statement = (
            insert(Profile)
            .values(id=PROFILE_ID, birth_date=birth_date, interests=interests)
            .on_conflict_do_nothing(index_elements=[Profile.id])
            .returning(Profile)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def update(self, birth_date: date, interests: list[str]) -> Profile | None:
        statement = (
            update(Profile)
            .where(Profile.id == PROFILE_ID)
            .values(birth_date=birth_date, interests=interests)
            .returning(Profile)
        )
        return (await self.session.scalars(statement)).one_or_none()
