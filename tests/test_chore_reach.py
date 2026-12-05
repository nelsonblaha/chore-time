"""Ben 12-05: an overdue chore spreads through the house one doorway per 15 days, and a screen shows it only in reach."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import house_tasks as ht  # noqa: E402

DAY = 86400.0
NOW = 1_800_000_000.0


class ReachTest(unittest.TestCase):
    def setUp(self):
        graph = {"aliases": {"breakfast": "kitchen"},
                 "floors": {r: "x" for r in ("upstairs_hall", "stairs", "stairs_down", "downstairs_hall", "office",
                                             "office_closet", "travel_closet", "kitchen", "breakfast", "basement")},
                 "passages": [{"a": "upstairs_hall", "b": "stairs"}, {"a": "stairs", "b": "stairs_down"},
                              {"a": "stairs_down", "b": "downstairs_hall"}, {"a": "office", "b": "upstairs_hall"},
                              {"a": "office", "b": "office_closet"}, {"a": "travel_closet", "b": "upstairs_hall"},
                              {"a": "kitchen", "b": "downstairs_hall"}, {"a": "breakfast", "b": "kitchen"},
                              {"a": "basement", "b": "downstairs_hall"}]}
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(graph, f)
        f.close()
        self.addCleanup(os.unlink, f.name)
        self.graph = ht.room_graph(f.name)
        self.prox = {"step_days": 15, "room_ids": {"Game Room": "basement"},
                     "start_rooms": {"chore:23": ["upstairs_hall", "downstairs_hall", "stairs", "stairs_down"]}}

    def chore(self, cid, days_overdue, rooms=()):
        return {"kind": "chore", "id": cid, "due": NOW - days_overdue * DAY, "overdue": days_overdue > 0,
                "rooms": list(rooms)}

    def test_ac_filters_reach_the_office_after_one_step_and_its_closet_after_two(self):
        ok = lambda days, room: ht.in_reach(self.chore(23, days), room, self.graph, self.prox, NOW)
        self.assertTrue(ok(1, "upstairs_hall"))
        self.assertFalse(ok(14.9, "office"))
        self.assertTrue(ok(15, "office"))                   # Ben 12-05: one ring per 15 days
        self.assertFalse(ok(29, "office_closet"))
        self.assertTrue(ok(30, "office_closet"))

    def test_default_start_rooms_are_grocys_with_names_mapped(self):
        fridge = self.chore(58, 2, ["Kitchen"])
        self.assertTrue(ht.in_reach(fridge, "breakfast", self.graph, self.prox, NOW))   # alias of the kitchen
        self.assertFalse(ht.in_reach(fridge, "office", self.graph, self.prox, NOW))
        extinguishers = self.chore(34, 0, ["Game Room"])
        self.assertTrue(ht.in_reach(extinguishers, "basement", self.graph, self.prox, NOW))

    def test_unmapped_chores_tasks_and_a_missing_graph_are_not_gated(self):
        self.assertTrue(ht.in_reach(self.chore(57, 1, []), "office", self.graph, self.prox, NOW))
        self.assertTrue(ht.in_reach(self.chore(26, 1, ["Water Softener Closet"]), "office", self.graph, self.prox, NOW))
        task = {"kind": "task", "id": 9, "due": None, "rooms": ["Kitchen"]}
        self.assertTrue(ht.in_reach(task, "office", self.graph, self.prox, NOW))
        self.assertTrue(ht.in_reach(self.chore(58, 1, ["Kitchen"]), "office", None, self.prox, NOW))


if __name__ == "__main__":
    unittest.main()
