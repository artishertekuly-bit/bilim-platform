"""Ойын қозғалтқыштары (geimifikatsiya §2, D42, D99, D100). Бәрінің интерфейсі бірдей: settings, start, act, timeout,
leave, deadline, results, public_view, private_view."""

from types import ModuleType

from ..tasks import TASK_FORMATS

from . import (auction, baige, battleship, bunker, checkers, conquest, debate, escape_room, fact_check, spyfall,
               tower_defense)

ENGINES: dict[str, ModuleType] = {
    conquest.GAME_TYPE: conquest,
    checkers.GAME_TYPE: checkers,
    battleship.GAME_TYPE: battleship,
    debate.GAME_TYPE: debate,
    baige.GAME_TYPE: baige,
    auction.GAME_TYPE: auction,
    fact_check.GAME_TYPE: fact_check,
    escape_room.GAME_TYPE: escape_room,
    tower_defense.GAME_TYPE: tower_defense,
    spyfall.GAME_TYPE: spyfall,
    bunker.GAME_TYPE: bunker,
}

# Ойын режимдері: multi — код/QR арқылы; bot — демо-ЖИ (D48); solo — жеке жаттығу (D55, D99).
MODES: dict[str, frozenset[str]] = {
    "conquest": frozenset({"multi"}),
    "checkers": frozenset({"multi", "bot"}),
    "battleship": frozenset({"multi", "bot"}),
    "debate": frozenset({"multi"}),
    "baige": frozenset({"multi", "solo"}),
    "auction": frozenset({"multi", "solo"}),
    "fact_check": frozenset({"multi", "solo"}),
    "escape_room": frozenset({"multi", "solo"}),
    "tower_defense": frozenset({"multi", "solo"}),
    "spyfall": frozenset({"multi"}),
    "bunker": frozenset({"multi"}),
}

# Бөлмені ашу үшін масштабта керек тесттің ең аз саны (ойын бір сұрақты қайталамауы үшін, D45).
# Карта ойындарында (D100) тест керек емес: олардың шегі — CARD_MIN (элемент саны).
MIN_BANK: dict[str, int] = {"conquest": 12, "checkers": 10, "battleship": 10, "baige": 10, "debate": 0,
                            "auction": 10, "fact_check": 10, "escape_room": 10, "tower_defense": 12,
                            "spyfall": 0, "bunker": 0}

# D100: колодасы карта болатын ойындар (term_card / role_card) және бөлме ашуға керек ең аз элемент.
CARD_GAMES: frozenset[str] = frozenset(g for g, e in ENGINES.items() if getattr(e, "CARD_DECK", False))
CARD_MIN: dict[str, int] = {"spyfall": spyfall.MIN_CANDIDATES, "bunker": 6}


def task_formats(game_type: str) -> tuple[str, ...]:
    """D104: ойын колодасына кіретін емтихан форматтары (аралас деңгей). Әдепкіде — барлық код форматы;
    «Сенемін — Сенбеймін» тек тұжырымға айналатындарын алады (тест пен «дұрыс/бұрыс»)."""
    return getattr(ENGINES[game_type], "TASK_FORMATS", TASK_FORMATS)


def deck_format(game_type: str) -> str:
    """«Кез келген тақырып» кэшінде ойынға сай пішін (D99): mcq ойындары — mcq, басқалары — өз пішіні + mcq."""
    return getattr(ENGINES[game_type], "DECK_FORMAT", "mcq")
