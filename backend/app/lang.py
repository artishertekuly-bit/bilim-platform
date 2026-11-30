"""Платформаның тілі (D103): kk (әдепкі), ru, en.

Тіл фронтендтен `X-Lang` тақырыбымен келеді. `Accept-Language` әдейі ескерілмейді: браузер оны әрқашан жібереді
(мысалы, «ru-RU,ru;q=0.9»), ал әдепкі тіл — kk. Оны есепке алсақ, тіл таңдамаған оқушының қазақ ағыны үнсіз
өзгеріп кетер еді. Тіл жоқ не белгісіз болса — kk, яғни қазақ ағыны бұрынғыдай қалады.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Header

Lang = Literal["kk", "ru", "en"]
LANGS: tuple[str, ...] = ("kk", "ru", "en")
DEFAULT_LANG: Lang = "kk"
HEADER = "X-Lang"

LANG_NAMES: dict[str, str] = {"kk": "қазақ тілі", "ru": "орыс тілі", "en": "ағылшын тілі"}
# LLM-ге жауап тілін айту үшін (ағылшынша: модельдер бұл атауларды бір мағыналы түсінеді).
LANG_ENGLISH: dict[str, str] = {"kk": "Kazakh", "ru": "Russian", "en": "English"}


def normalize_lang(value: Any) -> Lang:
    """«ru», «RU», «ru-RU», « en_US » → ru / en. Бос, белгісіз не қате мән — kk."""
    if not isinstance(value, str):
        return DEFAULT_LANG
    code = value.strip().lower().replace("_", "-").split("-", 1)[0][:2]
    return code if code in LANGS else DEFAULT_LANG  # type: ignore[return-value]


def request_lang(x_lang: str | None = Header(default=None, alias=HEADER)) -> Lang:
    """FastAPI dependency: сұраныстың тілі (`X-Lang`), жоқ болса — kk."""
    return normalize_lang(x_lang)


def lang_of(request: Any) -> Lang:
    """Exception handler сияқты dependency жоқ жерде: `Request`-тің тақырыбынан."""
    headers = getattr(request, "headers", None)
    return normalize_lang(headers.get(HEADER) if headers is not None else None)
