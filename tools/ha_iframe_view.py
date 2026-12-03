"""Put a Chore Time page into a Home Assistant dashboard as a full-panel iframe view, or refresh its ?v= cache-buster.

  uv run --with websockets tools/ha_iframe_view.py --page /local/chore-inspect.html --view chores --title Chores \
      [--dashboard lovelace] [--after home] [--icon mdi:broom] [--users <ha-user-id> ...] [--version N]

Re-running with a new --version is how you make tablets and phones pick up a new copy of the page.

--page must be an address that means the same thing wherever the dashboard is opened: it starts with / (as in
/local/...) or with http. A bare "chore-inspect.html" is resolved by the browser against the dashboard's own address,
and Home Assistant answers that with its whole app, which then shows up small inside the tab. So a bare name is
refused, the page is fetched before anything is saved (it must answer 200 with a page that is not the Home Assistant
app), and after saving the tab's address is read back and fetched the way a browser would resolve it.

  uv run --with websockets tools/ha_iframe_view.py --audit      # check every framed page on every dashboard
"""
import argparse
import asyncio
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def page_address_problem(page):
    """Why this --page cannot be used as given, or None."""
    if not str(page or "").startswith(("/", "http://", "https://")):
        return ("--page must start with / (for example /local/%s) or with http: a bare name is looked up next to "
                "the dashboard, where Home Assistant serves its own app" % str(page).lstrip("./"))
    return None


def fetch(url):
    """-> (status, content type, text) of a GET; never raises for an HTTP error status."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "chore-time-tools"}),
                                    timeout=15) as r:
            return r.status, r.headers.get("Content-Type") or "", r.read(400000).decode("utf-8", "replace")
    except urllib.error.HTTPError as ex:
        return ex.code, "", ""
    except (urllib.error.URLError, OSError) as ex:
        return 0, "", str(ex)


def frame_problem(base, dashboard, view, url, get=fetch):
    """What is wrong with the page a browser would load for this iframe url on this dashboard view, or None.
    The url is resolved the way a browser does it: against the address of the view it sits on."""
    where = "%s/%s/%s" % (base.rstrip("/"), dashboard or "lovelace", view or "0")
    full = urllib.parse.urljoin(where, url)
    if urllib.parse.urlsplit(full).netloc != urllib.parse.urlsplit(base).netloc:
        return None          # somebody else's page: not ours to judge
    status, kind, text = get(full)
    if status != 200:
        return "%s answers %s" % (full, status or "nothing (%s)" % text[:80])
    if "html" not in kind.lower():
        return "%s is %s, not a page" % (full, kind or "of no stated type")
    if "<home-assistant" in text:
        return "%s is the Home Assistant app itself, not a page of yours" % full
    return None


def frames(cfg):
    """[(view path, url)] for every iframe card in a dashboard config."""
    out = []

    def walk(node, view):
        if isinstance(node, dict):
            if node.get("type") == "iframe" and node.get("url"):
                out.append((view, node["url"]))
            for value in node.values():
                walk(value, view)
        elif isinstance(node, list):
            for value in node:
                walk(value, view)
    for i, v in enumerate((cfg or {}).get("views") or []):
        walk(v, v.get("path") or str(i))
    return out


def main_cli():
    from _house import HOUSE, ha_session
    ap = argparse.ArgumentParser()
    ap.add_argument("--page")
    ap.add_argument("--view", help="view path, e.g. chores")
    ap.add_argument("--title")
    ap.add_argument("--dashboard", default=None, help="dashboard url_path; default = the main Overview")
    ap.add_argument("--after", help="insert after this view path (new views only)")
    ap.add_argument("--icon", default="mdi:broom")
    ap.add_argument("--users", nargs="*", help="only these HA user ids see it")
    ap.add_argument("--version", default="1")
    ap.add_argument("--query", help="extra iframe query, e.g. packing_test=1&cb=abc123")
    ap.add_argument("--audit", action="store_true", help="change nothing: check every framed page on every dashboard")
    a = ap.parse_args()
    base = HOUSE["home_assistant"]["url"].rstrip("/")

    async def audit(call):
        boards = [None] + [d["url_path"] for d in (await call({"type": "lovelace/dashboards/list"}))["result"]]
        bad = 0
        for board in boards:
            got = await call({"type": "lovelace/config", **({"url_path": board} if board else {})})
            for view, url in frames(got.get("result")):
                wrong = frame_problem(base, board, view, url)
                bad += bool(wrong)
                print("%-4s %s / %s: %s%s" % ("BAD" if wrong else "ok", board or "(main)", view, url,
                                              "\n       " + wrong if wrong else ""))
        return bad

    async def main(call):
        sel = {"url_path": a.dashboard} if a.dashboard else {}
        url = f"{a.page}?v={a.version}" + (("&" + a.query.lstrip("?&")) if a.query else "")
        wrong = frame_problem(base, a.dashboard, a.view, url)
        if wrong:
            raise SystemExit("not saved: " + wrong)
        cfg = (await call({"type": "lovelace/config", **sel}))["result"]
        view = next((v for v in cfg["views"] if v.get("path") == a.view), None)
        if view:
            view["cards"] = [{"type": "iframe", "url": url, "aspect_ratio": "230%"}]
        else:
            view = {"title": a.title or a.view.title(), "path": a.view, "icon": a.icon, "type": "panel",
                    "cards": [{"type": "iframe", "url": url, "aspect_ratio": "230%"}]}
            idx = next((i + 1 for i, v in enumerate(cfg["views"]) if v.get("path") == a.after), len(cfg["views"]))
            cfg["views"].insert(idx, view)
        if a.users:
            view["visible"] = [{"user": u} for u in a.users]
        r = await call({"type": "lovelace/config/save", "config": cfg, **sel})
        print("saved" if r.get("success") else r, url)
        # read it back and load it the way the tab will: what was saved is what counts, not what was meant
        saved = (await call({"type": "lovelace/config", **sel}))["result"]
        mine = [u for v, u in frames(saved) if v == a.view]
        wrong = "the view has no framed page after saving" if not mine else frame_problem(base, a.dashboard, a.view, mine[0])
        if wrong:
            raise SystemExit("SAVED BUT BROKEN: " + wrong)
        print("checked: the tab loads", urllib.parse.urljoin(base + "/", mine[0]))
        return 0

    if a.audit:
        raise SystemExit(1 if asyncio.run(ha_session(audit)) else 0)
    if not a.page or not a.view:
        ap.error("--page and --view are needed (or --audit)")
    wrong = page_address_problem(a.page)
    if wrong:
        raise SystemExit(wrong)
    asyncio.run(ha_session(main))


if __name__ == "__main__":
    main_cli()
