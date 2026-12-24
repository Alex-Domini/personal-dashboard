from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entertainment import TarotDraw


class TarotRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, day: date) -> int | None:
        return await self.session.scalar(
            select(TarotDraw.card_id).where(TarotDraw.drawn_for == day)
        )

    async def draw(self, day: date, candidate: int) -> int:
        statement = (
            insert(TarotDraw)
            .values(drawn_for=day, card_id=candidate)
            .on_conflict_do_nothing(index_elements=[TarotDraw.drawn_for])
            .returning(TarotDraw.card_id)
        )
        saved = await self.session.scalar(statement)
        if saved is not None:
            return saved
        # A conflicting insert has committed. Read its result in a new statement.
        return (await self.session.scalars(
            select(TarotDraw.card_id).where(TarotDraw.drawn_for == day)
        )).one()
