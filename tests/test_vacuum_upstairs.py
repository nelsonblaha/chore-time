"""A second robot's autopilot (an upstairs floor): its own copy, floor vacancy from the people tracker.

    python3 -m unittest discover -s tests -v        (from the repo root)
"""
import importlib.util
import json
import copy
import shutil
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import patch
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from test_chore_app import iso  # noqa: E402

OCC = "sensor.room_occupancy"
ROOMS = ["hall", "bedroom", "bath", "study", "study_closet"]
UP = {
    "name": "Upstairs autopilot", "vacuum": "vacuum.up", "room_sensor": "sensor.up_room", "battery": "sensor.up_battery",
    "error": "sensor.up_error", "cleaning": "binary_sensor.up_cleaning", "mode_select": "select.up_mode",
    "enable": "input_boolean.up_autopilot", "active": "input_boolean.up_autopilot_active", "map_flag": 1,
    "room_requests": "input_text.up_requests", "map_select": "select.up_map", "map_name": "Upstairs", "publish": "sensor.up_autopilot", "log_src": "vac_up", "tvs": [], "smart_mode": "always", "untidy_blocks": True,
    "segments": {"Hall": {"rooms": ["hall"], "mop": True}, "Bedroom": {"rooms": ["bedroom"], "chore": "bedroom"},
                 "Bath": {"rooms": ["bath"], "mop": True}, "Study": {"rooms": ["study"]},
                 "Study Closet": {"rooms": ["study_closet"], "access_through": ["Study"]}},
    "guest_switches": {"Bedroom": "input_boolean.bedroom_guest"},
    "approach_sensors": ["binary_sensor.stairs_motion", "binary_sensor.landing_motion"],
    "approach_rooms": ["stairs", "stairs_down"],
    "occupancy": {"sensor": OCC, "floor": "upstairs",
                  "request_clearance": {
                      "Hall": {"complete": True, "rooms": ["hall"], "passages": []},
                      "Bath": {"complete": True, "rooms": ["bath"], "passages": [
                          {"room": "hall", "openings": [
                              {"contact": "binary_sensor.bath_hall_a", "healthy": "binary_sensor.bath_hall_a_ok"},
                              {"contact": "binary_sensor.bath_hall_b", "healthy": "binary_sensor.bath_hall_b_ok"},
                          ]}
                      ]}
                  },
                  "seal": {"study": {"doors": ["binary_sensor.study_hall_door", "binary_sensor.study_bath_door"],
                                     "segments": ["Study", "Study Closet"]}}},
}
SPACES = [{"id": r, "name": r.title(), "map_rooms": [r], "chores": ["bedroom"] if r == "bedroom" else []} for r in ROOMS]


def load_copy():
    spec = importlib.util.spec_from_file_location("vacuum_auto_test_up", REPO / "vacuum_auto.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Upstairs(unittest.TestCase):
    def setUp(self):
        self.va = load_copy()
        self.va.configure(copy.deepcopy(UP))
        self.now = [datetime(2026, 11, 18, 10, 0).timestamp()]
        self.va.time = type("T", (), {"time": staticmethod(lambda: self.now[0]), "sleep": staticmethod(lambda s: None)})
        self.H, self.calls, self.tidy, self.posts = {}, [], {r: {"state": "tidy"} for r in ROOMS}, []
        for e, v in (("vacuum.up", "docked"), ("sensor.up_room", "Hall"), ("binary_sensor.up_cleaning", "off"),
                     ("sensor.up_battery", "100"), ("sensor.up_error", "none"), ("select.up_mode", "vacuum"),
                     ("input_boolean.up_autopilot", "on"), ("input_boolean.bedroom_guest", "off"),
                     ("binary_sensor.study_hall_door", "on"), ("binary_sensor.study_bath_door", "on"),
                     ("binary_sensor.bath_hall_a", "on"), ("binary_sensor.bath_hall_b", "on"),
                     ("binary_sensor.bath_hall_a_ok", "on"), ("binary_sensor.bath_hall_b_ok", "on"),
                     ("binary_sensor.stairs_motion", "off"), ("binary_sensor.landing_motion", "off"),
                     ("select.up_map", "Upstairs ")):
            self.S(e, v)
        self.occ({})
        self.tmp = Path(tempfile.mkdtemp())
        house = {"tidy_spaces": SPACES, "up": UP}
        g = {"DATA": self.tmp, "ilog": lambda r: None, "ha_get": lambda e, t: self.H.get(e, {"state": "unavailable", "attributes": {}}),
             "ha_call": lambda svc, d, t: self.calls.append((svc, d)), "ha_post_state": lambda *a: self.posts.append(a),
             "derive": lambda: {"board": {"bedroom": {"clean_until": 0, "last_clean": 0}}, "active": {}, "paused": {},
                                "tidy_spaces": self.tidy},
             "TVS": {"living": {}}, "tv_status": lambda t, k: ("stream", 0), "ADULTS": {}, "HOUSE": house, "ha_token": lambda: "x",
             "adult_home": lambda who, tok: False}
        p = self.va.Pilot.__new__(self.va.Pilot)
        p.g, p.path, p.tok, p.last_pub = g, self.tmp / "v.json", "x", None
        p.D = {"visits": {}, "phase": "idle", "runs": []}
        p.lock = threading.RLock()
        self.p = p

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def S(self, e, st, ago=0, **attrs):
        self.H[e] = {"state": st, "attributes": attrs, "last_changed": iso(self.now[0] - ago)}

    def occ(self, who, fresh=True, roster=True, floor=None):
        """who = {room: state}; everything else clear"""
        rooms = {r: {"state": who.get(r, "clear"), "people": ["X"] if who.get(r) in ("occupied", "still") else [],
                     "since": self.now[0] - (120 if who.get(r) else 3600)} for r in ROOMS}
        self.S(OCC, "ok", valid_until=self.now[0] + (90 if fresh else -10), roster_complete=roster,
               floors={"upstairs": {"state": floor or ("occupied" if who else "vacant"), "rooms": ROOMS}}, rooms=rooms)

    def settled_elsewhere(self, vacancy_s, settled_s=120):
        self.H[OCC]["attributes"]["observed_at"] = self.now[0]
        floor = self.H[OCC]["attributes"]["floors"]["upstairs"]
        floor.update(state="vacant", since=self.now[0] - vacancy_s,
                     settled_elsewhere_since=self.now[0] - settled_s)

    def tick(self, dt=30):
        self.now[0] += dt
        if self.H[OCC]["attributes"]["valid_until"] > self.now[0] - dt:   # a live tracker keeps its lease
            self.H[OCC]["attributes"]["valid_until"] = self.now[0] + 90
        self.calls.clear()
        self.p.tick()
        return self.calls

    def run_until_start(self):
        for _ in range(45):
            calls = self.tick()
            s = [c for c in calls if c[0] == "script.vacuum_clean_rooms"]
            if s:
                return s[0][1], calls
        return None, []

    def test_floor_empty_20_min_cleans_everything_in_the_robots_own_automatic_mode(self):
        launch, calls = self.run_until_start()
        self.assertIsNotNone(launch)
        self.assertEqual(sorted(launch["rooms"]), ["Bath", "Bedroom", "Hall", "Study", "Study Closet"])
        self.assertEqual(launch["map_flag"], 1)
        # mode and suction ride with the dispatch: the clean script sets them after it has verified map and rooms
        self.assertEqual((launch["mode_select"], launch["cleaning_mode"], launch["fan_speed"]),
                         ("select.up_mode", "smart_mode", "smart_mode"))
        self.assertFalse([c for c in calls if c[0] in ("select.select_option", "vacuum.set_fan_speed")])

    def test_fresh_settled_elsewhere_starts_upstairs_after_ten_measured_minutes(self):
        self.settled_elsewhere(601)
        calls = self.tick(30)
        self.assertTrue(any(service == "script.vacuum_clean_rooms" for service, _ in calls))
        self.assertEqual(self.p.start_quiet_s(self.now[0]), 10 * 60)

    def test_ambiguous_upstairs_state_with_settled_field_fails_closed(self):
        self.settled_elsewhere(10 * 60)
        self.H[OCC]["attributes"]["floors"]["upstairs"]["state"] = "unknown"
        self.assertEqual(self.p.start_quiet_s(self.now[0]), 20 * 60)
        calls = self.tick(30)
        self.assertFalse(any(service == "script.vacuum_clean_rooms" for service, _ in calls))

    def enable_power_policy(self, vacant):
        self.va.configure(dict(UP, full_power_vacancy="sensor.house"))
        self.S("sensor.house", "vacant" if vacant else "occupied", expires_at=self.now[0] + 25)
        self.H[OCC]["attributes"].update(expected=0, people_min=0, people_max=0, unexplained=0)
        self.p.D["power_evidence_at"] = self.now[0]

    def test_quiet_home_and_night_max_plus_only_with_two_live_vacancy_reports(self):
        self.enable_power_policy(False)
        self.assertEqual(self.p.tier(), "quiet")
        self.p.start(["Hall"], self.now[0])
        self.assertEqual(self.calls[-1][1]["fan_speed"], "quiet")
        self.assertEqual(self.calls[-1][1]["cleaning_mode"], "vac_and_mop")
        self.enable_power_policy(True)
        self.assertEqual(self.p.tier(), "max_plus")
        for key, bad in (("expected", 1), ("people_max", 1), ("roster_complete", False),
                         ("unexplained", None), ("valid_until", self.now[0]-1)):
            with self.subTest(key=key):
                attrs = self.H[OCC]["attributes"]
                good, attrs[key] = attrs[key], bad
                self.assertEqual(self.p.tier(), "quiet")
                attrs[key] = good
        self.now[0] += 26
        self.assertEqual(self.p.tier(), "quiet")
        self.now[0] += 12 * 3600
        self.occ({})
        self.enable_power_policy(True)
        self.assertEqual(self.p.tier(), "quiet")

    def test_recent_quiet_cleans_coalesce_and_max_completion_survives_later_quiet(self):
        now = self.now[0]
        self.enable_power_policy(True)
        self.p.room_cleaning_sensor = "sensor.native_jobs"
        self.p.D["room_credit_since"] = now - 20 * 86400
        self.p.D["visits"] = {r: now-100 for r in UP["segments"]}
        rows = {r: {"last_completed": now-2, "last_full_power": now-1*86400} for r in UP["segments"]}
        rows["Study"]["last_full_power"] = now-5*86400
        rows["Hall"]["last_full_power"] = now-4*86400
        self.S("sensor.native_jobs", "ready", full_power_history=True, rooms=rows, updated_at=now)
        self.p.update_room_cleaning(None, now)
        self.assertEqual(self.p.eligible(), ["Study", "Hall"])
        self.S("input_boolean.bedroom_guest", "on")
        self.p.D["full_power_visits"].pop("Bedroom")
        self.assertNotIn("Bedroom", self.p.eligible())
        rows["Study"] = {"last_completed":now-1}  # later routine clean conveys no new Max+ evidence
        self.p.update_room_cleaning(None, now)
        self.assertEqual(self.p.segment_status()["Study"]["last_full_power"], now-5*86400)
        self.p.start(self.p.eligible(), now)
        self.assertEqual(self.calls[-1][1]["rooms"], ["Study"])
        self.assertEqual(self.calls[-1][1]["fan_speed"], "max_plus")
        self.assertTrue(all(g["full_power_only"] for g in self.p.D["groups"]))
        self.assertEqual(self.p.remaining_rooms(), [])  # deep-only retries never become routine debts
        self.enable_power_policy(False)
        self.assertEqual(self.p.eligible(), [])
        self.p.D["gi"] = 1
        self.calls.clear()
        self.p.launch(now+10)
        self.assertFalse(any(service=="script.vacuum_clean_rooms" for service, _ in self.calls))
        self.assertFalse(self.p.D.get("incomplete"))

    def test_homecoming_holds_resume_until_robot_itself_reports_quiet(self):
        self.enable_power_policy(True)
        self.p.start(["Hall"], self.now[0])
        self.S("vacuum.up", "cleaning", fan_speed="max_plus")
        self.S("binary_sensor.up_cleaning", "on")
        self.enable_power_policy(False)
        self.tick(1)
        self.assertIn(("vacuum.set_fan_speed", {"entity_id":"vacuum.up","fan_speed":"quiet"}), self.calls)
        self.assertIn(("vacuum.pause", {"entity_id":"vacuum.up"}), self.calls)
        self.assertEqual(self.p.D["phase"], "paused")
        self.S("vacuum.up", "paused", fan_speed="max_plus")
        self.tick(35)
        self.assertEqual(self.p.D["phase"], "paused")
        self.S("vacuum.up", "paused", fan_speed="quiet")
        self.tick(35)
        self.tick(35)
        self.assertIn(self.p.D["phase"], ("running","resuming"))
        self.assertEqual(self.p.D["applied"]["fan"], "quiet")

    SETTING_WRITES = ("select.select_option", "vacuum.set_fan_speed", "number.set_value")

    def refused_run(self, meanwhile=None):
        """A run the robot never takes (the clean script refused it) until the autopilot gives up; `meanwhile`
        changes the house first. Every setting write from start to idle."""
        self.S("vacuum.up", "docked", fan_speed="balanced")
        launch, calls = self.run_until_start()
        self.assertIsNotNone(launch)
        writes = [c for c in calls if c[0] in self.SETTING_WRITES]
        if meanwhile:
            meanwhile()
        for _ in range(30):
            writes += [c for c in self.tick() if c[0] in self.SETTING_WRITES]
            if self.p.D["phase"] == "idle":
                break
        self.assertEqual(self.p.D["phase"], "idle")
        return writes

    def test_a_refused_dispatch_writes_no_setting_to_the_docked_robot(self):
        """2026-11-28..30 downstairs: the clean script refused a Great Room request (map unverified) 56 times. Each
        attempt set mode + suction before it and put them back after: four sounds an hour from a docked robot."""
        self.assertEqual(self.refused_run(), [])
        self.assertEqual(self.p.D["saved"], {"fan": "balanced", "mode": "vacuum"})

    def test_a_refused_dispatch_leaves_a_mode_that_reads_unavailable_alone(self):
        """e6689a0 still 'restored' after a refusal whenever the robot's reading differed from the saved one"""
        self.assertEqual(self.refused_run(lambda: self.S("select.up_mode", "unavailable")), [])

    def test_a_refused_dispatch_never_undoes_settings_a_person_changed_meanwhile(self):
        def person_in_the_robot_app():
            self.S("select.up_mode", "vac_and_mop")
            self.S("vacuum.up", "docked", fan_speed="max")
        self.assertEqual(self.refused_run(person_in_the_robot_app), [])

    def taken_run(self, meanwhile=None):
        """A run the robot takes: the script sets what the dispatch carried and sends the rooms, the robot cleans,
        `meanwhile` happens, it docks and the autopilot finishes. Every setting write after the start."""
        self.S("vacuum.up", "docked", fan_speed="balanced")
        launch, _ = self.run_until_start()
        self.assertIsNotNone(launch)
        self.S("select.up_mode", launch["cleaning_mode"])
        self.S("vacuum.up", "cleaning", fan_speed=launch["fan_speed"])
        self.S("binary_sensor.up_cleaning", "on")
        writes = [c for c in self.tick(10) if c[0] in self.SETTING_WRITES]
        if meanwhile:
            meanwhile()
        self.S("binary_sensor.up_cleaning", "off")
        self.S("vacuum.up", "docked", fan_speed=self.H["vacuum.up"]["attributes"].get("fan_speed"))
        for _ in range(40):
            writes += [c for c in self.tick() if c[0] in self.SETTING_WRITES]
            if self.p.D["phase"] == "idle":
                break
        self.assertEqual(self.p.D["phase"], "idle")
        return writes

    def test_after_a_run_the_robot_took_the_settings_it_set_are_put_back(self):
        """the next start from the robot's app, dock button or voice uses the robot's own mode and suction again"""
        self.assertEqual(self.taken_run(), [
            ("select.select_option", {"entity_id": "select.up_mode", "option": "vacuum"}),
            ("vacuum.set_fan_speed", {"entity_id": "vacuum.up", "fan_speed": "balanced"})])
        self.assertEqual(self.p.D["applied"], {})

    def test_after_a_run_a_setting_a_person_changed_is_theirs(self):
        self.assertEqual(self.taken_run(lambda: self.S("vacuum.up", "cleaning", fan_speed="max")), [
            ("select.select_option", {"entity_id": "select.up_mode", "option": "vacuum"})])

    def test_after_a_run_a_setting_that_reads_unknown_is_not_overwritten(self):
        self.assertEqual(self.taken_run(lambda: self.S("select.up_mode", "unknown")), [
            ("vacuum.set_fan_speed", {"entity_id": "vacuum.up", "fan_speed": "balanced"})])

    def test_someone_in_a_bedroom_means_no_run(self):
        self.occ({"bedroom": "still"})
        launch, _ = self.run_until_start()
        self.assertIsNone(launch)
        self.assertEqual(self.p.quiet_for()[1], "bedroom still")

    def test_a_downstairs_tv_does_not_count_upstairs(self):
        self.assertGreater(self.run_until_start()[0] and 1 or 0, 0)

    def test_an_occupied_study_shut_off_by_closed_doors_is_skipped_not_waited_for(self):
        # "it can do other rooms if the doors leading to the vacuum are verifiably closed"
        self.occ({"study": "occupied"})
        self.assertIsNone(self.run_until_start()[0])                 # doors open: someone is on the floor
        self.S("binary_sensor.study_hall_door", "off")
        self.S("binary_sensor.study_bath_door", "off")
        self.p.D["occ_quiet_since"] = None
        launch, _ = self.run_until_start()
        self.assertEqual(sorted(launch["rooms"]), ["Bath", "Bedroom", "Hall"])
        self.S("vacuum.up", "cleaning")
        self.tick()
        self.S("binary_sensor.study_hall_door", "on")                # they come out: pause
        calls = self.tick()
        self.assertIn("vacuum.pause", [c[0] for c in calls])

    def test_a_stale_tracker_or_incomplete_roster_or_unknown_floor_never_starts(self):
        self.occ({}, floor="unknown")
        self.assertIsNone(self.run_until_start()[0])
        self.occ({}, fresh=False)
        self.assertIsNone(self.run_until_start()[0])
        self.occ({}, roster=False)
        self.assertIsNone(self.run_until_start()[0])

    def test_uncertain_holds_back_a_start_and_pauses_a_run_for_privacy(self):
        self.occ({"hall": "uncertain"})
        self.assertIsNone(self.run_until_start()[0])
        self.occ({})
        self.assertIsNotNone(self.run_until_start()[0])
        self.S("vacuum.up", "cleaning")
        self.tick()
        self.occ({"hall": "uncertain"})
        self.assertIn("vacuum.pause", [c[0] for c in self.tick()])
        signal = next(p for p in reversed(self.posts) if p[0] == "binary_sensor.upstairs_vacuum_presence_pause")
        self.assertEqual((signal[1], signal[2]["reason_code"]), ("on", "floor_uncertain"))
        self.occ({"hall": "occupied"})
        self.assertIn("vacuum.pause", [c[0] for c in self.tick()])

    def test_stair_tracker_room_pauses_even_before_floor_placement_changes(self):
        self.run_until_start()
        self.S("vacuum.up", "cleaning")
        self.H[OCC]["attributes"]["rooms"]["stairs"] = {"state": "uncertain", "since": self.now[0]}
        self.assertIn("vacuum.pause", [c[0] for c in self.tick()])
        signal = next(p for p in reversed(self.posts) if p[0] == "binary_sensor.upstairs_vacuum_presence_pause")
        self.assertEqual((signal[1], signal[2]["reason_code"], signal[2]["sensor"]),
                         ("on", "approach_room", OCC))

    def test_person_in_active_segment_stays_paused_until_robot_docks(self):
        self.run_until_start()
        self.S("vacuum.up", "cleaning")
        self.S("sensor.up_room", "Hall")
        self.occ({"hall":"occupied"})
        self.assertIn("vacuum.pause", [c[0] for c in self.tick()])
        pause = self.p.D["paused_at"]
        # A delayed device acknowledgment must not reset the original deadline.
        self.tick(11)
        self.assertEqual((self.p.D["phase"], self.p.D["paused_at"]), ("paused",pause))
        self.S("vacuum.up","paused")
        self.occ({"hall":"still"})
        self.assertFalse(self.tick(40))
        calls = self.tick(550)
        self.assertIn(("vacuum.return_to_base", {"entity_id":"vacuum.up"}), calls)
        self.S("vacuum.up","docked")
        self.tick()
        self.assertIn("Hall", self.p.D["incomplete"])

    def test_resume_rechecks_floor_before_retry_and_never_starts_a_whole_floor(self):
        self.run_until_start()
        self.S("vacuum.up","cleaning")
        self.occ({"hall":"occupied"})
        self.tick()
        self.S("vacuum.up","paused")
        self.occ({})
        self.tick(5)
        self.assertNotIn("vacuum.send_command", [c[0] for c in self.tick(10)])
        self.assertIn("vacuum.send_command", [c[0] for c in self.tick(11)])
        self.occ({"hall":"still"})
        self.assertNotIn("vacuum.start", [c[0] for c in self.tick(31)])
        self.assertEqual(self.p.D["phase"], "paused")

    def test_empty_roster_needs_fresh_house_vacancy_to_release_unknown_floor(self):
        self.va.OCC = dict(self.va.OCC, house_vacancy="sensor.house")
        self.occ({}, floor="unknown")
        attrs=self.H[OCC]["attributes"]
        attrs.update(expected=0,people_min=0,people_max=0,unexplained=0)
        for state,expiry in [("checking",self.now[0]+15),("vacant",self.now[0]-1)]:
            self.S("sensor.house",state,expires_at=expiry)
            self.assertIsNotNone(self.p.occ_presence()[0])
        self.S("sensor.house","vacant",expires_at=self.now[0]+15)
        self.assertIsNone(self.p.occ_presence()[0])
        attrs["expected"]=1
        self.assertIsNotNone(self.p.occ_presence()[0])

    def test_native_interruption_corrects_only_targeted_rooms_for_the_same_run(self):
        now=self.now[0];start=now-600
        run=dict(start=start,end=now-60,kind="auto",why="done",groups=[dict(rooms=["Hall","Bath","Study"])])
        self.p.D["runs"]=[run]
        self.p.room_cleaning_sensor="sensor.room_work"
        rooms={name:dict(last_job=dict(begin=begin,end=end,targeted=True,outcome=outcome))
               for name,begin,end,outcome in [
                   ("Hall",start+2,now-120,"incomplete"),("Bath",start-1000,start-120,"incomplete"),
                   ("Study",start+2,now-120,"completed"),("Bedroom",start+2,now-120,"incomplete")]}
        self.S("sensor.room_work","ready",updated_at=now,rooms=rooms)
        self.p.update_room_cleaning("Hall",now)
        self.assertEqual(self.p.D["incomplete"],["Hall"])
        self.assertEqual(run["why"],"robot reported interrupted cleaning")
        self.assertEqual(self.p.D["visits"],{})
        self.p.update_room_cleaning("Hall",now)
        self.assertEqual(self.p.D["incomplete"],["Hall"])

    def test_guest_room_and_untidy_rooms_are_skipped(self):
        self.S("input_boolean.bedroom_guest", "on")
        self.tidy["bath"] = {"state": "untidy"}
        launch, _ = self.run_until_start()
        self.assertEqual(sorted(launch["rooms"]), ["Hall", "Study", "Study Closet"])
        st = self.p.segment_status()
        self.assertEqual(st["Bedroom"]["why"], "a guest is staying here")
        self.assertIn("Messy", st["Bath"]["why"])

    def test_room_behind_an_untidy_room_is_blocked_even_when_incomplete(self):
        self.tidy["study"] = {"state": "untidy"}
        self.p.D["incomplete"] = ["Study Closet"]
        launch, _ = self.run_until_start()
        self.assertNotIn("Study", launch["rooms"])
        self.assertNotIn("Study Closet", launch["rooms"])
        st = self.p.segment_status()
        self.assertEqual(st["Study Closet"]["block_kind"], "transit")
        self.assertEqual(st["Study Closet"]["blocked_by"], "Study")
        self.assertEqual(st["Study Closet"]["why"], "behind Study, which is messy")
        self.assertFalse(st["Study Closet"]["eligible"])

    def test_room_behind_a_guest_room_inherits_the_guest_block(self):
        self.va.TRANSIT["Bath"] = ["Bedroom"]
        self.S("input_boolean.bedroom_guest", "on")
        st = self.p.segment_status()
        self.assertEqual(st["Bath"]["block_kind"], "transit")
        self.assertEqual(st["Bath"]["why"], "behind Bedroom, which has a guest staying there")

    def test_untidy_dock_hub_does_not_block_the_rest_of_the_floor(self):
        self.tidy["hall"] = {"state": "untidy"}
        launch, _ = self.run_until_start()
        self.assertNotIn("Hall", launch["rooms"])
        self.assertIn("Study", launch["rooms"])
        self.assertIn("Study Closet", launch["rooms"])

    def test_dirty_destination_cannot_override_its_dirty_transit(self):
        self.explore_setup()
        self.tidy.update(study={"state":"untidy"}, study_closet={"state":"untidy"})
        self.p.D["incomplete"] = ["Study Closet"]
        row = self.p.segment_status()["Study Closet"]
        self.assertEqual(row["block_kind"], "transit")
        self.assertFalse(row.get("explore"))
        self.assertIn("Study Closet", self.p.room_holds(["Study Closet"], explicit=True))

    def graph_setup(self):
        """Hall (the dock) - Bath - Study Closet - Study (door to Hall) - Hall: a ring with one monitored door."""
        self.va.DOCK_SEGMENT = "Hall"
        self.va.TRANSIT = {}
        specs = {seg: {"complete": True, "rooms": [room], "passages": []}
                 for seg, (room,) in self.va.SEG_ROOMS.items()}
        self.va.OCC["request_clearance"] = specs

        def link(a, b, contact=None):
            for src, dest in ((a, b), (b, a)):
                specs[src]["passages"].append({"room": specs[dest]["rooms"][0],
                    "openings": [{"from_room": specs[src]["rooms"][0], "contact": contact}]})
        link("Hall", "Bath")
        link("Hall", "Study", "binary_sensor.study_hall_door")
        link("Bath", "Study Closet")
        link("Study", "Study Closet")
        link("Hall", "Bedroom")
        self.p.D["incomplete"] = ["Study Closet"]
        return specs

    def door(self, state, trusted):
        """The study door's contact, and the people tracker's verdict on that closure."""
        self.S("binary_sensor.study_hall_door", state)
        self.H[OCC]["attributes"]["door_contacts"] = {"binary_sensor.study_hall_door": {
            "rooms": ["hall", "study"], "state": state, "trusted_closed": trusted}}

    def test_a_room_is_held_when_any_way_the_robot_could_take_crosses_an_untidy_room(self):
        self.graph_setup()
        self.assertTrue(self.p.segment_status()["Study Closet"]["eligible"])     # both ways clean
        self.tidy["bath"] = {"state": "untidy"}
        row = self.p.segment_status()["Study Closet"]
        self.assertFalse(row["eligible"])                     # a clean way through Study exists, but the robot picks
        self.assertEqual(row["route"]["reason"], "unsteerable_route_risk")         # its own way: maybe via Bath
        self.assertEqual([b["segment"] for b in row["route"]["blockers"]], ["Bath"])
        self.assertIn("Study Closet", self.p.room_holds(["Study Closet"], explicit=True))
        self.door("off", True)                                # Study's door positively shut: only Bath's way is left
        self.assertEqual(self.p.segment_status()["Study Closet"]["route"]["reason"], "dirty_path_unavoidable")
        self.tidy["bath"] = {"state": "tidy"}
        self.assertTrue(self.p.segment_status()["Study Closet"]["eligible"])
        self.tidy["study"] = {"state": "untidy"}
        self.assertTrue(self.p.segment_status()["Study Closet"]["eligible"])     # the untidy room is shut away
        for state, trusted in (("off", False), ("unavailable", False), ("on", False)):
            self.door(state, trusted)                         # a closure nobody can vouch for is still a way through
            self.assertEqual(self.p.segment_status()["Study Closet"]["route"]["reason"], "unsteerable_route_risk")
        self.tidy["study"] = {"state": "tidy"}
        self.door("unavailable", False)
        self.assertTrue(self.p.segment_status()["Study Closet"]["eligible"])     # one known-open way, none dirty

    def test_an_untidy_dock_room_holds_every_room_beyond_it(self):
        self.graph_setup()
        self.tidy["hall"] = {"state": "untidy"}
        st = self.p.segment_status()
        for seg in ("Bath", "Study", "Study Closet", "Bedroom"):
            self.assertFalse(st[seg]["eligible"], seg)
            self.assertEqual(st[seg]["block_kind"], "transit")
            self.assertEqual(st[seg]["why"], "every way from Hall crosses Hall (messy)")
        self.assertEqual(st["Hall"]["block_kind"], "untidy")
        self.assertIsNone(self.run_until_start()[0])
        self.assertIn("Bath", self.p.room_holds(["Bath"], explicit=True))      # an explicit target can't skip it
        self.assertFalse(self.p.room_holds(["Hall"], explicit=True))          # the dock room's own explicit clean can

    def test_explicit_readiness_covers_only_its_target_never_a_room_on_the_way(self):
        self.graph_setup()
        self.tidy["study_closet"] = {"state": "untidy"}
        self.assertFalse(self.p.room_holds(["Study Closet"], explicit=True))  # its own untidiness: overridden
        self.assertTrue(self.p.room_holds(["Study Closet"], explicit=False))
        self.tidy["bath"] = {"state": "untidy"}
        self.assertIn("Study Closet", self.p.room_holds(["Study Closet"], explicit=True))

    def test_a_held_tidy_room_is_published_as_a_route_fault_naming_its_untidy_blockers(self):
        self.graph_setup()
        self.tidy.update(study_closet={"state": "tidy"}, bath={"state": "untidy"}, bedroom={"state": "tidy"})
        self.S("input_boolean.bedroom_guest", "on")
        st = self.p.segment_status()
        faults = self.p.route_faults(st)
        self.assertEqual([row["segment"] for row in faults], ["Study", "Study Closet"])
        for row, spaces, names in zip(faults, [["study"], ["study_closet"]], [["Study"], ["Study_Closet"]]):
            self.assertEqual(row, {
                "segment": row["segment"], "spaces": spaces, "names": names, "dock": "Hall",
                "reason": "unsteerable_route_risk",
                "blockers": [{"segment": "Bath", "spaces": ["bath"], "names": ["Bath"], "unavoidable": False}],
                "why": "the robot could go from Hall through Bath (messy); it can't be kept to the clean way"})
        self.tidy["study_closet"] = {"state": "unknown"}  # legacy unknown maps to the sole fail-safe level
        remaining = self.p.route_faults(self.p.segment_status())
        self.assertEqual([row["segment"] for row in remaining], ["Study"])
        self.assertEqual([b["segment"] for b in remaining[0]["blockers"]], ["Bath", "Study Closet"])
        self.tick()
        self.assertEqual([row["segment"] for row in self.posts[-1][2]["route_faults"]], ["Study"])
        self.assertEqual(self.posts[-1][2]["route_dock"], "Hall")

    def test_without_a_usable_route_map_every_room_is_held(self):
        specs = self.graph_setup()
        del specs["Bath"]
        st = self.p.segment_status()
        self.assertFalse(any(row["eligible"] for row in st.values()))
        self.assertEqual(st["Study Closet"]["why"], "no validated route map from Hall")

    def test_confirmed_catch_blocks_exploration_but_an_explicit_target_keeps_its_override(self):
        self.explore_setup()
        self.tidy["bath"] = {"state":"untidy","robot_catch_at":self.now[0]-60}
        self.assertFalse(self.p.segment_status()["Bath"].get("explore"))
        self.assertFalse(self.p.room_holds(["Bath"], explicit=True))
        self.assertTrue(self.p.room_holds(["Bath"], explicit=False, explore=True))

    def test_changed_transit_blocks_later_group_and_paused_retry(self):
        self.tidy["study"] = {"state":"untidy"}
        self.p.D.update(phase="between", run_kind="auto", gi=0, between_since=self.now[0],
                        run_started=self.now[0]-300, groups=[{"mode":"vacuum","rooms":["Bath"]},
                        {"mode":"smart_mode","rooms":["Study Closet"]}], pauses=[], saved={})
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick(301)])
        self.assertEqual(self.p.D["phase"], "between")
        self.p.D.update(phase="resuming",gi=1,paused_at=self.now[0]-60,resume_at=self.now[0]-40)
        self.S("vacuum.up","paused")
        self.assertNotIn("vacuum.send_command",[svc for svc, _ in self.tick()])
        self.assertEqual(self.p.D["phase"], "paused")

    def test_on_another_map_it_still_starts_and_the_clean_script_switches_maps(self):
        # the robot is switched to the right map automatically: the clean script loads map_flag's map first
        self.S("select.up_map", "Map 2")
        launch, _ = self.run_until_start()
        self.assertEqual(launch["map_flag"], 1)
        self.assertEqual(self.posts[-1][2]["map_other"], "Map 2")

    def test_status_stays_fresh_while_switched_off(self):
        # the floor plan only trusts a status updated in the last 10 minutes; switched off, nothing else changes
        self.S("input_boolean.up_autopilot", "off")
        self.tick()
        self.tick(301)
        autopilot = [post for post in self.posts if post[0] == "sensor.up_autopilot"]
        self.assertEqual(len(autopilot), 2)
        self.assertNotEqual(autopilot[0][2]["heartbeat"], autopilot[1][2]["heartbeat"])
        self.assertEqual(autopilot[1][2]["why"], "switched off")

    def test_a_pressed_clean_when_vacant_runs_with_the_switch_off(self):
        # "clean when vacant runs at next vacancy regardless of switch"; the switch only governs the autopilot's own runs
        self.S("input_boolean.up_autopilot", "off")
        self.assertIsNone(self.run_until_start()[0])
        self.S("input_text.up_requests", '{"Bath": %d}' % (self.now[0] - 5))
        launch, _ = self.run_until_start()
        self.assertEqual(launch["rooms"], ["Bath"])                  # only the pressed room

    def test_explicit_request_runs_with_remote_people_after_target_and_passage_are_clear(self):
        self.va.ROOM_LEVEL_REQUESTS = True                  # the opt-in room-level rule
        self.S("input_boolean.up_autopilot", "off")
        self.occ({"bedroom": "occupied", "study": "still"})       # multiple residents elsewhere on the floor
        first = self.button(rooms=["Bath"], request_id="remote-bath")
        self.assertEqual(first["action"], "queued_when_vacant")
        launch, _ = self.run_until_start()
        self.assertEqual(launch["rooms"], ["Bath"])
        self.assertEqual(self.p.D["run_kind"], "request")
        self.assertTrue(self.p.D["groups"][0]["rooms"] == ["Bath"])

    def test_by_default_a_clean_when_vacant_request_waits_for_the_whole_floor(self):
        # The household's rule: no vacuuming on a floor someone is on unless commanded explicitly.
        self.p.D["visits"].update({seg: self.now[0] - 60 for seg in UP["segments"]})   # nothing else due
        self.S("input_text.up_requests", json.dumps({"Bath": self.now[0]}))
        self.occ({"bedroom": "occupied"})                                    # someone elsewhere upstairs
        self.assertIsNone(self.run_until_start()[0])
        self.assertEqual(self.p.segment_status()["Bath"]["why"], "Next vacant · goes next time the floor is empty 20 min")
        self.assertIn("waiting for upstairs to be empty", self.posts[-1][2]["why"])
        self.occ({})
        launch, _ = self.run_until_start()
        self.assertEqual(launch["rooms"], ["Bath"])
        self.assertEqual(self.p.D["run_kind"], "auto")                       # an ordinary run: whole-floor rules

    def test_by_default_a_request_run_pauses_and_docks_when_someone_comes_onto_the_floor(self):
        self.p.D["visits"].update({seg: self.now[0] - 60 for seg in UP["segments"]})   # nothing else due
        self.S("input_text.up_requests", json.dumps({"Bath": self.now[0]}))
        self.assertIsNotNone(self.run_until_start()[0])
        self.S("vacuum.up", "cleaning"); self.S("binary_sensor.up_cleaning", "on")
        self.tick(10)
        self.occ({"study": "occupied"})                                      # not the requested room or its route
        self.assertIn("vacuum.pause", [svc for svc, _ in self.tick(10)])
        self.assertEqual(self.p.D["phase"], "paused")

    def test_clean_now_still_goes_with_people_on_the_floor(self):
        self.occ({"bedroom": "occupied"})
        self.clean_now(rooms=["Bath"])
        self.assertIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick()])

    def test_scheduled_cleaning_still_requires_the_whole_floor_vacant(self):
        self.occ({"bedroom": "occupied"})
        self.assertIsNone(self.run_until_start()[0])
        self.assertNotEqual(self.p.D.get("run_kind"), "request")

    def test_occupied_adjacent_room_needs_every_healthy_opening_closed_for_twenty_minutes(self):
        self.va.ROOM_LEVEL_REQUESTS = True                  # the opt-in room-level rule
        self.S("input_boolean.up_autopilot", "off")
        self.occ({"hall": "occupied"})
        self.button(rooms=["Bath"], request_id="isolated-bath")
        self.assertIsNone(self.run_until_start()[0])                  # both openings are open
        self.S("binary_sensor.bath_hall_a", "off")
        self.assertIsNone(self.run_until_start()[0])                  # one physical opening is still open
        self.S("binary_sensor.bath_hall_b", "off")
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick()])
        self.S("binary_sensor.bath_hall_b_ok", "off")
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick(1201)])
        self.S("binary_sensor.bath_hall_b_ok", "on", ago=1201)
        self.S("binary_sensor.bath_hall_a", "off", ago=1201)
        self.S("binary_sensor.bath_hall_b", "off", ago=1201)
        launch, _ = self.run_until_start()
        self.assertEqual(launch["rooms"], ["Bath"])

    def test_tracker_trusted_closure_must_match_both_rooms_and_live_contact(self):
        self.va.OCC["request_clearance"]["Bath"]["passages"][0]["openings"] = [
            {"contact": "binary_sensor.bath_hall_a", "from_room": "bath"}]
        self.occ({"hall": "occupied"})
        self.S("binary_sensor.bath_hall_a", "off", ago=3600)
        attrs = self.H[OCC]["attributes"]
        attrs["door_contacts"] = {"binary_sensor.bath_hall_a": {
            "rooms": ["bath", "hall"], "state": "off", "trusted_closed": True,
            "last_operation": self.now[0] - 3600}}
        self.assertTrue(self.p.request_clearance(["Bath"])["allowed"])
        attrs["door_contacts"]["binary_sensor.bath_hall_a"]["rooms"] = ["bath", "bedroom"]
        self.assertFalse(self.p.request_clearance(["Bath"])["allowed"])

    def test_null_source_since_uses_consecutive_local_observations_and_resets_on_gap(self):
        self.occ({"bedroom": "occupied"})
        attrs = self.H[OCC]["attributes"]
        bath = attrs["rooms"]["bath"]
        bath["since"] = None
        attrs["observed_at"] = self.now[0]
        first = self.p.request_clearance(["Bath"])
        self.assertTrue(first["allowed"])
        self.assertEqual(first["quiet_s"], 0)
        for _ in range(40):
            self.now[0] += 30
            attrs["valid_until"] = self.now[0] + 90
            attrs["observed_at"] = self.now[0]
            result = self.p.request_clearance(["Bath"])
        self.assertGreaterEqual(result["quiet_s"], self.va.START_QUIET_S)
        self.now[0] += 10
        attrs.update(valid_until=self.now[0] + 90, observed_at=self.now[0])
        bath.update(state="occupied", people=["X"])
        self.assertFalse(self.p.request_clearance(["Bath"])["allowed"])
        self.now[0] += 10
        attrs.update(valid_until=self.now[0] + 90, observed_at=self.now[0])
        bath.update(state="clear", people=[])
        self.assertEqual(self.p.request_clearance(["Bath"])["quiet_s"], 0)
        self.now[0] += 30
        self.assertEqual(self.p.request_clearance(["Bath"])["quiet_s"], 0)  # rereading one snapshot accrues nothing
        attrs["observed_at"] = self.now[0]
        self.assertEqual(self.p.request_clearance(["Bath"])["quiet_s"], 30)
        self.now[0] += 46
        attrs.update(valid_until=self.now[0] + 90, observed_at=self.now[0])
        self.assertEqual(self.p.request_clearance(["Bath"])["quiet_s"], 0)

    def test_route_room_must_be_clear_but_its_neighbours_do_not_expand_target_adjacency(self):
        self.va.OCC["request_clearance"]["Bath"]["route_segments"] = ["Hall"]
        self.va.OCC["request_clearance"]["Hall"] = {"complete": True, "rooms": ["hall"], "passages": [
            {"room": "bedroom", "openings": [{"contact": None}]}]}
        self.occ({"bedroom": "occupied"})
        self.assertTrue(self.p.request_clearance(["Bath"])["allowed"])
        self.occ({"hall": "occupied", "bedroom": "occupied"})
        self.assertFalse(self.p.request_clearance(["Bath"])["allowed"])

    def test_entry_approach_guard_still_blocks_a_room_cleared_request(self):
        self.S("input_boolean.up_autopilot", "off")
        self.occ({"bedroom": "occupied"})
        self.button(rooms=["Bath"], request_id="approach-bath")
        self.S("binary_sensor.stairs_motion", "on")
        self.assertIsNone(self.run_until_start()[0])

    def test_stale_tracker_or_ambiguous_target_never_grants_room_level_clearance(self):
        self.S("input_boolean.up_autopilot", "off")
        self.button(rooms=["Bath"], request_id="stale-bath")
        self.occ({"bedroom": "occupied"}, fresh=False)
        self.assertIsNone(self.run_until_start()[0])
        self.occ({"bath": "uncertain"})
        self.assertIsNone(self.run_until_start()[0])

    def test_validated_passage_graph_requires_exact_segments_and_fresh_contact_health(self):
        self.va.OCC.pop("request_clearance", None)
        graph = self.tmp / "passages.json"
        segment_rooms = {name: list(spec["rooms"]) for name, spec in UP["segments"].items()}
        floors = {room: "upstairs" for rooms in segment_rooms.values() for room in rooms}
        data = {"aliases": {}, "floors": floors, "contact_valid_seconds": 172800,
                "segments": {"upstairs": segment_rooms},
                "passages": [{"a": "bath", "b": "hall", "contact": {
                    "entity_id": "binary_sensor.graph_door", "node_status": "sensor.graph_node",
                    "last_seen": "sensor.graph_seen"}}]}
        graph.write_text(__import__("json").dumps(data))
        self.va.OCC["passage_graph"] = str(graph)
        self.occ({"hall": "occupied"})
        self.S("binary_sensor.graph_door", "off", ago=3600)
        self.S("sensor.graph_node", "asleep", ago=3600)
        self.S("sensor.graph_seen", datetime.fromtimestamp(self.now[0] - 3600).astimezone().isoformat(), ago=3600)
        clearance = self.p.request_clearance(["Bath"])
        self.assertTrue(clearance["allowed"], clearance)
        self.S("sensor.graph_node", "dead")
        self.assertFalse(self.p.request_clearance(["Bath"])["allowed"])
        data["segments"]["upstairs"].pop("Bath")
        graph.write_text(__import__("json").dumps(data))
        self.p._passage_cache = None
        self.assertIn("do not exactly match", self.p.request_clearance(["Bath"])["why"])

    def test_requested_run_ignores_remote_resident_but_pauses_and_resumes_for_local_intrusion(self):
        self.va.ROOM_LEVEL_REQUESTS = True                  # the opt-in room-level rule
        self.S("input_boolean.up_autopilot", "off")
        self.occ({"bedroom": "occupied"})
        self.button(rooms=["Bath"], request_id="route-bath")
        self.assertIsNotNone(self.run_until_start()[0])
        self.S("vacuum.up", "cleaning")
        self.S("binary_sensor.up_cleaning", "on")
        self.assertNotIn("vacuum.pause", [svc for svc, _ in self.tick(10)])
        self.occ({"bedroom": "occupied", "hall": "occupied"})
        self.assertIn("vacuum.pause", [svc for svc, _ in self.tick()])
        self.assertEqual(self.p.D["phase"], "paused")
        self.S("vacuum.up", "paused")
        self.occ({"bedroom": "occupied"})
        self.assertNotIn("vacuum.send_command", [svc for svc, _ in self.tick(self.va.RESUME_QUIET_S - 1)])
        self.assertIn("vacuum.send_command", [svc for svc, _ in self.tick(2)])

    def test_requested_run_rechecks_room_clearance_before_its_next_segment(self):
        self.va.ROOM_LEVEL_REQUESTS = True                  # the opt-in room-level rule
        self.va.OCC["request_clearance"]["Study"] = {"complete": True, "rooms": ["study"], "passages": []}
        self.p.D.update(phase="between", run_kind="request", groups=[
            {"mode": "smart_mode", "rooms": ["Bath"]}, {"mode": "smart_mode", "rooms": ["Study"]}],
            gi=0, between_since=self.now[0], run_started=self.now[0] - 300, pauses=[], saved={})
        self.occ({"study": "occupied", "bedroom": "occupied"})
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick()])
        self.assertEqual(self.p.D["phase"], "between")
        self.occ({"bedroom": "occupied"})
        self.assertIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick()])
        self.assertEqual(self.p.D["gi"], 1)

    def test_requested_run_pauses_when_its_live_route_room_is_unknown(self):
        self.va.ROOM_LEVEL_REQUESTS = True                  # the opt-in room-level rule
        self.S("input_boolean.up_autopilot", "off")
        self.occ({"bedroom": "occupied"})
        self.button(rooms=["Bath"], request_id="unknown-route")
        self.assertIsNotNone(self.run_until_start()[0])
        self.S("vacuum.up", "cleaning")
        self.S("binary_sensor.up_cleaning", "on")
        self.S("sensor.up_room", "unknown")
        self.assertIn("vacuum.pause", [svc for svc, _ in self.tick(10)])
        self.assertEqual(self.p.D["phase"], "paused")

    def button(self, gesture="single", rooms=None, request_id="press-1"):
        return self.p.button_request({"gesture": gesture, "rooms": rooms or [], "request_id": request_id})

    def clean_now(self, gesture="double", rooms=None, request_id="press-1"):
        """Immediate work. A press reaches it only as the deliberate double press; single and long only mark.

        Whole-floor ("long") work can still sit in a saved queue, so those tests place it there directly.
        """
        if gesture == "long":
            selected, whole_floor, skipped = self.p.long_selection(rooms or [])
            self.p.D.setdefault("manual_queue", [])
            return self.p._queue_clean_now("long", selected, whole_floor, rooms or [], skipped, request_id,
                                           self.now[0], {"rooms": rooms or []})
        return self.button("double", rooms, request_id)

    def finish_manual_clean(self):
        self.S("vacuum.up", "cleaning")
        self.S("binary_sensor.up_cleaning", "on")
        self.tick(10)
        self.tick(70)                                                # confirmed real cleaning, not a failed launch
        self.S("vacuum.up", "returning")
        self.tick(10)
        self.S("vacuum.up", "docked")
        self.S("binary_sensor.up_cleaning", "off")
        self.tick(10)
        self.tick(61)                                                # one minute docked confirms completion

    def test_a_single_press_only_marks_however_often_and_a_double_press_cleans_now(self):
        one = self.button(rooms=["Bath"], request_id="one")
        self.assertEqual(one["action"], "queued_when_vacant")
        self.assertEqual(self.button(rooms=["Bedroom"], request_id="one"), one)
        self.assertEqual(self.p.D["manual_queue"], [])
        again = self.button(rooms=["Bath"], request_id="one-again")   # a new press on a room already marked
        self.assertEqual((again["action"], again["why"]), ("queued_when_vacant", "already queued for the next vacancy"))
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertEqual(set(self.p.room_requests()), {"Bath"})
        two = self.button("double", ["Bath"], "two")
        self.assertEqual(two["action"], "clean_now_queued")
        self.assertEqual([x["id"] for x in self.p.D["manual_queue"]], ["two"])
        self.p.save()
        saved = __import__("json").loads(self.p.path.read_text())
        self.assertEqual([x["id"] for x in saved["manual_queue"]], ["two"])
        self.assertEqual(saved["manual_seen"]["one"]["response"], one)

        calls = self.tick()
        launch = next(d for svc, d in calls if svc == "script.vacuum_clean_rooms")
        self.assertEqual(launch["rooms"], ["Bath"])
        self.assertEqual(self.p.D["manual_active"], "two")

    def test_map_vacancy_on_and_off_are_idempotent_and_preserve_clean_now(self):
        self.S("input_text.up_requests", '{"Hall": %d}' % (self.now[0] - 60))
        added = self.button("map_vacant_on", ["Bath"], "map-vacant-on")
        self.assertEqual(added["changed"], ["Bath"])
        self.assertEqual(set(self.p.room_requests()), {"Hall", "Bath"})
        self.assertEqual(self.button("map_vacant_on", ["Bedroom"], "map-vacant-on"), added)
        immediate = self.button("map_now_on", ["Bath"], "map-now-on")
        self.assertEqual(immediate["changed"], ["Bath"])
        self.assertEqual(self.posts[-1][2]["manual_queue"][0]["source"], "map")
        self.S("input_text.up_requests", '{"Bath": %d, "Hall": %d}' % (self.now[0], self.now[0] - 60))
        removed = self.button("map_vacant_off", ["Bath"], "map-vacant-off")
        self.assertEqual(removed["changed"], ["Bath"])
        self.assertEqual(set(self.p.room_requests()), {"Hall"})
        self.assertEqual(self.p.D["manual_queue"][0]["rooms"], ["Bath"])
        self.assertFalse(self.posts[-1][2]["segments"]["Bath"]["requested"])
        calls = len(self.calls)
        again = self.button("map_vacant_off", ["Bath"], "map-vacant-off-again")
        self.assertEqual(again["changed"], [])
        self.assertEqual(len(self.calls), calls)                       # a mirrored Off is a no-op
        self.assertNotIn("vacuum.return_to_base", [service for service, _ in self.calls])

    def test_map_vacancy_off_reports_but_does_not_interrupt_an_active_request(self):
        self.S("input_text.up_requests", '{"Bath": %d, "Hall": %d}' % (self.now[0] - 30, self.now[0] - 60))
        self.p.D.update(phase="running", run_kind="request", gi=0,
                        groups=[{"mode": "vacuum", "rooms": ["Bath"]}])
        result = self.button("map_vacant_off", ["Bath"], "active-vacant-off")
        self.assertEqual(result["active_finishing"], ["Bath"])
        self.assertEqual(self.p.D["groups"], [{"mode": "vacuum", "rooms": ["Bath"]}])
        self.assertEqual(set(self.p.room_requests()), {"Hall"})
        self.assertNotIn("vacuum.return_to_base", [service for service, _ in self.calls])

    def test_map_vacancy_off_removes_an_unlaunched_future_request_group(self):
        self.S("input_boolean.up_autopilot", "off")
        self.S("input_text.up_requests", '{"Bath": %d, "Hall": %d}' % (self.now[0] - 30, self.now[0] - 60))
        self.p.D.update(phase="between", run_kind="request", gi=0,
                        groups=[{"mode": "vacuum", "rooms": ["Bath"]},
                                {"mode": "vacuum", "rooms": ["Hall"]}],
                        saved={}, runs=[], pauses=[], run_started=self.now[0] - 300)
        result = self.button("map_vacant_off", ["Hall"], "future-vacant-off")
        self.assertEqual(result["future_withdrawn"], ["Hall"])
        self.assertEqual(result["active_finishing"], [])
        self.assertEqual(self.p.D["phase"], "idle")
        self.assertEqual(self.p.D["groups"], [])
        self.assertNotIn("script.vacuum_clean_rooms", [service for service, _ in self.calls])

    def test_back_to_autopilot_withdraws_both_requests_and_publishes_the_plan(self):
        """Ben 12-04: the room panel's three-way plan, and an explicit return to the autopilot's judgement."""
        self.S("input_text.up_requests", '{"Hall": %d}' % (self.now[0] - 60))
        self.button("map_now_on", ["Bath"], "now-bath")
        self.button("map_vacant_on", ["Bath"], "vacant-bath")
        self.S("input_text.up_requests", '{"Bath": %d, "Hall": %d}' % (self.now[0], self.now[0] - 60))
        self.p.publish({}, "docked", None)
        rows = self.posts[-1][2]["segments"]
        self.assertEqual((rows["Bath"]["plan"], rows["Hall"]["plan"], rows["Study"]["plan"]), ("now", "vacant", "auto"))
        calls = len(self.calls)
        result = self.button("map_auto", ["Bath"], "auto-bath")
        self.assertEqual((result["action"], result["changed"]), ("map_auto", ["Bath"]))
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertEqual(set(self.p.room_requests()), {"Hall"})
        self.assertEqual(self.button("map_auto", ["Bath"], "auto-bath"), result)     # idempotent by request id
        robot = [svc for svc, _ in self.calls[calls:] if svc.startswith("vacuum.") or svc.startswith("script.")]
        self.assertEqual(robot, [])                                                  # no robot command
        self.S("input_text.up_requests", '{"Hall": %d}' % (self.now[0] - 60))
        self.p.publish({}, "docked", None)
        self.assertEqual(self.posts[-1][2]["segments"]["Bath"]["plan"], "auto")

    def test_back_to_autopilot_says_when_a_whole_floor_clean_now_keeps_the_room(self):
        """Review 19941: a queued whole-floor Clean now cannot be split, so the reply must not claim success."""
        self.p.D["manual_queue"] = [{"id": "floor", "rooms": [], "whole_floor": True, "gesture": "long"}]
        result = self.button("map_auto", ["Bath"], "auto-floor")
        self.assertFalse(result["ok"])
        self.assertEqual(result["whole_floor_unchanged"], ["Bath"])
        self.assertIn("whole-floor Now", result["why"])
        self.assertTrue(result["why"].startswith("Not fully back"))
        self.p.publish({}, "docked", None)
        self.assertEqual(self.posts[-1][2]["segments"]["Bath"]["plan"], "now")

    def test_access_names_closed_doors_and_an_uncertain_sealed_room(self):
        """Review 19941: closed entrances hold even Clean now, so the panel must not say the robot can go in."""
        self.S("binary_sensor.study_hall_door", "off")
        self.S("binary_sensor.study_bath_door", "off")
        self.occ({})
        self.p.publish({}, "docked", None)
        access = self.posts[-1][2]["segments"]["Study"]["access"]
        self.assertEqual((access["ok"], [r["kind"] for r in access["reasons"] if not r.get("timing")]),
                         (False, ["closed"]))
        self.occ({"study": "uncertain"})
        self.p.publish({}, "docked", None)
        texts = {r["kind"]: r["text"] for r in self.posts[-1][2]["segments"]["Study"]["access"]["reasons"]
                 if not r.get("timing")}
        self.assertEqual(texts, {"occupied": "someone may be in the room", "closed": "its doors are closed"})
        self.occ({"study": "occupied"})
        self.p.publish({}, "docked", None)
        texts = {r["kind"]: r["text"] for r in self.posts[-1][2]["segments"]["Study"]["access"]["reasons"]}
        self.assertEqual(texts["occupied"], "someone is in the room")

    def test_operator_hold_refuses_back_to_autopilot_before_any_change(self):
        self.button("map_vacant_on", ["Bath"], "vacant-bath")
        before = dict(self.p.room_requests())
        self.p.operator_hold = "held by hand"
        self.assertFalse(self.button("map_auto", ["Bath"], "auto-held")["ok"])
        self.assertEqual(dict(self.p.room_requests()), before)
        self.assertNotIn("auto-held", self.p.D["manual_seen"])

    def test_mark_ready_records_a_receipt_and_moves_nothing(self):
        """The tidiness slider's middle stop: ready for the robot, without a request and without a robot command."""
        self.tidy["bath"] = {"state": "untidy"}                    # Messy; a Tidy tile is refused (test_vacuum_button_api)
        calls = len(self.calls)
        self.assertFalse(self.button("mark_ready", ["Bath"], "ready-no-tile")["ok"])   # needs the floorplan room
        body = {"gesture": "mark_ready", "rooms": ["Bath"], "map_room": "bath", "request_id": "ready-bath"}
        self.p.operator_hold = "held by hand"                       # a hold stops the robot, not tidiness marks
        result = self.p.button_request(body)
        self.assertEqual((result["ok"], result["action"]), (True, "marked_ready"))
        self.assertEqual(self.p.D["manual_seen"]["ready-bath"]["map_rooms"], ["bath"])
        self.assertEqual(self.p.button_request(body), result)        # idempotent by request id
        self.assertFalse(self.button("map_now_on", ["Bath"], "now-held")["ok"])
        self.p.operator_hold = None
        self.assertEqual((self.p.D["manual_queue"], set(self.p.room_requests())), ([], set()))
        robot = [svc for svc, _ in self.calls[calls:] if svc.startswith("vacuum.") or svc.startswith("script.")]
        self.assertEqual(robot, [])

    def test_access_lists_every_reason_with_its_control(self):
        self.S("input_boolean.bedroom_guest", "on")
        self.p.operator_hold = "held by hand"
        self.p.publish({"operator_hold": True, "why": "held by hand"}, "docked", None)
        access = self.posts[-1][2]["segments"]["Bedroom"]["access"]
        self.assertFalse(access["ok"])
        kinds = {r["kind"]: r for r in access["reasons"] if not r.get("timing")}
        self.assertEqual(set(kinds), {"operator_hold", "guest"})
        self.assertEqual((kinds["guest"]["entity"], kinds["guest"]["toggle"]), ("input_boolean.bedroom_guest", True))
        self.p.operator_hold = None
        self.S("input_boolean.bedroom_guest", "off")
        self.p.publish({}, "docked", None)
        access = self.posts[-1][2]["segments"]["Bath"]["access"]
        self.assertTrue(access["ok"])
        self.assertTrue(all(r.get("timing") for r in access["reasons"]))

    def test_presence_uses_the_autopilot_threshold_and_skips_room_level_requests(self):
        """ha-5 20087: the 10-minute settled-elsewhere threshold, not a fixed 20; and a room-level Clean when vacant
        does not wait for the whole floor, so it gets no floor presence reason."""
        self.occ({})
        self.settled_elsewhere(vacancy_s=12 * 60)
        self.p.D["occ_quiet_since"] = self.now[0] - 12 * 60
        self.p.publish({}, "docked", None)
        self.assertEqual(self.posts[-1][2]["segments"]["Bath"]["access"]["reasons"], [])
        self.p.D["occ_quiet_since"] = self.now[0] - 4 * 60
        self.p.publish({}, "docked", None)
        reasons = self.posts[-1][2]["segments"]["Bath"]["access"]["reasons"]
        self.assertEqual([r["text"] for r in reasons], ["upstairs quiet 4 of 10 min"])
        self.va.ROOM_LEVEL_REQUESTS = True
        self.button("map_vacant_on", ["Bath"], "vacant-bath")
        self.p.publish({}, "docked", None)
        rows = self.posts[-1][2]["segments"]
        self.assertEqual(rows["Bath"]["access"]["reasons"], [])
        self.assertEqual([r["kind"] for r in rows["Hall"]["access"]["reasons"]], ["presence"])

    def test_summary_carries_what_stops_the_robot_and_what_it_waits_for(self):
        """Ben 12-04 dropped the access rows; one line says it, in his words (Messy, Vacuumable, Tidy)."""
        self.S("binary_sensor.study_hall_door", "off")
        self.S("binary_sensor.study_bath_door", "off")
        self.occ({"hall": "occupied"})
        self.p.publish({}, "docked", None)
        rows = self.posts[-1][2]["segments"]
        self.assertTrue(rows["Study"]["summary"].startswith("Its doors are closed; "))
        self.assertIn("; waits: someone is on upstairs", rows["Study"]["summary"])
        self.assertEqual(rows["Bath"]["summary"][:1], rows["Bath"]["summary"][:1].upper())
        self.tidy["bedroom"] = {"state": "untidy"}                  # ha-5 20148: both reasons show, whichever wins why
        self.S("input_boolean.bedroom_guest", "on")
        self.p.publish({}, "docked", None)
        row = self.posts[-1][2]["segments"]["Bedroom"]
        self.assertEqual(row["summary"].count(row["why"]), 1)
        self.assertIn("Messy (bedroom)", row["summary"])  # the reason why does not state still shows

    def test_sleep_protection_is_named_but_not_offered_as_a_toggle(self):
        self.va.SLEEP_PROTECTION = {"Bedroom": "binary_sensor.resting"}
        self.S("binary_sensor.resting", "on")
        self.p.publish({}, "docked", None)
        sleep = [r for r in self.posts[-1][2]["segments"]["Bedroom"]["access"]["reasons"] if r["kind"] == "sleep"]
        self.assertEqual([(r["entity"], r["toggle"]) for r in sleep], [("binary_sensor.resting", False)])

    def test_access_shows_floor_presence_as_timing_without_closing_the_room(self):
        """HA 19947: the panel derives nothing, so what holds the autopilot is named too, marked as timing:
        it delays the autopilot and Clean when vacant but does not stop a Clean now."""
        self.occ({"hall": "occupied"})
        self.p.publish({}, "docked", None)
        access = self.posts[-1][2]["segments"]["Bath"]["access"]
        self.assertTrue(access["ok"])
        self.assertEqual([(r["kind"], r["timing"]) for r in access["reasons"]], [("presence", True)])
        self.assertTrue(access["reasons"][0]["text"].startswith("someone is on upstairs"))
        self.occ({}, fresh=False)                                       # tracker unavailable: named, fails closed
        self.p.publish({}, "docked", None)
        reasons = self.posts[-1][2]["segments"]["Bath"]["access"]["reasons"]
        self.assertEqual([r["kind"] for r in reasons], ["presence"])
        self.assertIn("tracker unavailable", reasons[0]["text"])

    def test_map_now_off_removes_only_selected_queued_rooms(self):
        self.button("map_vacant_on", ["Bath"], "keep-vacant")
        self.button("map_now_on", ["Bath", "Bedroom"], "now-pair")
        self.button("map_now_on", ["Hall"], "now-hall")
        removed = self.button("map_now_off", ["Bath"], "now-bath-off")
        self.assertEqual(removed["changed"], ["Bath"])
        self.assertEqual([item["rooms"] for item in self.p.D["manual_queue"]], [["Bedroom"], ["Hall"]])
        self.assertIn("Bath", self.p.room_requests())                 # the vacancy kind is independent
        self.assertNotIn("vacuum.return_to_base", [service for service, _ in self.calls])

    def test_map_now_on_queues_behind_busy_work_without_cancelling_it(self):
        self.p.D.update(phase="running", run_kind="auto", gi=0,
                        groups=[{"mode": "vacuum", "rooms": ["Hall"]}])
        self.S("vacuum.up", "cleaning")
        self.S("binary_sensor.up_cleaning", "on")
        result = self.button("map_now_on", ["Bath"], "busy-map-on")
        self.assertEqual(result["changed"], ["Bath"])
        self.assertIn("behind current robot work", result["why"])
        self.assertEqual(self.p.D["groups"], [{"mode": "vacuum", "rooms": ["Hall"]}])
        self.assertEqual(self.p.D["manual_queue"][0]["rooms"], ["Bath"])
        self.assertNotIn("vacuum.return_to_base", [service for service, _ in self.calls])

    def test_map_now_uses_one_shared_named_queue_with_physical_requests(self):
        self.p.D["manual_queue"] = [{"id": "remote-press", "gesture": "single", "source": "physical",
                                      "rooms": ["Bath"], "whole_floor": False}]
        added = self.button("map_now_on", ["Bath"], "map-overlap")
        self.assertEqual(added["changed"], [])
        self.assertEqual([item["source"] for item in self.p.D["manual_queue"]], ["physical"])
        removed = self.button("map_now_off", ["Bath"], "map-overlap-off")
        self.assertEqual(removed["changed"], ["Bath"])
        self.assertEqual(self.p.D["manual_queue"], [])

    def test_map_now_row_drops_if_other_work_already_cleaned_it(self):
        self.S("input_boolean.up_autopilot", "off")
        self.p.D["manual_queue"] = [{"id": "map-later", "gesture": "map_now_on", "source": "map",
                                      "rooms": ["Bath"], "created": self.now[0] - 60,
                                      "whole_floor": False, "attempts": 0, "next_attempt": 0}]
        self.p.D["visits"]["Bath"] = self.now[0]
        calls = self.tick()
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertNotIn("script.vacuum_clean_rooms", [service for service, _ in calls])

    def test_map_now_off_does_not_dock_an_active_room_and_removes_future_groups(self):
        self.p.D.update(phase="running", run_kind="manual", manual_active="active-map", gi=0,
                        groups=[{"mode": "vacuum", "rooms": ["Bath"]},
                                {"mode": "vacuum", "rooms": ["Bedroom"]}],
                        manual_queue=[{"id": "active-map", "gesture": "map_now_on",
                                       "rooms": ["Bath", "Bedroom"], "whole_floor": False},
                                      {"id": "later", "gesture": "map_now_on",
                                       "rooms": ["Hall"], "whole_floor": False}])
        removed = self.button("map_now_off", ["Bath", "Bedroom"], "active-off")
        self.assertEqual(removed["active_finishing"], ["Bath"])
        self.assertEqual(removed["changed"], ["Bath", "Bedroom"])
        self.assertEqual(self.p.D["groups"], [{"mode": "vacuum", "rooms": ["Bath"]}])
        self.assertEqual([item["rooms"] for item in self.p.D["manual_queue"]], [["Hall"]])
        self.assertNotIn("vacuum.return_to_base", [service for service, _ in self.calls])

    def test_map_now_off_leaves_native_whole_floor_work_alone(self):
        self.p.D["manual_queue"] = [{"id": "physical-long", "gesture": "long", "rooms": list(self.va.SEGMENTS),
                                      "whole_floor": True, "native_requested": True}]
        result = self.button("map_now_off", ["Bath"], "map-off-whole")
        self.assertEqual(result["whole_floor_unchanged"], ["Bath"])
        self.assertEqual(self.p.D["manual_queue"][0]["rooms"], list(self.va.SEGMENTS))
        self.assertNotIn("vacuum.return_to_base", [service for service, _ in self.calls])

    def test_map_now_off_updates_a_segmented_long_press_source_selection(self):
        self.tidy["bath"] = {"state": "untidy"}
        item = {"id": "physical-long", "gesture": "long", "source": "physical",
                "rooms": ["Study", "Hall"], "requested_rooms": [],
                "whole_floor": False, "native_requested": True}
        self.p.D["manual_queue"] = [item]
        result = self.button("map_now_off", ["Study"], "map-off-study")
        self.assertEqual(result["changed"], ["Study"])
        self.assertEqual(item["requested_rooms"], ["Hall"])
        self.assertFalse(item["native_requested"])
        self.tidy["bath"] = {"state": "tidy"}                         # becoming safe cannot widen the frozen job
        calls = self.tick()
        launch = next(data for service, data in calls if service == "script.vacuum_clean_rooms")
        self.assertEqual(launch["rooms"], ["Hall"])

    def test_long_press_marks_the_floor_and_never_cleans_now_however_often(self):
        self.button(rooms=["Bath"], request_id="one")
        with patch.object(self.p, "long_selection", return_value=(["Bath", "Hall"], False, [])):
            result = self.button("long", [], "two")
            self.assertEqual((result["action"], result["why"]), ("queued_when_vacant", "queued for the next vacancy"))
            self.assertEqual(set(self.p.room_requests()), {"Bath", "Hall"})
            again = self.button("long", [], "three")          # every room is already marked: still no clean
        self.assertEqual((again["action"], again["rooms"], again["why"]),
                         ("queued_when_vacant", ["Bath", "Hall"], "already queued for the next vacancy"))
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertNotIn("vacuum.start", [svc for svc, _ in self.calls])

    def test_double_press_cleans_now_without_a_vacancy_mark(self):
        result = self.button("double", ["Bath", "Hall"], "now")
        self.assertEqual(result["action"], "clean_now_queued")
        self.assertEqual(self.p.room_requests(), {})          # it is not also left waiting for a vacancy
        self.assertEqual([x["rooms"] for x in self.p.D["manual_queue"]], [["Bath", "Hall"]])

    def test_two_simultaneous_distinct_events_are_atomic_and_retry_replays_first_result(self):
        gate = threading.Barrier(2)
        def press(request_id):
            gate.wait()
            with self.p.lock:
                return request_id, self.button(rooms=["Bath"], request_id=request_id)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(press, ("race-a", "race-b")))
        self.assertEqual([r["action"] for r in results.values()], ["queued_when_vacant"] * 2)   # neither starts a clean
        self.assertEqual({r["why"] for r in results.values()},
                         {"queued for the next vacancy", "already queued for the next vacancy"})
        self.assertEqual(self.p.D["manual_queue"], [])
        first_id = next(k for k, r in results.items() if r["why"] == "queued for the next vacancy")
        calls_before = list(self.calls)
        with self.p.lock:
            self.assertEqual(self.button(rooms=["Bedroom"], request_id=first_id), results[first_id])
        self.assertEqual(self.calls, calls_before)

    def test_busy_robot_precedence_cancels_and_docks_instead_of_marking_or_promoting(self):
        self.S("vacuum.up", "cleaning")
        self.S("binary_sensor.up_cleaning", "on")
        result = self.button(rooms=["Bath"])
        self.assertEqual(result["action"], "cancelled_and_docking")
        self.assertEqual(self.p.room_requests(), {})
        self.assertIn(("vacuum.return_to_base", {"entity_id": "vacuum.up"}), self.calls)

    def test_busy_precedes_an_empty_long_selection(self):
        self.va.SLEEP_PROTECTION = {name: "binary_sensor.everyone_sleeping" for name in self.va.SEGMENTS}
        self.S("binary_sensor.everyone_sleeping", "on")
        self.S("vacuum.up", "cleaning")
        self.S("binary_sensor.up_cleaning", "on")
        result = self.button("long", [], "busy-long")
        self.assertEqual(result["action"], "cancelled_and_docking")
        self.assertIn(("vacuum.return_to_base", {"entity_id": "vacuum.up"}), self.calls)

    def test_idle_maintenance_probe_allows_without_scheduling_and_retry_is_stable(self):
        result = self.button("maintenance_probe", [], "maint-idle")
        self.assertEqual(result, {"ok": True, "action": "maintenance_allowed", "rooms": [],
                                  "why": "Upstairs robot has no committed or preparing work"})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertEqual(self.p.room_requests(), {})
        self.S("vacuum.up", "cleaning")
        self.assertEqual(self.button("maintenance_probe", [], "maint-idle"), result)
        self.assertEqual(self.calls, [])

    def test_busy_maintenance_probe_cancels_once_and_retries_without_another_command(self):
        self.S("vacuum.up", "paused")
        self.S("binary_sensor.up_cleaning", "on")
        result = self.button("maintenance_probe", [], "maint-busy")
        self.assertEqual(result["action"], "cancelled_and_docking")
        self.assertEqual([svc for svc, _ in self.calls], ["vacuum.return_to_base"])
        self.assertEqual(self.button("maintenance_probe", [], "maint-busy"), result)
        self.assertEqual([svc for svc, _ in self.calls], ["vacuum.return_to_base"])

    def test_failed_manual_launch_stays_at_fifo_head_and_retries(self):
        self.H[OCC]["attributes"]["floors"]["upstairs"]["since"] = self.now[0] - self.va.START_QUIET_S
        self.clean_now(rooms=["Bath"])
        self.tick()
        self.tick(301)                                               # never entered cleaning
        head = self.p.D["manual_queue"][0]
        self.assertEqual(head["attempts"], 1)
        self.assertIn("never started", head["last_failure"])
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick(299)])
        calls = self.tick(2)
        self.assertIn("script.vacuum_clean_rooms", [svc for svc, _ in calls])

    def test_acknowledged_long_dock_preparation_never_requeues(self):
        self.clean_now(rooms=["Bath"])
        self.tick()
        self.S("binary_sensor.up_cleaning", "on")
        self.tick(180)
        self.tick(180)
        self.assertEqual(self.p.D["phase"], "running")
        self.assertEqual(self.p.D["manual_queue"][0]["attempts"], 0)
        self.S("binary_sensor.up_cleaning", "off")
        self.tick(10)
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertEqual(self.p.D["phase"], "idle")

    def test_retry_of_explicit_room_does_not_require_floor_vacancy(self):
        self.clean_now(rooms=["Bath"])
        self.tick()
        self.tick(301)
        self.occ({"bedroom": "occupied"})
        self.assertIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick(301)])

    def test_explicit_tidy_override_waits_for_sleep_and_closed_entrances(self):
        self.va.SLEEP_PROTECTION = {"Study": "binary_sensor.resting"}
        self.tidy["study"] = {"state": "untidy"}
        self.occ({"study": "occupied"})
        self.S("binary_sensor.resting", "on")
        self.clean_now(rooms=["Study"])
        self.assertIn("sleep protection", self.p.manual_wait("docked", "off", self.now[0]))
        self.S("binary_sensor.resting", "off")
        self.S("binary_sensor.study_hall_door", "off")
        self.S("binary_sensor.study_bath_door", "off")
        self.assertIn("entrances", self.p.manual_wait("docked", "off", self.now[0]))
        self.S("binary_sensor.study_hall_door", "on")
        self.assertIn("script.vacuum_clean_rooms", [svc for svc, _ in self.tick()])
        self.assertEqual(self.tidy["study"]["state"], "untidy")

    def test_long_press_skips_a_protected_sleeper(self):
        self.va.SLEEP_PROTECTION = {"Bedroom": "binary_sensor.resting"}
        self.S("binary_sensor.resting", "on")
        self.assertNotIn("Bedroom", self.clean_now("long", [], "sleeper")["rooms"])
        self.assertFalse(self.p.D["manual_queue"][0]["whole_floor"])

    def test_press_during_active_manual_job_cancels_it_and_does_not_retry(self):
        self.clean_now(rooms=["Bath"], request_id="original")
        self.tick()
        self.S("vacuum.up", "cleaning")
        self.tick(10)
        self.S("vacuum.up", "error")
        self.tick(80)
        stopped = self.button(rooms=["Bath"], request_id="second-press")
        self.assertEqual(stopped["action"], "cancelled_and_docking")
        self.S("vacuum.up", "docked")
        self.tick(10)
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertIn("physical Clean button", self.p.D["runs"][-1]["why"])

    def test_explicit_cancel_clears_future_flags_once_even_across_reload(self):
        self.button(rooms=["Bath"])
        self.button(rooms=["Hall"], request_id="later")
        got = self.button("cancel", request_id="clear")
        self.assertEqual(got["rooms"], ["Bath", "Hall"])
        self.assertEqual(got["action"], "cancelled_and_docking")
        self.assertEqual(self.p.D["phase"], "idle")
        self.assertEqual(self.p.room_requests(), {})
        self.p.D = __import__("json").loads(self.p.path.read_text())
        self.assertEqual(self.button("cancel", request_id="clear"), got)
        self.assertEqual(self.p.D["manual_queue"], [])

    def test_cancel_of_future_preference_docks_but_never_starts_robot(self):
        self.button(rooms=["Bath"])
        self.assertTrue(self.button("cancel", request_id="clear")["ok"])
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertEqual(self.p.D["phase"], "idle")
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in self.calls])
        self.assertIn(("vacuum.return_to_base", {"entity_id": "vacuum.up"}), self.calls)

    def test_long_press_skips_accessible_untidy_and_other_blocked_rooms(self):
        self.tidy["bath"] = {"state": "untidy"}
        self.S("input_boolean.bedroom_guest", "on")
        result = self.clean_now("long", [], "whole-1")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rooms"], ["Hall", "Study", "Study Closet"])
        self.assertIn("Bath (messy)", result["why"])
        self.assertIn("Bedroom", result["why"])
        calls = self.tick()
        launch = next(d for svc, d in calls if svc == "script.vacuum_clean_rooms")
        self.assertEqual(launch["rooms"], ["Hall"])
        self.assertEqual([g["rooms"] for g in self.p.D["groups"]], [["Hall"], ["Study"], ["Study Closet"]])

    def test_queued_native_floor_rechecks_untidy_rooms_at_launch(self):
        result = self.clean_now("long", [], "whole-later")
        self.assertEqual(result["rooms"], ["Hall", "Bedroom", "Bath", "Study", "Study Closet"])
        self.assertTrue(self.p.D["manual_queue"][0]["whole_floor"])
        self.tidy["bath"] = {"state": "untidy"}
        calls = self.tick()
        self.assertNotIn("vacuum.start", [svc for svc, _ in calls])
        launch = next(d for svc, d in calls if svc == "script.vacuum_clean_rooms")
        self.assertEqual(launch["rooms"], ["Hall"])
        self.assertFalse(self.p.D["manual_queue"][0]["whole_floor"])
        self.assertTrue(self.p.D["manual_queue"][0]["one_at_time"])

    def test_long_press_uses_genuine_whole_floor_when_no_accessible_room_is_untidy(self):
        self.tidy["study"] = {"state": "untidy"}
        self.S("binary_sensor.study_hall_door", "off")
        self.S("binary_sensor.study_bath_door", "off")
        result = self.clean_now("long", [], "whole-2")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rooms"], ["Hall", "Bedroom", "Bath"])
        self.assertTrue(self.p.D["manual_queue"][0]["whole_floor"])
        calls = self.tick()
        self.assertIn(("vacuum.start", {"entity_id": "vacuum.up"}), calls)
        self.assertNotIn("script.vacuum_clean_rooms", [svc for svc, _ in calls])

    def test_long_press_segments_around_an_accessible_standing_exclusion(self):
        self.S("input_boolean.bedroom_guest", "on")
        result = self.clean_now("long", [], "whole-blocked")
        self.assertTrue(result["ok"])
        self.assertFalse(self.p.D["manual_queue"][0]["whole_floor"])
        self.assertEqual(result["rooms"], ["Hall", "Bath", "Study", "Study Closet"])
        self.assertIn("Bedroom", result["why"])
        calls = self.tick()
        self.assertNotIn("vacuum.start", [svc for svc, _ in calls])
        launch = next(d for svc, d in calls if svc == "script.vacuum_clean_rooms")
        self.assertEqual(launch["rooms"], ["Hall"])

    def test_button_validation_rejects_unknown_rooms_and_empty_short_gestures(self):
        self.assertFalse(self.button(rooms=["Not a room"])["ok"])
        self.assertFalse(self.button(rooms=[])["ok"])
        self.assertFalse(self.p.button_request({"gesture": "triple", "rooms": ["Bath"], "request_id": "x"})["ok"])

    def gives_up_at_once(self):
        launch, _ = self.run_until_start()
        self.assertIsNotNone(launch)
        self.S("vacuum.up", "cleaning")
        self.S("binary_sensor.up_cleaning", "on")
        self.tick(10)
        self.S("vacuum.up", "returning")
        self.tick(10)
        self.S("vacuum.up", "docked")
        self.S("binary_sensor.up_cleaning", "off")
        self.S("select.up_map", "Map 2")              # it flips itself back to the other map
        for _ in range(4):
            self.tick()

    def test_a_robot_that_gives_up_at_once_is_a_failed_start_and_backs_off(self):
        # 11-18: on its old map the robot cleaned 14 s, went home, and the status said "done" with the rooms still due
        self.gives_up_at_once()
        self.assertEqual(self.p.D["phase"], "idle")
        why = self.p.D["runs"][-1]["why"]
        self.assertIn("gave up after", why)
        self.assertIn("'Map 2'", why)
        self.S("select.up_map", "Upstairs")
        self.assertIsNone(self.run_until_start()[0])             # no retry every quiet window
        self.assertIn("start(s) failed", self.posts[-1][2]["why"])
        self.assertIn("gave up after", self.posts[-1][2]["last_run"])

    def test_a_room_pressed_after_the_failure_still_goes(self):
        self.gives_up_at_once()
        self.tick(1800)                                          # (the usual 30 minutes between attempts)
        self.S("input_text.up_requests", '{"Bath": %d}' % self.now[0])
        self.assertIsNotNone(self.run_until_start()[0])

    def test_the_status_says_what_it_waits_for(self):
        self.occ({"bedroom": "still"})
        self.tick()
        self.assertTrue(self.posts[-1][2]["why"].startswith("waiting for upstairs to be empty"), self.posts[-1][2]["why"])

    def test_pin_map_puts_a_docked_robot_back_on_its_map(self):
        self.va.PIN_MAP = True
        self.S("select.up_map", "Map 2")
        calls = self.tick()
        self.assertIn(("select.select_option", {"entity_id": "select.up_map", "option": "Upstairs"}), calls)
        self.assertNotIn("select.select_option", [c[0] for c in self.tick()])   # not every tick
        self.S("vacuum.up", "cleaning")
        self.assertNotIn("select.select_option", [c[0] for c in self.tick(120)])   # never while it drives

    def test_a_known_other_map_is_never_changed_while_the_dock_is_busy_with_the_robot(self):
        self.va.PIN_MAP, self.va.STATUS = True, "sensor.up_status"
        self.S("select.up_map", "Map 2")
        for st in ("washing_the_mop", "emptying_the_bin", "returning_home"):
            self.S("sensor.up_status", st)
            self.assertEqual(self.map_loads(self.tick(90)), [], st)
        self.S("sensor.up_status", "charging_complete")
        self.assertEqual(len(self.map_loads(self.tick(90))), 1)

    def test_a_known_wrong_map_gets_the_same_admission_and_backoff_as_no_map(self):
        """a switch that doesn't take used to be retried every minute: a recurring sound from an idle robot"""
        self.docked_without_a_map()
        self.S("select.up_map", "Map 2")
        self.assertEqual(len(self.map_loads(self.tick())), 1)
        self.assertEqual(sum(len(self.map_loads(self.tick(60))) for _ in range(28)), 0)
        self.assertEqual(len(self.map_loads(self.tick(120))), 1)
        self.p.D.update(phase="between", groups=[{"mode": "smart_mode", "rooms": ["Hall"]}] * 2, gi=0,
                        between_since=self.now[0], run_started=self.now[0], pauses=[], saved={})
        self.occ({"hall": "occupied"})
        self.assertEqual(self.map_loads(self.tick(3 * 3600)), [])   # a run of ours: never mid-run
        self.p.D.update(phase="idle", groups=[], manual_active="press-x")
        self.assertEqual(self.map_loads(self.tick(3 * 3600)), [])   # a request of ours under way

    def map_loads(self, calls):
        return [c for c in calls if c == ("select.select_option", {"entity_id": "select.up_map", "option": "Upstairs"})]

    def docked_without_a_map(self):
        self.va.PIN_MAP, self.va.STATUS = True, "sensor.up_status"
        self.S("sensor.up_status", "charging")
        self.S("select.up_map", "unknown")            # the robot reports no loaded map at all (map flag 63)
        self.S("input_boolean.up_autopilot", "off")   # nothing of ours wants to run

    def test_a_definitely_docked_robot_with_no_map_gets_ours_once_then_rarely(self):
        self.docked_without_a_map()
        self.assertEqual(len(self.map_loads(self.tick())), 1)
        quiet = sum(len(self.map_loads(self.tick(60))) for _ in range(28))
        self.assertEqual(quiet, 0)                    # a load that didn't take is not repeated within 30 min
        self.assertEqual(len(self.map_loads(self.tick(120))), 1)
        self.assertEqual(sum(len(self.map_loads(self.tick(600))) for _ in range(11)), 0)   # then 2 h
        self.assertEqual(len(self.map_loads(self.tick(1200))), 1)
        self.S("select.up_map", "Upstairs")           # it took: back to normal, a later loss starts over
        self.assertEqual(self.map_loads(self.tick()), [])
        self.assertEqual(self.p.D["map_pins"], 0)
        self.S("select.up_map", "unknown")
        self.assertEqual(len(self.map_loads(self.tick())), 1)

    def test_no_map_is_loaded_unless_the_robot_is_definitely_docked_and_idle(self):
        self.docked_without_a_map()
        for e, st in (("sensor.up_status", "washing_the_mop"), ("sensor.up_status", "returning_home"),
                      ("binary_sensor.up_cleaning", "on"), ("binary_sensor.up_cleaning", "unavailable"),
                      ("select.up_map", "unavailable")):
            keep = self.H[e]["state"]
            self.S(e, st)
            self.assertEqual(self.map_loads(self.tick()), [], (e, st))
            self.S(e, keep)
        self.S("vacuum.up", "returning")
        self.assertEqual(self.map_loads(self.tick()), [])
        self.S("vacuum.up", "docked")
        self.p.D.update(phase="between", groups=[{"mode": "smart_mode", "rooms": ["Hall"]}] * 2, gi=0,
                        between_since=self.now[0], run_started=self.now[0], pauses=[], saved={})
        self.occ({"hall": "occupied"})
        self.assertEqual(self.map_loads(self.tick()), [])   # a run of ours: the clean script handles its map

    def test_a_dispatch_waits_for_a_freshly_loaded_map_to_settle(self):
        self.docked_without_a_map()
        self.assertEqual(len(self.map_loads(self.tick())), 1)
        self.S("select.up_map", "Upstairs")
        self.button("map_now_on", ["Hall"], "after-load")
        self.assertNotIn("script.vacuum_clean_rooms", [c[0] for c in self.tick(10)])
        self.assertIn("settle", self.posts[-1][2]["why"])
        self.assertIn("script.vacuum_clean_rooms", [c[0] for c in self.tick(self.va.PIN_SETTLE_S)])

    def test_a_held_clean_now_neither_runs_nor_blocks_new_work_and_is_still_withdrawable(self):
        self.S("input_boolean.up_autopilot", "off")
        self.button("map_now_on", ["Hall", "Bath"], "old-clean-now")
        self.va.HELD_REQUESTS = {"old-clean-now": "kept for the owner to decide"}
        calls = self.tick()
        self.assertNotIn("script.vacuum_clean_rooms", [c[0] for c in calls])
        self.assertEqual(self.p.D["manual_queue"], [])
        self.assertEqual([x["id"] for x in self.p.D["held_manual"]], ["old-clean-now"])
        shown = self.posts[-1][2]["held_requests"]
        self.assertEqual((shown[0]["request_id"], shown[0]["rooms"], shown[0]["why"]),
                         ("old-clean-now", ["Hall", "Bath"], "kept for the owner to decide"))
        added = self.button("map_now_on", ["Hall"], "new-press")      # new work, not swallowed by the held one
        self.assertEqual(added["changed"], ["Hall"])
        launch = [d for svc, d in self.tick(self.va.PIN_SETTLE_S) if svc == "script.vacuum_clean_rooms"]
        self.assertEqual([d["rooms"] for d in launch], [["Hall"]])
        removed = self.button("map_now_off", ["Bath"], "withdraw-bath")
        self.assertIn("Bath", removed["changed"])
        self.assertEqual(self.p.D["held_manual"][0]["rooms"], ["Hall"])

    def test_a_whole_floor_start_waits_until_the_robot_reports_our_map(self):
        """the robot's own start cleans whatever map it has loaded: no raw start until it reads ours"""
        self.tidy["study"] = {"state": "untidy"}
        self.S("binary_sensor.study_hall_door", "off")
        self.S("binary_sensor.study_bath_door", "off")
        self.S("select.up_map", "unknown")
        self.assertTrue(self.clean_now("long", [], "whole-unknown-map")["ok"])
        self.assertTrue(self.p.D["manual_queue"][0]["whole_floor"])
        self.assertNotIn("vacuum.start", [svc for svc, _ in self.tick()])
        self.assertIn("Upstairs map", self.posts[-1][2]["why"])
        self.S("select.up_map", "Map 2")
        self.assertNotIn("vacuum.start", [svc for svc, _ in self.tick()])
        self.S("select.up_map", "Upstairs ")           # the robot's padded label is the same map
        self.assertIn(("vacuum.start", {"entity_id": "vacuum.up"}), self.tick())

    def test_a_whole_floor_launch_reads_the_map_back_itself(self):
        self.S("select.up_map", "Map 2")
        self.p.start([], self.now[0], run_kind="manual", request_id="direct-whole", whole_floor=True)
        self.assertNotIn("vacuum.start", [svc for svc, _ in self.calls])
        self.assertEqual(self.p.D["phase"], "idle")
        self.assertIn("does not read Upstairs", self.p.D["runs"][-1]["why"])

    def test_a_paused_run_resumes_only_on_our_map(self):
        self.run_until_start()
        self.S("vacuum.up", "cleaning")
        self.occ({"hall": "occupied"})
        self.tick()
        self.S("vacuum.up", "paused")
        self.occ({})
        self.S("select.up_map", "unknown")             # lost its map while it waited
        calls = self.tick(5) + self.tick(10) + self.tick(11)     # when it would otherwise resume
        self.assertNotIn(("vacuum.send_command", {"entity_id": "vacuum.up", "command": "resume_segment_clean"}), calls)
        self.assertIn(("vacuum.return_to_base", {"entity_id": "vacuum.up"}), calls)
        self.assertEqual(self.p.D["phase"], "docking")

    def test_with_a_dispatcher_the_map_pin_whole_floor_and_resume_all_go_through_it(self):
        """one HA path per robot that re-checks map and activity itself: no raw map write, start or resume from here"""
        self.va.DISPATCH = "script.floor_dispatch"
        raw = {"select.select_option", "vacuum.start"}
        self.docked_without_a_map()
        calls = self.tick()
        self.assertIn(("script.floor_dispatch", {"pin_only": True}), calls)
        self.assertFalse([c for c in calls if c[0] in raw])
        self.S("select.up_map", "Upstairs")
        self.S("input_boolean.up_autopilot", "on")
        self.tidy["study"] = {"state": "untidy"}
        self.S("binary_sensor.study_hall_door", "off")
        self.S("binary_sensor.study_bath_door", "off")
        self.assertTrue(self.clean_now("long", [], "whole-dispatch")["ok"])
        calls = self.tick(self.va.PIN_SETTLE_S)
        self.assertIn(("script.floor_dispatch", {"whole_floor": True}), calls)
        self.assertFalse([c for c in calls if c[0] in raw])

    def test_with_a_dispatcher_a_paused_run_resumes_through_it(self):
        self.va.DISPATCH = "script.floor_dispatch"
        self.run_until_start()
        self.S("vacuum.up", "cleaning")
        self.occ({"hall": "occupied"})
        self.tick()
        self.S("vacuum.up", "paused")
        self.occ({})
        calls = self.tick(5) + self.tick(10) + self.tick(11)
        self.assertIn(("script.floor_dispatch", {"resume_only": True}), calls)
        self.assertNotIn("vacuum.send_command", [c[0] for c in calls])
        retry = self.tick(31)
        self.assertIn(("script.floor_dispatch", {"resume_only": True}), retry)
        self.assertNotIn("vacuum.send_command", [c[0] for c in retry])

    def test_a_released_hold_goes_back_to_its_place_in_the_queue(self):
        self.S("input_boolean.up_autopilot", "off")
        self.S("vacuum.up", "cleaning")                # busy: nothing launches while the queue is rearranged
        self.button("map_now_on", ["Hall"], "first")
        self.tick(5)
        self.button("map_now_on", ["Bath"], "second")
        self.va.HELD_REQUESTS = {"first": "kept"}
        self.tick()
        self.assertEqual([x["id"] for x in self.p.D["manual_queue"]], ["second"])
        self.va.HELD_REQUESTS = {}
        self.tick()
        self.assertEqual([x["id"] for x in self.p.D["manual_queue"]], ["first", "second"])
        self.assertNotIn("held", self.p.D["manual_queue"][0])
        self.assertEqual(self.p.D["held_manual"], [])

    def explore_setup(self, here=(True, True)):
        import schedule
        from datetime import date, timedelta
        d0 = datetime.fromtimestamp(self.now[0]).date()
        schedule.CACHE["days"] = {d0.isoformat(): here[0], (d0 + timedelta(days=1)).isoformat(): here[1]}
        schedule.CACHE["off"] = {}
        self.va.EXPLORE = {"school_from_h": 15, "free_from_h": 9, "until_h": 19}
        for seg in UP["segments"]:
            self.p.D["visits"][seg] = self.now[0]                 # everything freshly cleaned
        self.tidy["bath"] = {"state": "untidy"}

    def test_no_tidiness_check_probes_a_known_untidy_room_where_untidy_rooms_block(self):
        self.explore_setup()
        self.now[0] = datetime(2026, 11, 18, 15, 0).timestamp()
        self.occ({})                                              # (the tracker's lease, after the jump in time)
        self.assertIsNone(self.run_until_start()[0])
        self.assertFalse(self.p.segment_status()["Bath"].get("explore"))

    def test_tidiness_check_explores_an_untidy_room_while_the_kids_are_here_on_a_robot_without_untidy_blocks(self):
        self.va.UNTIDY_BLOCKS = False
        # "robot exploring area to determine tidiness, with a robot rescue as the fallback robot retrieval mechanism"
        self.explore_setup()
        self.assertIsNone(self.run_until_start()[0])             # a school day: not before 3 pm
        self.now[0] = datetime(2026, 11, 18, 15, 0).timestamp()
        self.occ({})                                              # (the tracker's lease, after the jump in time)
        launch, _ = self.run_until_start()
        self.assertEqual(launch["rooms"], ["Bath"])
        self.S("vacuum.up", "cleaning")
        self.tick()
        self.assertTrue(self.posts[-1][2]["why"].startswith("🔍 tidiness check"))
        self.S("vacuum.up", "error")                              # stuck
        self.tick()
        self.assertIn("reported an error", self.posts[-1][2]["why"])
        self.S("vacuum.up", "docked")                             # rescued and home
        for _ in range(4):
            self.tick()
        self.assertIn("reported an error", self.p.D["runs"][-1]["why"])
        self.assertIsNone(self.run_until_start()[0])             # once a day

    def test_no_tidiness_check_on_their_last_day_here(self):
        self.explore_setup(here=(True, False))
        self.now[0] = datetime(2026, 11, 18, 15, 0).timestamp()
        self.occ({})                                              # (the tracker's lease, after the jump in time)
        self.assertIsNone(self.run_until_start()[0])

    def test_two_robots_never_share_settings(self):
        down = load_copy()
        down.configure({"vacuum": "vacuum.down", "room_sensor": "sensor.down_room", "cleaning": "binary_sensor.down_cleaning",
                        "mode_select": "select.down_mode", "enable": "input_boolean.a", "active": "input_boolean.b"})
        self.assertEqual((self.va.VAC, self.va.PUBLISH, bool(self.va.OCC)), ("vacuum.up", "sensor.up_autopilot", True))
        self.assertEqual((down.VAC, down.PUBLISH, bool(down.OCC)), ("vacuum.down", "sensor.vacuum_autopilot", False))


if __name__ == "__main__":
    unittest.main()
