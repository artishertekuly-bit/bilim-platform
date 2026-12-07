"""«Тауер дефенс» (Games 3-кезең, D100): толқынмен қорғаныс.

Әр ойыншы өз жолын қорғайды (база — 100 HP, 5–6 толқын). Дайындық кезеңінде тестке жауап беріп тиын жинайды
(дұрыс — +50, қатарынан дұрыс — тағы +20) және жол бойындағы бекітілген ұяларға мұнара қояды не жетілдіреді. Тиын,
кілт пен ұяны тек сервер тексереді. «Толқынды бастау» (не дайындық таймері) басылса, сервер толқынды бір рет,
детерминді түрде модельдейді де ықшам уақыт сызығын қайтарады: фронтенд оны ~6 с ішінде анимациялайды. Толқын
кезінде WebSocket хабары жоқ: бір әрекет — бір жауап. Орын: аман өткен толқын, қалған HP, ұпай.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from .base import (
    AnswerLog,
    Ctx,
    GameRuleError,
    Outcome,
    PlayerInfo,
    active_ids,
    ask,
    chosen,
    reveal,
    submit,
    clone,
    find_player,
    iso,
    later,
    parse_time,
    player_list,
    public_question,
    standings,
    strip_secrets,
)

GAME_TYPE = "tower_defense"
DECK_FORMAT = "mcq"
MIN_PLAYERS, MAX_PLAYERS = 1, 12
SOLO_PLAYERS = 1
DEFAULT_WAVES, WAVE_CHOICES = 5, (5, 6)
BASE_HP = 100
START_COINS = 100
COIN_CORRECT, COIN_STREAK = 50, 20
# D107: қате жауап тиын алады. 4 нұсқалы тестте кездейсоқ жауаптың күтілетін пайдасы
# 0.25·50 − 0.75·20 = −2.5 ≤ 0 (бұрын қате тегін еді, кездейсоқ басу +12.5 тиын беретін).
COIN_WRONG = 20
QUIZ_PER_WAVE = 3
PREP_S = 90
SCORE_CORRECT = 10
WAVE_DIFFICULTY = (1, 1, 2, 2, 3, 3)
MAX_LEVEL = 3
MAX_TICKS = 400

# Жол: 12 × 7 тордағы бұрылыстар. Жау ұяшықтан ұяшыққа жүреді (ұяшық — жолдың бір бірлігі).
WAYPOINTS = ((0, 1), (3, 1), (3, 5), (7, 5), (7, 2), (11, 2))
SLOTS = ((2, 3), (5, 4), (5, 6), (9, 4), (9, 0), (5, 2))
TOWERS: dict[str, dict[str, Any]] = {
    "arrow": {"name": "Мұнара", "cost": 100, "upgrade": (70, 110), "dmg": 9, "range": 2.2, "every": 1},
    "frost": {"name": "Баяулатқыш", "cost": 80, "upgrade": (60, 90), "dmg": 3, "range": 2.0, "every": 2},
    "cannon": {"name": "Зеңбірек", "cost": 150, "upgrade": (100, 150), "dmg": 16, "range": 2.6, "every": 3},
}
SLOW_TICKS, SLOW_FACTOR = 3, 0.5
SPLASH = 1.5
SPAWN_EVERY = 2
LEAK_DMG, BOSS_LEAK_DMG = 8, 30
KILL_SCORE, BOSS_SCORE = 10, 50


def _cells() -> list[tuple[int, int]]:
    cells = [WAYPOINTS[0]]
    for (x0, y0), (x1, y1) in zip(WAYPOINTS, WAYPOINTS[1:]):
        dx, dy = (x1 > x0) - (x1 < x0), (y1 > y0) - (y1 < y0)
        x, y = x0, y0
        while (x, y) != (x1, y1):
            x, y = x + dx, y + dy
            cells.append((x, y))
    return cells


PATH = _cells()


def _coverage(slot: int, kind: str) -> frozenset[int]:
    sx, sy = SLOTS[slot]
    reach = TOWERS[kind]["range"]
    return frozenset(i for i, (x, y) in enumerate(PATH) if math.hypot(x - sx, y - sy) <= reach + 1e-9)


COVERAGE = {(s, k): _coverage(s, k) for s in range(len(SLOTS)) for k in TOWERS}


def settings(raw: dict[str, Any]) -> dict[str, Any]:
    waves = int(raw.get("waves") or DEFAULT_WAVES)
    if waves not in WAVE_CHOICES:
        raise GameRuleError("INVALID_SETTINGS", "Толқын саны: 5 не 6.", status=422)
    return {"waves": waves}


def wave_plan(wave: int, waves: int) -> list[dict[str, Any]]:
    """Толқынның жаулары: саны мен HP-ы толқынмен өседі, соңғы толқында — бас жау."""
    count = 4 + 2 * wave
    hp = 20 + 12 * wave
    enemies = [{"id": i, "hp": hp, "boss": False} for i in range(count)]
    if wave == waves:
        enemies.append({"id": count, "hp": hp * 5, "boss": True})
    return enemies


def damage(kind: str, level: int) -> int:
    return round(TOWERS[kind]["dmg"] * (1 + 0.6 * (level - 1)))


def simulate(towers: dict[str, dict[str, Any]], wave: int, waves: int, hp: int) -> dict[str, Any]:
    """Толқынның детерминді моделі (кездейсоқтық жоқ). Әр тикте: шығу → ату → өлім → жүріс → базаға жету.

    Уақыт сызығы ықшам: әр жаудың әр тиктегі орны (×10, бүтін сан), атулар [тик, ұя, [жаулар], зақым]."""
    plan = wave_plan(wave, waves)
    live: list[dict[str, Any]] = []
    tracks = {e["id"]: {"id": e["id"], "hp": e["hp"], "boss": e["boss"], "spawn": e["id"] * SPAWN_EVERY,
                        "track": [], "end": None, "end_tick": None} for e in plan}
    shots: list[list[Any]] = []
    placed = sorted((int(slot), tower) for slot, tower in towers.items())
    kills = leaks = score = 0
    pending = list(plan)
    tick = 0
    while (pending or live) and tick < MAX_TICKS:
        while pending and tracks[pending[0]["id"]]["spawn"] == tick:
            enemy = pending.pop(0)
            live.append({"id": enemy["id"], "hp": enemy["hp"], "boss": enemy["boss"], "pos": 0.0, "slow": 0})
        for enemy in live:
            tracks[enemy["id"]]["track"].append(round(enemy["pos"] * 10))
        for slot, tower in placed:
            kind, level = tower["type"], int(tower["level"])
            if tick % TOWERS[kind]["every"]:
                continue
            cover = COVERAGE[(slot, kind)]
            targets = [e for e in live if e["hp"] > 0 and int(e["pos"]) in cover]
            if not targets:
                continue
            dmg = damage(kind, level)
            if kind == "frost":
                hit = targets
                for e in hit:
                    e["slow"] = SLOW_TICKS
            else:
                lead = max(targets, key=lambda e: (e["pos"], -e["id"]))
                hit = [lead] if kind == "arrow" else [e for e in live if e["hp"] > 0
                                                       and abs(e["pos"] - lead["pos"]) <= SPLASH]
            for e in hit:
                e["hp"] -= dmg
            shots.append([tick, slot, [e["id"] for e in hit], dmg])
        survivors = []
        for enemy in live:
            record = tracks[enemy["id"]]
            if enemy["hp"] <= 0:
                record["end"], record["end_tick"] = "dead", tick
                kills += 1
                score += BOSS_SCORE if enemy["boss"] else KILL_SCORE
                continue
            enemy["pos"] += SLOW_FACTOR if enemy["slow"] else 1.0
            enemy["slow"] = max(0, enemy["slow"] - 1)
            if enemy["pos"] >= len(PATH):
                record["end"], record["end_tick"] = "leak", tick
                leaks += 1
                hp -= BOSS_LEAK_DMG if enemy["boss"] else LEAK_DMG
                continue
            survivors.append(enemy)
        live = survivors
        tick += 1
    return {"wave": wave, "ticks": tick, "enemies": list(tracks.values()), "shots": shots,
            "kills": kills, "leaks": leaks, "score": score, "hp_after": max(0, hp)}


async def _new_challenge(state: dict[str, Any], user_id: str, ctx: Ctx) -> list[AnswerLog]:
    run = state["runs"][user_id]
    difficulty = WAVE_DIFFICULTY[min(run["wave"], len(WAVE_DIFFICULTY) - 1)]
    question = await ctx.questions.take(topic_ids=state["topics"], difficulty=difficulty, viewers=[user_id],
                                        exclude=run["used"])
    if question is None and run["used"]:
        # Колода таусылса, ойын тоқтамайды: ағымдағысынан басқа кез келген сұрақ қайта беріледі.
        question = await ctx.questions.take(topic_ids=state["topics"], difficulty=difficulty, viewers=[user_id],
                                            exclude=run["used"][-1:])
    if question is None:
        run["challenge"] = None
        return []
    run["used"].append(question.question_id)
    left = max(1.0, (parse_time(run["prep_deadline"]) - ctx.now).total_seconds())
    run["challenge"] = ask(question, to=[user_id], now=ctx.now, seconds=left, rng=ctx.rng)
    return [AnswerLog(question.question_id, user_id, None)]


def _new_run(now_deadline: str) -> dict[str, Any]:
    return {"hp": BASE_HP, "coins": START_COINS, "wave": 0, "survived": 0, "streak": 0, "score": 0, "correct": 0,
            "answered": 0, "kills": 0, "towers": {}, "challenge": None, "used": [], "prep_deadline": now_deadline,
            "status": "prep", "last": None, "feedback": None}


async def start(players: Sequence[PlayerInfo], topics: Sequence[str], labels: Sequence[str],
                options: dict[str, Any], ctx: Ctx) -> Outcome:
    state: dict[str, Any] = {
        "game": GAME_TYPE,
        "topics": list(topics),
        "labels": list(labels),
        "waves": options["waves"],
        "players": player_list(players),
        "phase": "playing",
        "runs": {p.user_id: _new_run(later(ctx.now, PREP_S)) for p in players},
    }
    log: list[AnswerLog] = []
    for p in players:
        log += await _new_challenge(state, p.user_id, ctx)
    return Outcome(state, log=log)


def _finish_if_done(state: dict[str, Any], log: list[AnswerLog]) -> Outcome:
    if any(state["runs"][uid]["status"] == "prep" for uid in active_ids(state)):
        return Outcome(state, log=log)
    state["phase"] = "finished"
    for run in state["runs"].values():
        run["challenge"] = None
    return Outcome(state, log=log, finished=True)


async def _launch(state: dict[str, Any], user_id: str, ctx: Ctx) -> list[AnswerLog]:
    run = state["runs"][user_id]
    wave = run["wave"] + 1
    result = simulate(run["towers"], wave, state["waves"], run["hp"])
    result["hp_before"] = run["hp"]
    run["hp"] = result["hp_after"]
    run["wave"] = wave
    run["kills"] += result["kills"]
    run["score"] += result["score"]
    run["challenge"] = None
    run["last"] = result
    run["feedback"] = None
    if run["hp"] <= 0:
        run["status"] = "lost"
        return []
    run["survived"] = wave
    if wave >= state["waves"]:
        run["status"] = "won"
        run["score"] += run["hp"]
        return []
    run["answered"] = 0
    run["prep_deadline"] = later(ctx.now, PREP_S)
    return await _new_challenge(state, user_id, ctx)


def _slot(action: dict[str, Any]) -> str:
    cell = action.get("cell")
    if not isinstance(cell, int) or isinstance(cell, bool) or not 0 <= cell < len(SLOTS):
        raise GameRuleError("INVALID_SLOT", "Мұндай ұя жоқ.", status=422)
    return str(cell)


async def act(state: dict[str, Any], user_id: str, action: dict[str, Any], ctx: Ctx) -> Outcome:
    state = clone(state)
    find_player(state, user_id)
    if user_id not in active_ids(state):
        raise GameRuleError("NOT_PLAYING", "Сіз бұл ойыннан шықтыңыз.")
    if state["phase"] != "playing":
        raise GameRuleError("WRONG_PHASE", "Ойын аяқталды.")
    run = state["runs"][user_id]
    if run["status"] != "prep":
        raise GameRuleError("RUN_OVER", "Сіздің қорғанысыңыз аяқталды.")
    kind = action.get("type")
    if kind == "answer":
        challenge = run["challenge"]
        if challenge is None:
            raise GameRuleError("NO_QUESTION", "Бұл толқынға сұрақ бітті: мұнара қойып, толқынды бастаңыз.")
        answer, correct = submit(challenge, user_id, action)
        log = [AnswerLog(challenge["qid"], user_id, correct, chosen(answer), answer)]
        run["answered"] += 1
        gained = 0
        if correct:
            gained = COIN_CORRECT + (COIN_STREAK if run["streak"] >= 1 else 0)
            run["streak"] += 1
            run["correct"] += 1
            run["coins"] += gained
            run["score"] += SCORE_CORRECT
        else:
            run["streak"] = 0
            gained = -min(run["coins"], COIN_WRONG)
            run["coins"] += gained
        run["feedback"] = {"ok": correct, "coins": gained, **reveal(challenge)}
        run["challenge"] = None
        if run["answered"] < QUIZ_PER_WAVE:
            log += await _new_challenge(state, user_id, ctx)
        return Outcome(state, log=log)
    if kind == "place":
        slot = _slot(action)
        tower = action.get("option")
        if tower not in TOWERS:
            raise GameRuleError("INVALID_TOWER", "Мұндай мұнара жоқ.", status=422)
        if slot in run["towers"]:
            raise GameRuleError("SLOT_TAKEN", "Бұл ұяда мұнара бар.", status=422)
        cost = TOWERS[tower]["cost"]
        if run["coins"] < cost:
            raise GameRuleError("NO_COINS", "Тиын жетпейді: сұраққа жауап беріп жинаңыз.", status=422)
        run["coins"] -= cost
        run["towers"][slot] = {"type": tower, "level": 1}
        return Outcome(state)
    if kind == "upgrade":
        slot = _slot(action)
        tower = run["towers"].get(slot)
        if tower is None:
            raise GameRuleError("EMPTY_SLOT", "Бұл ұяда мұнара жоқ.", status=422)
        if tower["level"] >= MAX_LEVEL:
            raise GameRuleError("MAX_LEVEL", "Мұнара ең жоғары деңгейде.", status=422)
        cost = TOWERS[tower["type"]]["upgrade"][tower["level"] - 1]
        if run["coins"] < cost:
            raise GameRuleError("NO_COINS", "Тиын жетпейді: сұраққа жауап беріп жинаңыз.", status=422)
        run["coins"] -= cost
        tower["level"] += 1
        return Outcome(state)
    if kind == "launch":
        log = await _launch(state, user_id, ctx)
        return _finish_if_done(state, log)
    raise GameRuleError("WRONG_PHASE", "Бұл әрекет қазір қолжетімсіз.")


async def timeout(state: dict[str, Any], ctx: Ctx) -> Outcome:
    """Дайындық уақыты біткен ойыншының толқыны өздігінен басталады."""
    state = clone(state)
    if state["phase"] != "playing":
        return Outcome(state)
    log: list[AnswerLog] = []
    for uid in active_ids(state):
        run = state["runs"][uid]
        if run["status"] == "prep" and parse_time(run["prep_deadline"]) <= ctx.now:
            log += await _launch(state, uid, ctx)
    return _finish_if_done(state, log)


async def leave(state: dict[str, Any], user_id: str, ctx: Ctx) -> Outcome:
    state = clone(state)
    find_player(state, user_id)["left"] = True
    if state["phase"] == "finished":
        return Outcome(state)
    state["runs"][user_id]["challenge"] = None
    return _finish_if_done(state, [])


def deadline(state: dict[str, Any]):
    if state["phase"] == "finished":
        return None
    due = [parse_time(state["runs"][uid]["prep_deadline"]) for uid in active_ids(state)
           if state["runs"][uid]["status"] == "prep"]
    return min(due) if due else None


def results(state: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [{"user_id": p["id"], "name": p["name"], "score": state["runs"][p["id"]]["score"],
             "waves": state["runs"][p["id"]]["survived"], "hp": state["runs"][p["id"]]["hp"],
             "right_answers": state["runs"][p["id"]]["correct"]} for p in state["players"]]
    return standings(rows, ("waves", "hp", "score"))


def layout() -> dict[str, Any]:
    return {"path": [list(c) for c in PATH], "slots": [list(s) for s in SLOTS], "grid": [12, 7],
            "towers": {k: {"name": v["name"], "cost": v["cost"], "upgrade": list(v["upgrade"]),
                           "range": v["range"], "every": v["every"],
                           "dmg": [damage(k, lvl) for lvl in range(1, MAX_LEVEL + 1)]} for k, v in TOWERS.items()},
            "base_hp": BASE_HP, "quiz_per_wave": QUIZ_PER_WAVE, "coin_correct": COIN_CORRECT,
            "coin_streak": COIN_STREAK, "leak_dmg": [LEAK_DMG, BOSS_LEAK_DMG], "prep_s": PREP_S}


def public_view(state: dict[str, Any]) -> dict[str, Any]:
    """Ортақ көрініс: тек ілгерілеу (толқын, HP, ұпай). Сұрақ, тиын мен уақыт сызығы — жеке көріністе."""
    view = {
        "game": GAME_TYPE,
        "labels": state["labels"],
        "waves": state["waves"],
        "phase": state["phase"],
        "deadline": iso(deadline(state)) if deadline(state) else None,
        "layout": layout(),
        "players": [{"seat": p["seat"], "name": p["name"], "left": p["left"],
                     "wave": state["runs"][p["id"]]["wave"], "hp": state["runs"][p["id"]]["hp"],
                     "score": state["runs"][p["id"]]["score"], "status": state["runs"][p["id"]]["status"]}
                    for p in state["players"]],
    }
    if state["phase"] == "finished":
        seats = {p["id"]: p["seat"] for p in state["players"]}
        view["results"] = [{k: v for k, v in r.items() if k != "user_id"} | {"seat": seats[r["user_id"]]}
                           for r in results(state)]
    return strip_secrets(view)


def private_view(state: dict[str, Any], user_id: str) -> dict[str, Any]:
    run = state["runs"].get(user_id)
    if run is None:
        return {}
    playing = state["phase"] == "playing" and run["status"] == "prep"
    return strip_secrets({
        "hp": run["hp"],
        "coins": run["coins"],
        "wave": run["wave"],
        "streak": run["streak"],
        "score": run["score"],
        "status": run["status"],
        "answered": run["answered"],
        "towers": run["towers"],
        "prep_deadline": run["prep_deadline"] if playing else None,
        "challenge": public_question(run["challenge"]) if playing and run["challenge"] else None,
        "feedback": run["feedback"],
        "last_wave": run["last"],
    })
