"""Untidy rooms are never cleaned automatically and never crossed on the way to another room.

A floor shaped like a real one: the dock sits in a back hall whose only way out is the kitchen; the kitchen's native
robot area also covers the breakfast nook; one corridor area covers two hall tiles; two loops let the robot pick its
own way; a den is reached only through the great room, behind a monitored door.

    python3 -m unittest discover -s tests -v        (from the repo root)
"""
import copy
import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from test_chore_app import iso  # noqa: E402
from tidy_spaces import space_states  # noqa: E402

OCC = "sensor.room_occupancy"
DOOR = "binary_sensor.den_door"
TILES = ["back_hall", "kitchen", "breakfast", "dining", "hall_a", "hall_b", "family", "great", "den"]
TRACKED = [t for t in TILES if t != "breakfast"]          # the tracker folds the breakfast nook into the kitchen
LINKS = [("Back Hall", "back_hall", "Kitchen", "kitchen", None),
         ("Kitchen", "kitchen", "Dining", "dining", None),
         ("Kitchen", "kitchen", "Corridor", "hall_a", None),
         ("Dining", "dining", "Corridor", "hall_b", None),
         ("Corridor", "hall_a", "Family", "family", None),
         ("Corridor", "hall_b", "Great", "great", None),
         ("Family", "family", "Great", "great", None),
         ("Great", "great", "Den", "den", DOOR)]


def specs():
    rooms = {"Back Hall": ["back_hall"], "Kitchen": ["kitchen"], "Dining": ["dining"], "Corridor": ["hall_a", "hall_b"],
             "Family": ["family"], "Great": ["great"], "Den": ["den"]}
    out = {seg: {"complete": True, "rooms": r, "passages": []} for seg, r in rooms.items()}
    for a, ra, b, rb, contact in LINKS:
        for src, sroom, dest, droom in ((a, ra, b, rb), (b, rb, a, ra)):
            out[src]["passages"].append({"room": droom, "openings": [{"from_room": sroom, "contact": contact}]})
    return out


DOWN = {
    "name": "Downstairs autopilot", "vacuum": "vacuum.dn", "room_sensor": "sensor.dn_room", "battery": "sensor.dn_battery",
    "error": "sensor.dn_error", "cleaning": "binary_sensor.dn_cleaning", "mode_select": "select.dn_mode",
    "enable": "input_boolean.dn_autopilot", "active": "input_boolean.dn_autopilot_active", "map_flag": 0,
    "room_requests": "input_text.dn_requests", "publish": "sensor.dn_autopilot", "log_src": "vac_dn", "tvs": [],
    "smart_mode": "always", "untidy_blocks": True, "dock_segment": "Back Hall",
    "explore": {"school_from_h": 15, "free_from_h": 9, "until_h": 19},
    "segments": {"Back Hall": {"rooms": ["back_hall"]}, "Kitchen": {"rooms": ["kitchen", "breakfast"], "mop": True},
                 "Dining": {"rooms": ["dining"]}, "Corridor": {"rooms": ["hall_a", "hall_b"]},
                 "Family": {"rooms": ["family"]}, "Great": {"rooms": ["great"]},
                 "Den": {"rooms": ["den"], "access_through": ["Great"]}},
    "occupancy": {"sensor": OCC, "floor": "downstairs", "request_clearance": specs()},
}
SPACES = [{"id": t, "name": t.replace("_", " ").title(), "map_rooms": [t], "chores": [], "cooldown_h": 72} for t in TILES]
EVERYWHERE = ["Back Hall", "Kitchen", "Dining", "Corridor", "Family", "Great", "Den"]


def load_copy():
    spec = importlib.util.spec_from_file_location("vacuum_auto_test_routes", REPO / "vacuum_auto.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Routes(unittest.TestCase):
    def setUp(self):
        self.va = load_copy()
        self.va.configure(copy.deepcopy(DOWN))
        self.now = [datetime(2026, 11, 18, 10, 0).timestamp()]
        self.va.time = type("T", (), {"time": staticmethod(lambda: self.now[0]), "sleep": staticmethod(lambda s: None)})
        self.H, self.calls, self.posts, self.events = {}, [], [], []
        self.tidy = {t: {"state": "tidy"} for t in TILES}
        for e, v in (("vacuum.dn", "docked"), ("sensor.dn_room", "Back Hall"), ("binary_sensor.dn_cleaning", "off"),
                     ("sensor.dn_battery", "100"), ("sensor.dn_error", "none"), ("select.dn_mode", "vacuum"),
                     ("input_boolean.dn_autopilot", "on"), (DOOR, "on")):
            self.S(e, v)
        self.occ({})
        self.tmp = Path(tempfile.mkdtemp())
        house = {"tidy_spaces": SPACES, "dn": DOWN}
        g = {"DATA": self.tmp, "ilog": lambda r: None,
             "ha_get": lambda e, t: self.H.get(e, {"state": "unavailable", "attributes": {}}),
             "ha_call": lambda svc, d, t: self.calls.append((svc, d)), "ha_post_state": lambda *a: self.posts.append(a),
             "derive": self.derive, "TVS": {}, "tv_status": lambda t, k: ("off", 0), "ADULTS": {}, "HOUSE": house,
             "ha_token": lambda: "x", "adult_home": lambda who, tok: False}
        p = self.va.Pilot.__new__(self.va.Pilot)
        p.g, p.path, p.tok, p.last_pub = g, self.tmp / "v.json", "x", None
        p.D = {"visits": {}, "phase": "idle", "runs": []}
        p.lock = threading.RLock()
        self.p = p

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def derive(self):
        tidy = space_states(SPACES, {}, {}, {}, self.events, self.now[0]) if self.events else self.tidy
        return {"board": {}, "active": {}, "paused": {}, "tidy_spaces": tidy}

    def S(self, e, st, ago=0, **attrs):
        self.H[e] = {"state": st, "attributes": attrs, "last_changed": iso(self.now[0] - ago)}

    def route_evidence(self, room, source="position", robot="paused", confidence=1.0, age=0, ttl=60):
        self.S("sensor.dn_room_live", room, source=source, robot=robot, confidence=confidence,
               observed_at=self.now[0] - age if source != "unknown" else None,
               expires_at=self.now[0] + ttl if source != "unknown" else None)

    def occ(self, who, doors=None):
        rooms = {r: {"state": who.get(r, "clear"), "people": ["X"] if who.get(r) else [],
                     "since": self.now[0] - (120 if who.get(r) else 3600)} for r in TRACKED}
        self.S(OCC, "ok", valid_until=self.now[0] + 90, roster_complete=True, door_contacts=doors or {},
               floors={"downstairs": {"state": "occupied" if who else "vacant", "rooms": TRACKED}}, rooms=rooms)

    def untidy(self, *tiles):
        for t in tiles:
            self.tidy[t] = {"state": "untidy"}

    def tick(self, dt=30):
        self.now[0] += dt
        self.H[OCC]["attributes"]["valid_until"] = self.now[0] + 90
        self.calls.clear()
        self.p.tick()
        return self.calls

    def run_until_start(self):
        for _ in range(45):
            s = [c for c in self.tick() if c[0] == "script.vacuum_clean_rooms"]
            if s:
                return s[0][1]
        return None

    def st(self):
        return self.p.segment_status()

    def pub(self):
        """The newest autopilot sensor post (other sensors post in between; an unchanged sensor is not re-sent)."""
        return [p_ for p_ in self.posts if p_[0] == self.va.PUBLISH][-1]

    def faults(self):
        return {f["segment"]: f for f in self.p.route_faults(self.st())}

    def test_the_sensor_carries_only_the_room_fields_the_floorplan_reads(self):
        # ha-5 21953 / ha-ui 22222: the full rows put upstairs at 18.5 KB, over the recorder's 16 KiB
        self.untidy(*TILES)
        self.run_until_start()
        rows = self.pub()[2]["segments"]
        self.assertTrue(rows)
        for row in rows.values():
            self.assertLessEqual(set(row), self.va.PUBLISHED_SEGMENT_FIELDS)
            self.assertIn("summary", row)
        self.assertIn("access", next(iter(self.st().values())))             # the planner itself keeps the full row

    # --- automatic runs -------------------------------------------------------------------------------------------
    def test_a_floor_whose_rooms_all_read_untidy_starts_nothing_even_with_unfinished_work(self):
        # the morning of the jam: every robot area mapped to untidy rooms, all six carried as unfinished
        self.untidy(*TILES)
        self.p.D["incomplete"] = list(EVERYWHERE)
        self.assertIsNone(self.run_until_start())
        st = self.st()
        self.assertFalse(any(row["eligible"] for row in st.values()))
        self.assertFalse(any(row.get("explore") for row in st.values()))       # no tidiness probe either
        self.assertEqual(self.faults(), {})                                    # nothing is proven tidy
        self.assertIn("nothing due", self.pub()[2]["why"])

    def test_an_untidy_dock_room_holds_the_whole_floor_with_no_exemption(self):
        self.untidy("back_hall")
        self.p.D["incomplete"] = list(EVERYWHERE)
        self.assertIsNone(self.run_until_start())
        st = self.st()
        self.assertEqual(st["Back Hall"]["block_kind"], "untidy")
        for seg in EVERYWHERE[1:]:
            self.assertEqual(st[seg]["route"]["reason"], "dirty_path_unavoidable", seg)
            self.assertFalse(st[seg]["eligible"])
        self.assertEqual(st["Great"]["why"], "every way from Back Hall crosses Back Hall (messy)")
        self.assertIn("Great", self.p.room_holds(["Great"], explicit=True))
        self.assertFalse(self.p.room_holds(["Back Hall"], explicit=True))      # its own explicit clean still can
        self.tidy["back_hall"] = {"state": "tidy"}
        self.assertEqual(sorted(self.run_until_start()["rooms"]), sorted(EVERYWHERE))

    def test_an_automatic_run_takes_only_rooms_every_way_to_which_is_clean(self):
        self.untidy("family")
        self.p.D["incomplete"] = list(EVERYWHERE)
        launch = self.run_until_start()
        # Great and the den behind it have a clean way (corridor), but the robot could choose the family room
        self.assertEqual(sorted(launch["rooms"]), ["Back Hall", "Corridor", "Dining", "Kitchen"])
        row = self.st()["Great"]
        self.assertEqual(row["route"]["reason"], "unsteerable_route_risk")
        self.assertEqual(row["why"], "the robot could go from Back Hall through Family (messy); "
                                     "it can't be kept to the clean way")

    def test_an_untidy_dead_end_no_way_runs_through_does_not_matter(self):
        self.untidy("den")
        st = self.st()
        self.assertEqual(st["Den"]["block_kind"], "untidy")
        self.assertTrue(all(st[seg]["eligible"] or st[seg]["route"] is None for seg in EVERYWHERE[:-1]))
        self.assertEqual(sorted(self.run_until_start()["rooms"]), sorted(EVERYWHERE[:-1]))

    # --- the standing fault ----------------------------------------------------------------------------------------
    def test_a_tidy_room_behind_an_untidy_path_is_a_standing_fault_whatever_the_robot_is_doing(self):
        self.untidy("family")
        for seg in EVERYWHERE:
            self.p.D["visits"][seg] = self.now[0]                              # nothing due
        self.S("input_boolean.dn_autopilot", "off")                            # switched off
        self.occ({"kitchen": "occupied"})                                       # somebody home
        self.S("sensor.dn_error", "main_brush_jammed")
        self.S("vacuum.dn", "idle")
        self.tick()
        published = {f["segment"]: f for f in self.pub()[2]["route_faults"]}
        self.assertEqual(sorted(published), ["Den", "Great"])
        self.assertEqual(published["Great"], {
            "segment": "Great", "spaces": ["great"], "names": ["Great"], "dock": "Back Hall",
            "reason": "unsteerable_route_risk",
            "blockers": [{"segment": "Family", "spaces": ["family"], "names": ["Family"], "unavoidable": False}],
            "why": "the robot could go from Back Hall through Family (messy); it can't be kept to the clean way"})
        self.tidy["family"] = {"state": "tidy"}                                # clears as soon as that changes
        self.tick()
        self.assertEqual(self.pub()[2]["route_faults"], [])

    def test_an_unavoidable_dirty_path_is_told_apart_from_an_unsteerable_risk(self):
        self.untidy("kitchen")
        f = self.faults()
        self.assertEqual(f["Great"]["reason"], "dirty_path_unavoidable")
        self.assertEqual(f["Great"]["blockers"], [{"segment": "Kitchen", "spaces": ["kitchen"], "names": ["Kitchen"], "unavoidable": True}])
        self.assertNotIn("Kitchen", f)                                         # an untidy target is not this fault
        self.tidy["kitchen"] = {"state": "tidy"}
        self.untidy("hall_b")                     # one tile of the corridor area: the robot crosses the area as a whole
        f = self.faults()
        self.assertEqual(f["Great"]["reason"], "dirty_path_unavoidable")       # every way runs through the corridor
        self.assertEqual(f["Great"]["blockers"], [{"segment": "Corridor", "spaces": ["hall_b"], "names": ["Hall B"], "unavoidable": True}])
        self.assertEqual(f["Dining"]["reason"], "unsteerable_route_risk")       # kitchen-dining is clean, but not the
                                                                                # only way the robot could take

    def test_only_the_untidy_tile_of_a_mixed_robot_area_is_named(self):
        self.untidy("breakfast")
        st = self.st()
        self.assertEqual(st["Kitchen"]["untidy_spaces"], ["breakfast"])        # the area's own clean waits: one pass
        self.assertEqual(st["Kitchen"]["tidy"], "untidy")                      # covers every tile in it
        f = self.faults()
        self.assertEqual(f["Dining"]["blockers"], [{"segment": "Kitchen", "spaces": ["breakfast"], "names": ["Breakfast"], "unavoidable": True}])
        self.assertEqual(f["Dining"]["why"], "every way from Back Hall crosses Kitchen (Breakfast messy)")

    def test_blockers_say_which_rooms_every_way_crosses_and_which_only_some_ways_do(self):
        self.untidy("back_hall", "family", "dining")
        self.tidy["back_hall"] = {"state": "tidy"}
        self.untidy("hall_a")                                 # corridor: on every way to Great; Family/Dining on some
        f = self.faults()["Great"]
        self.assertEqual(f["reason"], "dirty_path_unavoidable")
        self.assertEqual([(b["segment"], b["unavoidable"]) for b in f["blockers"]],
                         [("Dining", False), ("Corridor", True), ("Family", False)])
        self.assertEqual(f["why"], "every way from Back Hall crosses Corridor (Hall A messy); other ways also "
                                   "cross Dining (messy), Family (messy)")
        self.tidy.update(hall_a={"state": "tidy"}, dining={"state": "tidy"})
        f = self.faults()["Great"]                            # the corridor way is clean; Family's is not
        self.assertEqual(f["reason"], "unsteerable_route_risk")
        self.assertEqual(f["blockers"], [{"segment": "Family", "spaces": ["family"], "names": ["Family"], "unavoidable": False}])

    def test_faults_carry_the_houses_own_names_for_target_and_blocker_tiles(self):
        spaces = self.p.g["HOUSE"]["tidy_spaces"] = copy.deepcopy(SPACES)
        for sp in spaces:
            sp["name"] = {"family": "Garden Room", "great": "Big Room", "breakfast": "Nook"}.get(sp["id"], sp["name"])
        self.untidy("family", "breakfast")
        f = self.faults()
        self.assertEqual(f["Great"]["names"], ["Big Room"])                    # not the robot's or an area's name
        self.assertEqual([b["names"] for b in f["Great"]["blockers"]], [["Nook"], ["Garden Room"]])

    def test_a_mixed_area_is_proven_tidy_only_when_every_tile_is(self):
        self.untidy("kitchen")
        self.tidy["hall_b"] = {"state": "unknown"}
        f = self.faults()
        self.assertNotIn("Corridor", f)                                        # one tile unknown: not proven tidy
        self.assertIn("Dining", f)

    def test_unknown_cleanliness_or_an_untidy_target_raise_no_fault(self):
        self.untidy("kitchen", "great")
        self.tidy["family"] = {"state": "unknown"}
        f = self.faults()
        self.assertNotIn("Great", f)
        self.assertNotIn("Family", f)
        self.assertIn("Dining", f)

    def test_a_positively_shut_door_alone_is_no_untidy_path_fault(self):
        self.untidy("great")
        trusted = {DOOR: {"rooms": ["great", "den"], "state": "off", "trusted_closed": True}}
        self.S(DOOR, "off")
        self.occ({}, doors=trusted)
        row = self.st()["Den"]
        self.assertEqual(row["block_kind"], "transit")                         # still held behind its declared route
        self.assertEqual(row["route"], {"reason": "no_passable_route", "blockers": []})
        self.assertNotIn("Den", self.faults())                                 # tidying the way would not open it
        for state, ev in (("off", {DOOR: dict(trusted[DOOR], trusted_closed=False)}), ("off", {}),
                          ("unavailable", {}), ("on", {})):
            self.S(DOOR, state)                                                # unvouched or open: a way through
            self.occ({}, doors=ev)
            self.assertEqual(self.faults()["Den"]["reason"], "dirty_path_unavoidable", (state, ev))

    # --- explicit requests and floor-plan readiness ----------------------------------------------------------------
    def test_explicit_clean_now_overrides_only_its_own_untidiness(self):
        self.untidy("great")
        self.p.D["manual_queue"] = [{"id": "m1", "gesture": "map_now_on", "source": "map", "rooms": ["Great"],
                                     "created": self.now[0], "attempts": 0, "next_attempt": 0}]
        self.assertIsNone(self.p.manual_wait("docked", "off", self.now[0]))
        self.untidy("family")
        self.assertIn("Family", self.p.manual_wait("docked", "off", self.now[0]))

    def test_floor_plan_mark_tidy_and_clean_when_vacant_readiness_release_only_their_room(self):
        t0 = self.now[0]
        self.events = [{"type": "space_tidy", "space": t, "tidy": False, "by": "grown-up", "ts": t0 - 600}
                       for t in TILES]
        self.events += [{"type": "space_tidy", "space": t, "tidy": True, "by": "grown-up", "ts": t0 - 300}
                        for t in ("back_hall", "kitchen", "breakfast", "hall_a", "hall_b")]
        st = self.st()
        self.assertTrue(st["Kitchen"]["eligible"])                             # Mark tidy on both tiles, clean way
        self.assertEqual(st["Corridor"]["route"]["reason"], "unsteerable_route_risk")    # could go via Dining
        self.assertEqual(st["Great"]["block_kind"], "transit")                 # untidy itself and behind Family
        # Clean when vacant on Great: the press confirms Great ready for its cooldown, nothing on the way
        self.events.append({"type": "vacuum_ready", "floor": "downstairs", "request_id": "r1", "spaces": ["great"],
                            "ts": t0})
        self.S("input_text.dn_requests", json.dumps({"Great": t0}))
        row = self.st()["Great"]
        self.assertEqual(row["tidy"], "tidy")
        self.assertEqual(row["route"]["reason"], "unsteerable_route_risk")     # Family and Dining still untidy
        self.assertFalse(row["eligible"])
        self.events.append({"type": "space_tidy", "space": "family", "tidy": True, "by": "grown-up", "ts": t0 + 1})
        self.events.append({"type": "space_tidy", "space": "dining", "tidy": True, "by": "grown-up", "ts": t0 + 1})
        self.assertTrue(self.st()["Great"]["eligible"])
        self.now[0] = t0 + 73 * 3600                                           # the readiness lapses with its cooldown
        self.events = [e for e in self.events if e.get("space") != "back_hall"] + [
            {"type": "space_tidy", "space": t, "tidy": True, "by": "grown-up", "ts": self.now[0] - 60}
            for t in TILES if t != "great"]
        row = self.st()["Great"]
        self.assertEqual(row["block_kind"], "untidy")
        self.assertFalse(row["eligible"])

    # --- batches, groups and resume --------------------------------------------------------------------------------
    def test_rooms_sent_together_are_split_when_a_way_between_them_crosses_a_held_room(self):
        self.untidy("family")
        groups = self.p.split_unsafe_groups([{"mode": "smart_mode", "rooms": ["Dining", "Great"]}])
        self.assertEqual(groups, [{"mode": "smart_mode", "rooms": ["Dining"]}, {"mode": "smart_mode", "rooms": ["Great"]}])
        kept = [{"mode": "smart_mode", "rooms": ["Kitchen", "Dining", "Corridor"]}]
        self.assertEqual(self.p.split_unsafe_groups(copy.deepcopy(kept)), kept)

    def test_an_explicit_untidy_target_is_not_crossed_on_the_way_between_other_rooms(self):
        self.untidy("hall_a", "hall_b")                                        # Corridor explicitly asked for
        groups = self.p.split_unsafe_groups([{"mode": "smart_mode", "rooms": ["Corridor", "Kitchen", "Great"]}])
        self.assertEqual([g["rooms"] for g in groups], [["Corridor"], ["Kitchen"], ["Great"]])

    def test_the_next_group_and_a_paused_resume_recheck_the_way(self):
        self.p.D.update(phase="between", run_kind="auto", gi=0, between_since=self.now[0], run_started=self.now[0] - 300,
                        groups=[{"mode": "smart_mode", "rooms": ["Kitchen"]}, {"mode": "smart_mode", "rooms": ["Great"]}],
                        pauses=[], saved={})
        self.untidy("family")
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick(301)])
        self.assertIn("next group waiting", self.pub()[2]["why"])
        self.p.D.update(phase="resuming", gi=1, paused_at=self.now[0] - 60, resume_at=self.now[0] - 40)
        self.S("vacuum.dn", "paused")
        self.assertNotIn("vacuum.send_command", [svc for svc, _ in self.tick()])
        self.assertEqual(self.p.D["phase"], "paused")

    def test_a_stopped_only_route_location_gets_one_resume_not_an_endless_loop_even_after_restart(self):
        """Replay Dec 1: moving=unknown, paused=position; the old loop resumed eighteen times."""
        self.va.ROUTE_EVIDENCE_SENSOR = "sensor.dn_room_live"
        self.va.ROUTE_RESUME_LIMIT = 1
        self.va.ROUTE_STABLE_S = 60
        requests = json.dumps({"Kitchen": self.now[0] - 300, "Family": self.now[0] - 200})
        self.S("input_text.dn_requests", requests)
        self.p.D.update(phase="running", run_kind="request", gi=0, paused_at=0, run_started=self.now[0] - 60,
                        group_started=self.now[0] - 60, groups=[{"mode": "smart_mode", "rooms": ["Kitchen"]}],
                        pauses=[], saved={}, route_resume_failures=0, route_resume_failure_reason=None)
        self.S("vacuum.dn", "cleaning")
        self.S("binary_sensor.dn_cleaning", "on")
        self.S("sensor.dn_room", "unknown")
        self.route_evidence("unknown", source="unknown", robot="cleaning", confidence=None)
        self.assertIn("vacuum.pause", [svc for svc, _ in self.tick(2)])
        self.assertEqual(self.p.D["phase"], "paused")

        # The robot's position appears only after it stops.  It may earn one cautious resume.
        self.S("vacuum.dn", "paused")
        self.S("sensor.dn_room", "Back Hall")
        self.route_evidence("Dining", robot="paused")
        first = self.tick(self.va.RESUME_QUIET_S + 1)
        self.assertIn("vacuum.send_command", [svc for svc, _ in first])
        self.assertEqual(self.p.D["phase"], "resuming")

        # Motion loses both room sources again: pause, remember the failed attempt durably.
        self.S("vacuum.dn", "cleaning")
        self.S("sensor.dn_room", "unknown")
        self.route_evidence("unknown", source="unknown", robot="cleaning", confidence=None)
        self.assertIn("vacuum.pause", [svc for svc, _ in self.tick(2)])
        self.assertEqual(self.p.D["route_resume_failures"], 1)
        saved = json.loads(self.p.path.read_text())
        self.assertEqual(saved["route_resume_failure_reason"], "request_route_unknown")

        # A process restart reloads the same cap.  Stopped-only evidence cannot trigger another resume.
        restarted = self.va.Pilot.__new__(self.va.Pilot)
        restarted.g, restarted.path, restarted.tok = self.p.g, self.p.path, self.p.tok
        restarted.last_pub, restarted.last_pause_pub, restarted.lock = None, None, threading.RLock()
        restarted.D = saved
        self.p = restarted
        self.S("vacuum.dn", "paused")
        self.S("sensor.dn_room", "Back Hall")
        self.route_evidence("Dining", robot="paused")
        held = self.tick(self.va.RESUME_QUIET_S + 1)
        self.assertNotIn("vacuum.send_command", [svc for svc, _ in held])
        self.assertEqual(self.p.D["phase"], "paused")
        self.assertIn("not repeating the resume loop", self.pub()[2]["why"])
        self.assertEqual(self.H["input_text.dn_requests"]["state"], requests)

    def test_fresh_quality_scored_moving_route_evidence_keeps_normal_resume(self):
        self.va.ROUTE_EVIDENCE_SENSOR = "sensor.dn_room_live"
        self.p.D.update(phase="running", run_kind="request", gi=0, paused_at=0, run_started=self.now[0] - 60,
                        group_started=self.now[0] - 60, groups=[{"mode": "smart_mode", "rooms": ["Kitchen"]}],
                        pauses=[], saved={}, route_resume_failures=0, route_resume_failure_reason=None)
        self.S("vacuum.dn", "cleaning")
        self.S("binary_sensor.dn_cleaning", "on")
        self.S("sensor.dn_room", "unknown")
        self.route_evidence("Dining", source="fused", robot="cleaning", confidence=0.54)
        self.assertNotIn("vacuum.pause", [svc for svc, _ in self.tick(2)])
        self.assertEqual(self.p.D["phase"], "running")

        # The same named room is not trusted if its quality or freshness contract fails.
        self.route_evidence("Dining", source="fused", robot="cleaning", confidence=0.2)
        self.assertIn("vacuum.pause", [svc for svc, _ in self.tick(2)])
        self.assertEqual(self.p.D["phase"], "paused")

    def test_a_native_robot_fault_blocks_both_resume_and_timeout_docking(self):
        self.va.ROUTE_EVIDENCE_SENSOR = "sensor.dn_room_live"
        self.p.D.update(phase="paused", run_kind="request", gi=0, paused_at=self.now[0] - 700,
                        groups=[{"mode": "smart_mode", "rooms": ["Kitchen"]}], pauses=[], saved={},
                        route_resume_failures=0, route_resume_failure_reason=None)
        self.S("vacuum.dn", "paused")
        self.S("sensor.dn_room", "Back Hall")
        self.S("sensor.dn_error", "main_brush_jammed")
        self.route_evidence("Dining", robot="paused")
        calls = self.tick(2)
        self.assertNotIn("vacuum.send_command", [svc for svc, _ in calls])
        self.assertNotIn("vacuum.return_to_base", [svc for svc, _ in calls])
        self.assertEqual(self.p.D["phase"], "paused")
        self.assertIn("main_brush_jammed", self.pub()[2]["why"])

    def test_a_tidiness_probe_saved_before_untidy_rooms_blocked_is_not_resumed_into_one(self):
        self.untidy("den")                                    # a dead end: only the target's own untidiness counts
        self.p.D.update(phase="resuming", run_kind="auto", explore=True, gi=0, paused_at=self.now[0] - 60,
                        resume_at=self.now[0] - 40, run_started=self.now[0] - 300, pauses=[], saved={},
                        groups=[{"mode": "smart_mode", "rooms": ["Den"]}])
        self.S("vacuum.dn", "paused")
        self.assertNotIn("vacuum.send_command", [svc for svc, _ in self.tick()])
        self.assertEqual(self.p.D["phase"], "paused")
        self.assertIn("Den", self.p.room_holds(["Den"], explicit=False, explore=True))
        self.p.D.update(phase="between", gi=0, between_since=self.now[0], groups=[
            {"mode": "smart_mode", "rooms": ["Kitchen"]}, {"mode": "smart_mode", "rooms": ["Den"]}])
        self.S("vacuum.dn", "docked")
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick(301)])
        self.assertIn("next group waiting: Den: messy", self.pub()[2]["why"])
        self.va.UNTIDY_BLOCKS = False                         # a robot whose untidy rooms don't block may still probe
        self.assertFalse(self.p.room_holds(["Den"], explicit=False, explore=True))

    def test_a_long_press_never_sends_the_whole_floor_while_any_way_is_held(self):
        self.untidy("family")
        rooms, whole_floor, skipped = self.p.long_selection()
        self.assertFalse(whole_floor)
        self.assertEqual(sorted(rooms), ["Back Hall", "Corridor", "Dining", "Kitchen"])
        self.assertIn("Great (the robot could go from Back Hall through Family (messy); "
                      "it can't be kept to the clean way)", skipped)

    # --- a stuck robot ---------------------------------------------------------------------------------------------
    def test_a_stuck_robot_keeps_its_run_open_until_it_docks_then_retries_only_safe_rooms(self):
        launch = self.run_until_start()
        self.assertEqual(sorted(launch["rooms"]), sorted(EVERYWHERE))
        self.S("vacuum.dn", "cleaning")
        self.S("binary_sensor.dn_cleaning", "on")
        self.tick(10)
        self.tick(70)
        self.S("sensor.dn_room", "Back Hall")
        self.S("vacuum.dn", "error")
        self.S("sensor.dn_error", "main_brush_jammed")
        self.tick(10)
        self.untidy("back_hall")                                               # the catch marks the room untidy
        self.S("vacuum.dn", "idle")
        for _ in range(120):                                                   # an hour off its dock
            self.tick()
        self.assertEqual(self.p.D["phase"], "running")
        self.assertEqual(self.pub()[1], "running")
        self.assertTrue(self.pub()[2]["why"].startswith(
            "stopped in Back Hall after the robot reported error: the run ends once it is back on its dock"))
        self.S("vacuum.dn", "docked")
        self.S("binary_sensor.dn_cleaning", "off")
        self.S("sensor.dn_error", "none")
        self.tick(10)
        self.tick(61)
        self.assertEqual(self.p.D["phase"], "idle")
        self.assertIn("home after the robot was error", self.p.D["runs"][-1]["why"])
        self.assertEqual(sorted(self.p.D["incomplete"]), sorted(EVERYWHERE))
        self.assertIsNone(self.run_until_start())                              # the untidy dock room holds them all


if __name__ == "__main__":
    unittest.main()
