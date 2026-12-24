from datetime import date
from typing import Literal

from pydantic import BaseModel


class Affirmation(BaseModel):
    date: date
    text: str


class EntertainmentNotice(BaseModel):
    entertainment: Literal[True] = True
    notice: str = "Только для развлечения."


class Horoscope(EntertainmentNotice):
    date: date
    sign: str
    text: str


class TarotReading(EntertainmentNotice):
    date: date
    card_id: int
    card: str
    text: str


class DiceRoll(BaseModel):
    value: Literal[1, 2, 3, 4, 5, 6]
