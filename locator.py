"""Robot locator: which room is each robot vacuum in, even when it isn't cleaning.

Home Assistant's Roborock "current room" sensor only updates while the robot cleans (the map is refreshed then).
Paused, lost or heading home, it freezes - so lights meant to follow the robot light the wrong room.
roborock.get_vacuum_current_position gives the live x/y any time, but HA exposes no room outlines. So we learn them:
while a robot cleans, pair its position with the room the map reports; later, the room of a position is the vote of
the learned points around it.

house.json:
  "robot_locator": {"robots": {"vacuum.downstairs_robot": {"room_sensor": "sensor.downstairs_robot_current_room",
                                                              "publish": "sensor.downstairs_robot_room_live"}}}
Publishes, per robot, a sensor whose state is the room name (same names as the room sensor), or "unknown", with
attributes:
  source       map (cleaning: the integration's own room) | position (learned outline) | dock | unknown
               (a camera sighting from room_eye teaches the outline and gives a fresh position fix)
  why          when unknown: no position yet, position too old, unlearned, tied, robot <state>
  observed_at  when the room was last actually seen (epoch seconds); expires_at = observed_at + 60 s. While cleaning, a
               map room that blanks for a moment keeps the last room for up to 5 minutes (why: last room held,
               held_since: when it was really seen), so a map doesn't jump the robot home and back
  robot, robot_changed   the vacuum's state and when it entered it (a fix from before that is never used)
  x, y, votes, learned_cells, learned_points, published_at
Off-cleaning the map room is never used (it is frozen there); a failed or missing position, an unlearned spot or a
tie between rooms reads unknown. Fixes are kept in memory only, so a restart never brings back an old one. The
sensor is re-sent at least every 30 s, so a consumer can expire it on its own clock if this stops.
Optional per robot: "dock_room", the room reported while docked or charging (otherwise unknown). "motion"
({motion sensor: robot room name}) and "motion_when" (the autopilot's status sensor): during an autopilot run a
motion sensor turning on is the robot passing, and teaches its outline that room (confirmed a minute later).
"radars" can add drawing geometry and distance entities; "audio" can add numeric sound-level changes; "energy"
({entity: room}) adds levels that rise in a room while a moving robot is in it (a presence radar's energy number): the
one outside source that may contradict the robot's own position, and what a jammed robot is last placed by.
"levels" ({entity: label}, or {entity: {"label": ..., "mute": [entities], "mute_s": 30}}) is the same kind of number with no room assigned by hand: its habit, how often it reads
raised with the robot's position in each two-metre block of its map, is learned from runs on an empty floor, and when
it has read raised for minutes far more than it ever has with the robot thereabouts, the POSITION is doubted (`contradicted_by`,
`contradiction`, `position_suspect`), nothing is drawn or taught from it, and the places the habit does fit become
the evidence. These and
camera/PIR events are attributed to the robot only when the robot estimate is in that room and retained occupancy
says the room is clear. The published `explains` map lets other automations suppress a false person hypothesis;
`plan_x`, `plan_y`, `plan_source`, and `plan_at` place the robot on the drawing. Sensor/map pairs are written to the
private data directory and radar pairs train a bounded affine robot-map-to-drawing transform.
Better, per robot: "plan_rooms" ({robot room: [x0, y0, x1, y1], or [[x, y], ...], or a list of such outlines, on the
drawing}) fits the robot's map to the drawing from whole rooms: the floor learned in each room against that room's
outline, both ways round (plan_source room_outlines; it can only turn, scale, shift and mirror). "plan_floor"
([x0, y0, x1, y1] or an outline) bounds the floor, and "dock" ([x, y] on the drawing) places a docked robot and checks
the fit: plan_model.dock_error is how far the fit puts the dock from where it is drawn. A drawing position is published
only when enough of the learned floor falls in its own room ("plan_fit_min", 0.7) and it is on the floor; otherwise
plan_x/plan_y are empty and plan_why says why. `plan_room` is the room the DRAWING puts that position in
(`plan_inside` false when it is only beside that room's outline, in a doorway or a wall's width); the robot's
own rooms are its own division of the floor, so plan_room and the state can differ, and where they do the drawing's
room is the one a person would name.
The room read from the robot's own position is an interpretation, not a fact: `independent_confirmations` counts the
votes from anything other than the robot (a person, a camera, another sensor) for that room on and around that spot,
confidence is capped at 0.6 where there are none and at 0.3 where the spot is `disputed` (a person's correction next
door contradicted it). A correction relearns its own cell outright; all are kept in robot-location-corrections.jsonl.
`still_s` is how long the robot's own position has not moved while it is out, and `stalled` is true once it has
"cleaned" without moving for three minutes (stuck, or its position has frozen). A robot that is not moving explains no
motion sensor, camera motion, moving radar target or sound: those are a person.
"activity" ({"status": entity, "mop_mode": entity, ...}) names what else describes what the robot is doing; with its
state and suction level it is published as `activity` and written on every training pair, so anything that hears or
senses the robot can be judged against how loud and how wet it was at that moment.
"""
import hashlib
import json
import socket
import threading
import math
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime

CELL = 250          # map units per grid cell (Roborock maps use millimetres)
SEARCH = 3          # look this many cells around an unlearned position
LEARN_S = 30
LOCATE_S = 15
POS_TTL = 60        # a room is trusted this long after it was seen
MOTION_CONFIRM_S = 60   # a motion sighting counts only if the run is still going (not paused for a person) this long after
HOLD_S = 300        # while cleaning, a blank map room keeps the last room seen this long (the integration blanks often)
HEARTBEAT_S = 30    # re-send an unchanged sensor this often
AWAY_STATES = ("returning", "paused", "idle", "error")
DOCK_STATES = ("docked", "charging")
MOVING_STATES = ("cleaning", "returning")
STILL_MAP = 150     # map units (mm): the robot's own position within this of where it was has not moved
UNCONFIRMED_CONF = 0.6   # the most the robot's own word is worth where nothing independent has confirmed the room
DISPUTED_CONF = 0.3      # ... and where a person has contradicted that interpretation next door
ROOM_SETTLE_S = 20  # the robot's own room report teaches the outline only after reading the same this long
FIT_CAP = 80        # drawing units past which a learned cell is simply "out" of its room for the outline fit
FIT_BIN = 40        # ... and the spacing of the points an outline must be covered at
FIT_REFIT_S = 6 * 3600   # the outline fit is redone this often, or sooner once the learned floor has grown
FIT_MIN_WITHIN = 0.7     # share of learned cells that must fall in or beside their own room for the fit to be used
DOCK_REREAD_S = 86400
STALLED_S = 180     # "cleaning" with a position that has not moved this long: stuck, or its position has frozen
STAMPS = ("observed_at", "expires_at", "published_at", "held_since", "evidence", "still_s")
# --- fusion: every live source is evidence; each source's trust is learned from moments the answer is known
WINDOW_S = 60       # evidence older than this is ignored (the same minute a position fix is trusted)
HALF_S = 30         # evidence counts half as much every 30 s
TRUTH_SLACK_S = 30  # evidence this close to a known-answer moment is graded against it
PRIOR = {"map": (8, 10), "position": (6, 10), "motion": (6, 10), "camera": (7, 10),
         "radar": (7, 10), "audio": (3, 10), "energy": (5, 10)}   # (hits, tries) before any data
OWN = ("map", "position")   # the robot's own word, as against everything that watches it from outside
LIVE_S = 30                 # a position that moved this recently is a live reading
SUSPECT_WEIGHT = 0.25       # what its own word is still worth once its position stood still while it "cleaned"
ENERGY_LEARN = 20           # quiet readings before a level's resting value is trusted
LEVEL_SAMPLE_S = 10         # a watched level is sampled this often during a run
LEVEL_WINDOW_S = 180        # ... and judged over this long
LEVEL_MIN_N = 10            # samples in one claimed place before a level may contradict it
LEVEL_MIN_SEEN = 20         # past samples with the robot in a place before the level's habit there is known
LEVEL_ODDS = 1e-4           # how unlikely the window must be, by the level's own habit, to contradict the position
LEVEL_NEVER = 0.05          # a block where a level has read raised no more often than this is one it does not see
LEVEL_MIN_RUNS = 2          # ... and only once that rests on this many separate runs
VIEW_MIN_UP = 3             # ... and only where it, or the detector it stands for, has responded this often
VIEW_POS_S = 15             # a rise is explained by where the robot was within this many seconds of it
LEVEL_BLOCK = 2000          # mm: the side of the blocks of the robot's map a level's habit is kept by
LEVEL_HOLD_S = 1800         # a contradiction stands this long without being confirmed again
RUNS_KEPT = 30              # outings kept on the scoreboard, per robot
LEVEL_RUN_CAP = 40          # one run teaches a level's habit in one place at most this many samples
LEARN_CONF = 0.7    # a fused estimate this sure teaches the room outlines
PLAN_TTL = 15       # a direct plan-coordinate fix is intentionally short lived
TRAIN_XY_TTL = 20   # pair sensor evidence only with a near-simultaneous robot-map position
PLAN_SAMPLES = 500  # bounded durable calibration history per robot
PLAN_MAX_RMS = 60   # drawing units: a fit looser than this is not a position and is never published
PLAN_MARGIN = 30    # drawing units a position may sit outside its room's outline (walls, doorways) and still count
ANCHOR_CELLS = 8    # a room anchors the robot-map -> drawing fit once this many of its cells are learned
ANCHOR_REFIT_S = 60
FIT_FAR = 160       # drawing units: a learned cell this far outside its own room's outline is left out of the fit


def epoch(s):
    try:
        return datetime.fromisoformat(s["last_changed"]).timestamp()
    except Exception:  # noqa: BLE001
        return 0


def solve3(matrix, vector):
    """Solve a 3x3 system with pivoting, or return None when the calibration geometry is singular."""
    a = [list(map(float, row)) + [float(vector[i])] for i, row in enumerate(matrix)]
    for col in range(3):
        pivot = max(range(col, 3), key=lambda row: abs(a[row][col]))
        if abs(a[pivot][col]) < 1e-9:
            return None
        a[col], a[pivot] = a[pivot], a[col]
        scale = a[col][col]
        a[col] = [value / scale for value in a[col]]
        for row in range(3):
            if row == col:
                continue
            scale = a[row][col]
            a[row] = [a[row][i] - scale * a[col][i] for i in range(4)]
    return [a[i][3] for i in range(3)]


def affine(samples):
    """Least-squares robot-map -> drawing transform from direct position pairs."""
    if len(samples) < 3:
        return None
    normal = [[0.0] * 3 for _ in range(3)]
    bx, by = [0.0] * 3, [0.0] * 3
    for row in samples:
        v = [float(row["map_x"]), float(row["map_y"]), 1.0]
        for i in range(3):
            bx[i] += v[i] * float(row["plan_x"])
            by[i] += v[i] * float(row["plan_y"])
            for j in range(3):
                normal[i][j] += v[i] * v[j]
    ax, ay = solve3(normal, bx), solve3(normal, by)
    if not ax or not ay:
        return None
    error = 0.0
    for row in samples:
        v = [float(row["map_x"]), float(row["map_y"]), 1.0]
        px, py = sum(ax[i] * v[i] for i in range(3)), sum(ay[i] * v[i] for i in range(3))
        error += (px - float(row["plan_x"])) ** 2 + (py - float(row["plan_y"])) ** 2
    return {"x": ax, "y": ay, "samples": len(samples), "rms": round(math.sqrt(error / len(samples)), 1)}


def calibrated(samples):
    """A numerically solvable fit is not a floorplan calibration until independent sensors span two dimensions."""
    if len(samples) < 6 or len({row.get("sensor") for row in samples}) < 2:
        return False
    points = [(float(row["plan_x"]), float(row["plan_y"])) for row in samples]
    if max(x for x, _ in points) - min(x for x, _ in points) < 25 \
            or max(y for _, y in points) - min(y for _, y in points) < 25:
        return False
    # Reject observations that all lie along one beam/line (normalized covariance determinant, O(n)).
    mx, my = sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points)
    xx = sum((x - mx) ** 2 for x, _ in points)
    yy = sum((y - my) ** 2 for _, y in points)
    xy = sum((x - mx) * (y - my) for x, y in points)
    return xx > 0 and yy > 0 and (xx * yy - xy * xy) / (xx * yy) >= 0.05


def similarity(pairs):
    """Least-squares robot-map -> drawing fit that can only turn, scale evenly, shift and mirror: a robot's map and
    a drawing of the same floor differ by nothing else, so a few fixed points pin it and it cannot shear or stretch
    its way off the house the way a free fit can. pairs = [(map_x, map_y, plan_x, plan_y)]. Same shape as affine()."""
    n = len(pairs)
    if n < 3:
        return None
    mx, my = sum(p[0] for p in pairs) / n, sum(p[1] for p in pairs) / n
    px, py = sum(p[2] for p in pairs) / n, sum(p[3] for p in pairs) / n
    best = None
    for mirror in (1.0, -1.0):
        a = b = den = 0.0
        for x, y, u, v in pairs:
            x, y, u, v = x - mx, (y - my) * mirror, u - px, v - py
            a, b, den = a + x * u + y * v, b + x * v - y * u, den + x * x + y * y
        if den <= 0:
            return None
        a, b = a / den, b / den
        error = 0.0
        for x, y, u, v in pairs:
            x, y = x - mx, (y - my) * mirror
            error += (a * x - b * y + px - u) ** 2 + (b * x + a * y + py - v) ** 2
        if best is None or error < best[0]:
            best = (error, a, b, mirror)
    error, a, b, mirror = best
    if a * a + b * b <= 0:
        return None
    return {"x": [a, -b * mirror, px - a * mx + b * mirror * my],
            "y": [b, a * mirror, py - b * mx - a * mirror * my],
            "samples": n, "rms": round(math.sqrt(error / n), 1)}


def shape_points(shape):
    """A room on the drawing: [x0, y0, x1, y1] box or [[x, y], ...] outline -> its corner list, or None."""
    try:
        if len(shape) == 4 and not isinstance(shape[0], (list, tuple)):
            x0, y0, x1, y1 = (float(v) for v in shape)
            return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        points = [(float(x), float(y)) for x, y in shape]
        return points if len(points) >= 3 else None
    except (TypeError, ValueError):
        return None


def shape_centre(points):
    area = cx = cy = 0.0
    for i, (x0, y0) in enumerate(points):
        x1, y1 = points[(i + 1) % len(points)]
        cross = x0 * y1 - x1 * y0
        area, cx, cy = area + cross, cx + (x0 + x1) * cross, cy + (y0 + y1) * cross
    if abs(area) < 1e-9:
        return sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points)
    return cx / (3 * area), cy / (3 * area)


def shape_distance(points, x, y):
    """0 inside the outline, else the distance to its nearest edge."""
    inside, nearest = False, None
    for i, (x0, y0) in enumerate(points):
        x1, y1 = points[(i + 1) % len(points)]
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
        dx, dy = x1 - x0, y1 - y0
        t = 0.0 if not (dx or dy) else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy)))
        d = math.hypot(x - (x0 + t * dx), y - (y0 + t * dy))
        nearest = d if nearest is None else min(nearest, d)
    return 0.0 if inside else nearest


def shape_xy(value):
    """A point on the drawing: [x, y] or {"x": .., "y": ..} -> (x, y), or None."""
    try:
        if isinstance(value, dict):
            return float(value["x"]), float(value["y"])
        x, y = value
        return float(x), float(y)
    except (TypeError, ValueError, KeyError):
        return None


def hash_text(text):
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def fit_summary(model):
    """What is published about a fit: how well it holds, and the rooms it rests on."""
    if not model:
        return None
    info = {key: model[key] for key in ("samples", "rms", "within", "inside", "covered", "dock_error", "scale", "turn",
                                        "left_out") if model.get(key) is not None}
    if model.get("rooms"):
        info["rooms"] = sorted(model["rooms"])
    return info


def shape_list(shape):
    """A room on the drawing as a list of outlines: one box or outline, or a list of them (a hall drawn in two parts)."""
    one = shape_points(shape)
    if one:
        return [one]
    try:
        return [points for points in (shape_points(part) for part in shape) if points]
    except TypeError:
        return []


def shapes_centre(shapes):
    area = cx = cy = 0.0
    for points in shapes:
        a = abs(sum(x0 * points[(i + 1) % len(points)][1] - points[(i + 1) % len(points)][0] * y0
                    for i, (x0, y0) in enumerate(points))) / 2 or 1e-9
        x, y = shape_centre(points)
        area, cx, cy = area + a, cx + x * a, cy + y * a
    return cx / area, cy / area


def shapes_distance(shapes, x, y):
    return min(shape_distance(points, x, y) for points in shapes)


def outline_fit(cells, shapes, start=None, scale=None):
    """The robot-map -> drawing fit from whole rooms. cells = {room: [(map_x, map_y)]} the robot has been in,
    shapes = {room: [outline, ...]} on the drawing. It can only turn, scale evenly, shift and mirror. It starts from
    the rooms' middles and is then moved until, both ways round, each room's cells lie inside that room's outline and
    each outline is covered by its cells: the second half matters, because stray cells all lie outside the house, and
    a fit judged only on the first half shrinks the map to tuck them in. Distances stop counting past FIT_CAP, so a
    wrongly learned corner cannot drag it. start: an earlier model to move on from instead of the rooms' middles.
    -> the model with how well it fits (`cost`, lower is better), or None (under three rooms, or in a line)."""
    rooms = sorted(room for room in cells if shapes.get(room) and len(cells[room]) >= ANCHOR_CELLS)
    if len(rooms) < 3:
        return None
    pairs = [(sum(x for x, _ in cells[r]) / len(cells[r]), sum(y for _, y in cells[r]) / len(cells[r]),
              *shapes_centre(shapes[r])) for r in rooms]
    xs, ys = [p[2] for p in pairs], [p[3] for p in pairs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    xx, yy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
    xy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if xx + yy <= 0 or (xx * yy - xy * xy) / ((xx + yy) / 2) ** 2 < 0.02:    # all in one line: it could flip over
        return None
    start = start or similarity(pairs)
    if not start:
        return None
    mirror = 1.0 if start["x"][0] * start["y"][1] - start["x"][1] * start["y"][0] > 0 else -1.0
    n = sum(len(cells[r]) for r in rooms)
    cx, cy = sum(x for r in rooms for x, _ in cells[r]) / n, sum(y for r in rooms for _, y in cells[r]) / n
    grid = {}                      # points spread over each outline, which the room's cells ought to cover
    for room in rooms:
        points = []
        for outline in shapes[room]:
            ox, oy = [q[0] for q in outline], [q[1] for q in outline]
            y = min(oy) + FIT_BIN / 2
            while y < max(oy):
                x = min(ox) + FIT_BIN / 2
                while x < max(ox):
                    if shape_distance(outline, x, y) == 0:
                        points.append((int(x // FIT_BIN), int(y // FIT_BIN)))
                    x += FIT_BIN
                y += FIT_BIN
        grid[room] = points

    def matrix(c):
        a, b = c[1] * math.cos(math.radians(c[0])), c[1] * math.sin(math.radians(c[0]))
        return ([a, -b * mirror, c[2] - a * cx + b * mirror * cy], [b, a * mirror, c[3] - b * cx - a * mirror * cy])

    def measure(c, detail=False):
        mx_, my_ = matrix(c)
        out = covered = wanted = 0.0
        rows = {}
        for room in rooms:
            seen, far = set(), []
            for x, y in cells[room]:
                qx, qy = mx_[0] * x + mx_[1] * y + mx_[2], my_[0] * x + my_[1] * y + my_[2]
                far.append(shapes_distance(shapes[room], qx, qy))
                seen.add((int(qx // FIT_BIN), int(qy // FIT_BIN)))
            out += sum(min(d, FIT_CAP) for d in far)
            hit = sum(any((bx + i, by + j) in seen for i in (-1, 0, 1) for j in (-1, 0, 1)) for bx, by in grid[room])
            covered, wanted = covered + hit, wanted + len(grid[room])
            if detail:
                far.sort()
                rows[room] = {"cells": len(far), "inside": round(sum(d == 0 for d in far) / len(far), 2),
                              "within": round(sum(d <= PLAN_MARGIN for d in far) / len(far), 2),
                              "worst_tenth": round(far[int(len(far) * 0.9)], 1),
                              "covered": round(hit / len(grid[room]), 2) if grid[room] else None}
        cover = covered / wanted if wanted else 1.0
        return out / n / FIT_CAP + (1 - cover), cover, rows

    cur = [math.degrees(math.atan2(start["y"][0], start["x"][0])), math.hypot(start["x"][0], start["y"][0]),
           start["x"][0] * cx + start["x"][1] * cy + start["x"][2], start["y"][0] * cx + start["y"][1] * cy + start["y"][2]]
    if scale:                      # the scale is known (another robot of the same kind, on the same drawing)
        cur[1] = scale
    best = measure(cur)[0]
    step = [4.0, 0.0 if scale else cur[1] * 0.08, 64.0, 64.0]
    for _ in range(400):
        moved = False
        for i in range(4):
            for sign in (1, -1):
                trial = list(cur)
                trial[i] += sign * step[i]
                cost = measure(trial)[0]
                if cost < best - 1e-9:
                    cur, best, moved = trial, cost, True
                    break
        if not moved:
            step = [v / 2 for v in step]
            if step[0] < 0.05:
                break
    mx_, my_ = matrix(cur)
    _, cover, rows = measure(cur, detail=True)
    total = lambda key: sum(rows[r][key] * rows[r]["cells"] for r in rooms) / n
    return {"x": mx_, "y": my_, "samples": n, "rooms": rows, "inside": round(total("inside"), 2),
            "within": round(total("within"), 2), "covered": round(cover, 2), "turn": round(cur[0], 1),
            "scale": round(cur[1], 5), "mirror": mirror < 0, "cost": round(best, 4)}


def outline_fit_trimmed(cells, shapes):
    """outline_fit, then once more without the cells the first fit leaves far outside their own room (FIT_FAR): a
    trail of cells learned while the robot was carried, or while its position was wrong, is no part of the house.
    They stay in the learned map; `left_out` says how many the fit did not use."""
    model = outline_fit(cells, shapes)
    if not model:
        return None
    kept, left_out = {}, 0
    for room, points in cells.items():
        if room not in model["rooms"]:
            continue
        near = [(x, y) for x, y in points
                if shapes_distance(shapes[room], model["x"][0] * x + model["x"][1] * y + model["x"][2],
                                   model["y"][0] * x + model["y"][1] * y + model["y"][2]) <= FIT_FAR]
        left_out += len(points) - len(near)
        kept[room] = near
    if not left_out:
        return dict(model, left_out=0)
    # the search can settle in more than one place: try both from the rooms' middles and from the first fit, keep
    # whichever fits the remaining cells better
    tries = [m for m in (outline_fit(kept, shapes), outline_fit(kept, shapes, start=model)) if m]
    if not tries:
        return dict(model, left_out=0)
    return dict(min(tries, key=lambda m: m["cost"]), left_out=left_out)


def chance_at_least(k, n, p):
    """The chance of k or more of n when each has chance p."""
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))


def chance_at_least_each(k, chances):
    """The chance of k or more when each has its own chance."""
    dist = [1.0]
    for p in chances:
        nxt = [0.0] * (len(dist) + 1)
        for i, q in enumerate(dist):
            nxt[i] += q * (1 - p)
            nxt[i + 1] += q * p
        dist = nxt
    return sum(dist[k:])


def stray_cells(cells):
    """Learned cells that are probably mislabelled: three votes or fewer, sitting where the cells around them (two
    cells out) clearly belong to another room. A cell that is merely alone is kept: a robot's path is thin. -> [key]"""
    top = {key: max(votes, key=votes.get) for key, votes in cells.items() if votes}
    out = []
    for key, room in top.items():
        if sum(cells[key].values()) > 3:
            continue
        cx, cy = (int(v) for v in key.split(","))
        around = Counter(top[k] for dx in range(-2, 3) for dy in range(-2, 3) if (dx or dy)
                         for k in (f"{cx + dx},{cy + dy}",) if k in top)
        if not around:
            continue
        other, n = max(((r, c) for r, c in around.items() if r != room), key=lambda rc: rc[1], default=(None, 0))
        if n >= 3 and around.get(room, 0) * 2 < n:
            out.append(key)
    return out


def picture(cells, letters=None):
    """The learned rooms as text, one character a cell (lower case: under 60% of the votes), and the letter key."""
    rooms = sorted({room for votes in cells.values() for room in votes})
    letters = letters or {room: chr(65 + i) for i, room in enumerate(rooms)}
    grid = {}
    for key, votes in cells.items():
        if not votes:
            continue
        room = max(votes, key=votes.get)
        ch = letters.get(room, "?")
        x, y = (int(v) for v in key.split(","))
        grid[(x, y)] = ch if votes[room] / sum(votes.values()) >= 0.6 else ch.lower()
    if not grid:
        return "", letters
    xs, ys = [p[0] for p in grid], [p[1] for p in grid]
    lines = ["%4d %s" % (y, "".join(grid.get((x, y), " ") for x in range(min(xs), max(xs) + 1)).rstrip())
             for y in range(min(ys), max(ys) + 1)]
    return "\n".join(["     x from cell %d (one cell = %d map units)" % (min(xs), CELL)] + lines), letters


POSITION_MIN_S = 30          # 12-05 (ha-2 21692): at most one position call per robot per 30 s, from every caller
POSITION_BACKOFF_S = (60, 120, 300)   # after 2, 3, 4+ consecutive failures: the robot is busy, lost or offline
SHORT_TIMEOUT_S = 10         # a caller's own short wait running out is its impatience, not the robot failing
_POS_LOCK = threading.Lock()
_POS = {}    # vacuum -> {"at": last call, "fails": consecutive failures, "xy": last good x/y, "xy_at": when}


def _slot(vac):
    return _POS.setdefault(vac, {"at": 0.0, "fails": 0, "xy": None, "xy_at": 0.0})


def position_gate(vac, now=None):
    """Whether a position call to `vac` may go out now; reserves the slot if so. Each map-building call loads the
    robot's command channel: on 12-05 a robot stopped off its dock was asked every 15 s for 3.5 h, the calls began
    failing ('Something went wrong creating the map') and both robots' coordinator then timed out."""
    now = time.time() if now is None else now
    with _POS_LOCK:
        s = _slot(vac)
        n = s["fails"]
        wait = POSITION_BACKOFF_S[min(n - 1, len(POSITION_BACKOFF_S)) - 1] if n >= 2 else POSITION_MIN_S
        if now - s["at"] < wait:
            return False
        s["at"] = now
        return True


def position_result(vac, xy, now=None, counts=True):
    """Record a call's outcome. A success keeps x/y as the shared last fix; a failure that `counts` backs off."""
    now = time.time() if now is None else now
    with _POS_LOCK:
        s = _slot(vac)
        if xy:
            s.update(fails=0, xy=xy, xy_at=now)
        elif counts:
            s["fails"] += 1


def position_at(vac):
    """The last good fix for `vac` from any caller: ((x, y), when), or (None, 0)."""
    with _POS_LOCK:
        s = _POS.get(vac) or {}
        return s.get("xy"), s.get("xy_at", 0.0)


def robot_position(g, token, vac, timeout=25, max_age=POSITION_MIN_S):
    """x/y of the robot no older than max_age seconds, or None. Asks the robot only when position_gate allows,
    otherwise answers from the last fix any caller got (max_age=0: a fresh answer or none).
    (HA REST: call the service and return its response.)"""
    def cached():
        xy, at = position_at(vac)
        return xy if xy and time.time() - at <= max_age else None
    if not position_gate(vac):
        return cached()
    req = urllib.request.Request(
        f"{g['HA_URL']}/api/services/roborock/get_vacuum_current_position?return_response",
        data=json.dumps({"entity_id": vac}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        r = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
        p = (r.get("service_response") or {}).get(vac) or {}
        xy = (int(p["x"]), int(p["y"])) if "x" in p else None
        position_result(vac, xy)
        return xy or cached()
    except Exception as ex:  # noqa: BLE001  (the robot answers "map failure" while it re-orients)
        short = timeout < SHORT_TIMEOUT_S and isinstance(getattr(ex, "reason", ex), (TimeoutError, socket.timeout))
        position_result(vac, None, counts=not short)
        return cached()


class Locator:
    def __init__(self, g):
        self.g = g
        self.cfg = (g["HOUSE"].get("robot_locator") or {}).get("robots") or {}
        self.path = g["DATA"] / "robot_map.json"
        try:
            self.M = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.M = {}
        self.M.pop("_last", None)   # older versions saved the last fix; never trust one across a restart
        self.tok = g["ha_token"]()
        self.last = {}          # vacuum -> last position call ts
        self.fix = {}           # vacuum -> {"xy", "room", "votes", "at"}: the newest successful position (memory only)
        self.seen = {}          # vacuum -> (map room, when) last seen while cleaning
        self.mprev = {}         # motion sensor -> last state
        self.mwait = []         # motion sightings waiting to be confirmed: {vacuum, room, xy, at}
        self.ev = {}            # vacuum -> [{"src", "kind", "room", "at"}]: recent evidence
        self.xy = {}            # vacuum -> ((x, y), at): the newest live position
        self.camprev = {}       # camera event entity -> last state
        self.sensorprev = {}    # radar/audio entity -> last normalized reading
        self.plan = {}          # vacuum -> newest direct drawing-coordinate fix
        self.plan_why = {}      # vacuum -> why no drawing position was published this tick
        self.still = {}         # vacuum -> ((x, y), since): where its own position last moved from
        self.suspect = {}       # vacuum -> the still-since stamp of a position that stood still while "cleaning"
        self.carry = {}         # vacuum -> (room, at, source): its last placing by something other than itself
        self.contra = {}        # vacuum -> why a watched level contradicts where the robot says it is
        self.run_doubt = {}     # vacuum -> its position was doubted or corrected at some point in this run
        self.run = {}           # vacuum -> the tally of the outing it is on (score)
        self.levelwin = {}      # (vacuum, level entity) -> [(at, raised, place)] this run's recent samples
        self.trail = {}         # vacuum -> [(at, (x, y), moving)] its own position over the last minutes
        self.levelrun = {}      # vacuum -> {entity: {place: [raised, samples]}} this run, not yet added to the habit
        self.room_since = {}    # vacuum -> (the robot's own room report, since when it has read that)
        self.act = {}           # vacuum -> what the robot is doing this tick (state, suction, mop...): context for every sensor
        self.anchor = {}        # vacuum -> (fitted at, room outline model or None, learned cells it was fitted on)
        self.plan_room = {}     # vacuum -> the room the drawing puts its published position in
        self.plan_inside = {}   # vacuum -> whether that position is inside the room's outline, not just beside it
        self.dock_read = {}     # vacuum -> when its dock position was last asked for
        self.learned = {}       # vacuum -> when the fused estimate last taught the outlines
        self.plast = {}         # vacuum -> last position call while cleaning
        self.pub = {}           # vacuum -> last published signature
        self.pub_at = {}        # vacuum -> when it was last sent
        self.dirty = False      # calibration changed outside the ordinary outline-learning path
        self.training_path = g["DATA"] / "robot-location-training.jsonl"
        self.corrections_path = g["DATA"] / "robot-location-corrections.jsonl"
        self.believed = {}      # vacuum -> what was last published (room, source, confidence, at)

    def position(self, vac, max_age=POSITION_MIN_S):
        return robot_position(self.g, self.tok, vac, max_age=max_age)

    def fix_time(self, vac, xy, now):
        """When `xy` was really taken: a shared fix can be up to its caller's max_age old (ha-5 21844)."""
        got, at = position_at(vac)
        return at if got == xy and at else now

    def cell(self, x, y):
        return f"{x // CELL},{y // CELL}"

    def learn(self, vac, x, y, room, proof=False):
        """One vote that this spot on the robot's map is in `room`. proof: the vote comes from something other than
        the robot's own room report (a person, a camera, another sensor), and is also counted as independent proof."""
        cells = self.M.setdefault(vac, {})
        c = cells.setdefault(self.cell(x, y), {})
        c[room] = c.get(room, 0) + 1
        day = int(time.time() // 86400)             # when: the first and the latest day anything was learned here
        when = self.M.setdefault("_when", {}).setdefault(vac, {}).setdefault(self.cell(x, y), [day, day])
        when[1] = day
        if proof:
            p = self.M.setdefault("_proof", {}).setdefault(vac, {}).setdefault(self.cell(x, y), {})
            p[room] = p.get(room, 0) + 1
            ((self.M.get("_disputed") or {}).get(vac) or {}).pop(self.cell(x, y), None)   # proof settles a dispute here

    def correct(self, vac, x, y, room, believed, at):
        """A person saw the robot here, in `room`: that settles this spot. The cell is relearned as that room (what
        the robot's own reports had taught it is dropped), and if the locator believed otherwise the cells around it
        are marked disputed, so the same interpretation is not trusted next door until proof says which is right."""
        key = self.cell(x, y)
        cells = self.M.setdefault(vac, {})
        cells[key] = {room: max(3, sum((cells.get(key) or {}).values()))}
        p = self.M.setdefault("_proof", {}).setdefault(vac, {})
        p[key] = {room: (p.get(key) or {}).get(room, 0) + 3}
        disputed = self.M.setdefault("_disputed", {}).setdefault(vac, {})
        disputed.pop(key, None)
        if believed not in (None, "unknown", room):
            cx, cy = (int(v) for v in key.split(","))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    near = f"{cx + dx},{cy + dy}"
                    if near != key and believed in (cells.get(near) or {}) and room not in (p.get(near) or {}):
                        disputed[near] = {"said": room, "believed": believed, "at": int(at)}

    def standing(self, vac, x, y, room):
        """(independent proofs for this room on and around this spot, whether the spot is disputed)"""
        cx, cy = x // CELL, y // CELL
        proof = (self.M.get("_proof") or {}).get(vac) or {}
        count = sum((proof.get(f"{cx + dx},{cy + dy}") or {}).get(room, 0) for dx in (-1, 0, 1) for dy in (-1, 0, 1))
        return count, f"{cx},{cy}" in ((self.M.get("_disputed") or {}).get(vac) or {})

    def classify(self, vac, x, y):
        cells = self.M.get(vac) or {}
        cx, cy = x // CELL, y // CELL
        for r in range(SEARCH + 1):           # nearest ring with any learned points wins
            votes = Counter()
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if max(abs(dx), abs(dy)) != r:
                        continue
                    for room, n in (cells.get(f"{cx + dx},{cy + dy}") or {}).items():
                        votes[room] += n
            if votes:
                top = votes.most_common(2)
                if len(top) > 1 and top[0][1] == top[1][1]:
                    return None, dict(votes)    # a tie: say so rather than pick one by ordering
                return top[0][0], dict(votes)
        return None, {}

    def locate(self, vac, rc, st, since, room_now, now):
        """{"room", "source", "why", "xy", "votes", "observed_at"} for one robot right now"""
        out = {"room": "unknown", "source": "unknown", "why": "", "xy": None, "votes": {}, "observed_at": None}
        if st == "cleaning":
            self.fix.pop(vac, None)
            held = self.seen.get(vac)
            if room_now not in (None, "", "unknown", "unavailable"):
                self.seen[vac] = (room_now, now)
                out.update(room=room_now, source="map", observed_at=now)
            elif held and held[1] >= since and now - held[1] <= HOLD_S:
                # the map room blanked for a moment (it does, mid-clean): the robot is still where it was last seen
                out.update(room=held[0], source="map", observed_at=now, held_since=held[1],
                           why="map room blank: last room held")
            else:
                out["why"] = "no map room"
            return out
        if st in DOCK_STATES:
            self.fix.pop(vac, None)
            if rc.get("dock_room"):
                out.update(room=rc["dock_room"], source="dock", observed_at=now)
            else:
                out["why"] = "robot " + st
            return out
        if st not in AWAY_STATES:
            self.fix.pop(vac, None)
            out["why"] = "robot %s" % st
            return out
        if now - self.last.get(vac, 0) >= LOCATE_S:
            xy = self.position(vac)
            if xy:
                self.last[vac] = now
                found, votes = self.classify(vac, *xy)
                # "at" is when the robot was there, so `since` and POS_TTL judge a shared fix by its own age;
                # "got" marks the tick that read it, for gather()
                self.fix[vac] = {"xy": xy, "room": found, "votes": votes, "at": self.fix_time(vac, xy, now), "got": now}
        f = self.fix.get(vac)
        if not f or f["at"] < since:
            out["why"] = "no position yet"
        elif now - f["at"] > POS_TTL:
            out["why"] = "position too old"
        else:
            out.update(xy=f["xy"], votes=f["votes"])
            if f["room"]:
                out.update(room=f["room"], source="position", observed_at=f["at"])
            else:
                out["why"] = "tied" if f["votes"] else "unlearned"
        return out

    def visual_sightings(self, now):
        changed = False
        cameras = (self.g['HOUSE'].get('room_eye') or {}).get('cameras',{})
        for camera, settings in cameras.items():
            cfg = settings.get('visual_robot')
            if not cfg:
                continue
            vac, room = cfg['vacuum'], cfg['room']
            if vac not in self.cfg:
                continue
            path = self.g['DATA'] / ('robot-camera-' + camera + '.json')
            if not path.exists():
                continue
            last = self.M.get('_camera_watermarks',{}).get(camera,0)
            try:
                stored = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(stored,list):
                continue
            events = [row for row in stored if isinstance(row,dict) and type(row.get('at')) in (int,float)
                      and last < row['at'] <= now and {'vacuum','room','camera','xy','map'} <= row.keys()]
            if not events or self.g['ha_get'](cfg['map_select'],self.tok).get('state') != cfg['map_name']:
                continue
            for event in events:
                at, xy = event['at'], event['xy']
                if (event['vacuum'] != vac or event['camera'] != camera or event['room'] != room
                        or event['map'] != cfg['map_name'] or now-at >= 86400):
                    continue
                # Replaying a verified pair can teach its historical map cell. It cannot create live presence.
                if isinstance(xy,(list,tuple)) and len(xy) == 2 and all(type(x) is int for x in xy):
                    self.learn(vac,*xy,room,proof=True)
                if now-at <= 15 and self.floor_empty(self.cfg[vac],now):
                    robot = self.g['ha_get'](vac,self.tok)
                    if robot.get('state') in ('cleaning','returning') and epoch(robot) <= at:
                        self.add(vac, 'camera:' + camera, 'camera', room, at, map_xy=xy,
                                 position_source="visual_robot", location_source="visual_robot")
                self.M.setdefault('_camera_watermarks',{})[camera] = at
                changed = True
        return changed

    def teach(self, now):
        """Camera sightings (room_eye): a robot seen moving in a camera's room on an empty floor. Its live position
        learns that room (3 votes: a sighting is better evidence than one map sample) and becomes its fresh fix."""
        q = self.g.get("LOCATOR_TEACH") or []
        changed = False
        while q:
            t = q[0]
            vac = t["vacuum"]
            if vac not in self.cfg or now - t.get("at", now) > 20:
                q.pop(0)
                continue
            xy = self.position(vac, max_age=5)      # a sighting pairs only with a position from the same moments
            if not xy:
                break                               # stays queued: the next tick asks again until it expires
            q.pop(0)
            for _ in range(int(t.get("weight", 3))):
                self.learn(vac, *xy, t["room"], proof=True)
            self.fix[vac] = {"xy": xy, "room": t["room"], "votes": {t["room"]: t.get("how", "camera")}, "at": now}
            changed = True
        return changed

    # ---- fusion
    def floor_empty(self, rc, now):
        """nobody on this robot's floor, per the presence tracker (which tells the robot from people). (During an
        autopilot run without a tracker, motion still teaches the outlines: see motion(), confirmed a minute later.)"""
        occ = rc.get("occupancy") or {}
        if occ.get("sensor"):
            a = self.g["ha_get"](occ["sensor"], self.tok).get("attributes") or {}
            f = (a.get("floors") or {}).get(occ.get("floor")) or {}
            if f.get("state") == "vacant" and float(a.get("valid_until") or 0) > now:
                return True
        return False

    def room_empty(self, rc, room, now, occupancy_room=None):
        """A fresh room verdict is preferred; old installs without room ids retain the floor-vacant fallback."""
        occ = rc.get("occupancy") or {}
        if occ.get("sensor"):
            a = self.g["ha_get"](occ["sensor"], self.tok).get("attributes") or {}
            rid = occupancy_room or (rc.get("room_ids") or {}).get(room)
            rooms = a.get("rooms") or {}
            verdict = rooms.get(rid) if rid and isinstance(rooms, dict) else None
            if verdict is not None:
                valid = verdict.get("valid_until", a.get("valid_until"))
                return verdict.get("state") in ("clear", "vacant") and float(valid or 0) > now
        return self.floor_empty(rc, now)

    def activity(self, vac, rc, vs):
        """What the robot is doing, which decides how loud it is and what a sensor can make of it: its state and
        suction level, plus any entities named in "activity" ({"status": "sensor.x_status", "mop_mode": ...})."""
        out = {"state": vs.get("state"), "fan": (vs.get("attributes") or {}).get("fan_speed")}
        for name, entity in (rc.get("activity") or {}).items():
            value = self.g["ha_get"](entity, self.tok).get("state")
            out[str(name)] = None if value in ("unknown", "unavailable") else value
        return out

    def train(self, vac, src, kind, room, at, reading=None, plan=None, map_xy=None):
        """Private append-only sensor/map pairs for reliability and drawing-transform calibration."""
        xy = map_xy
        if xy is None:
            current = self.xy.get(vac)
            if current and abs(current[1] - at) <= TRAIN_XY_TTL:
                xy = current[0]
        if xy is None:
            return
        row = {"t": round(at, 3), "robot": vac, "map_x": xy[0], "map_y": xy[1],
               "room": room, "sensor": src, "kind": kind, "reading": reading}
        if self.act.get(vac):
            row["activity"] = self.act[vac]
        if plan:
            row.update(plan_x=round(plan[0], 2), plan_y=round(plan[1], 2))
            samples = self.M.setdefault("_plan_samples", {}).setdefault(vac, [])
            samples.append({k: row[k] for k in ("t", "map_x", "map_y", "plan_x", "plan_y", "sensor", "room")})
            del samples[:-PLAN_SAMPLES]
            self.dirty = True
        try:
            with self.training_path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")
        except OSError as ex:
            print("locator training write failed", ex, flush=True)

    def add(self, vac, src, kind, room, at, reading=None, plan=None, map_xy=None,
            position_source=None, location_source=None, corroborate_only=False):
        event = {"src": src, "kind": kind, "room": room, "at": at}
        if corroborate_only:
            event["corroborate_only"] = True
        if reading is not None:
            event["reading"] = reading
        if plan:
            event["plan"] = [round(plan[0], 2), round(plan[1], 2)]
            self.plan[vac] = {"x": plan[0], "y": plan[1], "room": room, "source": src, "at": at}
        position = (map_xy, at) if map_xy is not None else self.xy.get(vac)
        if position_source == "visual_robot":
            event.update(independent_position=True, position_source=position_source, position_at=at)
        elif position and abs(position[1] - at) <= TRAIN_XY_TTL:
            event.update(independent_position=True, position_source=position_source or "native_navigation",
                         position_at=position[1])
        else:
            event["independent_position"] = False
        if location_source:
            event["location_source"] = location_source
        self.ev.setdefault(vac, []).append(event)
        if kind not in ("map", "position", "person"):
            self.train(vac, src, kind, room, at, reading, plan, map_xy)

    def rel(self, vac, src, kind):
        h, n = ((self.M.get("_rel") or {}).get(vac) or {}).get(src) or PRIOR.get(kind, (1, 2))
        return (h + 1) / (n + 2)

    def grade(self, vac, room, at, skip=()):
        """a moment the answer is known: every source's evidence near it is right or wrong"""
        R = self.M.setdefault("_rel", {}).setdefault(vac, {})
        for e in self.ev.get(vac) or []:
            if e["src"] in skip or abs(e["at"] - at) > TRUTH_SLACK_S or e.get("graded") == at:
                continue
            e["graded"] = at
            h, n = R.get(e["src"]) or PRIOR.get(e["kind"], (1, 2))
            R[e["src"]] = [h + (1 if e["room"] == room else 0), n + 1]

    def radar_parts(self, entity, cfg):
        base = entity.removeprefix("binary_sensor.").removesuffix("_presence")
        return {"moving": cfg.get("moving", "binary_sensor." + base + "_moving_target"),
                "still": cfg.get("still", "binary_sensor." + base + "_still_target"),
                "moving_distance": cfg.get("moving_distance", "sensor." + base + "_moving_distance"),
                "still_distance": cfg.get("still_distance", "sensor." + base + "_still_distance"),
                "distance": cfg.get("distance", "sensor." + base + "_detection_distance")}

    def inches(self, entity):
        state = self.g["ha_get"](entity, self.tok)
        try:
            value = float(state.get("state"))
        except (TypeError, ValueError):
            return None
        if value <= 0:
            return None
        unit = str((state.get("attributes") or {}).get("unit_of_measurement") or "in")
        return value / 2.54 if unit == "cm" else value / 25.4 if unit == "mm" else \
            value * 39.37 if unit == "m" else value * 12 if unit == "ft" else value

    def radar(self, vac, rc, loc, now, robot_moving=True):
        for entity, spec in (rc.get("radars") or {}).items():
            cfg = {"room": spec} if isinstance(spec, str) else spec
            if not isinstance(cfg, dict) or not all(key in cfg for key in ("room", "x", "y", "direction")):
                continue
            parts = self.radar_parts(entity, cfg)
            moving = self.g["ha_get"](parts["moving"], self.tok).get("state") == "on"
            still = self.g["ha_get"](parts["still"], self.tok).get("state") == "on"
            present = self.g["ha_get"](entity, self.tok).get("state") == "on"
            distance = self.inches(parts["moving_distance"] if moving else parts["still_distance"] if still else parts["distance"])
            if distance is None:
                distance = self.inches(parts["distance"])
            snap = (present, moving, still, round(distance, 1) if distance else None)
            changed = snap != self.sensorprev.get("radar:" + entity)
            self.sensorprev["radar:" + entity] = snap
            if not changed or not present or distance is None:
                continue
            if not robot_moving and (moving or not still):
                continue   # a stopped robot can only be a still target
            room = loc.get("room")
            allowed = cfg.get("rooms") or [cfg.get("room")]
            if room not in allowed or not self.room_empty(rc, room, now, cfg.get("occupancy_room")):
                continue
            bearing = None
            for candidate in sorted(cfg.get("bearings") or cfg.get("radar_bearings") or [],
                                    key=lambda value: value.get("from_in", 0), reverse=True):
                if distance < float(candidate.get("from_in", 0)):
                    continue
                when = candidate.get("when_on") or []
                if when and not any(self.g["ha_get"](item, self.tok).get("state") == "on" for item in when):
                    continue
                bearing = candidate
                break
            direction = float((bearing or {}).get("direction", cfg.get("direction", 0)))
            measured = distance
            if bearing and bearing.get("max_in") is not None:
                distance = min(distance, float(bearing["max_in"]))
            ppi = float(cfg.get("px_per_inch", rc.get("px_per_inch", 2.41)))
            angle = math.radians(direction)
            plan = (float(cfg["x"]) + distance * ppi * math.cos(angle),
                    float(cfg["y"]) + distance * ppi * math.sin(angle))
            reading = {"distance_in": round(measured, 1), "direction": direction,
                       "moving": moving, "still": still}
            self.add(vac, entity, "radar", room, now, reading=reading, plan=plan,
                     location_source=loc.get("source"))

    def audio(self, vac, rc, loc, now):
        for entity, spec in (rc.get("audio") or {}).items():
            cfg = {"room": spec} if isinstance(spec, str) else spec
            state = self.g["ha_get"](entity, self.tok)
            raw = state.get("state")
            if raw in (None, "unknown", "unavailable"):
                self.sensorprev["audio:" + entity] = raw
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                value = raw
            previous = self.sensorprev.get("audio:" + entity)
            self.sensorprev["audio:" + entity] = value
            if previous is None or value == previous:
                continue
            attrs = state.get("attributes") or {}
            try:
                observed = float(attrs.get("observed_at", now))
                valid_until = float(attrs.get("valid_until", observed + float(cfg.get("max_age", 15))))
            except (TypeError, ValueError):
                continue
            if observed > now + 2 or valid_until <= now or now - observed > float(cfg.get("max_age", 15)):
                continue
            if isinstance(value, float) and cfg.get("min") is not None and value < float(cfg["min"]):
                continue
            if isinstance(value, float) and isinstance(previous, (int, float)) \
                    and abs(value - previous) < float(cfg.get("delta", 0)):
                continue
            room = cfg.get("room")
            if loc.get("room") != room or not self.room_empty(rc, room, now, cfg.get("occupancy_room")):
                continue
            position = self.xy.get(vac)
            if cfg.get("requires_independent_position") and \
                    (not position or abs(position[1] - observed) > TRAIN_XY_TTL):
                continue
            self.add(vac, entity, "audio", room, observed, reading=value,
                     location_source=loc.get("source"), corroborate_only=cfg.get("corroborate_only", False))

    def energy(self, vac, rc, now, moving):
        """A level that rises in a room while a moving robot is in it, such as a presence radar's energy number below
        the point where it would report a person: "energy": {entity: room} or {entity: {"room": .., "rise": 4,
        "baseline": 3}}. Unlike the sources that only explain what the robot's own position already says, this one
        may contradict it: with the room clear of people, a rise well above the level's resting value is the robot.
        The resting value is learned while the robot is not moving and the room is clear. A stopped robot raises
        nothing, so this can say where it was last moving and never where it sits."""
        for entity, spec in (rc.get("energy") or {}).items():
            cfg = {"room": spec} if isinstance(spec, str) else spec
            try:
                value = float(self.g["ha_get"](entity, self.tok).get("state"))
            except (TypeError, ValueError):
                continue
            room = cfg.get("room")
            if not room or not self.room_empty(rc, room, now, cfg.get("occupancy_room")):
                continue
            rest = self.M.setdefault("_energy", {}).setdefault(entity, {"base": value, "n": 0})
            if not moving:
                rest["base"] = round(rest["base"] + (value - rest["base"]) * 0.05, 3)
                rest["n"] = min(rest["n"] + 1, 100000)
                if rest["n"] in (ENERGY_LEARN, 200, 2000):
                    self.dirty = True
                continue
            base = float(cfg["baseline"]) if cfg.get("baseline") is not None else (
                rest["base"] if rest["n"] >= ENERGY_LEARN else None)
            if base is not None and value >= base + float(cfg.get("rise", max(3.0, base))):
                self.add(vac, entity, "energy", room, now, reading=value)

    def doubted(self, vac):
        """The robot's own position is not to be relied on: it stood still while "cleaning", or a watched level
        contradicts it."""
        return vac in self.suspect or vac in self.contra

    def own_place(self, vac, loc):
        """Where the robot's own position puts it: the drawn room when the position is inside one, else its room."""
        if self.plan_room.get(vac) and self.plan_inside.get(vac):
            return self.plan_room[vac]
        room = (loc or {}).get("room")
        return room if room and room != "unknown" and (loc or {}).get("source") in OWN else None

    def muted(self, spec, now):
        """A level may name things that disturb it ("mute": [entity, ...], "mute_s": 30): while one of them is
        opening or closing, and for mute_s after its last update, the level is not read at all (a moving roller shade
        in front of a radar looks like a robot)."""
        if not isinstance(spec, dict):
            return False
        for other in spec.get("mute") or []:
            got = self.g["ha_get"](other, self.tok)
            if got.get("state") in ("opening", "closing"):
                return True
            try:
                if now - datetime.fromisoformat(got["last_updated"]).timestamp() <= float(spec.get("mute_s", 30)):
                    return True
            except (KeyError, TypeError, ValueError):
                pass
        return False

    def habit_at(self, vac, entity, block):
        """[raised, samples] a level has shown with the robot's position in this block of its map. This block only:
        two metres on, round a corner or down a hall, a sensor's view of the robot is a different one, and what it
        reads there says nothing about here."""
        row = (((self.M.get("_resp") or {}).get(vac) or {}).get(entity) or {}).get("%d,%d" % tuple(block))
        return (row[0], row[1]) if row else (0, 0)

    def never_sees(self, vac, entity, block):
        """[raised, samples] when this level, on enough samples over enough separate runs, has (all but) never read
        raised with the robot in this block; else None. Only such blocks can contradict a position. Where a level
        sometimes responds, how often depends on which side of the block the robot works and for how long, its
        readings come in runs, and counting them as separate surprises cried wolf on a true position."""
        row = (((self.M.get("_resp") or {}).get(vac) or {}).get(entity) or {}).get("%d,%d" % tuple(block))
        if not row or row[1] < LEVEL_MIN_SEEN or (row[2] if len(row) > 2 else 1) < LEVEL_MIN_RUNS \
                or row[0] > LEVEL_NEVER * row[1]:
            return None
        return row[0], row[1]

    def levels(self, vac, rc, now, moving, room):
        """Watched levels, "levels": {entity: label}: numbers that respond to a working robot, such as a presence
        radar's energy below the point where it would report a person. No room is assigned by hand. Each level's
        HABIT is learned instead, how often it reads raised with the robot's position in each two-metre block of its
        map, from runs on an empty floor; and then the habit judges the robot: when a level has read raised through
        the last minutes in blocks where, over at least two runs, it has (all but) never read raised with the robot
        there (each sample judged by the block it was taken in), the position is what is doubted, however live and self-consistent it looks. (A robot can trace a confident path in the wrong
        part of the house; nothing that trusts its position can notice.) Blocks, not rooms: a long hall is one room
        and a radar sees one end of it. The rooms the level's habit does fit become the evidence."""
        watched = rc.get("levels") or {}
        if not watched:
            return
        if not self.floor_empty(rc, now):          # people about: a level says nothing about the robot
            for entity in watched:
                self.levelwin.pop((vac, entity), None)
            self.contra.pop(vac, None)
            return
        xy = self.xy.get(vac)
        block = (xy[0][0] // LEVEL_BLOCK, xy[0][1] // LEVEL_BLOCK) if xy and now - xy[1] <= POS_TTL else None
        rooms = (self.M.get("_resp_rooms") or {}).get(vac) or {}
        worst, judged = None, False
        for entity, spec in watched.items():
            label = spec if isinstance(spec, str) else (spec or {}).get("label") or entity
            if self.muted(spec, now):
                continue
            got = self.g["ha_get"](entity, self.tok)
            switch = got.get("state") in ("on", "off")      # a detector itself is watched too: raised is "on"
            try:
                value = float(got.get("state") == "on") if switch else float(got.get("state"))
                until = (got.get("attributes") or {}).get("valid_until")
                if until is not None and float(until) < now:
                    continue                        # the sensor says its own reading has run out
            except (TypeError, ValueError):
                continue
            if switch:
                if not moving or not block:
                    continue
            else:
                rest = self.M.setdefault("_energy", {}).setdefault(entity, {"base": value, "n": 0})
                if not moving:
                    rest["base"] = round(rest["base"] + (value - rest["base"]) * 0.05, 3)
                    rest["n"] = min(rest["n"] + 1, 100000)
                    if rest["n"] in (ENERGY_LEARN, 200, 2000):
                        self.dirty = True
                    continue
                if rest["n"] < ENERGY_LEARN or not block:
                    continue
            window = self.levelwin.setdefault((vac, entity), [])
            if window and now - window[-1][0] < LEVEL_SAMPLE_S:
                continue
            raised = value > 0 if switch else value >= rest["base"] + max(3.0, rest["base"])
            window.append((now, raised, block))
            del window[:-1 - int(LEVEL_WINDOW_S / LEVEL_SAMPLE_S)]
            run = self.levelrun.setdefault(vac, {}).setdefault(entity, {})
            cell = run.setdefault("%d,%d" % block, [0, 0, room])
            if cell[1] < LEVEL_RUN_CAP:
                cell[0], cell[1] = cell[0] + raised, cell[1] + 1
            # Each recent sample is judged by the record of the block the robot claimed when it was taken, and only
            # where that record says the level does not see a robot there at all (never_sees): how likely is it that
            # so many read raised, each by its own record?
            known = []
            for at, up, where in window:
                if now - at <= LEVEL_WINDOW_S:
                    record = self.never_sees(vac, entity, where)
                    if record:
                        known.append((up, record[0], record[1], where))
            if len(known) < LEVEL_MIN_N:
                continue
            judged = True
            k, n = sum(sample[0] for sample in known), len(known)
            odds = chance_at_least_each(k, [(was_up + 1) / (seen + 2) for _, was_up, seen, _ in known])
            if k / n >= 0.6 and odds < LEVEL_ODDS and (worst is None or odds < worst["odds"]):
                blocks = {where: (was_up, seen) for _, was_up, seen, where in known}
                rated = rooms.get(entity) or {}
                like = sorted((where for where, (r_up, r_seen) in rated.items()
                               if r_seen >= LEVEL_MIN_SEEN and (r_up + 1) / (r_seen + 2) >= 0.5 and where != room),
                              key=lambda where: -rated[where][0] / rated[where][1])
                worst = {"by": entity, "label": label, "raised": k, "of": n, "place": room or "this part of its map",
                         "odds": odds, "like": like,
                         "usual": [sum(v[0] for v in blocks.values()), sum(v[1] for v in blocks.values())]}
        if worst:
            worst.update(since=(self.contra.get(vac) or {}).get("since", now), at=now)
            self.contra[vac] = worst
            for where in worst["like"][:2]:
                self.add(vac, worst["by"], "energy", where, now, reading=worst["raised"])
        elif vac in self.contra and judged and self.contra[vac]["by"] in watched \
                and (vac, self.contra[vac]["by"]) in self.levelwin \
                and self.levelwin[(vac, self.contra[vac]["by"])][-1][0] == now:
            self.contra.pop(vac)        # the level that contradicted it has just been judged again, and no longer does
        elif vac in self.contra and now - self.contra[vac]["at"] > LEVEL_HOLD_S:
            self.contra.pop(vac)        # nothing has confirmed it for a long while
        # Otherwise it stands: once shown wrong, the position is doubted until that level reads its usual way again
        # where its habit is known, or the robot is home. Moving on to where no habit is known proves nothing.

    def settle_levels(self, vac, sound):
        """The run is over: what its levels read, block by block and room by room, joins their habit, unless the
        position was doubted or corrected during the run (then where the robot said it was is not known to be where
        it was)."""
        run = self.levelrun.pop(vac, None) or {}
        for key in [k for k in self.levelwin if k[0] == vac]:
            self.levelwin.pop(key)
        if not sound or not run:
            return False
        habit = self.M.setdefault("_resp", {}).setdefault(vac, {})
        rooms = self.M.setdefault("_resp_rooms", {}).setdefault(vac, {})
        for entity, blocks in run.items():
            for block, (up, seen, room) in blocks.items():
                known = habit.setdefault(entity, {}).setdefault(block, [0, 0, 0])
                known[0], known[1] = known[0] + up, known[1] + seen
                if len(known) < 3:
                    known.append(1)                 # (a record from before runs were counted: one run at least)
                known[2] += 1
                if room:
                    named = rooms.setdefault(entity, {}).setdefault(room, [0, 0])
                    named[0], named[1] = named[0] + up, named[1] + seen
        return True

    def gather(self, vac, rc, st, room_now, now, since=0, loc=None):
        """this tick's evidence from the robot, its map, the room sensors and the cameras"""
        out = st in ("cleaning",) + AWAY_STATES
        if not out:
            self.ev[vac] = []
            self.energy(vac, rc, now, False)        # home and quiet: the moment to learn each level's resting value
            self.levels(vac, rc, now, False, None)
            if st in DOCK_STATES and (vac in self.levelrun or vac in self.run_doubt):
                if self.settle_levels(vac, not self.run_doubt.pop(vac, False)):
                    self.dirty = True
                self.contra.pop(vac, None)
            return
        if st == "cleaning" and room_now not in (None, "", "unknown", "unavailable"):
            self.add(vac, "map", "map", room_now, now)
        f = self.fix.get(vac)
        fresh = False                                         # a position read this tick, stamped with its own time
        if st != "cleaning" and f and f.get("got") == now:   # off-cleaning: locate() just read one
            self.xy[vac], fresh = (f["xy"], f["at"]), True
            if f["room"]:
                self.add(vac, "position", "position", f["room"], f["at"])
        elif st == "cleaning" and now - self.plast.get(vac, 0) >= LOCATE_S:
            xy = self.position(vac, max_age=LOCATE_S)       # learn's fix this tick serves here too
            if xy:                                          # none yet: asked again next tick, not 15 s later
                at = self.fix_time(vac, xy, now)
                self.plast[vac] = now
                self.xy[vac], fresh = (xy, at), True
                found, votes = self.classify(vac, *xy)
                if found:
                    self.add(vac, "position", "position", found, at)
        # A robot that is not moving trips nothing: motion, a camera's motion event, a radar's moving target or a
        # rise in sound while it sits stopped is a person (or nothing), never the robot.
        moving = st in MOVING_STATES
        fix = self.xy.get(vac)
        trail = [p_ for p_ in self.trail.get(vac) or [] if now - p_[0] <= 2 * WINDOW_S]
        if fix and fresh and not (trail and trail[-1][0] >= fix[1]):
            trail.append((fix[1], fix[0], moving))
        self.trail[vac] = trail
        for ent, room in (rc.get("motion") or {}).items():
            if ent in (rc.get("radars") or {}):
                continue
            s_ = self.g["ha_get"](ent, self.tok).get("state")
            rising = s_ == "on" and self.mprev.get("f:" + ent) == "off"
            self.mprev["f:" + ent] = s_
            if rising and moving and self.room_empty(rc, room, now):
                self.add(vac, ent, "motion", room, now, reading="on", location_source=(loc or {}).get("source"))
        for ent, room in (rc.get("cameras") or {}).items():
            s_ = self.g["ha_get"](ent, self.tok)
            v = s_.get("state")
            new = v not in (None, "unknown", "unavailable") and self.camprev.get(ent) not in (None, v)
            self.camprev[ent] = v
            event_type = (s_.get("attributes") or {}).get("event_type")
            if new and moving and self.room_empty(rc, room, now) and event_type in ("camera_motion", "camera_sound"):
                self.add(vac, ent, "camera", room, now, reading=event_type,
                         location_source=(loc or {}).get("source"))
        self.radar(vac, rc, loc or {}, now, moving)
        if moving:
            self.audio(vac, rc, loc or {}, now)
        self.energy(vac, rc, now, moving)
        self.levels(vac, rc, now, moving, self.own_place(vac, loc))
        if self.doubted(vac):
            self.run_doubt[vac] = True
        self.ev[vac] = [e for e in self.ev.get(vac) or [] if now - e["at"] <= WINDOW_S and e["at"] >= since]
        # a known-answer moment: the robot's map room and its learned position agree right now, and the position is
        # a live one, having moved in the last half minute (a frozen position agreeing with its own stale room
        # proves nothing, and must not mark down the sources that are right)
        m = [e for e in self.ev[vac] if e["src"] == "map" and e["at"] == now]
        p = [e for e in self.ev[vac] if e["src"] == "position" and e["at"] == now]
        live = vac in self.still and now - self.still[vac][1] <= LIVE_S and not self.doubted(vac)
        if m and p and m[0]["room"] == p[0]["room"] and live:
            self.grade(vac, m[0]["room"], now, skip=("map", "position"))

    def fuse(self, vac, now):
        """(room, confidence, top source, [evidence]) from the recent evidence, or (None, 0, None, [])"""
        score, top = Counter(), {}
        events = self.ev.get(vac) or []
        supported_rooms = {e["room"] for e in events if not e.get("corroborate_only")}
        # The robot's own word is one instrument read again and again: its newest reading replaces its older ones.
        # (Left to add up, a minute of "Hall" outweighed the first "Corridor" for twenty seconds, and the published
        # room trailed the robot through every doorway.)
        newest = {}
        for e in events:
            if e["kind"] in OWN and e["at"] >= newest.get(e["src"], (0, None))[0]:
                newest[e["src"]] = (e["at"], e["room"])
        # ... and a position newer than its last named one, at a spot with no room learned yet, says the robot has
        # moved on: the room its earlier positions named is no longer its reading
        fix = self.xy.get(vac)
        if fix and "position" in newest and fix[1] > newest["position"][0]:
            newest["position"] = (fix[1], None)
        for e in events:
            if e.get("corroborate_only") and e["room"] not in supported_rooms:
                continue
            if e["kind"] in OWN and newest[e["src"]][1] != e["room"]:
                continue
            w = self.rel(vac, e["src"], e["kind"]) * 0.5 ** ((now - e["at"]) / HALF_S)
            if e["kind"] in OWN and self.doubted(vac):
                w *= SUSPECT_WEIGHT
            score[e["room"]] += w
            if w > top.get(e["room"], (0, None))[0]:
                top[e["room"]] = (w, e["src"])
        if not score:
            return None, 0.0, None, []
        room, best = score.most_common(1)[0]
        ev = [{"src": e["src"], "room": e["room"], "age": int(now - e["at"]),
               "corroborate_only": bool(e.get("corroborate_only"))} for e in events][-12:]
        return room, round(best / sum(score.values()), 2), top[room][1], ev

    def explains(self, vac, room, now):
        out = {}
        for event in self.ev.get(vac) or []:
            if event["kind"] in ("map", "position", "person") or event["room"] != room:
                continue
            confidence = self.rel(vac, event["src"], event["kind"]) * 0.5 ** ((now - event["at"]) / HALF_S)
            current = out.get(event["src"])
            if current is None or event["at"] >= current["at"]:
                out[event["src"]] = {
                    "robot": vac, "at": int(event["at"]), "observed_at": int(event["at"]),
                    "valid_until": int(event["at"] + WINDOW_S), "confidence": round(confidence, 2),
                    "confidence_scale": "0..1", "room": room, "kind": event["kind"],
                    "independent_position": bool(event.get("independent_position")),
                    "position_source": event.get("position_source"),
                    "position_at": int(event["position_at"]) if event.get("position_at") else None,
                    "location_source": event.get("location_source"),
                }
        return out

    def anchor_model(self, vac, now):
        """The robot-map -> drawing fit from the rooms drawn in plan_rooms and the floor the robot has learned in each
        (outline_fit). Kept with the learned map, and redone every few hours or once the learned floor has grown by a
        twentieth. If the dock is drawn ("dock": [x, y]) and the robot has reported its position on it, `dock_error`
        is how far the fit puts the dock from where it is drawn: the fit never saw the dock, so that is an honest
        measure of how far off a drawn position may be."""
        rc = self.cfg.get(vac) or {}
        shapes = {room: shape_list(shape) for room, shape in (rc.get("plan_rooms") or {}).items()}
        shapes = {room: parts for room, parts in shapes.items() if parts}
        if not shapes:
            return None
        cells = {}
        for key, votes in (self.M.get(vac) or {}).items():
            if not votes:
                continue
            room = max(votes, key=votes.get)
            if room in shapes and votes[room] / sum(votes.values()) >= 0.6:      # a cell two rooms claim pins neither
                cx, cy = (int(v) for v in key.split(","))
                cells.setdefault(room, []).append(((cx + 0.5) * CELL, (cy + 0.5) * CELL))
        count = sum(len(points) for points in cells.values())
        kept = (self.M.get("_fit") or {}).get(vac)
        shape_key = json.dumps(rc.get("plan_rooms"), sort_keys=True)
        if vac not in self.anchor and kept and kept.get("shapes") == hash_text(shape_key):
            self.anchor[vac] = (kept["at"], kept["model"], kept["cells"])
        cached = self.anchor.get(vac)
        if not (cached and now - cached[0] < ANCHOR_REFIT_S) and not (
                cached and now - cached[0] < FIT_REFIT_S and abs(count - cached[2]) * 20 < max(cached[2], 1)):
            model = outline_fit_trimmed(cells, shapes)
            self.anchor[vac] = cached = (now, model, count)
            self.M.setdefault("_fit", {})[vac] = {"at": now, "model": model, "cells": count,
                                                   "shapes": hash_text(shape_key)}
            self.dirty = True
        model = cached[1]
        dock, at_dock = shape_xy(rc.get("dock")), (self.M.get("_dock") or {}).get(vac)
        if model and dock and at_dock:
            px = model["x"][0] * at_dock[0] + model["x"][1] * at_dock[1] + model["x"][2]
            py = model["y"][0] * at_dock[0] + model["y"][1] * at_dock[1] + model["y"][2]
            model = dict(model, dock_error=round(math.hypot(px - dock[0], py - dock[1]), 1))
        return model

    def plan_allowed(self, vac, room, x, y):
        """None when a drawing position that some sensor gave may be published, else why not: never off the floor
        (plan_floor), never outside the room the robot is in (plan_rooms, with a little slack for walls and doors)."""
        rc = self.cfg.get(vac) or {}
        floor = shape_points(rc.get("plan_floor") or [])
        if floor and shape_distance(floor, x, y) > 0:
            return "position is off the floor drawing"
        outlines = shape_list((rc.get("plan_rooms") or {}).get(room) or [])
        if outlines and shapes_distance(outlines, x, y) > float(rc.get("plan_margin", PLAN_MARGIN)):
            return "position is outside %s" % room
        return None

    def drawn_room(self, vac, x, y):
        """The room whose outline on the drawing holds this point (or is within the margin of it), or None."""
        rc = self.cfg.get(vac) or {}
        best = None
        for room, shape in (rc.get("plan_rooms") or {}).items():
            outlines = shape_list(shape)
            if outlines:
                d = shapes_distance(outlines, x, y)
                if best is None or d < best[0]:
                    best = (d, room)
        self.plan_inside[vac] = bool(best and best[0] == 0)
        return best[1] if best and best[0] <= float(rc.get("plan_margin", PLAN_MARGIN)) else None

    def plan_position(self, vac, room, now):
        """(x, y, source, at, model) on the drawing, or None with self.plan_why[vac] saying why not.
        self.plan_room[vac] is then the room the drawing itself puts that point in, which need not be the room the
        robot's own map names: its rooms are its own division of the floor, and the two do not agree everywhere."""
        self.plan_why[vac] = None
        self.plan_room[vac] = None
        direct = self.plan.get(vac)
        if direct and now - direct["at"] <= PLAN_TTL and direct["room"] == room \
                and not self.plan_allowed(vac, room, direct["x"], direct["y"]):
            self.plan_room[vac] = self.drawn_room(vac, direct["x"], direct["y"])
            return direct["x"], direct["y"], direct["source"], direct["at"], None
        xy = self.xy.get(vac)
        if not xy or now - xy[1] > POS_TTL:
            self.plan_why[vac] = "no fresh robot-map position"
            return None
        rc = self.cfg.get(vac) or {}
        model, source = self.anchor_model(vac, now), "room_outlines"
        if model and model["within"] < float(rc.get("plan_fit_min", FIT_MIN_WITHIN)):
            self.plan_why[vac] = "room outline fit too loose (%d%% of the learned floor falls in its own room)" % round(
                100 * model["within"])
            return None
        if not model:
            samples = (self.M.get("_plan_samples") or {}).get(vac) or []
            model, source = (affine(samples) if calibrated(samples) else None), "learned_transform"
            if not model:
                self.plan_why[vac] = "no calibrated fit yet"
                return None
            if model["rms"] > PLAN_MAX_RMS:
                self.plan_why[vac] = "sensor fit too loose (rms %s from %d samples)" % (model["rms"], model["samples"])
                return None
            xs, ys = [float(r["map_x"]) for r in samples], [float(r["map_y"]) for r in samples]
            if not (min(xs) <= xy[0][0] <= max(xs) and min(ys) <= xy[0][1] <= max(ys)):
                self.plan_why[vac] = "robot is outside the area the sensor fit was learned in"
                return None
        vector = [float(xy[0][0]), float(xy[0][1]), 1.0]
        px = sum(model["x"][i] * vector[i] for i in range(3))
        py = sum(model["y"][i] * vector[i] for i in range(3))
        if source == "room_outlines":
            floor = shape_points(rc.get("plan_floor") or [])
            why = "position is off the floor drawing" if floor and shape_distance(floor, px, py) > 0 else None
        else:
            why = self.plan_allowed(vac, room, px, py)
        if why:
            self.plan_why[vac] = why
            return None
        self.plan_room[vac] = self.drawn_room(vac, px, py)
        return px, py, source, xy[1], fit_summary(model)

    def corrections(self, now):
        """a person said where the robot really is (POST /api/robot_seen): the best answer there is"""
        q = self.g.get("LOCATOR_TRUTH") or []
        changed = False
        while q:
            t = q.pop(0)
            vac = t["vacuum"]
            if vac not in self.cfg:
                continue
            at = t.get("at", now)
            self.grade(vac, t["room"], at)
            xy = (self.xy.get(vac) or (None, 0))
            mark = self.still.get(vac)
            believed = self.believed.get(vac) or {}
            stayed = bool(mark and mark[1] <= at and xy[0] and now - xy[1] <= POS_TTL
                          and self.g["ha_get"](vac, self.tok).get("state") not in MOVING_STATES)
            # A position that stood still while the robot "cleaned" is not where the robot is: the person's word then
            # proves the POSITION wrong, and teaching that spot the room they named would be learning a falsehood.
            frozen = vac in self.suspect
            taught = None
            self.run_doubt[vac] = True              # whatever this run's levels read, they are not added to the habit
            if self.doubted(vac):
                pass
            elif xy[0] and abs(xy[1] - at) <= TRUTH_SLACK_S:
                taught = xy[0]
            elif stayed:                      # reported late, but the robot has not moved since before it was seen
                taught = mark[0]
            if taught:
                self.correct(vac, *taught, t["room"], believed.get("room"), at)
            self.add(vac, "person", "person", t["room"], now if stayed else at)
            # every correction is kept with what the locator believed: a miss is a training case, not an average
            row = {"t": round(at, 3), "reported_at": round(now, 3), "robot": vac, "said": t["room"], "by": t.get("by"),
                   "believed": believed.get("room"), "source": believed.get("source"),
                   "confidence": believed.get("confidence"), "believed_at": believed.get("at"),
                   "map_xy": list(xy[0]) if xy[0] else None, "robot_stayed_put": stayed,
                   "position_suspect": frozen, "taught": bool(taught),
                   "miss": believed.get("room") not in (None, "unknown", t["room"])}
            score = self.M.setdefault("_score", {}).setdefault(vac, {"corrections": 0, "misses": 0})
            score["corrections"] += 1
            score["misses"] += 1 if row["miss"] else 0
            if row["miss"] and frozen:
                score["frozen_position"] = score.get("frozen_position", 0) + 1
            score["last"] = row
            try:
                with self.corrections_path.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")
            except OSError as ex:
                print("locator correction write failed", ex, flush=True)
            changed = True
        return changed

    def motion(self, now):
        """Motion sensors as robot sightings: while this floor's autopilot is on a run (the floor was empty 20 minutes,
        and the autopilot pauses for a person), a room's motion sensor turning on is the robot passing. Its position
        then learns that room (1 vote: a motion sensor sees more than its own room), once the run is still going a
        minute later (a person would have paused it)."""
        changed = False
        for vac, rc in self.cfg.items():
            sensors, when = rc.get("motion") or {}, rc.get("motion_when")
            if not sensors or not when:
                continue
            running = self.g["ha_get"](when, self.tok).get("state") == "running"
            for ent, room in sensors.items():
                if ent in (rc.get("radars") or {}):
                    continue
                st = self.g["ha_get"](ent, self.tok).get("state")
                rising = st == "on" and self.mprev.get(ent) == "off"
                self.mprev[ent] = st
                if rising and running:
                    xy = self.position(vac, max_age=LOCATE_S)
                    if xy:
                        self.mwait.append({"vacuum": vac, "room": room, "xy": xy, "at": now, "when": when})
        keep = []
        for w in self.mwait:
            if now - w["at"] < MOTION_CONFIRM_S:
                keep.append(w)
            elif self.g["ha_get"](w["when"], self.tok).get("state") == "running":
                # one vote, and not proof: a motion sensor sees past its own doorway, and what it makes of a robot
                # has not been established
                self.learn(w["vacuum"], *w["xy"], w["room"])
                changed = True
        self.mwait = keep
        return changed

    def tick(self):
        now = time.time()
        changed = self.visual_sightings(now)
        changed = self.teach(now) or changed
        changed = self.motion(now) or changed
        changed = self.corrections(now) or changed
        for vac, rc in self.cfg.items():
            vs = self.g["ha_get"](vac, self.tok)
            st, since = vs.get("state"), epoch(vs)
            self.act[vac] = self.activity(vac, rc, vs)
            known = (self.M.get("_dock") or {}).get(vac)
            if st in DOCK_STATES and rc.get("dock") and (not known or now - known[2] >= DOCK_REREAD_S) \
                    and (vac not in self.dock_read or now - self.dock_read[vac] >= 3600):
                self.dock_read[vac] = now          # on its dock the robot's own position is the dock's place on its map
                at_dock = self.position(vac, max_age=0)    # never a fix from before it docked
                if at_dock:
                    self.M.setdefault("_dock", {})[vac] = [at_dock[0], at_dock[1], int(now)]
                    changed = True
                else:
                    self.dock_read.pop(vac, None)       # gated or failed: ask again on a later tick
            room_now = self.g["ha_get"](rc["room_sensor"], self.tok).get("state")
            if (self.room_since.get(vac) or (None, 0))[0] != room_now:
                self.room_since[vac] = (room_now, now)
            # The robot's room report and its position arrive separately and the room lags at a doorway, and at an
            # error it can flip: its room teaches the outline only once it has read the same for a while, while the
            # robot is really cleaning and its position is moving.
            settled = now - self.room_since[vac][1] >= ROOM_SETTLE_S and now - since >= ROOM_SETTLE_S \
                and not self.doubted(vac)
            if st == "cleaning" and room_now not in (None, "", "unknown", "unavailable") \
                    and settled and now - self.last.get(vac, 0) >= LEARN_S:
                xy = self.position(vac, max_age=5)          # the room report and the spot must be the same moment
                if xy:
                    self.last[vac] = now
                    self.learn(vac, *xy, room_now)
                    changed = True
            loc = self.locate(vac, rc, st, since, room_now, now)
            self.gather(vac, rc, st, room_now, now, since, loc)
            room, conf, src, ev = self.fuse(vac, now)
            if room and st not in DOCK_STATES:
                loc.update(fused_from=src, confidence=conf, evidence=ev)
                if room != loc["room"]:            # other evidence outweighs the robot's own reading: say so
                    loc.update(room=room, source="fused", why="", observed_at=now)
                    loc.pop("held_since", None)
                xy = self.xy.get(vac)
                # (never from a suspect position: whatever placed the robot then, it is not at that spot)
                if conf >= LEARN_CONF and xy and now - xy[1] <= LOCATE_S and src != "position" \
                        and not self.doubted(vac) \
                        and (src != "map" or settled) and now - self.learned.get(vac, 0) >= LEARN_S:
                    self.learned[vac] = now
                    self.learn(vac, *xy[0], room, proof=src != "map")
                    changed = True
            # Something other than the robot placed it while its own position stood frozen: that is the last real
            # sighting there will be once its motors stop (a stopped robot is invisible to the sensors that saw it
            # move), so it is carried until the position moves again or the robot is home, never dropped.
            if not self.doubted(vac) or st in DOCK_STATES:
                self.carry.pop(vac, None)
            elif loc.get("source") == "fused" and loc.get("fused_from") not in OWN + (None,):
                self.carry[vac] = (loc["room"], now, loc["fused_from"])
            elif vac in self.carry and st not in MOVING_STATES:
                held = self.carry[vac]
                loc.update(room=held[0], source="carried", observed_at=now, carried_from=held[2], carried_since=held[1],
                           confidence=min(loc.get("confidence") or 0.5, 0.5),
                           why=("%s; last placed in %s by %s %d min ago, before it stopped" % (
                               "its own position was contradicted" if vac in self.contra else
                               "its own position stopped moving %d min ago" % (
                                   (now - self.still[vac][1]) // 60 if vac in self.still else 0),
                               held[0], (self.contra.get(vac) or {}).get("label") or held[2], (now - held[1]) // 60)))
                loc.pop("held_since", None)
            if self.xy.get(vac) and now - self.xy[vac][1] <= POS_TTL:
                loc["xy"] = self.xy[vac][0]
                # The robot's own position may be exact, but the room read from it is our interpretation. Where
                # nothing independent has ever confirmed that interpretation it is not fully sure, and where a
                # person has contradicted it next door it is doubtful, however sure the robot sounds.
                if loc["room"] != "unknown" and loc.get("confidence") is not None \
                        and (loc.get("fused_from") or loc["source"]) in ("map", "position"):
                    proofs, disputed = self.standing(vac, *self.xy[vac][0], loc["room"])
                    loc.update(independent_confirmations=proofs, disputed=disputed)
                    cap = DISPUTED_CONF if disputed else UNCONFIRMED_CONF if not proofs else 1.0
                    loc["confidence"] = min(loc["confidence"], cap)
            # how long the robot's own position has stood still while it is out: a robot that says it is cleaning
            # but has not moved for minutes is stuck, or its position has stopped updating; either way its room and
            # position are no longer a live reading, and the published sensor says so
            if st in DOCK_STATES or not self.xy.get(vac):
                self.still.pop(vac, None)
                self.suspect.pop(vac, None)
            else:
                here, mark = self.xy[vac][0], self.still.get(vac)
                if not mark or math.hypot(here[0] - mark[0][0], here[1] - mark[0][1]) > STILL_MAP:
                    self.still[vac] = (here, self.xy[vac][1])
                loc["still_s"] = int(now - self.still[vac][1])
                loc["stalled"] = bool(st == "cleaning" and loc["still_s"] >= STALLED_S)
                # Once it has "cleaned" without moving, the reading stays suspect until the position moves again,
                # through any error or pause that follows: the robot may have driven on unseen and stopped elsewhere.
                if loc["stalled"]:
                    self.suspect[vac] = self.still[vac][1]
                elif self.suspect.get(vac) != self.still[vac][1]:
                    self.suspect.pop(vac, None)
                if vac in self.suspect:
                    loc["position_suspect"] = True
                    if loc.get("confidence") is not None:
                        loc["confidence"] = min(loc["confidence"], DISPUTED_CONF)
                    if loc["room"] != "unknown" and not loc.get("why"):
                        loc["why"] = "its own position has not moved for %d min, %s: stuck there, or the position " \
                                     "stopped updating and it is somewhere else" % (
                                         loc["still_s"] // 60, "while cleaning" if st == "cleaning" else
                                         "since before it stopped")
            clash = self.contra.get(vac) if st not in DOCK_STATES else None
            if clash:
                # a watched level contradicts where the robot says it is: its position is not a fact tonight
                words = "%s has read raised %d of the last %d times, which it did %d of %d times before with the " \
                        "robot there" % (clash["label"], clash["raised"], clash["of"], clash["usual"][0],
                                                clash["usual"][1])
                if clash["like"]:
                    words += "; it reads like that with the robot in " + " or ".join(clash["like"][:3])
                loc.update(position_suspect=True, contradicted_by=clash["by"], contradiction=words)
                if loc.get("confidence") is not None:
                    loc["confidence"] = min(loc["confidence"], DISPUTED_CONF)
                if loc.get("source") != "carried":
                    loc["why"] = "its own position has been in doubt since %s, when it said %s: %s" % (
                        datetime.fromtimestamp(clash["since"]).strftime("%H:%M"), clash["place"], words)
            final_room = loc["room"]
            loc["explains"] = dict(self.view_rows(vac, rc, final_room, now), **self.explains(vac, final_room, now)) \
                if final_room != "unknown" else {}
            plan = self.plan_position(vac, final_room, now) if final_room != "unknown" else None
            if clash and plan and plan[2] == "room_outlines":
                plan = None                         # a contradicted position is not drawn
                self.plan_why[vac] = "its own position is contradicted by " + clash["label"]
            dock = shape_xy(rc.get("dock"))
            if st in DOCK_STATES and dock:
                # on its dock it is where the dock is drawn; a quiet moment to keep the fit current, and to show it
                plan = (dock[0], dock[1], "dock", now, fit_summary(self.anchor_model(vac, now)))
                self.plan_room[vac] = self.drawn_room(vac, *dock)
            if plan:
                loc.update(plan_x=round(plan[0], 2), plan_y=round(plan[1], 2), plan_source=plan[2],
                           plan_at=plan[3], plan_model=plan[4], plan_room=self.plan_room.get(vac),
                           plan_inside=self.plan_inside.get(vac) if self.plan_room.get(vac) else None)
            elif final_room != "unknown":
                loc["plan_why"] = self.plan_why.get(vac)
            self.score(vac, st, loc, now)
            self.publish(vac, rc, loc, st, since, now)
        if changed or self.dirty:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.M))
            tmp.replace(self.path)
            self.dirty = False

    def score(self, vac, st, loc, now):
        """The scoreboard: for each outing, how long the robot was out and for what share of that time it was placed
        in a room at all, drawn on the plan, placed on its own word alone, placed by something else, carried, and
        doubted; which rooms; what contradicted it; and what people corrected. Kept with the map (`_runs`), the
        latest published as `last_run`: the plain measure of whether locating is getting better."""
        run = self.run.get(vac)
        tally = (self.M.get("_score") or {}).get(vac) or {}
        if st in DOCK_STATES:
            if run:
                self.run.pop(vac)
                if run["s"] >= 60:
                    share = lambda key: round(run[key] / run["s"], 2)
                    runs = self.M.setdefault("_runs", {}).setdefault(vac, [])
                    runs.append({"start": int(run["start"]), "end": int(run["last"]), "minutes": round(run["s"] / 60, 1),
                                 "placed": share("placed"), "drawn": share("drawn"), "own_word": share("own"),
                                 "by_others": share("others"), "carried": share("carried"), "doubted": share("doubted"),
                                 "rooms": {room: round(sec / 60, 1) for room, sec in sorted(run["rooms"].items())},
                                 "contradicted_by": run["by"],
                                 "corrections": tally.get("corrections", 0) - run["corrections"],
                                 "misses": tally.get("misses", 0) - run["misses"]})
                    del runs[:-RUNS_KEPT]
                    self.dirty = True
            return
        if not run:
            run = self.run[vac] = {"start": now, "last": now, "s": 0.0, "placed": 0.0, "drawn": 0.0, "own": 0.0,
                                   "others": 0.0, "carried": 0.0, "doubted": 0.0, "rooms": {}, "by": [],
                                   "corrections": tally.get("corrections", 0), "misses": tally.get("misses", 0)}
        dt = min(max(now - run["last"], 0.0), 60.0)       # a gap in the ticks is not time that was watched
        run["last"] = now
        run["s"] += dt
        room, source = loc.get("room"), loc.get("source")
        if room and room != "unknown":
            run["placed"] += dt
            run["rooms"][room] = run["rooms"].get(room, 0.0) + dt
            if source == "carried":
                run["carried"] += dt
            elif source in OWN or (source == "fused" and loc.get("fused_from") in OWN):
                run["own"] += dt
            else:
                run["others"] += dt
        if loc.get("plan_x") is not None:
            run["drawn"] += dt
        if loc.get("position_suspect"):
            run["doubted"] += dt
        if loc.get("contradicted_by") and loc["contradicted_by"] not in run["by"]:
            run["by"].append(loc["contradicted_by"])

    def in_view_of(self, vac, rc, now):
        """The watched levels that, by their own record, usually read raised with the robot in the block of its map
        it is in now: what a robot here is expected to set off, for whoever must tell a robot from a person."""
        xy = self.xy.get(vac)
        if not xy or now - xy[1] > POS_TTL or self.doubted(vac):
            return []
        block = (xy[0][0] // LEVEL_BLOCK, xy[0][1] // LEVEL_BLOCK)
        out = []
        for entity in rc.get("levels") or {}:
            up, seen = self.habit_at(vac, entity, block)
            if seen >= LEVEL_MIN_SEEN and (up + 1) / (seen + 2) >= 0.5:
                out.append({"entity": entity, "raised": up, "samples": seen})
        return out

    def view_rows(self, vac, rc, room, now):
        """Rows for `explains` from the robot's own POSITION and the record of what it sets off there, whatever room
        anything is named: a level may name the detector it stands for (`explains`: an entity, with a `kind`), and
        when that detector rose in the last minute while the moving robot was, within seconds of the rise, in a
        block where the level (or the detector itself, if it is watched as a level too) has a record of responding
        to the robot, the robot may account for the rise. `confidence` is the plain share of samples it has read
        raised there, nothing more. A radar looks through a doorway; the room next door is where this matters."""
        out = {}
        if self.doubted(vac):
            return out
        trail = [p_ for p_ in self.trail.get(vac) or [] if p_[2]]
        for level, spec in (rc.get("levels") or {}).items():
            detector = spec.get("explains") if isinstance(spec, dict) else None
            if not detector or not trail:
                continue
            seen_ = self.g["ha_get"](detector, self.tok)
            rose = epoch(seen_) if seen_.get("state") == "on" else None
            if not rose or not 0 <= now - rose <= WINDOW_S:
                continue
            at, xy, _ = min(trail, key=lambda p_: abs(p_[0] - rose))
            if abs(at - rose) > VIEW_POS_S:
                continue
            # the level's own record there, or the detector's if it is watched too: whichever has responded more
            block = (xy[0] // LEVEL_BLOCK, xy[1] // LEVEL_BLOCK)
            records = [r_ for r_ in (self.habit_at(vac, level, block), self.habit_at(vac, detector, block))
                       if r_[1] >= LEVEL_MIN_SEEN and r_[0] >= VIEW_MIN_UP]
            if not records:
                continue
            up, seen = max(records, key=lambda r_: r_[0] / r_[1])
            out[detector] = {
                "robot": vac, "at": int(rose), "observed_at": int(rose), "valid_until": int(rose + WINDOW_S),
                "confidence": round((up + 1) / (seen + 2), 2), "confidence_scale": "0..1", "room": room,
                "kind": spec.get("kind") or "radar", "independent_position": True,
                "position_source": "native_navigation", "position_at": int(at), "location_source": "position_habit",
            }
        return out

    def publish(self, vac, rc, loc, st, since, now=None):
        ent = rc.get("publish")
        if not ent:
            return
        now = now or time.time()
        cells = self.M.get(vac) or {}
        xy, seen = loc["xy"], loc["observed_at"]
        attrs = {"friendly_name": rc.get("name", vac.split(".")[1].replace("_", " ").title()) + " room (live)",
                 "icon": "mdi:robot-vacuum", "source": loc["source"], "why": loc["why"] or None,
                 "robot": st, "robot_changed": int(since) if since else None, "activity": self.act.get(vac),
                 "observed_at": int(seen) if seen else None, "expires_at": int(seen + POS_TTL) if seen else None,
                 "x": xy[0] if xy else None, "y": xy[1] if xy else None, "votes": loc["votes"],
                 "held_since": int(loc["held_since"]) if loc.get("held_since") else None,
                 "fused_from": loc.get("fused_from"), "confidence": loc.get("confidence"), "evidence": loc.get("evidence"),
                 "explain_schema": 1, "explains": loc.get("explains") or {},
                 "plan_x": loc.get("plan_x"), "plan_y": loc.get("plan_y"),
                 "plan_source": loc.get("plan_source"), "plan_at": int(loc["plan_at"]) if loc.get("plan_at") else None,
                 "plan_model": loc.get("plan_model"), "plan_why": loc.get("plan_why"),
                 "plan_room": loc.get("plan_room"), "plan_inside": loc.get("plan_inside"),
                 "still_s": loc.get("still_s"), "stalled": loc.get("stalled"),
                 "position_suspect": loc.get("position_suspect"),
                 "carried_from": loc.get("carried_from"), "carried_since": loc.get("carried_since"),
                 "contradicted_by": loc.get("contradicted_by"), "contradiction": loc.get("contradiction"),
                 "in_view_of": self.in_view_of(vac, rc, now) if st not in DOCK_STATES else [],
                 "last_run": (((self.M.get("_runs") or {}).get(vac) or [None])[-1]),
                 "runs_kept": len((self.M.get("_runs") or {}).get(vac) or []),
                 "independent_confirmations": loc.get("independent_confirmations"), "disputed": loc.get("disputed"),
                 "corrections": ((self.M.get("_score") or {}).get(vac) or {}).get("corrections", 0),
                 "correction_misses": ((self.M.get("_score") or {}).get(vac) or {}).get("misses", 0),
                 "correction_frozen_position": ((self.M.get("_score") or {}).get(vac) or {}).get("frozen_position", 0),
                 "reliability": {k: round((v[0] + 1) / (v[1] + 2), 2) for k, v in ((self.M.get("_rel") or {}).get(vac) or {}).items()},
                 "learned_cells": len(cells), "learned_points": sum(sum(c.values()) for c in cells.values())}
        sig = json.dumps([loc["room"], {k: v for k, v in attrs.items() if k not in STAMPS}], sort_keys=True, default=str)
        if sig == self.pub.get(vac) and now - self.pub_at.get(vac, 0) < HEARTBEAT_S:
            return
        attrs["published_at"] = int(now)
        try:
            self.g["ha_post_state"](ent, loc["room"], attrs, self.tok)
        except Exception as ex:  # noqa: BLE001
            print("locator publish failed", ex, flush=True)
            return
        self.pub[vac], self.pub_at[vac] = sig, now
        self.believed[vac] = {"room": loc["room"], "source": loc["source"], "confidence": loc.get("confidence"),
                              "at": int(now)}


def run(g):
    loc = Locator(g)
    while True:
        try:
            loc.tick()
        except Exception as ex:  # noqa: BLE001
            print("robot locator error", repr(ex), flush=True)
        time.sleep(5)
