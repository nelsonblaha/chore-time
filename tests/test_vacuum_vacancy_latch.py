"""ha 14821: an automatic downstairs run waits START_QUIET_S after the tracker's CURRENT vacancy.

On 12-01 17:23 and 12-02 10:34 the autopilot started 45 s and 35 s after the floor went vacant, publishing 109 and 819
quiet minutes. Its vacancy clock had latched at an earlier vacancy. Only occ_quiet() could clear it, when it happened
to run while someone was there, and the idle tick never got that far with a presence pause up. A whole occupied
morning therefore left the old clock in place."""
import unittest
from unittest.mock import patch

import test_chore_app as fixture
import test_vacuum_upstairs as up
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
        self.S(TRACKER, "ok", observed_at=self.now[0], valid_until=self.now[0] + valid_s, roster_complete=roster,
               floors={"downstairs": downstairs},
               rooms={room: {"state": "occupied", "people": ["Jordan"], "since": self.now[0]} for room in rooms})

    def started(self, calls):
        return self.p.D["phase"] == "running" and "script.vacuum_clean_rooms" in calls

    def test_vacant_floor_requires_matching_fresh_tracks(self):
        now = self.now[0]
        self.va.OCC["vacancy_tracks"] = "sensor.tracks"
        attrs = dict(expected=1, people_min=1, people_max=1, unexplained=0, roster_complete=True,
                     observed_at=now, valid_until=now+60,
                     floors={"downstairs": {"state": "vacant", "rooms": ["living", "sun"]},
                             "upstairs": {"state": "occupied", "rooms": ["office"]}})
        self.S(TRACKER, "ok", **attrs)
        person = dict(person_key="resident", located=True, confirmed=True, elsewhere_probability=0)
        for room, possible, expiry, allowed in [
                ("sun", ["living"], now+60, False), ("office", ["sun"], now+60, False),
                ("office", ["office"], now-1, False), ("office", ["office"], now+60, True)]:
            with self.subTest(room=room, possible=possible, expiry=expiry):
                self.S("sensor.tracks", "1", schema_version=1, observed_at=now-5, valid_until=expiry,
                       people=[dict(person, rooms=[{"room": room}], possible_rooms=possible)])
                self.assertEqual(self.p.occ_presence()[0] is None, allowed)

    def test_operator_hold_freezes_run_and_queue(self):
        self.p.operator_hold = "waiting for explicit clearance"
        self.floor("vacant")
        self.p.D.update(phase="paused", manual_queue=[{"id": "pending", "rooms": ["Kitchen"]}])
        self.S(self.va.VAC, "paused")
        self.assertFalse(self.tick(700))
        self.assertEqual(self.p.D["phase"], "paused")
        self.assertEqual(self.p.D["manual_queue"][0]["id"], "pending")
        self.assertFalse(self.p.button_request({"gesture": "summon"})["ok"])
        _, phase, attrs, _ = next(row for row in reversed(self.posts) if row[0] == self.va.PUBLISH)
        self.assertEqual((phase, attrs["phase"], attrs["suspended_phase"]), ("held", "held", "paused"))
        self.assertFalse(attrs["summon"]["can_summon"])
        self.assertEqual(attrs["summon"]["why_not"], self.p.operator_hold)
        # A hold suspends a paused run, but it is not that pause: no countdown, an explicit held label.
        self.assertEqual(attrs["pause_activity"], {"status": "held", "label": "Held by operator",
                                                   "reason": self.p.operator_hold, "return_at": None})

    def test_pause_activity_outside_a_hold(self):
        self.floor("vacant")
        self.p.publish({"why": "planner paused"}, "paused", None)
        _, phase, attrs, _ = self.posts[-1]
        self.assertEqual((phase, attrs["pause_activity"]["status"]), ("idle", "external_pause"))
        self.p.D["phase"] = "paused"
        self.p.publish({"why": "planner paused"}, "paused", None)
        attrs = self.posts[-1][2]
        self.assertEqual(attrs["pause_activity"], {"status": "planner_pause", "reason": "planner paused",
                                                   "return_at": None})
        self.p.D["phase"] = "idle"
        self.p.publish({}, "docked", None)
        self.assertEqual(self.posts[-1][2]["pause_activity"]["status"], "inactive")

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

    def test_fresh_settled_elsewhere_uses_ten_minutes_of_measured_vacancy(self):
        self.floor("vacant", since=self.now[0] - 601, settled=self.now[0] - 121, valid_s=90)
        self.assertEqual(self.p.start_quiet_s(self.now[0]), 10 * 60)
        self.assertTrue(self.started(self.tick(30)))

    def test_five_minutes_is_too_soon_even_with_a_sustained_stay(self):
        self.floor("vacant", since=self.now[0] - 305, settled=self.now[0] - 130, valid_s=90)
        self.assertFalse(self.started(self.tick(30)))

    def test_settled_timestamp_never_supplies_missing_vacancy_time(self):
        self.floor("vacant", since=self.now[0] - 60, settled=self.now[0] - 3600, valid_s=90)
        self.assertEqual(self.p.start_quiet_s(self.now[0]), 10 * 60)
        self.assertFalse(self.started(self.tick(30)))
        self.assertLess(self.p.quiet_for()[0], 120)
        published = self.posts[-1][2]
        self.assertEqual(published["start_quiet_min"], 10)
        self.assertEqual(published["quiet_min"], 2)  # the measured clock remains visible, not rewritten to ten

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

    def test_settled_evidence_revoked_at_the_dispatch_edge_does_not_start(self):
        self.floor("vacant", since=self.now[0] - 650,
                   settled=self.now[0] - 121, valid_s=90)
        with patch.object(self.p, "start_quiet_s", side_effect=[10 * 60, 20 * 60]):
            self.assertFalse(self.started(self.tick(0)))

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

    # ha 14822 ---------------------------------------------------------------------------------------------------

    def test_someone_on_the_stairs_restarts_the_clock_though_the_floor_stayed_vacant(self):
        va = self.va
        self.S(va.BATTERY, "20")                              # not ready, so the clock runs without a start
        self.floor("vacant", since=self.now[0] - 3600)
        self.tick(30)
        self.S(TRACKER, "ok", valid_until=self.now[0] + 7200, roster_complete=True,
               floors={"downstairs": {"state": "vacant", "since": self.now[0] - 3600, "rooms": []}},
               rooms={"stairs": {"state": "occupied", "people": ["Jordan"], "since": self.now[0]}})
        self.tick(30)
        self.assertIsNone(self.p.D.get("occ_quiet_since"))    # the pause signal is up, the clock still restarts
        crossed = self.now[0]
        self.S(va.BATTERY, "100")
        self.floor("vacant", since=self.now[0] - 3600 - 30)   # back upstairs; the tracker's floor since is unchanged
        self.assertFalse(self.started(self.tick(30)))
        self.assertAlmostEqual(self.p.quiet_for()[0], self.now[0] - crossed, delta=1)
        self.now[0] = crossed + va.START_QUIET_S + 30
        self.floor("vacant", since=crossed - 3600)
        self.assertTrue(self.started(self.tick(30)))

    def test_an_approach_sensor_that_cannot_see_or_an_open_entry_door_restarts_the_clock(self):
        va = self.va
        for entity, state in ((sorted(va.APPROACH_SENSORS)[0], "unavailable"), (sorted(va.ENTRY_DOORS)[0], "on")):
            self.p.D.update(occ_quiet_since=self.now[0] - 3600, occ_quiet_floor=0)
            self.floor("vacant", since=self.now[0] - 3600)
            self.S(entity, state)
            self.assertFalse(self.started(self.tick(30)))
            self.assertIsNone(self.p.D.get("occ_quiet_since"))
            self.S(entity, "off")
            self.assertFalse(self.started(self.tick(30)))
            self.assertLess(self.p.quiet_for()[0], 120)

    def test_a_restart_never_carries_a_clock_from_the_earlier_process(self):
        va = self.va
        self.p.session_started = self.now[0]
        self.p.D["occ_quiet_since"] = self.now[0] - 13 * 3600
        self.floor("vacant", since=self.now[0] - 3600)        # even the tracker's long vacancy predates this process
        self.assertFalse(self.started(self.tick(30)))
        self.assertLess(self.p.quiet_for()[0], 120)
        self.now[0] = self.p.session_started + va.START_QUIET_S + 30
        self.floor("vacant", since=self.now[0] - 3600)
        self.assertTrue(self.started(self.tick(30)))

    def test_a_run_in_any_phase_keeps_its_clock_against_a_newer_tracker_since(self):
        for phase in ("running", "paused", "resuming", "between"):
            self.p.D.update(phase=phase, occ_quiet_since=self.now[0] - 600, occ_quiet_floor=0)
            self.floor("vacant", since=self.now[0] - 5)       # e.g. the robot's own trips moved the tracker's since
            self.assertEqual(round(self.p.occ_quiet()[0]), 600, phase)

    def test_a_doubt_between_groups_restarts_the_between_group_clock(self):
        self.p.D.update(phase="between", occ_quiet_since=self.now[0] - 600, occ_quiet_floor=0)
        self.S(TRACKER, "ok", valid_until=self.now[0] + 7200, roster_complete=True,
               floors={"downstairs": {"state": "vacant", "since": self.now[0] - 3600, "rooms": []}},
               rooms={"stairs": {"state": "occupied", "people": ["Jordan"], "since": self.now[0]}})
        self.p.refresh_vacancy_clock(self.now[0])
        self.assertIsNone(self.p.D["occ_quiet_since"])
        self.now[0] += 30
        self.floor("vacant", since=self.now[0] - 3600)
        self.assertEqual(round(self.p.occ_quiet()[0]), 30)      # from the doubt, not from the hour-old vacancy

    def test_a_real_restart_drops_the_persisted_clock(self):
        va = self.va
        stale = self.now[0] - 13 * 3600
        self.p.D.update(occ_quiet_since=stale, occ_quiet_floor=0)
        self.p.save()                                          # what the earlier process left on disk
        g = dict(self.p.g, DATA=self.tmp)
        (self.tmp / "vacuum_auto.json").write_text(self.p.path.read_text())
        p = va.Pilot(g)                                        # the real start-up path
        va.OCC = {"sensor": TRACKER, "floor": "downstairs"}    # Pilot() re-ran configure() from the example house
        self.assertIsNone(p.D["occ_quiet_since"])
        self.assertEqual(p.session_started, self.now[0])
        self.floor("vacant", since=self.now[0] - 3600)
        self.now[0] += 30
        self.assertEqual(round(p.quiet_for()[0]), 30)          # counts from start-up, never from the stale clock

    def test_an_explicit_clean_now_still_goes_at_once(self):
        self.floor("occupied", rooms=["kitchen"])
        self.tick(30)
        result = self.p.button_request({"gesture": "map_now_on", "rooms": ["Kitchen"], "request_id": "now-1"})
        self.assertTrue(result.get("ok", True))
        self.assertIn("script.vacuum_clean_rooms", self.tick(30))


class UpstairsVacancyClock(unittest.TestCase):
    """The upstairs planner runs its own copy of the same module."""
    setUp = up.Upstairs.setUp
    tearDown = up.Upstairs.tearDown
    S = up.Upstairs.S
    occ = up.Upstairs.occ
    tick = up.Upstairs.tick

    def vacant_since(self, since):
        self.occ({})
        self.H[up.OCC]["attributes"]["floors"]["upstairs"]["since"] = since

    def launched(self, calls):
        return any(c[0] == "script.vacuum_clean_rooms" for c in calls)

    def test_a_clock_latched_before_an_occupied_spell_does_not_start_the_next_vacancy_at_once(self):
        self.vacant_since(self.now[0] - 3600)
        self.S("sensor.up_battery", "20")
        self.tick()
        self.assertIsNotNone(self.p.D.get("occ_quiet_since"))
        self.S("sensor.up_battery", "100")
        self.occ({"bedroom": "occupied"})
        for _ in range(3):
            self.assertFalse(self.launched(self.tick()))
        left = self.now[0]
        self.vacant_since(left)
        self.assertFalse(self.launched(self.tick()))          # was: started with an hour of "quiet"
        self.now[0] = left + self.va.START_QUIET_S + 30
        self.vacant_since(left)
        self.assertTrue(self.launched(self.tick()))




class PauseActivityCadence(unittest.TestCase):
    """ha 19340: only a pause with a return deadline gets the 30 s heartbeat, and that deadline is real."""
    tearDown = fixture.Vacuum.tearDown
    S = fixture.Vacuum.S
    tick = fixture.Vacuum.tick

    def setUp(self):
        fixture.Vacuum.setUp(self)
        frozen = self.p.segment_status()        # never-cleaned rooms publish next_due = now; hold it still
        self.p.segment_status = lambda: frozen

    def pubs(self):
        return [r for r in self.posts if r[0] == self.va.PUBLISH]

    def reposts_after(self, info, vs, offset):
        t0 = self.now[0]
        self.p.last_pub, self.p.D["pub_ts"] = None, 0
        self.p.publish(dict(info), vs, "Hall")
        n = len(self.pubs())
        self.now[0] = t0 + offset
        self.p.publish(dict(info), vs, "Hall")
        self.now[0] = t0
        return len(self.pubs()) > n

    def test_only_a_countdown_gets_the_fast_heartbeat(self):
        countdown = {"status": "presence_pause", "reason": "x", "return_at": self.now[0] + 600}
        cases = [("countdown", "paused", {"why": "p", "pause_activity": countdown}, "paused", True),
                 ("planner pause", "paused", {"why": "planner paused"}, "paused", False),
                 ("external pause", "idle", {"why": "paused by hand"}, "paused", False),
                 ("cancelled", "cancelled", {"why": "cancelled"}, "returning", False),
                 ("idle", "idle", {}, "docked", False)]
        for name, phase, info, vs, fast in cases:
            with self.subTest(name):
                self.p.D.update(phase=phase, paused_at=self.now[0])
                self.assertFalse(self.reposts_after(info, vs, 29))
                self.assertEqual(self.reposts_after(info, vs, 31), fast)
                self.assertTrue(self.reposts_after(info, vs, 301))

    def run_pause(self, motion, n=70):
        t0 = self.now[0]
        approach = sorted(self.va.APPROACH_SENSORS)[0]
        self.p.D.update(phase="paused", paused_at=t0, cur="Family Room", gi=0, pauses=[],
                        groups=[{"mode": "vacuum", "rooms": ["Family Room"]}])
        self.S(self.va.VAC, "paused")
        seen, dock_at = [], None
        for i in range(n):
            self.S(approach, "on" if motion((i + 1) * 10) else "off", 0)
            calls = self.tick(10)
            seen.append(self.pubs()[-1][2].get("pause_activity") or {})
            if "vacuum.return_to_base" in calls and dock_at is None:
                dock_at = self.now[0]
        return t0, seen, dock_at

    def test_a_presence_pause_publishes_the_deadline_the_dock_command_keeps(self):
        t0, seen, dock_at = self.run_pause(lambda el: True)
        deadlines = {a["return_at"] for a in seen if a.get("return_at") is not None}
        self.assertEqual(deadlines, {t0 + self.va.PARK_DOCK_S})
        self.assertEqual(dock_at, t0 + self.va.PARK_DOCK_S)

    def test_a_cleared_signal_still_names_a_reason(self):
        _, seen, _ = self.run_pause(lambda el: el < 200, n=40)
        paused = [a for a in seen if a.get("status") in ("presence_pause", "planner_pause")]
        self.assertIn("planner_pause", {a["status"] for a in paused})
        self.assertTrue(all(a.get("reason") for a in paused))


if __name__ == "__main__":
    unittest.main()
