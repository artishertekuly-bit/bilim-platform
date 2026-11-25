"""D100: Games 3-кезең — «Тауер дефенс», «Шпион», «Бункер».

Тауер дефенс: тиын/мұнара/ұя тексерісі және толқынның детерминді моделі. Шпион: ортақ көріністе құпия термин мен
шпионның id-і ешқашан жоқ, дауыс пен болжаудың жеңіс жолдары. Бункер: шығару циклі, өзіне дауыс бермеу, тең дауыс,
аман қалғандардың жеңісі. Үш ойын да пән банкінен $0 ашылады. LLM мен дерекқор жоқ (жалған көздер).
"""

from __future__ import annotations

import json
import random
import unittest
import uuid
from datetime import timedelta

from app.games import provider as P
from app.games.bank.topic import CARD_BATCH, TopicBatch, TopicItem
from app.games.dto import ActionRequest, CreateRoomRequest, PreviewRequest
from app.games.engines import CARD_GAMES, CARD_MIN, ENGINES, MIN_BANK, MODES, bunker, deck_format, spyfall
from app.games.engines import tower_defense as td
from app.games.engines.base import Ctx, GameRuleError, PlayerInfo
from app.games.service import GamesService
from tests.test_games_engines import NOW, FakeQuestions, assert_no_secrets, players, run, wrong
from tests.test_games_service import HOST, MATE, STRANGER, FakePool
from tests.test_games_unified_bank import HISTORY, OPTIONS, WORLD, BankDB, FakeTopicGenerator, UnifiedCase, exam_rows

TERMS = ["Абылай хан", "Тәуке хан", "Қасым хан", "Есім хан", "Жәңгір хан", "Әз Жәнібек", "Керей хан",
         "Хақназар хан", "Тауекел хан", "Әбілқайыр хан", "Сырым Датұлы", "Кенесары хан"]
TERM_CARD = {"term": "Абылай хан", "category": "Қазақ хандары", "candidates": TERMS}
ROLE_DECK = {"title": "Тарихи мұрағат апаты", "text": "Мұрағатты өрт шалды.",
             "roles": [{"title": f"Элемент {i}", "strength": f"Күшті жағы {i}", "flaw": f"Әлсіз жағы {i}"}
                       for i in range(12)]}


def cctx(*, seconds: float = 0, seed: int = 7, cards=None, questions=None) -> Ctx:
    return Ctx(now=NOW + timedelta(seconds=seconds), rng=random.Random(seed), questions=questions or FakeQuestions(),
               cards=list(cards or []))


def act(engine, state, uid, action, seconds=1, **kw):
    return run(engine.act(state, uid, action, cctx(seconds=seconds, **kw))).state


def rule(test, code, engine, state, uid, action):
    with test.assertRaises(GameRuleError) as err:
        act(engine, state, uid, action)
    test.assertEqual(err.exception.code, code)
    return err.exception


class CatalogTests(unittest.TestCase):
    def test_three_games_are_registered(self):
        self.assertEqual(MODES["tower_defense"], frozenset({"multi", "solo"}))
        self.assertEqual((MODES["spyfall"], MODES["bunker"]), (frozenset({"multi"}),) * 2)
        self.assertEqual(CARD_GAMES, frozenset({"spyfall", "bunker"}))
        self.assertEqual((spyfall.MIN_PLAYERS, spyfall.MAX_PLAYERS, bunker.MIN_PLAYERS, bunker.MAX_PLAYERS),
                         (3, 12, 3, 10))
        self.assertEqual((deck_format("tower_defense"), deck_format("spyfall"), deck_format("bunker")),
                         ("mcq", "term_card", "role_card"))
        self.assertGreaterEqual(MIN_BANK["tower_defense"], 10)
        for game in ("tower_defense", "spyfall", "bunker"):
            self.assertIn(game, ENGINES)

    def test_new_actions_validate_in_the_dto(self):
        rid = uuid.uuid4()
        self.assertEqual(ActionRequest(client_request_id=rid, type="vote", seat=2).payload(), {"type": "vote", "seat": 2})
        self.assertEqual(ActionRequest(client_request_id=rid, type="place", cell=3, option="cannon").payload(),
                         {"type": "place", "cell": 3, "option": "cannon"})
        for kind in ("upgrade", "launch", "guess", "call_vote"):
            ActionRequest(client_request_id=rid, type=kind)
        with self.assertRaises(ValueError):
            ActionRequest(client_request_id=rid, type="vote", seat=99)

    def test_migration_adds_the_game_types(self):
        from pathlib import Path

        sql = (Path(__file__).resolve().parents[2] / "supabase" / "migrations" /
               "20261130090000_games_phase3.sql").read_text(encoding="utf-8")
        for game in ENGINES:
            self.assertIn(f"'{game}'", sql)


# ------------------------------------------------------------------ тауер дефенс


class TowerDefenseTests(unittest.TestCase):
    def start(self, n=1, waves=5):
        return run(td.start(players(n), ["t1", "t2"], ["§1", "§2"], td.settings({"waves": waves}), cctx())).state

    def test_settings_and_projection(self):
        with self.assertRaises(GameRuleError):
            td.settings({"waves": 7})
        state = self.start(2)
        public = td.public_view(state)
        assert_no_secrets(self, public)
        text = json.dumps(public, ensure_ascii=False)
        for key in ('"coins"', '"challenge"', '"last_wave"', '"towers": {"0"'):
            self.assertNotIn(key, text)
        self.assertEqual(len(public["layout"]["slots"]), len(td.SLOTS))
        private = td.private_view(state, "u0")
        self.assertEqual((private["coins"], private["hp"], private["wave"]), (td.START_COINS, td.BASE_HP, 0))
        self.assertIsNotNone(private["challenge"])
        assert_no_secrets(self, private)
        self.assertEqual(td.private_view(state, "stranger"), {})

    def test_coins_from_answers_and_streak_bonus(self):
        state = self.start()
        right = state["runs"]["u0"]["challenge"]["correct"]
        state = act(td, state, "u0", {"type": "answer", "option": right})
        self.assertEqual(state["runs"]["u0"]["coins"], td.START_COINS + td.COIN_CORRECT)
        state = act(td, state, "u0", {"type": "answer", "option": state["runs"]["u0"]["challenge"]["correct"]})
        self.assertEqual(state["runs"]["u0"]["coins"], td.START_COINS + 2 * td.COIN_CORRECT + td.COIN_STREAK)
        state = act(td, state, "u0", {"type": "answer", "option": wrong(state["runs"]["u0"]["challenge"])})
        run_ = state["runs"]["u0"]
        self.assertEqual((run_["streak"], run_["answered"], run_["challenge"]), (0, td.QUIZ_PER_WAVE, None))
        rule(self, "NO_QUESTION", td, state, "u0", {"type": "answer", "option": "a"})   # толқынға 3 сұрақ қана

    def test_tower_anti_cheat(self):
        state = self.start()
        rule(self, "NO_COINS", td, state, "u0", {"type": "place", "cell": 0, "option": "cannon"})  # 150 > 100
        for cell in (-1, 6, 99, True, "0", None):
            rule(self, "INVALID_SLOT", td, state, "u0", {"type": "place", "cell": cell, "option": "arrow"})
        rule(self, "INVALID_TOWER", td, state, "u0", {"type": "place", "cell": 0, "option": "laser"})
        rule(self, "INVALID_OPTION", td, state, "u0", {"type": "answer", "option": "z"})
        state = act(td, state, "u0", {"type": "place", "cell": 0, "option": "arrow"})
        self.assertEqual(state["runs"]["u0"]["coins"], 0)
        rule(self, "SLOT_TAKEN", td, state, "u0", {"type": "place", "cell": 0, "option": "frost"})
        rule(self, "NO_COINS", td, state, "u0", {"type": "upgrade", "cell": 0})
        rule(self, "EMPTY_SLOT", td, state, "u0", {"type": "upgrade", "cell": 1})
        state["runs"]["u0"]["coins"] = 1000
        state = act(td, state, "u0", {"type": "upgrade", "cell": 0})
        state = act(td, state, "u0", {"type": "upgrade", "cell": 0})
        self.assertEqual(state["runs"]["u0"]["coins"], 1000 - sum(td.TOWERS["arrow"]["upgrade"]))
        rule(self, "MAX_LEVEL", td, state, "u0", {"type": "upgrade", "cell": 0})

    def test_wave_simulation_is_deterministic_and_consistent(self):
        towers = {"0": {"type": "arrow", "level": 2}, "1": {"type": "frost", "level": 1},
                  "3": {"type": "cannon", "level": 1}}
        first, second = td.simulate(towers, 3, 5, 100), td.simulate(towers, 3, 5, 100)
        self.assertEqual(first, second)
        self.assertEqual(first["kills"] + first["leaks"], len(td.wave_plan(3, 5)))
        for enemy in first["enemies"]:
            self.assertIn(enemy["end"], ("dead", "leak"))
            self.assertEqual(len(enemy["track"]), enemy["end_tick"] - enemy["spawn"] + 1)
        self.assertLess(len(json.dumps(first)), 12_000)                     # ықшам уақыт сызығы
        bare = td.simulate({}, 1, 5, 100)                                   # мұнарасыз — бәрі базаға жетеді
        self.assertEqual((bare["kills"], bare["hp_after"]), (0, 100 - td.LEAK_DMG * len(td.wave_plan(1, 5))))
        self.assertGreater(first["kills"], td.simulate({"0": {"type": "arrow", "level": 1}}, 3, 5, 100)["kills"])
        self.assertTrue(td.wave_plan(5, 5)[-1]["boss"])

    def test_launch_timeout_and_loss(self):
        state = self.start(2)
        state = act(td, state, "u0", {"type": "launch"})
        run0 = state["runs"]["u0"]
        self.assertEqual((run0["wave"], run0["answered"], run0["status"]), (1, 0, "prep"))
        self.assertEqual(td.private_view(state, "u0")["last_wave"]["wave"], 1)
        self.assertNotIn("last_wave", json.dumps(td.public_view(state)))
        # u1 дайындығын өткізіп алды: таймер толқынды өзі бастайды.
        late = run(td.timeout(state, cctx(seconds=td.PREP_S + 5))).state
        self.assertEqual(late["runs"]["u1"]["wave"], 1)
        # Мұнарасыз: 1-толқын −48, 2-толқын −64 → жеңіліс; бәрі аяқталса — ойын бітеді.
        solo = self.start(1)
        solo = act(td, solo, "u0", {"type": "launch"})
        outcome = run(td.act(solo, "u0", {"type": "launch"}, cctx(seconds=2)))
        self.assertTrue(outcome.finished)
        self.assertEqual((outcome.state["runs"]["u0"]["status"], outcome.state["runs"]["u0"]["survived"]), ("lost", 1))
        self.assertEqual(td.results(outcome.state)[0]["waves"], 1)
        self.assertIsNone(td.deadline(outcome.state))

    def test_strong_defence_wins_and_ranks_first(self):
        state = self.start(2)
        state["runs"]["u0"]["towers"] = {str(s): {"type": "cannon" if s % 2 else "arrow", "level": 3}
                                         for s in range(len(td.SLOTS))}
        for _ in range(5):
            state = act(td, state, "u0", {"type": "launch"})
        self.assertEqual(state["runs"]["u0"]["status"], "won")
        outcome = run(td.leave(state, "u1", cctx()))
        self.assertTrue(outcome.finished)
        rows = td.results(outcome.state)
        self.assertEqual((rows[0]["user_id"], rows[0]["waves"], rows[0]["place"]), ("u0", 5, 1))


# ------------------------------------------------------------------ шпион


class SpyfallTests(unittest.TestCase):
    def start(self, n=4, seed=7):
        return run(spyfall.start(players(n), ["cards"], ["Тарих"], spyfall.settings({}),
                                 cctx(seed=seed, cards=[TERM_CARD]))).state

    def assert_public_clean(self, state):
        text = json.dumps(spyfall.public_view(state), ensure_ascii=False)
        self.assertNotIn(TERM_CARD["term"], text)
        self.assertNotIn(TERM_CARD["category"], text)
        for p in state["players"]:
            self.assertNotIn(p["id"], text)                   # ешбір user id жоқ (шпионның да)
        assert_no_secrets(self, spyfall.public_view(state))

    def test_needs_three_players_and_a_card(self):
        with self.assertRaises(GameRuleError) as err:
            run(spyfall.start(players(2), ["cards"], ["Тарих"], {"minutes": 4}, cctx(cards=[TERM_CARD])))
        self.assertIn("кемінде 3", err.exception.message)
        with self.assertRaises(GameRuleError):
            run(spyfall.start(players(3), ["cards"], ["Тарих"], {"minutes": 4}, cctx(cards=[])))
        with self.assertRaises(GameRuleError):
            spyfall.settings({"minutes": 9})

    def test_private_roles_and_strict_public_privacy(self):
        state = self.start(5)
        views = {p["id"]: spyfall.private_view(state, p["id"]) for p in state["players"]}
        spies = [uid for uid, v in views.items() if v["role"] == "spy"]
        self.assertEqual(spies, [state["secret"]["spy"]])
        spy_view = views[spies[0]]
        self.assertNotIn("term", spy_view)
        self.assertEqual(set(spy_view), {"role", "category", "candidates", "can_guess", "my_vote", "feed_left"})
        for uid, view in views.items():
            if uid != spies[0]:
                self.assertEqual(view["term"], TERM_CARD["term"])
                self.assertIn(view["term"], [c["text"] for c in view["candidates"]])
        self.assertEqual(spyfall.private_view(state, "teacher"), {})
        self.assert_public_clean(state)
        state = act(spyfall, state, "u0", {"type": "call_vote"})
        self.assert_public_clean(state)

    def test_random_play_never_leaks_in_public(self):
        rng = random.Random(3)
        for seed in range(25):
            state = self.start(rng.randint(3, 8), seed=seed)
            for _ in range(30):
                if state["phase"] == "finished":
                    break
                self.assert_public_clean(state)
                uid = rng.choice([p["id"] for p in state["players"]])
                seat = rng.choice([p["seat"] for p in state["players"]])
                action = rng.choice([{"type": "call_vote"}, {"type": "vote", "seat": seat},
                                     {"type": "submit", "text": "Бұл жерде көп адам бар ма?"},
                                     {"type": "guess", "option": rng.choice(state["candidates"])["id"]}])
                try:
                    state = act(spyfall, state, uid, action, seed=seed)
                except GameRuleError:
                    state = run(spyfall.timeout(state, cctx(seconds=999))).state if rng.random() < 0.2 else state
            self.assert_public_clean(state)

    def test_spy_guess_paths(self):
        state = self.start()
        spy = state["secret"]["spy"]
        citizen = next(p["id"] for p in state["players"] if p["id"] != spy)
        rule(self, "NOT_SPY", spyfall, state, citizen, {"type": "guess", "option": state["candidates"][0]["id"]})
        right = run(spyfall.act(state, spy, {"type": "guess", "option": state["secret"]["term_id"]}, cctx()))
        self.assertTrue(right.finished)
        self.assertEqual(right.state["outcome"], {"winner": "spy", "how": "guess_right"})
        self.assertEqual(right.state["scores"][spy], spyfall.SPY_GUESS_POINTS)
        self.assertEqual(spyfall.private_view(right.state, citizen)["reveal"]["term"], TERM_CARD["term"])
        self.assertEqual(spyfall.private_view(right.state, "teacher")["reveal"]["spy_seat"],
                         next(p["seat"] for p in state["players"] if p["id"] == spy))
        self.assert_public_clean(right.state)
        miss = next(c["id"] for c in state["candidates"] if c["id"] != state["secret"]["term_id"])
        lost = act(spyfall, state, spy, {"type": "guess", "option": miss})
        self.assertEqual(lost["outcome"], {"winner": "citizens", "how": "guess_wrong"})
        self.assertEqual(lost["scores"][citizen], spyfall.CITIZEN_POINTS)

    def test_vote_catches_spy_then_last_guess(self):
        state = act(spyfall, self.start(), "u0", {"type": "call_vote"})
        spy = state["secret"]["spy"]
        spy_seat = next(p["seat"] for p in state["players"] if p["id"] == spy)
        rule(self, "SELF_VOTE", spyfall, state, spy, {"type": "vote", "seat": spy_seat})
        for p in state["players"]:
            target = spy_seat if p["id"] != spy else next(x["seat"] for x in state["players"] if x["id"] != spy)
            state = act(spyfall, state, p["id"], {"type": "vote", "seat": target})
        self.assertEqual(state["phase"], "last_guess")
        self.assertEqual(spyfall.public_view(state)["accused_seat"], spy_seat)
        self.assert_public_clean(state)
        outcome = run(spyfall.timeout(state, cctx(seconds=spyfall.LAST_GUESS_S + 1)))
        self.assertEqual(outcome.state["outcome"], {"winner": "citizens", "how": "caught"})
        citizen = next(p["id"] for p in state["players"] if p["id"] != spy)
        self.assertEqual(outcome.state["scores"][citizen], spyfall.CITIZEN_POINTS + spyfall.CITIZEN_VOTE_BONUS)
        saved = act(spyfall, state, spy, {"type": "guess", "option": state["secret"]["term_id"]})
        self.assertEqual(saved["outcome"], {"winner": "spy", "how": "guess_right"})

    def test_wrong_accusation_lets_the_spy_win(self):
        state = run(spyfall.timeout(self.start(), cctx(seconds=999))).state     # талқылау уақыты бітті
        self.assertEqual(state["phase"], "voting")
        spy = state["secret"]["spy"]
        innocent = next(p for p in state["players"] if p["id"] != spy)
        for p in state["players"]:
            seat = innocent["seat"] if p["id"] != innocent["id"] else next(
                x["seat"] for x in state["players"] if x["id"] not in (innocent["id"],))
            state = act(spyfall, state, p["id"], {"type": "vote", "seat": seat})
        self.assertEqual(state["outcome"], {"winner": "spy", "how": "undetected"})
        self.assertEqual(state["scores"][spy], spyfall.SPY_HIDDEN_POINTS)

    def test_feed_moderation_and_limit(self):
        state = self.start()
        state = act(spyfall, state, "u1", {"type": "submit", "text": "Жақсы", "moderation": "PROFANITY"})
        self.assertEqual(spyfall.public_view(state)["feed"][0], {"seat": 1, "text": None, "hidden": True})
        for _ in range(spyfall.FEED_PER_PLAYER - 1):
            state = act(spyfall, state, "u1", {"type": "submit", "text": "Бұл ежелгі заман ба?", "moderation": "SAFE"})
        rule(self, "FEED_LIMIT", spyfall, state, "u1", {"type": "submit", "text": "Тағы бір сұрақ"})

    def test_spy_leaving_ends_the_game(self):
        state = self.start()
        outcome = run(spyfall.leave(state, state["secret"]["spy"], cctx()))
        self.assertEqual(outcome.state["outcome"], {"winner": "citizens", "how": "spy_left"})


# ------------------------------------------------------------------ бункер


class BunkerTests(unittest.TestCase):
    def start(self, n=4, deck=ROLE_DECK):
        return run(bunker.start(players(n), ["cards"], ["Тарих"], {}, cctx(cards=[deck]))).state

    def pitch_all(self, state):
        for uid in list(state["alive"]):
            state = act(bunker, state, uid, {"type": "submit", "text": f"{uid}: бұл элемент болашаққа керек."})
        return state

    def vote(self, state, plan):
        for voter, target in plan.items():
            state = act(bunker, state, voter, {"type": "vote", "seat": int(target[1:])})
        return state

    def test_targets_and_deck_guard(self):
        self.assertEqual([bunker.survivors_target(n) for n in (3, 4, 5, 6, 10)], [2, 2, 3, 3, 3])
        small = ROLE_DECK | {"roles": ROLE_DECK["roles"][:3]}
        with self.assertRaises(GameRuleError) as err:
            run(bunker.start(players(4), ["cards"], ["Тарих"], {}, cctx(cards=[small])))
        self.assertEqual(err.exception.code, "CARDS_SHORT")
        with self.assertRaises(GameRuleError):
            run(bunker.start(players(2), ["cards"], ["Тарих"], {}, cctx(cards=[ROLE_DECK])))

    def test_pitch_reveal_and_self_vote_guard(self):
        state = self.start()
        public = bunker.public_view(state)
        self.assertNotIn("pitches", public)
        self.assertNotIn("Күшті жағы", json.dumps(public, ensure_ascii=False))   # дәлел кезеңінде тек атауы
        self.assertTrue(all(p["title"] for p in public["players"]))
        self.assertEqual(bunker.private_view(state, "u0")["role"], state["roles"]["u0"])
        rule(self, "EMPTY_TEXT", bunker, state, "u0", {"type": "submit", "text": " "})
        state = self.pitch_all(state)
        self.assertEqual(state["phase"], "vote")
        self.assertEqual(len(bunker.public_view(state)["pitches"]), 4)
        rule(self, "SELF_VOTE", bunker, state, "u0", {"type": "vote", "seat": 0})
        rule(self, "INVALID_SEAT", bunker, state, "u0", {"type": "vote", "seat": 9})

    def test_elimination_loop_until_survivors_win(self):
        state = self.pitch_all(self.start(4))
        state = self.vote(state, {"u0": "u3", "u1": "u3", "u2": "u3", "u3": "u0"})
        self.assertEqual((state["phase"], state["round"], state["alive"]), ("pitch", 2, ["u0", "u1", "u2"]))
        self.assertEqual(bunker.public_view(state)["last_round"]["eliminated_seat"], 3)
        rule(self, "SPECTATOR", bunker, state, "u3", {"type": "submit", "text": "Мені қайтарыңыздар!"})
        state = self.pitch_all(state)
        outcome = run(bunker.act(self.vote(state, {"u0": "u2", "u1": "u2"}), "u2",
                                 {"type": "vote", "seat": 0}, cctx()))
        self.assertTrue(outcome.finished)
        final = outcome.state
        self.assertEqual(final["alive"], ["u0", "u1"])
        public = bunker.public_view(final)
        self.assertEqual([s["seat"] for s in public["survivors"]], [0, 1])
        self.assertTrue(all(s["text"] for s in public["survivors"]))
        rows = bunker.results(final)
        self.assertEqual([r["user_id"] for r in rows[:2]], ["u0", "u1"])
        self.assertTrue(rows[0]["survived"] and not rows[-1]["survived"])

    def test_ties_keep_everyone_or_break_by_previous_votes(self):
        state = self.pitch_all(self.start(4))
        state = self.vote(state, {"u0": "u2", "u1": "u3", "u2": "u3", "u3": "u2"})    # 2:2, бұрын дауыс жоқ
        self.assertEqual((len(state["alive"]), state["last_round"]["tie"]), (4, True))
        state = self.pitch_all(state)
        state = self.vote(state, {"u0": "u1", "u1": "u0", "u2": "u0", "u3": "u1"})    # 2:2, бұрын да тең (0)
        self.assertEqual(len(state["alive"]), 4)
        state["received"]["u1"] = 5                                                     # бұрын көп дауыс алған
        state = self.pitch_all(state)
        state = self.vote(state, {"u0": "u1", "u1": "u0", "u2": "u0", "u3": "u1"})
        self.assertNotIn("u1", state["alive"])

    def test_timeouts_and_round_cap_avoid_deadlock(self):
        state = self.start(3)
        state = run(bunker.timeout(state, cctx(seconds=bunker.PITCH_S + 1))).state       # ешкім жазбады
        self.assertEqual(state["phase"], "vote")
        self.assertTrue(all(p["missing"] for p in bunker.public_view(state)["pitches"]))
        for _ in range(state["max_rounds"]):
            if state["phase"] == "finished":
                break
            state = run(bunker.timeout(state, cctx(seconds=999))).state                  # дауыс жоқ — тең
            if state["phase"] == "pitch":
                state = run(bunker.timeout(state, cctx(seconds=999))).state
        self.assertEqual(state["phase"], "finished")
        self.assertEqual(len(state["alive"]), 3)


# ------------------------------------------------------------------ $0 банк жолы (сервис арқылы)


def card_rows(subject: str, n: int, kinds: int = 14) -> list[dict]:
    eras = ("Ежелгі дәуір", "Орта ғасырлар")
    return [{"question_id": str(uuid.uuid4()), "topic_id": None, "era": eras[i % 2],
             "subtopic": f"Хандық тақырыбы {i % kinds}", "tier": "X1", "subject": subject} for i in range(n)]


class CardDB(BankDB):
    def q_card_facts_examiner(self, ids):
        return [{"question_id": r["question_id"], "content": {"stem": "Хандық қашан құрылды?", "options": OPTIONS},
                 "correct_option_id": "c"} for r in self.exam_pool if r["question_id"] in ids]

    def q_card_facts_game(self, ids):
        return []


class FakeCardGenerator(FakeTopicGenerator):
    async def __call__(self, gateway, subject, topic, count, existing, rng):
        self.calls.append(count)
        items = [TopicItem(2, {"stem": f"Санат {i}: {TERMS[i]}", "category": f"Санат {i}", "candidates": TERMS},
                           {"term": TERMS[i]}, "") for i in range(count)]
        return TopicBatch(items=items, requested=count, cost_usd=0.001, model="small")


class ZeroCostTests(UnifiedCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = CardDB(lambda: self.now)
        self.generator = FakeCardGenerator()
        self.service = GamesService(FakePool(self.db), gateway=self.gateway, clock=lambda: self.now,
                                    rng=random.Random(3), topic_generator=self.generator)
        self.db.exam_pool = exam_rows(HISTORY, 80) + card_rows(WORLD, 120)

    def assert_zero_cost(self):
        self.assertEqual((self.generator.calls, self.gateway.calls, self.db.runs), ([], [], []))

    def seat_and_start(self, view):
        room_id = view["room"]["room_id"]
        for seat, uid in ((1, MATE), (2, STRANGER)):
            self.db.q_insert_player(room_id, uid, seat, f"Оқушы {seat}")
        return run(self.service.start(HOST, room_id))

    def test_tower_defense_starts_from_the_bank(self):
        view = self.create(game="tower_defense", mode="solo", source="bank", subject_id=HISTORY)
        self.assertEqual(view["room"]["status"], "playing")
        self.assertIsNotNone(view["private"]["challenge"])
        self.assert_zero_cost()

    def test_spyfall_builds_term_cards_and_starts_privately(self):
        view = self.create(game="spyfall", mode="multi", source="bank", subject_id=WORLD)
        cards = self.scope(view)["cards"]
        self.assertTrue(cards and all(spyfall.valid_card(c) and c["term"] in c["candidates"] for c in cards))
        self.assertIn("Дүниежүзі тарихы", view["room"]["scope"]["labels"][0])
        self.assertEqual(view["room"]["min_players"], 3)
        with self.assertRaises(Exception):                                          # 1 ойыншымен басталмайды
            run(self.service.start(HOST, view["room"]["room_id"]))
        started = self.seat_and_start(view)
        state = json.loads(self.db.states[started["room"]["room_id"]]["state"])
        term = next(c["text"] for c in state["candidates"] if c["id"] == state["secret"]["term_id"])
        for message in self.db.broadcasts:
            text = json.dumps(message["public"]["public"], ensure_ascii=False)
            self.assertNotIn(term, text)
            self.assertNotIn(state["secret"]["spy"], text)
        self.assert_zero_cost()

    def test_bunker_builds_the_archive_scenario_from_bank_facts(self):
        view = self.create(game="bunker", mode="multi", source="bank", subject_id=WORLD)
        deck = self.scope(view)["cards"][0]
        self.assertEqual(deck["title"], P.ARCHIVE_TITLE)
        self.assertGreaterEqual(len(deck["roles"]), CARD_MIN["bunker"])
        self.assertTrue(all(r["strength"].startswith("Дерек: Хандық қашан") for r in deck["roles"]))
        self.assertTrue(all(r["flaw"] for r in deck["roles"]))
        started = self.seat_and_start(view)
        self.assertEqual(started["public"]["phase"], "pitch")
        self.assert_zero_cost()

    def test_small_bank_is_rejected_with_a_card_message(self):
        self.db.exam_pool = card_rows(WORLD, 20, kinds=3)
        with self.assertRaises(Exception) as err:
            self.create(game="spyfall", mode="multi", source="bank", subject_id=WORLD)
        self.assertIn("элемент жеткіліксіз", str(getattr(err.exception, "message", err.exception)))

    def test_preview_counts_cards_without_llm(self):
        preview = run(self.service.preview(PreviewRequest(game_type="spyfall", source="bank", subject_id=WORLD)))
        self.assertEqual((preview["unit"], preview["ready"], preview["needed"]), ("cards", True, CARD_MIN["spyfall"]))
        free = run(self.service.preview(PreviewRequest(game_type="bunker", source="topic", subject_text="Информатика",
                                                       topic_query="Excel формулалары")))
        self.assertEqual((free["generate"], free["deficit"]), (True, CARD_BATCH["role_card"]))
        self.assert_zero_cost()

    def test_topic_alias_uses_the_bank_then_generation_is_cached(self):
        view = self.create(game="spyfall", mode="multi", source="topic", subject_text="Дүние жүзі тарихы",
                           topic_query="Хандық тақырыбы")
        self.assertGreater(self.scope(view)["from_bank"], 0)
        self.assert_zero_cost()
        first = self.create(game="spyfall", mode="multi", source="topic", subject_text="Информатика",
                            topic_query="Excel формулалары")
        self.assertEqual(self.generator.calls, [CARD_BATCH["term_card"]])            # бір шақыру
        self.assertEqual(self.scope(first)["generated"], CARD_BATCH["term_card"])
        self.create(game="spyfall", mode="multi", source="topic", subject_text="Информатика",
                    topic_query="Excel формулалары")
        self.assertEqual(self.generator.calls, [CARD_BATCH["term_card"]])            # кэш: $0


class CardBuilderTests(unittest.TestCase):
    def test_pure_builders(self):
        concepts = P.exam_concepts(card_rows(WORLD, 60))
        self.assertEqual(len(concepts), 14)
        cards = P.term_cards(concepts, "Дүниежүзі тарихы", random.Random(1))
        self.assertTrue(1 <= len(cards) <= P.CARD_DECKS)
        self.assertTrue(all(c["term"] in c["candidates"] and len(c["candidates"]) <= P.CARD_CANDIDATES for c in cards))
        deck = P.role_deck(concepts, {}, "Дүниежүзі тарихы")
        self.assertEqual(len(deck["roles"]), P.ROLE_CARDS)
        self.assertIn("Дүниежүзі тарихы", deck["text"])
        self.assertEqual(P.strip_paragraph("§12 Абылай хан"), "Абылай хан")
        self.assertIsNone(P.card_from_row("term_card", {"content": {"candidates": []}, "answer_key": {}}))


if __name__ == "__main__":
    unittest.main()
