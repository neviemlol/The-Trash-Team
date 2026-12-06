from flask import Flask, jsonify, request
from db import get_db_connection
from psycopg2.extras import RealDictCursor
import os
import random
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


# Health check (was "/", which is now the dashboard / login redirect).
@app.route("/api/health")
def test():
    return jsonify({
        "succes":True
    }),200

@app.route("/api/bin_data/",methods = ["POST"])
def upload_sim_data():

    data = request.get_json()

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
    connection = None
    data = request.get_json()
    
    if not isinstance(data, dict):
        return jsonify({
            "succes": False,
            "message":"invalid request data"
            }), 400
    else:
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
                        """,(simulated_bin_id,location_id,value["fill_level"],value["full"],value["status"])
                        )
                        
                        database_bin_id = cursor.fetchone()[0]
                        cursor.execute("""
                        INSERT INTO collections (bin_id,collected_at,fill_before,fill_after)
                        VALUES (%s,%s,%s,%s)
                        """,(database_bin_id,value["last_collection_time"],100,0)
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
                            value["status"],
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

        # Reserved ID
        simulated_bin_id = 1

        # Generate random coordinates
        x = random.uniform(-50, 50)
        y = random.uniform(-50, 50)

        # Determine fill status
        if fill_level <= 70:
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
                """, ("school", x, y))

                location_id = cursor.fetchone()[0]

                # Create bin
                cursor.execute("""
                    INSERT INTO bins
                    (simulated_bin_id, location_id, capacity, status, working_status)
                    VALUES (%s, %s, %s, %s, %s)
                """, (
                    simulated_bin_id,
                    location_id,
                    fill_level,
                    bin_status,
                    bin_data.get("status", True)
                ))

            else:

                database_bin_id = existing_bin[0]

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
                    bin_data.get("status", True),
                    database_bin_id
                ))

        connection.commit()

        print("Real bin data saved:")
        print("Bin ID:", simulated_bin_id)
        print("Fill level:", fill_level)
        print("Status:", bin_status)

        return jsonify({
            "success": True,
            "message": "Real bin data saved",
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



if __name__ == "__main__":
    app.run(host = "0.0.0.0",port = "5000", debug=False)
