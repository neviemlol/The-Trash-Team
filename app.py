from flask import Flask, jsonify, request
from db import get_db_connection
from psycopg2.extras import RealDictCursor
import hmac
import os

import argon2
import psycopg2
import psycopg2.errors
import random
from datetime import datetime
from werkzeug.middleware.proxy_fix import ProxyFix

import auth
import dashboard

app = Flask(__name__)

# Behind a reverse proxy, set TRUST_PROXY_HOPS=1 so rate limiting sees the
# real client IP and secure cookies detect HTTPS.
_proxy_hops = int(os.environ.get("TRUST_PROXY_HOPS", "0"))
if _proxy_hops:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=_proxy_hops, x_proto=_proxy_hops, x_host=_proxy_hops)

# Sign-in/registration pages + API, and the dashboard (served from ./frontend).
app.register_blueprint(auth.bp)
app.register_blueprint(dashboard.bp)


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    )
    if request.path.startswith("/api/auth/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def require_ingest_key():
    """Bin data from machines (simulator, sensor bin) must carry the shared
    ingestion key: "Authorization: Bearer <BINWISE_INGEST_TOKEN>".
    Returns an error response, or None when the key is valid."""
    token = os.environ.get("BINWISE_INGEST_TOKEN")
    if not token:
        app.logger.error("BINWISE_INGEST_TOKEN is not set; bin ingestion is disabled")
        return jsonify({
            "success": False,
            "message": "Bin ingestion is not configured on the server."
        }), 503
    supplied = request.headers.get("Authorization", "").encode()
    if not hmac.compare_digest(supplied, ("Bearer " + token).encode()):
        return jsonify({
            "success": False,
            "message": "Valid ingestion credentials required."
        }), 401
    return None


def _collection_time(value):
    """The simulator sends "" before a bin's first collection and
    [hour, minute] afterwards; only a real ISO timestamp is stored."""
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


# Health check (was "/", which is now the dashboard / login redirect).
@app.route("/api/health")
def test():
    return jsonify({
        "succes":True
    }),200

@app.route("/api/bin_data/",methods = ["POST"])
def upload_sim_data():

    denied = require_ingest_key()
    if denied:
        return denied

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({
            "succes": False,
            "message": "invalid request data"
            }), 400

    for bin_id,bin_items in data.items():

        print("Bin ID:", bin_id)
        print("Bin data:",bin_items)

    return jsonify({
        "succes":True
        }), 200

@app.route("/api/db_test",methods = ["GET"])
def db_test():
    connection = None

    try:
        connection = get_db_connection()
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 AS result")
            result = cursor.fetchone()

        return jsonify({
            "success": True,
            "message": "Flask connected to database",
            "database_test": result[0]
        })
    except Exception:
        app.logger.exception("Database connection test failed")

        return jsonify({
            "success": False,
            "message": "Database connection failed. Check the Flask terminal."
        }), 503

    finally:
        if connection is not None:
            connection.close()
            
@app.route("/api/send",methods = ["POST"])
def send_data():
    denied = require_ingest_key()
    if denied:
        return denied

    connection = None
    data = request.get_json(silent=True)
    
    if not isinstance(data, dict):
        return jsonify({
            "succes": False,
            "message":"invalid request data"
            }), 400

    # Simulated bin ids must be whole numbers and must not collide with the
    # id reserved for the physical sensor bin.
    for key in data:
        if key == "date":
            continue
        if not key.isdigit():
            return jsonify({
                "succes": False,
                "message": "invalid bin id %r" % key
                }), 400
        if int(key) == dashboard.REAL_BIN["simulated_bin_id"]:
            return jsonify({
                "succes": False,
                "message": "bin id %s is reserved for the sensor bin" % key
                }), 400

    try:
        
        connection = get_db_connection()
        with connection.cursor() as cursor:
            
            for key,value in data.items():
                
                if key == "date":
                    continue
                simulated_bin_id = int(key)
                # checks if bin_id is already generated
                cursor.execute(""" 
                SELECT bin_id
                FROM bins
                WHERE simulated_bin_id = %s
            """, (simulated_bin_id,)
                )
                existing_bin = cursor.fetchone()

                if existing_bin is None:

                    cursor.execute("""
                    INSERT INTO locations (location_name,latitude,longitude)
                    VALUES (%s,%s,%s)
                    RETURNING location_id
                    """,(value["location"],value["x"],value["y"])
                    )
                    
                    location_id = cursor.fetchone()[0]
                    cursor.execute("""
                    INSERT INTO bins (simulated_bin_id,location_id,capacity,status,working_status)
                    VALUES (%s,%s,%s,%s,%s)
                    RETURNING bin_id
                    """,(simulated_bin_id,location_id,value["fill_level"],value["full"],bool(value["status"]))
                    )
                    
                    database_bin_id = cursor.fetchone()[0]
                    collected_at = _collection_time(value.get("last_collection_time"))
                    if collected_at is not None:
                        cursor.execute("""
                        INSERT INTO collections (bin_id,collected_at,fill_before,fill_after)
                        VALUES (%s,%s,%s,%s)
                        """,(database_bin_id,collected_at,100,0)
                        )
                else:
                    database_bin_id = existing_bin[0]
                    
                    cursor.execute("""
                    UPDATE bins
                        SET capacity = %s,
                            status = %s,
                            working_status = %s
                        WHERE bin_id = %s
                    """, (
                        value["fill_level"],
                        value["full"],
                        bool(value["status"]),
                        database_bin_id
                    ))
            connection.commit()
        return jsonify({"success": True}), 201
    
    except Exception:
        app.logger.exception("Insert into bins failed")
        if connection is not None:
            connection.rollback()
        return jsonify({
                "success": False,
                "message": "Database insert failed. Check the Flask terminal."
            }), 500
    finally:
        if connection is not None:
            connection.close()
  
@app.route("/api/app/<int:id_>",methods=["GET"])
@auth.api_login_required
def get_app_data(id_):
    connection = None
    one_bin ={
        }
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            
            cursor.execute("""
            SELECT *
            FROM bins
            WHERE simulated_bin_id = %s
            """,(id_,)
            )
            
            data_bins = cursor.fetchone()
            if data_bins is None:
                return jsonify({
                    "succes":False,
                    "message":"Bin not found"
                    }),404

            bin_id = data_bins["bin_id"]
            location_id = data_bins["location_id"]
            
            cursor.execute("""
            SELECT *
            FROM locations
            WHERE location_id = %s
            """,(location_id,)
            )

            data_locations = cursor.fetchone()

            cursor.execute("""
            SELECT *
            FROM collections
            WHERE bin_id = %s
            """,(bin_id,)
            )

            data_collections = cursor.fetchone()

            one_bin["bin_id"] = id_
            one_bin["capacity"] = data_bins["capacity"]
            one_bin["status"] = data_bins["status"]
            one_bin["collection_time"] = (
                data_collections["collected_at"]
                if data_collections else None
                )
            one_bin["location_name"] = data_locations["location_name"]
            one_bin["latitude"] = data_locations["latitude"]
            one_bin["longitude"] = data_locations["longitude"]

            conn.close()
            
            return jsonify({
                    "success": True,
                    "data":one_bin
                }), 200
        
    except Exception:
        app.logger.exception("Error retrieving bin data")

        return jsonify({
            "success": False,
            "message": "Internal server error"
        }), 500

    finally:
        conn.close()        
@app.route("/api/real_bin", methods=["POST"])
def real_bin_data_get():

    denied = require_ingest_key()
    if denied:
        return denied

    connection = None
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({
            "success": False,
            "message": "Invalid request data"
        }), 400

    # Get data from bin with ID 1
    bin_data = data.get("1")

    if not isinstance(bin_data, dict):
        return jsonify({
            "success": False,
            "message": "Bin data not found"
        }), 400

    try:
        # Get fill level
        fill_level = bin_data.get("fill_level")

        if not isinstance(fill_level, (int, float)) or isinstance(fill_level, bool):
            return jsonify({
                "success": False,
                "message": "Invalid fill level"
            }), 400

        if fill_level > 100:
            return jsonify({
                "success": False,
                "message": "Fill level cannot exceed 100"
            }), 400

        # The sensor sends -1 when it cannot measure. That is recorded as a
        # sensor error (the bin shows "No reading"); -1 is never stored as a
        # fill level and the last real fill level is kept.
        sensor_error = fill_level == -1

        if fill_level < 0 and not sensor_error:
            return jsonify({
                "success": False,
                "message": "Fill level cannot be negative (use -1 for a sensor error)"
            }), 400

        # Reserved ID
        simulated_bin_id = dashboard.REAL_BIN["simulated_bin_id"]

        # The bin's real position (Fontys R10, Rachelsmolen); see dashboard.REAL_BIN
        location_name = dashboard.REAL_BIN["location"]
        x = dashboard.REAL_BIN["lat"]
        y = dashboard.REAL_BIN["lng"]

        # Determine fill status
        if sensor_error:
            bin_status = "sensor_error"
        elif fill_level <= 70:
            bin_status = "good"
        elif fill_level < 100:
            bin_status = "near_full"
        else:
            bin_status = "full"

        connection = get_db_connection()

        with connection.cursor() as cursor:

            # Check if bin already exists
            cursor.execute("""
                SELECT bin_id, location_id
                FROM bins
                WHERE simulated_bin_id = %s
            """, (simulated_bin_id,))

            existing_bin = cursor.fetchone()

            if existing_bin is None:

                # Create location
                cursor.execute("""
                    INSERT INTO locations
                    (location_name, latitude, longitude)
                    VALUES (%s, %s, %s)
                    RETURNING location_id
                """, (location_name, x, y))

                location_id = cursor.fetchone()[0]

                # Create bin
                cursor.execute("""
                    INSERT INTO bins
                    (simulated_bin_id, location_id, capacity, status, working_status)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING bin_id
                """, (
                    simulated_bin_id,
                    location_id,
                    0 if sensor_error else fill_level,
                    bin_status,
                    False if sensor_error else bool(bin_data.get("status", True))
                ))

                database_bin_id = cursor.fetchone()[0]

            else:

                database_bin_id = existing_bin[0]

                # Keep the stored position in step with the configured one
                cursor.execute("""
                    UPDATE locations
                    SET location_name = %s, latitude = %s, longitude = %s
                    WHERE location_id = %s
                """, (location_name, x, y, existing_bin[1]))

                if sensor_error:
                    # Keep the last real fill level; mark the sensor faulty
                    cursor.execute("""
                        UPDATE bins
                        SET status = %s,
                            working_status = FALSE
                        WHERE bin_id = %s
                    """, (bin_status, database_bin_id))
                else:
                    # Update existing bin
                    cursor.execute("""
                        UPDATE bins
                        SET capacity = %s,
                            status = %s,
                            working_status = %s
                        WHERE bin_id = %s
                    """, (
                        fill_level,
                        bin_status,
                        bool(bin_data.get("status", True)),
                        database_bin_id
                    ))

            if not sensor_error:
                # Record when this reading arrived (shown on the dashboard)
                cursor.execute("""
                    INSERT INTO measurements (bin_id, fill_level)
                    VALUES (%s, %s)
                """, (database_bin_id, int(round(fill_level))))

        connection.commit()

        print("Real bin data saved:")
        print("Bin ID:", simulated_bin_id)
        print("Fill level:", fill_level)
        print("Status:", bin_status)

        return jsonify({
            "success": True,
            "message": "Sensor error recorded" if sensor_error else "Real bin data saved",
            "bin_id": simulated_bin_id,
            "fill_level": fill_level,
            "status": bin_status
        }), 200

    except Exception:
        app.logger.exception("Real bin database insert failed")

        if connection is not None:
            connection.rollback()

        return jsonify({
            "success": False,
            "message": "Database insert failed"
        }), 500

    finally:
        if connection is not None:
            connection.close()



@app.route("/api/register/", methods=["POST"])
def register():
    """Receives registrations forwarded by another Binwise server
    (auth._forward_registration). Server-to-server only; people sign up
    through /register.

    - Requires the shared ingestion key (Authorization: Bearer ...).
    - "password" must be an Argon2 hash; plain passwords are refused.
    - A collector also needs X-Collector-Signature: an HMAC of the account
      made with COLLECTOR_ADMIN_KEY, proving the sending server checked the
      admin key (the key itself is never sent).
    """
    denied = require_ingest_key()
    if denied:
        return denied

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({
            "success": False,
            "message": "Invalid request data"
        }), 400

    first_name = auth._clean_name(data.get("firstName"))
    last_name = auth._clean_name(data.get("lastName"))
    email = auth.normalize_email(data.get("email"))
    role = data.get("role")
    password_hash = data.get("password")

    problems = []
    if not first_name or not last_name or len(first_name) > 100 or len(last_name) > 100:
        problems.append("firstName and lastName are required (at most 100 characters)")
    if len(email) > 254 or not auth.EMAIL_RE.match(email):
        problems.append("a valid email is required")
    if role not in ("resident", "collector"):
        problems.append("role must be 'resident' or 'collector'")
    try:
        if not isinstance(password_hash, str) or len(password_hash) > 512:
            raise argon2.exceptions.InvalidHashError
        argon2.extract_parameters(password_hash)
    except argon2.exceptions.InvalidHashError:
        problems.append("password must be an Argon2 hash; plain passwords are not accepted")
    if problems:
        return jsonify({
            "success": False,
            "message": "; ".join(problems)
        }), 400

    if role == "collector":
        admin_key = os.environ.get("COLLECTOR_ADMIN_KEY", "")
        if not admin_key:
            return jsonify({
                "success": False,
                "message": "Collector registration is not configured on this server."
            }), 503
        supplied = request.headers.get("X-Collector-Signature", "")
        expected = auth.collector_signature(admin_key, email, role, password_hash)
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            return jsonify({
                "success": False,
                "message": "Collector accounts need a valid admin-key signature."
            }), 403

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO users (name, first_name, last_name, email, password_hash, role)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, ((first_name + " " + last_name)[:100], first_name, last_name,
                  email, password_hash, role))
        conn.commit()
        return jsonify({"success": True}), 201

    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        return jsonify({
            "success": False,
            "message": "An account with this email already exists."
        }), 409

    except Exception:
        app.logger.exception("Insert into users failed")
        if conn is not None:
            conn.rollback()
        return jsonify({
            "success": False,
            "message": "Database insert failed. Check the Flask terminal."
        }), 500

    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    app.run(host = "0.0.0.0",port = "5000", debug=False)
