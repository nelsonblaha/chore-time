"""12-05 (ha-2 21692, ha-5 21773): position calls are capped per robot and back off after failures, from every
caller; inside the gap a caller gets the shared last fix when it is fresh enough for it, and nothing is dropped."""
import io
import json
import os
import socket
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import locator  # noqa: E402

G = {"HA_URL": "http://ha"}


def reply(x, y):
    return io.BytesIO(json.dumps({"service_response": {"vacuum.a": {"x": x, "y": y}}}).encode())


class PositionGate(unittest.TestCase):
    def setUp(self):
        locator._POS.clear()
        self.t = [1000.0]
        p = mock.patch.object(locator.time, "time", lambda: self.t[0])
        p.start()
        self.addCleanup(p.stop)

    def test_at_most_one_call_per_thirty_seconds_per_robot(self):
        self.assertTrue(locator.position_gate("vacuum.a", now=1000))
        self.assertFalse(locator.position_gate("vacuum.a", now=1015))
        self.assertTrue(locator.position_gate("vacuum.b", now=1015))       # another robot has its own slot
        self.assertTrue(locator.position_gate("vacuum.a", now=1030))

    def test_one_failure_does_not_back_off_two_do_and_a_success_resets(self):
        t = 1000
        self.assertTrue(locator.position_gate("vacuum.a", now=t))
        locator.position_result("vacuum.a", None, now=t)
        t += locator.POSITION_MIN_S
        for wait in locator.POSITION_BACKOFF_S + (locator.POSITION_BACKOFF_S[-1],):
            self.assertTrue(locator.position_gate("vacuum.a", now=t))
            locator.position_result("vacuum.a", None, now=t)
            self.assertFalse(locator.position_gate("vacuum.a", now=t + wait - 1))
            t += wait
        self.assertTrue(locator.position_gate("vacuum.a", now=t))
        locator.position_result("vacuum.a", (1, 2), now=t)
        self.assertTrue(locator.position_gate("vacuum.a", now=t + locator.POSITION_MIN_S))

    def test_inside_the_gap_callers_share_the_last_fix_by_age(self):
        with mock.patch.object(locator.urllib.request, "urlopen", side_effect=[reply(5, 6)]) as up:
            self.assertEqual(locator.robot_position(G, "t", "vacuum.a"), (5, 6))
            self.t[0] += 4
            self.assertEqual(locator.robot_position(G, "t", "vacuum.a", max_age=15), (5, 6))
            self.assertIsNone(locator.robot_position(G, "t", "vacuum.a", max_age=3))   # calibration: too old
            self.assertIsNone(locator.robot_position(G, "t", "vacuum.a", max_age=0))
            self.assertEqual(up.call_count, 1)

    def test_a_callers_short_timeout_does_not_back_off_everyone(self):
        slow = urllib.error.URLError(socket.timeout("timed out"))
        with mock.patch.object(locator.urllib.request, "urlopen", side_effect=slow):
            for _ in range(4):
                locator.robot_position(G, "t", "vacuum.a", timeout=3)
                self.t[0] += locator.POSITION_MIN_S
        self.assertEqual(locator._POS["vacuum.a"]["fails"], 0)
        self.assertTrue(locator.position_gate("vacuum.a", now=self.t[0]))


class Callers(unittest.TestCase):
    def setUp(self):
        locator._POS.clear()
        self.loc = locator.Locator.__new__(locator.Locator)
        self.loc.cfg = {"vacuum.a": {}}
        self.learned = []
        self.loc.learn = lambda vac, x, y, room, proof=False: self.learned.append((x, y, room))
        self.loc.fix = {}

    def test_a_gated_teach_keeps_its_sighting_until_a_fresh_fix_or_it_expires(self):
        q = [{"vacuum": "vacuum.a", "room": "Kitchen", "at": 1000.0, "weight": 1}]
        self.loc.g = {"LOCATOR_TEACH": q}
        with mock.patch.object(self.loc, "position", return_value=None):
            self.loc.teach(1005.0)
        self.assertEqual(len(q), 1)                                     # not dropped
        with mock.patch.object(self.loc, "position", return_value=(3, 4)):
            self.loc.teach(1010.0)
        self.assertEqual(q, [])
        self.assertEqual(self.learned, [(3, 4, "Kitchen")])
        q.append({"vacuum": "vacuum.a", "room": "Hall", "at": 1000.0})
        with mock.patch.object(self.loc, "position", return_value=None):
            self.loc.teach(1030.0)
        self.assertEqual(q, [])                                         # expired after 20 s

    def test_a_shared_fix_from_before_the_robot_stopped_is_no_position_yet(self):
        # ha-5 21844: a cached fix taken while it was still cleaning must not count as a current observation
        locator.position_result("vacuum.a", (7, 8), now=1000.0)
        self.loc.last, self.loc.classify = {}, lambda vac, x, y: ("Kitchen", {})
        self.loc.position = lambda vac, max_age=None: (7, 8)
        out = self.loc.locate("vacuum.a", {}, "idle", 1010.0, None, 1020.0)
        self.assertEqual(out["why"], "no position yet")
        self.assertEqual(self.loc.fix["vacuum.a"]["at"], 1000.0)
        locator.position_result("vacuum.a", (7, 9), now=1040.0)
        self.loc.position = lambda vac, max_age=None: (7, 9)
        out = self.loc.locate("vacuum.a", {}, "idle", 1010.0, None, 1040.0)
        self.assertNotEqual(out["why"], "no position yet")


if __name__ == "__main__":
    unittest.main()
