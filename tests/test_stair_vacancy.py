import unittest
from unittest.mock import patch

import test_vacuum_upstairs as fixture


class StairVacancy(unittest.TestCase):
    def setUp(self):
        h = self.h = fixture.Upstairs()
        h.setUp()
        self.addCleanup(h.tearDown)
        self.p, self.va = h.p, h.va
        self.va.OCC["stair_vacancy"] = {"segments": ["Hall"], "house": "sensor.house", "tracks": "sensor.tracks"}
        now = h.now[0]
        counts = dict(schema_version=1, expected=0, people_min=0, people_max=0, observed_at=now, valid_until=now+60)
        h.S("sensor.house", "vacant", ago=2, observed_at=now, expires_at=now+30, missing_inputs=[], pending_inputs=[])
        h.S("sensor.tracks", "0", people=[], **counts)
        h.S(fixture.OCC, "ok", roster_complete=True, unexplained=0, **counts,
            rooms={r: {"state":"clear", "people":[], "valid_until":now+60} for r in ("upper", "lower")},
            floors={f: {"state":"vacant", "rooms":[r]} for f,r in (("upstairs","upper"),("downstairs","lower"))})
        self.group = {"mode": "vacuum", "rooms": ["Hall"]}
        self.p.D.update(groups=[self.group], gi=0, run_kind="auto")

    def test_whole_house_requires_current_agreement_after_departure(self):
        self.assertTrue(self.p.house_vacant_for_stairs())
        now = self.h.now[0]
        for entity, field, value in [
                ("sensor.house", "pending_inputs", ["door"]), ("sensor.house", "expires_at", now-1),
                ("sensor.tracks", "observed_at", now-4), ("sensor.tracks", "people", [{"located": True}]),
                (fixture.OCC, "floors", ["upstairs"]), (fixture.OCC, "rooms", {"upper": None, "lower": []}),
                (fixture.OCC, "people_max", 1), (fixture.OCC, "floors", {"upstairs": {"state": "vacant"}}),
                (fixture.OCC, "rooms", {"entry": {"state":"occupied", "people":["Resident"]}})]:
            with self.subTest(entity=entity, field=field), patch.dict(self.h.H[entity]["attributes"], {field:value}):
                self.assertFalse(self.p.house_vacant_for_stairs())

    def test_retained_expiry_is_the_earliest_room_expiry(self):
        now = self.h.now[0]
        attrs = self.h.H[fixture.OCC]["attributes"]
        attrs["rooms"]["lower"]["valid_until"] = now + 90
        self.assertTrue(self.p.house_vacant_for_stairs())
        attrs["rooms"]["upper"]["valid_until"] = now - 1
        self.assertFalse(self.p.house_vacant_for_stairs())
        attrs["rooms"]["upper"]["valid_until"] = now + 60
        attrs["valid_until"] = now
        self.assertFalse(self.p.house_vacant_for_stairs())

    def test_occupied_house_holds_only_vacancy_targets_and_preserves_requests(self):
        self.h.S("sensor.house", "occupied")
        self.h.S("input_text.up_requests", '{"Hall": %d}' % self.h.now[0])
        self.assertNotIn("Hall", self.p.eligible())
        self.assertIn("Hall", self.p.room_requests())
        self.assertFalse(self.p.stair_hold({"rooms":["Bath"]}))
        self.assertTrue(self.p.stair_hold({"rooms":["Hall","Bath"]}))
        self.assertTrue(self.p.stair_hold({"mode":"whole_floor","rooms":[]}))
        self.p.D["run_kind"] = "manual"
        self.assertFalse(self.p.stair_hold(self.group))

    def test_uncertain_location_and_conflicting_counts(self):
        floor = self.h.H[fixture.OCC]["attributes"]["floors"]["downstairs"]
        floor["occupancy_bounds"] = {"minimum": 1, "maximum": 0}
        self.assertFalse(self.p.house_vacant_for_stairs())
        group = {"rooms":["Bath"]}
        with patch.object(self.p, "route_evidence", return_value={"valid":True, "room":"Hall"}):
            self.assertTrue(self.p.stair_hold(group, "unknown", check_location=True))
        with patch.object(self.p, "route_evidence", return_value=None):
            self.assertTrue(self.p.stair_hold(group, "unknown", check_location=True))
            self.assertFalse(self.p.stair_hold(group, "Bath", check_location=True))

    def test_arrival_pauses_and_prevents_next_group_resume_and_retry(self):
        self.h.S("sensor.house", "occupied")
        self.h.S("vacuum.up", "cleaning")
        self.h.S("binary_sensor.up_cleaning", "on")
        self.p.D.update(phase="running", run_started=self.h.now[0]-100, saw_clean=True, pauses=[])
        self.assertIn("vacuum.pause", [s for s,_ in self.h.tick(0)])
        self.h.S("vacuum.up", "paused")
        for phase in ("paused", "resuming"):
            self.p.D.update(phase=phase, resume_at=self.h.now[0]-60)
            self.assertNotIn("vacuum.send_command", [s for s,_ in self.h.tick(0)])
        self.p.D.update(phase="between", groups=[{"mode":"vacuum","rooms":["Bath"]},self.group],
                        run_kind="request", between_since=self.h.now[0])
        with patch.object(self.p, "request_clearance", return_value={"allowed":True, "quiet_s":99999}):
            self.assertNotIn("script.vacuum_clean_rooms", [s for s,_ in self.h.tick(0)])
        self.assertEqual(self.p.D["gi"], 0)

    def test_departure_rechecked_at_dispatch_and_resume(self):
        self.assertFalse(self.p.stair_hold(self.group))
        self.h.S("sensor.house", "unknown")
        self.assertFalse(self.p.resume_mission())
        with patch.object(self.p, "finish") as finish:
            self.p.launch(self.h.now[0])
            finish.assert_called_once()
        self.assertEqual(self.h.calls, [])
