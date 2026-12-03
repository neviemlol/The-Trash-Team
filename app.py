from flask import Flask, jsonify, request
from db import get_db_connection
from psycopg2.extras import RealDictCursor

app = Flask(__name__)

@app.route("/")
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
@app.route("/api/real_bin",methods=["POST"])
def real_bin_data_get():

    data = request.get_json()

    if not isinstance(data, dict):
        return jsonify({
            "succes": False,
            "message":"invalid request data"
            }), 400
    
    print(data)    
    return jsonify({
        "succes":True
        }), 200



if __name__ == "__main__":
    app.run(host = "0.0.0.0",port = "5000", debug=False)
