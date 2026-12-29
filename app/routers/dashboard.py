from calendar import Calendar, monthrange
from collections.abc import Callable, Coroutine
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as DatabaseTimeout
from starlette.exceptions import HTTPException

from app.clients.rss import FEEDS, article_link
from app.routers.entertainment import EntertainmentDependency
from app.routers.habit import HabitDependency
from app.routers.news import AdaptationDependency, NewsDependency
from app.routers.profile import ProfileDependency
from app.schemas.calendar import CalendarDate
from app.schemas.habit import HabitId
from app.schemas.news import NewsOffset
from app.services.entertainment import (
    TAROT_CREATION_DAYS,
    HoroscopeProfileMissing,
    TarotNotDrawn,
    affirmation,
    today_utc,
)
from app.services.habit import InvalidHabitDates
from app.services.profile import ProfileNotFound

MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)
MONTH_DATES = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
WEEKDAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
ZODIAC = dict(zip(
    ("aries", "taurus", "gemini", "cancer", "leo", "virgo",
     "libra", "scorpio", "sagittarius", "capricorn", "aquarius", "pisces"),
    ("Овен", "Телец", "Близнецы", "Рак", "Лев", "Дева",
     "Весы", "Скорпион", "Стрелец", "Козерог", "Водолей", "Рыбы"),
    strict=True,
))
SOURCE_STATUS = {
    "ok": "доступен", "empty": "нет публикаций",
    "unavailable": "недоступен", "not_checked": "ещё не проверен",
}
CATEGORIES = {"technology": "Технологии", "science": "Наука", "space": "Космос"}
SOURCE_BY_NAME = {feed.name: feed for feed in FEEDS}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
HEADERS = {
    "Cache-Control": "no-store", "Content-Security-Policy": CSP, "X-Aura-Fragment": "1",
}
templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
templates.env.globals.update(zodiac=ZODIAC, categories=CATEGORIES)


def format_date(day: date | datetime) -> str:
    return f"{day.day} {MONTH_DATES[day.month - 1]} {day.year}"


def render(request: Request, name: str, status_code: int = 200, **context: object) -> Response:
    return templates.TemplateResponse(
        request, name, {"format_date": format_date, **context}, status_code=status_code, headers=HEADERS
    )


class DashboardRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            status = 503
            message = "Данные временно недоступны. Попробуйте ещё раз."
            try:
                return await handler(request)
            except (RequestValidationError, InvalidHabitDates):
                status = 422
                message = "Проверьте выбранную дату или диапазон. В истории доступно до 366 дней."
            except HTTPException as error:
                if error.status_code != 503:
                    raise
            except (OperationalError, DatabaseTimeout, OSError):
                pass  # The fragment can be retried independently of the dashboard.
            if request.url.path == "/":
                today = today_utc()
                return render(
                    request, "dashboard.html", status, day=today, today=today,
                    weekday=WEEKDAYS[today.weekday()], affirmation=affirmation(today),
                )
            return render(
                request, "partials/error.html", status, message=message,
                retry=status == 503 and request.url.path != "/ui/history",
            )

        return handle


router = APIRouter(route_class=DashboardRoute, include_in_schema=False)
SelectedDate = Annotated[CalendarDate | None, Query(alias="date")]
NewsView = Literal["recommended", "all"]
NEWS_PAGE_SIZE = 3


@router.get("/")
async def dashboard(request: Request, day: SelectedDate = None) -> Response:
    today = today_utc()
    return render(
        request, "dashboard.html", day=day or today, today=today,
        weekday=WEEKDAYS[today.weekday()], affirmation=affirmation(today),
    )


@router.get("/ui/profile")
async def profile(request: Request, service: ProfileDependency) -> Response:
    try:
        data = await service.get()
    except ProfileNotFound:
        data = None
    return render(request, "partials/profile.html", profile=data, today=today_utc())


@router.get("/ui/calendar")
async def calendar_panel(
    request: Request, service: HabitDependency, day: SelectedDate = None,
    after_id: HabitId | None = None,
) -> Response:
    today = today_utc()
    day = day or today
    page = await service.list_for_day(day, after_id, 12)
    total, marks = await service.calendar_summary(day)
    first = day.replace(day=1)
    last = day.replace(day=monthrange(day.year, day.month)[1])
    previous = (first - timedelta(days=1)).replace(day=1) if first > date.min else None
    following = last + timedelta(days=1) if last < date.max else None
    weeks = [
        [(day.replace(day=number) if number else None) for number in week]
        for week in Calendar().monthdayscalendar(day.year, day.month)
    ]
    return render(
        request, "partials/calendar.html", weeks=weeks, day=day, today=today,
        month=f"{MONTHS[day.month - 1]} {day.year}",
        previous=previous, following=following, marks=marks, page=page,
        total=total, completed=marks.get(day, 0), after_id=after_id,
    )


@router.get("/ui/history")
async def history(
    request: Request, service: HabitDependency, start_date: CalendarDate,
    end_date: CalendarDate, after_id: HabitId | None = None,
) -> Response:
    page = await service.history(start_date, end_date, after_id, 15)
    return render(request, "partials/history.html", page=page)


def trusted_link(url: str, source: str) -> str | None:
    feed = SOURCE_BY_NAME.get(source)
    if feed is not None:
        try:
            return article_link(feed, url)[0]
        except ValueError:
            pass
    return None


@router.get("/ui/news")
async def news(
    request: Request, reader: NewsDependency, adaptation: AdaptationDependency,
    view: NewsView = "recommended", offset: NewsOffset = 0,
) -> Response:
    if view == "recommended":
        data = await adaptation.recommendations(offset, NEWS_PAGE_SIZE)
        status = await reader.list(0, 1)
        profile_exists = data.profile_exists
    else:
        data = status = await reader.list(offset, NEWS_PAGE_SIZE)
        profile_exists = True
    votes = await adaptation.article_votes([item.id for item in data.items])
    return render(
        request, "partials/news.html", items=data.items, view=view, offset=offset,
        next_offset=data.next_offset, status=status, profile_exists=profile_exists,
        sources=[(feed.name, SOURCE_STATUS[status.sources.get(feed.code, "not_checked")]) for feed in FEEDS],
        votes=votes, trusted_link=trusted_link,
    )


@router.get("/ui/horoscope")
async def horoscope(request: Request, service: EntertainmentDependency) -> Response:
    try:
        value = await service.horoscope(today_utc())
    except HoroscopeProfileMissing:
        value = None
    return render(request, "partials/horoscope.html", horoscope=value)


@router.get("/ui/tarot")
async def tarot(
    request: Request, service: EntertainmentDependency, day: SelectedDate = None,
) -> Response:
    today = today_utc()
    day = day or today
    try:
        card = await service.get_draw(day)
    except TarotNotDrawn:
        card = None
    return render(
        request, "partials/tarot.html", card=card, day=day,
        allow_draw=0 <= (today - day).days < TAROT_CREATION_DAYS,
    )
