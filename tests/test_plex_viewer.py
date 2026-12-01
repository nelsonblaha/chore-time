"""The original reward buyer in the published TV state, and the optional native Plex viewer receipt.

Everything runs against the isolated fixture house: fake Home Assistant states, no TV, no network.
"""
import sys
import time
import unittest

from test_chore_app import App, REPO

sys.path.insert(0, str(REPO))
import plex_viewer  # noqa: E402

RECEIPT = "sensor.living_room_plex_viewer"
PLEX, NETFLIX, CAST = "com.plexapp.android", "com.netflix.ninja", "com.google.android.apps.mediashell"
TV = "livingroom"


class ReceiptReader(unittest.TestCase):
    NOW = 1_800_000_000.0

    def receipt(self, state="verified", **attrs):
        base = {"enabled": True, "valid_until": self.NOW + 16, "reward_session": "s1",
                "expected_profile": "Zoe", "observed_profile": "Zoe", "playback_verified": True}
        base.update(attrs)
        return {"state": state, "attributes": base}

    def standing(self, session="s1", **attrs):
        receipt = plex_viewer.read(self.receipt(**attrs), self.NOW)
        return plex_viewer.standing(receipt, session), plex_viewer.reason(receipt, session)

    def test_a_tv_without_settings_has_no_guard(self):
        self.assertIsNone(plex_viewer.settings({}))
        self.assertIsNone(plex_viewer.settings({"plex_viewer": {}}))
        self.assertIsNone(plex_viewer.settings({"plex_viewer": {"entity": "  "}}))
        self.assertIsNone(plex_viewer.settings({"plex_viewer": "sensor.x"}))

    def test_settings_default_to_native_plex_and_a_bounded_wait(self):
        conf = plex_viewer.settings({"plex_viewer": {"entity": RECEIPT}})
        self.assertEqual(conf, {"entity": RECEIPT, "apps": {PLEX}, "max_hold_s": 120})
        self.assertEqual(plex_viewer.settings({"plex_viewer": {"entity": RECEIPT, "max_hold_s": 5}})["max_hold_s"], 30)
        self.assertEqual(plex_viewer.settings({"plex_viewer": {"entity": RECEIPT, "max_hold_s": 99999}})["max_hold_s"], 900)
        self.assertEqual(plex_viewer.settings({"plex_viewer": {"entity": RECEIPT, "max_hold_s": "x"}})["max_hold_s"], 120)
        self.assertEqual(plex_viewer.settings({"plex_viewer": {"entity": RECEIPT, "apps": ["a.b"]}})["apps"], {"a.b"})

    def test_a_complete_fresh_receipt_verifies_only_its_own_session(self):
        got = plex_viewer.read(self.receipt(), self.NOW)
        self.assertEqual(got, {"fresh": True, "reward_session": "s1", "expected_profile": "Zoe",
                               "observed_profile": "Zoe", "playback_verified": True,
                               "managed_reward_cast": False, "valid_until": self.NOW + 16})
        self.assertTrue(plex_viewer.verified(got, "s1"))
        self.assertFalse(plex_viewer.verified(got, "s2"))
        self.assertFalse(plex_viewer.verified(got, ""))
        self.assertFalse(plex_viewer.verified(None, "s1"))
        self.assertEqual(self.standing(), ("verified", "verified"))

    def test_this_session_at_the_picker_or_on_the_wrong_profile_is_waiting(self):
        self.assertEqual(self.standing(playback_verified=False), ("waiting", "playback"))
        for change in ({"observed_profile": "Guest", "playback_verified": False},
                       {"observed_profile": "Guest"},                       # "verified" for the wrong profile
                       {"observed_profile": "", "playback_verified": False}, {"observed_profile": None},
                       {"expected_profile": "", "observed_profile": ""}):
            self.assertEqual(self.standing(**change), ("waiting", "profile"), change)
        for not_a_boolean in ("true", "True", 1):
            self.assertEqual(self.standing(playback_verified=not_a_boolean), ("waiting", "playback"))

    def test_someone_elses_verified_playback_is_never_this_sessions(self):
        # the shape seen live while a grown-up watches with no reward session
        self.assertEqual(self.standing(reward_session=None, expected_profile="adult", observed_profile="adult"),
                         ("occupied", "other_playback"))
        self.assertEqual(self.standing(reward_session="s0"), ("occupied", "other_playback"))
        self.assertEqual(self.standing(session="s2"), ("occupied", "other_playback"))

    def test_a_guard_that_has_not_caught_up_is_unsettled(self):
        self.assertEqual(self.standing(reward_session=None, playback_verified=False), ("unsettled", "other_session"))
        self.assertEqual(self.standing(reward_session="s0", playback_verified=False), ("unsettled", "other_session"))
        for lapsed in (self.NOW, self.NOW - 1, self.NOW - 86400, None, "soon", True, float("nan"), float("inf"),
                       self.NOW * 1000):                                    # milliseconds are not epoch seconds
            got = plex_viewer.read(self.receipt(valid_until=lapsed), self.NOW)
            self.assertFalse(got["fresh"], lapsed)
            self.assertFalse(plex_viewer.verified(got, "s1"), lapsed)       # never a verification
            self.assertEqual((plex_viewer.standing(got, "s1"), plex_viewer.reason(got, "s1")),
                             ("unsettled", "stale_receipt"), lapsed)

    def test_only_has_own_transfer_of_this_session_makes_cast_count(self):
        def managed(session="s1", **attrs):
            return plex_viewer.managed_cast(plex_viewer.read(self.receipt(**attrs), self.NOW), session)
        self.assertTrue(managed(managed_reward_cast=True, playback_verified=False))
        self.assertTrue(managed(managed_reward_cast=True))
        self.assertTrue(managed(managed_reward_cast=True, valid_until=self.NOW - 5))   # lapsed: still the transfer
        self.assertFalse(managed())                                   # the field is absent
        self.assertFalse(managed(managed_reward_cast=False))
        self.assertFalse(managed(managed_reward_cast="true"))
        self.assertFalse(managed(managed_reward_cast=1))
        self.assertFalse(managed(managed_reward_cast=True, reward_session="s0"))
        self.assertFalse(managed(managed_reward_cast=True, reward_session=None))
        self.assertFalse(managed(session="", managed_reward_cast=True))
        self.assertFalse(plex_viewer.managed_cast(None, "s1"))

    def test_no_guard_at_all(self):
        for raw in (None, {}, "on", {"state": "unavailable", "attributes": self.receipt()["attributes"]},
                    {"state": "unknown", "attributes": self.receipt()["attributes"]},
                    {"state": "verified"}, {"state": "verified", "attributes": []},
                    self.receipt(enabled=False), self.receipt(enabled="true"), self.receipt(enabled=1),
                    self.receipt(enabled=None)):
            self.assertIsNone(plex_viewer.read(raw, self.NOW), raw)
            self.assertEqual(plex_viewer.standing(plex_viewer.read(raw, self.NOW), "s1"), "off")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.app = App()
        self.s = self.app.s
        self.s.HA["user_adults"] = {"jordan-ha": "jordan"}
        self.s.queue_tv_reward_pause = lambda tv, playback: None
        self.s.queue_tv_reward_resume = lambda tv, playback: None
        for kid in ("ava", "max", "zoe"):
            self.app.event(type="adjust", kid=kid, points=80, by="jordan", reason="test")

    def tearDown(self):
        self.app.close()

    def tv(self):
        return self.app.state()["tv"]["tvs"][TV]

    def buy(self, kid, reward, *with_):
        body = {"kid": kid, "reward": reward, "tv": TV}
        if with_:
            body.update({"with": list(with_), "kid_sessions": self.app.kid_sessions(kid, *with_)})
        code, reply = self.app.post("/api/spend", body)
        self.assertEqual(code, 200, reply)
        return reply["event"].get("group") or reply["event"]["id"]

    def start(self, session):
        for grant in self.tv()["grants"]:
            if (grant.get("group") or grant["id"]) == session:
                self.app.event(type="tv_started", ref=grant["id"], tv=TV, what="stream")

    def adult(self, path, session):
        code, reply = self.app.post(path, {"by": "jordan", "tv": TV, "session_id": session},
                                    {"X-HA-User": "jordan-ha"})
        self.assertEqual(code, 200, reply)
        return reply

    def audience(self, session):
        return next(x for x in self.tv()["reward_audiences"] if x["session_id"] == session)


class OriginalBuyer(Fixture):
    """Zoe sorts last among the kids, so a reader that took the first expected kid would always be wrong."""

    def test_a_solo_purchase_names_its_buyer_while_waiting_and_while_running(self):
        session = self.buy("zoe", "show")
        tv = self.tv()
        self.assertEqual(tv["reward_owner"], {"session_id": session, "reward": "show", "buyer": "zoe",
                                              "state": "waiting", "expected_kids": ["zoe"],
                                              "kinds": ["cast", "stream"]})
        self.assertEqual(self.audience(session)["buyer"], "zoe")
        self.start(session)
        self.assertEqual((self.tv()["reward_owner"]["buyer"], self.tv()["reward_owner"]["state"]), ("zoe", "active"))

    def test_a_shared_purchase_names_the_child_who_bought_it_not_the_first_in_kid_order(self):
        session = self.buy("zoe", "movie", "ava")
        row = self.audience(session)
        self.assertEqual((row["expected_kids"], row["buyer"], row["state"]), (["ava", "zoe"], "zoe", "waiting"))
        self.assertEqual(self.tv()["reward_owner"]["buyer"], "zoe")
        self.start(session)
        row = self.audience(session)
        self.assertEqual((row["expected_kids"], row["buyer"], row["state"]), (["ava", "zoe"], "zoe", "active"))

    def test_the_buyer_survives_a_pause_and_a_grown_ups_resume(self):
        session = self.buy("zoe", "movie", "ava")
        self.start(session)
        self.adult("/api/tv/reward_pause", session)
        tv = self.tv()
        self.assertEqual((self.audience(session)["state"], self.audience(session)["buyer"]), ("paused", "zoe"))
        self.assertEqual((tv["paused_reward"]["buyer"], tv["saved_rewards"][0]["buyer"]), ("zoe", "zoe"))
        self.assertNotIn("reward_owner", tv)       # a banked reward has no turn on the TV
        self.adult("/api/tv/reward_resume", session)
        tv = self.tv()
        self.assertEqual(tv["reward_owner"], {"session_id": session, "reward": "movie", "buyer": "zoe",
                                              "state": "active", "expected_kids": ["ava", "zoe"],
                                              "kinds": ["cast", "stream"]})

    def test_a_late_joiner_never_becomes_the_buyer(self):
        session = self.buy("max", "show")
        self.start(session)
        code, joined = self.app.post("/api/reward_join", {
            "kid": "ava", "session_id": session, "kid_sessions": self.app.kid_sessions("max", "ava")})
        self.assertEqual(code, 200, joined)
        row = self.audience(session)
        self.assertEqual((row["expected_kids"], row["buyer"]), (["ava", "max"], "max"))
        self.assertEqual(self.tv()["reward_owner"]["buyer"], "max")

    def test_a_saved_movie_resumed_with_a_sibling_keeps_its_buyer(self):
        session = self.buy("zoe", "movie")
        self.start(session)
        self.adult("/api/tv/reward_pause", session)
        code, resumed = self.app.post("/api/tv/reward_resume_child", {
            "kid": "zoe", "tv": TV, "session_id": session, "with": ["ava"],
            "kid_sessions": self.app.kid_sessions("zoe", "ava")})
        self.assertEqual(code, 200, resumed)
        row = self.audience(session)
        self.assertEqual((row["expected_kids"], row["buyer"], row["state"]), (["ava", "zoe"], "zoe", "active"))
        self.adult("/api/tv/reward_pause", session)
        self.assertEqual(self.audience(session)["buyer"], "zoe")

    def test_the_next_turn_is_the_oldest_purchase_whatever_the_audience_order_says(self):
        movie = self.buy("zoe", "movie")
        time.sleep(.01)
        show = self.buy("ava", "show")
        tv = self.tv()
        # The audience list is ordered by expiry, which puts the later, shorter show first.
        self.assertEqual([x["session_id"] for x in tv["reward_audiences"]], [show, movie])
        self.assertEqual((tv["reward_owner"]["session_id"], tv["reward_owner"]["buyer"]), (movie, "zoe"))
        self.start(show)   # a grown-up let the show go first: the running session owns the TV
        tv = self.tv()
        self.assertEqual((tv["reward_owner"]["session_id"], tv["reward_owner"]["buyer"], tv["reward_owner"]["state"]),
                         (show, "ava", "active"))

    def test_a_shared_session_without_a_recorded_buyer_publishes_none(self):
        until = time.time() + 3600
        for kid in ("ava", "zoe"):   # the shape of a shared purchase from before buyers were recorded
            self.app.event(type="spend", kid=kid, reward="movie", cost=1, tv=TV, until=until, minutes=60,
                           group="oldgroup", together=["ava", "zoe"])
        self.assertIsNone(self.audience("oldgroup")["buyer"])
        self.assertIsNone(self.tv()["reward_owner"]["buyer"])

    def test_spends_that_disagree_about_the_buyer_publish_none(self):
        events = [{"id": "a", "ts": 1, "type": "spend", "kid": "ava", "reward": "show", "group": "g"},
                  {"id": "b", "ts": 2, "type": "spend", "kid": "max", "reward": "show", "group": "g", "with_buyer": "zoe"}]
        self.assertEqual(self.s.reward_session_buyers(events), {"g": None})
        events[0]["kid"] = "zoe"
        self.assertEqual(self.s.reward_session_buyers(events), {"g": "zoe"})
        events.append({"id": "u", "ts": 3, "type": "undo", "ref": "b"})
        self.assertEqual(self.s.reward_session_buyers(events), {"g": "zoe"})


class GuardedTv(Fixture):
    """The fixture's living-room Sony stands in for the one TV that has viewer-guard settings."""

    def setUp(self):
        super().setUp()
        self.t = self.s.TVS[TV]
        self.t["plex_viewer"] = {"entity": RECEIPT, "max_hold_s": 120}
        self.app.set(self.t["television"], "on")
        self.front(PLEX)

    def front(self, app):
        self.app.set(self.t["remote"], "on", current_activity=app)

    def receipt(self, session, **attrs):
        base = {"enabled": True, "valid_until": time.time() + 300, "reward_session": session,
                "expected_profile": "Zoe", "observed_profile": "Zoe", "playback_verified": True}
        base.update(attrs)
        self.app.set(RECEIPT, "verified" if base["playback_verified"] else "waiting", **base)

    def pass_guard(self):
        """One pass of the clock-start decision, as both TV guard paths run it."""
        what = self.s.tv_status(self.t, "x")[0]
        self.s.start_armed_clocks("x", self.s.active_unlocks())
        return what

    def started(self):
        return [e["ref"] for e in self.s.read_events() if e["type"] == "tv_started"]


class ClockWaitsForTheBuyersPlex(GuardedTv):
    def test_native_plex_is_what_the_fixture_tv_reports(self):
        self.assertEqual(self.s.tv_status(self.t, "x")[0], "stream")
        self.assertEqual(self.s.app_of(self.t, "x"), PLEX)

    def test_the_clock_waits_until_the_buyers_profile_is_really_playing(self):
        session = self.buy("zoe", "movie")
        self.receipt(session, observed_profile="Guest", playback_verified=False)
        self.assertEqual(self.pass_guard(), "stream")
        self.assertEqual(self.started(), [])
        tv = self.tv()
        self.assertTrue(tv["grants"][0]["armed"])
        self.assertEqual(sorted(tv["plex_viewer_hold"]), ["reason", "session_id", "since", "until"])
        self.assertEqual((tv["plex_viewer_hold"]["session_id"], tv["plex_viewer_hold"]["reason"],
                          tv["plex_viewer_hold"]["until"]), (session, "profile", None))

        self.receipt(session, playback_verified=False)     # right profile, still on the picker
        self.pass_guard()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.tv()["plex_viewer_hold"]["reason"], "playback")

        self.receipt(session)
        before = time.time()
        self.pass_guard()
        self.assertEqual(self.started(), [session])
        tv = self.tv()
        self.assertFalse(tv["grants"][0]["armed"])
        self.assertNotIn("plex_viewer_hold", tv)
        self.assertAlmostEqual(tv["grants"][0]["until"], before + 100 * 60, delta=3)   # the whole movie time, from now

    def test_lingering_on_the_picker_with_a_fresh_receipt_is_never_billed(self):
        session = self.buy("zoe", "show")
        grant = {"id": session, "what": "show"}
        t0 = time.time()
        for passed in range(0, 3600, 2):        # an hour on the picker, the receipt renewed all the while
            if passed % 10 == 0:
                self.receipt(session, playback_verified=False, valid_until=t0 + passed + 16)
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + passed), passed)
        self.assertEqual(self.s.GUARD["plex_viewer_hold"][TV]["unsettled_s"], 0)
        self.assertEqual(self.started(), [])

    def test_another_viewers_programme_is_never_taken_as_the_buyers(self):
        session = self.buy("zoe", "show")
        grant = {"id": session, "what": "show"}
        t0 = time.time()
        for passed in range(0, 1800, 2):        # a grown-up's film was already playing when Zoe bought
            if passed % 10 == 0:
                self.receipt(None, expected_profile="adult", observed_profile="adult", valid_until=t0 + passed + 16)
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + passed), passed)
        hold = self.tv()["plex_viewer_hold"]
        self.assertEqual((hold["reason"], hold["until"]), ("other_playback", None))
        self.receipt("someone-elses-session", valid_until=t0 + 3600)    # verified, but for another session
        self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + 1800))
        self.assertEqual(self.started(), [])

    def test_without_a_receipt_for_this_turn_the_wait_is_bounded_and_never_taken_twice(self):
        session = self.buy("zoe", "show")
        grant = {"id": session, "what": "show"}
        t0 = time.time()
        self.receipt(None, playback_verified=False, valid_until=t0 + 900)    # the guard has not caught up
        self.pass_guard()
        self.assertEqual(self.started(), [])
        for passed in range(2, 120, 2):        # the guard looks every two seconds
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + passed), passed)
        hold = self.tv()["plex_viewer_hold"]
        self.assertEqual(hold["reason"], "other_session")
        self.assertAlmostEqual(hold["until"], t0 + 120, delta=1)
        self.assertFalse(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + 121))
        self.assertEqual(self.s.GUARD["plex_viewer_hold"][TV]["released"], "max_hold")
        self.pass_guard()
        self.assertEqual(self.started(), [session])
        self.assertFalse(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x"))

    def test_a_lapsed_receipt_gets_the_same_bounded_wait_not_an_instant_bill(self):
        session = self.buy("zoe", "show")
        grant = {"id": session, "what": "show"}
        t0 = time.time()
        self.receipt(session, playback_verified=False, valid_until=t0 - 600)    # nothing published for ten minutes
        self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0))
        self.assertEqual(self.tv()["plex_viewer_hold"]["reason"], "stale_receipt")
        self.receipt(session, playback_verified=False, valid_until=t0 + 900)    # Plex identified: fresh again
        for passed in range(2, 600, 2):
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + passed), passed)
        self.assertLessEqual(self.s.GUARD["plex_viewer_hold"][TV]["unsettled_s"], 2)

    def test_only_time_spent_waiting_without_a_receipt_counts_toward_the_limit(self):
        session = self.buy("zoe", "show")
        grant = {"id": session, "what": "show"}
        t0 = time.time()
        self.receipt(None, playback_verified=False, valid_until=t0 + 7200)
        for passed in (0, 2, 4, 6):
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + passed))
        # TV off for twenty minutes: no guard pass asks about the wait, and none of it is counted
        self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + 1206))
        self.assertAlmostEqual(self.s.GUARD["plex_viewer_hold"][TV]["unsettled_s"], 6, delta=.01)
        self.receipt(session, playback_verified=False, valid_until=t0 + 7200)   # now the guard names this session
        for passed in range(1208, 1808, 2):
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "stream", "x", now=t0 + passed))
        self.assertAlmostEqual(self.s.GUARD["plex_viewer_hold"][TV]["unsettled_s"], 6, delta=.01)
        self.assertEqual(self.started(), [])

    def test_every_unsupported_case_starts_the_clock_as_before(self):
        cases = {
            "no receipt entity": lambda s: None,
            "guard switched off": lambda s: self.receipt(s, enabled=False, playback_verified=False),
            "receipt unavailable": lambda s: self.app.set(RECEIPT, "unavailable", enabled=True,
                                                          valid_until=time.time() + 60),
            "another app in front": lambda s: (self.receipt(s, playback_verified=False), self.front(NETFLIX)),
            "plex cast from a phone": lambda s: (self.receipt(s, playback_verified=False), self.front(CAST)),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                self.app.states.pop(RECEIPT, None)
                self.front(PLEX)
                # straight into the ledger: several shows in a row would otherwise meet the screen-break rule
                session = self.app.event(type="spend", kid="zoe", reward="show", cost=0, tv=TV,
                                         until=time.time() + 1800, minutes=30)["id"]
                arrange(session)
                self.assertIn(self.pass_guard(), ("stream", "cast"))
                self.assertIn(session, self.started())
                self.assertNotIn("plex_viewer_hold", self.tv())
                self.app.event(type="tv_set_until", tv=TV, until=time.time() - 1, by="jordan", action="lock")
                time.sleep(.01)

    def test_has_own_transfer_through_the_cast_receiver_keeps_the_clock_waiting(self):
        session = self.buy("zoe", "movie")
        self.receipt(session, observed_profile="Guest", playback_verified=False)
        self.pass_guard()                                    # native Plex on the wrong profile: waiting
        self.assertEqual(self.started(), [])
        self.front(CAST)                                     # HA moves the session to the TV's Plex Cast receiver
        self.receipt(session, observed_profile="Guest", playback_verified=False, managed_reward_cast=True)
        self.assertEqual(self.pass_guard(), "cast")
        self.assertEqual(self.started(), [])
        self.assertEqual(self.tv()["plex_viewer_hold"]["reason"], "profile")
        self.receipt(session, playback_verified=False, managed_reward_cast=True)   # right profile, loading
        self.pass_guard()
        self.assertEqual(self.started(), [])
        self.assertEqual(self.tv()["plex_viewer_hold"]["reason"], "playback")
        grant = {"id": session, "what": "movie"}
        t0 = time.time()
        self.receipt(session, playback_verified=False, managed_reward_cast=True, valid_until=t0 + 3600)
        for passed in range(2, 900, 2):                      # no arbitrary cutoff while the transfer is pending
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "cast", "x", now=t0 + passed), passed)
        self.receipt(session, managed_reward_cast=True)      # the matching playback receipt
        self.pass_guard()
        self.assertEqual(self.started(), [session])
        self.assertNotIn("plex_viewer_hold", self.tv())

    def test_ordinary_casting_is_billed_as_before_even_with_a_receipt_for_the_session(self):
        cases = {
            "field absent": {},
            "not managed": {"managed_reward_cast": False},
            "not a boolean": {"managed_reward_cast": "true"},
            "managed, but for another session": {"managed_reward_cast": True, "reward_session": "another"},
            "managed, but no session": {"managed_reward_cast": True, "reward_session": None},
        }
        for name, attrs in cases.items():
            with self.subTest(name):
                self.front(CAST)
                session = self.app.event(type="spend", kid="zoe", reward="show", cost=0, tv=TV,
                                         until=time.time() + 1800, minutes=30)["id"]
                self.receipt(session, **{"playback_verified": False, **attrs})
                self.assertEqual(self.pass_guard(), "cast")
                self.assertIn(session, self.started())
                self.assertNotIn("plex_viewer_hold", self.tv())
                self.app.event(type="tv_set_until", tv=TV, until=time.time() - 1, by="jordan", action="lock")
                time.sleep(.01)

    def test_a_transfer_whose_receipt_lapses_only_gets_the_bounded_wait(self):
        session = self.buy("zoe", "show")
        grant = {"id": session, "what": "show"}
        t0 = time.time()
        self.front(CAST)
        self.receipt(session, playback_verified=False, managed_reward_cast=True, valid_until=t0 - 1)
        for passed in range(0, 120, 2):
            self.assertTrue(self.s.plex_viewer_hold(TV, self.t, grant, "cast", "x", now=t0 + passed), passed)
        self.assertEqual(self.tv()["plex_viewer_hold"]["reason"], "stale_receipt")
        self.assertFalse(self.s.plex_viewer_hold(TV, self.t, grant, "cast", "x", now=t0 + 122))

    def test_leaving_plex_for_another_app_starts_the_clock_at_once(self):
        session = self.buy("zoe", "show")
        self.receipt(session, playback_verified=False)
        self.pass_guard()
        self.assertEqual(self.started(), [])
        self.front(NETFLIX)
        self.pass_guard()
        self.assertEqual(self.started(), [session])

    def test_a_tv_without_the_setting_never_waits(self):
        del self.t["plex_viewer"]
        session = self.buy("zoe", "movie")
        self.receipt(session, observed_profile="Guest", playback_verified=False)
        self.pass_guard()
        self.assertEqual(self.started(), [session])

    def test_video_games_are_not_held(self):
        session = self.buy("zoe", "games")
        self.receipt(session, playback_verified=False)
        self.front("com.sony.dtv.tvinput.external")     # the console's HDMI input
        self.assertEqual(self.pass_guard(), "hdmi")
        self.assertEqual(self.started(), [session])

    def test_a_held_turn_keeps_the_queue_behind_it(self):
        first = self.buy("zoe", "movie")
        time.sleep(.01)
        second = self.buy("ava", "show")
        self.receipt(first, playback_verified=False)
        self.pass_guard()
        self.assertEqual(self.started(), [])            # Ava's later show does not jump ahead
        self.receipt(first)
        self.pass_guard()
        self.assertEqual(self.started(), [first])
        self.pass_guard()
        self.assertEqual(self.started(), [first])       # and it still waits its turn behind the running movie

    def test_a_receipt_for_a_later_purchase_cannot_start_it_ahead_of_the_turn(self):
        first = self.buy("zoe", "movie")
        time.sleep(.01)
        second = self.buy("ava", "show")
        self.receipt(second, expected_profile="Ava", observed_profile="Ava")
        self.pass_guard()
        self.assertEqual(self.started(), [])
        hold = self.tv()["plex_viewer_hold"]
        self.assertEqual((hold["session_id"], hold["reason"]), (first, "other_playback"))

    def test_a_shared_session_starts_together_once_verified(self):
        session = self.buy("zoe", "movie", "ava")
        ids = sorted(g["id"] for g in self.tv()["grants"])
        self.receipt(session, playback_verified=False)
        self.pass_guard()
        self.assertEqual(self.started(), [])
        self.receipt(session)
        self.pass_guard()
        self.assertEqual(sorted(self.started()), ids)
        self.assertTrue(all(not g["armed"] for g in self.tv()["grants"]))

    def test_the_chore_time_guard_uses_the_same_decision(self):
        session = self.buy("zoe", "show")
        grants = self.s.active_unlocks()[TV]
        self.receipt(session, playback_verified=False)
        self.assertEqual(self.s.armed_clocks_to_start(TV, self.t, grants, "stream", "x"), [])
        self.receipt(session)
        self.assertEqual([u["id"] for u in self.s.armed_clocks_to_start(TV, self.t, grants, "stream", "x")], [session])
        self.assertEqual(self.s.armed_clocks_to_start(TV, self.t, grants, "idle", "x"), [])


class ResumedRewardGetsItsTimeBack(GuardedTv):
    def setUp(self):
        super().setUp()
        self.session = self.buy("zoe", "movie")
        self.start(self.session)
        self.adult("/api/tv/reward_pause", self.session)
        self.remaining = self.tv()["paused_reward"]["remaining_s"]
        self.resumed_at = time.time()
        self.adult("/api/tv/reward_resume", self.session)
        self.pending = dict(self.s.GUARD["plex_viewer_resume"][TV])

    def resumes(self):
        return [e for e in self.s.read_events() if e["type"] == "tv_reward_resume"]

    def until(self):
        return self.tv()["grants"][0]["until"]

    def passes(self, first, last, **receipt):
        """Guard passes every two seconds, the receipt renewed as a live publisher would."""
        for passed in range(first, last + 1, 2):
            if receipt:
                self.receipt(valid_until=self.resumed_at + passed + 16, **receipt)
            self.s.plex_viewer_reanchor("x", now=self.resumed_at + passed)

    def test_verified_playback_restarts_the_saved_time_once(self):
        self.assertAlmostEqual(self.until(), self.resumed_at + self.remaining, delta=2)
        self.passes(2, 20, session=self.session, observed_profile="Guest", playback_verified=False)
        self.assertEqual(len(self.resumes()), 1)          # not the buyer yet: nothing changes

        self.passes(46, 46, session=self.session)
        events = self.resumes()
        self.assertEqual(len(events), 2)
        self.assertEqual((events[1]["by"], events[1]["ref"], events[1]["session"]),
                         ("plex_viewer", events[0]["id"], self.session))
        self.assertAlmostEqual(events[1]["until"], self.resumed_at + 46 + self.remaining, delta=.01)
        self.assertAlmostEqual(self.until(), self.resumed_at + 46 + self.remaining, delta=.01)
        self.assertEqual(self.audience(self.session)["buyer"], "zoe")

        self.passes(60, 60, session=self.session)
        self.assertEqual(len(self.resumes()), 2)          # once only

    def test_a_long_look_at_the_picker_is_handed_back_in_full(self):
        self.passes(2, 900, session=self.session, playback_verified=False)     # fifteen minutes choosing
        self.assertEqual(self.s.GUARD["plex_viewer_resume"][TV]["unsettled_s"], 0)
        self.passes(902, 902, session=self.session)
        self.assertAlmostEqual(self.until(), self.resumed_at + 902 + self.remaining, delta=.01)

    def test_a_grown_ups_programme_in_the_way_is_not_charged_to_the_child(self):
        self.passes(2, 600, session=None, expected_profile="adult", observed_profile="adult")
        self.assertEqual(len(self.resumes()), 1)
        self.assertEqual(self.s.GUARD["plex_viewer_resume"][TV]["unsettled_s"], 0)
        self.passes(602, 602, session=self.session)
        self.assertAlmostEqual(self.until(), self.resumed_at + 602 + self.remaining, delta=.01)

    def test_nothing_is_handed_back_once_the_bounded_wait_is_used_up(self):
        self.passes(2, 118, session=None, playback_verified=False)      # the guard never names this session
        self.assertIn(TV, self.s.GUARD["plex_viewer_resume"])
        self.passes(120, 124, session=None, playback_verified=False)
        self.assertNotIn(TV, self.s.GUARD["plex_viewer_resume"])
        self.passes(126, 126, session=self.session)
        self.assertEqual(len(self.resumes()), 1)
        self.assertAlmostEqual(self.until(), self.resumed_at + self.remaining, delta=2)

    def test_a_reward_that_has_run_out_is_never_revived(self):
        self.receipt(self.session, valid_until=self.resumed_at + self.remaining + 600)
        self.s.plex_viewer_reanchor("x", now=self.resumed_at + self.remaining + 1)
        self.assertEqual(len(self.resumes()), 1)
        self.assertNotIn(TV, self.s.GUARD["plex_viewer_resume"])

    def test_unsupported_cases_leave_the_resumed_clock_alone(self):
        cases = {
            "another app in use": lambda: (self.receipt(self.session), self.front(NETFLIX)),
            "plex cast from a phone": lambda: (self.receipt(self.session), self.front(CAST)),
            "guard switched off": lambda: self.receipt(self.session, enabled=False),
            "no receipt": lambda: self.app.states.pop(RECEIPT, None),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                self.front(PLEX)
                self.s.GUARD["plex_viewer_resume"][TV] = dict(self.pending)
                arrange()
                self.s.plex_viewer_reanchor("x", now=self.resumed_at + 30)
                self.assertEqual(len(self.resumes()), 1)
                self.assertNotIn(TV, self.s.GUARD["plex_viewer_resume"])

    def test_has_own_transfer_through_the_cast_receiver_keeps_the_hand_back(self):
        self.passes(2, 10, session=self.session, observed_profile="Guest", playback_verified=False)
        self.front(CAST)                                     # native wrong profile -> HA's Plex Cast transfer
        self.passes(12, 300, session=self.session, playback_verified=False, managed_reward_cast=True)
        self.assertEqual(len(self.resumes()), 1)
        self.assertIn(TV, self.s.GUARD["plex_viewer_resume"])
        self.assertEqual(self.s.GUARD["plex_viewer_resume"][TV]["unsettled_s"], 0)
        self.passes(302, 302, session=self.session, managed_reward_cast=True)
        events = self.resumes()
        self.assertEqual((len(events), events[-1]["by"]), (2, "plex_viewer"))
        self.assertAlmostEqual(self.until(), self.resumed_at + 302 + self.remaining, delta=.01)

    def test_the_lock_page_is_not_watching_so_the_wait_continues(self):
        self.app.set(self.t["television"], "off")
        self.passes(2, 30, session=self.session, playback_verified=False)
        self.assertEqual(len(self.resumes()), 1)
        self.assertIn(TV, self.s.GUARD["plex_viewer_resume"])
        self.app.set(self.t["television"], "on")
        self.passes(40, 40, session=self.session)
        self.assertEqual(len(self.resumes()), 2)

    def test_a_verified_receipt_is_not_enough_while_the_tv_is_not_on_plex(self):
        self.app.set(self.t["television"], "off")
        self.passes(2, 124, session=self.session)        # says verified, but the TV is off: stale evidence
        self.assertEqual(len(self.resumes()), 1)
        self.assertNotIn(TV, self.s.GUARD["plex_viewer_resume"])

    def test_a_grown_ups_own_change_to_the_clock_wins(self):
        self.app.event(type="tv_set_until", tv=TV, until=time.time() + 600, by="jordan", action="plus")
        self.passes(30, 30, session=self.session)
        self.assertEqual(len(self.resumes()), 1)
        self.assertAlmostEqual(self.until(), time.time() + 600, delta=3)

    def test_a_newer_pause_wins(self):
        time.sleep(.01)
        self.adult("/api/tv/reward_pause", self.session)
        self.receipt(self.session)
        self.s.plex_viewer_reanchor("x", now=time.time() + 5)
        self.assertEqual(len(self.resumes()), 1)
        self.assertEqual(self.audience(self.session)["state"], "paused")

    def test_a_child_resume_is_remembered_the_same_way(self):
        time.sleep(.01)
        self.adult("/api/tv/reward_pause", self.session)
        self.s.GUARD["plex_viewer_resume"].clear()
        code, resumed = self.app.post("/api/tv/reward_resume_child", {
            "kid": "zoe", "tv": TV, "session_id": self.session,
            "kid_session": self.app.kid_sessions("zoe")["zoe"]})
        self.assertEqual(code, 200, resumed)
        row = self.s.GUARD["plex_viewer_resume"][TV]
        self.assertEqual((row["session_id"], row["event"]), (self.session, resumed["event"]["id"]))
        self.receipt(self.session)
        self.s.plex_viewer_reanchor("x", now=row["at"] + 50)
        self.assertAlmostEqual(self.until(), row["at"] + 50 + row["remaining_s"], delta=.01)


class OtherTvsAreUntouched(Fixture):
    def test_a_resume_on_a_tv_without_the_setting_is_not_remembered(self):
        session = self.buy("zoe", "movie")
        self.start(session)
        self.adult("/api/tv/reward_pause", session)
        self.adult("/api/tv/reward_resume", session)
        self.assertEqual(self.s.GUARD.get("plex_viewer_resume") or {}, {})
        self.s.plex_viewer_reanchor("x")
        self.assertEqual(len([e for e in self.s.read_events() if e["type"] == "tv_reward_resume"]), 1)


if __name__ == "__main__":
    unittest.main()
