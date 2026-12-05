import json
import time
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from test_chore_app import App


class FakePlanner:
    def __init__(self):
        self.lock = threading.RLock()
        self.calls = []

    def button_request(self, body):
        self.calls.append(body)
        return {"ok": True, "rooms": list(body["rooms"]), "why": "queued next"}


class VacuumButtonApiTest(unittest.TestCase):
    def setUp(self):
        self.app = App()
        self.planner = FakePlanner()
        self.app.s.VACUUM_PLANNERS = {"upstairs": self.planner}
        self.token = "test-vacuum-button-token"
        self.app.s.VACUUM_BUTTON_TOKEN_FILE = self.app.dir / "vacuum-button.token"
        self.app.s.VACUUM_BUTTON_TOKEN_FILE.write_text(self.token)

    def tearDown(self):
        self.app.close()

    def post(self, body, token=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Vacuum-Button"] = token
        req = urllib.request.Request(self.app.base + "/api/vacuum/button", data=json.dumps(body).encode(),
                                     method="POST", headers=headers)
        try:
            r = urllib.request.urlopen(req, timeout=10)
            return r.status, json.loads(r.read())
        except urllib.error.HTTPError as ex:
            return ex.code, json.loads(ex.read())

    def room_planner(self, floor):
        from test_vacuum_upstairs import Upstairs
        fixture = Upstairs()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        fixture.now[0] = time.time()
        fixture.va.FLOOR = floor
        fixture.va.SEG_ROOMS["Bath"] = ["left", "right"]
        self.app.s.VACUUM_PLANNERS[floor] = fixture.p
        self.app.s.HOUSE["tidy_spaces"] = [
            {"id": name, "name": name, "chores": ["kitchen"] if name in ("left", "right") else []}
            for name in ("left", "right", "hall", "other")]
        return fixture

    def test_map_selection_confirms_one_shared_tile_and_can_recover_after_queue_commit(self):
        fixture = self.room_planner("downstairs")
        before = self.app.s.derive()
        body = {"floor": "downstairs", "gesture": "map_vacant_on", "rooms": ["Bath"],
                "request_id": "tap", "map_room": "other"}
        self.assertEqual(self.post(body, self.token)[0], 400)
        self.assertFalse(fixture.p.room_requests())
        body["map_room"] = "left"
        with patch.object(self.app.s, "append", side_effect=OSError("test storage failure")):
            self.assertEqual(self.post(body, self.token)[0], 503)
        self.assertIn("Bath", fixture.p.room_requests())
        with ThreadPoolExecutor(2) as pool:
            for code, _ in pool.map(lambda _: self.post(body, self.token), range(2)):
                self.assertEqual(code, 200)
        after = self.app.s.derive()
        self.assertEqual(after["tidy_spaces"]["left"]["state"], "tidy")
        self.assertEqual(after["tidy_spaces"]["left"]["tidiness"], "vacuum_ready")
        for other in ("right", "other", "hall"):
            self.assertEqual(after["tidy_spaces"][other], before["tidy_spaces"][other])
        for key in ("balance", "board"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(fixture.p.D["visits"], {})
        events = self.app.s.read_events()
        self.assertEqual([e["spaces"] for e in events], [["left"]])
        # A genuinely new selection of a tile on an already queued segment still confirms that tile.
        code, result = self.post(dict(body, request_id="another-tap", map_room="right"), self.token)
        self.assertEqual((code, result["already"]), (200, ["Bath"]))
        self.assertEqual(self.app.s.derive()["tidy_spaces"]["right"]["state"], "tidy")
        events = self.app.s.read_events()
        del body["map_room"]
        self.assertEqual(self.post(dict(body, gesture="map_vacant_off", request_id="map_vacant_off"),
                                   self.token)[0], 200)
        self.assertEqual(self.app.s.read_events(), events)
        self.assertEqual(self.post(dict(body, gesture="map_now_on", request_id="broad-map-now"),
                                   self.token)[0], 400)
        self.assertEqual(self.app.s.read_events(), events)
        self.assertEqual(self.post(dict(body, gesture="map_now_on", request_id="map_now_on",
                                        map_room="right"), self.token)[0], 200)
        now_events = self.app.s.read_events()
        self.assertEqual(now_events[-1]["spaces"], ["right"])
        self.assertEqual(len(now_events), len(events) + 1)
        self.assertEqual(self.post(dict(body, gesture="map_now_off", request_id="map_now_off"),
                                   self.token)[0], 200)
        self.assertEqual(self.app.s.read_events(), now_events)

    def test_mark_ready_confirms_the_tile_without_a_request_even_under_a_hold(self):
        """The room panel's tidiness slider, middle stop (Ben 12-04): vacuum ready, no request, no robot."""
        fixture = self.room_planner("downstairs")
        fixture.p.operator_hold = "held by hand"
        body = {"floor": "downstairs", "gesture": "mark_ready", "rooms": ["Bath"],
                "request_id": "ready-left", "map_room": "left"}
        for _ in range(2):
            code, result = self.post(body, self.token)
            self.assertEqual((code, result["action"]), (200, "marked_ready"))
        rows = self.app.s.derive()["tidy_spaces"]
        self.assertEqual((rows["left"]["tidiness"], rows["right"]["tidiness"]), ("vacuum_ready", "vacuum_unsafe"))
        self.assertEqual([e["spaces"] for e in self.app.s.read_events()], [["left"]])
        self.assertEqual((fixture.p.room_requests(), fixture.p.D["manual_queue"]), ({}, []))
        self.assertEqual(self.post(dict(body, gesture="map_vacant_on", request_id="held"), self.token)[0], 400)

    def test_each_accepted_physical_selection_confirms_its_segments_once(self):
        fixture = self.room_planner("upstairs")
        body = {"floor": "upstairs", "gesture": "single", "rooms": ["Bath", "Hall"], "request_id": "button"}
        for _ in range(2):
            code, result = self.post(body, self.token)
            self.assertEqual((code, result["action"]), (200, "queued_when_vacant"))
        rows = self.app.s.derive()["tidy_spaces"]
        self.assertEqual({k for k, row in rows.items() if row["state"] == "tidy"}, {"left", "right", "hall"})
        self.assertEqual({k for k, row in rows.items() if row["tidiness"] == "vacuum_ready"},
                         {"left", "right", "hall"})
        self.assertEqual(len(self.app.s.read_events()), 1)
        self.app.s.append({"type": "reopen", "chore": "kitchen", "by": "jordan"})
        fixture.now[0] += 1
        events = self.app.s.read_events()
        code, result = self.post(dict(body, gesture="double", request_id="second-press"), self.token)
        self.assertEqual((code, result["action"]), (200, "clean_now_queued"))
        promoted = self.app.s.read_events()
        self.assertEqual(len(promoted), len(events) + 1)
        self.assertEqual(promoted[-1]["spaces"], ["left", "right", "hall"])
        rows = self.app.s.derive()["tidy_spaces"]
        self.assertEqual({k for k, row in rows.items() if row["tidiness"] == "vacuum_ready"},
                         {"left", "right", "hall"})
        self.assertEqual(self.post(body, self.token)[0], 200)
        fixture.tick()
        self.assertEqual(self.app.s.read_events(), promoted)

    def test_vacuum_ready_never_demotes_a_current_adult_inspection(self):
        self.room_planner("upstairs")
        self.assertEqual(self.app.post("/api/space_tidy", {"space": "left", "tidy": True,
                                                           "by": "jordan"})[0], 200)
        body = {"floor": "upstairs", "gesture": "map_vacant_on", "rooms": ["Bath"],
                "request_id": "after-inspection", "map_room": "left"}
        self.assertEqual(self.post(body, self.token)[0], 200)
        row = self.app.s.derive()["tidy_spaces"]["left"]
        self.assertEqual((row["tidiness"], row["tidiness_rank"]), ("adult_inspected", 2))

    def test_mark_ready_on_a_tidy_tile_refuses_instead_of_a_false_ok(self):
        """ha-3 via ha-ui 20152: Vacuumable on a Tidy tile cannot lower it, so the reply says so."""
        fixture = self.room_planner("upstairs")
        fixture.p.g.update(derive=self.app.s.derive, HOUSE=self.app.s.HOUSE)
        self.assertEqual(self.app.post("/api/space_tidy", {"space": "left", "tidy": True, "by": "jordan"})[0], 200)
        events = self.app.s.read_events()
        body = {"floor": "upstairs", "gesture": "mark_ready", "rooms": ["Bath"], "request_id": "r1", "map_room": "left"}
        code, result = self.post(body, self.token)
        self.assertEqual((code, result["action"]), (400, "already_tidy"))
        self.assertIn("Choose Messy first", result["why"])
        self.assertEqual(self.app.s.read_events(), events)

    def test_named_physical_source_certifies_extra_spaces_in_the_same_receipt(self):
        fixture = self.room_planner("downstairs")
        spaces = self.app.s.HOUSE["tidy_spaces"]
        next(space for space in spaces if space["id"] == "other")["floor"] = "Downstairs"
        next(space for space in spaces if space["id"] == "right")["floor"] = "Upstairs"
        fixture.va.BUTTON_READY_SPACES = {"wall": ["other", "right"]}
        for gesture in ("single", "double", "long"):
            with self.subTest(gesture=gesture):
                fixture.p.D.update(manual_queue=[], button_vacancy_requests={})
                fixture.S(fixture.va.REQUESTS, "[]")
                body = {"floor": "downstairs", "gesture": gesture, "rooms": ["Hall"],
                        "button_source": "wall", "request_id": gesture}
                with patch.object(fixture.p, "long_selection", return_value=(["Hall"], False, [])):
                    # single and long mark, and mark again; only the double press cleans now
                    presses = {"single": (("", "queued_when_vacant"), ("-again", "queued_when_vacant"),
                                          ("-now", "clean_now_queued")),
                               "double": (("", "clean_now_queued"),),
                               "long": (("", "queued_when_vacant"), ("-again", "queued_when_vacant"),
                                        ("-now", "clean_now_queued"))}[gesture]
                    for suffix, action in presses:
                        press = dict(body, request_id=gesture + suffix)
                        if suffix == "-now":
                            press["gesture"] = "double"
                        code, result = self.post(press, self.token)
                        self.assertEqual((code, result["action"], result["rooms"]), (200, action, ["Hall"]))
                        receipt = fixture.p.D["manual_seen"][press["request_id"]]
                        events = [row for row in self.app.s.read_events() if row["request_id"] == press["request_id"]]
                        self.assertEqual([(row["spaces"], row["button_source"], row["ts"]) for row in events],
                                         [(["hall", "other"], "wall", receipt["ts"])])
                        self.assertEqual(set(fixture.p.room_requests()), set() if gesture == "double" else {"Hall"})
                self.assertEqual([item["rooms"] for item in fixture.p.D["manual_queue"]], [["Hall"]])

    def test_source_survives_failed_ledger_append_and_cannot_be_added_on_retry(self):
        fixture = self.room_planner("downstairs")
        self.app.s.HOUSE["tidy_spaces"][-1]["floor"] = "downstairs"
        fixture.va.BUTTON_READY_SPACES = {"wall": ["other"]}
        for original, retry in (("wall", "desk"), ("desk", "wall")):
            with self.subTest(original=original):
                body = {"floor": "downstairs", "gesture": "single", "rooms": ["Hall"],
                        "button_source": original, "request_id": original}
                with patch.object(self.app.s, "append", side_effect=OSError("storage down")):
                    self.assertEqual(self.post(body, self.token)[0], 503)
                fixture.p.D = json.loads(fixture.p.path.read_text())
                with ThreadPoolExecutor(2) as pool:
                    replies = list(pool.map(lambda _: self.post(dict(body, button_source=retry), self.token), range(2)))
                self.assertTrue(all(code == 200 for code, _ in replies))
                events = [ev for ev in self.app.s.read_events() if ev["request_id"] == original]
                self.assertEqual([ev["spaces"] for ev in events], [["hall", "other"] if original == "wall" else ["hall"]])

    def test_map_cancel_maintenance_refusal_and_unconfigured_floor_cannot_add_source_spaces(self):
        fixture = self.room_planner("downstairs")
        self.app.s.HOUSE["tidy_spaces"][-1]["floor"] = "Downstairs"
        fixture.va.BUTTON_READY_SPACES = {"wall": ["other"]}
        cases = [("map_vacant_on", ["Hall"], 200), ("map_vacant_off", ["Hall"], 200),
                 ("map_now_on", ["Hall"], 200), ("map_now_off", ["Hall"], 200),
                 ("maintenance_probe", [], 200), ("single", ["missing"], 400), ("cancel", [], 200),
                 ("summon", [], 400), ("summon", ["Hall"], 400)]      # no service spot is set up in this house
        for gesture, rooms, expected in cases:
            body = {"floor": "downstairs", "gesture": gesture, "request_id": gesture, "rooms": rooms,
                    "button_source": "wall"}
            if gesture in ("map_vacant_on", "map_now_on"):
                body["map_room"] = "hall"
            self.assertEqual(self.post(body, self.token)[0], expected)
        self.assertEqual([ev["spaces"] for ev in self.app.s.read_events()], [["hall"], ["hall"]])
        fixture.p.D["phase"] = "running"
        code, result = self.post({"floor": "downstairs", "gesture": "single", "rooms": ["Hall"],
                                  "button_source": "wall", "request_id": "busy"}, self.token)
        self.assertEqual((code, result["action"]), (200, "cancelled_and_docking"))
        self.room_planner("upstairs")
        self.assertEqual(self.post({"floor": "upstairs", "gesture": "single", "rooms": ["Hall"],
                                    "button_source": "wall", "request_id": "up"}, self.token)[0], 200)
        self.assertEqual([ev["spaces"] for ev in self.app.s.read_events()], [["hall"], ["hall"], ["hall"]])

    def test_internal_contract_routes_to_the_floor_planner(self):
        body = {"floor": "upstairs", "gesture": "map_now_off", "rooms": ["Office"],
                "request_id": "ha-context-1"}
        code, result = self.post(body, self.token)
        self.assertEqual(code, 200)
        self.assertEqual(result, {"ok": True, "rooms": ["Office"], "why": "queued next"})
        self.assertEqual(self.planner.calls, [body])

    def test_contract_rejects_unknown_or_not_yet_started_floor(self):
        code, result = self.post({"floor": "basement"}, self.token)
        self.assertEqual((code, result["ok"]), (400, False))
        code, result = self.post({"floor": "downstairs"}, self.token)
        self.assertEqual((code, result["ok"]), (503, False))

    def test_contract_fails_closed_without_the_shared_header_or_token_file(self):
        body = {"floor": "upstairs", "gesture": "single", "rooms": ["Office"], "request_id": "x"}
        self.assertEqual(self.post(body)[0], 403)
        self.assertEqual(self.post(body, "wrong")[0], 403)
        self.app.s.VACUUM_BUTTON_TOKEN_FILE.unlink()
        self.assertEqual(self.post(body, self.token)[0], 503)
        self.assertEqual(self.planner.calls, [])


if __name__ == "__main__":
    unittest.main()
