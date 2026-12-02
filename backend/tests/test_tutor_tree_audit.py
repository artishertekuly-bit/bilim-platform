"""D105: Supabase-тегі оқушы ағашын қазіргі ережелермен тексеру (tree_audit) және графтағы жалпы түйіндер."""

from __future__ import annotations

import unittest

from app.tutor import tree_audit as T
from app.tutor.nodes import ChunkPosition, Entity, build_drafts

DESC = "1465 ж. Керей мен Жәнібек құрған хандық"


def row(node_id: int, name: str = "Қазақ хандығы", learnable: bool = True, desc: str = DESC) -> T.TreeRow:
    return T.TreeRow("s1", node_id, name, learnable, desc)


class ClassifyTests(unittest.TestCase):
    def test_rules(self) -> None:
        rich = T.FocalTurn("s1", 1, "Қазақ хандығын 1465 жылы Керей мен Жәнібек құрды, бұл алғашқы хандық.")
        thin = T.FocalTurn("s1", 1, "Бұл туралы әңгімелесейік.")
        claim = T.FocalTurn("s1", 1, "Жарайсың.", evidence_mode="ACTIVE_CLAIM", arg_depth="FULL")
        misc = T.FocalTurn("s1", 1, "Олай емес.", error_type="MISC")
        self.assertEqual(T.classify(row(1), [rich]), T.KEEP)
        self.assertEqual(T.classify(row(1), [thin, rich]), T.KEEP)           # бір жолы жеткілікті түсіндірілген
        self.assertEqual(T.classify(row(1), [thin]), T.THIN_EXPOSURE)
        self.assertEqual(T.classify(row(1), [thin, claim]), T.KEEP)          # оқушының өз дәлелі
        self.assertEqual(T.classify(row(1), [thin, misc]), T.KEEP)           # оқушының қатесі де дерек
        self.assertEqual(T.classify(row(1), []), T.BRIDGE_ONLY)              # ешқашан фокус болмаған
        self.assertEqual(T.classify(row(8, "Тарих"), [rich]), T.NOT_LEARNABLE)
        self.assertEqual(T.classify(row(9, learnable=False), [rich]), T.NOT_LEARNABLE)

    def test_audit_groups_by_student_and_node(self) -> None:
        rows = [row(1), row(2, "Ақ Орда"), T.TreeRow("s2", 1, "Қазақ хандығы", True, DESC)]
        turns = [T.FocalTurn("s1", 1, "Керей мен Жәнібек 1465 жылы хандық құрды.")]   # s2-нікі емес
        result = T.audit(rows, turns)
        self.assertEqual([r.node_id for r in result[T.KEEP]], [1])
        self.assertEqual(sorted((r.student_id, r.node_id) for r in result[T.BRIDGE_ONLY]), [("s1", 2), ("s2", 1)])
        summary = T.report(result, [(8, "Тарих")])
        self.assertEqual((summary["bridge_only"], summary["students_affected"], summary["generic_learnable_nodes"]),
                         (2, 2, 1))


class GraphBuildTests(unittest.TestCase):
    def test_generic_names_are_not_learnable_nodes(self) -> None:
        pos = {"c1": ChunkPosition("c1", "kazakh6.md", 6, "12", "kazakh6.md#§12", 1)}
        drafts = {d.canonical_name: d for d in build_drafts([
            Entity("Тарих", "concept", "Өткен оқиғалар туралы ғылым", ("c1",)),
            Entity("Сурет", "artifact", "Оқулықтағы сурет", ("c1",)),
            Entity("Шыңғысхан", "person", "Моңғол әміршісі", ("c1",)),
        ], pos)}
        self.assertFalse(drafts["Тарих"].is_learnable)
        self.assertFalse(drafts["Сурет"].is_learnable)
        self.assertTrue(drafts["Шыңғысхан"].is_learnable)


if __name__ == "__main__":
    unittest.main()
