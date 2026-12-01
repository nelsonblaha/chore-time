"""Robot hero jobs (vacuum_help): a stuck robot or an empty water tank opens a job for the kids by itself.

    python3 -m unittest discover -s tests -v        (from the repo root)
"""
import json
import time
import unittest

from test_chore_app import Case

ERR, DOCK, ROOM, WATER = ("sensor.down_robot_vacuum_error", "sensor.down_robot_dock_error",
                          "sensor.down_robot_current_room", "binary_sensor.down_robot_dock_dirty_water_box")
HELP = {"points": {"rescue": 3, "water": 2, "sensors": 2},
        "robots": [{"id": "down", "name": "Robo", "floor": "Downstairs", "vacuum": "vacuum.down",
                    "error": ERR, "dock_error": DOCK,
                    "sensors_left": "sensor.down_robot_sensor_time_left", "sensors_reset": "button.down_robot_reset_sensor",
                    "water": [WATER], "room": ["sensor.down_robot_room_live", ROOM],
                    "rooms": {"Kitchen": ["kitchen"], "Porch": ["porch"]}}]}
SPACES = [{"id": "kitchen", "name": "Kitchen", "floor": "Downstairs", "map_rooms": ["kitchen"], "chores": ["kitchen"]},
          {"id": "porch", "name": "Porch", "floor": "Downstairs", "map_rooms": ["porch"], "chores": []}]


class RobotHeroJobs(Case):
    def setUp(self):
        super().setUp()
        import vacuum_help
        self.vh = vacuum_help
        self.s.HOUSE["vacuum_help"], self.s.HOUSE["tidy_spaces"] = HELP, SPACES
        self.h = vacuum_help.Helper(vars(self.s), HELP)
        for e, v in (("vacuum.down", "docked"), (ERR, "none"), (DOCK, "ok"), (WATER, "off"), (ROOM, "Kitchen"), ("sensor.down_robot_sensor_time_left", "5000")):
            self.app.set(e, v, ago=3600)

    def job(self, cid):
        return next(c for c in self.app.state()["config"]["chores"] if c["id"] == cid)

    def tick(self, now=None):
        self.h.tick(now)

    def physically_finish(self, kid, cid):
        self.assertEqual(self.app.post("/api/start", {"kid": kid, "chore": cid})[0], 200)
        time.sleep(0.02)
        if cid.startswith("help_rescue_"):
            self.app.set(ERR, "none")
            self.app.set("vacuum.down", "docked")
        else:
            self.app.set(DOCK, "ok")
            self.app.set(WATER, "off")
        code, result = self.app.post("/api/report", {"kid": kid, "chore": cid, "feeling": "ok"})
        self.assertEqual(code, 200, result)
        return result["event"]

    def test_main_brush_jam_marks_the_room_untidy_and_opens_a_rescue_as_big_news(self):
        # "if a vacuum gets main brush jammed in a room, it's instantly declared untidy"; rescuing it is a hero job
        self.app.pass_report("zoe", "kitchen", points=4)
        self.assertTrue(self.app.state()["board"]["kitchen"]["clean_until"])
        self.app.set(ERR, "main_brush_jammed")
        self.tick(time.time() + 60)
        st = self.app.state()
        self.assertFalse(st["board"]["kitchen"]["clean_until"])                 # untidy at once
        self.assertEqual(st["tidy_spaces"]["kitchen"]["state"], "untidy")
        self.assertIsNone(self.job("help_rescue_down").get("closed"))
        b = st["board"]["help_rescue_down"]
        self.assertEqual(b["price"], 3)
        self.assertIn("Home button", b["note"])
        self.assertIn("tidy at least part of Kitchen", b["note"])               # the rescue comes with tidying
        self.assertIn("plus stars for the part of Kitchen you tidy", b["note"])
        self.assertIn("help_rescue_down", [a["chore"] for a in st["announce_all"]])   # flashes + fanfare on the kids' screens
        self.tick()                                                              # once per jam
        self.assertEqual(sum(1 for e in self.s.read_events() if e.get("chore") == "help_rescue_down" and e["type"] == "reopen"), 1)

    def test_auto_verified_rescue_does_not_claim_unverified_room_tidying(self):
        self.app.pass_report("zoe", "kitchen", points=4)
        self.app.set(ERR, "main_brush_jammed")
        self.tick(time.time() + 60)
        ev = self.physically_finish("max", "help_rescue_down")
        self.assertEqual(ev["partial_of"], ["kitchen"])
        st = self.app.state()
        self.assertEqual(st["board"]["kitchen"]["price"], 4)                     # robot docking proves no room tidying
        self.assertFalse(st["board"]["kitchen"]["clean_until"])
        self.assertNotIn("tidied part", next(h for h in st["history"] if h.get("id") == ev["id"])["chore_name"])
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")
        self.assertNotIn("help_rescue_down", [a["chore"] for a in st["announce_all"]])

    def test_main_brush_rescue_with_base_pay_does_not_claim_room_tidying(self):
        self.app.set(ERR, "main_brush_jammed", ago=60)
        self.tick()
        ev = self.physically_finish("max", "help_rescue_down")
        report = next(h for h in self.app.state()["history"] if h.get("id") == ev["id"])
        self.assertNotIn("partial_of", report)
        self.assertNotIn("tidied part", report["chore_name"])

    def test_a_room_without_jobs_is_marked_untidy(self):
        self.app.post("/api/space_tidy", {"space": "porch", "tidy": True, "by": "jordan"})
        self.app.set(ROOM, "Porch")
        self.app.set(ERR, "main_brush_jammed")
        self.tick(time.time() + 60)
        st = self.app.state()
        self.assertEqual(st["tidy_spaces"]["porch"]["state"], "untidy")
        self.assertEqual(st["board"]["help_rescue_down"]["price"], 3)
        self.assertIn("part of Porch", st["board"]["help_rescue_down"]["note"])

    def test_first_confirmed_jam_in_unrated_space_survives_restart(self):
        self.assertEqual(self.app.state()["tidy_spaces"]["porch"]["state"], "unknown")
        self.app.set(ROOM, "Porch")
        self.app.set(ERR, "main_brush_jammed", ago=60)
        self.tick()
        self.h = self.vh.Helper(vars(self.s), HELP)
        self.tick()
        events = [e for e in self.s.read_events() if e["type"] == "space_tidy" and e["space"] == "porch"]
        self.assertEqual([e["tidy"] for e in events], [False])
        self.assertEqual(self.app.state()["tidy_spaces"]["porch"]["state"], "untidy")

    def test_jam_supersedes_room_only_readiness_without_chore_credit(self):
        self.s.append({"type":"vacuum_ready", "spaces":["kitchen"], "ts":time.time()-60})
        self.assertEqual(self.app.state()["tidy_spaces"]["kitchen"]["state"], "tidy")
        self.app.set(ERR, "main_brush_jammed", ago=60)
        self.tick()
        self.assertEqual(self.app.state()["tidy_spaces"]["kitchen"]["state"], "untidy")
        self.assertFalse(self.app.state()["board"]["kitchen"]["clean_until"])
        self.s.append({"type":"vacuum_ready", "spaces":["kitchen"], "ts":time.time()+1})
        self.assertEqual(self.app.state()["tidy_spaces"]["kitchen"]["state"], "tidy")

    def test_late_observation_of_a_jam_preserves_a_newer_tidy_confirmation(self):
        self.app.post("/api/space_tidy", {"space":"porch", "tidy":True, "by":"jordan"})
        self.app.set(ROOM, "Porch")
        self.app.set(ERR, "main_brush_jammed", ago=600)
        self.tick()
        self.assertEqual(self.app.state()["tidy_spaces"]["porch"]["state"], "tidy")

    def test_stranded_with_a_flat_battery_is_a_carry_home_rescue_without_tidying(self):
        self.app.pass_report("zoe", "kitchen", points=4)
        self.app.set(ERR, "low_battery", ago=60)
        self.tick()
        st = self.app.state()
        self.assertTrue(st["board"]["kitchen"]["clean_until"])                  # not the room's fault
        self.assertEqual(st["board"]["help_rescue_down"]["price"], 3)
        self.assertIn("Carry it", st["board"]["help_rescue_down"]["note"])
        self.assertNotIn("Tidy", st["board"]["help_rescue_down"]["note"])
        ev = self.physically_finish("ava", "help_rescue_down")
        self.assertNotIn("partial_of", ev)

    def test_a_flat_battery_that_stops_answering_still_opens_after_bedtime(self):
        self.app.post("/api/bedtime", {"by": "jordan", "on": True})
        self.app.set(ERR, "low_battery", ago=60)
        self.app.set("vacuum.down", "error", ago=60)
        self.tick()
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")
        self.assertEqual(self.h.D["down"]["rescue"]["error"], "low_battery")

        self.app.set(ERR, "unavailable")
        self.app.set("vacuum.down", "unavailable")
        self.app.post("/api/bedtime", {"by": "jordan", "on": False})
        self.tick()
        st = self.app.state()
        self.assertIsNone(self.job("help_rescue_down").get("closed"))
        self.assertIn("battery ran out", st["board"]["help_rescue_down"]["note"])
        self.assertNotIn("Kitchen", st["board"]["help_rescue_down"]["note"])

    def test_a_claimed_rescue_auto_passes_when_that_robot_reaches_its_dock(self):
        self.app.set(ERR, "low_battery", ago=60)
        self.app.set("vacuum.down", "error", ago=60)
        self.tick()
        before = self.app.state()["balance"]["max"]
        self.assertEqual(self.app.post("/api/start", {"kid": "max", "chore": "help_rescue_down"})[0], 200)
        code, report = self.app.post("/api/report", {"kid": "max", "chore": "help_rescue_down", "feeling": "ok"})
        self.assertEqual(code, 409)
        self.assertIn("not back on its dock", report["error"])
        self.assertEqual(self.app.state()["active"]["max"]["chore"], "help_rescue_down")
        self.assertFalse(any(h.get("chore") == "help_rescue_down" for h in self.app.state()["history"]))
        time.sleep(0.02)
        self.app.set(ERR, "none")
        self.app.set("vacuum.down", "docked")
        self.tick()
        st = self.app.state()
        done = next(h for h in st["history"] if h.get("chore") == "help_rescue_down")
        self.assertEqual((done["status"], done["awarded"], done["inspected_by"]), ("inspected", 3, "vacuum"))
        self.assertEqual(st["balance"]["max"], before + 3)

    def test_done_after_docking_is_immediately_auto_inspected_even_without_start(self):
        self.app.set(ERR, "robot_trapped", ago=60)
        self.app.set("vacuum.down", "error", ago=60)
        self.tick()
        before = self.app.state()["balance"]["max"]
        time.sleep(0.02)
        self.app.set(ERR, "none")
        self.app.set("vacuum.down", "docked")
        code, result = self.app.post("/api/report", {"kid": "max", "chore": "help_rescue_down", "feeling": "ok"})
        self.assertEqual(code, 200, result)
        report = result["event"]
        done = next(h for h in self.app.state()["history"] if h.get("id") == report["id"])
        self.assertEqual((done["status"], done["awarded"], done["inspected_by"]), ("inspected", 3, "vacuum"))
        self.assertEqual(self.app.state()["balance"]["max"], before + 3)

    def test_docking_without_a_claimant_awards_nobody(self):
        self.app.set(ERR, "robot_trapped", ago=60)
        self.app.set("vacuum.down", "error", ago=60)
        self.tick()
        before = dict(self.app.state()["balance"])
        time.sleep(0.02)
        self.app.set(ERR, "none")
        self.app.set("vacuum.down", "docked")
        self.tick()
        self.assertEqual(self.app.state()["balance"], before)

    def test_claimed_water_job_auto_passes_when_tanks_are_healthy(self):
        self.app.set(WATER, "on", ago=60)
        self.tick()
        self.assertEqual(self.app.post("/api/start", {"kid": "ava", "chore": "help_water_down"})[0], 200)
        before = self.app.state()["balance"]["ava"]
        time.sleep(0.02)
        self.app.set(WATER, "off")
        self.tick()
        st = self.app.state()
        done = next(h for h in st["history"] if h.get("chore") == "help_water_down")
        self.assertEqual((done["status"], done["awarded"]), ("inspected", 2))
        self.assertEqual(st["balance"]["ava"], before + 2)

    def test_water_tanks_open_a_water_job(self):
        self.app.set(DOCK, "water_empty", ago=60)
        self.app.set(WATER, "on", ago=60)
        self.tick()
        b = self.app.state()["board"]["help_water_down"]
        self.assertEqual(b["price"], 2)
        self.assertIn("empty its dirty water tank and fill its clean water tank", b["note"])
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")
        ev = self.physically_finish("ava", "help_water_down")
        self.assertNotIn("partial_of", ev)

    def test_a_wedged_bumper_says_how_to_free_it(self):
        # "jiggle the laser turret on top of the robot and press the center button to go again"
        self.app.pass_report("zoe", "kitchen", points=4)
        self.app.set(ERR, "vertical_bumper_pressed", ago=60)
        self.tick()
        st = self.app.state()
        note = st["board"]["help_rescue_down"]["note"]
        self.assertIn("jiggle the laser tower", note)
        self.assertIn("center button", note)
        self.assertNotIn("Home button", note)
        self.assertNotIn("tidy", note.lower())
        self.assertTrue(st["board"]["kitchen"]["clean_until"])
        ev = self.physically_finish("ava", "help_rescue_down")
        self.assertNotIn("partial_of", ev)

    def test_a_held_room_is_not_blamed(self):
        # 11-18: the map room blanked 8 s before the robot got stuck; the locator held "Living Room", but it was in the
        # entry hall. A held room is a guess: the rescue says "stuck" without a room and marks nothing untidy.
        self.app.pass_report("zoe", "kitchen", points=4)
        self.app.set("sensor.down_robot_room_live", "Kitchen", held_since=1)
        self.app.set(ROOM, "unknown")
        self.app.set(ERR, "wheels_jammed", ago=60)
        self.tick()
        st = self.app.state()
        self.assertTrue(st["board"]["kitchen"]["clean_until"])
        self.assertIn("It is stuck:", st["board"]["help_rescue_down"]["note"])

    def test_dusty_sensors_open_a_trusted_job_that_resets_the_reminder(self):
        # "Trust the kids on this chore, no inspection needed. They get 2 points ... shown that image ... confirm"
        self.app.set("sensor.down_robot_sensor_time_left", "-234")
        self.tick()
        job = self.job("help_sensors_down")
        self.assertIsNone(job.get("closed"))
        self.assertTrue(job["quick"] and job["trust"] and job["confirm"])
        self.assertEqual(self.app.state()["board"]["help_sensors_down"]["price"], 2)
        before = self.app.state()["balance"]["max"]
        ev = self.app.post("/api/report", {"kid": "max", "chore": "help_sensors_down", "feeling": "ok"})[1]["event"]
        st = self.app.state()
        self.assertEqual(st["balance"]["max"], before + 2)                       # paid at once: no inspection
        self.assertEqual(next(h for h in st["history"] if h.get("id") == ev["id"])["status"], "inspected")
        self.tick()
        self.assertIn(("button.press", {"entity_id": "button.down_robot_reset_sensor"}), self.app.calls)
        self.app.set("sensor.down_robot_sensor_time_left", "108000")             # the reminder is back up
        self.tick()
        self.assertEqual(self.job("help_sensors_down").get("closed"), "on_demand")

    def test_generated_sensor_metadata_overlays_a_stale_persisted_job(self):
        path = self.app.dir / "chores.json"
        cfg = json.loads(path.read_text())
        cfg["chores"].append({"id": "help_sensors_down", "name": "Old copy", "quick": False,
                              "local_extension": "kept"})
        path.write_text(json.dumps(cfg))
        jobs = [x for x in self.s.cfg()["chores"] if x["id"] == "help_sensors_down"]
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0]["quick"])
        self.assertEqual(jobs[0]["name"], "Clean Robo's sensors")
        self.assertEqual(jobs[0]["local_extension"], "kept")

    def test_a_floorplan_reset_closes_an_active_sensor_job_without_stars(self):
        self.app.set("sensor.down_robot_sensor_time_left", "-234")
        self.tick()
        before = self.app.state()["balance"]["max"]
        self.assertEqual(self.app.post("/api/start", {"kid": "max", "chore": "help_sensors_down"})[0], 200)
        self.assertEqual(self.app.state()["active"]["max"]["chore"], "help_sensors_down")

        self.app.set("sensor.down_robot_sensor_time_left", "108000")
        self.tick()
        st = self.app.state()
        self.assertEqual(self.job("help_sensors_down").get("closed"), "on_demand")
        self.assertNotIn("max", st["active"])
        self.assertEqual(st["balance"]["max"], before)
        self.assertFalse(any(e[0] == "button.press" for e in self.app.calls))

    def test_maintenance_never_opens_a_job(self):
        # worn parts, filters, the dust bag and other dock upkeep are grown-up work
        for err, dock in (("filter_blocked", "ok"), ("no_dustbin", "ok"), ("side_brush_error", "ok"),
                          ("none", "no_dustbin_or_filter"), ("none", "maintenance_brush_jammed"), ("none", "duct_blockage")):
            self.app.set(ERR, err, ago=600)
            self.app.set(DOCK, dock, ago=600)
            self.tick()
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")
        self.assertEqual(self.job("help_water_down").get("closed"), "on_demand")

    def test_a_blip_is_ignored(self):
        self.app.set(ERR, "robot_trapped", ago=5)
        self.tick()
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")

    def test_no_job_at_bedtime_but_the_room_is_untidy_at_once(self):
        self.app.pass_report("zoe", "kitchen", points=4)
        self.app.post("/api/bedtime", {"by": "jordan", "on": True})
        self.app.set(ERR, "main_brush_jammed")
        self.tick(time.time() + 60)
        st = self.app.state()
        self.assertFalse(st["board"]["kitchen"]["clean_until"])
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")
        self.app.post("/api/bedtime", {"by": "jordan", "on": False})
        self.tick(time.time() + 61)
        self.assertIsNone(self.job("help_rescue_down").get("closed"))

    def test_fixed_by_a_grownup_and_nobody_took_it_closes_again(self):
        self.app.set(ERR, "main_brush_jammed", ago=60)
        self.tick()
        self.app.set(ERR, "none")
        now = time.time()
        self.tick(now)
        self.assertIsNone(self.job("help_rescue_down").get("closed"))           # a kid may have just done it: grace
        self.tick(now + self.vh.CLOSE_AFTER_S + 1)
        st = self.app.state()
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")
        self.assertNotIn("help_rescue_down", [a["chore"] for a in st["announce_all"]])
        self.assertEqual(st["tidy_spaces"]["kitchen"]["state"], "untidy")       # the room still needs tidying

    def test_a_job_a_kid_started_is_never_closed_under_them(self):
        self.app.set(ERR, "main_brush_jammed", ago=60)
        self.tick()
        self.assertEqual(self.app.post("/api/start", {"kid": "max", "chore": "help_rescue_down"})[0], 200)
        self.app.set(ERR, "none")
        now = time.time()
        self.tick(now)
        self.tick(now + self.vh.CLOSE_AFTER_S + 1)
        self.assertIsNone(self.job("help_rescue_down").get("closed"))

    def test_a_grownup_closing_it_is_not_undone_while_the_same_jam_lasts(self):
        self.app.set(ERR, "main_brush_jammed", ago=60)
        self.tick()
        self.assertEqual(self.app.post("/api/close_od", {"chore": "help_rescue_down", "by": "jordan"})[0], 200)
        self.tick()
        self.assertEqual(self.job("help_rescue_down").get("closed"), "on_demand")


if __name__ == "__main__":
    unittest.main()
