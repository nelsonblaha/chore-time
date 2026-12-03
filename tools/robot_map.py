#!/usr/bin/env python3
"""Look at, and tidy, what the robot locator has learned.

    python3 tools/robot_map.py DATA_DIR [vacuum entity]            a text picture and a table of the learned rooms
    python3 tools/robot_map.py DATA_DIR vacuum.x --drop-strays     also remove isolated, barely voted cells

DATA_DIR holds robot_map.json. Stop the service before --drop-strays: it keeps the map in memory and rewrites it.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import locator  # noqa: E402


def table(cells):
    rooms = {}
    for key, votes in cells.items():
        if votes:
            x, y = (int(v) for v in key.split(","))
            rooms.setdefault(max(votes, key=votes.get), []).append((x, y, len(votes) > 1))
    lines = ["%-20s %5s %7s  %-13s %-13s %s" % ("room", "cells", "shared", "x middle 80%", "y middle 80%", "x, y full")]
    for room, pts in sorted(rooms.items()):
        xs, ys = sorted(p[0] for p in pts), sorted(p[1] for p in pts)
        lo, hi = len(pts) // 10, len(pts) - 1 - len(pts) // 10
        lines.append("%-20s %5d %7d  %-13s %-13s %d-%d, %d-%d" % (
            room, len(pts), sum(p[2] for p in pts), "%d-%d" % (xs[lo], xs[hi]), "%d-%d" % (ys[lo], ys[hi]),
            xs[0], xs[-1], ys[0], ys[-1]))
    return "\n".join(lines)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    path = Path(argv[1]) / "robot_map.json"
    data = json.loads(path.read_text())
    robots = [k for k in data if not k.startswith("_")]
    for vac in ([argv[2]] if len(argv) > 2 and not argv[2].startswith("--") else robots):
        cells = data.get(vac) or {}
        strays = locator.stray_cells(cells)
        if "--drop-strays" in argv:
            for key in strays:
                cells.pop(key, None)
        text, letters = locator.picture(cells)
        print("== %s: %d cells, %d stray%s" % (vac, len(cells), len(strays),
                                              " (dropped)" if "--drop-strays" in argv else ""))
        print("   " + "  ".join("%s=%s" % (letter, room) for room, letter in sorted(letters.items())))
        print(text)
        print(table(cells))
    if "--drop-strays" in argv:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
