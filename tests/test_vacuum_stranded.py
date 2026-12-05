"""12-05: the robot stopped off its dock at 09:17 and went offline at 12:50; the run stayed "running" and refused
Ben's summon for 3.5 hours. A run whose robot is stranded off its dock for STRANDED_S ends, rooms kept for later."""
import unittest
import test_chore_app as fixture


class StrandedRun(unittest.TestCase):
    tearDown = fixture.Vacuum.tearDown
    S = fixture.Vacuum.S
    tick = fixture.Vacuum.tick

    def setUp(self):
        fixture.Vacuum.setUp(self)
        self.p.D.update(phase="running", groups=[{"mode": "smart_mode", "rooms": ["Kitchen", "Hall"]}], gi=0,
                        run_started=self.now[0] - 600, group_started=self.now[0] - 600, saw_clean=True,
                        pauses=[], saved={}, run_kind="auto")

    def test_stopped_then_offline_off_its_dock_ends_after_thirty_minutes_without_a_command(self):
        self.S(self.va.VAC, "idle", 0)
        self.tick()
        self.assertEqual(self.p.D["phase"], "running")
        self.S(self.va.VAC, "unavailable", 0)
        self.tick(self.va.STRANDED_S - 60)
        self.assertEqual(self.p.D["phase"], "running")
        calls = self.tick(120)
        self.assertEqual(self.p.D["phase"], "idle")
        self.assertIn("off its dock", self.p.D["runs"][-1]["why"])
        self.assertFalse([c for c in calls if c.startswith("vacuum.")])   # an unreachable robot is sent nothing
        self.assertIn("Kitchen", self.p.D.get("incomplete") or [])

    def test_cleaning_again_resets_the_clock(self):
        self.S(self.va.VAC, "idle", 0)
        self.tick()
        self.tick(self.va.STRANDED_S - 120)
        self.S(self.va.VAC, "cleaning", 0)
        self.tick()
        self.S(self.va.VAC, "idle", 0)
        self.tick(300)
        self.assertEqual(self.p.D["phase"], "running")

    def test_a_trip_home_that_never_arrives_also_ends(self):
        self.p.D["phase"] = "docking"
        self.S(self.va.VAC, "unavailable", 0)
        self.tick()
        self.tick(self.va.STRANDED_S + 10)
        self.assertEqual(self.p.D["phase"], "idle")

    def test_a_reported_fault_keeps_the_run_open_for_a_person(self):
        self.S(self.va.VAC, "error", 0)
        self.tick()
        self.S(self.va.VAC, "idle", 0)
        self.tick(self.va.STRANDED_S + 600)
        self.assertEqual(self.p.D["phase"], "running")

    def test_returning_is_not_stranded(self):
        self.p.D["phase"] = "docking"
        self.S(self.va.VAC, "returning", 0)
        self.tick()
        self.tick(self.va.STRANDED_S + 10)
        self.assertEqual(self.p.D["phase"], "docking")


if __name__ == "__main__":
    unittest.main()
