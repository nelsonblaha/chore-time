import copy
import json
import unittest
from unittest.mock import patch

import test_vacuum_upstairs as fixtures


class LandingPause(unittest.TestCase):
    def setUp(self):
        self.h = fixtures.Upstairs()
        self.h.setUp()
        self.addCleanup(self.h.tearDown)
        self.p, self.va, self.clock = self.h.p, self.h.va, self.h.now
        self.start = self.clock[0]
        # Built through configure(), so the test sees production's shapes (approach_sensors and doors are sets).
        self.va.configure(dict(copy.deepcopy(fixtures.UP), floor="downstairs", approach_rooms=["stairs"],
            approach_sensors=["binary_sensor.landing_motion", "binary_sensor.stairs_motion"],
            entry_sensors=["binary_sensor.entry"], entry_doors=["binary_sensor.front"],
            sensors={"binary_sensor.entry": "Hall"},
            landing_pause={"hall_sensors": ["binary_sensor.landing_motion"], "locator": "sensor.robot_location",
                           "other_floor": "upstairs", "tracks": "sensor.tracks", "transit": ["landing", "stairs"]}))
        self.va.LANDING_PAUSE["occupancy"] = fixtures.OCC
        self.assertIsInstance(self.va.LANDING_PAUSE["approach_sensors"], set)
        self.assertEqual(self.va.LANDING_PAUSE["lower_entries"], {"binary_sensor.entry": "Hall"})
        self.va.OCC["floor"] = "downstairs"
        self.h.S("binary_sensor.front","off")
        self.h.S("binary_sensor.entry","off")
        self.h.S("binary_sensor.landing_motion","on")
        self.h.S("sensor.robot_location","Bedroom",source="map",observed_at=self.start,expires_at=self.start+60)
        self.p.D.update(phase="running",run_kind="auto",groups=[{"rooms":["Bedroom"],"mode":"smart_mode"}],gi=0,
                        run_started=self.start-100,saw_clean=True,cur="Bedroom",pauses=[],applied={})
        self.h.S("vacuum.up","cleaning")
        self.h.S("binary_sensor.up_cleaning","on")
        self.roster()
        self.assertIn("vacuum.pause",self.calls())
        self.h.S("vacuum.up","paused")

    def calls(self):
        return [svc for svc,_ in self.h.tick(0)]

    def roster(self, residents=(),lower="vacant",lower_person=False):
        t=self.clock[0]; expiry=t+90; details={}; people=[]
        for name,room,entered in residents:
            details[room]={"state":"occupied","overrides_local":True,"since":entered,"valid_until":expiry,"people":[name]}
            people.append({"person_key":name,"located":True,"confirmed":True,"elsewhere_probability":0,
                           "rooms":[{"room":room,"since":entered}]})
        details.setdefault("stairs",{"state":"clear","people":[]})
        if lower_person:
            details["entry"]={"state":"occupied","overrides_local":True,"since":t,"valid_until":expiry,"people":["Resident"]}
        n=len(residents) or 1
        self.h.S(fixtures.OCC,"ok",schema_version=1,observed_at=t,valid_until=expiry,unexplained=0,roster_complete=True,
                 expected=n,people_min=n,people_max=n,rooms=details,floors={"downstairs":{"state":lower,"rooms":["entry"]},
                 "upstairs":{"state":"occupied","rooms":["landing","alpha","beta","stairs"]}})
        self.h.S("sensor.tracks",str(len(people)),schema_version=1,observed_at=t,valid_until=expiry,people=people)

    def test_indefinite_restart_silence_then_return(self):
        self.clock[0]+=700
        self.roster()
        self.assertNotIn("vacuum.return_to_base",self.calls())
        self.p.D=json.loads(json.dumps(self.p.D))
        self.h.S("binary_sensor.landing_motion","off")
        self.roster([("one","alpha",self.start-200)])
        self.assertFalse(self.calls())
        self.clock[0]+=450
        self.roster([("one","alpha",self.start+710)])
        self.assertIn("vacuum.send_command",self.calls())
        self.h.S("vacuum.up","cleaning")
        self.calls()
        self.assertEqual(self.p.D["phase"],"running")

    def test_different_existing_resident_and_contradictory_room(self):
        self.h.S("binary_sensor.landing_motion","off")
        self.clock[0]+=610
        self.roster([("desk","alpha",self.start-1300),("walker","landing",self.start+600)])
        self.assertNotIn("vacuum.return_to_base",self.calls())
        self.roster([("desk","beta",self.start+604),("walker","alpha",self.start-1200)])
        self.assertNotIn("vacuum.send_command",self.calls())
        self.roster([("desk","beta",self.start+604),("walker","alpha",self.start+608)])
        self.assertIn("vacuum.send_command",self.calls())

    def test_simultaneous_downstairs_door_wins_and_has_own_dock_clock(self):
        self.clock[0]+=680
        self.roster([("one","alpha",self.start+12)])
        self.h.S("binary_sensor.front","on")
        self.assertNotIn("vacuum.return_to_base",self.calls())
        self.assertEqual(self.p.D["landing_hold"]["downstairs_at"],self.clock[0])
        self.clock[0]+=601
        self.roster(lower="occupied",lower_person=True)
        self.assertIn("vacuum.return_to_base",self.calls())

    def test_real_lower_pir_must_be_independent_of_robot(self):
        self.clock[0]+=5
        self.h.S("binary_sensor.entry","on")
        self.h.S("sensor.robot_location","Hall",source="map",observed_at=self.clock[0],expires_at=self.clock[0]+55)
        self.calls()
        self.assertNotIn("downstairs_at",self.p.D["landing_hold"])
        self.h.S("sensor.up_room","Bedroom")
        self.calls()
        self.clock[0]+=self.va.PREV_GRACE_S+1
        self.h.S("binary_sensor.entry","on")
        self.h.S("sensor.robot_location","Bedroom",source="map",observed_at=self.clock[0],expires_at=self.clock[0]+55)
        self.calls()
        self.assertIn("downstairs_at",self.p.D["landing_hold"])

    def confirm_descent(self):
        self.va.LANDING_PAUSE["retain_descent"] = True
        self.p.D["landing_hold"]["walkers"] = ["walker"]
        self.clock[0] += 5
        self.roster(lower="occupied", lower_person=True)
        self.calls()
        return self.p.D["confirmed_descent"]["downstairs_at"]

    def test_descent_survives_track_loss_retry_docking_restart_and_queued_start(self):
        at = self.confirm_descent()
        self.h.S("binary_sensor.landing_motion", "off")
        self.clock[0] = at + 100
        self.roster([("other", "alpha", at+1)])
        for phase in ("paused", "resuming"):
            self.p.D.update(phase=phase, resume_at=at)
            self.assertNotIn("vacuum.send_command", self.calls())
            self.assertIn("confirmed_descent", self.p.D)
        self.clock[0] += self.va.PARK_DOCK_S
        self.roster()
        self.assertIn("vacuum.return_to_base", self.calls())
        self.p.D = json.loads(json.dumps(self.p.D))
        self.p.D.update(phase="idle", paused_at=0, run_kind=None)
        self.h.S("vacuum.up", "docked")
        self.roster([("walker", "alpha", at-1)])
        self.assertNotIn("script.vacuum_clean_rooms", self.calls())
        self.assertIn("confirmed_descent", self.p.D)
        self.roster([("walker", "alpha", at+1)])
        self.calls()
        self.assertIn("confirmed_descent", self.p.D)       # no stairs crossing since the descent yet
        self.climb()
        self.roster([("walker", "alpha", at+1)])          # an entry from before the crossing does not count
        self.calls()
        self.assertIn("confirmed_descent", self.p.D)
        self.roster([("walker", "alpha", self.clock[0])])
        self.calls()
        self.assertNotIn("confirmed_descent", self.p.D)

    def climb(self):
        """The stairs sensor fires after the descent, then goes quiet."""
        self.h.S("binary_sensor.stairs_motion", "on")
        self.calls()
        self.clock[0] += 30
        self.h.S("binary_sensor.stairs_motion", "off")

    def test_a_stale_upstairs_track_does_not_clear_a_descent(self):
        """ha 19552: 12-04 12:28 the tracker republished Ben confirmed in the Office while he was downstairs."""
        at = self.confirm_descent()
        self.h.S("binary_sensor.landing_motion", "off")
        self.h.S("binary_sensor.stairs_motion", "off")
        self.clock[0] = at + 200
        # The worst case: the republished track carries a fresh entry time and the floor reads vacant.
        for lower in ("unknown", "vacant"):
            with self.subTest(lower=lower):
                self.roster([("walker", "alpha", at+190)], lower=lower)
                self.calls()
                self.assertIn("confirmed_descent", self.p.D)
        self.climb()
        self.roster([("walker", "alpha", at+225)])
        self.calls()
        self.assertNotIn("confirmed_descent", self.p.D)

    def test_clearance_matches_only_its_descent_and_operator_hold_wins(self):
        at = self.confirm_descent()
        self.va.LANDING_PAUSE["clear_descent_at"] = at-1
        self.calls()
        self.assertIn("confirmed_descent", self.p.D)
        self.p.operator_hold = "human hold"
        self.va.LANDING_PAUSE["clear_descent_at"] = at
        self.assertFalse(self.calls())
        self.assertIn("confirmed_descent", self.p.D)
        self.p.operator_hold = None
        self.calls()
        self.calls()
        self.assertNotIn("confirmed_descent", self.p.D)

    def test_idle_descent_blocks_requested_vacancy_but_allows_explicit_clean_now(self):
        self.va.LANDING_PAUSE["retain_descent"] = True
        self.p.D.update(phase="idle", paused_at=0, run_kind=None)
        self.h.S("vacuum.up", "docked")
        self.h.S("binary_sensor.up_cleaning", "off")
        self.h.S("input_boolean.up_autopilot", "off")
        self.h.S("input_text.up_requests", "Bath")
        self.roster([("resident", "entry", self.start)], lower="occupied", lower_person=True)
        self.calls()
        self.assertEqual(self.p.D["confirmed_descent"]["walkers"], ["resident"])
        self.h.S("binary_sensor.landing_motion", "off")
        self.va.ROOM_LEVEL_REQUESTS = True
        self.clock[0] += self.va.START_QUIET_S + 1
        self.roster()
        with patch.object(self.p, "request_clearance", return_value={"allowed": True, "quiet_s": 99999}):
            self.assertNotIn("script.vacuum_clean_rooms", self.calls())
        self.assertEqual(self.h.H["input_text.up_requests"]["state"], "Bath")
        self.p.button_request({"request_id": "explicit", "gesture": "double", "rooms": ["Bath"]})
        self.assertIn("script.vacuum_clean_rooms", self.calls())
        self.assertEqual(self.p.D["run_kind"], "manual")
        self.assertIn("confirmed_descent", self.p.D)

    def test_retained_descent_blocks_room_level_next_group(self):
        self.confirm_descent()
        self.p.D.update(phase="between", run_kind="request", between_since=self.clock[0],
                        groups=[{"rooms":["Hall"], "mode":"smart_mode"}, {"rooms":["Bath"], "mode":"smart_mode"}],
                        gi=0)
        self.h.S("binary_sensor.landing_motion", "off")
        self.roster()
        with patch.object(self.p, "request_clearance", return_value={"allowed": True, "quiet_s": 99999}):
            self.assertNotIn("script.vacuum_clean_rooms", self.calls())
        self.assertEqual(self.p.D["gi"], 0)

    def test_exit_requires_verified_named_crossing_and_current_empty_house(self):
        at = self.confirm_descent()
        self.clock[0] += 60
        t = self.clock[0]
        self.va.LANDING_PAUSE.update(departure_review="sensor.review", house_vacancy="sensor.house")
        self.h.S("sensor.house", "vacant", expires_at=t+20, observed_at=t)
        self.h.S(fixtures.OCC, "ok", observed_at=t, valid_until=t+60, roster_complete=True,
                 expected=0, people_min=0, people_max=0, unexplained=0)
        self.h.S("sensor.tracks", "0", observed_at=t, valid_until=t+60, people=[])
        receipt = dict(event_id="out", basis="named_outward", outcome="verified", person="walker",
                       accepted_at=t, event_at=at-1)
        self.h.S("sensor.review", "ready", last_reconciled_departure=receipt)
        self.calls()
        self.assertIn("confirmed_descent", self.p.D)
        receipt["event_at"] = at+10
        self.h.H["sensor.tracks"]["attributes"]["observed_at"] = at
        self.calls()
        self.assertIn("confirmed_descent", self.p.D)
        self.h.H["sensor.tracks"]["attributes"]["observed_at"] = t
        self.calls()
        self.assertNotIn("confirmed_descent", self.p.D)

    def test_native_fault_does_not_dock_or_resume(self):
        self.clock[0]+=800
        self.h.S("sensor.up_error","brush jammed")
        self.h.S("binary_sensor.landing_motion","off")
        self.roster([("one","alpha",self.start+16)])
        self.assertFalse(self.calls())

    def test_independent_entry_hard_pauses_a_running_robot(self):
        self.clock[0]+=30
        self.h.S("binary_sensor.landing_motion","off")
        self.h.S("binary_sensor.front","on")
        self.va.ENTRY_DOORS={"binary_sensor.front"}
        self.h.S("vacuum.up","cleaning")
        self.p.D["phase"]="running"
        self.roster()
        self.assertIn("vacuum.pause",self.calls())
        self.assertIn("entry door opened",self.p.D["pauses"][-1]["who"])

    def test_external_return_is_respected_during_a_landing_hold(self):
        self.clock[0]+=700
        self.h.S("vacuum.up","returning")
        self.calls()
        self.assertEqual(self.p.D["phase"],"docking")
