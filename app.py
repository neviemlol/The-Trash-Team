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
