"""Dashboard pages and API, ported from the Node demo server (server.mjs and
domain.mjs in code4app) so that Flask is the single backend.

Signed-in only:  GET /, GET /api/bootstrap, POST /api/dispatches,
                 POST /api/dispatches/<id>/complete
Sensor ingestion (unchanged auth: Authorization: Bearer $BINWISE_INGEST_TOKEN):
                 POST /api/readings
Demo bins and dispatches are still kept in .local/demo-state.json, as before.
"""
import copy
import hmac
import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, abort, current_app, jsonify, request, send_from_directory

from auth import (FRONTEND_DIR, api_login_required, current_user, json_error,
                  page_login_required, public_user, require_csrf, send_page)

bp = Blueprint("dashboard", __name__)

DATA_DIR = Path(__file__).resolve().parent / ".local"
STATE_FILE = DATA_DIR / "demo-state.json"

PICKUP_THRESHOLD = 80
STALE_AFTER = timedelta(minutes=30)
CREWS = ["Demo crew A", "Demo crew B"]

# Public, non-sensitive static files (same list the Node server exposed,
# plus the sign-in pages' script and stylesheet).
PUBLIC_FILES = {
    "/styles.css": "styles.css",
    "/app.js": "app.js",
    "/maps.js": "maps.js",
    "/api-client.js": "api-client.js",
    "/auth.js": "auth.js",
    "/auth.css": "auth.css",
    "/assets/favicon.svg": "assets/favicon.svg",
    "/assets/Manrope.ttf": "assets/Manrope.ttf",
    "/design/neighborhood.svg": "design/neighborhood.svg",
}

# --------------------------------------------------------------------------
# domain.mjs
# --------------------------------------------------------------------------


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    """Same format as JavaScript's Date.prototype.toISOString()."""
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (dt.microsecond // 1000)


def parse_iso(value):
    try:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else None


def demo_bins(now=None):
    now = now or utcnow()
    rows = [
        ["Strijpsestraat", 94, 2, 21, 28], ["Sint Trudoplein", 42, 4, 13, 58],
        ["Glaslaan", 64, 120, 77, 35], ["Philitelaan", 88, 2, 44, 61],
        ["Kastanjelaan", None, None, 33, 84], ["Schootsestraat", 31, 8, 9, 79],
        ["Leidingstraat", 58, 6, 54, 27], ["Klokgebouw", 71, 3, 85, 18],
        ["Torenallee", 82, 2, 64, 19], ["Ketelhuisplein", 41, 5, 74, 78],
        ["Beukenlaan", 22, 9, 90, 57], ["Essenstraat", 86, 5, 56, 85],
    ]
    bins = []
    for i, (location, fill, minutes, x, y) in enumerate(rows):
        bins.append({
            "id": "BIN-%03d" % (i + 1), "location": location, "fill": fill,
            "observedAt": None if minutes is None else iso(now - timedelta(minutes=minutes)),
            "x": x, "y": y, "lat": 51.444 + (100 - y) * 0.00006, "lng": 5.447 + x * 0.00009,
            "wasteType": "Mixed waste" if i % 3 == 0 else "Paper" if i % 3 == 1 else "Packaging",
            "source": "demo", "collection": "assigned" if i == 11 else "none",
            "dispatchId": "DSP-DEMO-001" if i == 11 else None,
        })
    return bins


def status_of(b, now=None):
    now = now or utcnow()
    if b.get("observedAt") is None or b.get("fill") is None:
        return "missing"
    observed = parse_iso(b["observedAt"])
    if observed is None or now - observed > STALE_AFTER:
        return "stale"
    if b.get("collection") == "assigned":
        return "assigned"
    if b.get("collection") == "collected":
        return "collected"
    return "ready" if b["fill"] >= PICKUP_THRESHOLD else "monitoring"


class BadRequest(Exception):
    pass


ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T.*(?:Z|[+-]\d{2}:\d{2})$")


def validate_reading(data, bins, now=None):
    now = now or utcnow()
    if not isinstance(data, dict):
        raise BadRequest("A reading object is required.")
    b = next((b for b in bins if b["id"] == data.get("binId")), None)
    if b is None:
        raise BadRequest("Unknown bin ID. Register the bin before ingestion.")
    fill = data.get("fillPercent")
    if isinstance(fill, bool) or not isinstance(fill, (int, float)) or fill != fill \
            or fill in (float("inf"), float("-inf")) or fill < 0 or fill > 100:
        raise BadRequest("fillPercent must be a number from 0 to 100.")
    observed = data.get("observedAt")
    if not isinstance(observed, str) or not ISO_RE.match(observed):
        raise BadRequest("observedAt must include an ISO date and timezone.")
    time = parse_iso(observed)
    if time is None or time > now + timedelta(minutes=1) or time < now - timedelta(days=7):
        raise BadRequest("Reading timestamp must be within the last 7 days and not in the future.")
    previous = parse_iso(b["observedAt"]) if b.get("observedAt") else None
    if previous is not None and time <= previous:
        raise BadRequest("Reading must be newer than the stored reading.")
    return b, time


# --------------------------------------------------------------------------
# State persistence (server.mjs)
# --------------------------------------------------------------------------

_lock = threading.Lock()
_state = None


def _initial_state():
    return {"bins": demo_bins(), "dispatches": [{
        "id": "DSP-DEMO-001", "binIds": ["BIN-012"], "crew": CREWS[0],
        "createdAt": iso(utcnow()), "status": "assigned"}]}


def _load():
    global _state
    if _state is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            _state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            _state = _initial_state()
    return _state


def mutate(fn):
    """Apply fn to a copy of the state, persist it atomically, then swap it in."""
    global _state
    with _lock:
        draft = copy.deepcopy(_load())
        result = fn(draft)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(draft, indent=2), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
        _state = draft
        return result


def payload():
    with _lock:
        state = copy.deepcopy(_load())
    user = current_user()
    return {
        "mode": "demo",
        "bins": [dict(b, status=status_of(b)) for b in state["bins"]],
        "dispatches": state["dispatches"], "crews": CREWS,
        "threshold": PICKUP_THRESHOLD,
        "staleAfterMinutes": int(STALE_AFTER.total_seconds() // 60),
        "serverTime": iso(utcnow()),
        "csrfToken": user["csrf_token"],
        "user": public_user(user),
    }


def _small_json():
    if request.content_length is not None and request.content_length > 16384:
        raise BadRequest("Request body too large.")
    data = request.get_json(silent=True, force=True)
    if data is None:
        raise BadRequest("Invalid JSON.")
    return data


@bp.errorhandler(BadRequest)
def _bad_request(error):
    return json_error(400, str(error))


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@bp.get("/")
@bp.get("/index.html")
@page_login_required
def index():
    return send_page("index.html")


@bp.get("/<path:filename>")
def public_file(filename):
    relative = PUBLIC_FILES.get("/" + filename)
    if relative is None or not (FRONTEND_DIR / relative).is_file():
        abort(404)
    response = send_from_directory(FRONTEND_DIR, relative)
    response.headers["Cache-Control"] = "no-cache"
    return response


@bp.get("/api/bootstrap")
@api_login_required
def bootstrap():
    return jsonify(payload())


@bp.post("/api/dispatches")
@api_login_required
def create_dispatch():
    failure = require_csrf()
    if failure:
        return failure
    data = _small_json()

    def apply(draft):
        bin_ids = data.get("binIds") if isinstance(data, dict) else None
        if (not isinstance(bin_ids, list) or not bin_ids or len(bin_ids) > 12
                or not all(isinstance(i, str) for i in bin_ids) or len(set(bin_ids)) != len(bin_ids)):
            raise BadRequest("Choose one or more distinct bins.")
        if data.get("crew") not in CREWS:
            raise BadRequest("Choose a demo crew.")
        chosen = [next((b for b in draft["bins"] if b["id"] == i), None) for i in bin_ids]
        if any(b is None or status_of(b) != "ready" for b in chosen):
            raise BadRequest("Only fresh, unassigned bins at or above 80% can be dispatched. Refresh the queue.")
        dispatch = {"id": "DSP-" + uuid.uuid4().hex[:8].upper(), "binIds": bin_ids,
                    "crew": data["crew"], "status": "assigned", "createdAt": iso(utcnow())}
        draft["dispatches"].append(dispatch)
        for b in chosen:
            b["collection"] = "assigned"
            b["dispatchId"] = dispatch["id"]

    mutate(apply)
    return jsonify(payload()), 201


@bp.post("/api/dispatches/<dispatch_id>/complete")
@api_login_required
def complete_dispatch(dispatch_id):
    failure = require_csrf()
    if failure:
        return failure
    if not re.fullmatch(r"[A-Z0-9-]+", dispatch_id):
        abort(404)

    def apply(draft):
        d = next((d for d in draft["dispatches"] if d["id"] == dispatch_id), None)
        if d is None or d["status"] != "assigned":
            raise BadRequest("Active dispatch not found.")
        d["status"] = "completed"
        d["completedAt"] = iso(utcnow())
        for b in draft["bins"]:
            if b.get("dispatchId") == d["id"]:
                b["collection"] = "collected"
                b["collectedAt"] = d["completedAt"]

    mutate(apply)
    return jsonify(payload())


@bp.post("/api/readings")
def ingest_reading():
    """Sensor ingestion. Machine-to-machine: authenticated by the ingest
    token, not by a user session (unchanged from the Node server)."""
    token = os.environ.get("BINWISE_INGEST_TOKEN")
    if not token:
        return json_error(503, "Sensor ingestion is disabled. This is a demo workspace.")
    supplied = request.headers.get("Authorization", "").encode()
    if not hmac.compare_digest(supplied, ("Bearer " + token).encode()):
        return json_error(401, "Valid ingestion credentials required.")
    data = _small_json()

    def apply(draft):
        b, time = validate_reading(data, draft["bins"])
        b["fill"] = data["fillPercent"]
        b["observedAt"] = iso(time)
        b["source"] = "sensor-test"
        collected_at = parse_iso(b.get("collectedAt") or "")
        if b.get("collection") == "collected" and collected_at and time > collected_at:
            b["collection"] = "none"
            b["dispatchId"] = None

    mutate(apply)
    return jsonify({"accepted": True})
