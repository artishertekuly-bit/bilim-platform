"""«Шпион» (Games 3-кезең, D100): әлеуметтік дедукция, 3–12 ойыншы.

Колода — term_card: құпия термин, санат және 6–12 үміткер термин (пән банкінде — тақырыпшалар мен дәуірлерден $0,
«Кез келген тақырыпта» — кэштен не бір генерациядан). Бір ойыншы кездейсоқ шпион болады: ол тек санат пен үміткерлерді
көреді, қалғандары терминнің өзін де көреді. Ортақ көріністе термин де, шпионның id-і де ЕШҚАШАН жоқ: рөл мен
термин тек жеке көріністе.

Фазалар: талқылау (discussion, 3–6 мин, қысқа сұрақ-жауап лентасы; сыныпта дауыспен де ойналады) → дауыс (voting) →
шпион ұсталса, соңғы мүмкіндік (last_guess, 20 с) → finished. Шпион «Сөзді табу» арқылы кез келген уақытта
болжай алады: дұрыс болса — шпион жеңеді, қате болса — азаматтар.
"""

from __future__ import annotations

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

GAME_TYPE = "spyfall"
DECK_FORMAT = "term_card"
CARD_DECK = True
MIN_PLAYERS, MAX_PLAYERS = 3, 12
DEFAULT_MINUTES, MIN_MINUTES, MAX_MINUTES = 4, 3, 6
VOTE_S = 45
LAST_GUESS_S = 20
FEED_PER_PLAYER = 3
FEED_MAX = 40
TEXT_CHARS = 160
MIN_CANDIDATES, MAX_CANDIDATES = 6, 12
SPY_GUESS_POINTS, SPY_HIDDEN_POINTS = 4, 3
CITIZEN_POINTS, CITIZEN_VOTE_BONUS = 2, 1


def settings(raw: dict[str, Any]) -> dict[str, Any]:
    minutes = int(raw.get("minutes") or DEFAULT_MINUTES)
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        raise GameRuleError("INVALID_SETTINGS", "Талқылау уақыты 3–6 минут.", status=422)
    return {"minutes": minutes}


def valid_card(card: Any) -> bool:
    if not isinstance(card, dict):
        return False
    term = str(card.get("term") or "").strip()
    candidates = [str(c).strip() for c in card.get("candidates") or [] if str(c).strip()]
    return bool(term) and len({c.casefold() for c in candidates} | {term.casefold()}) >= MIN_CANDIDATES


def _candidates(card: dict[str, Any], ctx: Ctx) -> tuple[list[dict[str, str]], str]:
    term = str(card["term"]).strip()
    terms: list[str] = []
    for text in [str(c).strip() for c in card["candidates"]]:
        if text and text.casefold() not in {t.casefold() for t in terms} and text.casefold() != term.casefold():
            terms.append(text)
    ctx.rng.shuffle(terms)
    terms = terms[: MAX_CANDIDATES - 1] + [term]
    ctx.rng.shuffle(terms)
    options = [{"id": f"c{i + 1}", "text": text} for i, text in enumerate(terms)]
    return options, next(o["id"] for o in options if o["text"] == term)


async def start(players: Sequence[PlayerInfo], topics: Sequence[str], labels: Sequence[str],
                options: dict[str, Any], ctx: Ctx) -> Outcome:
    if len(players) < MIN_PLAYERS:
        raise GameRuleError("NOT_ENOUGH_PLAYERS", f"«Шпион» ойынына кемінде {MIN_PLAYERS} ойыншы керек.")
    cards = [c for c in ctx.cards if valid_card(c)]
    if not cards:
        raise GameRuleError("CARDS_EMPTY", "Бұл таңдауда «Шпион» карталары жоқ.", status=409)
    card = ctx.rng.choice(cards)
    candidates, term_id = _candidates(card, ctx)
    spy = ctx.rng.choice(list(players)).user_id
    state: dict[str, Any] = {
        "game": GAME_TYPE,
        "topics": list(topics),
        "labels": list(labels),
        "minutes": options["minutes"],
        "players": player_list(players),
        "phase": "discussion",
        "deadline": later(ctx.now, options["minutes"] * 60),
        "category": str(card.get("category") or (labels[0] if labels else "")).strip(),
        "candidates": candidates,
        "secret": {"term_id": term_id, "spy": spy},
        "feed": [],
        "votes": {},
        "called_by": None,
        "accused": None,
        "guess": None,
        "outcome": None,
        "scores": {},
    }
    return Outcome(state)


def _seat(state: dict[str, Any], user_id: str | None) -> int | None:
    return next((p["seat"] for p in state["players"] if p["id"] == user_id), None)


def _by_seat(state: dict[str, Any], seat: Any) -> str:
    if not isinstance(seat, int) or isinstance(seat, bool):
        raise GameRuleError("INVALID_SEAT", "Ойыншыны таңдаңыз.", status=422)
    uid = next((p["id"] for p in state["players"] if p["seat"] == seat), None)
    if uid is None or uid not in active_ids(state):
        raise GameRuleError("INVALID_SEAT", "Мұндай ойыншы ойында жоқ.", status=422)
    return uid


def _finish(state: dict[str, Any], winner: str, how: str) -> Outcome:
    spy = state["secret"]["spy"]
    state["phase"] = "finished"
    state["deadline"] = None
    state["outcome"] = {"winner": winner, "how": how}
    scores = {p["id"]: 0 for p in state["players"]}
    if winner == "spy":
        scores[spy] = SPY_GUESS_POINTS if how == "guess_right" else SPY_HIDDEN_POINTS
    else:
        for uid in scores:
            if uid != spy:
                scores[uid] = CITIZEN_POINTS + (CITIZEN_VOTE_BONUS if state["votes"].get(uid) == spy else 0)
    state["scores"] = scores
    return Outcome(state, finished=True)


def _to_voting(state: dict[str, Any], ctx: Ctx, by: str | None) -> None:
    state["phase"] = "voting"
    state["deadline"] = later(ctx.now, VOTE_S)
    state["called_by"] = _seat(state, by)
    state["votes"] = {}


def _resolve(state: dict[str, Any], ctx: Ctx) -> Outcome:
    """Көпшілік (жартысынан көбі) бір ойыншыны таңдаса — ол айыпталады. Шпион болса — соңғы мүмкіндік."""
    active = active_ids(state)
    counts = Counter(t for v, t in state["votes"].items() if v in active and t in active)
    accused = None
    if counts:
        top = max(counts.values())
        leaders = [t for t, c in counts.items() if c == top]
        if len(leaders) == 1 and top >= len(active) // 2 + 1:
            accused = leaders[0]
    state["accused"] = accused
    if accused is not None and accused == state["secret"]["spy"]:
        state["phase"] = "last_guess"
        state["deadline"] = later(ctx.now, LAST_GUESS_S)
        return Outcome(state)
    return _finish(state, "spy", "undetected")


async def act(state: dict[str, Any], user_id: str, action: dict[str, Any], ctx: Ctx) -> Outcome:
    state = clone(state)
    find_player(state, user_id)
    if user_id not in active_ids(state):
        raise GameRuleError("NOT_PLAYING", "Сіз бұл ойыннан шықтыңыз.")
    phase = state["phase"]
    if phase == "finished":
        raise GameRuleError("WRONG_PHASE", "Ойын аяқталды.")
    kind = action.get("type")
    spy = state["secret"]["spy"]
    if kind == "guess":
        if user_id != spy:
            raise GameRuleError("NOT_SPY", "Сөзді тек шпион болжайды.", status=403)
        if phase not in ("discussion", "last_guess"):
            raise GameRuleError("WRONG_PHASE", "Қазір болжауға болмайды.")
        option = action.get("option")
        if option not in {c["id"] for c in state["candidates"]}:
            raise GameRuleError("INVALID_OPTION", "Мұндай термин тізімде жоқ.", status=422)
        state["guess"] = option
        right = option == state["secret"]["term_id"]
        if phase == "last_guess":
            return _finish(state, "spy" if right else "citizens", "guess_right" if right else "caught")
        return _finish(state, "spy" if right else "citizens", "guess_right" if right else "guess_wrong")
    if kind == "submit":
        if phase != "discussion":
            raise GameRuleError("WRONG_PHASE", "Сұрақ-жауап тек талқылау кезінде.")
        text = " ".join(str(action.get("text") or "").split())[:TEXT_CHARS]
        if len(text) < 2:
            raise GameRuleError("EMPTY_TEXT", "Хабарды жазыңыз.", status=422)
        seat = _seat(state, user_id)
        if sum(1 for m in state["feed"] if m["seat"] == seat) >= FEED_PER_PLAYER or len(state["feed"]) >= FEED_MAX:
            raise GameRuleError("FEED_LIMIT", f"Әр ойыншы ең көбі {FEED_PER_PLAYER} хабар жазады.", status=422)
        hidden = action.get("moderation") not in (None, "SAFE")
        state["feed"].append({"seat": seat, "text": None if hidden else text, "hidden": hidden})
        return Outcome(state)
    if kind == "call_vote":
        if phase != "discussion":
            raise GameRuleError("WRONG_PHASE", "Дауыс беру басталып кеткен.")
        _to_voting(state, ctx, user_id)
        return Outcome(state)
    if kind == "vote":
        if phase != "voting":
            raise GameRuleError("WRONG_PHASE", "Қазір дауыс беру жүріп жатқан жоқ.")
        target = _by_seat(state, action.get("seat"))
        if target == user_id:
            raise GameRuleError("SELF_VOTE", "Өзіңізге дауыс бере алмайсыз.", status=422)
        state["votes"][user_id] = target
        if all(uid in state["votes"] for uid in active_ids(state)):
            return _resolve(state, ctx)
        return Outcome(state)
    raise GameRuleError("WRONG_PHASE", "Бұл әрекет қазір қолжетімсіз.")


async def timeout(state: dict[str, Any], ctx: Ctx) -> Outcome:
    state = clone(state)
    if state["phase"] == "discussion":
        _to_voting(state, ctx, None)
        return Outcome(state)
    if state["phase"] == "voting":
        return _resolve(state, ctx)
    if state["phase"] == "last_guess":
        return _finish(state, "citizens", "caught")
    return Outcome(state)


async def leave(state: dict[str, Any], user_id: str, ctx: Ctx) -> Outcome:
    state = clone(state)
    find_player(state, user_id)["left"] = True
    if state["phase"] == "finished":
        return Outcome(state)
    if user_id == state["secret"]["spy"]:
        return _finish(state, "citizens", "spy_left")
    active = active_ids(state)
    if len(active) < 2:
        return _finish(state, "spy", "undetected")
    state["votes"] = {v: t for v, t in state["votes"].items() if v in active and t in active}
    if state["phase"] == "voting" and all(uid in state["votes"] for uid in active):
        return _resolve(state, ctx)
    return Outcome(state)


def deadline(state: dict[str, Any]):
    return parse_time(state["deadline"]) if state["phase"] != "finished" else None


def results(state: dict[str, Any]) -> list[dict[str, Any]]:
    spy = state["secret"]["spy"]
    rows = [{"user_id": p["id"], "name": p["name"], "score": state["scores"].get(p["id"], 0),
             "role": "spy" if p["id"] == spy else "citizen"} for p in state["players"]]
    return standings(rows, ("score",))


def public_view(state: dict[str, Any]) -> dict[str, Any]:
    """Ортақ көрініс: user id жоқ (тек орын), термин, санат, үміткерлер мен шпион жоқ. Ашылу — жеке көріністе."""
    voting = state["phase"] == "voting"
    view: dict[str, Any] = {
        "game": GAME_TYPE,
        "labels": state["labels"],
        "phase": state["phase"],
        "deadline": state["deadline"],
        "minutes": state["minutes"],
        "feed": [dict(m) for m in state["feed"]],
        "feed_per_player": FEED_PER_PLAYER,
        "called_by": state["called_by"],
        "players": [{"seat": p["seat"], "name": p["name"], "left": p["left"],
                     "voted": voting and p["id"] in state["votes"]} for p in state["players"]],
        "candidates_count": len(state["candidates"]),
    }
    if state["phase"] in ("last_guess", "finished") and state["accused"] is not None:
        view["accused_seat"] = _seat(state, state["accused"])
    if state["phase"] == "finished":
        view["outcome"] = dict(state["outcome"] or {})
        seats = {p["id"]: p["seat"] for p in state["players"]}
        view["results"] = [{"place": r["place"], "name": r["name"], "score": r["score"], "seat": seats[r["user_id"]]}
                           for r in results(state)]
    return strip_secrets(view)


def _reveal(state: dict[str, Any]) -> dict[str, Any]:
    by_id = {c["id"]: c["text"] for c in state["candidates"]}
    return {"term": by_id[state["secret"]["term_id"]], "spy_seat": _seat(state, state["secret"]["spy"]),
            "guess": by_id.get(state["guess"]) if state["guess"] else None}


def private_view(state: dict[str, Any], user_id: str) -> dict[str, Any]:
    finished = state["phase"] == "finished"
    if all(p["id"] != user_id for p in state["players"]):
        return {"reveal": _reveal(state)} if finished else {}   # бөлме иесі (мұғалім) — тек соңында
    spy = user_id == state["secret"]["spy"]
    view: dict[str, Any] = {
        "role": "spy" if spy else "citizen",
        "category": state["category"],
        "candidates": [dict(c) for c in state["candidates"]],
        "can_guess": spy and state["phase"] in ("discussion", "last_guess"),
        "my_vote": _seat(state, state["votes"].get(user_id)) if state["phase"] == "voting" else None,
        "feed_left": max(0, FEED_PER_PLAYER - sum(1 for m in state["feed"] if m["seat"] == _seat(state, user_id))),
    }
    if not spy:
        view["term"] = next(c["text"] for c in state["candidates"] if c["id"] == state["secret"]["term_id"])
    if finished:
        view["reveal"] = _reveal(state)
    return strip_secrets(view)
