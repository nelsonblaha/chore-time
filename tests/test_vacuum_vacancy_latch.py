"""ha 14821: an automatic downstairs run waits START_QUIET_S after the tracker's CURRENT vacancy.

On 12-01 17:23 and 12-02 10:34 the autopilot started 45 s and 35 s after the floor went vacant, publishing 109 and 819
quiet minutes. Its vacancy clock had latched at an earlier vacancy. Only occ_quiet() could clear it, when it happened
to run while someone was there, and the idle tick never got that far with a presence pause up. A whole occupied
morning therefore left the old clock in place."""
import unittest

import test_chore_app as fixture
from entry_edges import entry_edges
from test_vacuum_entry_edges import event

TRACKER = "sensor.downstairs_people"


class VacancyClock(unittest.TestCase):
    tearDown = fixture.Vacuum.tearDown
    S = fixture.Vacuum.S
    tick = fixture.Vacuum.tick

    def setUp(self):
        fixture.Vacuum.setUp(self)
        self.va.OCC = {"sensor": TRACKER, "floor": "downstairs"}

    def floor(self, state, since=None, rooms=(), settled=None, valid_s=7200, roster=True):
        downstairs = {"state": state, "rooms": list(rooms)}
        if since is not None:
            downstairs["since"] = since
        if settled is not None:
            downstairs["settled_elsewhere_since"] = settled
        self.S(TRACKER, "ok", valid_until=self.now[0] + valid_s, roster_complete=roster,
               floors={"downstairs": downstairs},
               rooms={room: {"state": "occupied", "people": ["Jordan"], "since": self.now[0]} for room in rooms})

    def started(self, calls):
        return self.p.D["phase"] == "running" and "script.vacuum_clean_rooms" in calls

    def test_a_clock_latched_before_an_occupied_spell_does_not_start_the_next_vacancy_at_once(self):
        va = self.va
        self.S(va.BATTERY, "20")                              # last night: the floor vacant, the robot not ready
        self.floor("vacant", since=self.now[0] - 600)
        self.tick(30)
        self.assertEqual(self.p.D["phase"], "idle")
        self.assertIsNotNone(self.p.D.get("occ_quiet_since"))
        self.S(va.BATTERY, "100")
        self.floor("occupied", rooms=["kitchen"])             # morning: someone downstairs, a presence pause up
        for _ in range(3):
            self.assertFalse(self.started(self.tick(30)))
        self.now[0] += 13 * 3600
        self.floor("occupied", rooms=["kitchen"])
        self.assertFalse(self.started(self.tick(30)))
        left = self.now[0] - 5                                # they go upstairs
        self.floor("vacant", since=left)
        self.assertFalse(self.started(self.tick(30)))         # was: started with 13 h of "quiet"
        self.assertLess(self.p.quiet_for()[0], 120)
        self.now[0] = left + va.START_QUIET_S - 60
        self.floor("vacant", since=left)
        self.assertFalse(self.started(self.tick(30)))         # 19.5 minutes
        self.assertTrue(self.started(self.tick(60)))          # 20.5 minutes: the ordinary start

    def test_a_short_occupied_spell_between_two_idle_ticks_still_restarts_the_clock(self):
        self.p.D["occ_quiet_since"] = self.now[0] - 13 * 3600   # latched long ago; the presence fell between ticks
        self.floor("vacant", since=self.now[0] - 5)
        self.assertFalse(self.started(self.tick(30)))
        self.assertLess(self.p.quiet_for()[0], 120)

    def test_presence_seen_under_a_pause_clears_the_clock_even_without_a_tracker_since(self):
        self.p.D["occ_quiet_since"] = self.now[0] - 13 * 3600
        self.floor("occupied", rooms=["kitchen"])
        self.assertFalse(self.started(self.tick(30)))
        self.S(TRACKER, "ok", valid_until=self.now[0] + 7200, roster_complete=True,   # every listed room clear, no since
               floors={"downstairs": {"state": "occupied", "rooms": ["kitchen"]}},
               rooms={"kitchen": {"state": "clear", "people": [], "since": self.now[0]}})
        self.assertFalse(self.started(self.tick(30)))
        self.assertLess(self.p.quiet_for()[0], 120)

    def test_a_long_genuine_vacancy_starts_at_once(self):
        self.floor("vacant", since=self.now[0] - 30 * 60)
        self.assertTrue(self.started(self.tick(30)))

    def test_fresh_settled_elsewhere_uses_five_minutes_of_measured_vacancy(self):
        self.floor("vacant", since=self.now[0] - 301, settled=self.now[0] - 121, valid_s=90)
        self.assertEqual(self.p.start_quiet_s(self.now[0]), 5 * 60)
        self.assertTrue(self.started(self.tick(30)))

    def test_settled_timestamp_never_supplies_missing_vacancy_time(self):
        self.floor("vacant", since=self.now[0] - 60, settled=self.now[0] - 3600, valid_s=90)
        self.assertEqual(self.p.start_quiet_s(self.now[0]), 5 * 60)
        self.assertFalse(self.started(self.tick(30)))
        self.assertLess(self.p.quiet_for()[0], 120)
        published = self.posts[-1][2]
        self.assertEqual(published["start_quiet_min"], 5)
        self.assertEqual(published["quiet_min"], 2)  # the measured clock remains visible, not rewritten to five

    def test_missing_malformed_future_or_stale_signal_falls_back_to_twenty_minutes(self):
        cases = (
            (None, 90, True),
            ("yesterday", 90, True),
            (self.now[0] + 1, 90, True),
            (self.now[0] - 121, -1, True),
            (self.now[0] - 121, 90, False),
        )
        for settled, valid_s, roster in cases:
            with self.subTest(settled=settled, valid_s=valid_s, roster=roster):
                self.floor("vacant", since=self.now[0] - 10 * 60, settled=settled,
                           valid_s=valid_s, roster=roster)
                self.assertEqual(self.p.start_quiet_s(self.now[0]), 20 * 60)

    def test_recent_entry_still_restarts_the_measured_quiet_window(self):
        self.va.ENTRY_DOORS = {"binary_sensor.door"}
        entry_edges.edges.clear()
        self.addCleanup(entry_edges.edges.clear)
        self.floor("vacant", since=self.now[0] - 10 * 60,
                   settled=self.now[0] - 121, valid_s=90)
        entry_edges.record(event("binary_sensor.door", self.now[0] - 4), self.va.ENTRY_DOORS, self.now[0])
        self.S("binary_sensor.door", "off")
        self.assertFalse(self.started(self.tick(30)))
        quiet, source = self.p.quiet_for()
        self.assertLess(quiet, 60)
        self.assertEqual(source, "binary_sensor.door")

    def test_during_a_run_the_trackers_later_since_does_not_restart_the_between_group_clock(self):
        self.p.D.update(phase="running", occ_quiet_since=self.now[0] - 600)
        self.floor("vacant", since=self.now[0] - 10)          # e.g. a robot-tripped sensor moved the tracker's since
        self.assertEqual(round(self.p.occ_quiet()[0]), 600)

    def test_an_unavailable_tracker_clears_the_clock(self):
        self.p.D["occ_quiet_since"] = self.now[0] - 3600
        self.S(TRACKER, "unavailable")
        self.assertEqual(self.p.quiet_for()[0], 0)
        self.assertIsNone(self.p.D["occ_quiet_since"])


if __name__ == "__main__":
    unittest.main()
