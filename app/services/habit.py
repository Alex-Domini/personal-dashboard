from datetime import UTC, date, datetime
from calendar import monthrange

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.habit import HabitRepository
from app.schemas.habit import (
    HabitDayPage,
    HabitHistoryItem,
    HabitHistoryPage,
    HabitRead,
    HabitStatus,
    HabitWrite,
)

MAX_HISTORY_DAYS = 366


class HabitNotFound(Exception):
    pass


class InvalidHabitDates(Exception):
    pass


def validate_history_range(start_date: date, end_date: date) -> None:
    if end_date < start_date:
        raise InvalidHabitDates("End date must be on or after start date")
    if (end_date - start_date).days >= MAX_HISTORY_DAYS:
        raise InvalidHabitDates("History range cannot exceed 366 days")


def validate_completion_date(day: date, today: date) -> None:
    if day > today:
        raise InvalidHabitDates("Completion date cannot be in the future")


class HabitService:
    def __init__(self, repository: HabitRepository, session: AsyncSession) -> None:
        self.repository = repository
        self.session = session

    async def get(self, habit_id: int) -> HabitRead:
        habit = await self.repository.get(habit_id)
        if habit is None:
            raise HabitNotFound
        return HabitRead.model_validate(habit)

    async def create(self, data: HabitWrite) -> HabitRead:
        async with self.session.begin():
            habit = await self.repository.create(data.name, data.description)
            return HabitRead.model_validate(habit)

    async def update(self, habit_id: int, data: HabitWrite) -> HabitRead:
        async with self.session.begin():
            habit = await self.repository.update(habit_id, data.name, data.description)
            if habit is None:
                raise HabitNotFound
            return HabitRead.model_validate(habit)

    async def delete(self, habit_id: int) -> None:
        async with self.session.begin():
            if not await self.repository.delete(habit_id):
                raise HabitNotFound

    async def mark(self, habit_id: int, day: date) -> None:
        validate_completion_date(day, datetime.now(UTC).date())
        async with self.session.begin():
            if not await self.repository.lock_for_completion(habit_id):
                raise HabitNotFound
            await self.repository.mark(habit_id, day)

    async def unmark(self, habit_id: int, day: date) -> None:
        async with self.session.begin():
            if not await self.repository.lock_for_completion(habit_id):
                raise HabitNotFound
            await self.repository.unmark(habit_id, day)

    async def list_for_day(self, day: date, after_id: int | None, limit: int) -> HabitDayPage:
        rows = await self.repository.list_for_day(day, after_id, limit)
        items = [
            HabitStatus(
                id=habit.id, name=habit.name, description=habit.description, completed=completed
            )
            for habit, completed in rows[:limit]
        ]
        return HabitDayPage(
            date=day, items=items, next_after_id=items[-1].id if len(rows) > limit else None
        )

    async def calendar_summary(self, day: date) -> tuple[int, dict[date, int]]:
        return await self.repository.calendar_summary(
            day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])
        )

    async def history(
        self, start_date: date, end_date: date, after_id: int | None, limit: int
    ) -> HabitHistoryPage:
        validate_history_range(start_date, end_date)
        rows = await self.repository.history(start_date, end_date, after_id, limit)
        items = [
            HabitHistoryItem(
                id=habit.id, name=habit.name, description=habit.description,
                completed_dates=completed_dates or [],
            )
            for habit, completed_dates in rows[:limit]
        ]
        return HabitHistoryPage(
            start_date=start_date, end_date=end_date, items=items,
            next_after_id=items[-1].id if len(rows) > limit else None,
        )
