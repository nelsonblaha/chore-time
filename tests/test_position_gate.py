"""12-05 (ha-2 21692): position calls are capped per robot and back off after failures, from every caller."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import locator  # noqa: E402


class PositionGate(unittest.TestCase):
    def setUp(self):
        locator._POS.clear()

    def test_at_most_one_call_per_thirty_seconds_per_robot(self):
        self.assertTrue(locator.position_gate("vacuum.a", now=1000))
        self.assertFalse(locator.position_gate("vacuum.a", now=1015))
        self.assertTrue(locator.position_gate("vacuum.b", now=1015))       # another robot has its own slot
        self.assertTrue(locator.position_gate("vacuum.a", now=1030))

    def test_failures_back_off_and_a_success_resets(self):
        t = 1000
        for wait in locator.POSITION_BACKOFF_S + (locator.POSITION_BACKOFF_S[-1],):
            self.assertTrue(locator.position_gate("vacuum.a", now=t))
            locator.position_result("vacuum.a", False)
            self.assertFalse(locator.position_gate("vacuum.a", now=t + wait - 1))
            t += wait
        self.assertTrue(locator.position_gate("vacuum.a", now=t))
        locator.position_result("vacuum.a", True)
        self.assertTrue(locator.position_gate("vacuum.a", now=t + locator.POSITION_MIN_S))

    def test_robot_position_does_not_call_home_assistant_inside_the_gap(self):
        g = {"HA_URL": "http://ha"}
        with mock.patch.object(locator.urllib.request, "urlopen", side_effect=OSError("map failure")) as up:
            self.assertIsNone(locator.robot_position(g, "t", "vacuum.a"))
            self.assertIsNone(locator.robot_position(g, "t", "vacuum.a"))
            self.assertEqual(up.call_count, 1)


if __name__ == "__main__":
    unittest.main()
