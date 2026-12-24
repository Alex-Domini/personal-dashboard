from datetime import UTC, date, datetime
from secrets import randbelow

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.entertainment import TarotRepository
from app.repositories.profile import ProfileRepository
from app.schemas.entertainment import Affirmation, DiceRoll, Horoscope, TarotReading
from app.services.profile import calculate_zodiac_sign

AFFIRMATIONS = (
    "Сегодня я могу сделать один небольшой шаг к важному.",
    "Я оставлю в расписании место для отдыха.",
    "Я замечу, что уже получается, и продолжу в своём темпе.",
    "Мне достаточно начать с задачи, которую я могу завершить.",
    "Я могу пересмотреть планы, если обстоятельства изменились.",
    "Я позволю себе попросить о помощи, когда она нужна.",
    "Я уделю внимание тому, на что могу повлиять сегодня.",
)

HOROSCOPE_FOCUS = {
    "aries": "Попробуйте направить энергию на одну задачу.",
    "taurus": "Заметьте, какая привычная деталь приносит вам спокойствие.",
    "gemini": "Поделитесь любопытной идеей с собеседником.",
    "cancer": "Выберите занятие, которое помогает восстановиться.",
    "leo": "Обратите внимание на вклад человека рядом.",
    "virgo": "Выберите, какую небольшую деталь стоит упорядочить.",
    "libra": "Найдите решение, которое учитывает обе стороны.",
    "scorpio": "Выберите вопрос, в котором хочется разобраться глубже.",
    "sagittarius": "Исследуйте тему, к которой давно хотелось вернуться.",
    "capricorn": "Разделите отложенную задачу на выполнимые шаги.",
    "aquarius": "Дайте необычной идее шанс в небольшом эксперименте.",
    "pisces": "Выделите время для занятия, в котором работает воображение.",
}

HOROSCOPE_THEMES = (
    "Вечером вспомните, что оказалось проще, чем ожидалось.",
    "Если планы изменятся, выберите действие, которое зависит от вас.",
    "Полезно оставить немного свободного времени между делами.",
    "В разговоре попробуйте сначала задать уточняющий вопрос.",
    "Отметьте одну полезную находку и сохраните её на будущее.",
    "Сравните несколько вариантов и выберите самый выполнимый.",
    "Пауза может помочь заметить, какая задача сейчас важнее.",
)

TAROT_CARDS = (
    ("Шут", "Представьте, какой первый шаг можно сделать с любопытством."),
    ("Маг", "Перечислите ресурсы, которыми уже располагаете."),
    ("Верховная Жрица", "Запишите вопрос, на который пока нет ответа."),
    ("Императрица", "Подумайте, о чём хочется позаботиться."),
    ("Император", "Выберите правило, которое упрощает ваше дело."),
    ("Иерофант", "Вспомните совет, который можно проверить на практике."),
    ("Влюблённые", "Сравните варианты и обратите внимание на свои ценности."),
    ("Колесница", "Выберите направление и обозначьте ближайшую остановку."),
    ("Сила", "Подумайте, где пригодится терпение."),
    ("Отшельник", "Найдите время спокойно обдумать один вопрос."),
    ("Колесо Фортуны", "Представьте, как приспособиться к переменам."),
    ("Справедливость", "Сформулируйте критерий, по которому можно принять решение."),
    ("Повешенный", "Посмотрите на привычную ситуацию глазами другого человека."),
    ("Смерть", "Подумайте, какое завершение освободит место для нового."),
    ("Умеренность", "Найдите темп, который сможете поддерживать."),
    ("Дьявол", "Задайтесь вопросом, даёт ли привычка желаемый результат."),
    ("Башня", "Проверьте одно предположение, на котором держится ваш план."),
    ("Звезда", "Вспомните, что поддерживает интерес к выбранному делу."),
    ("Луна", "Разделите известные факты и собственные догадки."),
    ("Солнце", "Заметьте простой повод порадоваться."),
    ("Суд", "Подведите итог одному делу и решите, что взять дальше."),
    ("Мир", "Отметьте завершённый этап и то, чему он вас научил."),
)
TAROT_CREATION_DAYS = 90


class TarotNotDrawn(Exception):
    pass


class TarotDateOutsideWindow(Exception):
    pass


class HoroscopeProfileMissing(Exception):
    pass


def today_utc() -> date:
    return datetime.now(UTC).date()


def affirmation(day: date) -> Affirmation:
    return Affirmation(date=day, text=AFFIRMATIONS[day.toordinal() % len(AFFIRMATIONS)])


def horoscope(day: date, birth_date: date) -> Horoscope:
    sign = calculate_zodiac_sign(birth_date)
    theme = HOROSCOPE_THEMES[day.toordinal() % len(HOROSCOPE_THEMES)]
    return Horoscope(date=day, sign=sign, text=f"{HOROSCOPE_FOCUS[sign]} {theme}")


def roll_dice() -> DiceRoll:
    return DiceRoll(value=randbelow(6) + 1)


def tarot_reading(day: date, card_id: int) -> TarotReading:
    name, text = TAROT_CARDS[card_id - 1]
    return TarotReading(date=day, card_id=card_id, card=name, text=text)


class EntertainmentService:
    def __init__(
        self, tarot: TarotRepository, profiles: ProfileRepository, session: AsyncSession
    ) -> None:
        self.tarot = tarot
        self.profiles = profiles
        self.session = session

    async def horoscope(self, day: date) -> Horoscope:
        profile = await self.profiles.get()
        if profile is None:
            raise HoroscopeProfileMissing
        return horoscope(day, profile.birth_date)

    async def draw(self, day: date, today: date) -> TarotReading:
        if not 0 <= (today - day).days < TAROT_CREATION_DAYS:
            existing = await self.tarot.get(day)
            if existing is None:
                raise TarotDateOutsideWindow
            return tarot_reading(day, existing)
        async with self.session.begin():
            card_id = await self.tarot.draw(day, randbelow(len(TAROT_CARDS)) + 1)
            return tarot_reading(day, card_id)

    async def get_draw(self, day: date) -> TarotReading:
        card_id = await self.tarot.get(day)
        if card_id is None:
            raise TarotNotDrawn
        return tarot_reading(day, card_id)
