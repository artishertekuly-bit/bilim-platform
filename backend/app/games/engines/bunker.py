"""«Бункер» (Games 3-кезең, D100): аман қалу үшін дәлелдеу, 3–10 ойыншы.

Колода — role_card: апат сценарийі және әр ойыншыға бір элемент (атауы, күшті жағы, әлсіз жағы). Пән банкінде
($0) — «Тарихи мұрағат апаты»: банктің тақырыпшалары мен дәуірлерінен; «Кез келген тақырыпта» — кэштен не бір
генерациядан. Раунд: дәлел (60 с, әр тірі ойыншы 1–2 сөйлеммен өз элементін қорғайды; сыныпта дауыстап та оқылады) →
дауыс (30 с, ең әлсіз дәлел шығады; өзіңе дауыс жоқ). Тең болса — бұрын аз дауыс алған қалады; бұл да тең болса,
ешкім шықпайды. Раунд шегі тұйықталуды болдырмайды. `survivors_target` ойыншы қалғанда — қалғандар жеңеді.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

from .base import (
    Ctx,
    GameRuleError,
    Outcome,
    PlayerInfo,
    active_ids,
    clone,
    find_player,
    later,
    parse_time,
    player_list,
    standings,
    strip_secrets,
)

GAME_TYPE = "bunker"
DECK_FORMAT = "role_card"
CARD_DECK = True
MIN_PLAYERS, MAX_PLAYERS = 3, 10
PITCH_S = 60
VOTE_S = 30
TEXT_CHARS = 300
EXTRA_ROUNDS = 3
SURVIVOR_BONUS = 3
HIDDEN_TEXT = None


def survivors_target(players: int) -> int:
    return max(2, min(3, math.ceil(players / 2)))


def settings(raw: dict[str, Any]) -> dict[str, Any]:
    return {}


def valid_deck(card: Any, players: int) -> bool:
    if not isinstance(card, dict):
        return False
    roles = [r for r in card.get("roles") or [] if isinstance(r, dict) and str(r.get("title") or "").strip()]
    return len({str(r["title"]).strip().casefold() for r in roles}) >= players


def _clean_role(role: dict[str, Any]) -> dict[str, str]:
    return {k: " ".join(str(role.get(k) or "").split())[:240] for k in ("title", "strength", "flaw")}


async def start(players: Sequence[PlayerInfo], topics: Sequence[str], labels: Sequence[str],
                options: dict[str, Any], ctx: Ctx) -> Outcome:
    if len(players) < MIN_PLAYERS:
        raise GameRuleError("NOT_ENOUGH_PLAYERS", f"«Бункер» ойынына кемінде {MIN_PLAYERS} ойыншы керек.")
    decks = [c for c in ctx.cards if valid_deck(c, len(players))]
    if not decks:
        raise GameRuleError("CARDS_SHORT", "Бұл таңдауда әр ойыншыға жететін элемент жоқ: тақырыпты кеңейтіңіз.",
                            status=409)
    deck = ctx.rng.choice(decks)
    roles: list[dict[str, str]] = []
    for role in deck["roles"]:
        clean = _clean_role(role)
        if clean["title"] and clean["title"].casefold() not in {r["title"].casefold() for r in roles}:
            roles.append(clean)
    ctx.rng.shuffle(roles)
    target = survivors_target(len(players))
    ids = [p.user_id for p in players]
    state: dict[str, Any] = {
        "game": GAME_TYPE,
        "topics": list(topics),
        "labels": list(labels),
        "players": player_list(players),
        "phase": "pitch",
        "round": 1,
        "deadline": later(ctx.now, PITCH_S),
        "scenario": {"title": " ".join(str(deck.get("title") or "").split())[:120],
                     "text": " ".join(str(deck.get("text") or "").split())[:600]},
        "target": target,
        "max_rounds": len(players) - target + EXTRA_ROUNDS,
        "roles": {uid: roles[i] for i, uid in enumerate(ids)},
        "alive": list(ids),
        "eliminated": [],
        "pitches": {},
        "last_pitch": {},
        "votes": {},
        "received": {uid: 0 for uid in ids},
        "rounds_alive": {uid: 0 for uid in ids},
        "last_round": None,
    }
    return Outcome(state)


def _alive(state: dict[str, Any]) -> list[str]:
    active = set(active_ids(state))
    return [uid for uid in state["alive"] if uid in active]


def _seat(state: dict[str, Any], user_id: str | None) -> int | None:
    return next((p["seat"] for p in state["players"] if p["id"] == user_id), None)


def _finish(state: dict[str, Any]) -> Outcome:
    state["phase"] = "finished"
    state["deadline"] = None
    state["alive"] = _alive(state)
    return Outcome(state, finished=True)


def _to_vote(state: dict[str, Any], ctx: Ctx) -> Outcome:
    state["phase"] = "vote"
    state["deadline"] = later(ctx.now, VOTE_S)
    state["votes"] = {}
    for uid in _alive(state):
        state["pitches"].setdefault(uid, {"text": None, "hidden": False, "missing": True})
    return Outcome(state)


def _resolve(state: dict[str, Any], ctx: Ctx) -> Outcome:
    alive = _alive(state)
    counts = Counter(t for v, t in state["votes"].items() if v in alive and t in alive and t != v)
    out: str | None = None
    if counts:
        top = max(counts.values())
        tied = sorted(t for t, c in counts.items() if c == top)
        if len(tied) == 1:
            out = tied[0]
        else:
            # Тең: бұрынғы раундтарда көбірек дауыс алған шығады (аз алған қалады); бұл да тең — ешкім шықпайды.
            most = max(state["received"].get(t, 0) for t in tied)
            worst = [t for t in tied if state["received"].get(t, 0) == most]
            out = worst[0] if len(worst) == 1 else None
    for target, count in counts.items():
        state["received"][target] = state["received"].get(target, 0) + count
    for uid in alive:
        if uid != out:
            state["rounds_alive"][uid] += 1
    state["last_round"] = {"round": state["round"], "eliminated_seat": _seat(state, out), "tie": out is None,
                           "tally": {str(_seat(state, t)): c for t, c in sorted(counts.items())}}
    if out is not None:
        state["alive"].remove(out)
        state["eliminated"].append({"round": state["round"], "uid": out, "left": False})
    state["round"] += 1
    if len(_alive(state)) <= state["target"] or state["round"] > state["max_rounds"]:
        return _finish(state)
    state["phase"] = "pitch"
    state["deadline"] = later(ctx.now, PITCH_S)
    state["pitches"] = {}
    state["votes"] = {}
    return Outcome(state)


def _advance_if_ready(state: dict[str, Any], ctx: Ctx) -> Outcome:
    alive = _alive(state)
    if len(alive) <= state["target"]:
        return _finish(state)
    if state["phase"] == "pitch" and all(uid in state["pitches"] for uid in alive):
        return _to_vote(state, ctx)
    if state["phase"] == "vote" and all(uid in state["votes"] for uid in alive):
        return _resolve(state, ctx)
    return Outcome(state)


async def act(state: dict[str, Any], user_id: str, action: dict[str, Any], ctx: Ctx) -> Outcome:
    state = clone(state)
    find_player(state, user_id)
    if user_id not in active_ids(state):
        raise GameRuleError("NOT_PLAYING", "Сіз бұл ойыннан шықтыңыз.")
    if state["phase"] == "finished":
        raise GameRuleError("WRONG_PHASE", "Ойын аяқталды.")
    if user_id not in state["alive"]:
        raise GameRuleError("SPECTATOR", "Сіз бункерден шықтыңыз: енді тек бақылайсыз.")
    kind = action.get("type")
    if kind == "submit":
        if state["phase"] != "pitch":
            raise GameRuleError("WRONG_PHASE", "Дәлел тек дәлел кезеңінде жазылады.")
        if user_id in state["pitches"]:
            raise GameRuleError("ALREADY_SUBMITTED", "Бұл раундта дәлеліңіз қабылданды.")
        text = " ".join(str(action.get("text") or "").split())[:TEXT_CHARS]
        if len(text) < 5:
            raise GameRuleError("EMPTY_TEXT", "Дәлеліңізді 1–2 сөйлеммен жазыңыз.", status=422)
        hidden = action.get("moderation") not in (None, "SAFE")
        pitch = {"text": HIDDEN_TEXT if hidden else text, "hidden": hidden, "missing": False}
        state["pitches"][user_id] = pitch
        state["last_pitch"][user_id] = pitch
        return _advance_if_ready(state, ctx)
    if kind == "vote":
        if state["phase"] != "vote":
            raise GameRuleError("WRONG_PHASE", "Қазір дауыс беру жүріп жатқан жоқ.")
        seat = action.get("seat")
        if not isinstance(seat, int) or isinstance(seat, bool):
            raise GameRuleError("INVALID_SEAT", "Ойыншыны таңдаңыз.", status=422)
        target = next((p["id"] for p in state["players"] if p["seat"] == seat), None)
        if target == user_id:
            raise GameRuleError("SELF_VOTE", "Өзіңізге дауыс бере алмайсыз.", status=422)
        if target is None or target not in _alive(state):
            raise GameRuleError("INVALID_SEAT", "Бұл ойыншы бункерде жоқ.", status=422)
        state["votes"][user_id] = target
        return _advance_if_ready(state, ctx)
    raise GameRuleError("WRONG_PHASE", "Бұл әрекет қазір қолжетімсіз.")


async def timeout(state: dict[str, Any], ctx: Ctx) -> Outcome:
    state = clone(state)
    if state["phase"] == "pitch":
        return _to_vote(state, ctx)
    if state["phase"] == "vote":
        return _resolve(state, ctx)
    return Outcome(state)


async def leave(state: dict[str, Any], user_id: str, ctx: Ctx) -> Outcome:
    state = clone(state)
    find_player(state, user_id)["left"] = True
    if state["phase"] == "finished":
        return Outcome(state)
    if user_id in state["alive"]:
        state["alive"].remove(user_id)
        state["eliminated"].append({"round": state["round"], "uid": user_id, "left": True})
    state["votes"] = {v: t for v, t in state["votes"].items() if t != user_id and v != user_id}
    return _advance_if_ready(state, ctx)


def deadline(state: dict[str, Any]):
    return parse_time(state["deadline"]) if state["phase"] != "finished" else None


def results(state: dict[str, Any]) -> list[dict[str, Any]]:
    alive = set(state["alive"]) if state["phase"] == "finished" else set(_alive(state))
    rows = [{"user_id": p["id"], "name": p["name"], "survived": p["id"] in alive,
             "score": state["rounds_alive"][p["id"]] + (SURVIVOR_BONUS if p["id"] in alive else 0)}
            for p in state["players"]]
    return standings(rows, ("survived", "score"))


def _pitch_row(state: dict[str, Any], uid: str, pitch: dict[str, Any] | None) -> dict[str, Any]:
    role = state["roles"][uid]
    pitch = pitch or {"text": None, "hidden": False, "missing": True}
    return {"seat": _seat(state, uid), "title": role["title"], "strength": role["strength"], "flaw": role["flaw"],
            "text": pitch["text"], "hidden": pitch["hidden"], "missing": pitch.get("missing", False)}


def public_view(state: dict[str, Any]) -> dict[str, Any]:
    """Ортақ көрініс (тек орындар): элемент атаулары ашық; күшті/әлсіз жағы мен дәлелдер — дауыс кезеңінде."""
    phase = state["phase"]
    alive = set(_alive(state)) if phase != "finished" else set(state["alive"])
    view: dict[str, Any] = {
        "game": GAME_TYPE,
        "labels": state["labels"],
        "phase": phase,
        "deadline": state["deadline"],
        "round": state["round"],
        "max_rounds": state["max_rounds"],
        "target": state["target"],
        "scenario": dict(state["scenario"]),
        "players": [{"seat": p["seat"], "name": p["name"], "left": p["left"], "alive": p["id"] in alive,
                     "title": state["roles"][p["id"]]["title"],
                     "submitted": phase == "pitch" and p["id"] in state["pitches"],
                     "voted": phase == "vote" and p["id"] in state["votes"]} for p in state["players"]],
        "eliminated": [{"round": e["round"], "seat": _seat(state, e["uid"]), "left": e["left"]}
                       for e in state["eliminated"]],
        "last_round": state["last_round"],
    }
    if phase == "vote":
        view["pitches"] = [_pitch_row(state, uid, state["pitches"].get(uid)) for uid in state["alive"] if uid in alive]
    if phase == "finished":
        view["survivors"] = [_pitch_row(state, uid, state["last_pitch"].get(uid)) for uid in state["alive"]]
        seats = {p["id"]: p["seat"] for p in state["players"]}
        view["results"] = [{k: v for k, v in r.items() if k != "user_id"} | {"seat": seats[r["user_id"]]}
                           for r in results(state)]
    return strip_secrets(view)


def private_view(state: dict[str, Any], user_id: str) -> dict[str, Any]:
    role = state["roles"].get(user_id)
    if role is None:
        return {}
    alive = user_id in state["alive"] and user_id in active_ids(state)
    pitch = state["pitches"].get(user_id) if state["phase"] in ("pitch", "vote") else None
    return strip_secrets({
        "role": dict(role),
        "alive": alive,
        "submitted": pitch is not None and not pitch.get("missing"),
        "my_pitch": pitch["text"] if pitch else None,
        "my_vote": _seat(state, state["votes"].get(user_id)) if state["phase"] == "vote" else None,
        "can_pitch": alive and state["phase"] == "pitch" and user_id not in state["pitches"],
        "can_vote": alive and state["phase"] == "vote",
    })
