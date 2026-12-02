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
        destinations[str(ident)] = type(entered) in (int, float) and hold["last_hall"] <= entered <= now
    walkers = hold.get("walkers") or list(destinations)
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
