"""Ben 12-04: a "No scannable mail" press answers the porch camera's latest mail delivery, for Inbox's Paper chip."""
import unittest

from test_chore_app import App


class NoScanMailTest(unittest.TestCase):
    def setUp(self):
        self.app = App()
        self.addCleanup(self.app.close)

    def deliver(self, event_id, at):
        return self.app.s.append({"type": "reopen", "chore": "mail", "by": "mail detector", "note": "Mail.",
                                  "source": "mail_delivery", "source_event": event_id, "delivery_ts": at})

    def test_a_press_answers_the_latest_delivery_without_touching_the_chore(self):
        self.assertEqual(self.app.s.derive()["mail_scan"],
                         {"delivery": None, "no_scan": None, "answered": False, "open": False})
        self.deliver("a", 1000.0)
        latest = self.deliver("b", 2000.0)
        before = self.app.s.derive()
        self.assertEqual((before["mail_scan"]["delivery"]["ref"], before["mail_scan"]["answered"]),
                         (latest["id"], False))
        code, _ = self.app.post("/api/no_scan_mail", {"by": "jordan"})
        self.assertEqual(code, 200)
        row = self.app.s.read_events()[-1]
        self.assertEqual({k: row[k] for k in ("type", "chore", "by", "ref")},
                         {"type": "no_scan_mail", "chore": "mail", "by": "jordan", "ref": latest["id"]})
        self.assertIsInstance(row["at"], float)
        after = self.app.s.derive()
        self.assertTrue(after["mail_scan"]["answered"])
        self.assertEqual(after["mail_scan"]["no_scan"]["by"], "jordan")
        self.assertEqual(after["board"].get("mail"), before["board"].get("mail"))   # sorting is a separate thing
        self.deliver("c", 3000.0)                                                  # new mail: unanswered again
        self.assertFalse(self.app.s.derive()["mail_scan"]["answered"])

    def test_open_tracks_answered_and_lapses_after_three_days(self):
        import time
        row = self.deliver("a", time.time())
        self.assertTrue(self.app.s.derive()["mail_scan"]["open"])
        self.app.post("/api/no_scan_mail", {"by": "jordan"})
        self.assertFalse(self.app.s.derive()["mail_scan"]["open"])
        self.assertEqual(self.app.post("/api/no_scan_mail", {"by": "jordan"})[0], 200)   # a repeat is harmless
        self.assertEqual(self.app.s.read_events()[-1]["ref"], row["id"])
        self.deliver("b", time.time())
        later = time.time() + 3 * 86400 + 1
        real = time.time
        try:
            time.time = lambda: later
            self.assertFalse(self.app.s.mail_scan_state(self.app.s.read_events())["open"])
        finally:
            time.time = real

    def test_an_undone_delivery_is_not_the_one_answered(self):
        kept = self.deliver("a", 1000.0)
        wrong = self.deliver("b", 2000.0)
        self.app.s.append({"type": "undo", "ref": wrong["id"], "by": "jordan"})
        self.assertEqual(self.app.post("/api/no_scan_mail", {"by": "jordan"})[0], 200)
        self.assertEqual(self.app.s.read_events()[-1]["ref"], kept["id"])

    def test_a_press_with_no_delivery_records_no_ref_and_strangers_are_refused(self):
        self.assertEqual(self.app.post("/api/no_scan_mail", {"by": "nobody"})[0], 400)
        self.assertEqual(self.app.post("/api/no_scan_mail", {})[0], 400)
        self.assertEqual(self.app.post("/api/no_scan_mail", {"by": "jordan"})[0], 200)
        self.assertIsNone(self.app.s.read_events()[-1]["ref"])

    def test_the_ha_relay_user_stands_for_its_grown_up(self):
        self.app.s.HA["user_adults"] = {"ha-user-1": "jordan"}
        code, _ = self.app.post("/api/no_scan_mail", {}, headers={"X-HA-User": "ha-user-1"})
        self.assertEqual(code, 200)
        row = self.app.s.read_events()[-1]
        self.assertEqual((row["by"], row["ha_user"]), ("jordan", "ha-user-1"))
        code, _ = self.app.post("/api/no_scan_mail", {}, headers={"X-HA-User": "shared-panel"})   # Sun Room phone
        self.assertEqual(code, 200)
        row = self.app.s.read_events()[-1]
        self.assertEqual((row["by"], row["ha_user"]), ("ha_panel", "shared-panel"))
        self.assertEqual(self.app.post("/api/no_scan_mail", {"by": "kid1"},
                                       headers={"X-HA-User": "shared-panel"})[0], 400)   # no claiming a name
        self.app.s.HA["user_kids"] = {"kid-login": ["kid1"]}                       # ha-5 20671: a kid's own login
        self.assertEqual(self.app.post("/api/no_scan_mail", {}, headers={"X-HA-User": "kid-login"})[0], 400)

    def test_mail_scan_is_a_top_level_attribute_of_the_state_sensor(self):
        """ha-ui 20649: the Sun Room phone's button card reads top-level attributes only."""
        latest = self.deliver("a", 1000.0)
        sent, old_post = [], self.app.s.ha_post_state
        self.app.s.ha_post_state = lambda entity, value, attrs, tok: sent.append((entity, attrs))
        try:
            self.app.s.GUARD.pop("state_sig", None)
            self.app.orig["push_state_sensor"](self.app.s.derive())
        finally:
            self.app.s.ha_post_state = old_post
        manifest = next(attrs for entity, attrs in reversed(sent) if entity == "sensor.chore_state")
        self.assertEqual(manifest["mail_scan"]["delivery"]["ref"], latest["id"])
        self.assertFalse(manifest["mail_scan"]["answered"])


if __name__ == "__main__":
    unittest.main()
