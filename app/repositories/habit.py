from collections.abc import Sequence
from datetime import date

from sqlalchemy import Select, delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.habit import Habit, HabitCompletion


def habit_page(after_id: int | None, limit: int) -> Select[tuple[Habit]]:
    statement = select(Habit).order_by(Habit.id).limit(limit + 1)
    if after_id is not None:
        statement = statement.where(Habit.id > after_id)
    return statement


class HabitRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, habit_id: int) -> Habit | None:
        return await self.session.get(Habit, habit_id)

    async def create(self, name: str, description: str | None) -> Habit:
        habit = Habit(name=name, description=description)
        self.session.add(habit)
        await self.session.flush()
        return habit

    async def update(self, habit_id: int, name: str, description: str | None) -> Habit | None:
        statement = (
            update(Habit)
            .where(Habit.id == habit_id)
            .values(name=name, description=description)
            .returning(Habit)
        )
        return (await self.session.scalars(statement)).one_or_none()

    async def delete(self, habit_id: int) -> bool:
        statement = delete(Habit).where(Habit.id == habit_id).returning(Habit.id)
        return await self.session.scalar(statement) is not None

    async def lock_for_completion(self, habit_id: int) -> bool:
        # FOR KEY SHARE is compatible with other marks and blocks deletion of the parent.
        statement = (
            select(Habit.id).where(Habit.id == habit_id).with_for_update(read=True, key_share=True)
        )
        return await self.session.scalar(statement) is not None

    async def mark(self, habit_id: int, day: date) -> None:
        statement = (
            insert(HabitCompletion)
            .values(habit_id=habit_id, completed_on=day)
            .on_conflict_do_nothing(
                index_elements=[HabitCompletion.habit_id, HabitCompletion.completed_on]
            )
        )
        await self.session.execute(statement)

    async def unmark(self, habit_id: int, day: date) -> None:
        await self.session.execute(
            delete(HabitCompletion).where(
                HabitCompletion.habit_id == habit_id, HabitCompletion.completed_on == day
            )
        )

    async def list_for_day(
        self, day: date, after_id: int | None, limit: int
    ) -> Sequence[tuple[Habit, bool]]:
        completed = exists().where(
            HabitCompletion.habit_id == Habit.id, HabitCompletion.completed_on == day
        )
        statement = habit_page(after_id, limit).add_columns(completed)
        return (await self.session.execute(statement)).tuples().all()

    async def calendar_summary(self, start: date, end: date) -> tuple[int, dict[date, int]]:
        day = HabitCompletion.completed_on
        counts = (
            select(day, func.count()).where(day.between(start, end)).group_by(day)
        )
        total = await self.session.scalar(select(func.count()).select_from(Habit))
        result = await self.session.execute(counts)
        return total or 0, dict(result.tuples().all())

    async def history(
        self, start_date: date, end_date: date, after_id: int | None, limit: int
    ) -> Sequence[tuple[Habit, list[date] | None]]:
        completed_on = HabitCompletion.completed_on
        completed_dates = (
            select(func.array_agg(aggregate_order_by(completed_on, completed_on)))
            .where(HabitCompletion.habit_id == Habit.id, completed_on.between(start_date, end_date))
            .correlate(Habit)
            .scalar_subquery()
        )
        statement = habit_page(after_id, limit).add_columns(completed_dates)
        return (await self.session.execute(statement)).tuples().all()
