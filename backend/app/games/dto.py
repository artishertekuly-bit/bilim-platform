"""Ойын API-ының сұраныс модельдері. Жауаптар — сервис құратын сөздіктер (ойынға қарай пішіні әртүрлі)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

GameType = Literal["conquest", "checkers", "battleship", "debate", "baige", "auction", "fact_check", "escape_room",
                   "tower_defense", "spyfall", "bunker"]
Mode = Literal["multi", "bot", "solo"]
# D102: сұрақ көзі біреу — «Пәндер» (subject). "bank" — D98 клиентінің атауы, мағынасы сол (бір релиз бойы).
Source = Literal["subject", "bank"]


class SourceFields(BaseModel):
    """«Пәндер» (D102): пән таңдалады, тақырып міндетті емес — бос болса, бүкіл пән."""

    source: Source | None = None
    subject_id: str = Field(min_length=1, max_length=64)
    topic_query: str | None = Field(default=None, max_length=200)


class CreateRoomRequest(SourceFields):
    model_config = ConfigDict(extra="forbid")

    game_type: GameType
    mode: Mode = "multi"
    settings: dict[str, int] = Field(default_factory=dict)


class PreviewRequest(SourceFields):
    """Бөлме ашпай, банкте қанша сұрақ барын және генерация керек пе екенін көрсету."""

    model_config = ConfigDict(extra="forbid")

    game_type: GameType


class JoinRoomRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=6, max_length=6)


class AnswerPair(BaseModel):
    model_config = ConfigDict(extra="forbid")

    left_id: str = Field(min_length=1, max_length=8)
    right_id: str = Field(min_length=1, max_length=8)


class TaskAnswer(BaseModel):
    """D104: емтихан форматындағы жауап (код тексереді). Тек бір өріс толтырылады — тапсырманың форматына сай."""

    model_config = ConfigDict(extra="forbid")

    option_id: str | None = Field(default=None, max_length=8)             # тест
    pairs: list[AnswerPair] | None = Field(default=None, max_length=8)    # сәйкестендіру
    order: list[str] | None = Field(default=None, max_length=8)           # реттілік
    step_id: str | None = Field(default=None, max_length=8)               # қате қадам
    verdict: bool | None = None                                           # дұрыс/бұрыс
    ranking: list[str] | None = Field(default=None, max_length=6)         # басымдық
    placement: dict[str, str] | None = Field(default=None, max_length=8)  # формула
    value: float | None = Field(default=None, ge=-1e9, le=1e9)            # слайдер


class ActionRequest(BaseModel):
    """Ойын әрекеті. Тек ойынға керек өрістер беріледі; `moderation` сияқты серверлік өрістер қабылданбайды."""

    model_config = ConfigDict(extra="forbid")

    client_request_id: uuid.UUID
    type: Literal["pick", "card", "answer", "move", "place", "auto_place", "shoot", "submit", "decide",
                  "bet", "verdict", "next", "code", "upgrade", "launch", "guess", "call_vote", "vote"]
    option: str | None = Field(default=None, max_length=8)
    seat: int | None = Field(default=None, ge=0, le=63)            # «Шпион», «Бункер»: дауыс берілетін ойыншы
    amount: int | None = Field(default=None, ge=0, le=1_000_000)   # аукцион ставкасы (шегін қозғалтқыш тексереді)
    code: str | None = Field(default=None, max_length=12)          # эскейп румның шығыс коды
    cell: int | None = Field(default=None, ge=0, le=63)
    card: Literal["fifty", "double", "second", "shield"] | None = None
    path: list[int] | None = Field(default=None, max_length=20)
    ships: list[list[int]] | None = Field(default=None, max_length=5)
    choice: Literal["stop", "continue", "true", "false"] | None = None
    text: str | None = Field(default=None, max_length=2000)
    answer: TaskAnswer | None = None                               # D104: тесттен басқа тапсырманың жауабы

    def payload(self) -> dict:
        data = self.model_dump(exclude_none=True)
        data.pop("client_request_id", None)
        return data
