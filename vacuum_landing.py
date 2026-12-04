"""Distinguish a held landing from a witnessed arrival on the robot's floor."""
import math
from datetime import datetime

from entry_edges import entry_edges


def changed(row):
    try:
        return datetime.fromisoformat(row["last_changed"]).timestamp()
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0


def fresh(row, now):
    at, end = row.get("observed_at"), row.get("valid_until")
    return all(type(x) in (float, int) and math.isfinite(x) for x in (at, end)) and at <= now < end <= at + 120


def destination(pilot, hold, config, now):
    """Return 'downstairs' on a separate arrival or 'upstairs' on positive evidence of a return."""
    # Shared approach PIRs see part of both floors. An exterior contact has its own authority.
    edges = entry_edges.recent(now)
    for door in config["doors"]:
        if pilot.get(door).get("state") == "on" or edges.get(door, 0) >= hold.get("edge",hold["since"]):
            return "downstairs"
    locator = pilot.get(config["locator"])
    pos = locator.get("attributes") or {}
    if (pos.get("source") in ("map", "position", "fused") and type(pos.get("observed_at")) in (int,float)
            and type(pos.get("expires_at")) in (int,float) and pos["observed_at"] <= now < pos["expires_at"]
            and locator.get("state") in config["segments"]):
        for sensor, segment in config["lower_entries"].items():
            row = pilot.get(sensor)
            if (segment != locator["state"] and segment not in pilot.robot_rooms(now) and row.get("state") == "on"
                    and hold.get("edge",hold["since"]) <= changed(row) <= now):
                return "downstairs"
    tracker = pilot.get(config["occupancy"])
    rooms = tracker.get("attributes") or {}
    if tracker.get("state") != "ok" or rooms.get("schema_version") != 1 or not fresh(rooms, now):
        return None
    floors = rooms.get("floors") or {}
    lower = floors.get(config["floor"]) or {}
    for key in lower.get("rooms") or ():
        row = (rooms.get("rooms") or {}).get(key) or {}
        # A newly located human counts. Unnamed radar or the robot's own PIR alone does not.
        people = row.get("people") or []
        if (lower.get("state") == "occupied" and row.get("state") in ("occupied", "still") and row.get("overrides_local") is True
                and people and all(isinstance(name,str) and not name.casefold().startswith("unknown") for name in people)
                and type(row.get("valid_until")) in (float,int) and now < row["valid_until"] <= rooms["valid_until"]):
            return "downstairs"
    if any(pilot.get(key).get("state") != "off" for key in config["approach_sensors"]):
        return None
    if any((rooms.get("rooms", {}).get(key) or {}).get("state") not in ("clear", "vacant")
           for key in config["approach_rooms"]):
        return None
    if lower.get("state") != "vacant" or not rooms.get("roster_complete") or rooms.get("unexplained") != 0:
        return None
    tracks = pilot.get(config["tracks"])
    places = tracks.get("attributes") or {}
    expected = rooms.get("expected")
    people = places.get("people")
    if (type(expected) is not int or expected < 1 or tracks.get("state") != str(expected)
            or places.get("schema_version") != 1 or not fresh(places, now) or not isinstance(people, list) or len(people) != expected
            or rooms.get("people_min") != expected or rooms.get("people_max") != expected):
        return None
    upper = floors.get(config["other_floor"]) or {}
    if upper.get("state") != "occupied":
        return None
    destinations = {}
    for person in people:
        if not isinstance(person,dict):
            return None
        options = person.get("rooms") or []
        if (not person.get("located") or not person.get("confirmed") or len(options) != 1
                or not isinstance(options[0],dict) or person.get("elsewhere_probability") != 0):
            return None
        key = options[0].get("room")
        if (key in config["transit"] or key not in (upper.get("rooms") or [])
                or person.get("possible_rooms") not in (None, [key])):
            return None
        room = (rooms.get("rooms") or {}).get(key) or {}
        if (room.get("state") not in ("occupied", "still") or not room.get("people")
                or room.get("overrides_local") is not True or not now < (room.get("valid_until") or 0) <= rooms["valid_until"]):
            return None
        ident = person.get("person_key") or person.get("track")
        if ident is None or str(ident) in destinations:
            return None
        # A later heartbeat at an old desk does not establish a return from the hallway.
        entered = options[0].get("since")
        if hold.get("downstairs_at"):
            names = {str(name).casefold() for name in room["people"]}
            if not names.intersection(str(person.get(k)).casefold() for k in ("person_key", "display_label") if person.get(k)):
                return None
            # Approach PIRs see both floors, so the upstairs entry must also follow the stairs crossing.
            destinations[str(ident)] = (type(entered) in (int, float) and hold["downstairs_at"] < entered <= now
                                        and entered >= (hold.get("stairs_after") or now + 1))
        else:
            destinations[str(ident)] = type(entered) in (int, float) and hold["last_hall"] <= entered <= now
    walkers = hold.get("walkers") or list(destinations)
    if hold.get("downstairs_at"):
        return "upstairs" if hold.get("walkers") and all(destinations.get(w) for w in walkers) else None
    return "upstairs" if all(destinations.get(walker) for walker in walkers) or all(destinations.values()) else None


def update(pilot, config, now, approach, previous):
    """Use the last durable pause record to recover an in-flight job after a deployment or restart."""
    paused = pilot.D.get("paused_at")
    if not config or not paused:
        return None
    hold = previous if previous and previous.get("since") == paused else None
    if not hold:
        pauses = pilot.D.get("pauses") or []
        if not pauses or pauses[-1].get("ts") != paused:
            return None
        why = pauses[-1].get("who")
        direct = {"stairs/approach motion (%s)" % key for key in config["hall_sensors"]}
        shared = {"stairs/approach motion (%s)" % key for key in config["approach_sensors"]}
        hall_nearby = any(abs(changed(pilot.get(key))-paused) <= 12 for key in config["hall_sensors"])
        if why not in direct and not (why in shared and hall_nearby):
            return None
        onset = (approach or {}).get("observed_at")
        edge = onset if type(onset) in (int,float) and paused-30 <= onset <= paused else paused
        hold = {"since": paused, "edge": edge, "last_hall": edge, "walkers": []}
    if hold.get("downstairs_at"):
        return hold
    for key in config["hall_sensors"]:
        state = pilot.get(key)
        if state.get("state") == "on":
            stamp = changed(state) or now
            hold["last_hall"] = max(hold["last_hall"], min(stamp, now))
    tracks = (pilot.get(config["tracks"]).get("attributes") or {})
    if fresh(tracks, now):
        for person in tracks.get("people") or ():
            options = person.get("rooms") or [] if isinstance(person,dict) else []
            if (len(options) == 1 and isinstance(options[0],dict) and person.get("located") and person.get("confirmed")
                    and options[0].get("room") in config["transit"]):
                ident = person.get("person_key") or person.get("track")
                if ident is not None and str(ident) not in hold["walkers"]:
                    hold["walkers"].append(str(ident))
    place = destination(pilot, hold, config, now)
    if place == "downstairs" or (approach and not approach.get("clearing") and approach.get("reason_code") == "entry_door"):
        hold["downstairs_at"] = now
    hold["upstairs"] = place == "upstairs" and not hold.get("downstairs_at")
    return hold

def witnessed_descent(pilot, config, now):
    """Pair a recent hall edge with a named, newly entered lower room even while docked."""
    state = pilot.D
    hall = (pilot.get(key) for key in config["hall_sensors"])
    edge = max((changed(row) for row in hall if row.get("state") == "on"), default=0)
    if now-120 <= edge <= now and edge > state.get("last_descent_hall", 0):
        state.update(last_descent_hall=edge, descent_candidate=edge)
    edge = state.get("descent_candidate")
    if not edge:
        return None
    if not edge <= now <= edge+120:
        state.pop("descent_candidate", None)
        return None
    track = pilot.get(config["tracks"])
    occupancy = pilot.get(config["occupancy"])
    attrs = occupancy.get("attributes") or {}
    places = track.get("attributes") or {}
    floor = (attrs.get("floors") or {}).get(config["floor"]) or {}
    if (occupancy.get("state") != "ok" or not fresh(attrs, now) or not fresh(places, now)
            or floor.get("state") != "occupied" or not attrs.get("roster_complete")):
        return None
    walkers = []
    for person in places.get("people") or ():
        rooms = person.get("rooms") or []
        if not person.get("confirmed") or not person.get("located") or len(rooms) != 1:
            continue
        room, since = rooms[0].get("room"), rooms[0].get("since")
        row = (attrs.get("rooms") or {}).get(room) or {}
        name = person.get("person_key")
        if (name and room in (floor.get("rooms") or []) and room not in config["transit"]
                and person.get("possible_rooms") in (None, [room]) and person.get("elsewhere_probability") == 0
                and type(since) in (int, float) and edge <= since <= now and row.get("overrides_local") is True
                and row.get("state") in ("occupied", "still") and now < (row.get("valid_until") or 0) <= attrs["valid_until"]
                and str(person.get("display_label") or name).casefold() in
                    {str(label).casefold() for label in row.get("people") or []}):
            walkers.append(name)
    if walkers:
        state.pop("descent_candidate", None)
        return dict(since=edge, edge=edge, last_hall=edge, walkers=walkers, downstairs_at=now)
    return None


def retained_descent(pilot, config, now):
    """Carry a confirmed descent past docking and restarts, independent of the current mission."""
    if not config.get("retain_descent"):
        return None
    state = pilot.D
    landing = state.get("landing_hold") or {}
    if landing.get("since") != state.get("paused_at") or state.get("phase") == "idle":
        landing = {}
    witness = witnessed_descent(pilot, config, now)
    if witness and witness["downstairs_at"] > (landing.get("downstairs_at") or 0):
        landing = witness
    since = landing.get("downstairs_at")
    hold = state.get("confirmed_descent")
    if (since and since > state.get("descent_cleared_at", 0) and (not hold or since > hold["downstairs_at"])):
        walkers = sorted(set((hold or {}).get("walkers", [])) | set(landing.get("walkers", [])))
        hold = state["confirmed_descent"] = dict(landing, walkers=walkers,
            unidentified=bool((hold or {}).get("unidentified") or not landing.get("walkers")))
    if not hold or getattr(pilot, "operator_hold", None):
        return hold
    since = hold["downstairs_at"]
    # A tracker can republish a stale upstairs track as confirmed (ha 19552: 12-04 12:28, Ben shown in the Office
    # while downstairs). A return upstairs must cross the stairs, so a sensor there must turn on after the descent.
    # configure() gives approach_sensors as a set and hall_sensors as a list.
    for key in sorted(set(config["hall_sensors"]) | set(config["approach_sensors"])):
        row = pilot.get(key)
        if row.get("state") == "on" and since < changed(row) <= now:
            hold["stairs_after"] = max(hold.get("stairs_after") or 0, changed(row))
    if config.get("clear_descent_at") == since:
        reason = "explicit clearance"
    elif (not hold.get("unidentified") and hold.get("stairs_after")
          and destination(pilot, hold, config, now) == "upstairs"):
        reason = "witnessed upstairs return"
    elif not hold.get("unidentified") and verified_exit(pilot, config, hold, now):
        reason = "verified outward crossing and empty house"
    else:
        return hold
    del state["confirmed_descent"]
    state.update(descent_cleared_at=since, occ_quiet_since=None, occ_quiet_floor=now)
    pilot.log("descent_cleared", why=reason, descent_at=since)
    return None


def verified_exit(pilot, config, hold, now):
    """A dated, named outward crossing corroborated by current whole-house vacancy."""
    if len(hold["walkers"]) != 1 or not config.get("departure_review") or not config.get("house_vacancy"):
        return False
    review = pilot.get(config["departure_review"])
    receipt = (review.get("attributes") or {}).get("last_reconciled_departure") or {}
    crossed, accepted = receipt.get("event_at"), receipt.get("accepted_at")
    if (review.get("state") in (None, "unknown", "unavailable") or receipt.get("outcome") != "verified"
            or receipt.get("basis") != "named_outward" or not receipt.get("event_id")
            or receipt.get("person") != hold["walkers"][0] or not all(type(x) in (float, int) for x in (crossed, accepted))
            or not hold["downstairs_at"] < crossed <= accepted <= now <= accepted + 1800):
        return False
    whole = pilot.get(config["house_vacancy"])
    house = whole.get("attributes") or {}
    expiry, observed = house.get("expires_at"), house.get("observed_at")
    row = pilot.get(config["occupancy"])
    attrs = row.get("attributes") or {}
    tracks = pilot.get(config["tracks"])
    persons = tracks.get("attributes") or {}
    return (whole.get("state") == "vacant" and type(expiry) in (int, float) and now < expiry <= now+30
            and type(observed) in (int, float) and crossed <= observed <= now
            and row.get("state") == "ok" and fresh(attrs, now) and attrs["observed_at"] >= crossed
            and attrs.get("roster_complete") is True
            and all(attrs.get(k) == 0 for k in ("expected", "people_min", "people_max", "unexplained"))
            and tracks.get("state") == "0" and fresh(persons, now) and persons["observed_at"] >= crossed
            and persons.get("people") == [])
