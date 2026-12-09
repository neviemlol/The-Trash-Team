"""Dashboard pages and API, ported from the Node demo server (server.mjs and
domain.mjs in code4app) so that Flask is the single backend.

Signed-in only:  GET /, GET /api/bootstrap, POST /api/dispatches,
                 POST /api/dispatches/<id>/complete
Sensor ingestion (unchanged auth: Authorization: Bearer $BINWISE_INGEST_TOKEN):
                 POST /api/readings
Demo bins and dispatches are kept in .local/demo-state-v2.json. The live
sensor bin (REAL_BIN) is shown alongside them; its fill level and reading time
come from PostgreSQL (bins / measurements), written by POST /api/real_bin.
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

from db import get_db_connection
from auth import (FRONTEND_DIR, api_login_required, current_user, json_error,
                  page_login_required, public_user, require_csrf, send_page)

bp = Blueprint("dashboard", __name__)

DATA_DIR = Path(__file__).resolve().parent / ".local"
# v2: bins moved to the Rachelsmolen map. The old demo-state.json is left untouched.
STATE_FILE = DATA_DIR / "demo-state-v2.json"

# Area drawn in frontend/design/neighborhood.svg (OpenStreetMap data, (c)
# OpenStreetMap contributors). Pins are placed by projecting lat/lng into it.
MAP_BOUNDS = {"south": 51.449085, "west": 5.472308, "north": 51.453469, "east": 5.486723}

# The physical sensor bin. Its readings arrive at POST /api/real_bin and are
# stored under bins.simulated_bin_id = REAL_BIN["simulated_bin_id"]. That id is
# kept outside the simulator's range (it numbers its bins 1, 2, 3, ...) so the
# two never write to the same row; /api/send rejects it.
REAL_BIN = {
    "id": "BIN-R10",
    "simulated_bin_id": int(os.environ.get("REAL_BIN_DB_ID", "1000")),
    "location": os.environ.get("REAL_BIN_NAME", "Fontys R10, Rachelsmolen"),
    "lat": float(os.environ.get("REAL_BIN_LAT", "51.451276788187926")),
    "lng": float(os.environ.get("REAL_BIN_LNG", "5.479515192692792")),
}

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


def map_position(lat, lng):
    """Percent position (x from the left, y from the top) of lat/lng on the map."""
    b = MAP_BOUNDS
    x = (lng - b["west"]) / (b["east"] - b["west"]) * 100
    y = (b["north"] - lat) / (b["north"] - b["south"]) * 100
    return round(min(max(x, 0.0), 100.0), 2), round(min(max(y, 0.0), 100.0), 2)


def real_bin_entry():
    x, y = map_position(REAL_BIN["lat"], REAL_BIN["lng"])
    return {
        "id": REAL_BIN["id"], "location": REAL_BIN["location"], "fill": None, "observedAt": None,
        "x": x, "y": y, "lat": REAL_BIN["lat"], "lng": REAL_BIN["lng"],
        "wasteType": "Mixed waste", "source": "sensor", "collection": "none", "dispatchId": None,
    }


def demo_bins(now=None):
    now = now or utcnow()
    # Illustrative bins on real streets around the Rachelsmolen campus.
    rows = [
        ["Onze Lieve Vrouwestraat", 94, 2, 51.452677, 5.483280],
        ["John F. Kennedylaan", 42, 4, 51.450141, 5.483184],
        ["Pastoriestraat", 64, 120, 51.452818, 5.476152],
        ["Rachelsmolen", 88, 2, 51.451012, 5.478379],
        ["Veldmaarschalk Montgomerylaan", None, None, 51.451943, 5.477703],
        ["Loondermolen", 31, 8, 51.450238, 5.479139],
        ["Looierstraat", 58, 6, 51.451225, 5.476357],
        ["Verwerstraat", 71, 3, 51.450411, 5.473459],
        ["Opwettensemolen", 82, 2, 51.449980, 5.477980],
        ["Venbergsemolen", 41, 5, 51.449787, 5.481994],
        ["Bakkerstraat", 22, 9, 51.451485, 5.475040],
        ["Visserstraat", 86, 5, 51.450367, 5.475123],
    ]
    bins = []
    for i, (location, fill, minutes, lat, lng) in enumerate(rows):
        x, y = map_position(lat, lng)
        bins.append({
            "id": "BIN-%03d" % (i + 1), "location": location, "fill": fill,
            "observedAt": None if minutes is None else iso(now - timedelta(minutes=minutes)),
            # Demo readings stay this many minutes old (see with_demo_ages), so
            # the demo doesn't go stale 30 minutes after the state file is made.
            "ageMinutes": minutes,
            "x": x, "y": y, "lat": lat, "lng": lng,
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
    return {"bins": [real_bin_entry()] + demo_bins(), "dispatches": [{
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
        defaults = {b["id"]: b for b in demo_bins()}
        for b in _state["bins"]:
            if b.get("source") == "demo" and "ageMinutes" not in b and b["id"] in defaults:
                b["ageMinutes"] = defaults[b["id"]]["ageMinutes"]
        # Keep the sensor bin's name and position in step with REAL_BIN.
        entry = next((b for b in _state["bins"] if b["id"] == REAL_BIN["id"]), None)
        fresh = real_bin_entry()
        if entry is None:
            _state["bins"].insert(0, fresh)
        else:
            entry.update({k: fresh[k] for k in ("location", "x", "y", "lat", "lng", "source")})
    return _state


_live_warning_logged = False


def with_demo_ages(bins, now=None):
    """Give demo readings a reading time relative to now."""
    now = now or utcnow()
    for b in bins:
        if b.get("source") == "demo" and "ageMinutes" in b:
            age = b["ageMinutes"]
            b["observedAt"] = None if age is None else iso(now - timedelta(minutes=age))
    return bins


def current_bins(bins):
    """Bins as shown: demo ages applied, live sensor reading merged in."""
    return with_live_readings(with_demo_ages(bins))


def with_live_readings(bins):
    """Fill the sensor bin's fill level and reading time from PostgreSQL.
    If the database has no reading (or lacks the bins columns), the bin
    keeps whatever it had, which shows as "No reading"."""
    global _live_warning_logged
    target = next((b for b in bins if b["id"] == REAL_BIN["id"]), None)
    if target is None:
        return bins
    connection = None
    try:
        connection = get_db_connection()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT b.capacity,
                       (SELECT max(m.measured_at) FROM measurements m WHERE m.bin_id = b.bin_id)
                           AT TIME ZONE current_setting('TimeZone'),
                       b.status
                  FROM bins b
                 WHERE b.simulated_bin_id = %s
                """,
                (REAL_BIN["simulated_bin_id"],),
            )
            row = cursor.fetchone()
        if row and row[2] == "sensor_error":
            # The sensor sent -1: show "No reading" until a valid reading arrives.
            target["fill"] = None
            target["sensorError"] = True
            target["observedAt"] = iso(row[1]) if row[1] is not None else None
        elif row and row[1] is not None:
            target["fill"] = row[0]
            target["observedAt"] = iso(row[1])
            # A reading newer than the confirmed collection ends "collected",
            # as POST /api/readings does for other bins.
            collected_at = parse_iso(target.get("collectedAt") or "")
            if target.get("collection") == "collected" and collected_at and row[1] > collected_at:
                target["collection"] = "none"
                target["dispatchId"] = None
    except Exception:
        if not _live_warning_logged:
            current_app.logger.warning("Live sensor bin reading unavailable", exc_info=True)
            _live_warning_logged = True
    finally:
        if connection is not None:
            connection.close()
    return bins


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
    current_bins(state["bins"])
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
        # Only collectors plan collections; residents see the dashboard read-only.
        "canDispatch": user["role"] == "collector",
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


def require_collector():
    if current_user()["role"] != "collector":
        return json_error(403, "Only collector accounts can dispatch crews or confirm collections.")
    return None


@bp.get("/api/bootstrap")
@api_login_required
def bootstrap():
    return jsonify(payload())


@bp.post("/api/dispatches")
@api_login_required
def create_dispatch():
    failure = require_csrf() or require_collector()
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
        live = {b["id"]: b for b in current_bins(copy.deepcopy(draft["bins"]))}
        chosen = [next((b for b in draft["bins"] if b["id"] == i), None) for i in bin_ids]
        if any(b is None or status_of(live[b["id"]]) != "ready" for b in chosen):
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
    failure = require_csrf() or require_collector()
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
