"""Optional TLS listener for individually enrolled child phones."""
import hashlib
import io
import json
import re
import ssl
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


# Only child-owned operations. Never forward arbitrary Hub or inspector API requests.
FIELDS = {
    "start": "chore", "report": "chore feeling note ask delivered old_toy old_toy_name partial checklist",
    "claim": "chore release", "pause": "chore", "resume": "chore hold_id", "title": "title",
    "timer_pref": "on", "timer_done": "ref", "goal": "reward", "refund": "ref",
    "spend": "reward tv consent game_mode", "assist_request": "chore",
    "reward_consent_request": "reward tv", "packing_update": "progress kid_session",
    "awards_seen": "", "kid_note_seen": "ref", "ann_seen": "ids", "news_seen": "v",
    "kid_unlock": "pin", "kid_pin_change": "current_pin new_pin kid_session",
}


def scoped_action(path, body, kid):
    action = path.removeprefix("/api/")
    if path != "/api/" + action or action not in FIELDS or not isinstance(body, dict):
        return False
    body = dict(body)
    for field in ("with", "kid_sessions", "game_player"):
        if action == "spend" and field in body and not body[field]:
            del body[field]
    return body.get("kid") == kid and set(body) <= {"kid", *FIELDS[action].split()}


def start(path, base, kids_file, state_for_display, issue_session):
    config = json.loads(Path(path).read_text())
    root = Path(path).parent
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(root / "server.pem", root / "server.key")
    context.verify_mode = ssl.CERT_REQUIRED
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    devices = {}
    for kid, filename in config["devices"].items():
        if not re.fullmatch("[a-z]+", kid):
            raise ValueError("invalid child identifier")
        pem = (root / filename).read_text()
        context.load_verify_locations(cadata=pem)
        devices[hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest()] = kid

    class Phone(base):
        def setup(self):
            self.request.settimeout(10)
            self.request = context.wrap_socket(self.request, server_side=True)
            self.kid = devices[hashlib.sha256(self.request.getpeercert(binary_form=True)).digest()]
            super().setup()

        def display_client_ip(self):
            return "phone:" + self.kid

        def caller(self):
            return "phone"      # proved by its enrolled certificate; never a grown-up

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/kids":
                page = kids_file.read_text()
                anchor = "load().then(function(){VER=S.version;"
                if page.count(anchor) != 1:
                    return self.send(503, "Dashboard update required", "text/plain")
                # Leave the Hub asset untouched. The phone gets its profile from TLS enrollment.
                setup = """
                    LOCKED=true; LOCK_KID=%s; NO_CDN=true;
                    document.documentElement.classList.add('locked');
                    flushL=function(){_q=[]}; hubHeartbeat=function(){};
                    var originalOpen=openKid;
                    openKid=function(k,unlocked){if(k===LOCK_KID) return originalOpen(LOCK_KID,true)};
                    var originalLoad=load;
                    load=function(){return originalLoad().then(function(state){
                        if(!kid && state && state.config) openKid(LOCK_KID,true);
                        return state;
                    })};
                """ % json.dumps(self.kid)
                page = page.replace(anchor, setup + anchor)
                return self.send(200, page, "text/html; charset=utf-8")
            if path == "/api/state":
                return self.send(200, state_for_display(self.display_client_ip()))
            if path == "/us-map.json" or re.fullmatch(r"/api/chore_photo/[a-zA-Z0-9_-]+", path):
                return super().do_GET()
            self.send(404, {"error": "Unavailable on this device"})

        def do_POST(self):
            if self.headers.get("Origin") != config["origin"] or self.headers.get_content_type() != "application/json":
                return self.send(403, {"error": "Invalid app origin"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    raise ValueError
                body = json.loads(self.rfile.read(size))
            except (ValueError, UnicodeError):
                return self.send(400, {"error": "Invalid phone request"})
            if not scoped_action(self.path, body, self.kid):
                return self.send(403, {"error": "This action is unavailable on this phone"})
            if self.path == "/api/kid_pin_change" and not body.get("current_pin"):
                return self.send(403, {"error": "Enter your current chore PIN to change it"})
            if self.path == "/api/packing_update":
                body["kid_session"] = issue_session(self.kid, self.display_client_ip())
            raw = json.dumps(body).encode()
            # The device cannot supply proxy, HA identity or other internal request headers.
            self.headers = self.MessageClass()
            self.headers["Content-Length"] = str(len(raw))
            original = self.rfile
            try:
                self.rfile = io.BytesIO(raw)
                return super().do_POST()
            finally:
                self.rfile = original

    listener = ThreadingHTTPServer((config["bind"], config["port"]), Phone)
    threading.Thread(target=listener.serve_forever, name="phone-dashboard", daemon=True).start()
    return listener
