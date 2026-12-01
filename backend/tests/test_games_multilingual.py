"""D103, 4-фаза: ойындар kk / ru / en.

* Бөлменің тілі — ашқан адамның тілі (X-Lang). Сұрақ ортақ арнада бәріне бірдей, сол тілде (аудармасы болмаса —
  қазақша). kk бөлмесінде аударма шақыруы жоқ, scope пен сұраулар бұрынғыдай.
* Колоданың жетпейтін аудармалары емтихан сервисінде бір рет жасалады (кэш); ойын емтихан кестелеріне жазбайды.
* Карта ұғымдары мен «Бункер» мәтіндері бөлменің тілінде.
* Ереже қателерінің хабарламасы X-Lang тілінде (code өзгермейді); ұпай, таймер, кезек өзгермейді.
"""

from __future__ import annotations

import json
import random
import re
import unittest
import uuid
from pathlib import Path

from app.games import provider as P
from app.games.dto import ActionRequest, CreateRoomRequest
from app.games.service import GamesService
from app.i18n_messages import localize
from tests.test_games_service import (
    HOST,
    SUBJECT,
    T0,
    FakeDB,
    FakeExaminer,
    FakeGateway,
    FakePool,
    exam_rows,
    examiner_factory,
    run,
)

ROOT = Path(__file__).resolve().parents[2]


class RoomLanguageCase(unittest.TestCase):
    def setUp(self) -> None:
        self.now = T0
        self.db = FakeDB(lambda: self.now)
        self.db.exam_pool = exam_rows(SUBJECT, 60)
        self.examiner = FakeExaminer(self.db)
        self.service = GamesService(FakePool(self.db), gateway=FakeGateway(), clock=lambda: self.now,
                                    rng=random.Random(4), examiner=examiner_factory(self.examiner))

    def create(self, lang="kk", game="baige", mode="solo", topic=None):
        req = CreateRoomRequest(game_type=game, mode=mode, subject_id=SUBJECT, topic_query=topic)
        return run(self.service.create_room(HOST, "student", req, lang))

    def scope(self, view) -> dict:
        return json.loads(self.db.rooms[view["room"]["room_id"]]["scope"])


class RoomLanguageTests(RoomLanguageCase):
    def test_kk_room_of_kazakh_tasks_translates_nothing(self) -> None:
        view = self.create("kk")
        self.assertNotIn("lang", self.scope(view))
        self.assertEqual(view["room"]["lang"], "kk")
        # D104: kk бөлме де тексереді (ru/en-де құрылған тапсырманың қазақшасы керек болуы мүмкін), бірақ қазақ
        # түпнұсқаға ештеңе аударылмайды
        self.assertEqual({lang for _, lang in self.examiner.translated}, {"kk"})
        self.assertEqual(self.db.translations, {})
        self.assertNotIn("examiner_items_lang", self.db.calls)
        self.assertNotIn("examiner_meta_lang", self.db.calls)
        self.assertTrue(view["public"]["question"]["stem"].startswith("Емтихан сұрағы"))

    def test_ru_room_translates_the_deck_once_and_serves_russian(self) -> None:
        view = self.create("ru")
        scope = self.scope(view)
        self.assertEqual((scope["lang"], view["room"]["lang"]), ("ru", "ru"))
        ids, lang = self.examiner.translated[0]
        self.assertEqual((lang, ids), ("ru", [d["id"] for d in scope["deck"]]))     # бір пакет — колода
        self.assertTrue(view["public"]["question"]["stem"].startswith("RU сұрақ"))
        self.assertTrue(all(label.startswith("RU ") for label in scope["labels"]))   # аймақтар — аударылған дәуір
        # Кілт пен ұпай өзгермейді: нұсқа id-лері бірдей.
        room_id, qid = view["room"]["room_id"], view["public"]["question"]["qid"]
        run(self.service.act(HOST, room_id, ActionRequest(client_request_id=uuid.uuid4(), type="answer", option="b")))
        self.assertIn((HOST, qid, True), self.db.answers)

    def test_untranslated_question_falls_back_to_kazakh(self) -> None:
        async def no_translation(ids, lang):
            return 0

        self.examiner.ensure_translations = no_translation
        view = self.create("en")
        self.assertTrue(view["public"]["question"]["stem"].startswith("Емтихан сұрағы"))
        self.assertEqual(view["room"]["lang"], "en")

    def test_bunker_texts_and_terms_follow_the_room_language(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 80, eras=("Ежелгі дәуір", "Орта ғасырлар"))
        for i, row in enumerate(self.db.exam_pool):
            row["subtopic"] = f"Хандық тақырыбы {i % 14}"
        view = self.create("en", game="bunker", mode="multi")
        deck = self.scope(view)["cards"][0]
        self.assertEqual(deck["title"], "Disaster in the history archive")
        self.assertTrue(all(role["title"].startswith("EN ") for role in deck["roles"]))
        self.assertTrue(all(role["strength"].startswith(("Fact: ", "A topic backed")) for role in deck["roles"]))
        reps, lang = self.examiner.translated[0]
        self.assertEqual(lang, "en")
        self.assertLessEqual(len(reps), P.CARD_TRANSLATE_MAX)                       # тек ұғым өкілдері

    def test_region_labels(self) -> None:
        rows = [{"era": "", "subtopic": None}] * 3
        self.assertEqual(P.regions(rows, lang="en")[1], ["General"])
        self.assertEqual(P.regions(rows)[1], ["Жалпы"])


class MessageCatalogTests(unittest.TestCase):
    """Ойын коды жазатын әр тұрақты хабарламаның ru/en аудармасы бар (f-жолдар үлгі арқылы тексеріледі)."""

    PLAIN = re.compile(r'(?:GameRuleError|GamesError|forbidden)\((?:\d+,\s*)?(?:"[A-Z_]+",\s*)?"([^"{}]+)"\s*[,)]')

    def test_every_static_game_message_has_ru_and_en(self) -> None:
        missing = []
        for path in (ROOT / "backend" / "app" / "games").rglob("*.py"):
            for message in self.PLAIN.findall(path.read_text(encoding="utf-8")):
                if not re.search(r"[Ѐ-ӿ]", message):
                    continue   # код (FORBIDDEN, …), хабарлама емес
                for lang in ("ru", "en"):
                    if localize(message, lang) == message:
                        missing.append((path.name, lang, message))
        self.assertEqual(missing, [])

    def test_templates(self) -> None:
        self.assertEqual(localize("Бұл ойынға 3–6 ойыншы керек.", "en"), "This game needs 3–6 players.")
        self.assertEqual(localize("Ставка 10–500 аралығында болуы керек.", "ru"), "Ставка должна быть от 10 до 500.")
        message = ("Бұл таңдауда ойынға сұрақ жеткіліксіз: 4 / 10. Тақырыпты басқаша жазып көріңіз немесе бос "
                   "қалдырып, бүкіл пәннен ойнаңыз.")
        self.assertTrue(localize(message, "en").startswith("Not enough questions for this game: 4 / 10."))
        self.assertEqual(localize(message, "kk"), message)


class BridgeMigrationTests(unittest.TestCase):
    def test_lang_bridge_is_read_only_definer_for_games_svc(self) -> None:
        sql = (ROOT / "supabase" / "migrations" / "20261201090100_games_bridge_lang.sql").read_text(encoding="utf-8")
        head, body = sql.split("$$")[0], sql.split("$$")[1]
        self.assertIn("security definer", head)
        self.assertIn("set search_path = ''", head)
        self.assertNotRegex(body, r"\b(insert|update|delete)\b")
        self.assertIn("grant execute on function games.examiner_mcq_items(uuid[], text) to games_svc;", sql)
        self.assertRegex(sql, r"revoke all on function games\.examiner_mcq_items\(uuid\[\], text\) from public, anon, "
                              r"authenticated")


if __name__ == "__main__":
    unittest.main()
