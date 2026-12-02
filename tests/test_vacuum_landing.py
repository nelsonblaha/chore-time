import json
import unittest

import test_vacuum_upstairs as fixtures


class LandingPause(unittest.TestCase):
    def setUp(self):
        self.h = fixtures.Upstairs()
        self.h.setUp()
        self.addCleanup(self.h.tearDown)
        self.p, self.va, self.clock = self.h.p, self.h.va, self.h.now
        self.start = self.clock[0]
        self.va.LANDING_PAUSE = {"hall_sensors": ["binary_sensor.landing_motion"],
            "approach_sensors": ["binary_sensor.landing_motion","binary_sensor.stairs_motion"],"approach_rooms":["stairs"],
            "doors":["binary_sensor.front"],"lower_entries":{"binary_sensor.entry":"Hall"},"segments":["Hall","Bedroom"],
            "locator":"sensor.robot_location","floor":"downstairs","occupancy":fixtures.OCC,"other_floor":"upstairs",
            "tracks":"sensor.tracks","transit":["landing","stairs"]}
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
