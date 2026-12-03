"""Export the made-up family as a static, read-only demo (no server needed to host it).

    python3 tools/export_demo.py OUT_DIR
    python3 tools/export_demo.py --state-file FILE     (only the state; the app uses this for house.json demo_state)

Writes OUT_DIR/index.html (redirects to the kids' screen), chore-kids.html, chore-inspect.html and `states`
(the demo family's state, as a visitor's demo copy). Serve the folder from any static web server and open
index.html. Times in the snapshot are shifted to "now" in the visitor's browser, so the afternoon stays live.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def clean_env(**more):
    """An environment that carries nothing of the house this is run from: no data folder, no Home Assistant
    address, no phone listener. The made-up family must be the only input to a demo."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")}
    return dict(keep, **more)


def state():
    """The made-up family's state as a visitor's demo copy (the attributes of the demo sensor)."""
    import demo
    with tempfile.TemporaryDirectory() as d:
        demo.seed(Path(d))
        port = free_port()
        house = json.loads((Path(d) / "house.json").read_text())
        house["port"] = port
        (Path(d) / "house.json").write_text(json.dumps(house))
        env = clean_env(CHORE_DATA=d, CHORE_DEMO="1", CHORE_PORT=str(port))
        srv = subprocess.Popen([sys.executable, str(REPO / "server.py")], env=env, cwd=str(REPO),
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            st = None
            for _ in range(60):
                try:
                    st = json.loads(urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port, timeout=2).read())
                    break
                except OSError:
                    time.sleep(0.5)
            if st is None:
                sys.exit("the demo server did not start")
        finally:
            srv.terminate()
            srv.wait(10)
    sys.path.insert(0, str(REPO))
    for k in [k for k in os.environ if k.startswith(("CHORE_", "HA_")) or k == "VACUUM_BUTTON_TOKEN_FILE"]:
        del os.environ[k]          # importing the app below must not open the data folder of a real house
    os.environ["CHORE_DATA"] = tempfile.mkdtemp()
    os.environ["CHORE_DEMO"] = "1"
    from server import demo_attrs
    attrs = demo_attrs(st)
    attrs["demo_now"] = time.time()
    return attrs


def main(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    attrs = state()
    (out / "states").write_text(json.dumps({"states": {"sensor.chore_demo_state": {"state": "demo", "attributes": attrs}}}))
    shutil.copy(REPO / "static" / "kids.html", out / "chore-kids.html")
    shutil.copy(REPO / "static" / "inspect.html", out / "chore-inspect.html")
    (out / "index.html").write_text('<!doctype html><meta charset="utf-8"><title>Chore Time demo</title>'
                                    '<meta http-equiv="refresh" content="0;url=chore-kids.html?sandbox=states">'
                                    '<a href="chore-kids.html?sandbox=states">Open the Chore Time demo</a>\n')
    print("wrote", out)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--state-file":   # only the state, for a running house's demo sensor
        Path(sys.argv[2]).write_text(json.dumps(state()))
        sys.exit(0)
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    main(sys.argv[1])
